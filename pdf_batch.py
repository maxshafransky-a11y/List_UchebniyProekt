"""Пакетное преобразование входящих файлов в один PDF или ZIP по порядку подачи."""
import argparse
import os
import sys
import tempfile
import zipfile
from pathlib import Path

from pypdf import PdfWriter
from searchable_pdf import make_searchable

MAX_FILES = 20
MAX_BYTES = 20 * 1024 * 1024


def convert_files(inputs, output, *, merge=False, **options):
    sources = [Path(path) for path in inputs]
    output = Path(output)
    if not 1 <= len(sources) <= MAX_FILES:
        raise ValueError('Укажите от 1 до 20 документов.')
    single_pdf = merge or len(sources) == 1
    suffix = '.pdf' if single_pdf else '.zip'
    if output.suffix.lower() != suffix:
        raise ValueError(f'Для этого режима нужен результат {suffix}.')
    if output.exists():
        raise FileExistsError(f'Файл уже существует: {output}')
    for source in sources:
        if not source.is_file() or not 0 < source.stat().st_size <= MAX_BYTES:
            raise ValueError(f'Нужен непустой файл до 20 МиБ: {source.name}')

    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        folder = Path(tmp)
        parts = []
        for index, source in enumerate(sources, start=1):
            part = folder / f'{index:02}.pdf'
            make_searchable(source, part, **options)
            parts.append(part)
        if len(parts) == 1:
            staged = parts[0]
        elif merge:
            staged = folder / 'merged.pdf'
            with PdfWriter() as writer:
                for part in parts:
                    writer.append(part)
                writer.write(staged)
        else:
            staged = folder / 'documents.zip'
            with zipfile.ZipFile(staged, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
                for index, (source, part) in enumerate(zip(sources, parts), start=1):
                    archive.write(part, f'{index:02}-{source.stem}.pdf')
        os.link(staged, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+')
    parser.add_argument('-o', '--output', required=True)
    parser.add_argument('--merge', action='store_true')
    parser.add_argument('--lang', default='eng+rus')
    parser.add_argument('--ocr', choices=['auto','force','off'], default='auto')
    parser.add_argument('--psm', type=int, choices=[3,4,6,11], default=3)
    parser.add_argument('--no-deskew', action='store_true')
    parser.add_argument('--soffice')
    args = parser.parse_args()
    try:
        path = convert_files(args.files, args.output, merge=args.merge, lang=args.lang, ocr=args.ocr,
                             psm=args.psm, deskew=not args.no_deskew, soffice=args.soffice)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
