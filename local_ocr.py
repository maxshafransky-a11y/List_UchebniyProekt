"""Local OCR backend, adapted from LesHUB server/ocrCommands.js and index.js."""
import io
import logging
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from PIL import Image, ImageFilter, ImageOps


LANGUAGES = {'eng', 'rus', 'eng+rus', 'rus+eng'}
MODES = {'auto', 'off', 'force'}
PSM_VALUES = {3, 4, 6, 11}


def validate_options(lang='eng+rus', ocr='auto', psm=3, deskew=True):
    if lang not in LANGUAGES or ocr not in MODES or type(psm) is not int or psm not in PSM_VALUES or type(deskew) is not bool:
        raise ValueError('Недопустимые параметры локального OCR')


def find_tesseract():
    configured = os.environ.get('LOCAL_TESSERACT', '').strip()
    if configured:
        return shutil.which(configured)
    found = shutil.which('tesseract')
    if found:
        return found
    for root in (os.environ.get('ProgramFiles'), os.environ.get('ProgramFiles(x86)'), os.environ.get('LOCALAPPDATA')):
        if root:
            for relative in ('Tesseract-OCR/tesseract.exe', 'Programs/Tesseract-OCR/tesseract.exe'):
                candidate = Path(root) / relative
                if candidate.is_file():
                    return str(candidate)
    if os.name == 'nt':
        listdrives = getattr(os, 'listdrives', None)
        roots = listdrives() if listdrives else (f'{letter}:/' for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')
        for root in roots:
            candidate = Path(root) / 'Tesseract-OCR' / 'tesseract.exe'
            if candidate.is_file():
                return str(candidate)
    return None


def find_ocrmypdf():
    project = Path(__file__).resolve().parent
    for relative in ('.ocr-venv/Scripts/ocrmypdf.exe', '.ocr-venv/bin/ocrmypdf'):
        candidate = project / relative
        if candidate.is_file():
            return str(candidate)
    return shutil.which('ocrmypdf')


def recognize_image(content, *, lang='eng+rus', ocr='auto', psm=3, deskew=True):
    validate_options(lang, ocr, psm, deskew)
    if ocr == 'off':
        raise ValueError('Распознавание отключено')
    try:
        with Image.open(io.BytesIO(content)) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode in ('RGBA', 'LA') or 'transparency' in image.info:
                rgba = image.convert('RGBA')
                background = Image.new('RGB', rgba.size, 'white')
                background.paste(rgba, mask=rgba.getchannel('A'))
                image = background
            image = ImageOps.autocontrast(image.convert('L')).filter(ImageFilter.SHARPEN)
            if image.width > 3000:
                image = image.resize((3000, max(1, round(image.height * 3000 / image.width))), Image.Resampling.LANCZOS)
            stream = io.BytesIO()
            image.save(stream, format='PNG', dpi=(300, 300))
            png = stream.getvalue()
    except (OSError, ValueError) as exc:
        raise ValueError('Не удалось прочитать изображение для локального OCR') from exc

    ocrmypdf = find_ocrmypdf()
    if ocrmypdf:
        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp) / 'input.png', Path(tmp) / 'output.pdf'
            source.write_bytes(png)
            command = [ocrmypdf, '--force-ocr' if ocr == 'force' else '--skip-text', '--rotate-pages']
            if deskew:
                command.append('--deskew')
            command += ['--rasterizer', 'pypdfium', '--output-type', 'pdf', '--optimize', '0',
                        '--tesseract-pagesegmode', str(psm), '-l', lang, str(source), str(output)]
            environment = os.environ.copy()
            executable = find_tesseract()
            if executable:
                environment['PATH'] = str(Path(executable).parent) + os.pathsep + environment.get('PATH', '')
            try:
                result = subprocess.run(command, capture_output=True, timeout=120, env=environment)
                if result.returncode == 0 and output.is_file():
                    return output.read_bytes()
            except (OSError, subprocess.TimeoutExpired):
                pass
    executable = find_tesseract()
    if not executable:
        raise ValueError('Локальный Tesseract не найден; установите его или задайте LOCAL_TESSERACT')
    logging.getLogger(__name__).warning(
        'Резервный Tesseract распознаёт изображение без автоматического поворота и выравнивания OCRmyPDF.'
    )
    try:
        result = subprocess.run([executable, 'stdin', 'stdout', '-l', lang, '--psm', str(psm), 'pdf'],
                                input=png, capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('Не удалось запустить локальный Tesseract') from exc
    if result.returncode:
        raise ValueError(f'Локальный Tesseract не смог распознать страницу; проверьте языки {lang}')
    return result.stdout
