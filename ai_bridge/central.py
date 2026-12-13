"""Owner-reviewed versioned drafts. No network connector or platform writes."""
import json, hashlib, re
from html.parser import HTMLParser
from .store import BridgeError, encode, now
PLATFORMS=[f'{kind}-{country}' for kind in ('made','tenders') for country in ('eg','sa','ae','qa','bh','kw','om')]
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
  if not set(value)<= {'id','title','company','sector','description','location','platform','status','expiry','reference','reporting','collection','documents','html','offers','activity'}:raise ValueError('Unknown record fields')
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
  return value
 except (ValueError,TypeError,KeyError,AttributeError):raise BridgeError(422,'Invalid or active draft snapshot') from None
class Central:
 def __init__(self,store):
  self.store=store
  with store.tx() as db:
   db.execute('CREATE TABLE IF NOT EXISTS central_drafts (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
   db.execute('CREATE TABLE IF NOT EXISTS central_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL)')
   db.execute('CREATE TABLE IF NOT EXISTS central_versions (id TEXT NOT NULL,revision INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(id,revision))')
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
  with self.store.tx() as db:
   row=db.execute('SELECT payload FROM central_drafts WHERE id=?',(record['id'],)).fetchone();old=json.loads(row[0]) if row else None
   if (old['revision'] if old else 0)!=revision:raise BridgeError(409,'Revision conflict; reload and review current content')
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
