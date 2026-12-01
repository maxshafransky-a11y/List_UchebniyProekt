"""Локальные HTTP-маршруты пакетного преобразования документов."""
import hmac
import os
import tempfile
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from local_ocr import find_ocrmypdf, find_tesseract
from pdf_batch import MAX_BYTES, MAX_FILES, convert_files
from searchable_pdf import IMAGES, OFFICE

router = APIRouter()


@router.get('/health')
def health():
    return {'status': 'ok'}


@router.get('/api/health')
def pdf_health():
    try:
        tesseract = bool(find_tesseract())
    except (ValueError, OSError):
        tesseract = False
    return {'status': 'ok' if tesseract else 'missing_tesseract',
            'tesseract': tesseract, 'ocrmypdf': bool(find_ocrmypdf())}


@router.post('/api/convert')
@router.post('/api/convert-secure')
def convert_uploads(request: Request, files: Annotated[list[UploadFile], File()],
                    lang: Annotated[str, Form()] = 'eng+rus',
                    ocr: Annotated[Literal['auto', 'force', 'off'], Form()] = 'auto',
                    psm: Annotated[int, Form()] = 3, deskew: Annotated[bool, Form()] = True,
                    merge: Annotated[bool, Form()] = False,
                    x_api_key: Annotated[str | None, Header()] = None):
    if request.url.path.rstrip('/').endswith('/convert-secure'):
        key = os.environ.get('LOCAL_PDF_API_KEY')
        if not key:
            raise HTTPException(503, 'Для защищённого маршрута задайте LOCAL_PDF_API_KEY')
        if not hmac.compare_digest((x_api_key or '').encode(), key.encode()):
            raise HTTPException(403, 'Требуется ключ локального сервиса')
    if not 1 <= len(files) <= MAX_FILES:
        raise HTTPException(422, 'Допускается от 1 до 20 файлов')
    folder = tempfile.TemporaryDirectory()
    try:
        root = Path(folder.name)
        sources = []
        for index, upload in enumerate(files):
            name = (upload.filename or '').replace('\\', '/').rsplit('/', 1)[-1]
            suffix = Path(name).suffix.lower()
            if suffix not in OFFICE | IMAGES | {'.pdf'}:
                raise HTTPException(422, 'Неподдерживаемое расширение')
            member_dir = root / str(index)
            member_dir.mkdir()
            # Формируем переносимое имя для файловой системы и ZIP.
            stem = ''.join(c if c.isalnum() or c in ' -_' else '_' for c in Path(name).stem[:80])
            source = member_dir / ('input-' + stem + suffix)
            size = 0
            with source.open('xb') as dst:
                while chunk := upload.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise HTTPException(413, 'Размер одного вложения превышает 20 МиБ')
                    dst.write(chunk)
            sources.append(source)
        single_pdf = merge or len(sources) == 1
        target = root / ('documents.pdf' if single_pdf else 'documents.zip')
        convert_files(sources, target, merge=merge, lang=lang, ocr=ocr, psm=psm, deskew=deskew)
        return FileResponse(target, filename=target.name, media_type='application/pdf' if single_pdf else 'application/zip',
                            background=BackgroundTask(folder.cleanup))
    except (OSError, ValueError) as exc:
        folder.cleanup()
        raise HTTPException(422, str(exc)) from exc
    except BaseException:
        folder.cleanup()
        raise
