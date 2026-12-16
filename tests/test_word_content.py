"""Preserve original DOCX structure through visible text edits and recovery."""

from io import BytesIO
import tkinter as tk

from docx import Document
from docx.enum.text import WD_BREAK
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm
from PIL import Image
import pytest

from docforge.word_ui import WordEditorFrame
from docforge.word_workflow import set_paragraph_text


@pytest.fixture
def root(monkeypatch):
    try:
        window = tk.Tk()
    except tk.TclError:
        pytest.skip('Requires a display')
    monkeypatch.setattr('tkinter.messagebox.showerror', lambda title, message, **kw: pytest.fail(message))
    try:
        yield window
    finally:
        window.destroy()


def _link(paragraph, label):
    target = paragraph.part.relate_to('https://example.org/', RT.HYPERLINK, is_external=True)
    link = OxmlElement('w:hyperlink')
    link.set(qn('r:id'), target)
    paragraph._p.append(link)
    link.append(paragraph.add_run(label)._r)


def _open(root, path):
    editor = WordEditorFrame(root, path.with_suffix('.pdf'), existing_docx=path)
    editor.pack()
    root.update()
    return editor


def test_link_edit_round_trip_and_page_breaks(root, tmp_path):
    path = tmp_path / 'ссылки.docx'
    original = Document()
    paragraph = original.add_paragraph('План ')
    _link(paragraph, 'Важно')
    paragraph.add_run(' готов').bold = True
    paragraph = original.add_paragraph('До')
    paragraph.add_run().add_break(WD_BREAK.PAGE)
    paragraph.add_run('После')
    original.add_paragraph('Код')
    original.save(path)

    editor = _open(root, path)
    assert editor.text.get('1.0', '1.end') == 'План Важно готов'
    editor.text.replace('1.5', '1.10', 'Ссылка')
    editor.text.insert('2.end', ' правки')
    editor.text.mark_set('insert', '3.1')
    editor.page_break()
    assert editor.save_docx() == path
    document = Document(path)
    first, second, third = document.paragraphs
    assert first.text == 'План Ссылка готов'
    assert first.hyperlinks[0].text == 'Ссылка'
    assert first.hyperlinks[0].url == 'https://example.org/'
    assert first.runs[-1].bold
    assert second.text == 'ДоПосле правки'
    assert second._p.xpath('.//w:br[@w:type="page"]')
    assert third._p.xpath('.//w:br[@w:type="page"]')
    assert third._p.xpath('.//w:br/preceding::w:t[1]/text()') == ['К']
    assert third._p.xpath('.//w:br/following::w:t[1]/text()') == ['од']


def test_replace_text_at_both_sides_of_link():
    paragraph = Document().add_paragraph('До ')
    _link(paragraph, 'переход')
    paragraph.add_run(' после').italic = True
    set_paragraph_text(paragraph, 'Перед переход далее')
    assert paragraph.text == 'Перед переход далее'
    assert paragraph.hyperlinks[0].text == 'переход'
    assert paragraph.runs[-1].italic
    set_paragraph_text(paragraph, 'Перед переходом далее')
    assert paragraph.hyperlinks[0].text == 'переходом'


def test_cell_soft_break_and_final_paragraph_style(root, tmp_path):
    path = tmp_path / 'примечания.docx'
    document = Document()
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    cell.paragraphs[0].add_run('Сумма\nруб.')
    document.add_heading('Примечания', level=2)
    document.save(path)
    editor = _open(root, path)
    table = next(iter(editor._tables.values()))
    table.canvas.event_generate('<Button-1>', x=5, y=8)
    table.editor.replace('2.0', '2.end', 'рублей')
    table.commit()
    editor.text.delete('end-2c', 'end-1c')
    assert editor.save_docx() == path
    result = Document(path)
    cell = result.tables[0].cell(0, 0)
    assert len(cell.paragraphs) == 1
    assert cell.text == 'Сумма\nрублей'
    assert result.paragraphs[-1].style.name == 'Heading 2'


