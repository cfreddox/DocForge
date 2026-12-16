"""Use a local word processor's print layout for DOCX tables, when available."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from xml.etree import ElementTree
from zipfile import ZipFile

LOG = logging.getLogger(__name__)
TABLE_TAGS = {
    '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tbl',
    '{http://purl.oclc.org/ooxml/wordprocessingml/main}tbl',
}


def has_tables(source: Path) -> bool:
    with ZipFile(source) as package:
        for name in package.namelist():
            if name == 'word/document.xml' or (
                name.startswith(('word/header', 'word/footer')) and name.endswith('.xml')
            ):
                with package.open(name) as part:
                    for event, node in ElementTree.iterparse(part, events=('start', 'end')):
                        if node.tag in TABLE_TAGS:
                            return True
                        if event == 'end':
                            node.clear()
    return False


def _writer() -> str | None:
    for binary in ('soffice', 'libreoffice'):
        path = shutil.which(binary)
        if path:
            return path
    if sys.platform == 'win32':
        for name in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)'):
            base = os.environ.get(name)
            if base:
                path = Path(base) / 'LibreOffice/program/soffice.com'
                if path.is_file():
                    return str(path)
    if sys.platform == 'darwin':
        path = Path('/Applications/LibreOffice.app/Contents/MacOS/soffice')
        if path.is_file():
            return str(path)
    return None


def _word_available() -> bool:
    if sys.platform != 'win32':
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r'Word.Application\CLSID'):
            return bool(shutil.which('powershell.exe'))
    except OSError:
        return False


# Pass paths as data in the child's environment, including non-ASCII names.
_WORD_EXPORT = """
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
try {
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $document = $word.Documents.Open($env:DOCFORGE_INPUT, $false, $true, $false)
    try { $document.ExportAsFixedFormat($env:DOCFORGE_OUTPUT, 17) }
    finally { $document.Close(0) }
} finally { $word.Quit(0) }
"""


WRITER_INPUTS = {'.doc', '.docx'}
FILTERS = {
    '.doc': 'writer',
    '.docx': 'writer',
    '.ods': 'calc',
    '.xls': 'calc',
    '.xlsx': 'calc',
    '.odp': 'impress',
    '.ppt': 'impress',
}


def layout_available(extension: str) -> bool:
    return bool(_writer() or ('.' + extension.lstrip('.') in WRITER_INPUTS and _word_available()))


def _office_command(binary: str, work: Path, source: Path, output_format: str) -> list[str]:
    return [
        binary,
        '-env:UserInstallation=' + (work / 'profile').as_uri(),
        '--headless',
        '--nologo',
        '--nodefault',
        '--norestore',
        '--convert-to',
        output_format,
        '--outdir',
        str(work),
        str(source.resolve()),
    ]


def recalculate_workbook(source: Path, work: Path) -> Path | None:
    """Recalculate in a separate directory, keeping the source workbook intact."""
    binary = _writer()
    if not binary:
        return None
    result = work / (source.stem + '.xlsx')
    try:
        subprocess.run(
            _office_command(binary, work, source, 'xlsx:Calc Office Open XML'),
            cwd=work,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=True,
            timeout=120,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if result.is_file() and result.stat().st_size:
            return result
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning('Не удалось пересчитать книгу в LibreOffice Calc: %s', exc)
    return None


def render_layout_pdf(source: Path, destination: Path) -> str | None:
    """Keep simultaneous conversions independent of any open office session."""
    import pymupdf

    writer = _writer()
    suffix = source.suffix.lower()
    word = suffix in WRITER_INPUTS and _word_available()
    if not (word or writer):
        return None
    with tempfile.TemporaryDirectory(prefix='docforge-layout-', dir=destination.parent) as tmp:
        work = Path(tmp).resolve()
        original = source.resolve()
        output = work / (original.stem + '.pdf')
        engines = []
        if word:
            engines.append(
                (
                    'Microsoft Word',
                    ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', _WORD_EXPORT],
                )
            )
        if writer:
            component = FILTERS[suffix]
            command = _office_command(writer, work, original, f'pdf:{component}_pdf_Export')
            engines.append(('LibreOffice ' + component.title(), command))
        for engine, command in engines:
            try:
                output.unlink(missing_ok=True)
                subprocess.run(
                    command,
                    cwd=work,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    check=True,
                    timeout=120,
                    env={**os.environ, 'DOCFORGE_INPUT': str(original), 'DOCFORGE_OUTPUT': str(output)},
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
                with pymupdf.open(output) as pdf:
                    if not pdf.is_pdf or pdf.page_count < 1:
                        raise ValueError('Пустой результат экспорта')
                output.replace(destination)
                return engine
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                LOG.warning('Не удалось выполнить экспорт через %s: %s', engine, exc)
    return None
