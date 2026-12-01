"""Prepare document rows for the local ingest API; OCR is called only when needed."""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import sys
import tempfile

import pdfplumber


OFFICE = {'.doc', '.docx', '.xls', '.xlsx', '.rtf', '.odt', '.ods'}
IMAGES = {'.jpg', '.jpeg', '.png'}
CONVERT_IMAGES = {'.webp', '.bmp', '.tif', '.tiff', '.heic', '.heif'}


def pdf_pages(content, name, warnings=None):
    pages = []
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            for number, page in enumerate(pdf.pages, 1):
                lines = []
                words = page.extract_words()
                for word in sorted(words, key=lambda item: (item['top'], item['x0'])):
                    if not lines or abs(word['top'] - lines[-1][0]['top']) > 3:
                        lines.append([word])
                    else:
                        lines[-1].append(word)
                rows = []
                for row_number, line in enumerate(lines, 1):
                    line.sort(key=lambda item: item['x0'])
                    text = line[0]['text']
                    for previous, word in zip(line, line[1:]):
                        text += ('\t' if word['x0'] - previous['x1'] > 15 else ' ') + word['text']
                    rows.append({'source': {'file': name, 'page': number, 'row': row_number}, 'text': text})
                if warnings is not None and rows and page.images:
                    warnings.append({'page': number, 'message': 'На странице есть изображение. Для проверки его содержимого используйте режим поискового PDF.'})
                pages.append(rows)
    except Exception as exc:
        raise ValueError('Не удалось прочитать PDF') from exc
    if not pages:
        raise ValueError('PDF не содержит страниц')
    return pages


def run_ocr(path, content=None, filename=None):
    # Keep the historical bytes interface while using the same checked local path.
    from searchable_pdf import make_searchable
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        source = Path(path)
        if content is not None:
            source = directory / Path(filename or source.name).name
            source.write_bytes(content)
        output = directory / 'recognized.pdf'
        make_searchable(source, output)
        return output.read_bytes()


def prepare(path, soffice=None, *, card=False):
    path = Path(path)
    if not path.is_file():
        raise ValueError('Файл не найден')
    suffix = path.suffix.lower()
    warnings = []

    def image_pages(content):
        if not card:
            return pdf_pages(content, path.name)
        from pdf_grid import recognized_rows
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            recognized = [recognized_rows(content, page, path.name, page.page_number) for page in pdf.pages]
        if any('cells' in row for page in recognized for row in page):
            return recognized
        return pdf_pages(content, path.name)

    if suffix in OFFICE:
        import office_input
        executable = soffice or os.environ.get('SOFFICE')
        return office_input.prepare(path, executable) if executable else office_input.prepare(path)
    if suffix in {'.txt', '.csv'}:
        try:
            lines = path.read_text(encoding='utf-8-sig').splitlines()
        except UnicodeDecodeError as exc:
            raise ValueError('Ожидается текст в кодировке UTF-8') from exc
        if suffix == '.csv':
            content = '\n'.join(lines)
            try:
                try:
                    dialect = csv.Sniffer().sniff(content, delimiters=',;\t')
                except csv.Error:
                    first = next((line for line in lines if line.strip()), '')
                    delimiter = max((',',';','\t'), key=first.count)
                    dialect = None
                reader = (csv.reader(io.StringIO(content, newline=''), dialect, strict=True) if dialect else
                          csv.reader(io.StringIO(content, newline=''), delimiter=delimiter, strict=True))
                rows = []
                start = 1
                for fields in reader:
                    if any(field.strip() for field in fields):
                        rows.append({'source': {'file': path.name, 'row': start}, 'text': '\t'.join(fields)})
                    start = reader.line_num + 1
            except csv.Error as exc:
                raise ValueError('Не удалось прочитать CSV: проверьте разделители и кавычки') from exc
        else:
            rows = [{'source': {'file': path.name, 'row': number}, 'text': line}
                    for number, line in enumerate(lines, 1) if line.strip()]
    elif suffix in CONVERT_IMAGES:
        from PIL import Image, ImageSequence
        if suffix in {'.heic', '.heif'}:
            try:
                import pillow_heif
            except ImportError as exc:
                raise ValueError('Для HEIC/HEIF нужен необязательный пакет pillow-heif') from exc
            pillow_heif.register_heif_opener()
        rows = []
        try:
            with Image.open(path) as source:
                for number, frame in enumerate(ImageSequence.Iterator(source), 1):
                    png = io.BytesIO()
                    if frame.mode not in {'1', 'L', 'LA', 'P', 'RGB', 'RGBA', 'I', 'I;16'}:
                        raise ValueError(f'Цветовой формат {frame.mode} нельзя сохранить в PNG без преобразования; нужна ручная проверка')
                    frame.save(png, format='PNG')
                    pages = image_pages(run_ocr(path, png.getvalue(), f'page-{number}.png'))
                    if len(pages) != 1 or not pages[0]:
                        raise ValueError(f'OCR не вернул читаемый текст страницы {number}')
                    for row in pages[0]:
                        row['source']['page'] = number
                    rows.extend(pages[0])
        except OSError as exc:
            raise ValueError('Не удалось прочитать изображение') from exc
    elif suffix == '.pdf' or suffix in IMAGES:
        original = pdf_pages(path.read_bytes(), path.name, warnings) if suffix == '.pdf' else None
        pages = original
        if pages is None or any(not page for page in pages):
            content = run_ocr(path)
            pages = image_pages(content) if suffix in IMAGES else pdf_pages(content, path.name)
            if original is not None:
                if len(pages) != len(original):
                    raise ValueError('После OCR изменилось количество страниц')
                for before, after in zip(original, pages):
                    normalize = lambda page: ''.join(c.casefold() for row in page for c in row['text'] if c.isalnum())
                    if normalize(before) and normalize(before) not in normalize(after):
                        raise ValueError('После OCR не удалось подтвердить сохранность текста страницы')
        if any(not page for page in pages):
            raise ValueError('После OCR нет читаемого текста на одной или нескольких страницах')
        rows = [row for page in pages for row in page]
    else:
        raise ValueError('Неподдерживаемый формат файла')
    if not rows:
        raise ValueError('В файле не найден текст для обработки')
    if card and suffix in IMAGES | CONVERT_IMAGES:
        for row in rows:
            row['source']['ocr'] = True
        warnings.append({'message': 'Данные изображения получены через OCR. Проверьте цифры и позиции по оригиналу.'})
    result = {'text': '\n'.join(row['text'] for row in rows), 'rows': rows}
    if warnings:
        result['warnings'] = warnings
    return result


def main():
    parser = argparse.ArgumentParser(description='Подготовить строки документа для учебного API')
    parser.add_argument('file')
    parser.add_argument('--soffice', help='Путь к LibreOffice (или переменная SOFFICE)')
    args = parser.parse_args()
    try:
        data = prepare(args.file, args.soffice)
    except Exception as exc:
        sys.stderr.buffer.write((f'Ошибка: {exc}\n').encode('utf-8', errors='replace'))
        return 1
    sys.stdout.buffer.write((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
