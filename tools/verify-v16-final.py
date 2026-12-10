"""Finite current-source acceptance; synthetic state only, no installs/live writes."""
from pathlib import Path
import datetime,hashlib,json,os,shutil,socket,subprocess,sys,tempfile,time,urllib.request
R=Path(__file__).resolve().parents[1];PROJECT=R.parent.parent;Q=R/'qa'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def inputs():
 out={}
 for folder in ['src','public','dist','ai_bridge','tools']:
  for p in (R/folder).rglob('*'):
   if p.is_file() and not {'__pycache__','.pytest_cache','node_modules'}.intersection(p.parts):out[p.relative_to(R).as_posix()]=sha(p)
 for name in ['package.json','pnpm-lock.yaml','vitest.rfq.config.ts']:
  out[name]=sha(R/name)
 out['ROOT/launch_local.py']=sha(PROJECT/'launch_local.py')
 return out

def launcher_smoke():
 temp=Path(tempfile.mkdtemp(prefix='launcher-qa-',dir=R.parent));result={'ok':False,'checks':[]}
 def free(port):
  with socket.socket() as s:s.settimeout(.3);return s.connect_ex(('127.0.0.1',port))!=0
 try:
  shutil.copyfile(PROJECT/'launch_local.py',temp/'launch_local.py')
  for name in ['v16-central','v14-baseline']:
   source=R.parent/name;target=temp/'versions'/name;target.mkdir(parents=True);(target/'tools').mkdir()
   shutil.copytree(source/'dist',target/'dist');shutil.copyfile(source/'tools/serve-layout-candidate.py',target/'tools/serve-layout-candidate.py')
   if name=='v16-central':shutil.copytree(source/'ai_bridge',target/'ai_bridge',ignore=shutil.ignore_patterns('__pycache__'))
  if not free(8798):raise RuntimeError('Occupied 8798; no service touched')
  for args in [[],['--baseline']]:
   p=subprocess.run([sys.executable,'launch_local.py','--smoke',*args],cwd=temp,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=35)
   if p.returncode or '"smoke_ok": true' not in p.stdout:raise RuntimeError('Launcher runtime failed: '+p.stderr)
   result['checks'].append({'mode':'baseline' if args else 'v16','http_verified':True,'exit_code':p.returncode})
  if not free(8798):raise RuntimeError('Owned API not stopped')
  with socket.socket() as blocker:
   blocker.bind(('127.0.0.1',8798));blocker.listen(64)
   held=False
   for _ in range(5):
    with socket.socket() as probe:
     probe.settimeout(.2)
     if probe.connect_ex(('127.0.0.1',8798))==0:held=True;break
    time.sleep(.05)
   if not held:raise RuntimeError('Synthetic API blocker never became reachable')
   p=subprocess.run([sys.executable,'launch_local.py','--smoke'],cwd=temp,capture_output=True,text=True,timeout=25)
   if p.returncode==0:raise RuntimeError('Launcher accepted a foreign API port')
   if '8798' not in p.stderr and 'occupied' not in p.stderr:raise RuntimeError('Refusal reason not reported: '+p.stderr[-300:])
   result['checks'].append({'mode':'foreign_API_refused_without_stop','ok':not free(8798),'refusal_reported':True})
  result['ok']=all(x.get('ok',True) for x in result['checks'])
 finally:
  for attempt in range(10):
   try:shutil.rmtree(temp);result['synthetic_private_removed']=True;break
   except PermissionError:time.sleep(.2)
  if not result.get('synthetic_private_removed'):result['ok']=False
  (Q/'launcher-smoke.json').write_text(json.dumps(result,indent=2),encoding='utf8')
 return result['ok']

