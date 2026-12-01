"""Persistent local document cards. Original files are never sent to a remote service."""
import csv
import copy
from contextlib import closing
import io
import json
import math
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from openpyxl import Workbook, load_workbook
from PIL import Image
from pydantic import BaseModel

from document_input import OFFICE, IMAGES, CONVERT_IMAGES, prepare
from pdf_batch import MAX_BYTES


class CardRow(BaseModel):
    source: dict
    text: str
    cells: list[str] | None = None


class CardUpdate(BaseModel):
    version: int
    rows: list[CardRow]


class CardVersion(BaseModel):
    version: int
    acknowledge_issues: bool = False


def add_pdf_positions(book, card):
    """Add a conservative position view without altering the complete source sheet."""
    if Path(card['filename']).suffix.lower() not in {'.pdf'} | IMAGES | CONVERT_IMAGES:
        return
    header = None
    indexes = None
    header_bounds = None
    positions = []
    by_source = {}
    for row in card['rows']:
        source, cells = row['source'], row.get('cells')
        if not cells or ('table' not in source and not source.get('continuation')):
            continue
        normalized = [' '.join(value.casefold().split()) for value in cells]
        number = next((i for i, value in enumerate(normalized) if value.strip(' .:') in {'no', 'item no', '№', 'номер', 'п/п', '№ п/п'}), None)
        description = next((i for i, value in enumerate(normalized) if value == 'article' or 'description' in value or 'наименование' in value or 'описание' in value), None)
        quantity = next((i for i, value in enumerate(normalized) if value.strip(' .:') in {'qty', 'quantity', 'количество', 'кол-во'}), None)
        if number is not None and description is not None and quantity is not None:
            if header is None:
                header = list(cells)
                header_bounds = source.get('cell_bounds')
                unit = next((i for i, value in enumerate(normalized) if value.strip(' .:') in {'unit', 'units', 'ед.', 'ед', 'единица'}), None)
                indexes = (number, description, quantity, unit)
            continue
        if header is None:
            continue
        if len(cells) != len(header):
            bounds = source.get('cell_bounds')
            if not isinstance(header_bounds, list) or len(header_bounds) != len(header) or not isinstance(bounds, list) or len(bounds) != len(cells):
                continue
            aligned = [''] * len(header)
            occupied = set()
            valid = True
            for value, bound in zip(cells, bounds):
                if not bound or bound[1] <= bound[0]:
                    if value.strip():
                        valid = False
                    continue
                choices = []
                for index, target in enumerate(header_bounds):
                    if not target or target[1] <= target[0] or index in occupied:
                        continue
                    overlap = max(0, min(bound[1], target[1]) - max(bound[0], target[0]))
                    if overlap >= 0.5 * min(bound[1] - bound[0], target[1] - target[0]):
                        choices.append((bool(header[index].strip()), overlap, index))
                if not choices:
                    if value.strip():
                        valid = False
                    continue
                target_index = max(choices)[2]
                aligned[target_index] = value
                occupied.add(target_index)
            if not valid:
                continue
            cells = aligned
        reference = source.get('continues')
        if isinstance(reference, dict):
            key = tuple(reference.get(name) for name in ('page', 'table', 'row'))
            position = by_source.get(key)
            if position is not None:
                detail = cells[indexes[1]].strip()
                if detail:
                    position['cells'][indexes[1]] = (position['cells'][indexes[1]] + '\n' + detail).strip()
                position['sources'].append(source)
            continue
        number_index, desc_index, qty_index, unit_index = indexes
        identifier = cells[number_index].strip()
        if not cells[qty_index].strip() and re.match(r'\s*(?:section|раздел)\b', cells[desc_index], re.I):
            continue
        has_number = identifier.isdecimal() or (
            bool(re.fullmatch(r'\d+(?:\.\d+)+', identifier)) and bool(cells[qty_index].strip()))
        without_number = not identifier and unit_index is not None and bool(cells[qty_index].strip()) and bool(cells[unit_index].strip())
        if cells[desc_index].strip() and (has_number or without_number):
            position = {'cells': list(cells), 'sources': [source]}
            positions.append(position)
            by_source[tuple(source.get(name) for name in ('page', 'table', 'row'))] = position
    if not positions:
        return
    sheet = book.create_sheet('Позиции')
    sheet.append(['source'] + [name or f'column_{i}' for i, name in enumerate(header, 1)])
    for cell in sheet[1]:
        cell.data_type = 's'
    for position in positions:
        sheet.append([json.dumps(position['sources'], ensure_ascii=False)] + position['cells'])
        for index, cell in enumerate(sheet[sheet.max_row]):
            if index == indexes[2] + 1:
                try:
                    quantity = str(cell.value).strip()
                    if re.fullmatch(r'\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[,.]\d+)?', quantity):
                        quantity = re.sub(r'\s', '', quantity)
                    value = float(quantity.replace(',', '.'))
                    if math.isfinite(value):
                        cell.value = value
                        continue
                except (TypeError, ValueError):
                    pass
            cell.data_type = 's'


