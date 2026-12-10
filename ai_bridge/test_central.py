import copy,json,tempfile,unittest
from pathlib import Path
from .store import Store,BridgeError
from .central import Central

def sample(id='CENTRAL-001'):
 p=lambda v:{'ar':v,'en':v}
 return dict(id=id,title=p('Synthetic request'),company=p(''),sector=p('Industrial'),description=p('Specifications'),location=p(''),platform='supply',status='draft',expiry='2027-01-01',offers=[],activity=[],html='<p>Specifications</p>')
class CentralTests(unittest.TestCase):
 def setUp(self):
  scratch=Path(__file__).resolve().parents[2]/'central-qa-scratch';scratch.mkdir(exist_ok=True);self.tmp=tempfile.TemporaryDirectory(dir=scratch);self.s=Store(self.tmp.name);self.c=Central(self.s)
 def tearDown(self):self.tmp.cleanup()
 def test_revision_edit_revokes_approval_and_notifies(self):
  d=self.c.save(sample(),0,'agent');self.assertEqual(d['status'],'pending_review')
  a=self.c.review([dict(id=d['id'],revision=1)],['made-eg','made-sa'],'approve')[0];self.assertEqual(a['status'],'approved')
  n=self.c.save(sample(),1,'agent');self.assertEqual(n['revision'],2);self.assertIsNone(n['approved_hash']);self.assertEqual(n['targets'],[])
  with self.assertRaises(BridgeError):self.c.dispatch(n['id'],1)
  self.assertEqual(self.c.events()[0]['action'],'edited_approval_revoked')
 def test_batch_stale_rejects_all_and_targets_are_bound(self):
  a=self.c.save(sample('A'),0);b=self.c.save(sample('B'),0)
  with self.assertRaises(BridgeError):self.c.review([{'id':'A','revision':1},{'id':'B','revision':2}],['made-eg'],'approve')
  self.assertEqual(self.c.get('A')['status'],'pending_review')
  for targets in [[],['unknown'],['made-eg','made-eg']]:
   with self.assertRaises(BridgeError):self.c.review([{'id':'A','revision':1}],targets,'approve')
  out=self.c.review([{'id':'A','revision':1},{'id':'B','revision':1}],['made-eg'],'approve');self.assertEqual(len(out),2)
 def test_unconnected_never_publishes_or_creates_remote_ids(self):
  d=self.c.save(sample(),0)
  with self.assertRaises(BridgeError):self.c.dispatch(d['id'],1)
  self.c.review([{'id':d['id'],'revision':1}],['made-eg','tenders-sa'],'approve')
  result=self.c.dispatch(d['id'],1);self.assertEqual(len(result['delivery']),2);self.assertTrue(all(x['status']=='not_connected' and x['published'] is False and 'remote_id' not in x for x in result['delivery']))
 def test_active_html_and_agent_soft_delete_are_rejected(self):
  for markup in ['<script>alert(1)</script>','<img src=x onerror="alert(1)">','<a href="javascript:alert(1)">x</a>']:
   r=sample();r['html']=markup
   with self.assertRaises(BridgeError):self.c.save(r,0,'agent')
  r=sample();r['collection']='deleted'
  with self.assertRaises(BridgeError):self.c.save(r,0,'agent')
 def test_document_schema_rejects_incompatible_nested_values(self):
  fields={k:'' for k in ('title','company','phone','email','expiry','reference','status','publication','delivery-location','delivery-terms')}
  for key,limit in [('expiry',32),('reference',256),('status',32),('publication',32)]:
   for text in ['x'*(limit+1),'😀'*(limit//2+1)]:
    with self.subTest(field=key,unicode=text.startswith('😀')):
     r=sample();r['documents']={'en':{'fields':{**fields,key:text},'html':'','sectors':[]}}
     with self.assertRaises(BridgeError):self.c.save(r,0,'agent')
     self.assertEqual(self.c.list(),[])
  for meta in [None,False,[],{}]:
   r=sample();r['reporting']=meta
   with self.assertRaises(BridgeError):self.c.save(r,0,'agent')
  for extra in [{'collection':'invalid'},{'html':{'ar':'x'}}]:
   r=sample();r['offers']=[dict(id='Q',company={'ar':'','en':''},note={'ar':'','en':''},**extra)]
   with self.assertRaises(BridgeError):self.c.save(r,0,'agent')
 def test_http_owner_origin_csrf_and_agent_cannot_approve(self):
  from starlette.testclient import TestClient
  from .server import create_app
  import html,re
  app=create_app(Path(self.tmp.name)/'http',port=58783,ui_origin='http://127.0.0.1:8797')
  with TestClient(app,base_url='http://127.0.0.1:58783') as client:
   self.assertEqual(client.get('/api/ai/central/requests').status_code,401)
   text=(Path(self.tmp.name)/'http/owner-access.html').read_text(encoding='utf8');link=html.unescape(re.search(r'href="([^"]+)"',text)[1]);client.get(link,follow_redirects=False)
   headers={'Origin':'http://127.0.0.1:8797','X-RFQ-Review':'1'}
   data={'record':sample(),'revision':0}
   self.assertEqual(client.post('/api/ai/central/draft',json=data).status_code,403)
   self.assertEqual(client.post('/api/ai/central/draft',json=data,headers={**headers,'Origin':'http://evil.invalid'}).status_code,403)
   self.assertEqual(client.post('/api/ai/central/draft',json=data,headers=headers).status_code,200)
   token=client.post('/api/ai/agent-key',json={},headers=headers).json()['token']
   client.cookies.clear()
   self.assertEqual(client.post('/api/ai/central/review',json={'items':[{'id':'CENTRAL-001','revision':1}],'targets':['made-eg'],'decision':'approve'},headers={**headers,'Authorization':'Bearer '+token}).status_code,401)
if __name__=='__main__':unittest.main()
