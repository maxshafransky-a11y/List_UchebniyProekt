"""Preserve ruled PDF table geometry and text outside the tables, in reading order."""
from pathlib import Path
import re

import pdfplumber


def _split_merged_row(page, layout, cells):
    """Use printed position and quantity coordinates to split a vertically merged cell."""
    codes = cells[0].splitlines()
    if sum(bool(re.fullmatch(r"\d+(?:\.\d+)+", code)) for code in codes) < 2 or len(set(codes)) != len(codes):
        return [(layout.bbox, cells)]
    if not all(re.fullmatch(r"\d+(?:\.\d+)*", code) for code in codes):
        return [(layout.bbox, cells)]
    columns = [page.crop(box).extract_text_lines(return_chars=False) if box else [] for box in layout.cells]
    anchors = columns[0]
    if [line["text"] for line in anchors] != codes:
        return [(layout.bbox, cells)]
    def center(line):
        return (line["top"] + line["bottom"]) / 2

    centers = [center(line) for line in anchors]
    # Require another column to corroborate multiple rows. This rejects numbered prose.
    numeric_lines = [
        lines for lines in columns[1:] if len(lines) >= 2 and all(
            re.fullmatch(r"\d(?:[\d ,.]*\d)?", line["text"].strip())
            and any(abs(center(line) - value) <= 2 for value in centers)
            for line in lines)
    ]
    if not numeric_lines:
        return [(layout.bbox, cells)]
    left, top, right, bottom = layout.bbox
    cuts = [top]
    for i, (upper, lower) in enumerate(zip(centers, centers[1:]), 1):
        cut = (upper + lower) / 2
        if any(abs(center(line) - lower) <= 1 for line in columns[1]):
            # The next item starts on its code's baseline. Keep earlier wrapped text with the previous item.
            cut = max(cut, lower - 2)
        elif codes[i].startswith(codes[i - 1] + "."):
            # A section may have its own wrapped description before its first item.
            height = anchors[i]["bottom"] - anchors[i]["top"]
            cut = max(cut, lower - 0.75 * height)
        cuts.append(cut)
    cuts.append(bottom)
    return [
        ((left, start, right, stop), [
            "\n".join(line["text"] for line in lines if start <= center(line) < stop)
            for lines in columns])
        for start, stop in zip(cuts, cuts[1:])
    ]


