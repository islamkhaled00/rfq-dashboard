"""Real local MCP->dashboard->human review QA, with disposable private data."""
from pathlib import Path
import asyncio, contextlib, html, http.cookiejar, json, os, re, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2
ROOT=Path(__file__).resolve().parents[1]
BASE='http://127.0.0.1:8791'
UI=os.environ.get('RFQ_AI_QA_UI','http://127.0.0.1:8788')
checks=[];secrets=[]
def redact(text):
    text=re.sub(r'(code=)[^&\s\"\'<>]+',r'\1<redacted>',str(text))
    for secret in secrets:
        if secret:text=text.replace(secret,'<redacted>')
    return text

def main():
    scratch=Path(tempfile.mkdtemp(prefix='rfq-ai-acceptance-',dir=str(ROOT.parent)))
    private=scratch/'private';private.mkdir()
    process=None;log=None
    jar=http.cookiejar.CookieJar();owner=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    def call(path,method='GET',body=None,origin=UI,csrf=True):
        headers={'Origin':origin}
        if method!='GET':
            headers['Content-Type']='application/json'
            if csrf:headers['X-RFQ-Review']='1'
        request=urllib.request.Request(BASE+'/api/ai'+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        with owner.open(request,timeout=15) as response:return json.loads(response.read())
    def start():
        nonlocal process,log
        log=open(scratch/'server.log','a',encoding='utf8')
        process=subprocess.Popen([sys.executable,'-m','ai_bridge','--port','8791','--data-dir',str(private),'--ui-origin',UI],cwd=ROOT,stdout=log,stderr=log)
        end=time.monotonic()+20
        while time.monotonic()<end:
            if process.poll() is not None:raise RuntimeError('QA backend exited: '+redact((scratch/'server.log').read_text(encoding='utf8')))
            try:
                with urllib.request.urlopen(BASE+'/api/ai/status',timeout=1) as r:
                    if json.loads(r.read()).get('service')=='rfq-ai-bridge':return
            except (OSError,ValueError):pass
            time.sleep(.15)
        raise RuntimeError('QA backend readiness timeout')
    def stop():
        nonlocal process,log
        if process and process.poll() is None:
            process.terminate()
            try:process.wait(timeout=10)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
        if log:log.close();log=None
    def login():
        text=(private/'owner-access.html').read_text(encoding='utf8')
        links=re.findall(r'https?://[^\s\"\'<>]+',html.unescape(text))
        link=next(url for url in links if '/api/ai/bootstrap?' in url)
        with owner.open(link,timeout=10) as response:assert response.status==200
        assert list(jar),'Owner session cookie missing'
        for cookie in jar:
            secrets.append(cookie.value)
            assert cookie.has_nonstandard_attr('HttpOnly'),'Owner cookie must be HttpOnly'
            assert str(cookie.get_nonstandard_attr('SameSite','')).lower()=='strict','Owner cookie must be SameSite Strict'
    async def session_operation(token,fn):
        async with httpx2.AsyncClient(headers={'Authorization':'Bearer '+token},timeout=20) as http:
            async with streamable_http_client(BASE+'/mcp',http_client=http) as streams:
                read,write=streams
                async with ClientSession(read,write,read_timeout_seconds=20) as session:
                    await session.initialize()
                    return await fn(session)
    def result_data(result):
        assert not getattr(result,'is_error',False),'MCP tool returned an application error'
        data=getattr(result,'structured_content',None)
        if isinstance(data,dict) and 'id' in data:return data
        if isinstance(data,dict) and isinstance(data.get('result'),dict):return data['result']
        for part in getattr(result,'content',[]):
            if getattr(part,'type',None)=='text':
                value=json.loads(part.text)
                if isinstance(value,dict) and 'id' in value:return value
        raise AssertionError('No proposal in actual MCP result')
    try:
        try:
            with socket.create_connection(('127.0.0.1',8791),timeout=.5):raise RuntimeError('Port8791 is already owned; refusing to touch an existing service')
        except (ConnectionRefusedError,TimeoutError,OSError):pass
        start();login()
        assert call('/status')['authenticated'] is True
        token=call('/agent-key','POST',{})['token'];secrets.append(token)
        call('/config','POST',{'enabled':True})
        async def submit(session):
            listing=await session.list_tools();tools={tool.name:tool for tool in listing.tools}
            assert set(tools)=={'rfq_list_requests','rfq_get_request','rfq_submit_request','rfq_update_request'}
            schema=tools['rfq_submit_request'].input_schema
            props=schema.get('properties',{})
            proposals=[]
            for i in [1,2]:
                pair=lambda ar,en:{'ar':ar,'en':en}
                payload={'external_id':f'ACTUAL-MCP-UI-{i}','source_label':'Synthetic official SDK client','title':pair(f'طلب اختبار MCP {i}',f'Actual MCP QA request {i}'),'company':pair('منشأة اختبار اصطناعية','Synthetic QA company'),'sector':pair('اختبار','QA'),'location':pair('موقع اختبار','QA site'),'description':pair('مواصفات اختبار اصطناعي <script>window.__AI_XSS=1</script> <img src=x onerror="window.__AI_XSS=1">','Synthetic specifications for safe review testing.'),'expiry':'2099-12-20','platform':'supply'}
                if 'external_id' in props:arguments=payload
                else:
                    assert len(props)==1,'Unexpected MCP submit schema'
                    arguments={next(iter(props)):payload}
                proposal=result_data(await session.call_tool('rfq_submit_request',arguments));assert proposal['status']=='pending_review';proposals.append(proposal)
                duplicate=result_data(await session.call_tool('rfq_submit_request',arguments));assert duplicate['id']==proposal['id']
            return proposals
        proposals=asyncio.run(session_operation(token,submit))
        assert len(call('/proposals')['items'])==2
        checks.append({'name':'Official SDK HTTP initialize/discover/submit and duplicate idempotency','ok':True,'tools':4,'proposals':2})
        cookies=[]
        for cookie in jar:
            entry={'name':cookie.name,'value':cookie.value,'domain':'127.0.0.1','path':cookie.path,'httpOnly':True,'secure':cookie.secure,'sameSite':'Strict'}
            if cookie.expires:entry['expires']=cookie.expires
            cookies.append(entry)
        state=scratch/'ui-state.json';state.write_text(json.dumps({'cookies':cookies,'proposals':proposals}),encoding='utf8')
        env={**os.environ,'RFQ_AI_QA_STATE':str(state)}
        run=subprocess.run(['node','tools/check-ai-review.mjs'],cwd=ROOT,env=env,text=True,encoding='utf8',errors='replace',capture_output=True,timeout=110)
        print(redact(run.stdout));assert run.returncode==0,'UI acceptance failed: '+redact(run.stderr)
        checks.append({'name':'Real browser review integration','ok':True})
        for origin,csrf in [('http://evil.invalid',True),(UI,False)]:
            try:call('/config','POST',{'enabled':True},origin=origin,csrf=csrf)
            except urllib.error.HTTPError as e:assert e.code==403
            else:raise AssertionError('Cross-origin or CSRF-less mutation accepted')
        checks.append({'name':'Owner mutations require exact origin and CSRF header','ok':True})
        expected={p['id']:('approved' if index==0 else 'rejected') for index,p in enumerate(proposals)}
        stop();start();login()
        restored=call('/proposals')['items'];assert {p['id']:p['status'] for p in restored}==expected
        assert call('/status')['enabled'] is False
        checks.append({'name':'SQLite decisions and disabled intake survive actual service restart','ok':True})
        # Test generated credentials are never written into shipping source or reports.
        for relative in ['src','public','dist','tools','qa','ai_bridge']:
            for file in (ROOT/relative).rglob('*'):
                if file.is_file() and '__pycache__' not in file.parts:
                    data=file.read_bytes()
                    assert not any(value.encode() in data for value in secrets if len(value)>20),'Generated QA secret leaked into payload'
        checks.append({'name':'Generated QA credentials absent from source/dist/reports','ok':True})
    except Exception as error:
        if (scratch/'server.log').exists():
            (ROOT/'qa/ai-integration-server.log').write_text(redact((scratch/'server.log').read_text(encoding='utf8')),encoding='utf8')
        checks.append({'name':'Integrated local acceptance failure','ok':False,'error':redact(error)})
    finally:
        stop()
        cleaned=False;cleanup_error='';cleanup_attempts=0
        for delay in [0,.2,.4,.8,1.6,3.2,6.4]:
            if delay:time.sleep(delay)
            cleanup_attempts+=1
            try:
                shutil.rmtree(scratch);cleaned=not scratch.exists();break
            except FileNotFoundError:cleaned=True;break
            except OSError as exc:cleanup_error=redact(exc)
        checks.append({'name':'Owned service stopped and private QA store removed','ok':cleaned,'attempts':cleanup_attempts,'last_error':cleanup_error if not cleaned else ''})
    report={'ok':all(check['ok'] for check in checks),'scope':'Real loopback MCP, temporary SQLite and browser; no external account/platform calls','checks':checks}
    (ROOT/'qa/ai-integration-checks.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(report,ensure_ascii=False,indent=2));return 0 if report['ok'] else 1
if __name__=='__main__':sys.exit(main())
