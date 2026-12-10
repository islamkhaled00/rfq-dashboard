"""Suppliers, contacts, dispatch records and quotations. No fabricated counts."""
from __future__ import annotations

import json
import time

from .store import BridgeError


def stamp():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


class Directory:
    def __init__(self, store):
        self.store = store
        with store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS suppliers (id TEXT PRIMARY KEY, name TEXT NOT NULL, country TEXT, sectors TEXT, categories TEXT, created_at TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS supplier_contacts (id TEXT PRIMARY KEY, supplier_id TEXT, name TEXT, email TEXT, phone TEXT, UNIQUE(supplier_id,email))')
            db.execute('CREATE TABLE IF NOT EXISTS dispatches (id TEXT PRIMARY KEY, rfq_id TEXT, supplier_id TEXT, channel TEXT, created_at TEXT, UNIQUE(rfq_id,supplier_id))')
            db.execute('CREATE TABLE IF NOT EXISTS quotations (id TEXT PRIMARY KEY, rfq_id TEXT, supplier_id TEXT, status TEXT, amount TEXT, currency TEXT, received_at TEXT, attachments TEXT)')

    def add_supplier(self, ident, name, country=None, sectors=(), categories=()):
        if not ident or not name:
            raise BridgeError(422, 'id and name are required')
        with self.store.tx() as db:
            db.execute('INSERT INTO suppliers VALUES (?,?,?,?,?,?)',
                       (ident, name.strip(), country, json.dumps(sorted(sectors)), json.dumps(sorted(categories)), stamp()))
        return self.supplier(ident)

    def supplier(self, ident):
        with self.store.tx() as db:
            row = db.execute('SELECT * FROM suppliers WHERE id=?', (ident,)).fetchone()
        if not row:
            raise BridgeError(404, 'Supplier not found')
        return dict(id=row[0], name=row[1], country=row[2], sectors=json.loads(row[3]),
                    categories=json.loads(row[4]), created_at=row[5])

    def suppliers(self, query=None):
        with self.store.tx() as db:
            if query:
                rows = db.execute('SELECT id FROM suppliers WHERE name LIKE ? ORDER BY name', (f'%{query}%',)).fetchall()
            else:
                rows = db.execute('SELECT id FROM suppliers ORDER BY name').fetchall()
        return [self.supplier(row[0]) for row in rows]

    def add_contact(self, supplier_id, email, name=None, phone=None):
        self.supplier(supplier_id)
        if '@' not in (email or ''):
            raise BridgeError(422, 'Valid email required')
        ident = supplier_id + ':' + email.lower()
        with self.store.tx() as db:
            try:
                db.execute('INSERT INTO supplier_contacts VALUES (?,?,?,?,?)', (ident, supplier_id, name, email.lower(), phone))
            except Exception:
                raise BridgeError(409, 'Contact already exists')
        return dict(id=ident, supplier_id=supplier_id, email=email.lower(), name=name, phone=phone)

    def dispatch(self, rfq_id, supplier_ids, channel='platform'):
        created = []
        with self.store.tx() as db:
            for supplier in supplier_ids:
                ident = rfq_id + ':' + supplier
                try:
                    db.execute('INSERT INTO dispatches VALUES (?,?,?,?,?)', (ident, rfq_id, supplier, channel, stamp()))
                    created.append(ident)
                except Exception:
                    pass
        return {'rfq_id': rfq_id, 'recipients': self.recipients(rfq_id), 'created': created}

    def recipients(self, rfq_id):
        with self.store.tx() as db:
            rows = db.execute('SELECT supplier_id FROM dispatches WHERE rfq_id=? ORDER BY created_at', (rfq_id,)).fetchall()
        return [row[0] for row in rows]

    def add_quotation(self, ident, rfq_id, supplier_id, status='received', amount=None, currency=None, attachments=()):
        if not ident or not rfq_id or not supplier_id:
            raise BridgeError(422, 'id, rfq_id and supplier_id are required')
        with self.store.tx() as db:
            db.execute('INSERT INTO quotations VALUES (?,?,?,?,?,?,?,?)',
                       (ident, rfq_id, supplier_id, status, amount, currency, stamp(), json.dumps(list(attachments))))
        return self.quotation(ident)

    def quotation(self, ident):
        with self.store.tx() as db:
            row = db.execute('SELECT * FROM quotations WHERE id=?', (ident,)).fetchone()
        if not row:
            raise BridgeError(404, 'Quotation not found')
        return dict(id=row[0], rfq_id=row[1], supplier_id=row[2], status=row[3], amount=row[4],
                    currency=row[5], received_at=row[6], attachments=json.loads(row[7]))

    def quotations(self, rfq_id):
        with self.store.tx() as db:
            rows = db.execute('SELECT id FROM quotations WHERE rfq_id=? ORDER BY received_at', (rfq_id,)).fetchall()
        return [self.quotation(row[0]) for row in rows]

    def counts(self, rfq_id):
        return {'rfq_id': rfq_id, 'suppliers_count': len(self.recipients(rfq_id)),
                'quotations_count': len(self.quotations(rfq_id))}
