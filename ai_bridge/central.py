"""Owner-reviewed versioned drafts. No network connector or platform writes."""
import json, hashlib, re, time
from datetime import date
from html.parser import HTMLParser
from .store import BridgeError, encode, now
PLATFORMS=[f'{kind}-{country}' for kind in ('made','tenders') for country in ('eg','sa','ae','qa','bh','kw','om')]

# ==========================================================================================
# RC.2.1 - one record table, two request categories.
# A supplier request is not a second subsystem: it is the same versioned draft, with
# ``request_type`` added and a reference from its own series. ``rfq`` is the default, so every
# row written before this existed is still a valid RFQ and its id is unchanged.
# ==========================================================================================
REQUEST_TYPES = ('rfq', 'supplier_request')

#: One counter per category that owns a reference series. An RFQ keeps whatever reference its
#: caller supplies (unchanged behaviour); a supplier request is numbered by the store, inside
#: the same write transaction that stores it, so two concurrent creates cannot share a number.
SERIES = {'supplier_request': {'name': 'sr', 'prefix': 'SR-', 'width': 6}}
REFERENCE_PATTERN = {'supplier_request': re.compile(r'SR-\d{6,12}')}


def request_type(record):
    """The category of a stored or submitted record; absent means ``rfq``."""
    value = record.get('request_type') if isinstance(record, dict) else None
    return value if value in REQUEST_TYPES else 'rfq'


class ContentCheck(HTMLParser):
 def handle_starttag(self,tag,attrs):
  if tag.lower() in {'script','iframe','object','embed','svg','math','form','input','button','style','link','meta','base'}:raise ValueError('Unsupported active HTML')
  for k,v in attrs:
   v=v or '';compact=re.sub(r'\s','',v).lower()
   if k.lower().startswith('on') or k.lower() in {'srcdoc','formaction'}:raise ValueError('Active HTML attribute')
   if k.lower() in {'src','href','xlink:href'} and (compact.startswith(('javascript:','vbscript:','file:')) or (compact.startswith('data:') and not compact.startswith(('data:image/png;','data:image/jpeg;','data:image/webp;')))):raise ValueError('Unsafe URL')
   if k.lower()=='style' and any(x in compact for x in ('expression','url(','@import','behavior','\\')):raise ValueError('Unsupported CSS')
def text_length(value):return len(value.encode('utf-16-le'))//2
def attachment_ceiling():
    """The same authorized limit the transfer routes enforce, read at call time.

    A second hardcoded number here would silently disagree with the operator's configuration.
    """
    from .transfers import max_bytes
    return max_bytes()


# Large attachments are approved (>= 25 MiB); the manifest bound must not keep the old
# 10 MiB limit, which would have rejected any attachment above it.
MAX_ATTACHMENT_BYTES = 26 * 1024 * 1024


