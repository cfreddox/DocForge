"""An editable table embedded in the text view, backed by its original Word cells."""

from __future__ import annotations

from itertools import accumulate
from statistics import median
import tkinter as tk
from tkinter import font as tkfont, ttk

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.table import _Cell

from .word_workflow import set_paragraph_text


class WordTable(tk.Frame):
    def __init__(self, parent, table, changed):
        super().__init__(parent, bg='white')
        self.table = table
        self.changed = changed
        self.editor = None
        self.font = tkfont.nametofont('TkTextFont')
        self.bold_font = self.font.copy()
        self.bold_font.configure(weight='bold')
        self.cells = {}
        for r, row in enumerate(table.rows):
            for col, cell in enumerate(row.cells, getattr(row, 'grid_cols_before', 0)):
                key = cell._tc
                if key in self.cells:
                    self.cells[key][2:] = [r + 1, max(col + 1, self.cells[key][3])]
                else:
                    self.cells[key] = [r, col, r + 1, col + 1]
        self.rows = len(table.rows)
        # pdf2docx can leave an equal-width table grid while supplying the
        # measured PDF widths on each cell. Ignore spans when measuring columns.
        measurements = [[] for _ in table.columns]
        for node, (_, col, _, col2) in self.cells.items():
            if col2 == col + 1 and node.width:
                measurements[col].append(node.width)
        self.widths = [
            median(values) if values else column.width or 1
            for values, column in zip(measurements, table.columns)
        ]
        self.canvas = tk.Canvas(self, bg='white', highlightthickness=0, bd=0)
        self.canvas.grid(sticky='nsew')
        self.vertical = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.horizontal = ttk.Scrollbar(self, orient='horizontal', command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vertical.set, xscrollcommand=self.horizontal.set)
        self.canvas.bind('<Button-1>', self._click)
        for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.canvas.bind(event, self._wheel)
        self.draw()

    def _wheel(self, event):
        direction = -1 if event.num == 4 or event.delta > 0 else 1
        first, last = self.canvas.yview()
        if (direction < 0 and first == 0) or (direction > 0 and last == 1):
            self.master.yview_scroll(direction * 2, 'units')
        else:
            self.canvas.yview_scroll(direction, 'units')
        return 'break'

    def draw(self):
        """Fit the text viewport and measure each wrapped cell before laying out rows."""
        c = self.canvas
        parent = self.master
        inset = int(parent['highlightthickness']) + int(parent['bd']) + 2
        width = max(
            120,
            (parent.winfo_width() if parent.winfo_width() > 1 else 640)
            - 2 * (int(parent['padx']) + inset)
            - self.vertical.winfo_reqwidth(),
        )
        height = max(100, parent.winfo_height() - 2 * int(parent['pady']) - 36)
        total = sum(self.widths) or 1
        widths = [max(48, (width - 4) * size / total) for size in self.widths]
        self.columns = list(accumulate(widths, initial=2))
        heights = [max(30, self.font.metrics('linespace') + 10)] * self.rows
        c.delete('cell')
        labels = {}
        for node, (row, col, row2, col2) in self.cells.items():
            left, right = self.columns[col], self.columns[col2]
            cell = _Cell(node, self.table)
            paragraph = cell.paragraphs[0]
            font = self.bold_font if paragraph.runs and paragraph.runs[0].bold else self.font
            x, anchor, alignment = left + 6, 'w', 'left'
            if paragraph.alignment == WD_ALIGN_PARAGRAPH.RIGHT:
                x, anchor, alignment = right - 6, 'e', 'right'
            elif paragraph.alignment == WD_ALIGN_PARAGRAPH.CENTER:
                x, anchor, alignment = (left + right) / 2, 'center', 'center'
            item = c.create_text(
                x,
                0,
                text=cell.text,
                anchor=anchor,
                font=font,
                justify=alignment,
                width=right - left - 12,
                fill='#233449',
                tags='cell',
            )
            labels[node] = item
            _, top, _, bottom = c.bbox(item)
            extra = bottom - top + 10 - sum(heights[row:row2])
            if extra > 0:
                heights[row2 - 1] += extra
        self.edges = list(accumulate(heights, initial=2))
        for node, (row, col, row2, col2) in self.cells.items():
            left, right = self.columns[col], self.columns[col2]
            top, bottom = self.edges[row], self.edges[row2]
            shade = node.xpath('./w:tcPr/w:shd/@w:fill')
            color = shade[0] if shade else ''
            background = 'white'
            if len(color) == 6 and all(ch in '0123456789ABCDEFabcdef' for ch in color):
                background = '#' + color
                red, green, blue = bytes.fromhex(color)
                if red * 0.3 + green * 0.59 + blue * 0.11 < 140:
                    c.itemconfigure(labels[node], fill='white')
            frame = c.create_rectangle(
                left, top, right, bottom, fill=background, outline='#b9c9dc', tags='cell'
            )
            c.tag_lower(frame, labels[node])
            c.move(labels[node], 0, (top + bottom) / 2)
            if self.editor is not None and node is self.cell._tc:
                c.coords('edit', left, top)
                c.itemconfigure('edit', width=right - left, height=bottom - top)
        c.tag_raise('edit')
        right, bottom = round(self.columns[-1] + 2), self.edges[-1] + 2
        c.configure(width=width, height=min(height, bottom), scrollregion=(0, 0, right, bottom))
        if bottom > height:
            self.vertical.grid(row=0, column=1, sticky='ns')
        else:
            self.vertical.grid_remove()
        if right > width:
            self.horizontal.grid(row=1, column=0, sticky='ew')
        else:
            self.horizontal.grid_remove()

    def _click(self, event):
        self.commit()
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        for node, (r, col, r2, col2) in self.cells.items():
            left, right = self.columns[col], self.columns[col2]
            top, bottom = self.edges[r], self.edges[r2]
            if left <= x < right and top <= y < bottom:
                self.cell = _Cell(node, self.table)
                self.editor = tk.Text(
                    self.canvas,
                    wrap='word',
                    font=self.font,
                    bd=1,
                    relief='solid',
                    padx=4,
                    pady=2,
                    undo=True,
                )
                self.editor.insert('1.0', self.cell.text)
                self.canvas.create_window(
                    left,
                    top,
                    anchor='nw',
                    width=right - left,
                    height=bottom - top,
                    window=self.editor,
                    tags='edit',
                )
                self.editor.focus_set()
                self.editor.bind('<FocusOut>', lambda _: self.commit())
                self.editor.bind('<Control-Return>', lambda _: self.commit())
                self.editor.bind('<Escape>', lambda _: self.commit(cancel=True))
                return

    def commit(self, cancel=False):
        if self.editor is None:
            return
        editor, self.editor = self.editor, None
        value = editor.get('1.0', 'end-1c')
        self.canvas.delete('edit')
        editor.destroy()
        if not cancel and value != self.cell.text:
            paragraphs = self.cell.paragraphs
            lines = value.split('\n')
            # A soft break already belongs to one paragraph. Preserve that
            # distinction from the newlines joining separate cell paragraphs.
            start = 0
            for i, paragraph in enumerate(paragraphs):
                end = start + paragraph.text.count('\n') + 1
                if i == len(paragraphs) - 1:
                    end = len(lines)
                updated = '\n'.join(lines[start:end])
                if paragraph.text != updated:
                    set_paragraph_text(paragraph, updated)
                start = end
            self.changed()
            self.draw()
        return 'break'
