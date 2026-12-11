"""Server-side Excel master report.

Mirrors `src/features/rfq/master-export.ts` exactly: same twelve columns in the same order,
clickable publication hyperlinks, frozen header, filters, RTL sheet view for Arabic, and the
same formula-injection guard. Nothing here invents a deadline, a country or a link; the caller
supplies rows that were read from real stored data.
"""
from __future__ import annotations

import io
import re
from html import unescape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

MASTER_COLUMNS = [
    'Name',
    'Link',
    'RFQ-number',
    'RFQ last date',
    'Country',
    'Sector',
    'Description',
    'Received Date',
    'Email Status',
    'Suppliers Count',
    'Quotations Count',
    'Attachments',
]

NOT_PROVIDED = 'Not provided'
HEADER_FILL = PatternFill('solid', fgColor='FF0F766E')
HEADER_FONT = Font(bold=True, color='FFFFFFFF')
LINK_FONT = Font(color='FF0B5394', underline='single')
FORMULA_LEAD = re.compile(r'^[=+\-@\t\r]')
TAG = re.compile(r'<[^>]+>')
BREAK = re.compile(r'<\s*/?\s*(?:br|p|div|li|h[1-6])\s*/?\s*>', re.IGNORECASE)


def html_to_text(markup):
    """Same conversion as the browser writer: block tags become newlines, entities decoded."""
    if not markup:
        return ''
    text = BREAK.sub('\n', markup)
    text = TAG.sub('', text)
    text = unescape(text).replace('\xa0', ' ')
    return '\n'.join(line.strip() for line in text.splitlines()).strip()


def safe_cell(value):
    """Force anything that looks like a formula into text, exactly like `safeCell` in TS."""
    text = '' if value is None else str(value)
    return f"'{text}" if FORMULA_LEAD.match(text) else text


def build_master_workbook(rows, language='ar'):
    """rows: list of 12-string lists already produced from stored data. Returns xlsx bytes."""
    workbook = Workbook()
    workbook.properties.creator = 'RFQ Desk'
    sheet = workbook.active
    sheet.title = 'تقرير الطلبات' if language == 'ar' else 'RFQ master'
    sheet.sheet_view.rightToLeft = language == 'ar'
    sheet.sheet_view.pane = None
    sheet.freeze_panes = 'A2'

    sheet.append(list(MASTER_COLUMNS))
    for cell in sheet[1]:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical='center')

    for row in rows:
        line = sheet.max_row + 1
        for index, value in enumerate(row, start=1):
            cell = sheet.cell(row=line, column=index)
            # Counters stay numeric so the owner can sort and filter them; text is sanitised.
            cell.value = value if isinstance(value, int) and not isinstance(value, bool) else safe_cell(value)
        link = str(row[1] or '')
        if link and link != NOT_PROVIDED:
            target = sheet.cell(row=line, column=2)
            target.hyperlink = link
            target.font = LINK_FONT
        description = sheet.cell(row=line, column=7)
        description.alignment = Alignment(wrap_text=True, vertical='top')
        text = str(row[6] or '')
        sheet.row_dimensions[line].height = min(120, max(18, -(-len(text) // 90) * 15))

    for index, column in enumerate(MASTER_COLUMNS, start=1):
        widest = max([12] + [len(str(row[index - 1] or '')) + 2 for row in rows])
        sheet.column_dimensions[get_column_letter(index)].width = min(60, widest)

    sheet.auto_filter.ref = f'A1:{get_column_letter(len(MASTER_COLUMNS))}{max(1, sheet.max_row)}'

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
