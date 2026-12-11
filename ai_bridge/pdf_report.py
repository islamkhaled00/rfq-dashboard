"""Server-side PDF report: Arabic shaping and RTL layout from stored data only.

The caller supplies every number and every string; this module never invents a deadline,
a country or a publication link. Arabic cells are shaped with arabic-reshaper and reordered
with python-bidi, and the Amiri (SIL OFL) font bundled in `assets/fonts` is embedded so the
file renders on a machine that has no Arabic system font at all.
"""
from __future__ import annotations

import io
from pathlib import Path

import arabic_reshaper
from bidi.algorithm import get_display
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

FONT_DIR = Path(__file__).resolve().parents[1] / 'assets' / 'fonts'
FONT_FILE = FONT_DIR / 'Amiri-Regular.ttf'
FONT = 'Amiri'
ACCENT = colors.HexColor('#0F766E')
MUTED = colors.HexColor('#57606A')
RULE = colors.HexColor('#D0D7DE')

LABELS = {
    'ar': {
        'title': 'تقرير تحليل طلبات عروض الأسعار',
        'stats': 'إحصاءات لوحة التحكم',
        'rfqs': 'الطلبات المسجلة',
        'rfq': 'تحليل الطلب',
        'links': 'روابط النشر',
        'specs': 'المواصفات الفنية',
        'generated': 'تاريخ الإصدار',
        'requests': 'إجمالي الطلبات',
        'suppliers': 'الموردون',
        'quotations': 'عروض الأسعار',
        'emails': 'حالة البريد',
        'name': 'الاسم',
        'reference': 'رقم الطلب',
        'platform': 'المنصة',
        'status': 'الحالة',
        'country': 'الدولة',
        'deadline': 'آخر موعد',
        'email': 'حالة البريد',
        'attachments': 'المرفقات',
        'no_links': 'لا يوجد رابط منشور: النشر غير متاح في هذه النسخة، ولم يُختلق أي رابط.',
        'none': 'لا يوجد',
        'page': 'صفحة',
        'lowest': 'أقل عرض',
        'highest': 'أعلى عرض',
        'priced': 'عروض مسعّرة',
    },
    'en': {
        'title': 'RFQ Analysis Report',
        'stats': 'Dashboard statistics',
        'rfqs': 'Stored requests',
        'rfq': 'Request analysis',
        'links': 'Publication links',
        'specs': 'Technical specification',
        'generated': 'Generated',
        'requests': 'Requests total',
        'suppliers': 'Suppliers',
        'quotations': 'Quotations',
        'emails': 'Email states',
        'name': 'Name',
        'reference': 'RFQ-number',
        'platform': 'Platform',
        'status': 'Status',
        'country': 'Country',
        'deadline': 'RFQ last date',
        'email': 'Email status',
        'attachments': 'Attachments',
        'no_links': 'No published link exists: publishing is unavailable in this build, '
                    'and no URL was invented.',
        'none': 'None',
        'page': 'Page',
        'lowest': 'Lowest quotation',
        'highest': 'Highest quotation',
        'priced': 'Priced quotations',
    },
}


def register_font():
    """Register the bundled Amiri font once per process."""
    if FONT not in pdfmetrics.getRegisteredFontNames():
        if not FONT_FILE.is_file():
            raise RuntimeError(f'missing bundled font: {FONT_FILE}')
        pdfmetrics.registerFont(TTFont(FONT, str(FONT_FILE)))
    return FONT


def shape_text(text, language):
    """Arabic shaping + bidi reordering; Latin-only strings are returned untouched."""
    value = '' if text is None else str(text)
    if language != 'ar' or not value:
        return value
    return get_display(arabic_reshaper.reshape(value))