def add_tabular_data(book, card, source_sheet):
    """Expose clear CSV/XLSX headers while retaining the full evidence sheet."""
    if card['scenario'] != 'table' or Path(card['filename']).suffix.lower() not in {'.csv', '.xlsx'}:
        return
    rows = card['rows']
    if len(rows) < 2 or not rows[0].get('cells'):
        return
    if len({row['source'].get('sheet') for row in rows}) != 1:
        return
    headers = list(rows[0]['cells'])
    if len(headers) < 2 or any(not value.strip() for value in headers) or len({value.strip().casefold() for value in headers}) != len(headers):
        return
    if any(len(row.get('cells', [])) > len(headers) for row in rows[1:]):
        return
    pattern = re.compile(r'(^|\W)(name|item|description|quantity|qty|unit|price|date|status|key|type|id|'
                         r'наименование|товар|количество|цена|дата|номер|фио|телефон|статус)(\W|$)', re.I)
    if sum(bool(pattern.search(value.replace('_', ' '))) for value in headers) < 2:
        return
    target = book.create_sheet('Данные')
    target.append(headers + ['Источник'])
    for cell in target[1]:
        cell.data_type = 's'
    for source_row in source_sheet.iter_rows(min_row=3, max_row=source_sheet.max_row):
        values = [cell.value for cell in source_row[1:len(headers) + 1]]
        target.append(values + [source_row[0].value])
        for target_cell, original_cell in zip(target[target.max_row], list(source_row[1:len(headers) + 1]) + [source_row[0]]):
            target_cell.data_type = original_cell.data_type


