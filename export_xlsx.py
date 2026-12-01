"""Ручной экспорт CSV учебного API в новую книгу Excel."""

import argparse
import csv
from decimal import Decimal, InvalidOperation
from io import BytesIO
import math
from pathlib import Path
import sys

from openpyxl import Workbook


FIELDS = ['name', 'diameter_mm', 'wall_mm', 'steel_grade', 'quantity', 'unit', 'sku', 'gost', 'source']
NUMERIC_FIELDS = {'diameter_mm', 'wall_mm', 'quantity'}
FORM_FIELDS = [
    ['patient_name', 'birth_date', 'phone'],
    ['label', 'value', 'source'],
]


def export_csv(source, destination):
    destination = Path(destination)
    if destination.suffix.lower() != '.xlsx':
        raise ValueError('Путь результата должен оканчиваться на .xlsx')
    workbook = Workbook()
    sheet = workbook.active
    with Path(source).open(encoding='utf-8-sig', newline='') as file:
        reader = csv.DictReader(file, delimiter=';')
        if reader.fieldnames != FIELDS and reader.fieldnames not in FORM_FIELDS:
            raise ValueError('Заголовок CSV не соответствует формату ingest')
        fields = reader.fieldnames
        numeric_fields = NUMERIC_FIELDS if fields == FIELDS else set()
        sheet.append(fields)
        for index, row in enumerate(reader, 2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f'Неверное число полей в строке {index}')
            cells = []
            for field in fields:
                value = row[field]
                if field in numeric_fields:
                    try:
                        number = Decimal(value.replace(',', '.'))
                        if not number.is_finite():
                            raise InvalidOperation
                        value = float(number)
                        if not math.isfinite(value):
                            raise InvalidOperation
                    except (InvalidOperation, ValueError, OverflowError):
                        raise ValueError(f'Неверное число в строке {index}, поле {field}') from None
                elif fields != FIELDS and value.startswith("'") and value[1:].lstrip().startswith(("'", '=', '+', '-', '@', '\t', '\r')):
                    value = value[1:]
                cells.append(value)
            sheet.append(cells)
            for column, field in enumerate(fields, 1):
                if field not in numeric_fields:
                    sheet.cell(index, column).data_type = 's'
    result = BytesIO()
    workbook.save(result)
    with destination.open('xb') as file:
        file.write(result.getvalue())


def main():
    parser = argparse.ArgumentParser(description='Экспортировать CSV ingest в новую книгу XLSX')
    parser.add_argument('csv_file')
    parser.add_argument('xlsx_file')
    args = parser.parse_args()
    try:
        export_csv(args.csv_file, args.xlsx_file)
    except (OSError, ValueError) as exc:
        sys.stderr.buffer.write(f'Ошибка: {exc}\n'.encode('utf-8', errors='replace'))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
