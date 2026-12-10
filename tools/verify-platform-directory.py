"""Focused platform directory release verification; no private store or live platform writes."""
from pathlib import Path
import subprocess,sys,json,hashlib,runpy,datetime,os,argparse,urllib.request
ROOT=Path(__file__).resolve().parents[1];QA=ROOT/'qa'
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    p=argparse.ArgumentParser();p.add_argument('--base',default='http://127.0.0.1:8793');args=p.parse_args()
    inputs=runpy.run_path(str(ROOT/'tools/verify-prototype.py'))['inputs']
    before=inputs();report={'ok':False,'scope':'Fourteen-platform directory/sidebar/report routing plus report regressions; no new dependencies, private access or fresh security-clean claim','timestamp_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'source_sha256':before,'commands':[]}
    target=QA/'platform-directory-release.json'
    def save():target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    env={**os.environ,'RFQ_QA_BASE':args.base,'RFQ_LAYOUT_QA_BASE':args.base,'RFQ_REPORT_QA_BASE':args.base}
    commands=[['node','node_modules/typescript/bin/tsc','-b'],['node','node_modules/eslint/bin/eslint.js','.'],['node','node_modules/prettier/bin/prettier.cjs','--check','src/features/rfq'],['node','node_modules/vitest/vitest.mjs','run','--config','vitest.rfq.config.ts'],['node','node_modules/vite/bin/vite.js','build'],['node','tools/check-platform-directory.mjs'],['node','tools/check-platform-reports.mjs'],['node','tools/check-offer-actions.mjs'],['node','tools/check-dashboard-layout.mjs'],['node','tools/check-dashboard.mjs'],['node','tools/check-editor-refresh.mjs'],['node','tools/check-row-actions.mjs'],[sys.executable,'tools/check-offer-contract.py']]
    save()
    for command in commands:
        result=subprocess.run(command,cwd=ROOT,env=env,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=110)
        report['commands'].append({'command':command,'exit_code':result.returncode,'stdout':result.stdout,'stderr':result.stderr});save();print(('PASS ' if result.returncode==0 else 'FAIL ')+str(command),flush=True)
        if result.returncode:return 1
    for name in ['platform-directory-checks.json','platform-reports-checks.json','offer-actions-checks.json','dashboard-layout-checks.json','dashboard-checks.json','editor-refresh-checks.json','row-actions-checks.json','offer-contract-checks.json']:
        data=json.loads((QA/name).read_text(encoding='utf8'));report[name]={'ok':data.get('ok') is True,'checks':len(data.get('checks',[])),'sha256':sha(QA/name)}
    visual=json.loads((QA/'platform-reports-pdf-visual.json').read_text(encoding='utf8'))
    report['pdf_visual_binding']=visual.get('ok') is True and sha(ROOT/visual['pdf'])==visual['pdf_sha256'] and sha(ROOT/visual['image'])==visual['image_sha256'] and sha(ROOT/'src/features/rfq/reports/exports.ts')==visual['export_source_sha256']
    protected=json.loads((QA/'platform-directory-before/protected-sha256.json').read_text(encoding='utf8'));report['protected_source_unchanged']=all(sha(ROOT/f)==value for f,value in protected.items())
    report['source_unchanged']=before==inputs();report['dist_sha256']={f.relative_to(ROOT/'dist').as_posix():sha(f) for f in sorted((ROOT/'dist').rglob('*')) if f.is_file()}
    with urllib.request.urlopen(args.base+'/rfq',timeout=8) as response:report['served_index_matches']=response.read()==(ROOT/'dist/index.html').read_bytes()
    audit=json.loads((QA/'reports-dependency-audit.json').read_text(encoding='utf8'));report['dependency_advisories']=audit.get('metadata',{}).get('vulnerabilities');report['production_ready']=False
    report['ok']=all(report[k] for k in ['pdf_visual_binding','protected_source_unchanged','source_unchanged','served_index_matches']) and all(v['ok'] for k,v in report.items() if k.endswith('-checks.json'))
    save();print('FOCUSED_DIRECTORY_OK='+str(report['ok']));return 0 if report['ok'] else 1
if __name__=='__main__':sys.exit(main())