def test_table_fits_editor_and_wraps_measured_pdf_columns(root, tmp_path):
    path = tmp_path / 'смета.docx'
    document = Document()
    table = document.add_table(rows=2, cols=3)
    # Like pdf2docx, leave the grid uniform and store actual widths on cells.
    for row in table.rows:
        for cell, width in zip(row.cells, (3, 12, 4)):
            cell.width = Cm(width)
    long_text = 'Согласование комплектации и объёма выполненных работ. ' * 4
    table.cell(0, 1).text = long_text
    table.cell(1, 0).text = 'Итого'
    document.save(path)

    root.geometry('1050x650')
    editor = _open(root, path)
    editor.pack_configure(fill='both', expand=True)
    root.update()
    grid = next(iter(editor._tables.values()))
    wide_width = grid.canvas.winfo_width()
    wide_height = grid.edges[1] - grid.edges[0]
    assert wide_width > 700
    assert grid.columns[2] - grid.columns[1] > 3 * (grid.columns[1] - grid.columns[0])
    assert long_text in [
        grid.canvas.itemcget(i, 'text') for i in grid.canvas.find_all() if grid.canvas.type(i) == 'text'
    ]
    grid.canvas.event_generate('<Button-1>', x=12, y=grid.edges[1] + 4)
    assert grid.editor.get('1.0', 'end-1c') == 'Итого'
    grid.editor.insert('end-1c', ' по смете')
    root.geometry('720x600')
    root.update()
    assert grid.canvas.winfo_width() < wide_width
    assert grid.edges[1] - grid.edges[0] > wide_height
    grid.commit()
    assert editor.save_docx() == path
    assert Document(path).tables[0].cell(1, 0).text == 'Итого по смете'


def test_drawing_order_size_and_webp_insertion(root, tmp_path, monkeypatch):
    path = tmp_path / 'рисунки.docx'
    document = Document()
    run = document.add_paragraph().add_run('Слева')
    picture = BytesIO()
    Image.new('RGB', (128, 72), 'navy').save(picture, format='PNG')
    run.add_picture(picture, width=Cm(2))
    run.add_text('Справа')
    document.add_paragraph('Вставка')
    document.save(path)
    editor = _open(root, path)
    editor.text.insert('1.end', '!')
    added = tmp_path / 'вставка.webp'
    Image.new('RGB', (64, 56), 'orange').save(added, format='WEBP')
    monkeypatch.setattr('tkinter.filedialog.askopenfilename', lambda **kw: str(added))
    editor.text.mark_set('insert', '2.end')
    editor.insert_image()
    assert editor.save_docx() == path
    result = Document(path)
    assert len(result.inline_shapes) == 2
    assert result.inline_shapes[0].width == Cm(2)
    paragraph = result.paragraphs[0]
    assert paragraph._p.xpath('.//w:drawing/preceding::w:t[1]/text()') == ['Слева']
    assert paragraph._p.xpath('.//w:drawing/following::w:t[1]/text()') == ['Справа!']


def test_recover_deleted_external_copy_and_resolve_conflict(root, tmp_path, monkeypatch):
    path = tmp_path / 'внешняя копия.docx'
    doc = Document()
    doc.add_paragraph('Первый')
    doc.save(path)
    editor = _open(root, path)
    path.unlink()
    assert editor.working_stamp() is None
    editor.text.insert('1.end', ' проект')
    assert editor.save_docx() == path
    assert Document(path).paragraphs[0].text == 'Первый проект'

    external = Document(path)
    external.add_paragraph('Изменения в Word')
    external.save(path)
    editor.text.insert('1.end', ' 2')
    target = tmp_path / 'резерв.docx'
    monkeypatch.setattr('tkinter.filedialog.asksaveasfilename', lambda **kw: str(target))
    assert editor.save_copy() == target
    assert Document(target).paragraphs[0].text == 'Первый проект 2'
    assert Document(path).paragraphs[1].text == 'Изменения в Word'
