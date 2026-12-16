"""DocForge PDF editor and its command-line editing entry point."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import tkinter as tk
from tkinter import colorchooser, filedialog, font as tkfont, messagebox, simpledialog, ttk

import pymupdf as fitz
from PIL import Image, ImageTk

from .core import ConversionError
from .editor_icons import ribbon_icon
from .pdf_session import PdfEditSession

BG = '#f5f7fb'
DESK = '#e7eaef'
TEXT = '#202a39'
MUTED = '#506174'
BORDER = '#d7dee8'
ACCENT = '#2459a9'
SLOT = 124
HINTS = {
    'edit': 'Щёлкните по тексту, чтобы изменить его',
    'cursor': 'Выделите фрагмент и нажмите Ctrl+C для копирования',
    'text': 'Щёлкните в месте для новой надписи',
    'image': 'Выделите место для изображения',
    'line': 'Проведите линию на странице',
    'highlight': 'Выделите область маркером',
    'redact': 'Выделите область для удаления текста и графики',
}


def _command():
    return [sys.executable] if getattr(sys, 'frozen', False) else [sys.executable, '-m', 'docforge']


def edit_pdf_script(
    source: str | Path,
    *,
    text: str | None = None,
    page: int = 1,
    x: float = 72,
    y: float = 72,
    rotate: int = 0,
    output: Path | None = None,
) -> Path:
    """Scriptable noninteractive editor for Nautilus/PowerShell workflows."""
    session = PdfEditSession(source)
    try:
        if text:
            session.add_text(page - 1, x, y, text)
        if rotate:
            session.rotate(page - 1, rotate)
        if not text and not rotate:
            raise ConversionError('Для пакетного редактирования укажите --text или --rotate')
        return session.save(output)
    finally:
        session.close()


class PdfEditorWindow:
    """Page editor with an on-document text field and a tabbed ribbon."""

    def __init__(self, root: tk.Tk, file: str | Path | None = None):
        self.root = root
        root.configure(bg=BG)
        root.geometry(f'{min(1220, root.winfo_screenwidth())}x{min(820, root.winfo_screenheight() - 70)}')
        root.minsize(720, 470)
        self.family = 'Segoe UI' if 'Segoe UI' in tkfont.families(root) else 'Liberation Sans'
        self.session = None
        self.page = 0
        self.scale = 1.0
        self.fit = 'page'
        self.tool = tk.StringVar(root, 'edit')
        self.font_size = tk.IntVar(root, 14)
        self.color = '#2459a9'
        self.marker = '#ffe16e'
        self.tab = 'Главная'
        self._tabs = {}
        self._tools = {}
        self._groups = []
        self._ribbon_job = None
        self._thumbs = {}
        self._thumb_job = self._resize_job = self._search_job = None
        self._preview = self._preview_key = None
        self._origin = fitz.Point(0, 0)
        self._start_at = self._entry = None
        self.query = tk.StringVar(root)
        self.hits = []
        self.hit = -1
        self._word_mode = False
        self.word_editor = self._work = self._job = self._job_timer = None
        self._word_stamp = None
        self._selection = None
        self._exporting = False
        self._icons = {}
        self._build()
        self._shortcuts()
        self._refresh()
        if file:
            self.open_pdf(Path(file))
        root.protocol('WM_DELETE_WINDOW', self.close)

    def label(self, parent, text='', *, size=10, bold=False, fg=TEXT, **kw):
        return tk.Label(
            parent,
            text=text,
            bg=parent['bg'],
            fg=fg,
            font=(self.family, size, 'bold' if bold else 'normal'),
            **kw,
        )

    def button(self, parent, text, command, *, primary=False, icon=None, large=False):
        bg = ACCENT if primary else parent['bg']
        fg = 'white' if primary else TEXT
        hover = '#194b94' if primary else '#e6edf7'
        button = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            bd=0,
            relief='flat',
            highlightthickness=0,
            font=(self.family, 10),
            padx=9,
            pady=5,
            cursor='hand2',
            takefocus=True,
        )
        if icon:
            size = max(16, round(self.root.winfo_fpixels('1p') * (16 if large else 12)))
            if (icon, size) not in self._icons:
                self._icons[icon, size] = ribbon_icon(self.root, icon, size)
            button.configure(
                image=self._icons[icon, size], compound='top' if large else 'left', padx=8, pady=4
            )
        button.bind('<Enter>', lambda _: button.configure(bg=hover))
        button.bind('<Leave>', lambda _: button.configure(bg=getattr(button, 'rest_color', bg)))
        return button

    def _build(self):
        title = tk.Frame(self.root, bg='#eef3fa')
        title.pack(fill='x')
        brand = tk.Label(title, text='D', bg=ACCENT, fg='white', font=(self.family, 15, 'bold'))
        icon = (
            Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent.parent))
            / 'assets'
            / 'docforge.png'
        )
        if icon.is_file():
            with Image.open(icon) as picture:
                self._app_icon = ImageTk.PhotoImage(
                    picture.resize((32, 32), Image.Resampling.LANCZOS), master=self.root
                )
            self.root.iconphoto(True, self._app_icon)
            brand.configure(image=self._app_icon, bg=title['bg'], bd=0)
        brand.pack(side='left', padx=(17, 7), pady=8)
        self.label(title, 'DocForge', bold=True, size=13).pack(side='left', padx=(0, 14))
        self.name = self.label(title, fg=MUTED, anchor='w')
        for text, action, primary, icon in [
            ('Сохранить', self.save, True, 'save'),
            ('Сохранить как…', self.save_as, False, None),
            ('Открыть…', self.open_dialog, False, 'folder'),
        ]:
            self.button(title, text, action, primary=primary, icon=icon).pack(side='right', padx=(4, 13))
        self.name.pack(side='left', fill='x', expand=True, padx=4)
        nav = tk.Frame(self.root, bg=BG)
        nav.pack(fill='x', padx=13)
        file_button = tk.Menubutton(
            nav,
            text='Файл',
            bg=BG,
            fg=TEXT,
            activebackground='#e6edf7',
            relief='flat',
            font=(self.family, 10),
            padx=9,
            pady=5,
        )
        file_menu = tk.Menu(file_button, tearoff=False)
        for label, action in [
            ('Открыть PDF…', self.open_dialog),
            ('Сохранить', self.save),
            ('Сохранить как…', self.save_as),
            ('Главное окно DocForge', self.home),
            ('Закрыть документ', self.close),
        ]:
            file_menu.add_command(label=label, command=action)
        file_button.configure(menu=file_menu)
        file_button.pack(side='left')
        for name in ('Главная', 'Вставка', 'Страницы', 'Вид'):
            group = tk.Frame(nav, bg=BG)
            group.pack(side='left', padx=(0, 3))
            tab_button = self.button(group, name, lambda n=name: self._tab(n))
            tab_button.pack()
            rule = tk.Frame(group, bg=BG, height=3)
            rule.pack(fill='x', padx=8)
            self._tabs[name] = (tab_button, rule)
        self.button(nav, 'Найти…', self.show_search, icon='search').pack(side='right', padx=3)
        self.ribbon = tk.Frame(
            self.root, height=76, bg='white', highlightbackground=BORDER, highlightthickness=1
        )
        self.ribbon.pack(fill='x', padx=12, pady=(4, 8))
        self.ribbon.bind('<Configure>', lambda _: self._arrange_groups())
        self.footer = tk.Frame(self.root, bg=BG)
        self.footer.pack(side='bottom', fill='x', padx=14, pady=4)
        self.page_status = self.label(self.footer, fg=MUTED, size=9)
        self.page_status.pack(side='left', padx=(0, 12))
        self.zoom_group = tk.Frame(self.footer, bg=BG)
        self.zoom_group.pack(side='right')
        self.zoom_status = self.button(self.zoom_group, '100%', lambda: self.set_fit('page'))
        self.button(self.zoom_group, '+', lambda: self.zoom(1.2)).pack(side='right')
        self.zoom_status.pack(side='right')
        self.button(self.zoom_group, '−', lambda: self.zoom(1 / 1.2)).pack(side='right')
        self.progress = ttk.Progressbar(self.footer, mode='indeterminate', length=118)
        self.status = self.label(self.footer, fg=MUTED, size=9, anchor='w')
        self.status.pack(side='left', fill='x', expand=True)
        self.searchbar = tk.Frame(self.root, bg=BG)
        self.label(self.searchbar, 'Поиск').pack(side='left', padx=8)
        self.search_entry = ttk.Entry(self.searchbar, textvariable=self.query, width=28)
        self.search_entry.pack(side='left')
        self.search_entry.bind('<Return>', lambda _: self._next_hit(1))
        self.search_entry.bind('<Shift-Return>', lambda _: self._next_hit(-1))
        self.search_entry.bind('<Escape>', lambda _: self.hide_search())
        self.query.trace_add('write', lambda *_: self._search())
        for title, action in [
            ('Назад', lambda: self._next_hit(-1)),
            ('Далее', lambda: self._next_hit(1)),
            ('Закрыть', self.hide_search),
        ]:
            self.button(self.searchbar, title, action).pack(side='left', padx=2)
        self.result = self.label(self.searchbar, fg=MUTED)
        self.result.pack(side='left', padx=8)
        self.body = tk.Frame(self.root, bg=BG)
        self.body.pack(fill='both', expand=True, padx=12)
        self.sidebar = tk.Frame(
            self.body, bg='white', width=157, highlightthickness=1, highlightbackground=BORDER
        )
        self.sidebar.pack(side='left', fill='y', padx=(0, 8))
        self.sidebar.pack_propagate(False)
        self.label(self.sidebar, 'Страницы', size=11, bold=True).pack(anchor='w', padx=13, pady=10)
        self.page_list = tk.Canvas(self.sidebar, width=136, bg='white', bd=0, highlightthickness=0)
        scroll = ttk.Scrollbar(self.sidebar, orient='vertical', command=self.page_list.yview)
        scroll.pack(side='right', fill='y')
        self.page_list.pack(fill='both', expand=True)

        def scrolled(first, last):
            scroll.set(first, last)
            self._queue_thumbs()

        self.page_list.configure(yscrollcommand=scrolled)
        self.page_list.bind('<Configure>', lambda _: self._queue_thumbs())
        self.page_list.bind('<Button-1>', lambda e: self.go(int(self.page_list.canvasy(e.y) // SLOT)))
        self._wheel(self.page_list)
        paper = tk.Frame(self.body, bg=DESK)
        paper.pack(side='left', fill='both', expand=True)
        self.canvas = tk.Canvas(paper, bg=DESK, bd=0, highlightthickness=0, takefocus=True)
        sy = ttk.Scrollbar(paper, command=self.canvas.yview)
        sx = ttk.Scrollbar(paper, orient='horizontal', command=self.canvas.xview)
        self.canvas.configure(xscrollcommand=sx.set, yscrollcommand=sy.set)
        sy.pack(side='right', fill='y')
        sx.pack(side='bottom', fill='x')
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', lambda _: self._resized())
        self.canvas.bind('<ButtonPress-1>', self._press)
        self.canvas.bind('<B1-Motion>', self._drag)
        self.canvas.bind('<ButtonRelease-1>', self._release)
        self.canvas.bind('<Control-c>', self.copy_selection)
        self.canvas.bind('<Escape>', lambda _: self.set_tool('edit'))
        from .gui import bind_drop

        bind_drop(self.canvas, self._drop_document)
        self.canvas.configure(cursor='xterm')
        self._wheel(self.canvas)
        self._build_ribbon()

    def _group(self, title):
        shell = tk.Frame(self.ribbon, bg='white')
        self._groups.append(shell)
        tk.Frame(shell, width=1, bg=BORDER).pack(side='right', fill='y', pady=4)
        group = tk.Frame(shell, bg='white')
        group.pack(side='left', padx=5)
        row = tk.Frame(group, bg='white')
        row.pack(expand=True)
        self.label(group, title, fg=MUTED, size=8).pack()
        return row

    def _arrange_groups(self):
        if not self._groups:
            return
        available = max(300, self.ribbon.winfo_width() - 8)
        gap = 4 if self._word_mode else 0
        x, y = 4, 5
        height = max(group.winfo_reqheight() for group in self._groups)
        for group in self._groups:
            width = group.winfo_reqwidth()
            if x > 4 and x + width > available:
                x = 4
                y += height + 5
            group.place(x=x, y=y + (height - group.winfo_reqheight()) // 2)
            x += width + gap
        self.ribbon.configure(height=y + height + 5)

    def _action(self, row, label, action, icon=None):
        button = self.button(row, label, action, icon=icon, large=True)
        button.pack(side='left', padx=1)
        return button

    def _tool_button(self, row, title, mode):
        icon = 'read' if mode == 'cursor' else mode
        self._tools[mode] = self._action(row, title, lambda: self.set_tool(mode), icon=icon)

    def _build_ribbon(self):
        for widget in self.ribbon.winfo_children():
            widget.destroy()
        self._groups.clear()
        self._tools.clear()
        for name, (button, rule) in self._tabs.items():
            rule.configure(bg=ACCENT if name == self.tab else BG)
            button.configure(fg=ACCENT if name == self.tab else TEXT)
            if name == 'Страницы':
                button.configure(text='Макет' if self._word_mode else name)
        if self._word_mode:
            self.word_editor.populate_ribbon(self.ribbon, self.tab)
            self.button(self.ribbon, 'К страницам PDF', self.pdf_mode, icon='document')
            self._groups.extend(self.ribbon.winfo_children())
            for widget in self._groups:
                widget.pack_forget()
                if isinstance(widget, tk.Button):
                    widget.configure(highlightthickness=0, font=(self.family, 10))
        elif self.tab == 'Главная':
            row = self._group('Редактирование')
            self._tool_button(row, 'Править текст', 'edit')
            self._tool_button(row, 'Просмотр', 'cursor')
            row = self._group('Пометки')
            self._tool_button(row, 'Маркер', 'highlight')
            self._action(row, '▾', self.choose_marker)
            self._tool_button(row, 'Удалить область', 'redact')
            row = self._group('История')
            self.undo_btn = self._action(row, 'Отменить', self.undo, 'undo')
            self.redo_btn = self._action(row, 'Вернуть', self.redo, 'redo')
            row = self._group('Абзацы и таблицы')
            self._action(row, 'Текстовый режим…', self.start_text_mode, 'document')
        elif self.tab == 'Вставка':
            row = self._group('Объекты')
            for title, mode in [('Надпись', 'text'), ('Изображение', 'image'), ('Линия', 'line')]:
                self._tool_button(row, title, mode)
            row = self._group('Оформление')
            self.label(row, 'Размер').pack(side='left', padx=4)
            ttk.Spinbox(row, from_=6, to=96, textvariable=self.font_size, width=4).pack(side='left')
            self._action(row, 'Цвет…', self.choose_color)
            row = self._group('После текущей страницы')
            self._action(row, 'Пустая страница', self.insert_blank, 'blank')
            self._action(row, 'Из PDF…', self.insert_document, 'document')
        elif self.tab == 'Страницы':
            row = self._group('Порядок страниц')
            self._action(row, 'Сдвинуть назад', lambda: self.move(-1))
            self._action(row, 'Сдвинуть вперёд', lambda: self.move(1))
            row = self._group('Страница')
            self._action(row, 'Повернуть влево', lambda: self.rotate(-90))
            self._action(row, 'Вправо', self.rotate)
            self._action(row, 'Удалить…', self.delete)
        else:
            row = self._group('Масштаб')
            self._action(row, 'Вся страница', lambda: self.set_fit('page'))
            self._action(row, 'По ширине', lambda: self.set_fit('width'))
            self._action(row, '100%', lambda: self.zoom(1, absolute=True))
            row = self._group('Навигация')
            self._action(row, 'Предыдущая', lambda: self.go(self.page - 1))
            self._action(row, 'Следующая', lambda: self.go(self.page + 1))
            self._action(row, 'Перейти…', self.goto_dialog)
        if self._ribbon_job is not None:
            self.root.after_cancel(self._ribbon_job)
        self._ribbon_job = self.root.after_idle(self._arrange_groups)
        self._buttons()

    def _buttons(self):
        for mode, button in self._tools.items():
            button.rest_color = '#deebfc' if mode == self.tool.get() else 'white'
            button.configure(bg=button.rest_color, fg=ACCENT if mode == self.tool.get() else TEXT)
        if self.tab == 'Главная' and not self._word_mode:
            for btn, enabled in (
                (self.undo_btn, self.session and self.session.can_undo),
                (self.redo_btn, self.session and self.session.can_redo),
            ):
                btn.configure(state='normal' if enabled else 'disabled')

    def _tab(self, name):
        if not self._finish_entry():
            return
        self.tab = name
        if not self._word_mode and self.tab == 'Главная' and self.tool.get() in ('text', 'line', 'image'):
            self.set_tool('edit')
        self._build_ribbon()

    def set_tool(self, mode):
        if not self._finish_entry():
            return
        self.tool.set(mode)
        self._selection = None
        self.canvas.delete('selection')
        self.canvas.configure(
            cursor={'edit': 'xterm', 'text': 'xterm', 'cursor': 'arrow'}.get(mode, 'crosshair')
        )
        self._buttons()
        self.status.configure(text=HINTS[mode])

    def choose_color(self):
        choice = colorchooser.askcolor(self.color, parent=self.root, title='Цвет текста и линий')[1]
        if choice:
            self.color = choice

    def choose_marker(self):
        choice = colorchooser.askcolor(self.marker, parent=self.root, title='Цвет маркера')[1]
        if choice:
            self.marker = choice
            self.set_tool('highlight')

    def home(self):
        try:
            subprocess.Popen(_command() + ['gui'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self._error(exc)

    def _shortcuts(self):
        for key, action in (
            ('<Control-o>', self.open_dialog),
            ('<Control-s>', self.save),
            ('<Control-Shift-S>', self.save_as),
            ('<Control-f>', self.show_search),
            ('<Prior>', lambda: self.go(self.page - 1)),
            ('<Next>', lambda: self.go(self.page + 1)),
            ('<Control-z>', self.undo),
            ('<Control-y>', self.redo),
            ('<Control-plus>', lambda: self.zoom(1.2)),
            ('<Control-minus>', lambda: self.zoom(1 / 1.2)),
        ):

            def shortcut(event, fn=action, seq=key):
                if isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text)) and seq in (
                    '<Prior>',
                    '<Next>',
                    '<Control-z>',
                    '<Control-y>',
                ):
                    return
                fn()
                return 'break'

            self.root.bind(key, shortcut)

    def _wheel(self, canvas):
        def wheel(event):
            direction = 1 if event.num == 4 or getattr(event, 'delta', 0) > 0 else -1
            if event.state & 4 and canvas == self.canvas:
                self.zoom(1.2**direction)
            elif (
                canvas == self.canvas
                and self.session
                and (
                    (direction < 0 and canvas.yview()[1] >= 1) or (direction > 0 and canvas.yview()[0] <= 0)
                )
            ):
                old_page = self.page
                self.go(old_page - direction)
                if self.page < old_page:
                    canvas.yview_moveto(1)
            else:
                canvas.yview_scroll(-direction * 3, 'units')
            return 'break'

        for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            canvas.bind(event, wheel)

    def _drop_document(self, event):
        from .gui import dropped_paths

        files = dropped_paths(self.canvas, event)
        if len(files) != 1 or files[0].suffix.lower() != '.pdf':
            self.status.configure(text='Перетащите один PDF-файл')
            return 'refuse_drop'
        self.open_pdf(files[0])
        return 'copy'

    def open_dialog(self):
        if self._exporting:
            return
        path = filedialog.askopenfilename(
            parent=self.root, title='Открыть документ', filetypes=[('Документ PDF', '*.pdf')]
        )
        if path:
            self.open_pdf(Path(path))

    def open_pdf(self, path: Path):
        if self._exporting:
            return
        try:
            candidate = PdfEditSession(path)
        except ConversionError as exc:
            messagebox.showerror('Открыть PDF', str(exc), parent=self.root)
            return
        if not self._may_leave():
            candidate.close()
            return
        self._end_text_mode()
        if self.session:
            self.session.close()
        self.session = candidate
        self._selection = None
        self.page = 0
        self.fit = 'page'
        self.hide_search()
        self._thumbs.clear()
        self._start_at = None
        self.set_tool('edit')
        self.page_list.yview_moveto(0)
        self.canvas.yview_moveto(0)
        self._refresh()
        self.status.configure(text=HINTS[self.tool.get()])

    def _refresh(self):
        if self.session:
            self.page = max(0, min(self.page, self.session.pages - 1))
            self.page_list.configure(scrollregion=(0, 0, 137, SLOT * self.session.pages))
        self._buttons()
        self._title()
        self._queue_thumbs()
        self._draw_page()

    def _title(self):
        name = (self.session.saved_path or self.session.source).name if self.session else ''
        self.name.configure(text=name)
        dirty = self.session and self.session.dirty
        self.root.title(f'{name}{" *" if dirty else ""} — DocForge' if name else 'DocForge — Редактор PDF')

    def _queue_thumbs(self):
        if self._thumb_job is None:
            self._thumb_job = self.root.after_idle(self._draw_thumbs)

    def _draw_thumbs(self):
        self._thumb_job = None
        c = self.page_list
        c.delete('all')
        if not self.session or self._word_mode:
            return
        first = max(0, int(c.canvasy(0) // SLOT) - 1)
        last = min(self.session.pages, int(c.canvasy(c.winfo_height()) // SLOT) + 2)
        keep = {}
        for n in range(first, last):
            key = (self.session.revision, n)
            photo = self._thumbs.get(key)
            if photo is None:
                rect = self.session.doc[n].rect
                scale = min(102 / max(rect.width, 1), 93 / max(rect.height, 1), 1)
                photo = ImageTk.PhotoImage(self.session.render(n, scale), master=c)
            keep[key] = photo
            mid = c.winfo_width() / 2
            y = n * SLOT + 6
            w, h = photo.width(), photo.height()
            top = y + (95 - h) / 2
            active = n == self.page
            c.create_rectangle(
                mid - w / 2 - 2,
                top - 2,
                mid + w / 2 + 2,
                top + h + 2,
                outline=ACCENT if active else BORDER,
                width=2 if active else 1,
            )
            c.create_image(mid, top, anchor='n', image=photo)
            c.create_text(
                mid,
                y + 107,
                text=str(n + 1),
                fill=ACCENT if active else MUTED,
                font=(self.family, 9, 'bold' if active else 'normal'),
            )
        self._thumbs = keep

    def _resized(self):
        if self._resize_job is not None:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(35, self._draw_page)

    def _draw_page(self):
        if self._resize_job is not None:
            self.root.after_cancel(self._resize_job)
            self._resize_job = None
        c = self.canvas
        c.delete('scene')
        if self._word_mode:
            return
        if not self.session:
            c.configure(cursor='hand2')
            c.create_text(
                max(90, c.winfo_width() / 2),
                max(60, c.winfo_height() / 2),
                text='Открыть PDF…',
                fill=ACCENT,
                font=(self.family, 16, 'bold'),
                tags='scene',
            )
            return
        rect = self.session.doc[self.page].rect
        cw, ch = max(32, c.winfo_width()), max(32, c.winfo_height())
        if self.fit and cw > 48 and ch > 48:
            fit_width = (cw - 40) / rect.width
            self.scale = fit_width if self.fit == 'width' else min(fit_width, (ch - 36) / rect.height)
        self.scale = min(max(0.02, self.scale), 3, (12_000_000 / (rect.width * rect.height)) ** 0.5)
        key = (self.session, self.session.revision, self.page, self.scale)
        if key != self._preview_key:
            self._preview = ImageTk.PhotoImage(self.session.render(self.page, self.scale), master=c)
            self._preview_key = key
        w, h = self._preview.width(), self._preview.height()
        x, y = max(18, (cw - w) // 2), max(16, (ch - h) // 2)
        self._origin = fitz.Point(x, y)
        c.create_rectangle(x + 2, y + 3, x + w + 3, y + h + 4, fill='#d1d6dc', outline='', tags='scene')
        c.create_rectangle(
            x - 1, y - 1, x + w + 1, y + h + 1, fill='white', outline='#c8cdd4', tags='scene'
        )
        c.create_image(x, y, image=self._preview, anchor='nw', tags='scene')
        c.configure(scrollregion=(0, 0, max(cw, x + w + 18), max(ch, y + h + 16)))
        self.page_status.configure(text=f'Страница {self.page + 1} из {self.session.pages}')
        self.zoom_status.configure(text=f'{round(self.scale * 100)}%')
        self._draw_hit()
        self._draw_selection()
        if self._entry is not None:
            self._place_entry()

    def go(self, index):
        if (
            not self.session
            or self._word_mode
            or not 0 <= index < self.session.pages
            or not self._finish_entry()
        ):
            return
        self._selection = None
        self.page = index
        self.canvas.yview_moveto(0)
        top = self.page_list.canvasy(0)
        if not top <= index * SLOT <= top + self.page_list.winfo_height() - SLOT:
            self.page_list.yview_moveto(index / self.session.pages)
        self._refresh()

    def goto_dialog(self):
        if self.session:
            n = simpledialog.askinteger(
                'Перейти к странице',
                'Номер страницы',
                parent=self.root,
                initialvalue=self.page + 1,
                minvalue=1,
                maxvalue=self.session.pages,
            )
            if n:
                self.go(n - 1)

    def set_fit(self, mode):
        if self._finish_entry():
            self.fit = mode
            self._draw_page()

    def zoom(self, factor, absolute=False):
        if not self._word_mode and self._finish_entry():
            self.fit = None
            self.scale = min(3, max(0.15, factor if absolute else self.scale * factor))
            self._draw_page()

    def _coords(self, event, *, clamp=False):
        display = (
            fitz.Point(self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)) - self._origin
        ) / self.scale
        page = self.session.doc[self.page]
        if clamp:
            display = fitz.Point(
                max(0, min(page.rect.width, display.x)), max(0, min(page.rect.height, display.y))
            )
        elif display not in page.rect:
            return None
        return display * page.derotation_matrix

    def _canvas_rect(self, rect):
        rect = rect * self.session.doc[self.page].rotation_matrix
        return (
            self._origin.x + rect.x0 * self.scale,
            self._origin.y + rect.y0 * self.scale,
            self._origin.x + rect.x1 * self.scale,
            self._origin.y + rect.y1 * self.scale,
        )

    def _press(self, event):
        if not self.session:
            self.open_dialog()
            return
        if not self._finish_entry():
            return
        self._selection = None
        self.canvas.delete('selection')
        self.canvas.focus_set()
        self._start_at = self._coords(event)

    def _drag(self, event):
        if self._start_at is None or self.tool.get() not in (
            'cursor',
            'line',
            'highlight',
            'redact',
            'image',
        ):
            return
        self.canvas.delete('gesture')
        end = self._coords(event, clamp=True)
        if self.tool.get() == 'line':
            page = self.session.doc[self.page]
            a, b = [self._origin + p * page.rotation_matrix * self.scale for p in (self._start_at, end)]
            self.canvas.create_line(a.x, a.y, b.x, b.y, fill=self.color, width=2, tags='gesture')
        else:
            box = fitz.Rect(self._start_at, end).normalize()
            self.canvas.create_rectangle(
                *self._canvas_rect(box), outline=ACCENT, width=2, dash=(4, 2), tags='gesture'
            )

    def _release(self, event):
        point, self._start_at = self._start_at, None
        self.canvas.delete('gesture')
        if not self.session or point is None:
            return
        end = self._coords(event, clamp=True)
        rect = fitz.Rect(point, end).normalize()
        mode = self.tool.get()
        try:
            if mode == 'cursor':
                if rect.width >= 2 and rect.height >= 2:
                    self._selection = rect
                    self._draw_selection()
            elif mode == 'edit':
                span = self.session.text_at(self.page, point)
                if span:
                    self._begin_entry(point, span.text, span.bounds)
                else:
                    self.status.configure(
                        text='Здесь нет текста. Для подписи выберите «Вставка → Надпись».'
                    )
            elif mode == 'text':
                self._begin_entry(point, '', fitz.Rect(point, point))
            elif mode == 'image':
                page = self.session.doc[self.page]
                path = filedialog.askopenfilename(
                    parent=self.root,
                    title='Вставить изображение',
                    filetypes=[('Изображения', '*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff')],
                )
                if path:
                    if rect.width < 3 or rect.height < 3:
                        pos = point * page.rotation_matrix
                        display = fitz.Rect(pos.x, pos.y, pos.x + 170, pos.y + 110) & page.rect
                        rect = display * page.derotation_matrix
                    self.session.add_image(self.page, rect, path, rotate=page.rotation)
                    self._changed()
            elif mode == 'highlight':
                self.session.highlight(self.page, rect, color=self.marker)
                self._changed()
            elif mode == 'redact' and rect.width >= 2 and rect.height >= 2:
                if messagebox.askyesno(
                    'Удалить содержимое', 'Удалить текст и графику в выбранной области?', parent=self.root
                ):
                    self.session.redact(self.page, rect)
                    self._changed()
            elif mode == 'line' and abs(end - point) >= 1:
                self.session.draw_line(self.page, *point, *end, color=self.color)
                self._changed()
        except (ValueError, RuntimeError, OSError, tk.TclError) as exc:
            self._error(exc)

    def _draw_selection(self):
        self.canvas.delete('selection')
        if self._selection:
            self.canvas.create_rectangle(
                *self._canvas_rect(self._selection),
                outline=ACCENT,
                fill='#618edb',
                stipple='gray25',
                tags='selection',
            )

    def copy_selection(self, _event):
        if self._selection:
            page = self.session.doc[self.page]
            value = page.get_text(clip=self._selection, sort=True).strip()
            if value:
                self.root.clipboard_clear()
                self.root.clipboard_append(value)
                self.status.configure(text='Текст скопирован')
            else:
                self.status.configure(text='В выделенной области нет текста')
        return 'break'

    def _begin_entry(self, point, value, bounds):
        self._edit_point = point
        self._edit_bounds = bounds
        self._original_text = value
        self._entry = tk.Entry(
            self.canvas,
            font=(self.family, 11),
            bg='white',
            fg=TEXT,
            insertbackground=TEXT,
            relief='flat',
            highlightthickness=2,
            highlightbackground=ACCENT,
            highlightcolor=ACCENT,
        )
        self._entry.insert(0, value)
        self._entry.select_range(0, 'end')
        self.canvas.create_window(0, 0, anchor='nw', window=self._entry, tags='input')
        self._place_entry()
        self._entry.focus_set()
        self._entry.bind('<Return>', lambda _: self._finish_entry())
        self._entry.bind('<Escape>', lambda _: self._cancel_entry())
        self.status.configure(text='Enter — применить, Esc — отменить')

    def _place_entry(self):
        x, y, right, _ = self._canvas_rect(self._edit_bounds)
        left = self.canvas.canvasx(0)
        edge = left + self.canvas.winfo_width() - 6
        width = min(max(145, right - x + 18), max(100, edge - left - 8))
        self.canvas.coords('input', max(left + 4, min(x, edge - width)), y - 2)
        self.canvas.itemconfigure('input', width=width)
        self.canvas.tag_raise('input')

    def _cancel_entry(self):
        if self._entry is not None:
            self._entry.destroy()
            self._entry = None
            self.canvas.delete('input')
            self.canvas.focus_set()
            self.status.configure(text=HINTS[self.tool.get()])
        return 'break'

    def _finish_entry(self):
        if self._entry is None:
            return True
        value = self._entry.get()
        if value == self._original_text:
            self._cancel_entry()
            return True
        try:
            if self.tool.get() == 'edit':
                self.session.replace_text(self.page, self._edit_point, value)
            else:
                size = self.font_size.get()
                page = self.session.doc[self.page]
                pos = self._edit_point * page.rotation_matrix
                pos.y = min(page.rect.height - 1, pos.y + size)
                point = pos * page.derotation_matrix
                self.session.add_text(
                    self.page, *point, value, fontsize=size, color=self.color, rotate=page.rotation
                )
        except (ValueError, RuntimeError, tk.TclError) as exc:
            self._error(exc)
            self._entry.focus_set()
            return False
        self._cancel_entry()
        self._changed()
        return True

    def _error(self, exc):
        messagebox.showerror('DocForge', str(exc), parent=self.root)

    def _changed(self):
        self._selection = None
        self._refresh()
        if self.searchbar.winfo_manager():
            self._search()
        self.status.configure(
            text='Есть несохранённые изменения' if self.session.dirty else 'Все изменения сохранены'
        )

    def insert_blank(self):
        self._insert_pages(None)

    def insert_document(self):
        path = filedialog.askopenfilename(
            parent=self.root, title='Вставить страницы из PDF', filetypes=[('Документ PDF', '*.pdf')]
        )
        if path:
            self._insert_pages(Path(path))

    def _insert_pages(self, source):
        if self.session and self._finish_entry():
            try:
                new_index = self.session.insert_pages(self.page, source)
                self.page_list.configure(scrollregion=(0, 0, 137, SLOT * self.session.pages))
                self.go(new_index)
                self._changed()
            except (ValueError, RuntimeError, OSError) as exc:
                self._error(exc)

    def rotate(self, degrees=90):
        if self.session and self._finish_entry():
            self.session.rotate(self.page, degrees)
            self._changed()

    def move(self, delta):
        if self.session and self._finish_entry():
            self.page = self.session.move_page(self.page, delta)
            self.go(self.page)
            self._changed()

    def delete(self):
        if not self.session or not self._finish_entry():
            return
        if messagebox.askyesno('Удалить страницу', f'Удалить страницу {self.page + 1}?', parent=self.root):
            try:
                self.session.delete_page(self.page)
                self._changed()
            except ConversionError as exc:
                self._error(exc)

    def undo(self):
        if self._word_mode:
            return self.word_editor.undo()
        if self.session and self._finish_entry() and self.session.undo():
            self._changed()

    def redo(self):
        if self._word_mode:
            return self.word_editor.redo()
        if self.session and self._finish_entry() and self.session.redo():
            self._changed()

    def show_search(self):
        if self._word_mode:
            return self.word_editor.find_replace()
        if not self._finish_entry():
            return
        self.searchbar.pack(fill='x', before=self.body, padx=12, pady=(0, 5))
        self.search_entry.focus_set()
        self.search_entry.select_range(0, 'end')
        self._search()

    def hide_search(self):
        self.searchbar.pack_forget()
        self.query.set('')
        self.canvas.focus_set()

    def _search(self):
        if self._search_job is not None:
            self.root.after_cancel(self._search_job)
            self._search_job = None
        self.hit, self.hits = -1, []
        self.canvas.delete('match')
        query = self.query.get().strip()
        self.result.configure(text='')
        if not query or not self.session or not self.searchbar.winfo_manager():
            return

        # One page per event-loop turn keeps navigation and cancellation responsive.
        def scan(index):
            self._search_job = None
            positions = self.session.find_text(index, query)
            self.hits.extend((index, pos) for pos in positions)
            if self.hits and self.hit == -1:
                self._next_hit(1)
            if index + 1 < self.session.pages:
                self._search_job = self.root.after(1, scan, index + 1)
            else:
                self._hit_label()

        self.result.configure(text='Поиск…')
        self._search_job = self.root.after(120, scan, 0)

    def _next_hit(self, delta):
        if self.hits:
            self.hit = (self.hit + delta) % len(self.hits)
            index, rect = self.hits[self.hit]
            self.go(index)
            _, y, _, bottom = self._canvas_rect(rect)
            visible_top = self.canvas.canvasy(0)
            if y < visible_top or bottom > visible_top + self.canvas.winfo_height():
                self.canvas.yview_moveto(max(0, y - 60) / (self._preview.height() + 2 * self._origin.y))
            left, _, right, _ = self._canvas_rect(rect)
            if left < self.canvas.canvasx(0) or right > self.canvas.canvasx(self.canvas.winfo_width()):
                self.canvas.xview_moveto(max(0, left - 32) / (self._preview.width() + 2 * self._origin.x))
            self._hit_label()
        return 'break'

    def _hit_label(self):
        self.result.configure(text=f'{self.hit + 1} из {len(self.hits)}' if self.hits else 'Совпадений нет')

    def _draw_hit(self):
        self.canvas.delete('match')
        if self.hit >= 0 and self.hits[self.hit][0] == self.page:
            box = self._canvas_rect(self.hits[self.hit][1])
            self.canvas.create_rectangle(
                *box, fill='#ffd25d', stipple='gray25', outline='#b67a00', tags='match'
            )

    def _working_input(self):
        self._work = tempfile.TemporaryDirectory(prefix='docforge-text-')
        folder = Path(self._work.name)
        if self.session.dirty or self.session.saved_path:
            path = folder / 'document.pdf'
            self.session.doc.save(path, deflate=True)
        else:
            path = self.session.source
        return path, folder / (path.stem + '.docx')

    def start_text_mode(self):
        if self._word_mode or self._job or not self.session or not self._finish_entry():
            return
        try:
            source, working = self._working_input()
            self._job_log = tempfile.TemporaryFile()
            self._job = subprocess.Popen(
                _command() + ['convert', str(source), '--to', 'docx', '--out-dir', self._work.name],
                stdout=subprocess.DEVNULL,
                stderr=self._job_log,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        except (OSError, RuntimeError) as exc:
            self._end_text_mode()
            self._error(exc)
            return
        revision = self.session.revision
        self.progress.pack(side='right', before=self.status, padx=10)
        self.progress.start(30)
        self.status.configure(text='Подготовка текстового режима…')

        def ready():
            self._job_timer = None
            if self._job.poll() is None:
                self._job_timer = self.root.after(70, ready)
                return
            code = self._job.returncode
            self.progress.stop()
            self.progress.pack_forget()
            self._job = None
            self._job_log.seek(0)
            error = self._job_log.read().decode('utf-8', errors='replace')[-600:]
            self._job_log.close()
            if code or not self._finish_entry() or self.session.revision != revision:
                self._end_text_mode()
                if code:
                    self.status.configure(text='Не удалось подготовить текстовый режим')
                    self._error(error or 'Не удалось подготовить текстовый режим')
                else:
                    self.status.configure(text='Документ изменился. Откройте текстовый режим повторно.')
                return
            self._show_text_mode(working)

        self._job_timer = self.root.after(50, ready)

    def edit_content(self):
        """Synchronous entry point for callers that require the frame immediately."""
        if self._word_mode or self._job or not self.session or not self._finish_entry():
            return
        from .word_workflow import make_editable_copy

        try:
            source, working = self._working_input()
            self._show_text_mode(make_editable_copy(source, output=working))
        except Exception as exc:
            self._end_text_mode()
            self._error(exc)

    def _show_text_mode(self, working):
        from .word_ui import WordEditorFrame

        try:
            self.word_editor = WordEditorFrame(
                self.root, self.session.source, existing_docx=working, embedded=True
            )
        except Exception as exc:
            self._end_text_mode()
            self._error(exc)
            return
        self.hide_search()
        self._word_mode = True
        self._word_stamp = working.stat().st_mtime_ns
        self.zoom_group.pack_forget()
        self.body.pack_forget()
        self.word_editor.pack(fill='both', expand=True, padx=12)
        self.word_editor.text.focus_set()
        self._build_ribbon()
        self.page_status.configure(text='Текстовый режим')
        self.status.configure(text='Редактирование абзацев и таблиц')

    def _word_changed(self):
        if not self._word_mode:
            return False
        self.word_editor.commit_cells()
        return (
            self.word_editor.modified
            or self.word_editor.text.edit_modified()
            or self.word_editor.working_stamp() != self._word_stamp
        )

    def _render_text(self, editor, folder):
        """A separate process keeps the UI responsive and isolates the PDF renderer."""
        complete = tk.BooleanVar(self.root)
        with tempfile.TemporaryFile() as log:
            process = subprocess.Popen(
                _command() + ['convert', str(editor.working), '--to', 'pdf', '--out-dir', str(folder)],
                stdout=subprocess.DEVNULL,
                stderr=log,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )

            def poll():
                if process.poll() is None:
                    self.root.after(60, poll)
                else:
                    complete.set(True)

            self.root.after(30, poll)
            self.root.wait_variable(complete)
            if process.returncode:
                log.seek(0)
                raise ConversionError(
                    log.read().decode('utf-8', errors='replace')[-600:] or 'Не удалось создать PDF'
                )
        return folder / (editor.working.stem + '.pdf')

    def _sync_word(self):
        if self._exporting:
            return False
        if not self._word_changed():
            return True
        editor = self.word_editor
        must_save = editor.modified or editor.text.edit_modified() or editor.working_stamp() is None
        if must_save and editor.save_docx() is None:
            return False
        stamp = editor.working_stamp()
        self._exporting = True
        self.status.configure(text='Обновление страниц PDF…')
        self.progress.pack(side='right', before=self.status, padx=10)
        self.progress.start(30)
        try:
            with tempfile.TemporaryDirectory(dir=self._work.name) as tmp:
                pdf = self._render_text(editor, Path(tmp))
                editor.commit_cells()
                if editor.modified or editor.text.edit_modified() or editor.working_stamp() != stamp:
                    self.status.configure(
                        text='Документ изменился во время экспорта. Сохраните изменения ещё раз.'
                    )
                    return False
                self.session.apply_document(pdf)
                self._word_stamp = stamp
        except Exception as exc:
            self.status.configure(text='Не удалось обновить PDF')
            self._error(exc)
            return False
        finally:
            self._exporting = False
            self.progress.stop()
            self.progress.pack_forget()
        return True

    def _end_text_mode(self, *, closing=False):
        if self._job_timer is not None:
            self.root.after_cancel(self._job_timer)
            self._job_timer = None
        if self._job is not None:
            self._job.kill()
            self._job.wait()
            self._job = None
            self.progress.stop()
            self.progress.pack_forget()
        if getattr(self, '_job_log', None) and not self._job_log.closed:
            self._job_log.close()
        if self.word_editor is not None:
            self.word_editor.destroy()
            self.word_editor = None
        if self._work is not None:
            self._work.cleanup()
            self._work = None
        self._word_mode = False
        if closing:
            return
        self.zoom_group.pack(side='right', before=self.status)
        self.body.pack(fill='both', expand=True, padx=12)
        self._build_ribbon()

    def pdf_mode(self):
        if not self._word_mode:
            return True
        if not self._sync_word():
            return False
        self._end_text_mode()
        self._changed()
        return True

    def save_as(self):
        return self.save(choose=True)

    def save(self, *, choose=False):
        if self._exporting or not self.session or not self._finish_entry():
            return None
        output = self.session.saved_path
        update = bool(output and not choose)
        if not update:
            chosen = filedialog.asksaveasfilename(
                parent=self.root,
                title='Сохранить копию PDF',
                defaultextension='.pdf',
                initialdir=(output or self.session.source).parent,
                initialfile=output.name if output else self.session.source.stem + '_edited.pdf',
                filetypes=[('Документ PDF', '*.pdf')],
                confirmoverwrite=False,
            )
            if not chosen:
                return None
            output = Path(chosen)
        if not self._sync_word():
            return None
        try:
            output = self.session.save(output, update=update)
        except (OSError, RuntimeError, ValueError) as exc:
            self._error(exc)
            return None
        self._title()
        self.status.configure(text=f'Сохранено в {output}')
        return output

    def _may_leave(self):
        if self._exporting:
            return False
        pending = self._entry is not None and self._entry.get() != self._original_text
        if self.session and (self.session.dirty or pending or self._word_changed()):
            decision = messagebox.askyesnocancel(
                'Сохранить изменения?',
                f'Сохранить изменения в документе «{self.session.source.name}»?',
                parent=self.root,
            )
            if decision is None or (decision and self.save() is None):
                return False
        self._cancel_entry()
        return True

    def close(self):
        if not self._may_leave():
            return
        self._end_text_mode(closing=True)
        for job in (self._search_job, self._resize_job, self._thumb_job, self._ribbon_job):
            if job is not None:
                self.root.after_cancel(job)
        if self.session:
            self.session.close()
        self.root.destroy()


def show_pdf_editor(file: str | Path | None = None, *, content_mode: bool = False):
    from .gui import RootClass

    root = RootClass()
    window = PdfEditorWindow(root, file)
    if content_mode and file:
        root.after_idle(window.start_text_mode)
    root.mainloop()
