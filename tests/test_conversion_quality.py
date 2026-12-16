"""Check formula values and local resources through the public converter."""

from __future__ import annotations

import csv
import shutil
from urllib.parse import quote

import pymupdf
import pytest
from openpyxl import Workbook
from PIL import Image

from docforge import core, word_layout
from docforge.md_assets import inspect_markdown


@pytest.fixture
def workbook(tmp_path):
    source = tmp_path / 'Расчёт заказа.xlsx'
    book = Workbook()
    book.active.append(['Первый лист'])
    sheet = book.create_sheet('Товар')
    book.active = sheet
    sheet.append(['Показатель', 'Объём', 'Цена', 'Стоимость'])
    sheet.append(['Товар1', 13, 17, '=B2*C2'])
    sheet.append(['Товар2', 11, 14, '=B3*C3'])
    sheet.append(['Итого', None, None, '=SUM(D2:D3)'])
    book.save(source)
    book.close()
    return source


def test_missing_formula_results_are_explicit_without_calc(workbook, monkeypatch):
    monkeypatch.setattr(word_layout, '_writer', lambda: None)
    with core.convert(workbook, 'csv').open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.reader(stream))
    assert [row[-1] for row in rows] == ['Стоимость', '=B2*C2', '=B3*C3', '=SUM(D2:D3)']
    with pytest.raises(core.ConversionError, match='формулы'):
        core.convert(workbook, 'pdf')
    assert not workbook.with_suffix('.pdf').exists()


@pytest.mark.skipif(not shutil.which('soffice'), reason='Requires LibreOffice Calc')
def test_uncached_formulas_in_pdf_and_active_sheet_csv(workbook):
    original = workbook.read_bytes()
    with core.convert(workbook, 'csv').open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.reader(stream))
    assert [row[-1] for row in rows] == ['Стоимость', '221', '154', '375']
    with pymupdf.open(core.convert(workbook, 'pdf')) as pdf:
        text = ''.join(''.join(page.get_text().split()) for page in pdf)
    for label in ('Первыйлист', 'Показатель', 'Стоимость', '221', '154', '375'):
        assert label in text
    assert workbook.read_bytes() == original


@pytest.mark.parametrize('kind', ['html', 'htm', 'odt', 'epub'])
def test_portable_markdown_in_different_directory_with_name_collision(tmp_path, kind):
    photo = tmp_path / 'Изображение [одно] (2).png'
    Image.new('RGB', (125, 68), '#1571c0').save(photo)
    source = tmp_path / ('Файл (раздел 1).' + kind)
    if kind in {'html', 'htm'}:
        attachment = tmp_path / 'Таблица 1.csv'
        attachment.write_text('Ответ,42\n', encoding='utf-8')
        source.write_text(
            f'<p>Пример</p><img src="{quote(photo.name)}" width="70" alt="Рисунок">'
            f'<img src="{photo.name}"><a href="{quote(attachment.name)}">Данные</a>'
            '<a href="https://example.org/">Сайт</a>',
            encoding='utf-8',
        )
    else:
        markdown = source.with_suffix('.md')
        markdown.write_text(f'Пример\n\n![Фото]({quote(photo.name)})', encoding='utf-8')
        source = core.convert(markdown, kind)
    out = tmp_path / 'out'
    occupied = out / (source.stem + '_assets')
    occupied.mkdir(parents=True)
    exported = core.convert(source, 'md', out)
    assert exported.is_file() and not list(occupied.iterdir())
    moved = out.rename(tmp_path / 'Перенесено')
    reopened = moved / exported.name
    resources = inspect_markdown(reopened)
    assert len(resources.images) == 1
    assert resources.images[0].is_relative_to(moved)
    assert resources.images[0].read_bytes() == photo.read_bytes()
    if kind in {'html', 'htm'}:
        assert resources.attachments[0].read_bytes() == attachment.read_bytes()
        assert 'https://example.org/' in reopened.read_text(encoding='utf-8')
    with pymupdf.open(core.convert(reopened, 'pdf')) as pdf:
        assert pdf[0].get_images()


def test_missing_html_image_does_not_publish_incomplete_markdown(tmp_path):
    photo = tmp_path / 'valid.png'
    Image.new('RGB', (50, 25)).save(photo)
    source = tmp_path / 'input.html'
    source.write_text('<img src="valid.png"><img src="missing.png">', encoding='utf-8')
    out = tmp_path / 'out'
    with pytest.raises(core.ConversionError, match='missing.png'):
        core.convert(source, 'md', out)
    assert not list(out.iterdir())
