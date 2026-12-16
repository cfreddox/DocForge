"""Exercise every advertised input/output pair with a real, reopenable file."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile

import pymupdf as fitz
import pytest
from docx import Document
from openpyxl import Workbook, load_workbook
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from docforge import core

LABEL = 'Самара'


@pytest.fixture(scope='module')
def examples(tmp_path_factory):
    base = tmp_path_factory.mktemp('matrix')
    src = base / 'Пример с пробелами'
    first = Image.new('RGB', (90, 75), '#1571c0')
    second = Image.new('RGB', (110, 82), '#fc7722')
    for ext in ('png', 'jpg', 'jpeg', 'webp', 'bmp', 'tif', 'tiff'):
        if ext in ('tif', 'tiff'):
            first.save(src.with_suffix('.' + ext), save_all=True, append_images=[second])
        else:
            first.save(src.with_suffix('.' + ext))
    for ext in ('md', 'markdown', 'txt'):
        src.with_suffix('.' + ext).write_text(LABEL + '\n\nТест 15\n', encoding='utf-8')
    for ext in ('htm', 'html'):
        src.with_suffix('.' + ext).write_text(
            '<html><meta charset="utf-8"><p>Самара</p></html>', encoding='utf-8'
        )
    for ext in ('odt', 'epub', 'rtf', 'docx'):
        subprocess.run(
            ['pandoc', str(src.with_suffix('.md')), '-o', str(src.with_suffix('.' + ext))],
            check=True,
            capture_output=True,
        )
    with fitz.open() as pdf:
        pdf.new_page().insert_htmlbox(fitz.Rect(55, 70, 480, 255), '<p>Самара</p>')
        pdf.save(src.with_suffix('.pdf'))
    book = Workbook()
    book.active.append([LABEL, 12])
    book.save(src.with_suffix('.xlsx'))
    book.close()
    src.with_suffix('.csv').write_text(LABEL + ',12\n', encoding='utf-8')
    slides = Presentation()
    slide = slides.slides.add_slide(slides.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text = LABEL
    slides.save(src.with_suffix('.pptx'))
    return src


def legacy_example(base: Path, ext: str):
    binary = shutil.which('soffice')
    if not binary:
        pytest.skip('LibreOffice is needed to generate the legacy office fixture')
    origin = {'doc': 'docx', 'odp': 'pptx', 'ppt': 'pptx', 'ods': 'xlsx', 'xls': 'xlsx'}[ext]
    subprocess.run(
        [
            binary,
            '-env:UserInstallation=' + (base.parent / 'fixture-profile').as_uri(),
            '--headless',
            '--convert-to',
            ext,
            '--outdir',
            str(base.parent),
            str(base.with_suffix('.' + origin)),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )


@pytest.mark.parametrize(
    'src,target', [(s, t) for s, targets in core.SUPPORTED.items() for t in targets], ids=lambda name: name
)
def test_advertised_conversion(examples, src, target, tmp_path):
    source = examples.with_suffix('.' + src)
    if src in core.LAYOUT_INPUTS:
        legacy_example(examples, src)
    initial = source.read_bytes()
    out = core.convert(source, target, tmp_path)
    assert source.read_bytes() == initial
    multipage = src in ('tif', 'tiff')
    if out.is_dir():
        if target == 'md':
            assert LABEL in next(out.glob('*.md')).read_text(encoding='utf-8')
        else:
            files = sorted(out.iterdir())
            assert len(files) == (2 if multipage else 1)
            for i, part in enumerate(files):
                with Image.open(part) as img:
                    if multipage:
                        assert img.size == [(90, 75), (110, 82)][i]
                    img.verify()
    elif target == 'pdf':
        with fitz.open(out) as pdf:
            assert len(pdf) == (2 if multipage else 1)
            for page in pdf:
                assert page.get_pixmap(matrix=fitz.Matrix(0.25, 0.25)).width > 0
            if core.normalize_ext(src) not in core.IMAGE_TYPES:
                assert LABEL in ''.join(page.get_text() for page in pdf)
    elif target in core.IMAGE_DEST:
        with Image.open(out) as img:
            assert img.size == (90, 75)
            img.verify()
    elif target == 'docx':
        assert LABEL in '\n'.join(p.text for p in Document(out).paragraphs)
    elif target in ('odt', 'epub'):
        with ZipFile(out) as package:
            assert package.testzip() is None
        assert LABEL in subprocess.check_output(['pandoc', str(out), '-t', 'plain']).decode()
    elif target == 'xlsx':
        book = load_workbook(out)
        assert book.active['A1'].value == LABEL
        book.close()
    else:
        assert LABEL in out.read_text(encoding='utf-8-sig')
