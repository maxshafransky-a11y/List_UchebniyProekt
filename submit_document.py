"""Prepare a document and submit safe-to-process text to the local API."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import urllib.error
import urllib.request

from document_input import OFFICE, pdf_pages, prepare
from searchable_pdf import make_searchable


INGEST_URL = 'http://127.0.0.1:8000/ingest'
FORMULA_MARKER = '[Формула: требуется ручная проверка]'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def prepare_for_ingest(path, pdf=None, soffice=None):
    source = Path(path)
    original = None
    if source.suffix.lower() in OFFICE:
        try:
            original = prepare(source, soffice) if soffice else prepare(source)
        except ValueError as exc:
            if str(exc) != 'В файле не найден текст для обработки':
                raise
    elif source.suffix.lower() in {'.txt', '.csv'} and pdf is None:
        original = prepare(source)

    document = original
    if source.suffix.lower() in OFFICE and original:
        issues = [
            {'source': row['source'], 'message': 'Формула без сохранённого результата: проверьте строку вручную.', 'text': row['text']}
            for row in original['rows'] if FORMULA_MARKER in row['text']
        ]
        if issues:
            return {'status': 'manual_review', 'issues': issues}

    if source.suffix.lower() not in {'.txt', '.csv'} or pdf is not None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(pdf) if pdf is not None else Path(directory) / 'checked.pdf'
            make_searchable(source, output, soffice)
            pages = pdf_pages(output.read_bytes(), source.name)
            if not pages or any(not page for page in pages):
                raise ValueError('В проверенном PDF нет текста на одной или нескольких страницах')
            rows = [row for page in pages for row in page]
            document = {'text': '\n'.join(row['text'] for row in rows), 'rows': rows}
            # Prefer structured Office rows only when the checked PDF has the same text.
            normalize = lambda text: ''.join(text.casefold().split())
            if original:
                checked_text = normalize(document['text'])
                position = 0
                missing = []
                for row in original['rows']:
                    text = normalize(row['text'])
                    if not text:
                        continue
                    match = checked_text.find(text, position)
                    if match < 0:
                        missing.append({'source': row['source'], 'text': row['text'],
                                        'message': 'Исходная строка не подтверждена в PDF: проверьте документ вручную.'})
                    else:
                        position = match + len(text)
                if missing:
                    result = {'status': 'manual_review', 'issues': missing}
                    if pdf is not None:
                        result['pdf'] = str(pdf)
                    return result
            if original and normalize(original['text']) == normalize(document['text']):
                document = original

    if not document or not document.get('text', '').strip():
        raise ValueError('В файле не найден текст для обработки')
    issues = [
        {'source': {'file': Path(path).name, 'page': warning.get('page')},
         'message': warning.get('message', 'Требуется ручная проверка страницы')}
        for warning in document.get('warnings', [])
    ]
    for row in document['rows']:
        if FORMULA_MARKER in row['text']:
            issues.append({'source': row['source'], 'message': 'Формула без сохранённого результата: проверьте строку вручную.', 'text': row['text']})
    if issues:
        return {'status': 'manual_review', 'issues': issues}
    return document


def submit(path, pdf=None, soffice=None, scenario='steel_pipes'):
    if scenario not in {'steel_pipes', 'clinic_registration', 'labeled_form'}:
        raise ValueError('Неизвестный сценарий обработки')
    document = prepare_for_ingest(path, pdf, soffice)
    if document.get('status') == 'manual_review':
        return document
    payload = {'text': document['text']}
    if scenario != 'steel_pipes':
        payload['scenario'] = scenario
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(INGEST_URL, data=body, method='POST', headers={
        'Content-Type': 'application/json; charset=utf-8',
    })
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=120) as response:
            result = json.loads(response.read().decode('utf-8'))
            if pdf is not None:
                result['pdf'] = str(pdf)
            return result
    except (urllib.error.URLError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('Не удалось получить ответ локального API /ingest') from exc


def main():
    parser = argparse.ArgumentParser(description='Отправить подготовленный документ в локальный API')
    parser.add_argument('file')
    parser.add_argument('--pdf', help='Сохранить проверенный PDF по новому пути')
    parser.add_argument('--soffice', help='Путь к LibreOffice (или переменная SOFFICE)')
    parser.add_argument('--scenario', choices=['steel_pipes', 'clinic_registration', 'labeled_form'],
                        default='steel_pipes', help='Сценарий обработки')
    args = parser.parse_args()
    try:
        result = submit(args.file, pdf=args.pdf, soffice=args.soffice, scenario=args.scenario)
    except Exception as exc:
        sys.stderr.buffer.write((f'Ошибка: {exc}\n').encode('utf-8', errors='replace'))
        return 1
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    return 2 if result.get('status') == 'manual_review' else 0


if __name__ == '__main__':
    raise SystemExit(main())