def validate_record(value):
 try:
  if not isinstance(value,dict) or not re.fullmatch(r'[A-Za-z0-9-]{1,64}',value.get('id','')):raise ValueError('ID')
  value=json.loads(encode(value));value.pop('control',None)
  nested=value.pop('supplier',None)
  if isinstance(nested,dict):
   # The dashboard posts its supplier form as a nested block; the stored contract is flat. Lift it
   # before the field check (the form's values win over the flat fields of the revision it opened).
   def lifted(item):
    if item is None:return None
    if not isinstance(item,str):raise ValueError('Supplier field')
    return item
   for nested_key,flat_key in (('contactPerson','contact'),('country','location'),('products','products')):
    item=lifted(nested.get(nested_key))
    if item is not None:value[flat_key]={'ar':item,'en':item}
   for nested_key,flat_key in (('email','email'),('phone','phone'),('whatsapp','whatsapp'),('website','website'),('relatedRfq','related_rfq')):
    item=lifted(nested.get(nested_key))
    if item is not None:value[flat_key]=item
  if not set(value)<= {'id','title','company','sector','description','location','platform','status','expiry','reference','reporting','collection','documents','html','offers','activity','request_type','contact','email','phone','whatsapp','website','received_at','products','source_platform','related_rfq','attachments'}:raise ValueError('Unknown record fields')
  kind=request_type(value)
  if 'request_type' in value and value['request_type'] not in REQUEST_TYPES:raise BridgeError(422,f"invalid_request_type: {str(value['request_type'])[:32]!r} is not one of {', '.join(REQUEST_TYPES)}")
  if kind=='supplier_request':
   # A supplier request is written from the fields it actually carries, so the RFQ-only
   # skeleton defaults are supplied here instead of being demanded from the caller.
   for field,default in (('platform','supply'),('status','draft'),('expiry',''),('offers',[]),('activity',[])):
    if field not in value:value[field]=default
  if len(encode(value).encode())>230000:raise ValueError('Snapshot too large')
  for k in ('title','company','sector','description','location'):
   if not isinstance(value.get(k),dict) or set(value[k])!={'ar','en'} or any(type(v) is not str or text_length(v)>20000 for v in value[k].values()):raise ValueError('Bilingual fields')
  if value.get('platform') not in ('supply','build','industry') or value.get('status') not in ('draft','pending','approved','published','closed'):raise ValueError('Enums')
  if value.get('collection','active') not in ('active','archived','deleted') or type(value.get('expiry')) is not str or text_length(value['expiry'])>32:raise ValueError('Collection/deadline')
  if not isinstance(value.get('offers'),list) or len(value['offers'])>500 or not isinstance(value.get('activity'),list) or len(value['activity'])>2000:raise ValueError('Collections')
  def pair(v):return isinstance(v,dict) and set(v)=={'ar','en'} and all(type(x) is str and text_length(x)<=20000 for x in v.values())
  if any(not pair(x) for x in value['activity']):raise ValueError('Activity')
  for offer in value['offers']:
   if not isinstance(offer,dict) or not isinstance(offer.get('id'),str) or text_length(offer['id'])>128 or not pair(offer.get('company')) or not pair(offer.get('note')):raise ValueError('Offer')
   if 'collection' in offer and offer['collection'] not in ('active','archived','deleted'):raise ValueError('Offer collection')
   if 'html' in offer:
    if not isinstance(offer['html'],dict) or set(offer['html'])!={'ar','en'} or any(type(v) is not str or text_length(v)>60000 for v in offer['html'].values()):raise ValueError('Offer HTML')
    for markup in offer['html'].values():
     parser=ContentCheck(convert_charrefs=True);parser.feed(markup);parser.close()
  if 'reference' in value and (type(value['reference']) is not str or text_length(value['reference'])>256):raise ValueError('Reference')
  if 'reporting' in value:
   meta=value['reporting']
   if not isinstance(meta,dict) or meta.get('platformId') not in PLATFORMS or not set(meta)<={'platformId','reference','publishedAt','expiresAt','sectorId'}:raise ValueError('Platform metadata')
   for k,limit in [('reference',256),('publishedAt',64),('expiresAt',64),('sectorId',128)]:
    if k in meta and (type(meta[k]) is not str or text_length(meta[k])>limit):raise ValueError('Metadata field')
  docs=value.get('documents',{})
  if not isinstance(docs,dict) or not set(docs)<= {'ar','en'}:raise ValueError('Languages')
  strings=[value.get('html','')]
  for doc in docs.values():
   if not isinstance(doc,dict) or not isinstance(doc.get('fields'),dict) or not {'title','company','phone','email','expiry','reference','status','publication','delivery-location','delivery-terms'}<=set(doc['fields']) or not isinstance(doc.get('sectors'),list) or len(doc['sectors'])>200:raise ValueError('Document')
   if any(type(v) is not str or text_length(v)>20000 for v in doc['fields'].values()) or any(type(v) is not str or text_length(v)>20000 for v in doc['sectors']):raise ValueError('Document field')
   if 'html' not in doc:raise ValueError('Document HTML required')
   for field,limit in [('expiry',32),('reference',256),('status',32),('publication',32)]:
    if text_length(doc['fields'][field])>limit:raise ValueError('Document field bound')
   manifest=doc.get('attachmentManifest',[])
   if not isinstance(manifest,list) or len(manifest)>3:raise ValueError('Attachment manifest')
   seen=set()
   for f in manifest:
    if not isinstance(f,dict) or set(f)!={'slot','name','size','type','sha256'} or type(f['slot']) is not int or f['slot'] not in (0,1,2) or f['slot'] in seen or type(f['size']) is not int or not 0<=f['size']<=attachment_ceiling() or not isinstance(f['name'],str) or text_length(f['name'])>256 or not isinstance(f['type'],str) or text_length(f['type'])>256 or not re.fullmatch('[a-f0-9]{64}',f['sha256']):raise ValueError('Attachment manifest item')
    seen.add(f['slot'])
   strings.append(doc.get('html',''))
  for markup in strings:
   if type(markup) is not str or text_length(markup)>60000:raise ValueError('HTML size')
   parser=ContentCheck(convert_charrefs=True);parser.feed(markup);parser.close()
  if kind=='supplier_request':
      _validate_supplier_request(value)
  return value
 except BridgeError:raise
 except (ValueError,TypeError,KeyError,AttributeError):raise BridgeError(422,'Invalid or active draft snapshot') from None


