"""Print layout, inline PDF editing and safe publication regressions."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pymupdf as fitz
import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from openpyxl import load_workbook
from PIL import Image

from docforge import core, word_layout
from docforge.pdf_session import PdfEditSession


def make_word_sample(folder):
    source = folder / 'Сводная таблица.docx'
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Cm(23), Cm(16)
    section.left_margin = section.right_margin = Cm(2)
    section.top_margin = section.bottom_margin = Cm(1.7)
    document.styles['Normal'].font.size = Pt(11)
    section.footer.paragraphs[0].text = 'Отдел планирования'
    document.add_heading('Сводная таблица', level=1)
    table = document.add_table(rows=24, cols=3)
    table.style = 'Table Grid'
    table.autofit = False
    for column, width in zip(table.columns, (3, 12, 4)):
        column.width = Cm(width)
        for cell in column.cells:
            cell.width = Cm(width)
    for cell, label in zip(table.rows[0].cells, ('Код', 'Описание работ', 'Сумма')):
        cell.text = label
        cell.paragraphs[0].runs[0].bold = True
        shade = OxmlElement('w:shd')
        shade.set(qn('w:fill'), 'DAE8F8')
        cell._tc.get_or_add_tcPr().append(shade)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement('w:tblHeader'))
    for i, row in enumerate(table.rows[1:], 1):
        a, b, c = row.cells
        a.text = f'К-{i:02}'
        b.text = f'Этап {i:02}. Проверка комплектации и согласование объёма работ.'
        c.text = f'{i * 1200:,}'.replace(',', ' ')
        c.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    table.cell(2, 0).merge(table.cell(3, 0)).text = 'Группа А'
    table.cell(5, 0).merge(table.cell(5, 1)).text = 'Промежуточный итог'
    table.cell(7, 1).add_table(rows=1, cols=1).cell(0, 0).text = 'Вложенный этап'
    document.save(source)
    return source


def test_table_print_layout_matches_reference_pages(tmp_path, monkeypatch):
    writer = shutil.which('soffice')
    if not writer:
        pytest.skip('Direct Writer reference export requires LibreOffice')
    monkeypatch.setattr(word_layout, '_word_available', lambda: False)
    src = make_word_sample(tmp_path)
    original = src.read_bytes()
    reference = tmp_path / 'reference'
    reference.mkdir()
    subprocess.run(
        [
            writer,
            '-env:UserInstallation=' + (tmp_path / 'reference-profile').as_uri(),
            '--headless',
            '--convert-to',
            'pdf:writer_pdf_Export',
            '--outdir',
            str(reference),
            str(src),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    with (
        fitz.open(core.convert(src, 'pdf')) as actual,
        fitz.open(reference / src.with_suffix('.pdf').name) as ref,
    ):
        assert actual.page_count == ref.page_count >= 2
        for page, expected in zip(actual, ref):
            assert page.rect == expected.rect
            assert 'Описание работ' in page.get_text()
            assert 'Отдел планирования' in page.get_text()
            assert page.get_pixmap().samples == expected.get_pixmap().samples
        assert 'Вложенный этап' in actual[0].get_text()
    assert src.read_bytes() == original


def test_portable_docx_export_with_tables(tmp_path, monkeypatch):
    src = make_word_sample(tmp_path)
    monkeypatch.setattr(word_layout, '_writer', lambda: None)
    monkeypatch.setattr(word_layout, '_word_available', lambda: False)
    with fitz.open(core.convert(src, 'pdf')) as actual:
        text = ''.join(p.get_text() for p in actual)
        for word in ('Код', 'Вложенный этап', 'Промежуточный итог', 'Этап 23'):
            assert word in text


def test_fallback_pdf_to_docx_recovers_a_real_grid(tmp_path):
    from docforge.word_workflow import make_editable_copy

    src = tmp_path / 'table.pdf'
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 45), 'Caption')
        for y in (70, 110, 150, 190):
            page.draw_line((40, y), (440, y))
        for x in (40, 440):
            page.draw_line((x, 70), (x, 190))
        page.draw_line((160, 110), (160, 190))
        for row, text in enumerate(('Merged', 'Apple', 'Pear')):
            page.insert_text((48, 96 + row * 40), text)
        page.insert_text((172, 136), '150')
        page.insert_text((172, 176), '450')
        page.insert_text((40, 220), 'After table')
        pdf.save(src)
    doc = Document(make_editable_copy(src, use_layout_converter=False))
    assert [p.text for p in doc.paragraphs] == ['Caption', 'After table']
    grid = doc.tables[0]
    assert grid.cell(0, 0)._tc is grid.cell(0, 1)._tc
    assert grid.cell(2, 1).text == '450'
    assert grid.columns[1].width > 2 * grid.columns[0].width


def make_pdf(folder, pages=2):
    source = folder / 'Смета.pdf'
    backing = BytesIO()
    Image.new('RGB', (16, 16), '#e4f0fa').save(backing, format='PNG')
    with fitz.open() as document:
        page = document.new_page(width=320, height=230)
        page.insert_image(fitz.Rect(18, 34, 297, 98), stream=backing.getvalue(), keep_proportion=False)
        page.draw_rect((18, 34, 297, 98), color=(0.1, 0.3, 0.5), width=1)
        page.insert_text((28, 62), 'Current value', fontsize=13, color=(0.1, 0.2, 0.3))
        page.insert_text((205, 62), 'TOTAL 120', fontsize=13)
        page.insert_link(
            {'kind': fitz.LINK_URI, 'from': fitz.Rect(26, 42, 110, 66), 'uri': 'https://example.org/'}
        )
        page.set_rotation(90)
        for i in range(1, pages):
            document.new_page().insert_text((48, 57), f'Page {i + 1}')
        document.save(source)
    return source


def test_edit_preserves_rotated_layout_link_graphics_and_history(tmp_path):
    source = make_pdf(tmp_path)
    original = source.read_bytes()
    session = PdfEditSession(source)
    try:
        box = session.doc[0].search_for('Current value')[0]
        point = (box.tl + box.br) / 2
        session.replace_text(0, point, 'Новая цена')
        assert session.dirty and session.can_undo
        assert session.undo() and not session.dirty
        assert session.redo() and session.dirty
        chosen = session.save()
        assert not session.dirty
        with fitz.open(chosen) as result:
            page = result[0]
            assert 'Новая цена' in page.get_text() and 'Current value' not in page.get_text()
            assert 'TOTAL 120' in page.get_text() and result[1].search_for('Page 2')
            assert page.rotation == 90 and page.get_images() and page.get_drawings()
            assert [link['uri'] for link in page.get_links()] == ['https://example.org/']
        assert session.undo() and session.dirty and session.redo() and not session.dirty
        session.add_text(1, 48, 100, 'Approved')
        assert session.save(chosen, update=True) == chosen
        with fitz.open(chosen) as result:
            assert result[1].search_for('Approved')
        assert source.read_bytes() == original
    finally:
        session.close()


def test_partial_batch_and_concurrent_names(tmp_path):
    a, b = (tmp_path / 'один.txt', tmp_path / 'два.txt')
    a.write_text('первый', encoding='utf-8')
    b.write_text('последний', encoding='utf-8')
    cmd = [
        sys.executable,
        '-m',
        'docforge',
        'convert',
        str(a),
        str(tmp_path / 'нет.txt'),
        str(b),
        '--to',
        'md',
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 1 and 'нет.txt' in result.stderr
    exported = [Path(s).read_text(encoding='utf-8') for s in result.stdout.splitlines()]
    assert len(exported) == 2 and 'первый' in exported[0] and 'последний' in exported[1]
    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(lambda _: core.convert(a, 'md'), range(6)))
    assert len(set(outputs)) == len(outputs)
    assert all(path.read_text(encoding='utf-8') == exported[0] for path in outputs)


def test_insert_pages_and_copy_history(tmp_path):
    source = make_pdf(tmp_path)
    session = PdfEditSession(source)
    try:
        assert session.insert_pages(0) == 1
        assert session.doc[1].rect == session.doc[0].rect
        assert not session.doc[1].get_text()
        assert session.insert_pages(1, source) == 2
        assert session.pages == 5
        assert 'Current value' in session.doc[2].get_text()
        assert session.undo() and session.pages == 3
        assert session.undo() and session.pages == 2 and not session.dirty
        assert session.redo() and session.redo()
        with fitz.open(session.save()) as result:
            assert len(result) == 5 and result[4].search_for('Page 2')
    finally:
        session.close()


@pytest.mark.parametrize('angle', [0, 90, 180, 270])
def test_text_must_fit_and_russian_search_ignores_case(tmp_path, angle):
    session = PdfEditSession(make_pdf(tmp_path))
    try:
        page = session.doc[0]
        page.set_rotation(angle)
        edge = fitz.Point(page.rect.width - 5, 28) * page.derotation_matrix
        with pytest.raises(core.ConversionError, match='за край'):
            session.add_text(0, *edge, 'Смета работ', rotate=angle)
        assert not session.dirty and not session.can_undo
        position = fitz.Point(30, 28) * page.derotation_matrix
        session.add_text(0, *position, 'Смета работ', rotate=angle)
        assert len(session.find_text(0, 'СМЕТА РАБОТ')) == 1
        assert len(session.find_text(0, 'смета')) == 1
    finally:
        session.close()


def test_word_mode_preparation_and_nonblocking_pdf_export(tmp_path, monkeypatch):
    import tkinter as tk
    import time
    from docforge.pdf_editor import PdfEditorWindow

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Requires a display')
    path = tmp_path / 'Проект.pdf'
    with fitz.open() as pdf:
        pdf.new_page().insert_text((50, 85), 'Original title')
        pdf.save(path)
    original = path.read_bytes()
    errors = []
    monkeypatch.setattr('tkinter.messagebox.showerror', lambda *args, **kwargs: errors.append(str(args)))
    root.report_callback_exception = lambda typ, value, tb: errors.append(str(value))
    window = PdfEditorWindow(root, path)
    try:
        root.update()
        window.start_text_mode()
        deadline = time.monotonic() + 40
        while not window._word_mode and not errors and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert not errors and window._word_mode, errors
        editor = window.word_editor
        start = editor.text.search('Original title', '1.0')
        assert start
        editor.text.replace(start, f'{start}+14c', 'Revised title')
        root.update()
        timer = []
        root.after(10, lambda: timer.append(window._exporting))
        assert window.pdf_mode(), errors
        assert timer == [True]
        assert 'Revised title' in window.session.doc[0].get_text()
        assert window.session.undo() and 'Original title' in window.session.doc[0].get_text()
        assert path.read_bytes() == original and not list(tmp_path.glob('*.docx'))
    finally:
        window._end_text_mode()
        window.session.close()
        root.destroy()


def test_csv_delimiter_bom_and_literal_cells(tmp_path):
    source = tmp_path / 'Смета.csv'
    source.write_text('Код;Формула;Название\r\n001;=1+2;"текст; внутри"\r\n', encoding='utf-16')
    book = load_workbook(core.convert(source, 'xlsx'))
    assert list(book.active.values)[1] == ('001', '=1+2', 'текст; внутри')
    assert book.active['B2'].data_type == 's'
    book.close()


def test_editor_mouse_search_save_and_lazy_previews(tmp_path, monkeypatch):
    import tkinter as tk
    import time
    from docforge.pdf_editor import PdfEditorWindow

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Requires a display')
    root.report_callback_exception = lambda typ, value, tb: pytest.fail(str(value))
    source = make_pdf(tmp_path, pages=80)
    window = PdfEditorWindow(root, source)
    try:
        root.update()
        window._draw_page()
        assert 0 < len(window._thumbs) < 15
        record = window.session.doc[0].search_for('Current value')[0]
        left, top, right, bottom = window._canvas_rect(record)
        x = round((left + right) / 2 - window.canvas.canvasx(0))
        y = round((top + bottom) / 2 - window.canvas.canvasy(0))
        for event in ('<ButtonPress-1>', '<ButtonRelease-1>'):
            window.canvas.event_generate(event, x=x, y=y)
        assert window._entry.get() == 'Current value'
        window._entry.delete(0, 'end')
        window._entry.insert(0, 'NEW VALUE')
        output = tmp_path / 'Готовый документ.pdf'
        monkeypatch.setattr('tkinter.filedialog.asksaveasfilename', lambda **_: str(output))
        assert window.save() == output and window._entry is None
        assert list(tmp_path.glob('*.docx')) == []
        window.show_search()
        window.query.set('Page 80')
        deadline = time.monotonic() + 10
        while window.page != 79 and time.monotonic() < deadline:
            root.update()
            time.sleep(0.005)
        assert window.page == 79 and window.hits
        window.hide_search()
        window.rotate()
        monkeypatch.setattr('tkinter.messagebox.askyesnocancel', lambda *_, **kw: None)
        window.close()
        assert root.winfo_exists() and window.session.dirty
        window.open_pdf(source)
        assert window.page == 79 and window.session.dirty
        assert window.save() == output
        with fitz.open(output) as saved:
            assert 'NEW VALUE' in saved[0].get_text()
            assert saved[-1].rotation == 90
    finally:
        window.session.close()
        root.destroy()


def test_closing_dashboard_cancels_worker_event_timer():
    import tkinter as tk
    from docforge.gui import AppHost

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Requires a display')
    before = set(root.tk.splitlist(root.tk.call('after', 'info')))
    AppHost(root)
    scheduled = set(root.tk.splitlist(root.tk.call('after', 'info'))) - before
    assert scheduled
    root.destroy()
    assert scheduled.isdisjoint(root.tk.splitlist(root.tk.call('after', 'info')))


def test_word_table_keeps_structure_when_editing_a_cell_and_surrounding_text(tmp_path):
    import tkinter as tk
    from docforge.word_ui import WordEditorFrame

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Requires a display')
    try:
        path = make_word_sample(tmp_path)
        editor = WordEditorFrame(root, path.with_suffix('.pdf'), existing_docx=path)
        editor.pack()
        root.update()
        widget = next(iter(editor._tables.values()))
        widget.canvas.event_generate('<Button-1>', x=15, y=15)
        assert widget.editor.get('1.0', 'end-1c') == 'Код'
        widget.editor.delete('1.0', 'end')
        widget.editor.insert('1.0', 'Артикул')
        widget.commit()
        editor.text.insert('1.0', 'Отчёт. ')
        assert editor.save_docx() == path
        reopened = Document(path)
        table = reopened.tables[0]
        assert table.cell(0, 0).text == 'Артикул'
        assert table.cell(2, 0)._tc is table.cell(3, 0)._tc
        assert table.cell(5, 0)._tc is table.cell(5, 1)._tc
        assert table.cell(7, 1).tables[0].cell(0, 0).text == 'Вложенный этап'
        assert table.rows[0]._tr.xpath('./w:trPr/w:tblHeader')
        assert 'Отдел планирования' in reopened.sections[0].footer.paragraphs[0].text
        assert reopened.paragraphs[0].text.startswith('Отчёт.')
    finally:
        root.destroy()
