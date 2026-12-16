"""Editable PDF -> DOCX -> PDF workflow.

An original PDF has no general-purpose editable paragraph structure.  This
module creates an *independent* DOCX working copy and exports a new PDF from
that copy.  It never draws replacement text over the source PDF, and never
writes back to the original document.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
import importlib.util
import os
import shutil
import subprocess
import tempfile

import pymupdf as fitz
from docx import Document
from docx.shared import Pt, Inches
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

from .core import ConversionError, native_office_convert, publish_file


def _simple_pdf_to_docx(source: Path, output: Path) -> None:
    """Extract editable text, ruled tables and images without pdf2docx.

    Preserve the actual reading order of text/image blocks, paragraphs, font
    emphasis, and explicit page breaks.  This does not promise original PDF
    positioning or recover raster-scanned text without OCR.
    """
    from .pdf_tables import append_table, page_blocks
    word = Document()
    inserted = False
    with fitz.open(source) as pdf:
        if pdf.needs_pass:
            raise ConversionError("PDF защищён паролем")
        if len(pdf) < 1:
            raise ConversionError("PDF не содержит страниц")
        section = word.sections[0]
        page = pdf[0]
        if 200 < page.rect.width < 2000 and 200 < page.rect.height < 2000:
            section.page_width = Pt(page.rect.width)
            section.page_height = Pt(page.rect.height)
        section.left_margin = Pt(36)
        section.right_margin = Pt(36)
        section.top_margin = Pt(40)
        section.bottom_margin = Pt(40)
        for page_number, page in enumerate(pdf):
            if page_number:
                word.add_page_break()
            for block in page_blocks(page):
                if block.get('type') == 'table':
                    append_table(word, block)
                    inserted = True
                    continue
                if block.get('type') == 1 and block.get('image'):
                    try:
                        data = bytes(block['image'])
                        width = min(max(0.7, (block['bbox'][2] - block['bbox'][0]) / 72),
                                    max(1, (page.rect.width - 72) / 72))
                        word.add_paragraph().add_run().add_picture(BytesIO(data), width=Inches(width))
                        inserted = True
                    except (OSError, ValueError, TypeError):
                        continue
                    continue
                if block.get('type') != 0:
                    continue
                p = None
                for line in block.get('lines', []):
                    spans = line.get('spans', [])
                    if not spans or not any(span.get('text', '').strip() for span in spans):
                        continue
                    if p is None:
                        p = word.add_paragraph()
                    elif p.runs:
                        p.add_run().add_break()
                    for span in spans:
                        text = span.get('text', '')
                        if not text:
                            continue
                        run = p.add_run(text)
                        run.bold = bool(span.get('flags', 0) & 16)
                        run.italic = bool(span.get('flags', 0) & 2)
                        run.font.size = Pt(max(6, min(float(span.get('size', 11)), 60)))
                        inserted |= bool(text.strip())
    if not inserted:
        raise ConversionError('В PDF нет извлекаемого текста или изображений. Для скана сначала выполните OCR.')
    word.save(output)


def make_editable_copy(source: str | Path, *, output: str | Path | None = None,
                       use_layout_converter: bool = True) -> Path:
    """Produce a unique standalone DOCX. Prefer pdf2docx layout conversion."""
    source = Path(source).expanduser().resolve()
    if not source.is_file() or source.suffix.lower() != '.pdf':
        raise ConversionError('Для редактирования выберите существующий PDF')
    destination = Path(output).expanduser().resolve() if output else source.with_name(source.stem + '_editable.docx')
    if destination.suffix.lower() != '.docx':
        raise ConversionError('Редактируемая копия должна иметь формат DOCX')
    if destination == source:
        raise ConversionError('Исходный PDF нельзя перезаписывать')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.docforge-word-', dir=destination.parent) as tmp:
        staged = Path(tmp) / 'document.docx'
        if use_layout_converter and importlib.util.find_spec('pdf2docx') is not None:
            converter = None
            try:
                from pdf2docx import Converter
                converter = Converter(str(source))
                converter.convert(str(staged), start=0, end=None)
                Document(staged)
            except Exception:
                staged.unlink(missing_ok=True)
            finally:
                if converter is not None:
                    converter.close()
        if not staged.exists():
            _simple_pdf_to_docx(source, staged)
            Document(staged)
        return publish_file(staged, destination)


def export_edited_pdf(docx_path: str | Path, *, output: str | Path | None = None) -> Path:
    """Return a new PDF rendered from edited document contents, never overlay."""
    docx_path = Path(docx_path).expanduser().resolve()
    if not docx_path.is_file() or docx_path.suffix.lower() != '.docx':
        raise ConversionError('Сначала сохраните редактируемый DOCX')
    dest = (Path(output).expanduser().resolve() if output else
            docx_path.with_name(docx_path.stem.removesuffix('_editable') + '_edited.pdf'))
    if dest.suffix.lower() != '.pdf':
        raise ConversionError('Результат должен быть PDF')
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.docforge-export-', dir=dest.parent) as tmp:
        staged = Path(tmp) / 'edited.pdf'
        native_office_convert(docx_path, 'pdf', staged)
        with fitz.open(staged) as pdf:
            if len(pdf) < 1:
                raise ConversionError('Экспортированный PDF пуст')
        return publish_file(staged, dest)


def open_in_word_processor(docx: str | Path) -> subprocess.Popen | None:
    """Open DOCX with an already available handler; not required for PDF export."""
    docx = Path(docx).resolve()
    if not docx.is_file():
        raise ConversionError('Редактируемая копия DOCX не найдена')
    if os.name == 'nt':
        # os.startfile uses the registered DOCX application if present.
        os.startfile(str(docx))  # type: ignore[attr-defined]
        return None
    import sys
    launcher = shutil.which('open' if sys.platform == 'darwin' else 'xdg-open')
    if not launcher:
        raise ConversionError('Не найдено приложение для открытия DOCX')
    return subprocess.Popen([launcher, str(docx)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def set_paragraph_text(paragraph, value):
    """Replace the changed text range, leaving other runs, drawings and fields intact."""
    representations = {qn('w:tab'): '\t', qn('w:br'): '\n', qn('w:cr'): '\n',
                       qn('w:noBreakHyphen'): '‑'}
    parts = []
    for node in paragraph._p.xpath('./w:r/* | ./w:hyperlink/w:r/*'):
        if node.tag == qn('w:t') and node.text:
            parts.append((node, node.text))
        elif node.tag in representations and node.get(qn('w:type')) in (None, 'textWrapping'):
            parts.append((node, representations[node.tag]))
    original = ''.join(text for _, text in parts)
    if not parts:
        if value:
            paragraph.add_run(value)
        return
    if value == original:
        return
    # Each unchanged character stays in its own XML node. In particular,
    # replacing two pieces of text around a link must not consume the link.
    owner = [i for i, (_, text) in enumerate(parts) for _ in text]
    fragments = [[] for _ in parts]
    for action, start, end, new_start, new_end in SequenceMatcher(None, original, value).get_opcodes():
        if action == 'equal':
            for position in range(start, end):
                fragments[owner[position]].append(original[position])
        elif action in ('replace', 'insert'):
            # At a run boundary the first replaced character owns the change.
            target = owner[min(start, len(owner) - 1)]
            if (action == 'insert' and 0 < start < len(original)
                    and original[start].isspace() and not original[start - 1].isspace()
                    and not value[new_start].isspace()):
                # Appending letters to a linked word keeps the entire word clickable.
                target = owner[start - 1]
            fragments[target].append(value[new_start:new_end])
    for (node, text), pieces in zip(parts, fragments):
        updated = ''.join(pieces)
        if updated == text:
            continue
        # Let python-docx encode tabs and line breaks as Word elements.
        run = OxmlElement('w:r')
        run.text = updated
        for child in list(run):
            node.addprevious(child)
        node.getparent().remove(node)


def replace_pdf_content(source: str | Path, old: str, new: str,
                        *, output: str | Path | None = None) -> Path:
    """Script-friendly real text replacement via a DOCX working copy.

    Match text across runs when necessary, including table cells.  This
    deliberately changes the DOCX content rather than overlaying PDF glyphs.
    """
    if not old:
        raise ConversionError('Для замены укажите непустой исходный текст')
    source = Path(source).expanduser().resolve()
    destination = Path(output).expanduser().resolve() if output else source.with_name(source.stem + '_edited.pdf')
    if destination == source:
        raise ConversionError('Исходный PDF нельзя перезаписывать')
    with tempfile.TemporaryDirectory(prefix='docforge-replace-') as tmp:
        working = make_editable_copy(source, output=Path(tmp)/'working.docx')
        document = Document(working)
        from docx.text.paragraph import Paragraph
        count = 0
        for element in document.element.body.xpath('.//w:p'):
            paragraph = Paragraph(element,document)
            value = paragraph.text
            if old in value:
                set_paragraph_text(paragraph,value.replace(old,new))
                count += value.count(old)
        if not count:
            raise ConversionError(f'Фрагмент «{old[:80]}» не найден в тексте PDF')
        document.save(working)
        return export_edited_pdf(working,output=destination)