#: record field -> the requirement it carries, so a refusal names the field the caller must fill.
SUPPLIER_REQUEST_REQUIRED = (
    ('title', 'title'), ('company', 'supplier'), ('contact', 'contact'),
    ('sector', 'sector'), ('description', 'description'),
    ('products', 'products'), ('location', 'country'),
)
#: The record keeps the RFQ skeleton (`location` is the country, `company` the supplier's name),
#: so the frozen twelve-column workbook and the archive's master sheet show both types with no
#: second mapping.
EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+")
PHONE = re.compile(r'[0-9+()\-.\s]{4,40}')
WEB = re.compile(r'https?://[^\s]{3,290}')
STAMP = re.compile(r'\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?')
RECORD_ID = re.compile(r'[A-Za-z0-9._:-]{1,128}')
DIGEST64 = re.compile(r'[a-f0-9]{64}')
MAX_SUPPLIER_ATTACHMENTS = 20


def _pair(value, name):
    if isinstance(value, dict) and set(value) == {'ar', 'en'} and all(
            type(text) is str and text_length(text) <= 20000 for text in value.values()):
        return value
    raise BridgeError(422, f'invalid_supplier_request: {name} must be an "ar"/"en" pair of strings')


def _filled(pair):
    return any(pair[lang].strip() for lang in ('ar', 'en'))


def _scalar(value, field, limit, pattern=None):
    """One required scalar: present, in bounds, and matching its own pattern when it has one."""
    if type(value) is not str or not value.strip():
        raise BridgeError(422, f'supplier_request_{field}_required: the {field} is empty')
    text = value.strip()
    if text_length(text) > limit:
        raise BridgeError(422, f'invalid_supplier_request_{field}: longer than {limit} characters')
    if pattern is not None and not pattern.fullmatch(text):
        raise BridgeError(422, f'invalid_supplier_request_{field}: {text[:64]!r} is not a valid {field}')
    return text


