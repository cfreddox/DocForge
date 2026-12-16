"""Simple cross-platform conversion picker used by GNOME tiles and Windows tray."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

from .core import BatchConversionError, convert_batch


def quick_convert(target: str) -> list[Path]:
    root = tk.Tk()
    root.withdraw()
    result: list[Path] = []
    try:
        files = filedialog.askopenfilenames(title=f'DocForge · выбрать файлы → {target.upper()}', parent=root)
        if not files:
            return []
        result = convert_batch(files, target)
        messagebox.showinfo('DocForge', f'Готово. Создано: {len(result)}\nПапка: {result[-1].parent}', parent=root)
        return result
    except Exception as exc:
        messagebox.showerror('DocForge', str(exc), parent=root)
        return exc.outputs if isinstance(exc, BatchConversionError) else []
    finally:
        root.destroy()
