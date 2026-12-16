"""Word-style *content* editor for a DOCX working copy of a PDF.

Unlike PDF annotations, every edit changes document text and is compiled to
DOCX/PDF.  The separate working copy can also be edited in Редактор DOCX
for complex layouts not representable by the lightweight built-in editor.
"""
from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import shutil
import tempfile
from pathlib import Path
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.shared import Inches, Pt, RGBColor
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from docx.table import Table
from PIL import Image, ImageTk

from .word_table import WordTable
from .core import ConversionError, publish_file
from .word_workflow import make_editable_copy, export_edited_pdf, open_in_word_processor, set_paragraph_text

BG = '#f5f7fb'
PANEL = '#ffffff'
INSET = '#eef3fa'
FG = '#202a39'
MUTED = '#506174'
ACCENT = '#2459a9'


def _hex_rgb(value: str) -> RGBColor:
    value = value.lstrip('#')
    return RGBColor(*(int(value[p:p+2], 16) for p in (0, 2, 4)))


class WordEditorFrame(tk.Frame):
    """Rich text, document structure and DOCX/PDF export with live styling."""

    def __init__(self, parent, pdf: str | Path, *, existing_docx: Path | None = None,
                 embedded: bool = False):
        super().__init__(parent, bg=BG)
        self.embedded = embedded
        self._tables = {}
        self._resize_after = None
        self._paragraphs = {}
        self._contents = {}
        self._restyled = set()
        self.source = Path(pdf).resolve()
        self.working = existing_docx or make_editable_copy(self.source)
        self._images = {}
        self._links = {}
        self._image_refs: list[ImageTk.PhotoImage] = []
        self.modified = False
        self._known_mtime = None
        self.font_family = tk.StringVar(value='DejaVu Sans')
        self.font_size = tk.StringVar(value='12')
        self.para_style = tk.StringVar(value='Обычный текст')
        self.font_color = tk.StringVar(value='#172b49')
        self._build()
        self._load_docx()

    def _button(self, parent, text, command, *, primary=False):
        btn = tk.Button(parent,text=text,command=command,bg=ACCENT if primary else PANEL,
                        fg='white' if primary else FG,activebackground=INSET,activeforeground=FG,
                        bd=0,relief='flat',padx=8,pady=5,cursor='hand2',font=('TkDefaultFont',10))
        btn.pack(side='left',padx=2)
        return btn

    def populate_ribbon(self, ribbon, tab):
        if tab == 'Главная':
            for title,tag in [('Ж','bold'),('К','italic'),('Ч','underline')]:
                self._button(ribbon,title,lambda t=tag:self._style(t))
            for variable, choices, width, callback in (
                (self.font_family, ['DejaVu Sans','Liberation Sans','Liberation Serif','Arial','Times New Roman'],
                 15,lambda: self._style('family-'+self.font_family.get())),
                (self.font_size, ['9','10','11','12','14','16','18','20','24','28','36'],
                 4,lambda: self._style('size-'+self.font_size.get())),
                (self.para_style, ['Обычный текст','Заголовок 1','Заголовок 2','Заголовок 3'],
                 15,self._paragraph_style)):
                box = ttk.Combobox(ribbon,width=width,textvariable=variable,values=choices,state='readonly')
                box.pack(side='left',padx=3)
                box.bind('<<ComboboxSelected>>',lambda _,fn=callback:fn())
            self._button(ribbon,'• Список',lambda:self._prefix_lines('• '))
            self._button(ribbon,'1. Список',lambda:self._prefix_lines('1. '))
            self._button(ribbon,'Цвет…',self.choose_text_color)
        elif tab == 'Вставка':
            for title,action in [('Таблица',self.insert_table),('Изображение',self.insert_image),
                                 ('Разрыв страницы',self.page_break)]:
                self._button(ribbon,title,action)
        elif tab == 'Страницы':
            for title,tag in [('По левому краю','left'),('По центру','center'),('По правому краю','right')]:
                self._button(ribbon,title,lambda a=tag:self._style('align-'+a))
            self._button(ribbon,'Разрыв страницы',self.page_break)
        else:
            for title,action in [('Отменить',self.undo),('Вернуть',self.redo),
                                 ('Найти и заменить…',self.find_replace),('Сохранить DOCX…',self.save_copy)]:
                self._button(ribbon,title,action)
            self._button(ribbon,'Открыть в Word…',self.open_writer)
            self._button(ribbon,'Обновить',self.reload_from_disk)
            if not self.embedded:
                self._button(ribbon,'Экспорт PDF',self.export_pdf)

    def _build(self):
        if not self.embedded:
            nav = tk.Frame(self,bg=BG)
            nav.pack(fill='x')
            ribbon = tk.Frame(self,bg=PANEL,pady=5)
            ribbon.pack(fill='x')
            def tab(name):
                for child in ribbon.winfo_children():
                    child.destroy()
                self.populate_ribbon(ribbon,name)
            for name in ('Главная','Вставка','Страницы','Вид'):
                self._button(nav,name,lambda t=name:tab(t))
            tab('Главная')
        center = tk.Frame(self,bg='#e7eaef')
        center.pack(fill='both',expand=True)
        self.text = tk.Text(center, bg='#fffefd', fg='#1d2e4b', insertbackground='#1c4aa5',
                            selectbackground='#b5d2ff', selectforeground='#142c57',
                            wrap='word', undo=True, autoseparators=True, maxundo=120,
                            padx=44, pady=35, relief='flat', bd=0,
                            font=('DejaVu Sans',12), spacing1=3, spacing3=5)
        yscroll = tk.Scrollbar(center, command=self.text.yview)
        yscroll.pack(side='right', fill='y')
        self.text.pack(side='left', fill='both', expand=True, padx=20, pady=10)
        self.text.configure(yscrollcommand=yscroll.set)
        self.text.bind('<<Modified>>', self._on_modified)
        self.text.bind('<Configure>', self._resize_tables)
        self.text.bind('<Destroy>', self._cancel_table_resize)
        self.text.bind('<Control-b>', lambda e: (self._style('bold'),'break')[1])
        self.text.bind('<Control-i>', lambda e: (self._style('italic'),'break')[1])
        self.text.bind('<Control-u>', lambda e: (self._style('underline'),'break')[1])
        if not self.embedded:
            self.text.bind('<Control-s>', lambda e: (self.save_docx(),'break')[1])
        self.text.bind('<Control-f>', lambda e: (self.find_replace(),'break')[1])
        for tag in ('bold','italic','underline'):
            cfg = {'underline':True} if tag == 'underline' else {
                'font':('DejaVu Sans',12, tag)}
            self.text.tag_configure(tag, **cfg)
        for level, size in [('heading1',20),('heading2',16),('heading3',14)]:
            self.text.tag_configure(level,font=('DejaVu Sans',size,'bold'),foreground='#204f98',spacing1=11)
        for align, anchor in [('align-left','left'),('align-center','center'),('align-right','right')]:
            self.text.tag_configure(align, justify=anchor)
        for sz in [9,10,11,12,14,16,18,20,24,28,36]:
            self.text.tag_configure('size-'+str(sz),font=('DejaVu Sans',sz))
        for family in ['DejaVu Sans','Liberation Sans','Liberation Serif','Arial','Times New Roman']:
            self.text.tag_configure('family-'+family,font=(family,12))

        self.status = tk.Label(self,text='Готово к редактированию',bg=BG,fg=MUTED,
                               font=('DejaVu Sans',9),anchor='w')
        self.status.pack(fill='x',padx=11,pady=(2,4))

    def _on_modified(self, event):
        if self.text.edit_modified():
            self.modified = True
            self.text.edit_modified(False)

    def working_stamp(self) -> int | None:
        try:
            return self.working.stat().st_mtime_ns
        except FileNotFoundError:
            return None

    def _load_run(self, run, link):
        styles = [link] if link else []
        if run.bold:
            styles.append('bold')
        if run.italic:
            styles.append('italic')
        if run.underline:
            styles.append('underline')
        if run.font.size:
            styles.append('size-'+str(round(run.font.size.pt)))
        if run.font.name:
            styles.append('family-'+run.font.name)
        if run.font.color.rgb:
            color = '#'+str(run.font.color.rgb)
            self.text.tag_configure('color-'+color,foreground=color)
            styles.append('color-'+color)
        # A run can contain text both before and after the drawing.
        for node in run._r:
            if node.tag == qn('w:t'):
                self.text.insert('end-1c', node.text or '', tuple(styles))
            elif node.tag == qn('w:tab'):
                self.text.insert('end-1c', '\t', tuple(styles))
            elif node.tag == qn('w:noBreakHyphen'):
                self.text.insert('end-1c', '‑', tuple(styles))
            elif node.tag in (qn('w:br'), qn('w:cr')):
                if node.get(qn('w:type')) == 'page':
                    self.text.insert('end-1c', '\f', tuple(styles))
                else:
                    styles.append('soft-break')
                    self.text.insert('end-1c', '\n', tuple(styles))
                    styles.pop()
            elif node.tag in (qn('w:drawing'), qn('w:pict'), qn('w:object')):
                ids = node.xpath('.//a:blip/@r:embed') if node.tag == qn('w:drawing') else []
                part = run.part.related_parts.get(ids[0]) if ids else None
                self._insert_image_data(part.blob if part else b'', at='end-1c', drawing=node)

    def _load_docx(self):
        # Read before modifying widgets. The in-memory template also lets us recover
        # the user's open document if a working copy is moved or removed elsewhere.
        stamp = self.working.stat().st_mtime_ns
        data = self.working.read_bytes()
        document = Document(BytesIO(data))
        self._template = data
        for table in self._tables.values():
            table.destroy()
        self._tables.clear()
        self._paragraphs.clear()
        self._contents.clear()
        self._restyled.clear()
        self.text.delete('1.0','end')
        self._image_refs.clear()
        self._images.clear()
        self._links.clear()
        for item in document.iter_inner_content():
            if isinstance(item, Table):
                self._table_widget(item,'end-1c')
                self.text.insert('end-1c','\n')
                continue
            if not isinstance(item, Paragraph):
                continue
            start = self.text.index('end-1c')
            for content in item.iter_inner_content():
                if isinstance(content, Run):
                    self._load_run(content, None)
                else:
                    tag = 'link-'+str(len(self._links))
                    self._links[tag] = dict(content._hyperlink.attrib)
                    self.text.tag_configure(tag, foreground=ACCENT, underline=True)
                    for run in content.runs:
                        self._load_run(run, tag)
            end = self.text.index('end-1c')
            style = item.style.name if item.style is not None else ''
            if style.startswith('Heading'):
                level = style.rsplit(' ',1)[-1]
                if level in ('1','2','3'):
                    self.text.tag_add('heading'+level,start,end)
            if item.alignment == WD_ALIGN_PARAGRAPH.CENTER:
                self.text.tag_add('align-center',start,end)
            elif item.alignment == WD_ALIGN_PARAGRAPH.RIGHT:
                self.text.tag_add('align-right',start,end)
            source_tag = 'source-'+str(len(self._paragraphs))
            self._paragraphs[source_tag] = item
            self._contents[source_tag] = self._content_key(start, end)
            self.text.insert('end-1c','\n')
            self.text.tag_add(source_tag,start,'end-1c')
        self.text.edit_reset()
        self.modified=False
        self.text.edit_modified(False)
        self._known_mtime = stamp

    def _content_key(self, start, end):
        # The identity and position of drawings and page breaks matter even
        # when python-docx reports the same paragraph.text for both versions.
        return ''.join(value if kind == 'text' else '\0'+value+'\0'
                       for kind, value, _ in self.text.dump(start, end, text=True, image=True))

    def reload_from_disk(self):
        self.commit_cells()
        if (self.modified or self.text.edit_modified()) and not messagebox.askyesno('DocForge',
                'Есть несохранённые изменения. Загрузить DOCX с диска и потерять их?',parent=self):
            return
        try:
            self._load_docx()
        except Exception as exc:
            messagebox.showerror('Не удалось перечитать DOCX', str(exc), parent=self)
            return
        self.status.config(text='Содержимое обновлено из DOCX')

    def _insert_image_data(self, data: bytes, content_type: str = 'image/png', *,
                           at: str = 'insert', drawing=None):
        try:
            with Image.open(BytesIO(data)) as im:
                img = im.convert('RGBA')
                if drawing is None and im.format not in ('PNG','JPEG','BMP','GIF','TIFF'):
                    # python-docx cannot embed WebP directly.
                    converted = BytesIO()
                    img.save(converted, format='PNG')
                    data = converted.getvalue()
                img.thumbnail((410, 280), Image.Resampling.LANCZOS)
        except (OSError, ValueError):
            if drawing is None:
                raise ConversionError('Не удалось открыть выбранное изображение')
            # Retain original vector objects even without a bitmap preview.
            img = Image.new('RGB', (60, 36), '#d7e4f6')
        photo = ImageTk.PhotoImage(img, master=self.text)
        self._image_refs.append(photo)
        name = self.text.image_create(at,image=photo,padx=3,pady=5)
        self._images[name] = (data, drawing)
        return name

    def choose_text_color(self):
        chosen = colorchooser.askcolor(self.font_color.get(),parent=self,title='Цвет текста')[1]
        if chosen:
            self.font_color.set(chosen)
            self._style('color-'+chosen)

    def _style(self, tag: str):
        if tag.startswith('color-'):
            self.text.tag_configure(tag,foreground=tag[6:])
        try:
            start = self.text.index('sel.first')
            end = self.text.index('sel.last')
        except tk.TclError:
            start = self.text.index('insert linestart')
            end = self.text.index('insert lineend')
        self._restyled.update(t for t in self._paragraphs if self.text.tag_nextrange(t,start,end)
                              or t in self.text.tag_names(start))
        if tag.startswith(('align-', 'color-', 'family-', 'size-')):
            prefix = tag.split('-', 1)[0]+'-'
            for other in self.text.tag_names():
                if other.startswith(prefix):
                    self.text.tag_remove(other,start,end)
            self.text.tag_add(tag,start,end)
        elif tag in self.text.tag_names(start):
            self.text.tag_remove(tag,start,end)
        else:
            self.text.tag_add(tag,start,end)
        self.modified=True
        self.text.focus_set()

    def _paragraph_style(self):
        tags={'Заголовок 1':'heading1','Заголовок 2':'heading2','Заголовок 3':'heading3'}
        selection = self.para_style.get()
        self._restyled.update(t for t in self.text.tag_names('insert linestart') if t in self._paragraphs)
        for tag in ('heading1','heading2','heading3'):
            start=self.text.index('insert linestart')
            end=self.text.index('insert lineend')
            self.text.tag_remove(tag,start,end)
        if selection in tags:
            self._style(tags[selection])
        self.modified=True

    def _prefix_lines(self, prefix: str):
        try:
            start = self.text.index('sel.first linestart')
            end = self.text.index('sel.last lineend')
        except tk.TclError:
            start = self.text.index('insert linestart')
            end = self.text.index('insert lineend')
        count = int(end.split('.')[0]) - int(start.split('.')[0]) + 1
        line = start
        for n in range(count):
            if self.text.compare(line,'>=','end-1c'):
                break
            if self.text.get(line,self.text.index(f'{line} lineend')).strip():
                pre = f'{n+1}. ' if prefix.startswith('1.') else prefix
                self.text.insert(line,pre)
            line = self.text.index(f'{line} +1line linestart')
        self.modified=True

    def insert_image(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[('Изображение','*.png *.jpg *.jpeg *.webp')])
        if path:
            try:
                self._insert_image_data(Path(path).read_bytes())
                self.modified=True
            except (OSError, ConversionError) as exc:
                messagebox.showerror('Вставка изображения', str(exc), parent=self)

    def insert_table(self):
        columns=simpledialog.askinteger('Таблица','Количество столбцов (2–8)',initialvalue=3,minvalue=2,maxvalue=8,parent=self)
        if columns is None: return
        rows=simpledialog.askinteger('Таблица','Количество строк (1–30)',initialvalue=3,minvalue=1,maxvalue=30,parent=self)
        if rows is None: return
        table = Document().add_table(rows=rows,cols=columns)
        table.style = 'Table Grid'
        self.text.insert('insert','\n')
        self._table_widget(table,'insert')
        self.text.insert('insert','\n')
        self.modified = True

    def _table_widget(self, table, at):
        widget = WordTable(self.text,table,lambda:setattr(self,'modified',True))
        self.text.window_create(at,window=widget,pady=3)
        self._tables[str(widget)] = widget

    def _cancel_table_resize(self, _event):
        if self._resize_after is not None:
            self.text.after_cancel(self._resize_after)
            self._resize_after = None

    def _resize_tables(self, event):
        self._cancel_table_resize(event)
        if self._tables:
            self._resize_after = self.text.after_idle(self._fit_tables)

    def _fit_tables(self):
        self._resize_after = None
        for table in self._tables.values():
            if table.winfo_exists():
                table.draw()

    def commit_cells(self):
        for table in self._tables.values():
            table.commit()


    def page_break(self):
        self.text.insert('insert','\f')
        self.modified=True

    def find_replace(self):
        find=simpledialog.askstring('Найти','Какой текст найти?',parent=self)
        if not find: return
        repl=simpledialog.askstring('Заменить',f'Заменить «{find}» на:',parent=self)
        if repl is None: return
        positions = []
        start = '1.0'
        while True:
            match = self.text.search(find,start,stopindex='end-1c',exact=True)
            if not match:
                break
            end = self.text.index(f'{match}+{len(find)}c')
            if not self.text.dump(match,end,image=True,window=True):
                positions.append((match,end))
            start = end
        self.text.edit_separator()
        for start,end in reversed(positions):
            tags = tuple(t for t in self.text.tag_names(start) if t != 'sel')
            self.text.replace(start,end,repl,tags)
        self.text.edit_separator()
        count = len(positions)
        for _, name, _ in self.text.dump('1.0','end-1c',window=True):
            widget = self._tables[name]
            widget.commit()
            for element in widget.table._tbl.xpath('.//w:p'):
                paragraph = Paragraph(element,widget.table)
                value = paragraph.text
                if find in value:
                    count += value.count(find)
                    set_paragraph_text(paragraph,value.replace(find,repl))
            widget.draw()
        if count:
            self.modified = True
        self.status.config(text=f'Заменено совпадений: {count}')

    def undo(self):
        try:self.text.edit_undo()
        except tk.TclError:pass
    def redo(self):
        try:self.text.edit_redo()
        except tk.TclError:pass

    def _to_document(self) -> Document:
        """Save text/tags and embedded images to a genuine DOCX structure."""
        self.commit_cells()
        document = Document(BytesIO(self._template))
        body = document._element.body
        for child in list(body):
            if child.tag != qn('w:sectPr'):
                body.remove(child)
        paragraph = document.add_paragraph()
        # Tk's explicit line boundaries must not acquire Word's default after-spacing.
        paragraph.paragraph_format.space_after = Pt(0)
        paragraph.paragraph_format.space_before = Pt(0)
        tag_stack: set[str] = set()
        skip_table_break = False

        def push_text(chunk: str):
            if not chunk:return
            run=paragraph.add_run(chunk)
            run.bold = 'bold' in tag_stack
            run.italic = 'italic' in tag_stack
            run.underline = 'underline' in tag_stack
            for tag in tag_stack:
                if tag.startswith('size-'):
                    try:run.font.size=Pt(int(tag[5:]))
                    except (ValueError,TypeError):pass
                if tag.startswith('family-'):run.font.name=tag[7:]
                if tag.startswith('color-'):run.font.color.rgb=_hex_rgb(tag[6:])
                if tag in self._links:
                    link = OxmlElement('w:hyperlink')
                    link.attrib.update(self._links[tag])
                    paragraph._p.append(link)
                    link.append(run._r)

        line_number=1
        source_line=1
        def finish():
            nonlocal paragraph, line_number, source_line
            line_tags = set(self.text.tag_names(f'{line_number}.0')) | tag_stack
            source_tags = self.text.tag_names(f'{source_line}.0') + self.text.tag_names(f'{line_number}.end')
            ref = next((t for t in source_tags if t in self._paragraphs), None)
            if ref:
                original = self._paragraphs[ref]
                content = self._content_key(f'{source_line}.0', f'{line_number}.end')
                before = self._contents[ref]
                if ref not in self._restyled and content == before:
                    clone = deepcopy(original._p)
                    paragraph._p.getparent().replace(paragraph._p, clone)
                    paragraph = Paragraph(clone, document)
                    if '\n' in original.text and original.paragraph_format.space_after is None:
                        paragraph.paragraph_format.space_after = Pt(0)
                elif ref not in self._restyled and not any(mark in before+content for mark in ('\0', '\f')):
                    clone = deepcopy(original._p)
                    paragraph._p.getparent().replace(paragraph._p, clone)
                    paragraph = Paragraph(clone, document)
                    set_paragraph_text(paragraph,content)
                elif original._p.pPr is not None:
                    paragraph._p.replace(paragraph._p.pPr,deepcopy(original._p.pPr))
                    if ref in self._restyled and original.style.name.startswith('Heading'):
                        paragraph.style = 'Normal'
            for tag,level in (('heading1','Heading 1'),('heading2','Heading 2'),('heading3','Heading 3')):
                if tag in line_tags:
                    paragraph.style=level
                    break
            if 'align-center' in line_tags:
                paragraph.alignment=WD_ALIGN_PARAGRAPH.CENTER
            elif 'align-right' in line_tags:
                paragraph.alignment=WD_ALIGN_PARAGRAPH.RIGHT
            elif 'align-left' in line_tags:
                paragraph.alignment=WD_ALIGN_PARAGRAPH.LEFT
            source_line = line_number+1
            paragraph = document.add_paragraph()
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.space_before = Pt(0)
            line_number += 1

        # text.dump preserves selected character styles and embedded images.
        tokens = self.text.dump('1.0','end-1c',text=True,tag=True,image=True,window=True)
        for kind,value,index in tokens:
            if kind == 'tagon':
                tag_stack.add(value)
            elif kind == 'tagoff':
                tag_stack.discard(value)
            elif kind == 'window' and value in self._tables:
                if paragraph.text or paragraph._p.xpath('.//a:blip'):
                    finish()
                paragraph._p.addprevious(deepcopy(self._tables[value].table._tbl))
                skip_table_break = True
            elif kind == 'image':
                data,drawing = self._images[value]
                run = paragraph.add_run()
                if drawing is not None:
                    run._r.append(deepcopy(drawing))
                else:
                    picture = run.add_picture(BytesIO(data))
                    section = document.sections[-1]
                    width = (section.page_width or Inches(8.5)) - (section.left_margin or 0) - (section.right_margin or 0)
                    if picture.width > width > 0:
                        picture.height = round(picture.height * width / picture.width)
                        picture.width = width
            elif kind == 'text':
                if skip_table_break and value.startswith('\n'):
                    value = value[1:]
                    line_number += 1
                    source_line = line_number
                skip_table_break = False
                pieces=value.split('\n')
                for n,piece in enumerate(pieces):
                    if '\f' in piece:
                        before, *after=piece.split('\f')
                        if before:push_text(before)
                        for remaining in after:
                            paragraph.add_run().add_break(WD_BREAK.PAGE)
                            if remaining:push_text(remaining)
                    else:push_text(piece)
                    if n < len(pieces)-1:
                        if 'soft-break' in tag_stack:
                            paragraph.add_run().add_break()
                            line_number += 1
                        else:
                            finish()
        # A user can delete the final newline. The final run still needs the
        # same style and structure restoration as newline-terminated paragraphs.
        if paragraph._p.xpath('./w:r | ./w:hyperlink'):
            finish()
        # Remove only final empty paragraph (keep user blank lines).
        if paragraph.text == '' and not paragraph._p.xpath('./w:r | ./w:hyperlink'):
            document._element.body.remove(paragraph._p)
        # Convert adjacent | a | b | rows into one actual multirow Word table.
        pending=[]
        def flush_table():
            if not pending:
                return
            first = pending[0]
            records=[[v.strip() for v in p.text.strip().strip('|').split('|')] for p in pending]
            count=max(len(r) for r in records)
            table=document.add_table(rows=len(records),cols=count)
            table.style='Table Grid'
            for row, values in zip(table.rows, records):
                for cell,value in zip(row.cells,values):
                    cell.text=value
            first._p.addprevious(table._tbl)
            for p in pending:
                if p._p.getparent() is not None:
                    p._p.getparent().remove(p._p)
            pending.clear()
        for item in list(document.paragraphs):
            text=item.text.strip()
            if text.startswith('|') and text.endswith('|') and len(text.strip('|').split('|'))>1:
                pending.append(item)
            else:
                flush_table()
        flush_table()
        return document

    def save_docx(self) -> Path | None:
        try:
            self.commit_cells()
            stamp = self.working_stamp()
            if stamp is not None and stamp != self._known_mtime:
                raise ConversionError('DOCX изменён внешним редактором. Выберите «Сохранить DOCX…» для отдельной копии или «Обновить» для загрузки файла с диска.')
            if stamp is not None and not self.modified and not self.text.edit_modified():
                return self.working
            document = self._to_document()
            with tempfile.TemporaryDirectory(dir=self.working.parent) as tmp:
                staged = Path(tmp)/'working.docx'
                document.save(staged)
                if self.working_stamp() != stamp:
                    raise ConversionError('Файл изменился во время сохранения. Сохраните изменения в отдельной копии.')
                staged.replace(self.working)
            self._known_mtime=self.working.stat().st_mtime_ns
            self.text.edit_modified(False)
            self.modified=False
            self.status.config(text=f'Сохранена редактируемая копия: {self.working.name}')
            return self.working
        except Exception as exc:
            messagebox.showerror('DocForge · DOCX',str(exc),parent=self)
            return None

    def save_copy(self):
        path = filedialog.asksaveasfilename(parent=self,defaultextension='.docx',
            initialdir=self.source.parent,initialfile=self.source.stem+'_edited.docx',
            filetypes=[('Документ Word','*.docx')],confirmoverwrite=False)
        if not path:
            return None
        try:
            self.commit_cells()
            dest = Path(path)
            if dest.suffix.lower() != '.docx':
                raise ConversionError('Выберите файл с расширением .docx')
            with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
                staged = Path(tmp)/'copy.docx'
                if self.modified or self.text.edit_modified() or self.working_stamp() is None:
                    self._to_document().save(staged)
                else:
                    shutil.copyfile(self.working,staged)
                output = publish_file(staged,dest)
            self.status.configure(text=f'Сохранено в {output}')
            return output
        except Exception as exc:
            messagebox.showerror('Не удалось сохранить копию DOCX',str(exc),parent=self)
            return None

    def export_pdf(self) -> Path | None:
        # An externally edited DOCX is authoritative until reloaded. Do not
        # silently overwrite Writer's changes from the stale in-app document.
        try:
            self.commit_cells()
            if self.modified or self.text.edit_modified() or self.working_stamp() is None:
                if self.save_docx() is None:
                    return None
            path=export_edited_pdf(self.working)
            self.status.config(text=f'Новый PDF: {path.name}')
            return path
        except Exception as exc:
            messagebox.showerror('Не удалось экспортировать PDF',str(exc),parent=self)
            return None

    def open_writer(self):
        self.commit_cells()
        if self.embedded:
            copy = self.save_copy()
            if not copy:
                return
            self.working = copy
            self._known_mtime = copy.stat().st_mtime_ns
            self.modified = False
            self.text.edit_modified(False)
        elif self.modified and self.save_docx() is None:
            return
        try:
            open_in_word_processor(self.working)
            self.status.configure(text='После сохранения во внешнем редакторе нажмите «Обновить».')
        except Exception as exc:
            messagebox.showerror('Редактор DOCX',str(exc),parent=self)