def _validate_supplier_request(value):
    """Every mandatory supplier-request field, refused by its own name when it is empty.

    An RFQ is a demand this bridge publishes; a supplier request is an offer it received, so the
    fields differ even though the record, the store, the revision history, the approvals and the
    publication path are shared. The rules below are the whole of the additional contract.
    """
    for field, requirement in SUPPLIER_REQUEST_REQUIRED:
        if not _filled(_pair(value.get(field), field)):
            raise BridgeError(422, f'supplier_request_{requirement}_required: the {requirement} '
                                   f'is empty')
    _scalar(value.get('email'), 'email', 300, EMAIL)
    phone = _scalar(value.get('phone'), 'phone', 40, PHONE)
    whatsapp = _scalar(value.get('whatsapp'), 'whatsapp', 40, PHONE)
    for field, text in (('phone', phone), ('whatsapp', whatsapp)):
        if sum(character.isdigit() for character in text) < 4:
            raise BridgeError(422, f'invalid_supplier_request_{field}: {text[:40]!r} carries fewer '
                                   f'than four digits')
    website = value.get('website', '')
    if type(website) is not str:
        raise BridgeError(422, 'invalid_supplier_request_website: the website must be a string')
    if website.strip():
        target = website.strip()
        if not WEB.fullmatch(target) or '.' not in target.split('://', 1)[1].split('/')[0]:
            raise BridgeError(422, f'invalid_supplier_request_website: {target[:64]!r} is not an '
                                   f'http(s) address')
    source = value.get('source_platform')
    if type(source) is not str or not source.strip():
        raise BridgeError(422, 'supplier_request_source_platform_required: the source platform '
                               'the request was received from is empty')
    if text_length(source.strip()) > 128 or any(ord(character) < 32 for character in source):
        raise BridgeError(422, 'invalid_supplier_request_source_platform: the source platform '
                               'must be one line of at most 128 characters')
    received = value.get('received_at')
    if type(received) is not str or not received.strip():
        raise BridgeError(422, 'supplier_request_received_at_required: when the request was '
                               'received is empty')
    if not STAMP.fullmatch(received.strip()):
        raise BridgeError(422, f'invalid_supplier_request_received_at: {received[:32]!r} is not a '
                               f'calendar date (YYYY-MM-DD) or an ISO timestamp')
    try:
        date.fromisoformat(received.strip()[:10])
    except ValueError:
        raise BridgeError(422, f'invalid_supplier_request_received_at: {received[:32]!r} is not a '
                               f'calendar date') from None
    attachments = value.get('attachments')
    if not isinstance(attachments, list):
        raise BridgeError(422, 'supplier_request_attachments_required: attachments must be a list '
                               '(empty when nothing was attached)')
    if len(attachments) > MAX_SUPPLIER_ATTACHMENTS:
        raise BridgeError(422, f'invalid_supplier_request_attachments: {len(attachments)} items, '
                               f'at most {MAX_SUPPLIER_ATTACHMENTS} are stored')
    seen = set()
    for item in attachments:
        if not isinstance(item, dict) or set(item) != {'name', 'size', 'type', 'sha256'}:
            raise BridgeError(422, 'invalid_supplier_request_attachments: every item carries '
                                   'name, size, type and sha256')
        if type(item['size']) is not int or not 0 <= item['size'] <= attachment_ceiling():
            raise BridgeError(422, 'invalid_supplier_request_attachments: size out of range')
        if not isinstance(item['name'], str) or not item['name'].strip() or text_length(item['name']) > 256:
            raise BridgeError(422, 'invalid_supplier_request_attachments: invalid name')
        if not isinstance(item['type'], str) or text_length(item['type']) > 256:
            raise BridgeError(422, 'invalid_supplier_request_attachments: invalid type')
        if not DIGEST64.fullmatch(item['sha256']):
            raise BridgeError(422, 'invalid_supplier_request_attachments: sha256 must be 64 hex '
                                   'characters')
        if item['sha256'] in seen:
            raise BridgeError(422, 'invalid_supplier_request_attachments: the same digest appears '
                                   'twice')
        seen.add(item['sha256'])
    related = value.get('related_rfq')
    if related is not None and not (isinstance(related, str) and RECORD_ID.fullmatch(related.strip())):
        raise BridgeError(422, 'invalid_supplier_request_related_rfq: a related RFQ is a record id '
                               'or reference (letters, digits and . _ : -)')
    if 'reference' in value and not REFERENCE_PATTERN['supplier_request'].fullmatch(value['reference']):
        raise BridgeError(422, 'invalid_supplier_request_reference: a supplier request reference is '
                               'SR-000001 (at least six digits)')
    return value


