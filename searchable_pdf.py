"""Create a checked searchable PDF, recognizing pages with raster content."""
import argparse
from collections import Counter
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageOps, ImageSequence
import pdfplumber
import pypdfium2
from pypdf import PdfReader, PdfWriter, Transformation
from pypdf._page import PageObject
from pypdf.generic import ContentStream, RectangleObject

import local_ocr


OFFICE = {'.doc', '.docx', '.xls', '.xlsx', '.rtf', '.odt', '.ods'}
IMAGES = {'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.webp', '.bmp', '.heic', '.heif'}


def words(page):
    return Counter(re.findall(r'[^\W_]+', ' '.join(word['text'] for word in page.extract_words()).casefold(), flags=re.UNICODE))


def run_ocr(png, **options):
    return local_ocr.recognize_image(png.read_bytes(), **options)


def recognize(png, **options):
    return run_ocr(png, **options)


def invisible_text_only(page):
    # Form XObjects inherit the calling graphics state and, when absent, its resources.
    # Any unresolved object or malformed state makes the evidence inconclusive.
    def has_text(value):
        if isinstance(value, (str, bytes)):
            return bool(value.strip())
        if isinstance(value, (list, tuple)):
            return any(has_text(item) for item in value)
        return False

    def inspect(stream, resources, mode, active):
        stack, found = [], False
        resources = resources.get_object() if resources else {}
        objects = resources.get('/XObject', {})
        objects = objects.get_object() if objects else {}
        for operands, operator in stream.operations:
            if operator == b'q':
                stack.append(mode)
            elif operator == b'Q':
                if not stack:
                    return False, False
                mode = stack.pop()
            elif operator == b'Tr':
                if len(operands) != 1 or operands[0] not in range(8):
                    return False, False
                mode = int(operands[0])
            elif operator == b'Do':
                if len(operands) != 1 or operands[0] not in objects:
                    return False, False
                obj = objects[operands[0]].get_object()
                subtype = obj.get('/Subtype')
                if subtype == '/Form':
                    identity = id(obj)
                    if identity in active or len(active) >= 32:
                        return False, False
                    valid, child_found = inspect(ContentStream(obj, page.pdf), obj.get('/Resources', resources),
                                                 mode, active | {identity})
                    if not valid:
                        return False, False
                    found |= child_found
                elif subtype != '/Image':
                    return False, False
            elif operator in {b'Tj', b'TJ', b"'", b'"'} and any(has_text(item) for item in operands):
                if mode != 3:
                    return False, False
                found = True
        return not stack, found

    try:
        stream = page.get_contents()
        if stream is None:
            return False
        valid, found = inspect(stream, page.get('/Resources', {}), 0, set())
        return valid and found
    except Exception:
        return False


def fit_to_original(ocr_page, original):
    # OCR images use the visible crop and include page rotation; map them back to
    # unrotated source coordinates, then retain the source boxes and rotation.
    if ocr_page.rotation:
        ocr_page.transfer_rotation_to_content()
    x0, y0, x1, y1 = map(float, original.cropbox)
    ox0, oy0, ox1, oy1 = map(float, ocr_page.cropbox)
    w, h, ow, oh = x1 - x0, y1 - y0, ox1 - ox0, oy1 - oy0
    angle = original.rotation % 360
    if min(w, h, ow, oh) <= 0 or angle not in {0, 90, 180, 270}:
        raise ValueError('Неподдерживаемая геометрия страницы; требуется ручная проверка')
    if angle == 0:
        a, b, c, d, e, f = w / ow, 0, 0, h / oh, x0, y0
    elif angle == 90:
        a, b, c, d, e, f = 0, h / ow, -w / oh, 0, x1, y0
    elif angle == 180:
        a, b, c, d, e, f = -w / ow, 0, 0, -h / oh, x1, y1
    else:
        a, b, c, d, e, f = 0, -h / ow, w / oh, 0, x0, y1
    e -= a * ox0 + c * oy0
    f -= b * ox0 + d * oy0
    page = PageObject.create_blank_page(width=float(original.mediabox.width), height=float(original.mediabox.height))
    for name in ('mediabox', 'cropbox', 'bleedbox', 'trimbox', 'artbox'):
        setattr(page, name, RectangleObject(getattr(original, name)))
    if angle:
        page.rotate(angle)
    page.merge_transformed_page(ocr_page, Transformation((a, b, c, d, e, f)))
    return page


def checked_ocr(png, original, page_number, already_searchable=False, **options):
    data = recognize(png, **options)
    try:
        with pdfplumber.open(io.BytesIO(data)) as doc:
            if len(doc.pages) != 1:
                raise ValueError('OCR вернул неправильное количество страниц')
            found = words(doc.pages[0])
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f'OCR вернул некорректный PDF страницы {page_number}') from exc
    if not found:
        raise ValueError(f'Страница {page_number}: OCR не вернул читаемый текст; требуется ручная проверка')
    if original - found:
        raise ValueError(f'Страница {page_number}: не удалось подтвердить сохранность исходных слов; требуется ручная проверка')
    if original and not (found - original) and not already_searchable:
        raise ValueError(f'Страница {page_number}: OCR вернул только исходный текст; требуется ручная проверка изображения')
    return PdfReader(io.BytesIO(data)).pages[0]