def _page_rows(page, name, previous):
    items = []
    exclusion = []
    last_numbered = None
    for table_number, table in enumerate(sorted(page.find_tables(), key=lambda t: (t.bbox[1], t.bbox[0], -t.bbox[3])), 1):
        box = table.bbox
        if any(a <= box[0] + 1 and b <= box[1] + 1 and c >= box[2] - 1 and d >= box[3] - 1
               for a, b, c, d in exclusion):
            continue
        values = table.extract()
        if len(values) < 2 or max((len(row) for row in values), default=0) < 2:
            continue
        if not any(any((cell or '').strip() for cell in row) for row in values):
            continue
        exclusion.append(table.bbox)
        split_rows = (
            (layout, bbox, cells)
            for layout, row in zip(table.rows, values)
            for bbox, cells in _split_merged_row(page, layout, [
                "\n".join(" ".join(line.split()) for line in (cell or "").splitlines()).strip() for cell in row
            ])
        )
        for row_number, (layout, bbox, cells) in enumerate(split_rows, 1):
            if not any(cells):
                continue
            source = {"file": name, "page": page.page_number, "table": table_number,
                      "row": row_number, "bbox": list(bbox), "cell_bounds": [[c[0], c[2]] if c else None for c in layout.cells]}
            if (previous and row_number == 1 and len(cells) >= 3 and abs(previous[2] - page.width) < 1
                    and cells[1] and not any(cells[:1] + cells[2:]) and layout.cells[1]
                    and abs(previous[1][1][0] - layout.cells[1][0]) < 2
                    and abs(previous[1][1][1] - layout.cells[1][2]) < 2):
                source["continues"] = previous[3]
            items.append((bbox[1], bbox[0], {"source": source, "text": "\t".join(cells), "cells": cells}))
            item_number = int(cells[0]) if cells[0].isdecimal() else None
            has_quantity = len(cells) >= 4 and cells[1] and cells[2] and cells[3].replace(".", "").isdigit()
            if len(cells) > 2 and (item_number is not None or has_quantity) and all(layout.cells[:3]):
                columns = [(c[0], c[2]) if c else (0, 0) for c in layout.cells]
                anchor = {"page": page.page_number, "table": table_number, "row": row_number}
                if item_number is not None:
                    anchor["number"] = cells[0]
                last_numbered = (item_number, columns, page.width, anchor)

    def outside_tables(obj):
        if obj.get("object_type") != "char":
            return False
        x = (obj["x0"] + obj["x1"]) / 2
        y = (obj["top"] + obj["bottom"]) / 2
        return not any(left <= x < right and top <= y < bottom for left, top, right, bottom in exclusion)

    lines = page.filter(outside_tables).extract_text_lines(return_chars=False) if exclusion else page.extract_text_lines(return_chars=False)
    for index, line in enumerate(lines, 1):
        if line["text"].strip():
            bbox = [line[k] for k in ("x0", "top", "x1", "bottom")]
            source = {"file": name, "page": page.page_number, "row": index, "bbox": bbox}
            row = {"source": source, "text": line["text"]}
            # A page break can remove the upper border of the first continuation row.
            # Recover only its expected ordinal, using column boundaries from the previous page.
            if (previous and previous[0] is not None and abs(page.width - previous[2]) < 1 and
                    line["text"].split(maxsplit=1)[0] == str(previous[0] + 1) and
                    (not exclusion or bbox[3] <= min(box[1] for box in exclusion) + 1)):
                words = page.crop(tuple(bbox)).extract_words()
                cells = [" ".join(w["text"] for w in words if left <= (w["x0"] + w["x1"]) / 2 < right)
                         for left, right in previous[1]]
                if cells[0] == str(previous[0] + 1) and sum(bool(c) for c in cells) >= 3:
                    # Require every source word to belong to one of these columns.
                    if "".join("".join(cells).split()) == "".join(line["text"].split()):
                        row.update(cells=cells, text="\t".join(cells))
                        source.update(continuation=True, cell_bounds=[list(bounds) for bounds in previous[1]])
                        previous = None
            items.append((bbox[1], bbox[0], row))
    return [item for _, _, item in sorted(items, key=lambda item: item[:2])], last_numbered


def read_pdf_grid(path):
    """Return all text rows if ruled tables exist, or [] to request the ordinary reader."""
    rows = []
    previous = None
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            page_rows, previous = _page_rows(page, Path(path).name, previous)
            rows.extend(page_rows)
            page.close()
    return rows if any("cells" in row for row in rows) else []


def _read_picture(render, number, page, box, name):
    import io
    import re
    import subprocess
    from local_ocr import find_tesseract, recognize_image

    image_page = render[number - 1]
    try:
        scale = min(3, 3400 / max(page.width, page.height))
        bitmap = image_page.render(scale=scale)
        try:
            picture = bitmap.to_pil().convert("L")
        finally:
            bitmap.close()
    finally:
        image_page.close()
    if box:
        picture = picture.crop(tuple(round(value * scale) for value in box))
    if picture.getextrema()[0] >= 250:
        return []

    def encode(image):
        data = io.BytesIO()
        image.save(data, format="PNG", dpi=(300, 300))
        return data.getvalue()

    png = encode(picture)
    tesseract = find_tesseract()
    if box and tesseract and picture.height > 1.6 * picture.width:
        # OCRmyPDF may decline a low-confidence turn for a narrow embedded table.
        try:
            osd = subprocess.run([tesseract, "stdin", "stdout", "--psm", "0"], input=png,
                                 capture_output=True, timeout=20)
            direction = re.search(rb"Rotate:\s*(90|180|270)\b", osd.stdout)
            if osd.returncode == 0 and direction:
                png = encode(picture.rotate(-int(direction[1]), expand=True))
        except (subprocess.TimeoutExpired, OSError):
            pass
    raw = recognize_image(png)
    with pdfplumber.open(io.BytesIO(raw)) as recognized:
        bounds = box or (0, 0, page.width, page.height)
        rows = recognized_rows(raw, recognized.pages[0], name, number, bounds, box)
    if not rows:
        raise ValueError("no OCR text")
    return rows


