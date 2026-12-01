"""Recover ruled table cells using page pixels and the local OCR text layer."""
import re

from PIL import Image
import pypdfium2


def find_rows(raw, page):
    # Render the OCR result itself, so pixels and word coordinates share rotation and deskew.
    with pypdfium2.PdfDocument(raw) as rendered:
        raster = rendered[page.page_number - 1]
        try:
            bitmap = raster.render(scale=min(2, 1400 / max(page.width, page.height)))
            try:
                image = bitmap.to_pil().convert('L').point(lambda value: 0 if value < 145 else 255)
            finally:
                bitmap.close()
        finally:
            raster.close()

    sx, sy = page.width / image.width, page.height / image.height

    def find_rules(axis_image, fraction, vertical):
        width, height = axis_image.size
        pixels = axis_image.tobytes()
        pattern = re.compile(rb'\x00{%d,}' % round(width * fraction))
        result = []
        for index in range(height):
            start = index * width
            for match in pattern.finditer(pixels, start, start + width):
                a, b = match.start() - start, match.end() - start
                x0, x1, top, bottom = (index, index, a, b) if vertical else (a, b, index, index)
                result.append(dict(object_type='line', x0=x0 * sx, x1=x1 * sx, top=top * sy,
                                   bottom=bottom * sy, width=(x1 - x0) * sx,
                                   height=(bottom - top) * sy, doctop=top * sy))
        return result

    horizontal = find_rules(image, 0.18, False)
    vertical = find_rules(image.transpose(Image.Transpose.TRANSPOSE), 0.033, True)
    if not (2 <= len(horizontal) <= 1000 and 2 <= len(vertical) <= 1000):
        return []
    settings = dict(vertical_strategy='explicit', horizontal_strategy='explicit',
                    explicit_horizontal_lines=horizontal, explicit_vertical_lines=vertical,
                    snap_tolerance=2)
    result = []
    for table_number, table in enumerate(page.find_tables(settings), 1):
        header = None
        for layout, values in zip(table.rows, table.extract()):
            cells = [(value or '').strip() for value in values]
            keys = [re.sub(r'[^\w]', '', cell.casefold()) for cell in cells]
            quantity = next((i for i, key in enumerate(keys) if key in {'qty', 'quantity', 'количество', 'колво'}), None)
            description = next((i for i, key in enumerate(keys) if key in {'article', 'description', 'item', 'name', 'описание', 'наименование'}), None)
            if quantity is not None and description is not None:
                # Recognition sometimes includes the adjacent ruled border in a header.
                cells = [cell.strip(' \t\r\n|[]') for cell in cells]
                header = (layout, cells, quantity, description)
                continue
            if header is None:
                continue
            header_layout, header_cells, qty, desc = header
            if not all(layout.cells[index] and header_layout.cells[index] and
                       abs(layout.cells[index][0] - header_layout.cells[index][0]) < 2 and
                       abs(layout.cells[index][2] - header_layout.cells[index][2]) < 2 for index in (qty, desc)):
                header = None
                continue
            if not cells[desc] or not re.fullmatch(r'\d(?:[\d ,.]*\d)?', cells[qty]):
                continue
            for index, title in enumerate(header_cells):
                if title.casefold() in {'unit', 'единица', 'ед.'}:
                    letters = cells[index].strip('| ').strip()
                    if letters.isalpha():
                        cells[index] = letters
            if not any(item[0] == table_number and item[1].bbox == header_layout.bbox for item in result):
                # Normalize the meaningfully recognized header without changing case or names elsewhere.
                header_cells[qty] = 'Количество' if 'кол' in header_cells[qty].casefold() else 'Quantity'
                result.append((table_number, header_layout, header_cells))
            result.append((table_number, layout, cells))
    return result