class Report:
    """Holds styles for one language; every string goes through `shape_text` first."""

    def __init__(self, language):
        self.language = 'en' if language == 'en' else 'ar'
        self.labels = LABELS[self.language]
        self.rtl = self.language == 'ar'
        register_font()
        align = TA_RIGHT if self.rtl else 0
        self.styles = {
            'title': ParagraphStyle('title', fontName=FONT, fontSize=20, leading=26,
                                    textColor=ACCENT, alignment=TA_RIGHT if self.rtl else 0),
            'sub': ParagraphStyle('sub', fontName=FONT, fontSize=9, leading=13, textColor=MUTED,
                                  alignment=TA_RIGHT if self.rtl else 0),
            'h2': ParagraphStyle('h2', fontName=FONT, fontSize=13, leading=18, textColor=ACCENT,
                                 spaceBefore=8, spaceAfter=4, alignment=align),
            'body': ParagraphStyle('body', fontName=FONT, fontSize=9.5, leading=14, alignment=align),
            'cell': ParagraphStyle('cell', fontName=FONT, fontSize=7.6, leading=11, alignment=align, splitLongWords=0),
            'head': ParagraphStyle('head', fontName=FONT, fontSize=8.5, leading=12,
                                   textColor=colors.white, alignment=align),
            'stat': ParagraphStyle('stat', fontName=FONT, fontSize=10, leading=15, alignment=TA_CENTER),
        }

    def p(self, text, style='body'):
        return Paragraph(self.text(text), self.styles[style])

    def text(self, value):
        return shape_text(value, self.language)

    def table(self, header, rows, widths=None, right=False):
        data = [[Paragraph(self.text(cell), self.styles['head']) for cell in header]]
        for row in rows:
            data.append([Paragraph(self.text(cell), self.styles['cell']) for cell in row])
        if self.rtl:  # mirror the column order so the first column sits on the right
            data = [list(reversed(line)) for line in data]
        table = Table(data, colWidths=widths, repeatRows=1, hAlign='LEFT' if not self.rtl else 'RIGHT')
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), ACCENT),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.4, RULE),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F6F8FA')]),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ]))
        return table


def build_pdf_report(report, language='ar'):
    """report keys: generated_at, stats[], rfqs[], links[], specs[], rfq (optional)."""
    view = Report(language)
    labels = view.labels
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=16 * mm, rightMargin=16 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
        title=labels['title'], author='RFQ Desk', creator='RFQ Desk bridge',
    )
    story = [view.p(labels['title'], 'title'),
             view.p(f"{labels['generated']}: {report.get('generated_at', '')}", 'sub'),
             Spacer(1, 6 * mm)]

    stats = report.get('stats') or []
    story.append(view.p(labels['stats'], 'h2'))
    story.append(view.table([labels['requests'], labels['suppliers'], labels['quotations'], labels['emails']],
                            [stats], widths=[40 * mm, 40 * mm, 40 * mm, 50 * mm]))
    story.append(Spacer(1, 5 * mm))

    rfqs = report.get('rfqs') or []
    story.append(view.p(labels['rfqs'], 'h2'))
    if rfqs:
        header = [labels['name'], labels['reference'], labels['status'], labels['country'],
                  labels['deadline'], labels['suppliers'], labels['quotations'], labels['email']]
        rows = [[row.get('name', ''), row.get('reference', ''), row.get('status', ''),
                 row.get('country', ''), row.get('deadline', ''),
                 row.get('suppliers', 0), row.get('quotations', 0), row.get('email', '')]
                for row in rfqs]
        widths = [44 * mm, 34 * mm, 17 * mm, 17 * mm, 21 * mm, 13 * mm, 13 * mm, 19 * mm]
        story.append(view.table(header, rows, widths=widths))
    else:
        story.append(view.p(labels['none']))
    story.append(Spacer(1, 5 * mm))

    specs = report.get('specs') or []
    if specs:
        story.append(KeepTogether([view.p(labels['specs'], 'h2'),
                                   view.table(['', ''], [[pair[0], pair[1]] for pair in specs],
                                              widths=[55 * mm, 123 * mm])]))
        story.append(Spacer(1, 5 * mm))

    detail = report.get('rfq')
    if detail:
        story.append(view.p(labels['rfq'], 'h2'))
        pairs = [
            [labels['suppliers'], detail.get('suppliers_count', 0)],
            [labels['quotations'], detail.get('quotations_count', 0)],
            [labels['priced'], (detail.get('quotations') or {}).get('priced', 0)],
            [labels['lowest'], (detail.get('quotations') or {}).get('lowest')],
            [labels['highest'], (detail.get('quotations') or {}).get('highest')],
        ]
        story.append(view.table(['', ''], pairs, widths=[55 * mm, 123 * mm]))
        story.append(Spacer(1, 5 * mm))

    story.append(view.p(labels['links'], 'h2'))
    links = report.get('links') or []
    if links:
        story.append(view.table(['URL'], [[link] for link in links], widths=[178 * mm]))
    else:
        story.append(view.p(labels['no_links'], 'body'))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(16 * mm, 10 * mm, f"RFQ Desk - {labels['page']} {doc.page}")
        canvas.setStrokeColor(RULE)
        canvas.line(16 * mm, 13 * mm, A4[0] - 16 * mm, 13 * mm)
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
