"""Recognize ruled PDF tables for the portable DOCX converter."""

from __future__ import annotations

from collections import Counter
import logging
from bisect import bisect_left

from docx.shared import Pt
import pymupdf as fitz

LOG = logging.getLogger(__name__)


def _letters(value):
    return Counter(c for c in value if not c.isspace())


def _inside(line, bounds):
    box = fitz.Rect(line['bbox'])
    return (box.tl + box.br) / 2 in bounds


def _cell_contents(table, blocks):
    rows = table.extract()
    content = ''.join(value for row in rows for value in row if value)
    box = fitz.Rect(table.bbox)
    # Only replace lines if table recognition accounted for every visible glyph.
    original = ''.join(
        span['text']
        for block in blocks
        for line in block.get('lines', ())
        if _inside(line, box)
        for span in line['spans']
    )
    if not content.strip() or _letters(content) != _letters(original):
        return None
    return rows


def page_blocks(page):
    """Preserve text and images outside each recognized grid, in reading order."""
    blocks = page.get_text('dict', sort=True).get('blocks', [])
    if page.rotation:
        return blocks
    try:
        if not page.get_drawings():
            return blocks
        grids = page.find_tables(strategy='lines_strict').tables
        tables = []
        for grid in grids:
            if grid.row_count < 2 or grid.col_count < 2:
                continue
            box = fitz.Rect(grid.bbox)
            if any(box.intersects(other['bbox']) for other in tables):
                continue
            columns = sorted({round(cell[0], 1) for cell in grid.cells})
            rows = sorted({round(cell[1], 1) for cell in grid.cells})
            if len(columns) != grid.col_count or len(rows) != grid.row_count:
                continue
            content = _cell_contents(grid, blocks)
            if content:
                columns.append(box.x1)
                rows.append(box.y1)
                tables.append(
                    {
                        'type': 'table',
                        'bbox': box,
                        'columns': columns,
                        'rows': rows,
                        'values': content,
                        'cells': grid.cells,
                    }
                )
    except (AttributeError, IndexError, ValueError, RuntimeError, TypeError) as exc:
        LOG.warning('Страница %s, распознавание таблиц: %s', page.number + 1, exc)
        return blocks
    if not tables:
        return blocks
    items = list(tables)
    for block in blocks:
        if block['type'] != 0:
            items.append(block)
            continue
        # A PDF block may include both a table and a caption or footer.
        lines = []
        for line in block['lines']:
            if any(_inside(line, table['bbox']) for table in tables):
                if lines:
                    items.append(dict(block, lines=lines, bbox=lines[0]['bbox']))
                    lines = []
            else:
                lines.append(line)
        if lines:
            items.append(dict(block, lines=lines, bbox=lines[0]['bbox']))
    return sorted(items, key=lambda item: (item['bbox'][1], item['bbox'][0]))


def append_table(document, block):
    columns, rows = block['columns'], block['rows']
    count = len(columns) - 1
    table = document.add_table(rows=len(rows) - 1, cols=count)
    table.style = 'Table Grid'
    table.autofit = False
    section = document.sections[-1]
    available = section.page_width.pt - section.left_margin.pt - section.right_margin.pt
    scale = min(1, available / (columns[-1] - columns[0]))
    cells = [row.cells for row in table.rows]
    for i, column in enumerate(table.columns):
        column.width = Pt((columns[i + 1] - columns[i]) * scale)
        for row in cells:
            row[i].width = column.width
    for x0, y0, x1, y1 in block['cells']:
        row = bisect_left(rows, round(y0, 1))
        col = bisect_left(columns, round(x0, 1))
        end_row = bisect_left(rows, y1 - 0.2) - 1
        end_col = bisect_left(columns, x1 - 0.2) - 1
        cell = cells[row][col]
        if end_col > col or end_row > row:
            cell = cell.merge(cells[end_row][end_col])
        cell.text = block['values'][row][col] or ''
        for paragraph in cell.paragraphs:
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.space_before = Pt(0)
