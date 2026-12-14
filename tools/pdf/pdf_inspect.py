"""Read a generated PDF back as text, then answer "whose data is on this page?".

The bridge renders its own report (reportlab + the bundled Amiri face), so the only honest
way to prove that one RFQ's export carries one RFQ's data is to reopen the bytes and read
them. A 200 response, a non-zero file size or a matching SHA-256 says nothing about whose
numbers ended up on the page; extracted text does.

Arabic cells are stored in presentation forms after reshaper + bidi reordering, so the
Arabic labels are not stable strings. The identifiers a leak would actually expose - RFQ
references, attachment filenames, money, ISO dates, platform ids - are ASCII and survive
extraction unchanged, which is what the isolation checks assert on.
"""
from __future__ import annotations

import hashlib
import io
import re

REFERENCE = re.compile(r'REF-[A-Za-z0-9-]+')
MONEY = re.compile(r'\b\d{3,}\.\d{2}\b')
PINNED_DATE = re.compile(r'\b\d{4}-\d{2}-\d{2}\b')
FILENAME = re.compile(r'[A-Za-z0-9_.-]+\.(?:pdf|xlsx|csv|png|zip)')


def sha256(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _reader(blob):
    from pypdf import PdfReader

    return PdfReader(io.BytesIO(blob))


def is_pdf(blob: bytes) -> bool:
    return bool(blob) and blob.startswith(b'%PDF')


def page_count(blob: bytes) -> int:
    return len(_reader(blob).pages)


def extract_text(blob: bytes) -> str:
    """Every page's text, in page order, joined with newlines."""
    return '\n'.join(page.extract_text() or '' for page in _reader(blob).pages)


def document_metadata(blob: bytes) -> dict:
    """Title/author/creator as stored in the document information dictionary."""
    info = _reader(blob).metadata or {}
    return {str(key).lstrip('/'): str(value) for key, value in info.items()}


def embedded_fonts(blob: bytes) -> list:
    """Base font names referenced by the page resources, so an embedded face is provable."""
    found = set()
    for page in _reader(blob).pages:
        resources = page.get('/Resources')
        resources = resources.get_object() if resources is not None else {}
        fonts = (resources or {}).get('/Font')
        fonts = fonts.get_object() if fonts is not None else {}
        for reference in (fonts or {}).values():
            font = reference.get_object()
            name = font.get('/BaseFont')
            if name:
                found.add(str(name))
    return sorted(found)


def references(text: str) -> list:
    """The set of RFQ references visible in the text, sorted."""
    return sorted(set(REFERENCE.findall(text)))


def amounts(text: str) -> list:
    """The set of money-shaped values (d+ . dd) visible in the text, sorted."""
    return sorted(set(MONEY.findall(text)))


def dates(text: str) -> list:
    return sorted(set(PINNED_DATE.findall(text)))


def filenames(text: str) -> list:
    return sorted(set(FILENAME.findall(text)))


def verdict(text: str, present=(), absent=()) -> dict:
    """Which required tokens are missing and which forbidden tokens leaked."""
    missing = [token for token in present if token not in text]
    leaked = [token for token in absent if token in text]
    return {'ok': not missing and not leaked, 'missing': missing, 'leaked': leaked}


def table_row(text: str, starts_with: str):
    """First extracted line that starts with `starts_with`, or ''.

    Text extraction keeps one table row per line once the columns fit, which is how the
    statistics row ("1 4 3 draft: 2") can be asserted field by field instead of guessed.
    """
    for line in text.splitlines():
        if line.strip().startswith(starts_with):
            return line.strip()
    return ''
