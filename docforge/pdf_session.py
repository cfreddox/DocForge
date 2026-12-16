"""Undoable edits to the original page layout of a PDF."""

from __future__ import annotations

from contextlib import contextmanager
from collections import Counter
from dataclasses import dataclass
from hashlib import blake2b
import math
import os
import re
from pathlib import Path
import tempfile

import pymupdf as fitz
from PIL import Image

from .core import ConversionError, publish_file


def _rgb(value: str) -> tuple[float, float, float]:
    value = value.removeprefix('#')
    if len(value) != 6:
        raise ConversionError('Выберите цвет в формате #RRGGBB')
    return tuple(int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))


@dataclass(frozen=True)
class TextRun:
    text: str
    bounds: fitz.Rect
    origin: fitz.Point
    size: float
    color: int
    flags: int
    font: str
    direction: tuple[float, float]
    characters: tuple[fitz.Rect, ...]


def _font(flags: int = 0) -> fitz.Font:
    bold, italic = bool(flags & 16), bool(flags & 2)
    mono, serif = bool(flags & 8), bool(flags & 4)
    family = 'Mono' if mono else 'Serif' if serif else 'Sans'
    style = ('BoldItalic' if italic else 'Bold') if bold else ('Italic' if italic else 'Regular')
    windows = 'cour' if mono else 'times' if serif else 'arial'
    suffix = ('bi' if italic else 'bd') if bold else ('i' if italic else '')
    liberation = f'Liberation{family}-{style}.ttf'
    dejavu = 'DejaVu' + ('SansMono' if mono else family)
    slope = 'Italic' if serif and not mono else 'Oblique'
    variant = ('Bold' if bold else '') + (slope if italic else '')
    candidates = [
        Path(os.getenv('WINDIR', 'C:/Windows')) / 'Fonts' / f'{windows}{suffix}.ttf',
        Path('/usr/share/fonts/truetype/liberation2') / liberation,
        Path('/usr/share/fonts/truetype/liberation') / liberation,
        Path('/usr/share/fonts/truetype/dejavu') / (dejavu + ('-' + variant if variant else '') + '.ttf'),
    ]
    for path in candidates:
        if path.is_file():
            return fitz.Font(fontfile=str(path))
    return fitz.Font(fontname='cour' if mono else 'tiro' if serif else 'helv')


def _replacement_font(page, span, text):
    for xref, _, _, name, *_ in page.get_fonts():
        if name.split('+')[-1] != span.font.split('+')[-1]:
            continue
        try:
            data = page.parent.extract_font(xref)[3]
            if data:
                font = fitz.Font(fontbuffer=data)
                if all(font.has_glyph(ord(c)) for c in text if not c.isspace()):
                    return font
        except (RuntimeError, ValueError):
            continue
    return _font(span.flags)