def main():
 receipt=Q/'v16-final-acceptance.json'
 if receipt.exists():shutil.copyfile(receipt,Q/('v16-acceptance-history-'+datetime.datetime.now().strftime('%Y%m%dT%H%M%S')+'.json'))
 before=inputs();report={'ok':False,'timestamp_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'scope':'Local source/build/browser/backend acceptance; no live platform integration or production certification','input_sha256':before,'commands':[]}
 def save():receipt.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
 save()
 try:
  migration=json.loads((PROJECT/'docs/migration-receipt.json').read_text(encoding='utf8'));baseline=R.parent/'v14-baseline'
  report['baseline_intact']=all(sha(baseline/p)==h for p,h in migration['sha256'].items()) and sha(PROJECT/'releases/RFQ-Desk-Shadcn-Prototype-v14.zip')==migration['archive_sha256']
  protected={p.relative_to(baseline).as_posix():sha(p) for folder in ['src/features/rfq/reports','public/rfq-module'] for p in (baseline/folder).rglob('*') if p.is_file()}
  report['protected_reports_editor_unchanged']=all(sha(R/p)==h for p,h in protected.items());report['protected_file_count']=len(protected)
  if not report['baseline_intact'] or not report['protected_reports_editor_unchanged']:raise RuntimeError('Protected source changed')

  with socket.socket() as probe:
   probe.settimeout(.3)
   if probe.connect_ex(('127.0.0.1',8798))==0:raise RuntimeError('Port8798 is in use by another service (likely a running launcher). Stop it, then rerun.')
  expected=(R/'dist/index.html').read_bytes()
  with socket.socket() as probe:
   probe.settimeout(.3);busy=probe.connect_ex(('127.0.0.1',8797))==0
  ui=None
  try:
   if busy:
    with urllib.request.urlopen('http://127.0.0.1:8797/rfq',timeout=3) as got:
     if got.read(len(expected)+1)!=expected:raise RuntimeError('Port8797 serves a different build; not touched')
   else:
    ui=subprocess.Popen([sys.executable,'tools/serve-layout-candidate.py','--directory','dist','--port','8797'],cwd=R,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    deadline=time.monotonic()+20;ready=False
    while time.monotonic()<deadline:
     if ui.poll() is not None:break
     try:
      with urllib.request.urlopen('http://127.0.0.1:8797/rfq',timeout=2) as got:ready=got.read(len(expected)+1)==expected
      if ready:break
     except OSError:pass
     time.sleep(.2)
    if not ready:raise RuntimeError('Owned UI server did not serve the built index')
   report['ui_served_by_gate']=ui is not None
   env=dict(os.environ,RFQ_REPORT_QA_BASE='http://127.0.0.1:8797',NO_PROXY='127.0.0.1,localhost',no_proxy='127.0.0.1,localhost')
   commands=[['node','node_modules/typescript/bin/tsc','-b'],['node','node_modules/eslint/bin/eslint.js','.'],['node','node_modules/prettier/bin/prettier.cjs','--check','src/features/rfq'],['node','node_modules/vitest/vitest.mjs','run','--config','vitest.rfq.config.ts'],[sys.executable,'-m','unittest','ai_bridge.test_central','-v'],[sys.executable,'-m','ai_bridge.check_backend'],[sys.executable,'tools/check-review-regressions.py'],[sys.executable,'tools/check-central-integration.py'],[sys.executable,'tools/check-approvals-volume.py'],['node','tools/check-sync-preserved.mjs'],['node','tools/check-platform-reports.mjs']]
   for c in commands:
    entry={'command':c};report['commands'].append(entry);save()
    try:
     p=subprocess.run(c,cwd=R,env=env,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=260);entry.update(exit_code=p.returncode,stdout=p.stdout,stderr=p.stderr)
    except subprocess.TimeoutExpired as e:
     decode=lambda v:v.decode('utf8','replace') if isinstance(v,bytes) else (v or '')
     entry.update(exit_code=None,error='Timeout',stdout=decode(e.stdout),stderr=decode(e.stderr))
    save();print(('PASS ' if entry.get('exit_code')==0 else 'FAIL ')+str(c),flush=True)
    if entry.get('exit_code')!=0:raise RuntimeError('Acceptance command failed')
  finally:
   if ui and ui.poll() is None:
    ui.terminate()
    try:ui.wait(timeout=10)
    except subprocess.TimeoutExpired:ui.kill()
  report['launcher_runtime_ok']=launcher_smoke()
  report['source_unchanged']=before==inputs()
  reports={}
  for n in ['central-integration.json','approvals-volume.json','approvals-volume-integration.json','central-ui-checks.json','review-regressions.json','sync-preserved.json','platform-reports-checks.json','ai-backend-checks.json','launcher-smoke.json']:
   d=json.loads((Q/n).read_text(encoding='utf8'));reports[n]={'ok':d.get('ok',d.get('passed',False)),'sha256':sha(Q/n),'checks':len(d.get('checks',[]))}
  report['reports']=reports
  report['ok']=report['source_unchanged'] and report['launcher_runtime_ok'] and all(x['ok'] for x in reports.values())
 except Exception as e:report['error']=str(e)
 save();print('V16_FINAL_LOCAL_ACCEPTANCE='+str(report['ok']),flush=True);return 0 if report['ok'] else 1
if __name__=='__main__':sys.exit(main())