def recognized_rows(raw, page, name, number, bounds=None, image_bbox=None):
    from raster_grid import find_rows

    tables = []
    if page.images:
        try:
            tables = find_rows(raw, page)
        except (OSError, RuntimeError, ValueError):
            # A failed geometry pass must not discard the local OCR transcript.
            pass
    boxes = [layout.bbox for _, layout, _ in tables]

    def outside_table(char):
        if char.get("object_type") != "char":
            return False
        x = (char["x0"] + char["x1"]) / 2
        y = (char["top"] + char["bottom"]) / 2
        return not any(left <= x < right and top <= y < bottom for left, top, right, bottom in boxes)

    outside = page.filter(outside_table) if boxes else page
    items = [(line["top"], None, None, line["text"]) for line in outside.extract_text_lines(return_chars=False)]
    items.extend((layout.bbox[1], table, layout, cells) for table, layout, cells in tables)
    result = []
    for index, (_, table, layout, value) in enumerate(sorted(items, key=lambda item: item[0]), 1):
        source = {"file": name, "page": number, "row": index, "ocr": True}
        if image_bbox:
            source["image_bbox"] = list(image_bbox)
        if layout is None:
            result.append({"source": source, "text": value})
            continue
        source["table"] = table
        if bounds:
            left, top, right, bottom = bounds
            sx, sy = (right - left) / page.width, (bottom - top) / page.height
            if abs(sx / sy - 1) < 0.025:
                a, b, c, d = layout.bbox
                source["bbox"] = [left + a * sx, top + b * sy, left + c * sx, top + d * sy]
        result.append({"source": source, "text": "\t".join(value), "cells": value})
    return result


def prepare_pdf_card(path):
    """Read mixed pages independently; never discard other pages on an OCR failure."""
    import pypdfium2

    name = Path(path).name
    rows, warnings, previous = [], [], None
    with pdfplumber.open(path) as doc, pypdfium2.PdfDocument(str(path)) as render:
        for page in doc.pages:
            number = page.page_number
            try:
                extracted, previous = _page_rows(page, name, previous)
                rows.extend(extracted)
                if extracted:
                    boxes = [(im["x0"], im["top"], im["x1"], im["bottom"]) for im in page.images
                             if (im["x1"] - im["x0"]) * (im["bottom"] - im["top"]) > page.width * page.height * 0.08]
                else:
                    boxes = [None]
                for box in boxes:
                    if box and page.within_bbox(box, strict=False).extract_words():
                        warnings.append({"page": number, "message": f"Стр. {number}: проверьте изображение под текстовым слоем."})
                        continue
                    image_rows = _read_picture(render, number, page, box, name)
                    if image_rows:
                        rows.extend(image_rows)
                        warnings.append({"page": number, "message": f"Стр. {number}: значения получены через OCR, сверьте цифры и единицы с оригиналом."})
            except (ValueError, OSError, RuntimeError):
                warnings.append({"page": number, "message": f"Стр. {number}: не удалось прочитать часть страницы. Нужна ручная сверка."})
                previous = None
            finally:
                page.close()
    return {"text": "\n".join(row["text"] for row in rows), "rows": rows, "warnings": warnings}
