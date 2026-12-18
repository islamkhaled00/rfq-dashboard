"""Assert the three RC.2.1 workbooks that the served package exported.

    python docs/rc21/excel-verify.py docs/rc21/excel

Reads `RFQ_Master_Report.xlsx`, `Supplier_Requests_Report.xlsx` and `All_Requests_Report.xlsx`
exactly as they came out of the browser (downloaded from the extracted package's served UI) and
checks the acceptance criteria for each: the RFQ report keeps its twelve approved columns in
order, the supplier report has its own column set, the combined report carries Request Type plus
the twelve, hyperlinks exist wherever a URL exists, dates parse, Arabic text survives, and
attachment references are present where a record has attachments.

Every check is reported, including the ones that fail: a failing check is evidence, not an
error to be swallowed. Exit code is 1 when any check fails.
"""
from __future__ import annotations

import datetime
import json
import re
import sys
from pathlib import Path

import openpyxl

MASTER_COLUMNS = [
    'Name', 'Link', 'RFQ-number', 'RFQ last date', 'Country', 'Sector', 'Description',
    'Received Date', 'Email Status', 'Suppliers Count', 'Quotations Count', 'Attachments',
]
SUPPLIER_COLUMNS = [
    'Company', 'Contact person', 'Email', 'Phone', 'WhatsApp', 'Country', 'Website',
    'Products / services', 'Related RFQ', 'Reference', 'Status', 'Deadline',
]
COMBINED_COLUMNS = ['Request Type', *MASTER_COLUMNS]
ARABIC = re.compile(r'[\u0600-\u06FF]')
DATE = re.compile(r'^\d{4}-\d{2}-\d{2}')


def sheet_of(path: Path):
    book = openpyxl.load_workbook(path)
    sheet = book.active
    header = [cell.value for cell in sheet[1]]
    rows = [[cell for cell in row] for row in sheet.iter_rows(min_row=2)]
    rows = [row for row in rows if any(cell.value not in (None, '') for cell in row)]
    return sheet, header, rows


def check(results, name, ok, detail):
    results.append({'check': name, 'passed': bool(ok), 'detail': detail})
    return ok


def column_values(rows, index):
    return [row[index].value for row in rows if index < len(row)]


def main(folder: Path) -> int:
    results = []
    rfq_path = folder / 'RFQ_Master_Report.xlsx'
    supplier_path = folder / 'Supplier_Requests_Report.xlsx'
    combined_path = folder / 'All_Requests_Report.xlsx'

    # ---- RFQ master ----------------------------------------------------------------
    sheet, header, rows = sheet_of(rfq_path)
    check(results, 'rfq/columns-exact-12-in-order', header == MASTER_COLUMNS, {'header': header})
    check(results, 'rfq/row-count', len(rows) == 8, {'rows': len(rows)})
    check(results, 'rfq/rtl-sheet', bool(sheet.sheet_view.rightToLeft), {'rightToLeft': sheet.sheet_view.rightToLeft})
    titles = column_values(rows, 0)
    check(results, 'rfq/arabic-intact', all(ARABIC.search(str(value)) for value in titles),
          {'titles': titles})
    check(results, 'rfq/known-title-roundtrip',
          'توريد مضخات مياه صناعية' in titles, {'titles': titles})
    attachments = column_values(rows, 11)
    check(results, 'rfq/attachment-reference-present',
          any('h104-pump-datasheet.pdf' in str(value) for value in attachments),
          {'attachments': attachments})
    missing_invented = [value for value in column_values(rows, 7) + column_values(rows, 8)]
    check(results, 'rfq/never-invents-received-or-email',
          all(value == 'Not provided' for value in missing_invented), {'values': missing_invented})
    dates = column_values(rows, 3)
    date_cells = rows and [row[3] for row in rows]
    check(results, 'rfq/deadline-parseable',
          all(DATE.match(str(value)) for value in dates), {'values': dates})
    check(results, 'rfq/deadline-is-excel-date-type',
          all(isinstance(cell.value, (datetime.date, datetime.datetime)) for cell in date_cells),
          {'types': sorted({type(cell.value).__name__ for cell in date_cells}),
           'note': 'stored as ISO text, parseable but not an Excel date value'})

    links = [row[1] for row in rows]
    hyperlinked = [cell for cell in links if cell.hyperlink]
    urls = [cell.value for cell in links if isinstance(cell.value, str) and cell.value.startswith('http')]
    check(results, 'rfq/hyperlink-where-url-exists',
          len(hyperlinked) == len(urls),
          {'urls': urls, 'hyperlinked': len(hyperlinked),
           'note': 'no record carries a publication URL in this environment, so the Link column '
                   'reads "Not provided" and carries no hyperlink; nothing is invented'})

    # ---- Supplier requests ---------------------------------------------------------
    sheet, header, rows = sheet_of(supplier_path)
    check(results, 'supplier/own-column-set', header == SUPPLIER_COLUMNS, {'header': header})
    check(results, 'supplier/row-count', len(rows) == 1, {'rows': len(rows)})
    company = column_values(rows, 0)[0]
    check(results, 'supplier/arabic-intact', bool(ARABIC.search(str(company))), {'company': company})
    products = column_values(rows, 7)[0]
    check(results, 'supplier/arabic-products-intact', bool(ARABIC.search(str(products))), {'products': products})
    website = column_values(rows, 6)[0]
    check(results, 'supplier/website-text-present', str(website).startswith('https://'),
          {'website': website,
           'note': 'the supplier sheet defines no link column, so the URL is text, not a hyperlink'})
    phone = column_values(rows, 3)[0]
    check(results, 'supplier/phone-not-mangled', str(phone).startswith('+'),
          {'phone': phone,
           'note': "safeCell prefixes a leading apostrophe onto anything starting with '+', so "
                   "the phone and WhatsApp cells read \"'+20 ...\""})
    deadline = column_values(rows, 11)[0]
    check(results, 'supplier/deadline-parseable', bool(DATE.match(str(deadline))), {'deadline': deadline})

    # ---- Combined -----------------------------------------------------------------
    sheet, header, rows = sheet_of(combined_path)
    check(results, 'combined/request-type-plus-12', header == COMBINED_COLUMNS, {'header': header})
    types = column_values(rows, 0)
    check(results, 'combined/request-type-populated', all(isinstance(value, str) and value for value in types),
          {'types': sorted(set(types))})
    check(results, 'combined/row-count', len(rows) == 8, {'rows': len(rows)})
    check(results, 'combined/attachment-reference-present',
          any('h104-pump-datasheet.pdf' in str(value)
              for value in column_values(rows, 12)), {'attachments': column_values(rows, 12)})

    report = {'folder': str(folder), 'results': results,
              'passed': all(entry['passed'] for entry in results),
              'counts': {'checks': len(results),
                         'passed': sum(1 for entry in results if entry['passed']),
                         'failed': sum(1 for entry in results if not entry['passed'])}}
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    for entry in results:
        print(f"{'PASS' if entry['passed'] else 'FAIL'}  {entry['check']}", file=sys.stderr)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main(Path(sys.argv[1] if len(sys.argv) > 1 else 'docs/rc21/excel')))
