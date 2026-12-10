"""Comprehensive isolated RFQ acceptance. Finite runtime; no live integrations or installs."""
from pathlib import Path
import argparse,datetime,hashlib,json,os,runpy,shutil,subprocess,sys,urllib.request
ROOT=Path(__file__).resolve().parents[1];QA=ROOT/'qa';OUT=QA/'full-review'
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def main():
 p=argparse.ArgumentParser();p.add_argument('--base',default='http://127.0.0.1:8795');args=p.parse_args();OUT.mkdir(exist_ok=True)
 helpers=runpy.run_path(str(ROOT/'tools/verify-prototype.py'));inputs=helpers['inputs'];target=QA/'full-review-functional.json'
 if target.exists():shutil.copyfile(target,OUT/('functional-history-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'.json'))
 generation=subprocess.run([sys.executable,'tools/build-embedded-editor.py'],cwd=ROOT,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=45)
 before=inputs();record={'ok':False,'scope':'Full local RFQ review; separate browser contexts and temporary owner/SQLite data. No production authorization, live platform, real mail or user profile acceptance. Security follow-up is a separate finalization gate.','timestamp_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'source_sha256':before,'generation':{'exit_code':generation.returncode,'stdout':generation.stdout,'stderr':generation.stderr},'commands':[]}
 def save():target.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
 save()
 if generation.returncode:return 1
 essential={'SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','LOCALAPPDATA','APPDATA','USERPROFILE','HOMEDRIVE','HOMEPATH','NUMBER_OF_PROCESSORS','PROCESSOR_ARCHITECTURE','VIRTUAL_ENV'}
 env={k:v for k,v in os.environ.items() if k.upper() in essential};temp=ROOT.parent/'rfq-full-review-private-scratch';temp.mkdir(exist_ok=True)
 env.update({k:args.base for k in ['RFQ_QA_BASE','RFQ_LAYOUT_QA_BASE','RFQ_REPORT_QA_BASE','RFQ_DIRECTORY_QA_BASE','RFQ_AI_QA_UI']});env.update({k:str(temp) for k in ['TMPDIR','TEMP','TMP']});env['NO_PROXY']='127.0.0.1,localhost'
 node=lambda script:['node',script]
 commands=[
 [sys.executable,'tools/test-receipt-contract.py'],['node','node_modules/typescript/bin/tsc','-b'],['node','node_modules/eslint/bin/eslint.js','.'],['node','node_modules/prettier/bin/prettier.cjs','--check','src/features/rfq','src/routes/rfq.tsx'],['node','node_modules/vitest/vitest.mjs','run','--config','vitest.rfq.config.ts'],['node','node_modules/vite/bin/vite.js','build','--logLevel','error'],
 *[node('tools/'+name+'.mjs') for name in ['check-full-dashboard','check-dashboard-tour','check-register-filters','check-register-collections','check-platform-directory','check-platform-reports','check-offer-collections','check-unified-flows','check-dashboard-layout','check-dashboard','check-editor-refresh','check-row-actions','check-embedded','check-richtext-safety','check-advanced-editor','check-editor-boundaries','check-editor-icons']],
 [sys.executable,'tools/check-full-contract.py'],[sys.executable,'-m','ai_bridge.check_backend'],[sys.executable,'tools/check-ai-integration.py']]
 for command in commands:
  entry={'command':command,'cwd':str(ROOT)}
  try:
   result=subprocess.run(command,cwd=ROOT,env=env,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=190 if command[-1]=='tools/check-ai-integration.py' else 150)
   entry.update(exit_code=result.returncode,stdout=result.stdout,stderr=result.stderr)
  except subprocess.TimeoutExpired as error:
   decode=lambda value:value.decode('utf8',errors='replace') if isinstance(value,bytes) else (value or '')
   entry.update(exit_code=None,error=str(error),stdout=decode(error.stdout),stderr=decode(error.stderr),timeout=True)
  except Exception as error:entry.update(exit_code=None,error=str(error))
  record['commands'].append(entry);save();print(('PASS ' if entry.get('exit_code')==0 else 'FAIL ')+str(command),flush=True)
  if entry.get('exit_code')!=0:return 1
 names=['full-review/journey-all.json','full-review/tour-checks.json','full-review/contract-checks.json','register-filters-checks.json','register-collections-checks.json','platform-directory-checks.json','platform-reports-checks.json','offer-collections-checks.json','unified-flows-checks.json','dashboard-layout-checks.json','dashboard-checks.json','editor-refresh-checks.json','row-actions-checks.json','embedded-checks.json','richtext-safety-checks.json','advanced-editor-checks.json','editor-boundary-checks.json','editor-icon-checks.json','ai-backend-checks.json','ai-ui-checks.json','ai-integration-checks.json']
 reports={}
 for name in names:
  data=json.loads((QA/name).read_text(encoding='utf8'));accepted=helpers['report_ok'](Path(name).name,data,helpers['backend_sources']())
  reports[name]={'ok':accepted,'checks':len(data.get('checks',[])),'sha256':sha(QA/name)}
 record['reports']=reports;record['source_unchanged']=before==inputs();record['dist_sha256']={f.relative_to(ROOT/'dist').as_posix():sha(f) for f in sorted((ROOT/'dist').rglob('*')) if f.is_file()}
 with urllib.request.urlopen(args.base+'/rfq',timeout=8) as response:record['served_index_matches']=response.read()==(ROOT/'dist/index.html').read_bytes()
 record['production_ready']=False;record['dependency_audit_current_verified']=False
 record['ok']=record['source_unchanged'] and record['served_index_matches'] and all(value['ok'] for value in reports.values())
 save();print('FULL_REVIEW_FUNCTIONAL_OK='+str(record['ok']),flush=True);return 0 if record['ok'] else 1
if __name__=='__main__':sys.exit(main())