class Central:
 def __init__(self,store):
  self.store=store
  with store.tx() as db:
   db.execute('CREATE TABLE IF NOT EXISTS central_drafts (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
   db.execute('CREATE TABLE IF NOT EXISTS central_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL)')
   db.execute('CREATE TABLE IF NOT EXISTS central_versions (id TEXT NOT NULL,revision INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(id,revision))')
   # One row per reference series. It is a counter, not a record: the draft remains the record,
   # and the counter is only read and advanced inside the write transaction that stores it.
   db.execute('CREATE TABLE IF NOT EXISTS central_references (series TEXT PRIMARY KEY, next_value INTEGER NOT NULL)')
 @staticmethod
 def _get(db,id):
  row=db.execute('SELECT payload FROM central_drafts WHERE id=?',(id,)).fetchone()
  if not row:raise BridgeError(404,'Draft not found')
  return json.loads(row[0])
 def get(self,id):
  with self.store.tx() as db:return self._get(db,id)
 def list(self):
  with self.store.tx() as db:return [json.loads(r[0]) for r in db.execute('SELECT payload FROM central_drafts ORDER BY rowid DESC')]
 @staticmethod
 def _event(db,id,action,revision,actor):db.execute('INSERT INTO central_events(payload) VALUES (?)',(encode(dict(id=id,action=action,revision=revision,actor=actor,at=now())),))
 def events(self):
  with self.store.tx() as db:return [json.loads(r[0]) for r in db.execute('SELECT payload FROM central_events ORDER BY seq DESC LIMIT 200')]
 def history(self,id):
  with self.store.tx() as db:return [json.loads(r[0]) for r in db.execute('SELECT payload FROM central_versions WHERE id=? ORDER BY revision DESC LIMIT 50',(id,))]
 def archive(self, ident, actor='owner'):
     doc = self.get(ident)
     record = dict(doc.get('record') or {})
     record['collection'] = 'archived'
     return self.save(record, doc.get('revision'), actor)

 def restore(self, ident, actor='owner'):
     doc = self.get(ident)
     record = dict(doc.get('record') or {})
     record['collection'] = 'active'
     return self.save(record, doc.get('revision'), actor)

 def save(self,record,revision,actor='owner'):
  record=validate_record(record)
  if type(revision) is not int or revision<0:raise BridgeError(422,'Revision must be a nonnegative integer')
  if actor not in ('owner','agent'):raise BridgeError(403,'Unknown actor')
  kind=request_type(record)
  with self.store.tx() as db:
   row=db.execute('SELECT payload FROM central_drafts WHERE id=?',(record['id'],)).fetchone();old=json.loads(row[0]) if row else None
   if (old['revision'] if old else 0)!=revision:raise BridgeError(409,'Revision conflict; reload and review current content')
   if old and request_type(old.get('record') or {})!=kind:raise BridgeError(422,f'request_type_immutable: {record["id"]} is stored as a {request_type(old.get("record") or {})} and cannot become a {kind}')
   if kind=='supplier_request':record=self._numbered(db,record,old)
   if actor=='agent' and (record.get('collection','active')!='active' or (old and old['record'].get('collection','active')!='active')):raise BridgeError(403,'Agent cannot move or edit inactive requests')
   if not old and db.execute('SELECT COUNT(*) FROM central_drafts').fetchone()[0]>=500:raise BridgeError(422,'Local draft limit reached')
   record['status']='pending';payload=encode(record);content_hash=hashlib.sha256(payload.encode()).hexdigest()
   item=dict(id=record['id'],revision=revision+1,status='pending_review',record=record,content_hash=content_hash,targets=[],approved_hash=None,updated_at=now(),actor=actor,delivery=[])
   total=db.execute('SELECT COALESCE(SUM(LENGTH(CAST(payload AS BLOB))),0) FROM central_drafts WHERE id!=?',(item['id'],)).fetchone()[0]
   if total+len(encode(item).encode())>5000000:raise BridgeError(422,'Local aggregate draft storage limit reached')
   db.execute('INSERT INTO central_drafts VALUES (?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',(item['id'],encode(item)))
   db.execute('INSERT INTO central_versions VALUES (?,?,?)',(item['id'],item['revision'],encode(item)))
   self._event(db,item['id'],'edited_approval_revoked' if old else 'submitted',item['revision'],actor)
   return item

 # ------------------------------------------------ independent reference series
 def _numbered(self,db,record,old):
  """Give a supplier request its number from its own series, in this write transaction.

  A reference already on the stored row is kept: the number is part of the record's identity, so
  an edit cannot renumber it and a replayed archive keeps the reference it carried. A new row
  with an explicit reference is checked for collisions instead of silently sharing a number.
  """
  stored=(old or {}).get('record') or {}
  wanted=str(record.get('reference') or '').strip()
  held=str(stored.get('reference') or '').strip()
  if old is not None:
   if wanted and held and wanted!=held:raise BridgeError(409,f'reference_immutable: {record["id"]} is {held}')
   if held:return {**record,'reference':held}
   wanted=''
  if wanted:
   if self._taken(db,wanted):raise BridgeError(409,f'duplicate_supplier_reference: {wanted} is already used by another request')
  else:
   wanted=self._allocate(db)
  return {**record,'reference':wanted}

 @staticmethod
 def _taken(db,reference):
  # The payload is written by `encode`, so the key/value pair appears verbatim and a LIKE with no
  # wildcard in it is an exact match. Every draft lives in this one table, so an RFQ reference and
  # a supplier-request number are compared against the same set.
  return bool(db.execute('SELECT 1 FROM central_drafts WHERE payload LIKE ? LIMIT 1',(f'%"reference":"{reference}"%',)).fetchone())

 def _allocate(self,db,kind='supplier_request'):
  series=SERIES[kind]
  row=db.execute('SELECT next_value FROM central_references WHERE series=?',(series['name'],)).fetchone()
  value=int(row[0]) if row else 1
  while True:
   candidate=f"{series['prefix']}{value:0{series['width']}d}"
   if not self._taken(db,candidate):break
   value+=1
  db.execute('INSERT INTO central_references(series,next_value) VALUES (?,?) ON CONFLICT(series) DO UPDATE SET next_value=excluded.next_value',(series['name'],value+1))
  return candidate

 def reference_series(self):
  """The next number each series will hand out. Observability only; nothing decides with it."""
  with self.store.tx() as db:
   stored=dict(db.execute('SELECT series,next_value FROM central_references'))
  return {kind:{'series':config['name'],'prefix':config['prefix'],
               'next':int(stored.get(config['name'],1))} for kind,config in SERIES.items()}

 def review(self,items,targets,decision):
  if decision not in ('approve','reject') or not isinstance(items,list) or not items or len(items)>500 or not isinstance(targets,list) or len(targets)!=len(set(targets)) or not set(targets)<=set(PLATFORMS) or (decision=='approve' and not targets):raise BridgeError(422,'Select exact drafts and valid target platforms')
  if len({x.get('id') for x in items if isinstance(x,dict)})!=len(items):raise BridgeError(422,'Duplicate or invalid selections')
  with self.store.tx() as db:
   selected=[]
   for spec in items:
    if set(spec)!={'id','revision'} or type(spec['revision']) is not int:raise BridgeError(422,'Invalid version selection')
    item=self._get(db,spec['id'])
    if item['revision']!=spec['revision'] or item['status']!='pending_review' or item['record'].get('collection','active')!='active':raise BridgeError(409,'Selection changed or is not pending/active')
    selected.append(item)
   for item in selected:
    item.update(status='approved' if decision=='approve' else 'rejected',targets=list(targets) if decision=='approve' else [],approved_hash=item['content_hash'] if decision=='approve' else None)
    db.execute('UPDATE central_drafts SET payload=? WHERE id=?',(encode(item),item['id']));self._event(db,item['id'],decision,item['revision'],'owner')
   return selected
 def dispatch(self,id,revision):
  with self.store.tx() as db:
   item=self._get(db,id)
   if type(revision) is not int or item['revision']!=revision or item['status']!='approved' or item['approved_hash']!=item['content_hash'] or item['record'].get('collection','active')!='active':raise BridgeError(409,'Exact current owner-approved revision required')
   # No outgoing transport is configured. Never invent a remote ID or successful publication.
   item['delivery']=[dict(platformId=p,status='not_connected',published=False,error='Engineer connector and platform permission not configured') for p in item['targets']]
   db.execute('UPDATE central_drafts SET payload=? WHERE id=?',(encode(item),id));self._event(db,id,'distribution_blocked_unconnected',revision,'owner')
   return item


class Sectors:
    """A real sector resource, seeded from the requests that already carry a label.

    Before this, ``list_sectors`` was an aggregate over the stored requests: a sector existed
    only as long as some request mentioned it, and the console could not create, rename or
    delete one. The table below is the resource. Three rules make the change safe:

    * **Nothing disappears.** The first listing (and every one after it) seeds a row for each
      label already visible on a stored request, so the aggregate the previous build reported
      is still there - as rows that can now be managed.
    * **The count stays honest.** ``requests`` is recomputed from the stored requests on every
      listing, so a row can never claim usage that the store does not show.
    * **A deletion cannot orphan live data.** Deleting a sector that a non-archived request
      references is refused (409 ``sector_in_use``, naming the requests). The explicit
      alternative is ``reassign_to``: every referencing request is rewritten to the target
      sector through :meth:`Central.save` - a real, revision-bumping edit - and only then is
      the row deleted. Archived requests keep their historical label, because history is not
      a live reference.
    """

    #: A label bound, matching the record's own ``sector`` field (20000 UTF-16 units each side).
    LABEL_LIMIT = 200

    def __init__(self, store, central=None):
        self.store = store
        self.central = central
        with store.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS sectors (id TEXT PRIMARY KEY, ar TEXT NOT NULL, '
                       "en TEXT NOT NULL, requests INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL "
                       "DEFAULT 'seed', created REAL NOT NULL, updated REAL NOT NULL, "
                       'deleted INTEGER NOT NULL DEFAULT 0)')
            db.execute('CREATE INDEX IF NOT EXISTS sectors_label ON sectors (ar, en)')
            db.execute('CREATE INDEX IF NOT EXISTS sectors_live ON sectors (deleted)')

    # -- helpers ---------------------------------------------------------------------------
    @staticmethod
    def ident(ar, en):
        """A stable id for a label pair, so seeding twice can never create a second row."""
        digest = hashlib.sha256(('sector\x00' + ar + '\x00' + en).encode('utf-8')).hexdigest()
        return 'sec-' + digest[:16]

    @staticmethod
    def label(value, name='sector'):
        if not isinstance(value, str):
            raise BridgeError(422, f'invalid_{name}: a sector needs an Arabic and an English label')
        text = value.strip()
        if not text:
            raise BridgeError(422, f'invalid_{name}: the label is empty')
        if text_length(text) > Sectors.LABEL_LIMIT:
            raise BridgeError(422, f'invalid_{name}: the label is longer than '
                                   f'{Sectors.LABEL_LIMIT} characters')
        return text

    @staticmethod
    def _used(items):
        """(ar, en) -> [request id] for every non-archived request carrying that label."""
        used = {}
        for item in items or []:
            record = (item or {}).get('record') or {}
            if record.get('collection', 'active') != 'active':
                continue
            label = record.get('sector') or {}
            ar, en = str(label.get('ar') or ''), str(label.get('en') or '')
            if ar or en:
                used.setdefault((ar, en), []).append(str((item or {}).get('id') or ''))
        return used

    def seed(self, items):
        """Create a row for every label the stored requests already carry. Idempotent."""
        used = self._used(items)
        now = time.time()
        with self.store.tx() as db:
            for (ar, en) in sorted(used):
                db.execute('INSERT OR IGNORE INTO sectors (id, ar, en, requests, source, created, '
                           'updated, deleted) VALUES (?,?,?,?,?,?,?,0)',
                           (self.ident(ar, en), ar, en, len(used[(ar, en)]), 'seed', now, now))
            # A label that comes back into use resurrects a seeded row that was removed; the
            # owner's own rows are never resurrected by data, only by an explicit create.
            for (ar, en) in sorted(used):
                db.execute("UPDATE sectors SET deleted=0 WHERE id=? AND source='seed' AND deleted=1",
                           (self.ident(ar, en),))
        return len(used)

    def list(self, items=None):
        """Every live sector, with the request count recomputed from the stored requests."""
        if items is not None:
            self.seed(items)
        used = self._used(items) if items is not None else None
        with self.store.tx() as db:
            rows = db.execute('SELECT id, ar, en, requests, source, created, updated FROM sectors '
                              'WHERE deleted=0 ORDER BY en, ar').fetchall()
        items_out = []
        for row in rows:
            ident, ar, en, stored, source, created, updated = row
            count = len(used.get((ar, en), [])) if used is not None else int(stored or 0)
            items_out.append({'id': ident, 'ar': ar, 'en': en, 'label': en or ar,
                              'requests': count, 'source': source,
                              'created_at': _iso_epoch(created), 'updated_at': _iso_epoch(updated)})
        return {'items': items_out, 'total': len(items_out), 'resource': 'sectors'}

    def get(self, ident):
        with self.store.tx() as db:
            row = db.execute('SELECT id, ar, en, requests, source, created, updated FROM sectors '
                             'WHERE id=? AND deleted=0', (str(ident or ''),)).fetchone()
        if not row:
            raise BridgeError(404, f'unknown_sector: {str(ident)[:64]!r} is not a sector on this '
                                   f'bridge')
        return {'id': row[0], 'ar': row[1], 'en': row[2], 'label': row[2] or row[1],
                'requests': int(row[3] or 0), 'source': row[4],
                'created_at': _iso_epoch(row[5]), 'updated_at': _iso_epoch(row[6])}

    def create(self, ar, en):
        ar, en = self.label(ar, 'sector_ar'), self.label(en, 'sector_en')
        ident = self.ident(ar, en)
        now = time.time()
        with self.store.tx() as db:
            row = db.execute('SELECT id, deleted FROM sectors WHERE id=?', (ident,)).fetchone()
            if row and not row[1]:
                raise BridgeError(409, f'sector_exists: {en!r} already exists as {ident}')
            if row:
                # The same label is being restored after an explicit delete: reuse the id so a
                # request that still names it keeps pointing at one row.
                db.execute("UPDATE sectors SET deleted=0, source='owner', updated=? WHERE id=?",
                           (now, ident))
            else:
                db.execute('INSERT INTO sectors (id, ar, en, requests, source, created, updated, '
                           'deleted) VALUES (?,?,?,0,?,?,?,0)',
                           (ident, ar, en, 'owner', now, now))
        return self.get(ident)

    def rename(self, ident, ar=None, en=None):
        current = self.get(ident)
        new_ar = self.label(ar, 'sector_ar') if ar is not None else current['ar']
        new_en = self.label(en, 'sector_en') if en is not None else current['en']
        if (new_ar, new_en) == (current['ar'], current['en']):
            return current
        clash = self.ident(new_ar, new_en)
        now = time.time()
        with self.store.tx() as db:
            other = db.execute('SELECT id, deleted FROM sectors WHERE id=?', (clash,)).fetchone()
            if other and other[0] != current['id'] and not other[1]:
                raise BridgeError(409, f'sector_exists: another sector already uses {new_en!r}')
            db.execute('UPDATE sectors SET ar=?, en=?, source=?, updated=? WHERE id=?',
                       (new_ar, new_en, 'owner', now, current['id']))
        return self.get(current['id'])

    def delete(self, ident, items=None, reassign_to=None):
        """Remove one sector. Refused while a live request references it, unless reassigned."""
        current = self.get(ident)
        used = self._used(items or [])
        referenced = used.get((current['ar'], current['en']), [])
        target = None
        if reassign_to:
            if str(reassign_to) == current['id']:
                raise BridgeError(422, 'invalid_reassign: a sector cannot be reassigned to itself')
            target = self.get(reassign_to)
            if (target['ar'], target['en']) == (current['ar'], current['en']):
                raise BridgeError(422, 'invalid_reassign: the target sector has the same label')
            if referenced and self.central is None:
                raise BridgeError(503, 'sector_reassign_unavailable: this bridge cannot rewrite '
                                       'requests, so the sector cannot be reassigned here')
            for request_id in referenced:
                stored = self.central.get(request_id)
                record = dict(stored.get('record') or {})
                record['sector'] = {'ar': target['ar'], 'en': target['en']}
                self.central.save(record, stored.get('revision'), 'owner')
        elif referenced:
            raise BridgeError(409, f'sector_in_use: {len(referenced)} active request(s) still use '
                                   f'{current["en"]!r} ({", ".join(sorted(referenced)[:10])}); '
                                   f'archive them first, or pass reassign_to=<sector id>')
        now = time.time()
        with self.store.tx() as db:
            db.execute('UPDATE sectors SET deleted=1, requests=0, updated=? WHERE id=?',
                       (now, current['id']))
        return {'id': current['id'], 'deleted': True, 'label': current['en'],
                'reassigned': len(referenced) if target else 0,
                'reassigned_to': target['id'] if target else None,
                'requests': referenced if not target else []}


def _iso_epoch(value):
    """One stored epoch as the instant the console compares with `Date.parse`."""
    try:
        import time as _time
        return _time.strftime('%Y-%m-%dT%H:%M:%SZ', _time.gmtime(float(value)))
    except (TypeError, ValueError, OSError):
        return ''