class PdfEditSession:
    def __init__(self, source: str | Path):
        self.source = Path(source).expanduser().resolve()
        if not self.source.is_file() or self.source.suffix.lower() != '.pdf':
            raise ConversionError('Выберите существующий PDF-файл')
        try:
            self.doc = fitz.open(self.source)
        except Exception as exc:
            raise ConversionError(f'Не удалось открыть PDF: {exc}') from exc
        if self.doc.needs_pass or not self.doc.is_pdf or not self.doc.page_count:
            self.doc.close()
            raise ConversionError('Нужен PDF со страницами, доступный без пароля')
        self._undo: list[tuple[int, bytes]] = []
        self._redo: list[tuple[int, bytes]] = []
        self.revision = self._last_revision = self._saved_revision = 0
        self.saved_path: Path | None = None
        self._saved_stamp: tuple[int, int] | None = None

    @property
    def dirty(self) -> bool:
        return self.revision != self._saved_revision

    @property
    def pages(self) -> int:
        return len(self.doc)

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def _check(self, index: int) -> fitz.Page:
        if not 0 <= index < self.pages:
            raise ConversionError('Номер страницы вне диапазона')
        return self.doc[index]

    def _snapshot(self) -> tuple[int, bytes]:
        return self.revision, self.doc.tobytes()

    def _restore(self, snapshot: tuple[int, bytes]) -> None:
        revision, content = snapshot
        restored = fitz.open(stream=content, filetype='pdf')
        self.doc.close()
        self.doc = restored
        self.revision = revision

    @contextmanager
    def _edit(self):
        before = self._snapshot()
        try:
            yield
        except Exception:
            self._restore(before)
            raise
        self._undo.append(before)
        self._redo.clear()
        total = sum(len(data) for _, data in self._undo)
        while len(self._undo) > 1 and (len(self._undo) > 15 or total > 64 * 1024 * 1024):
            total -= len(self._undo.pop(0)[1])
        self._last_revision += 1
        self.revision = self._last_revision

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self._snapshot())
        self._restore(self._undo.pop())
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self._snapshot())
        self._restore(self._redo.pop())
        return True

    def text_at(self, index: int, point: fitz.Point) -> TextRun | None:
        page = self._check(index)
        blocks = page.get_text('rawdict', flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)[
            'blocks'
        ]
        matches = []
        for block in blocks:
            for line in block.get('lines', ()):
                for span in line['spans']:
                    bounds = fitz.Rect(span['bbox'])
                    if point in bounds:
                        chars = span['chars']
                        matches.append(
                            TextRun(
                                ''.join(c['c'] for c in chars),
                                bounds,
                                fitz.Point(span['origin']),
                                span['size'],
                                span['color'],
                                span['flags'],
                                span['font'],
                                tuple(line['dir']),
                                tuple(fitz.Rect(c['bbox']) for c in chars),
                            )
                        )
        return min(matches, key=lambda span: span.bounds.get_area(), default=None)

    def find_text(self, index: int, query: str) -> list[fitz.Rect]:
        """Match Cyrillic case insensitively as well as Latin text."""
        page = self._check(index)
        if not query.strip():
            return []
        if query.isascii():
            return page.search_for(query)
        flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
        pattern = re.compile(r'\s+'.join(re.escape(word) for word in query.split()), re.IGNORECASE)
        found = []
        for block in page.get_text('rawdict', flags=flags)['blocks']:
            for line in block.get('lines', ()):
                chars = [char for span in line['spans'] for char in span['chars']]
                value = ''.join(char['c'] for char in chars)
                for match in pattern.finditer(value):
                    box = fitz.Rect()
                    for char in chars[match.start() : match.end()]:
                        box |= fitz.Rect(char['bbox'])
                    found.append(box)
        return found or page.search_for(query)

    def replace_text(self, index: int, point: fitz.Point, replacement: str) -> None:
        span = self.text_at(index, point)
        if span is None:
            raise ConversionError('Здесь нет текстового слоя. Используйте инструмент «Надпись».')
        if replacement == span.text:
            return
        if '\n' in replacement or '\r' in replacement or span.direction != (1.0, 0.0):
            raise ConversionError('Для многострочного или повёрнутого текста откройте «Текстовый режим».')
        page = self._check(index)
        if any(page.annots(types=(fitz.PDF_ANNOT_REDACT,)) or ()):
            raise ConversionError('На странице есть неприменённые пометки удаления.')
        font = _replacement_font(page, span, replacement)
        width = font.text_length(replacement, fontsize=span.size)
        size = min(span.size, span.size * span.bounds.width / width) if width > 0 else span.size
        if size < span.size * 0.64:
            raise ConversionError(
                'Текст не помещается в строке. Сократите его или откройте «Текстовый режим».'
            )
        if any(not font.has_glyph(ord(c)) for c in replacement if not c.isspace()):
            raise ConversionError('Для части символов в выбранном шрифте нет начертаний.')
        # Only touch glyph interiors. Adjacent rows often have overlapping font bounds.
        probes = []
        for char in span.characters:
            if char.is_empty:
                continue
            x, y = (char.x0 + char.x1) / 2, (char.y0 + char.y1) / 2
            probes.append(fitz.Rect(x - 0.01, y - 0.01, x + 0.01, y + 0.01))
        if not probes:
            raise ConversionError('Не удалось определить границы символов')
        # Text edits keep link actions and their exact PDF coordinates, including
        # links to rotated pages. MuPDF redaction removes overlapping links.
        links = {
            xref: self.doc.xref_object(xref)
            for xref, kind, _ in page.annot_xrefs()
            if kind == fitz.PDF_ANNOT_LINK
        }
        kind, annotations = self.doc.xref_get_key(page.xref, 'Annots')
        if kind == 'xref':
            annotations = self.doc.xref_object(int(annotations.split()[0]))
        expected = Counter(c for c in page.get_text() if not c.isspace())
        expected.subtract(c for c in span.text if not c.isspace())
        with self._edit():
            for rect in probes:
                page.add_redact_annot(rect, fill=False, cross_out=False)
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
            page = self.doc[index]
            if Counter(c for c in page.get_text() if not c.isspace()) != expected:
                raise ConversionError('Границы символов пересекаются. Откройте «Текстовый режим».')
            missing = links.keys() - {item[0] for item in page.annot_xrefs()}
            if missing:
                for xref in missing:
                    self.doc.update_object(xref, links[xref])
                self.doc.xref_set_key(page.xref, 'Annots', annotations)
            if replacement:
                self._put_text(page, span.origin, replacement, font, size, fitz.sRGB_to_pdf(span.color))

    @staticmethod
    def _put_text(page, point, text, font, size, color, rotate=0):
        data = font.buffer
        name = 'DF' + blake2b(data, digest_size=8).hexdigest()
        page.insert_font(fontname=name, fontbuffer=data)
        page.insert_text(point, text, fontname=name, fontsize=size, color=color, rotate=rotate)

    def add_text(
        self,
        index: int,
        x: float,
        y: float,
        text: str,
        *,
        fontsize: float = 14,
        color: str = '#1d3762',
        rotate: int = 0,
    ) -> None:
        page = self._check(index)
        if not text.strip() or not 0 < fontsize <= 144:
            raise ConversionError('Введите текст и допустимый размер шрифта')
        if rotate % 90:
            raise ConversionError('Поворот текста должен быть кратным 90 градусам')
        font = _font()
        if any(not font.has_glyph(ord(c)) for c in text if not c.isspace()):
            raise ConversionError('Для части символов в выбранном шрифте нет начертаний.')
        lines = text.splitlines()
        width = max(font.text_length(line, fontsize=fontsize) for line in lines)
        line_height = font.ascender - font.descender
        box = fitz.Rect(
            0,
            -font.ascender * fontsize,
            width,
            ((len(lines) - 1) * line_height - font.descender) * fontsize,
        )
        box = box * fitz.Matrix(-rotate) + (x, y, x, y)
        if not box in (page.rect * page.derotation_matrix):
            raise ConversionError(
                'Надпись выходит за край страницы. Уменьшите шрифт или переместите начало текста.'
            )
        with self._edit():
            self._put_text(page, fitz.Point(x, y), text, font, fontsize, _rgb(color), rotate)

    def add_image(self, index: int, rect: fitz.Rect, image: str | Path, *, rotate: int = 0) -> None:
        page = self._check(index)
        if not Path(image).is_file() or rect.width < 3 or rect.height < 3:
            raise ConversionError('Выберите изображение и область на странице')
        with self._edit():
            page.insert_image(rect, filename=str(image), keep_proportion=True, rotate=rotate)

    def highlight(self, index: int, rect: fitz.Rect, *, color: str = '#ffe27a') -> None:
        page = self._check(index)
        if rect.width < 2 or rect.height < 2:
            raise ConversionError('Выделите область на странице')
        with self._edit():
            annot = page.add_rect_annot(rect)
            annot.set_colors(stroke=_rgb(color), fill=_rgb(color))
            annot.set_border(width=0)
            annot.set_opacity(0.32)
            annot.update()

    def redact(self, index: int, rect: fitz.Rect) -> None:
        page = self._check(index)
        if rect.width < 2 or rect.height < 2:
            raise ConversionError('Выделите область удаления')
        if any(page.annots(types=(fitz.PDF_ANNOT_REDACT,)) or ()):
            raise ConversionError('На странице есть неприменённые пометки удаления.')
        with self._edit():
            page.add_redact_annot(rect, fill=(1, 1, 1))
            page.apply_redactions()

    def draw_line(self, index, x1, y1, x2, y2, *, color='#2d89f7', width=2):
        page = self._check(index)
        with self._edit():
            page.draw_line((x1, y1), (x2, y2), color=_rgb(color), width=width)

    def rotate(self, index: int, degrees: int = 90) -> None:
        page = self._check(index)
        if degrees not in (-90, 90, 180, 270):
            raise ConversionError('Допустим поворот на 90, 180 или 270 градусов')
        with self._edit():
            page.set_rotation((page.rotation + degrees) % 360)

    def delete_page(self, index: int) -> None:
        self._check(index)
        if self.pages == 1:
            raise ConversionError('Нельзя удалить единственную страницу PDF')
        with self._edit():
            self.doc.delete_page(index)

    def insert_pages(self, index: int, source: Path | None = None) -> int:
        """Insert a blank sheet or the pages from another PDF after the current page."""
        rect = self._check(index).rect
        position = index + 1
        if source is None:
            with self._edit():
                self.doc.new_page(pno=position, width=rect.width, height=rect.height)
        else:
            document = PdfEditSession(source)
            try:
                with self._edit():
                    self.doc.insert_pdf(document.doc, start_at=position)
            finally:
                document.close()
        return position

    def move_page(self, index: int, direction: int) -> int:
        self._check(index)
        destination = index + direction
        if destination == index or not 0 <= destination < self.pages:
            return index
        with self._edit():
            # move_page inserts before its target. -1 appends after the final page.
            before = destination if destination < index else destination + 1
            self.doc.move_page(index, before if before < self.pages else -1)
        return destination

    def render(self, index: int, scale: float = 1.0) -> Image.Image:
        page = self._check(index)
        if not math.isfinite(scale) or not 0 < scale <= 3:
            raise ConversionError('Недопустимый масштаб')
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
        return Image.frombytes('RGB', (pix.width, pix.height), pix.samples)

    def apply_document(self, path: Path) -> None:
        """Treat a completed full-document text edit as one undoable change."""
        with self._edit():
            revised = fitz.open(stream=path.read_bytes(), filetype='pdf')
            if not revised.page_count:
                revised.close()
                raise ConversionError('Отредактированный документ пуст')
            self.doc.close()
            self.doc = revised

    def save(self, output: str | Path | None = None, *, update: bool = False) -> Path:
        chosen = (
            Path(output).expanduser().resolve()
            if output
            else self.source.with_name(self.source.stem + '_edited.pdf')
        )
        if chosen == self.source:
            raise ConversionError('Исходный PDF нельзя перезаписать. Сохраните новую копию.')
        if chosen.suffix.lower() != '.pdf':
            raise ConversionError('Выберите файл с расширением .pdf')
        chosen.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.docforge-save-', dir=chosen.parent) as tmp:
            staged = Path(tmp) / 'edited.pdf'
            self.doc.save(staged, garbage=4, deflate=True)
            with fitz.open(staged) as check:
                if check.page_count != self.pages:
                    raise ConversionError('Не удалось сохранить все страницы')
            if update and chosen == self.saved_path:
                if chosen.exists():
                    stat = chosen.stat()
                    if (stat.st_mtime_ns, stat.st_size) != self._saved_stamp:
                        raise ConversionError(
                            'Копия изменена другой программой. Выберите «Сохранить как…».'
                        )
                staged.replace(chosen)
            else:
                chosen = publish_file(staged, chosen)
        stat = chosen.stat()
        self._saved_stamp = stat.st_mtime_ns, stat.st_size
        self.saved_path = chosen
        self._saved_revision = self.revision
        return chosen

    def close(self) -> None:
        self.doc.close()
