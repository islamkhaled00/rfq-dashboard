"""Synthetic 200-draft arrival through real MCP + owner session, then primary approvals UI."""
import asyncio,html,json,http.cookiejar,re,socket,subprocess,sys,tempfile,time,urllib.request,shutil
from pathlib import Path
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2
R=Path(__file__).resolve().parents[1];BASE='http://127.0.0.1:8798';UI='http://127.0.0.1:8797';COUNT=200
def main():
 scratch=Path(tempfile.mkdtemp(prefix='approvals-volume-',dir=R.parent));private=scratch/'private';jar=http.cookiejar.CookieJar();owner=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar));proc=None;log=None;hidden=[];report={'ok':False,'count':COUNT,'checks':[]}
 def redact(t):
  for s in hidden:t=t.replace(s,'<redacted>')
  return t
 def call(path,body=None):
  req=urllib.request.Request(BASE+'/api/ai'+path,data=json.dumps(body).encode() if body is not None else None,headers={'Origin':UI,'Content-Type':'application/json','X-RFQ-Review':'1'})
  with owner.open(req,timeout=20) as r:return json.loads(r.read())
 try:
  with socket.socket() as s:
   s.settimeout(.3)
   if s.connect_ex(('127.0.0.1',8798))==0:raise RuntimeError('Port8798 already owned; existing service untouched')
  log=open(scratch/'server.log','w',encoding='utf8');proc=subprocess.Popen([sys.executable,'-m','ai_bridge','--port','8798','--data-dir',str(private),'--ui-origin',UI],cwd=R,stdout=log,stderr=log)
  for _ in range(150):
   try:call('/status');break
   except OSError:
    if proc.poll() is not None:raise RuntimeError('Owned service exited')
    time.sleep(.1)
  link=html.unescape(re.search(r'href="([^"]+)"',(private/'owner-access.html').read_text(encoding='utf8'))[1]);hidden.append(link.split('code=')[1]);owner.open(link,timeout=10).close();hidden.extend(c.value for c in jar)
  token=call('/agent-key',{})['token'];hidden.append(token);call('/config',{'enabled':True})
  async def seed():
   async with httpx2.AsyncClient(headers={'Authorization':'Bearer '+token},timeout=30) as client:
    async with streamable_http_client(BASE+'/mcp',http_client=client) as streams:
     async with ClientSession(streams[0],streams[1]) as session:
      await session.initialize();names={t.name for t in (await session.list_tools()).tools}
      assert 'rfq_update_draft' in names and not any(x in names for x in ('approve','publish','delete'))
      p=lambda v:{'ar':v,'en':v}
      for i in range(COUNT):
       rid=f'BULK-{i:03d}'
       record=dict(id=rid,title=p(f'صياغة AI للطلب {i}'),company=p('Synthetic supplier'),sector=p('Industrial'),description=p('Synthetic platform request'),location=p('QA'),platform='supply',status='draft',expiry='2099-01-01',offers=[],activity=[],html='<p>AI-formatted specification</p>',reporting={'platformId':'made-eg','reference':rid,'publishedAt':'2026-12-01'})
       result=await session.call_tool('rfq_update_draft',{'record':record,'revision':0})
       assert not getattr(result,'is_error',False),f'draft {i} rejected'
  asyncio.run(seed())
  items=call('/central/requests')['items']
  assert len(items)==COUNT and all(x['status']=='pending_review' and x['actor']=='agent' for x in items)
  report['checks'].append({'name':'200 agent drafts accepted as pending_review with actor=agent','ok':True})
  state=scratch/'browser-state.json';state.write_text(json.dumps({'cookies':[{'name':c.name,'value':c.value,'domain':'127.0.0.1','path':c.path,'httpOnly':True,'secure':False,'sameSite':'Strict'} for c in jar]}),encoding='utf8')
  run=subprocess.run(['node','tools/check-approvals-volume.mjs'],cwd=R,env={**__import__('os').environ,'RFQ_CENTRAL_STATE':str(state)},capture_output=True,text=True,encoding='utf8',errors='replace',timeout=240)
  print(redact(run.stdout));report['browser_exit_code']=run.returncode
  if run.returncode:raise RuntimeError(redact(run.stderr)[-1500:])
  report['ok']=True
 except Exception as e:report['error']=redact(str(e));print(report['error'])
 finally:
  if proc and proc.poll() is None:proc.terminate();proc.wait(timeout=10)
  if log:log.close()
  for attempt in range(10):
   try:shutil.rmtree(scratch);report['private_test_state_removed']=True;break
   except PermissionError:time.sleep(.2)
  (R/'qa/approvals-volume-integration.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
 return 0 if report['ok'] else 1
if __name__=='__main__':sys.exit(main())
