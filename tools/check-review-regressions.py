"""Actual MCP, isolated browser and owner API acceptance; temporary private state only."""
from pathlib import Path
import asyncio,html,hashlib,json,http.cookiejar,re,socket,subprocess,sys,tempfile,time,urllib.request,shutil,os
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2
R=Path(__file__).resolve().parents[1];BASE='http://127.0.0.1:8798';UI='http://127.0.0.1:8797'
def main():
 scratch=Path(tempfile.mkdtemp(prefix='central-integration-',dir=R.parent));private=scratch/'private';jar=http.cookiejar.CookieJar();owner=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar));process=None;log=None;hidden=[];report={'ok':False,'source_sha256':{str(p.relative_to(R)).replace(chr(92),'/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in [R/'src/features/rfq/index.tsx',R/'src/features/rfq/central-api.ts',R/'src/features/rfq/embedded-workspace.tsx']},'scope':'Actual loopback MCP/owner API + synthetic isolated browser. No platform/LLM provider connection.','checks':[]}
 def redact(text):
  for s in hidden:text=text.replace(s,'<redacted>')
  return text
 def call(path,body=None):
  req=urllib.request.Request(BASE+'/api/ai'+path,data=json.dumps(body).encode() if body is not None else None,headers={'Origin':UI,'Content-Type':'application/json','X-RFQ-Review':'1'})
  with owner.open(req,timeout=10) as response:return json.loads(response.read())
 try:
  with socket.socket() as s:
   s.settimeout(.3)
   if s.connect_ex(('127.0.0.1',8798))==0:raise RuntimeError('Port8798 already owned; no existing service touched')
  log=open(scratch/'server.log','w',encoding='utf8');process=subprocess.Popen([sys.executable,'-m','ai_bridge','--port','8798','--data-dir',str(private),'--ui-origin',UI],cwd=R,stdout=log,stderr=log)
  for _ in range(100):
   try:call('/status');break
   except OSError:
    if process.poll() is not None:raise RuntimeError('Owned service exited')
    time.sleep(.1)
  link=html.unescape(re.search(r'href="([^"]+)"',(private/'owner-access.html').read_text(encoding='utf8'))[1]);hidden.append(link.split('code=')[1]);owner.open(link,timeout=10).close();hidden.extend(c.value for c in jar)
  token=call('/agent-key',{})['token'];hidden.append(token);call('/config',{'enabled':True})
  async def seed():
   async with httpx2.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
    async with streamable_http_client(BASE+'/mcp',http_client=client) as streams:
     async with ClientSession(streams[0],streams[1]) as session:
      await session.initialize();names={t.name for t in (await session.list_tools()).tools};assert len(names)==7 and not any(x in names for x in ['approve','publish','delete'])
      for width in [1440,390]:
       for lang in ['ar','en']:
        id=f'MCP-V16-{lang}-{width}';p=lambda v:{'ar':v,'en':v};record=dict(id=id,title=p('Synthetic '+id),company=p('Synthetic'),description=p('Synthetic source description'),sector=p('Industrial'),location=p('QA'),platform='supply',status='draft',expiry='2099-01-01',offers=[],activity=[],html='<p>Specifications</p>',reporting={'platformId':'made-eg','reference':id,'publishedAt':'2026-12-01'})
        result=await session.call_tool('rfq_update_draft',{'record':record,'revision':0});assert not getattr(result,'is_error',False)
      report['checks'].append({'name':'Real MCP initialize, seven-tool discovery and four central draft submissions','ok':True})
  asyncio.run(seed());assert len(call('/central/requests')['items'])==4
  state=scratch/'browser-state.json';state.write_text(json.dumps({'cookies':[{'name':c.name,'value':c.value,'domain':'127.0.0.1','path':c.path,'httpOnly':True,'secure':False,'sameSite':'Strict'} for c in jar]}),encoding='utf8')
  env={**os.environ,'RFQ_CENTRAL_STATE':str(state)}
  run=subprocess.run(['node','tools/check-review-regressions.mjs'],cwd=R,env=env,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=180);print(redact(run.stdout));report['browser_exit_code']=run.returncode
  if run.returncode:raise RuntimeError(redact(run.stderr))
  report['checks'].append({'name':'Two focused owner-browser regressions: delayed canonical ACK merge and server-commit plus local-quota failure','ok':True});report['ok']=True
 except Exception as e:report['error']=redact(str(e));print(report['error'])
 finally:
  if process and process.poll() is None:process.terminate();process.wait(timeout=10)
  if log:log.close()
  cleanup=False
  for attempt in range(10):
   try:shutil.rmtree(scratch);cleanup=True;break
   except PermissionError:time.sleep(.2)
  report['owned_service_stopped']=True;report['private_test_state_removed']=cleanup
  if not cleanup:report['ok']=False;report['cleanup_error']='Owned Windows test log remains locked; private test directory retained outside public tree'

  (R/'qa/review-regressions-integration.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
 return 0 if report['ok'] else 1
if __name__=='__main__':sys.exit(main())