def create_router(folder, base_url, model, api_key):
    router = APIRouter(prefix='/api/cards')
    root = Path(folder) / 'cards'
    database = root / 'cards.sqlite3'

    def connect():
        root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(database, timeout=30)
        db.execute('CREATE TABLE IF NOT EXISTS cards (id TEXT PRIMARY KEY, body TEXT NOT NULL, version INTEGER NOT NULL)')
        return db

    def read(cid):
        if not re.fullmatch(r'[0-9a-f]{32}', cid):
            raise HTTPException(404, 'Карточка не найдена')
        with closing(connect()) as db, db:
            row = db.execute('SELECT body FROM cards WHERE id = ?', (cid,)).fetchone()
        if not row:
            raise HTTPException(404, 'Карточка не найдена')
        return json.loads(row[0])

    def save(card, previous):
        card['version'] = previous + 1
        with closing(connect()) as db, db:
            result = db.execute('UPDATE cards SET body = ?, version = ? WHERE id = ? AND version = ?',
                                (json.dumps(card, ensure_ascii=False), card['version'], card['id'], previous))
            if result.rowcount != 1:
                raise HTTPException(409, 'Карточка изменилась. Откройте её заново.')
        return card

    @router.post('')
    def upload(file: UploadFile = File(...),
               scenario: Literal['auto', 'steel_pipes', 'clinic_registration', 'labeled_form'] = Form('auto')):
        name = (file.filename or '').replace('\\', '/').rsplit('/', 1)[-1]
        suffix = Path(name).suffix.lower()
        if suffix not in OFFICE | IMAGES | CONVERT_IMAGES | {'.pdf', '.txt', '.csv'}:
            raise HTTPException(422, 'Неподдерживаемый формат файла')
        stem = ''.join(c if c.isalnum() or c in ' -_' else '_' for c in Path(name).stem[:80]) or 'document'
        name = stem + suffix
        cid = uuid4().hex
        directory = root / cid
        directory.mkdir(parents=True)
        source = directory / name
        size = 0
        try:
            with source.open('xb') as dst:
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise HTTPException(413, 'Размер файла превышает 20 МиБ')
                    dst.write(chunk)
        except BaseException:
            source.unlink(missing_ok=True)
            directory.rmdir()
            raise
        rows, source_rows, issues, extraction = [], [], [], None
        columns = None
        try:
            if suffix == '.pdf':
                from pdf_grid import prepare_pdf_card
                document = prepare_pdf_card(source)
            else:
                document = prepare(source, card=True)
            rows = document['rows']
            if suffix == '.xlsx':
                book = load_workbook(source, read_only=True, data_only=False)
                cached = load_workbook(source, read_only=True, data_only=True)
                try:
                    originals = {}
                    for sheet in book.worksheets:
                        saved_sheet = cached[sheet.title]
                        for number, (cells, cached_cells) in enumerate(zip(sheet.iter_rows(), saved_sheet.iter_rows()), 1):
                            originals[(sheet.title, number)] = (cells, cached_cells)
                    for row in rows:
                        location = row['source']
                        cells, cached_cells = originals[(location['sheet'], location['row'])]
                        values = []
                        for cell, cached_cell in zip(cells, cached_cells):
                            value = cached_cell.value if cell.data_type == 'f' else cell.value
                            if cell.data_type == 'f' and value is None:
                                values.append('[Формула: требуется ручная проверка]')
                            elif value is None:
                                values.append('')
                            elif isinstance(value, (int, float)) and not isinstance(value, bool) and value == int(value) and cell.number_format and set(cell.number_format) == {'0'}:
                                values.append(str(int(value)).zfill(len(cell.number_format)))
                            else:
                                values.append(str(value))
                        while values and not values[-1]:
                            values.pop()
                        row['cells'] = values
                finally:
                    book.close()
                    cached.close()
            elif suffix == '.csv':
                content = source.read_text(encoding='utf-8-sig')
                try:
                    dialect = csv.Sniffer().sniff(content, delimiters=',;\t')
                    parsed = csv.reader(io.StringIO(content, newline=''), dialect, strict=True)
                except csv.Error:
                    parsed = csv.reader(io.StringIO(content, newline=''), delimiter=max((',', ';', '\t'), key=content.splitlines()[0].count), strict=True)
                values = [fields for fields in parsed if any(field.strip() for field in fields)]
                for row, cells in zip(rows, values):
                    row['cells'] = cells
            elif suffix == '.docx':
                from docx import Document
                doc = Document(source)
                for row in rows:
                    location = row['source']
                    if 'table' in location:
                        table_row = doc.tables[location['table'] - 1].rows[location['row'] - 1]
                        row['cells'] = [cell.text.strip() for cell in table_row.cells]
            if suffix not in {'.csv', '.xlsx', '.xls', '.ods'}:
                for row in rows:
                    if 'cells' in row or 'table' in row['source']:
                        continue
                    label, separator, value = row['text'].partition(':')
                    if separator and re.fullmatch(r'[\wА-Яа-яЁё .()/-]{1,80}', label.strip()) and value.strip():
                        row['cells'] = [label.strip(), value.strip()]
            source_rows = copy.deepcopy(rows)
            issues.extend(warning['message'] for warning in document.get('warnings', []))
            if any('[Формула: требуется ручная проверка]' in row['text'] for row in rows):
                issues.append('В исходной таблице есть формула без сохранённого результата. Проверьте её вручную.')
            base_issues = list(issues)
            is_table = suffix in {'.csv', '.xlsx', '.xls', '.ods'} or any('table' in row['source'] for row in rows)
            if scenario == 'auto':
                lower = document['text'].casefold()
                clinic_signals = sum(bool(re.search(pattern, lower)) for pattern in (r'фио|фамили[яи]', r'дата рождения|родил', r'телефон|полис|пациент'))
                if is_table:
                    scenario = 'table'
                elif clinic_signals >= 2 or re.search(r'пациент|клиник|диагноз|амбулатор', lower):
                    scenario = 'clinic_registration'
                elif re.search(r'труб[аыыуео]', lower):
                    scenario = 'steel_pipes'
                elif sum('cells' in row for row in rows) >= max(1, (len(rows) + 1) // 2):
                    scenario = 'labeled_form'
                else:
                    scenario = 'free_text'
            if scenario in {'labeled_form', 'clinic_registration'} and len(document['text']) <= 30000 and not is_table:
                from ingest_api import Input, _local_form
                fields, form_issues, _, _ = _local_form(Input(text=document['text'], scenario=scenario))
                extraction = {'fields': fields}
                issues.extend(form_issues)
            if (scenario in {'free_text', 'labeled_form'} and rows and not any('cells' in row for row in rows)
                    and len(rows) <= 32 and len(document['text']) <= 3500
                    and not re.search(r'пациент|клиник|медицин|диагноз|рождени|полис|снилс|амбулатор', document['text'], re.I)):
                from local_field_model import suggest
                fields, model_issues = suggest(rows, base_url, model, api_key)
                extraction = {'fields': fields}
                issues = base_issues + model_issues
                for field in fields:
                    rows[field['source_id'] - 1].setdefault('cells', []).extend([field['label'], field['value']])
            if scenario == 'steel_pipes':
                url = urlsplit(base_url or '')
                if url.scheme == 'http' and url.hostname in {'127.0.0.1', '::1'} and not url.username and not url.password and not url.query and not url.fragment and model and len(document['text']) <= 30000:
                    from ingest_api import SYSTEM_PROMPT, _model_extraction, _check
                    try:
                        payload = [{'source_id': i, 'text': line} for i, line in enumerate(document['text'].splitlines(), 1)]
                        with httpx.Client(timeout=30, trust_env=False) as client:
                            response = client.post(base_url.rstrip('/') + '/chat/completions',
                                headers={'Authorization': f'Bearer {api_key}'} if api_key else {},
                                json={'model': model, 'temperature': 0.2, 'response_format': {'type': 'json_object'},
                                      'messages': [{'role': 'system', 'content': SYSTEM_PROMPT},
                                                   {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]})
                            response.raise_for_status()
                        result = _model_extraction(response.json()['choices'][0]['message']['content'], document['text'])
                        positions, check_issues = _check(document['text'], result)
                        extraction = {'positions': [position.model_dump() for position in positions], 'confidence': result.confidence}
                        issues.extend(check_issues)
                        if positions and len(positions) == len(rows) and all(p.source == row['text'] for p, row in zip(positions, rows)):
                            columns = ['name', 'diameter_mm', 'wall_mm', 'steel_grade', 'quantity', 'unit', 'sku', 'gost']
                            for row, position in zip(rows, positions):
                                data = position.model_dump()
                                row['cells'] = [str(data[key]) if data[key] is not None else '' for key in columns]
                    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError):
                        issues.append('Локальная модель не ответила. Исходные строки сохранены для проверки.')
                else:
                    issues.append('Строки сохранены для ручной проверки. Локальная модель не настроена или текст слишком велик.')
        except Exception:
            issues.append('Не удалось прочитать документ. Оригинал сохранён для ручной проверки.')
            if rows and not source_rows:
                source_rows = copy.deepcopy(rows)
        card = {'id': cid, 'filename': name, 'scenario': scenario, 'status': 'review', 'version': 1,
                'rows': rows, 'source_rows': source_rows, 'initial_rows': copy.deepcopy(rows),
                'issues': issues, 'extraction': extraction, 'columns': columns,
                'original_url': f'/api/cards/{cid}/original'}
        with closing(connect()) as db, db:
            db.execute('INSERT INTO cards VALUES (?, ?, ?)', (cid, json.dumps(card, ensure_ascii=False), 1))
        return card

    @router.get('')
    def list_cards():
        with closing(connect()) as db, db:
            cards = [json.loads(row[0]) for row in db.execute('SELECT body FROM cards ORDER BY rowid DESC')]
        fields = ('id', 'filename', 'scenario', 'status', 'version', 'issues', 'original_url')
        return {'cards': [{key: card[key] for key in fields} for card in cards]}

    @router.get('/{cid}')
    def get_card(cid: str):
        return read(cid)

    @router.put('/{cid}')
    def update_card(cid: str, body: CardUpdate):
        card = read(cid)
        if card['version'] != body.version:
            raise HTTPException(409, 'Карточка изменилась. Откройте её заново.')
        rows = [row.model_dump(exclude_none=True) for row in body.rows]
        if [row['source'] for row in rows] != [row['source'] for row in card['source_rows']]:
            raise HTTPException(422, 'Нельзя изменить или удалить ссылки на исходные строки.')
        for row, previous in zip(rows, card['rows']):
            if 'cells' in previous and 'cells' not in row:
                row['cells'] = row['text'].split('\t')
            elif 'cells' in row:
                if row['cells'] == previous.get('cells') and row['text'] != previous['text']:
                    row['cells'] = row['text'].split('\t')
                row['text'] = '\t'.join(row['cells'])
        card['rows'] = rows
        card['status'] = 'review'
        card['issues_acknowledged'] = False
        return save(card, body.version)

    @router.post('/{cid}/confirm')
    def confirm(cid: str, body: CardVersion):
        card = read(cid)
        if card['version'] != body.version:
            raise HTTPException(409, 'Карточка изменилась. Откройте её заново.')
        if not card['rows']:
            raise HTTPException(422, 'Нет строк для подтверждения.')
        if card['issues'] and not body.acknowledge_issues:
            raise HTTPException(422, 'Перед подтверждением ознакомьтесь с замечаниями и подтвердите их проверку.')
        if any(not any(value.strip() for value in row.get('cells', [row['text']])) for row in card['rows']):
            raise HTTPException(422, 'Нельзя подтвердить пустую строку исходного документа.')
        for row, original_row in zip(card['rows'], card.get('initial_rows', card['source_rows'])):
            original_cells = original_row.get('cells')
            if original_cells is not None:
                cells = row.get('cells', [])
                if any(value.strip() and (index >= len(cells) or not cells[index].strip())
                       for index, value in enumerate(original_cells)):
                    raise HTTPException(422, 'В карточке очищена непустая исходная ячейка. Проверьте её перед подтверждением.')
        card['status'] = 'confirmed'
        card['issues_acknowledged'] = bool(card['issues'])
        return save(card, body.version)

    @router.get('/{cid}/original')
    def original(cid: str):
        card = read(cid)
        source = root / cid / card['filename']
        if not source.is_file():
            raise HTTPException(404, 'Оригинал не найден')
        media = 'application/octet-stream'
        if source.suffix.lower() in {'.png', '.jpg', '.jpeg'}:
            try:
                with Image.open(source) as picture:
                    picture.verify()
                    if picture.format in {'PNG', 'JPEG'}:
                        media = {'PNG': 'image/png', 'JPEG': 'image/jpeg'}[picture.format]
            except Exception:
                pass
        elif source.suffix.lower() == '.pdf':
            try:
                from pypdf import PdfReader
                pdf = PdfReader(source, strict=True)
                if len(pdf.pages) > 0:
                    media = 'application/pdf'
            except Exception:
                pass
        return FileResponse(source, filename=card['filename'], media_type=media,
                            content_disposition_type='inline' if media != 'application/octet-stream' else 'attachment',
                            headers={'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "sandbox; default-src 'none'"})

    def pdf_page(cid, number):
        card = read(cid)
        source = root / cid / card['filename']
        if source.suffix.lower() != '.pdf' or not source.is_file() or number < 1:
            raise HTTPException(404, 'Страница не найдена')
        try:
            import pdfplumber
            with pdfplumber.open(source) as pdf:
                if number > len(pdf.pages):
                    raise HTTPException(404, 'Страница не найдена')
                page = pdf.pages[number - 1]
                return source, page.width, page.height
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(422, 'Не удалось прочитать страницу PDF') from exc

    @router.get('/{cid}/pages/{number}')
    def page_info(cid: str, number: int):
        _, width, height = pdf_page(cid, number)
        return {'width': width, 'height': height, 'image_url': f'/api/cards/{cid}/pages/{number}/image'}

    @router.get('/{cid}/pages/{number}/image')
    def page_image(cid: str, number: int):
        source, width, height = pdf_page(cid, number)
        try:
            import pypdfium2
            pdf = pypdfium2.PdfDocument(str(source))
            try:
                page = pdf[number - 1]
                try:
                    bitmap = page.render(scale=min(2, 1600 / max(width, height)))
                    try:
                        output = io.BytesIO()
                        bitmap.to_pil().save(output, format='PNG')
                    finally:
                        bitmap.close()
                finally:
                    page.close()
            finally:
                pdf.close()
            return Response(output.getvalue(), media_type='image/png', headers={'X-Content-Type-Options': 'nosniff'})
        except Exception as exc:
            raise HTTPException(422, 'Не удалось построить изображение страницы') from exc

    @router.get('/{cid}/export/{format}')
    def export(cid: str, format: str):
        card = read(cid)
        if format not in {'csv', 'xlsx'}:
            raise HTTPException(404, 'Формат не найден')
        if card['status'] != 'confirmed':
            raise HTTPException(409, 'Сначала подтвердите карточку.')
        entries = [(json.dumps(row['source'], ensure_ascii=False), *(row.get('cells') or [row['text']])) for row in card['rows']]
        width = max((len(entry) for entry in entries), default=2)
        headers = ['source'] + (card['columns'] if card.get('columns') else [f'column_{index}' for index in range(1, width)])
        if format == 'csv':
            stream = io.StringIO(newline='')
            writer = csv.writer(stream, delimiter=';')
            writer.writerow(headers)
            for entry in entries:
                writer.writerow(["'" + value if value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r', "'")) else value for value in entry])
            content = stream.getvalue().encode('utf-8-sig')
            media = 'text/csv'
        else:
            book = Workbook()
            sheet = book.active
            sheet.append(headers)
            quantity_columns = set()
            if card.get('columns'):
                for index, value in enumerate(card['columns'], 1):
                    if value in {'quantity', 'diameter_mm', 'wall_mm'}:
                        quantity_columns.add(index)
            elif entries:
                for index, value in enumerate(entries[0][1:], 1):
                    if str(value).strip().casefold() in {'количество', 'quantity', 'qty', 'кол-во'}:
                        quantity_columns.add(index)
            for number, entry in enumerate(entries):
                if not card.get('columns'):
                    detected = {index for index, value in enumerate(entry[1:], 1)
                                if str(value).strip().casefold() in {'количество', 'quantity', 'qty', 'кол-во'}}
                    if detected:
                        quantity_columns = detected
                sheet.append(list(entry))
                for index, cell in enumerate(sheet[sheet.max_row]):
                    pair_numeric = (card['scenario'] in {'free_text', 'labeled_form', 'clinic_registration'}
                                    and 2 <= index <= len(entry) and index % 2 == 0
                                    and str(entry[index - 1]).strip().casefold() in {'количество', 'quantity', 'qty', 'кол-во'})
                    if ((number or card.get('columns')) and index in quantity_columns) or pair_numeric:
                        try:
                            value = float(str(cell.value).replace(',', '.'))
                            if math.isfinite(value):
                                cell.value = value
                                continue
                        except (ValueError, TypeError):
                            pass
                    cell.data_type = 's'
            add_pdf_positions(book, card)
            add_tabular_data(book, card, sheet)
            output = io.BytesIO()
            book.save(output)
            content = output.getvalue()
            media = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        return Response(content, media_type=media, headers={'Content-Disposition': f'attachment; filename="{cid}.{format}"'})

    @router.get('/{cid}/print.pdf')
    def print_card(cid: str):
        card = read(cid)
        if card['status'] != 'confirmed':
            raise HTTPException(409, 'Сначала подтвердите карточку.')
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            (temp / 'template.html').write_text('<h1>Подтверждённые данные</h1>{{#each rows}}<p>{{text}}</p>{{/each}}', encoding='utf-8')
            (temp / 'style.css').write_text('body { font-family: sans-serif; } p { white-space: pre-wrap; }', encoding='utf-8')
            printable = [{'text': '\t'.join(row['cells']) if row.get('cells') else row['text']} for row in card['rows']]
            (temp / 'data.json').write_text(json.dumps({'rows': printable}, ensure_ascii=False), encoding='utf-8')
            output = temp / 'result.pdf'
            try:
                result = subprocess.run(['node', str(Path(__file__).parent / 'print_forms/cli.cjs'),
                                         str(temp / 'template.html'), str(temp / 'style.css'),
                                         str(temp / 'data.json'), str(output)], capture_output=True, timeout=90)
                if result.returncode or not output.is_file():
                    raise ValueError('Не удалось создать печатную форму')
                content = output.read_bytes()
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                raise HTTPException(503, 'Не удалось создать печатную форму. Проверьте локальный Chromium.') from exc
        return Response(content, media_type='application/pdf', headers={'Content-Disposition': f'attachment; filename="{cid}.pdf"'})

    return router
