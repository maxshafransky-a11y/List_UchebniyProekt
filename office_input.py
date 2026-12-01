"""Prepare Word and Excel text for an ingest request without sending it."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook


def read_docx(path, original_name):
    document = Document(path)
    rows = []
    paragraph_number = 0
    table_number = 0
    for child in document.element.body:
        if child.tag.endswith("}p"):
            paragraph_number += 1
            value = Paragraph(child, document).text.strip()
            if value:
                rows.append({"source": {"file": original_name, "paragraph": paragraph_number}, "text": value})
        elif child.tag.endswith("}tbl"):
            table_number += 1
            table = Table(child, document)
            for row_number, row in enumerate(table.rows, 1):
                values = [cell.text.strip() for cell in row.cells]
                if any(values):
                    rows.append({"source": {"file": original_name, "table": table_number, "row": row_number},
                                 "text": "\t".join(values)})
    return rows


def read_xlsx(path, original_name):
    book = load_workbook(path, read_only=True, data_only=False)
    cached_book = load_workbook(path, read_only=True, data_only=True)
    rows = []
    try:
        for sheet in book.worksheets:
            cached_sheet = cached_book[sheet.title]
            for row_number, (row, cached_row) in enumerate(zip(sheet.iter_rows(), cached_sheet.iter_rows()), 1):
                values = []
                for cell, cached_cell in zip(row, cached_row):
                    value = cached_cell.value if cell.data_type == "f" else cell.value
                    if cell.data_type == "f" and value is None:
                        values.append("[Формула: требуется ручная проверка]")
                    elif value is None:
                        values.append("")
                    elif (isinstance(value, (int, float)) and not isinstance(value, bool)
                          and value == int(value) and cell.number_format
                          and set(cell.number_format) == {"0"}):
                        values.append(str(int(value)).zfill(len(cell.number_format)))
                    else:
                        values.append(str(value))
                while values and not values[-1]:
                    values.pop()
                if any(value.strip() for value in values):
                    rows.append({"source": {"file": original_name, "sheet": sheet.title, "row": row_number},
                                 "text": "\t".join(values)})
    finally:
        book.close()
        cached_book.close()
    return rows


def prepare(path, soffice=None):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError("Файл не найден")
    suffix = path.suffix.lower()
    if suffix not in {".doc", ".docx", ".rtf", ".odt", ".xls", ".xlsx", ".ods"}:
        raise ValueError("Поддерживаются DOC, DOCX, RTF, ODT, XLS, XLSX и ODS")
    if suffix in {".doc", ".rtf", ".odt", ".xls", ".ods"}:
        executable = soffice or shutil.which("soffice")
        if not executable:
            raise ValueError("LibreOffice не найден: укажите путь через --soffice")
        target = "docx" if suffix in {".doc", ".rtf", ".odt"} else "xlsx"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            profile = (directory / "profile").as_uri()
            result = subprocess.run(
                [str(executable), f"-env:UserInstallation={profile}", "--headless", "--convert-to", target,
                 "--outdir", str(directory), str(path)],
                capture_output=True, timeout=60,
            )
            converted = directory / f"{path.stem}.{target}"
            if result.returncode != 0 or not converted.is_file():
                raise ValueError("LibreOffice не смог преобразовать файл")
            rows = read_docx(converted, path.name) if target == "docx" else read_xlsx(converted, path.name)
    else:
        rows = read_docx(path, path.name) if suffix == ".docx" else read_xlsx(path, path.name)
    if not rows:
        raise ValueError("В файле не найден текст для обработки")
    return {"text": "\n".join(row["text"] for row in rows), "rows": rows}


def main():
    parser = argparse.ArgumentParser(description="Подготовить текст Word или Excel для POST /ingest")
    parser.add_argument("file")
    parser.add_argument("--soffice", help="Путь к исполняемому файлу LibreOffice")
    args = parser.parse_args()
    try:
        data = prepare(args.file, args.soffice)
    except Exception as exc:
        sys.stderr.buffer.write((f"Ошибка: {exc}\n").encode("utf-8", errors="replace"))
        return 1
    sys.stdout.buffer.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