def make_searchable(source, output, soffice=None, *, lang='eng+rus', ocr='auto', psm=3, deskew=True):
    local_ocr.validate_options(lang, ocr, psm, deskew)
    options = {'lang': lang, 'ocr': ocr, 'psm': psm, 'deskew': deskew}
    source = Path(source)
    output = Path(output)
    if not source.is_file():
        raise ValueError('Исходный файл не найден')
    if output.exists():
        raise ValueError('Выходной файл уже существует')
    if output.suffix.lower() != '.pdf':
        raise ValueError('Выходной файл должен иметь расширение .pdf')
    suffix = source.suffix.lower()
    if suffix not in OFFICE | IMAGES | {'.pdf'}:
        raise ValueError('Неподдерживаемый формат файла')
    writer = PdfWriter()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        pdf_path = source
        if suffix in OFFICE:
            executable = soffice or os.environ.get('SOFFICE') or shutil.which('soffice')
            if not executable:
                raise ValueError('LibreOffice не найден; укажите SOFFICE')
            try:
                result = subprocess.run([str(executable), f'-env:UserInstallation={(directory / "profile").as_uri()}',
                                         '--headless', '--convert-to', 'pdf', '--outdir', str(directory), str(source.resolve())],
                                        capture_output=True, timeout=120)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ValueError('Не удалось запустить LibreOffice') from exc
            pdf_path = directory / (source.stem + '.pdf')
            if result.returncode or not pdf_path.is_file():
                raise ValueError('LibreOffice не смог преобразовать документ в PDF')
        if suffix in IMAGES:
            if suffix in {'.heic', '.heif'}:
                try:
                    import pillow_heif
                except ImportError as exc:
                    raise ValueError('Для HEIC/HEIF нужен необязательный пакет pillow-heif') from exc
                pillow_heif.register_heif_opener()
            try:
                with Image.open(source) as image:
                    for number, frame in enumerate(ImageSequence.Iterator(image), 1):
                        png = directory / f'page-{number}.png'
                        oriented = ImageOps.exif_transpose(frame)
                        if oriented.mode not in {'1', 'L', 'LA', 'P', 'RGB', 'RGBA', 'I', 'I;16'}:
                            raise ValueError(f'Страница {number}: цветовой формат требует ручной проверки')
                        oriented.save(png, format='PNG')
                        if ocr == 'off':
                            image_pdf = io.BytesIO()
                            oriented.convert('RGB').save(image_pdf, format='PDF', resolution=300)
                            writer.add_page(PdfReader(io.BytesIO(image_pdf.getvalue())).pages[0])
                        else:
                            writer.add_page(checked_ocr(png, Counter(), number, **options))
            except OSError as exc:
                raise ValueError('Не удалось прочитать изображение') from exc
        else:
            try:
                with pdfplumber.open(pdf_path) as original:
                    if not original.pages:
                        raise ValueError('PDF не содержит страниц')
                    raster_doc = pypdfium2.PdfDocument(str(pdf_path))
                    reader = PdfReader(str(pdf_path))
                    try:
                        for index, page in enumerate(original.pages):
                            source_words = words(page)
                            if ocr != 'off' and (ocr == 'force' or page.images or not source_words):
                                png = directory / f'page-{index + 1}.png'
                                raster_page = raster_doc[index]
                                bitmap = raster_page.render(scale=3)
                                try:
                                    bitmap.to_pil().save(png, format='PNG')
                                finally:
                                    bitmap.close()
                                    raster_page.close()
                                original_page = reader.pages[index]
                                recognized = checked_ocr(png, source_words, index + 1, not page.images or invisible_text_only(original_page), **options)
                                writer.add_page(fit_to_original(recognized, original_page))
                            else:
                                writer.add_page(reader.pages[index])
                    finally:
                        raster_doc.close()
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError('Не удалось обработать PDF') from exc
        if not writer.pages:
            raise ValueError('В документе нет страниц')
        buffer = io.BytesIO()
        writer.write(buffer)
        final = buffer.getvalue()
        try:
            with pdfplumber.open(io.BytesIO(final)) as check:
                if len(check.pages) != len(writer.pages) or (ocr != 'off' and any(not words(page) for page in check.pages)):
                    raise ValueError('Не удалось подтвердить текст на каждой странице результата')
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError('Не удалось проверить итоговый PDF') from exc
        # Stage on the target volume, then atomically create the destination without overwriting.
        with tempfile.TemporaryDirectory(dir=output.parent) as staging:
            staged = Path(staging) / 'result.pdf'
            staged.write_bytes(final)
            try:
                os.link(staged, output)
            except FileExistsError as exc:
                raise ValueError('Выходной файл уже существует') from exc
    return output


def main():
    parser = argparse.ArgumentParser(description='Создать PDF с проверенным текстовым слоем')
    parser.add_argument('input')
    parser.add_argument('output')
    parser.add_argument('--soffice', help='Путь к LibreOffice')
    args = parser.parse_args()
    try:
        path = make_searchable(args.input, args.output, args.soffice)
    except Exception as exc:
        sys.stderr.buffer.write((f'Ошибка: {exc}\n').encode('utf-8', errors='replace'))
        return 1
    sys.stdout.buffer.write((f'Сохранён PDF: {path}\n').encode('utf-8', errors='replace'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
