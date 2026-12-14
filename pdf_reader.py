"""Synchronous, text-only PDF inspection. Call from a single thread (PDFium)."""

from math import isfinite

import pypdfium2 as pdf
from pypdfium2 import raw

_LIMIT = 12_000
_TRUNCATED = (
    "\n[Truncated. Retry with a smaller box=[left, bottom, right, top] in points.]"
)


def _callouts(text, x0, y0, box):
    left, bottom, right, top = box
    chars = []
    for i in range(text.count_chars()):
        code = raw.FPDFText_GetUnicode(text, i)
        char = (
            chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else "�"
        )
        # PDFium inserts whitespace even between distant labels on the same row.
        if char.isprintable() and not (
            char.isspace() and raw.FPDFText_IsGenerated(text, i)
        ):
            x1, y1, x2, y2 = text.get_charbox(i)
            x1, y1, x2, y2 = x1 - x0, y1 - y0, x2 - x0, y2 - y0
            if left <= (x1 + x2) / 2 <= right and bottom <= (y1 + y2) / 2 <= top:
                if not chars:
                    bounds = [x1, y1, x2, y2]
                else:
                    bounds = [
                        min(bounds[0], x1),
                        min(bounds[1], y1),
                        max(bounds[2], x2),
                        max(bounds[3], y2),
                    ]
                chars.append(char)
                if len(chars) < _LIMIT:
                    continue
        if chars:
            yield bounds, "".join(chars).strip()
            chars = []
    if chars:
        yield bounds, "".join(chars).strip()


def read_pdf(
    data: bytes, path: str, page: int = 1, box: list[float] | None = None
) -> str:
    """Return embedded text in unrotated, visible-page coordinates. Path is a label only."""
    if not isinstance(data, bytes) or not data:
        raise ValueError("Expected non-empty PDF bytes")
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Expected a non-empty PDF path")
    if type(page) is not int or page < 1:
        raise ValueError("Page must be a positive integer (1-based)")
    try:
        with pdf.PdfDocument(data) as doc:
            count = len(doc)
            if page > count:
                raise ValueError(f"Page out of range: expected 1 to {count}")
            sheet = doc[page - 1]
            x0, y0, x1, y1 = sheet.get_bbox()
            width, height = x1 - x0, y1 - y0
            if not all(isfinite(n) and n > 0 for n in (width, height)):
                raise ValueError("Invalid PDF page dimensions")
            if box is None:
                box = [0, 0, width, height]
            if not (
                isinstance(box, list)
                and len(box) == 4
                and all(type(n) in (int, float) for n in box)
                and 0 <= box[0] < box[2] <= width
                and 0 <= box[1] < box[3] <= height
            ):
                raise ValueError(
                    f"Expected box=[left, bottom, right, top] with positive area "
                    f"inside the {width} x {height} pt page"
                )

            label = repr(path)
            if len(label) > 1024:
                label = label[:1024] + "… [path truncated]"
            header = (
                f"PDF {label} | page {page}/{count} | {width} x {height} pt | box={box}\n"
                f"Unrotated page (display rotation {sheet.get_rotation()}°); "
                "[left, bottom, right, top] pt from bottom-left. "
                "Embedded text by glyph center; no OCR."
            )
            result = header
            for bounds, value in _callouts(sheet.get_textpage(), x0, y0, box):
                if not value:
                    continue
                result += f"\n{[round(n, 2) for n in bounds]} {value}"
                if len(result) > _LIMIT:
                    prefix = result[: _LIMIT - len(_TRUNCATED)]
                    complete = prefix.rsplit("\n", 1)[0]
                    return (prefix if complete == header else complete) + _TRUNCATED
            if result == header:
                return header + "\nNo extractable text in this region."
            return result
    except pdf.PdfiumError as exc:
        raise ValueError(f"Cannot read PDF: {exc}") from exc
