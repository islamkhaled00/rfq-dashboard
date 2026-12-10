"""Focused UI release acceptance. Does not restart/use the private MCP store."""
from pathlib import Path
import subprocess,sys,json,hashlib,runpy,datetime,urllib.request
ROOT=Path(__file__).resolve().parents[1]
qa=ROOT/'qa'
verifier=runpy.run_path(str(ROOT/'tools/verify-prototype.py'))
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    before=verifier['inputs']()
    report={'ok':False,'scope':'Supplier offer lifecycle UI, storage failure handling and request/editor regression checks. MCP source preservation, not a fresh full MCP integration run.','timestamp_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'source_sha256':before,'commands':[]}
    target=qa/'offer-actions-release.json'
    def save():target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    save()
    commands=[
        ['node','node_modules/typescript/bin/tsc','-b'],
        ['node','node_modules/eslint/bin/eslint.js','.'],
        ['node','node_modules/prettier/bin/prettier.cjs','--check','src/features/rfq','src/routes/rfq.tsx'],
        ['node','node_modules/vitest/vitest.mjs','run','--config','vitest.rfq.config.ts'],
        ['node','tools/check-offer-actions.mjs'],
        ['node','tools/check-dashboard-layout.mjs'],
        ['node','tools/check-dashboard.mjs'],
        ['node','tools/check-editor-refresh.mjs'],
        ['node','tools/check-row-actions.mjs'],
        [sys.executable,'tools/check-offer-contract.py'],
    ]
    for command in commands:
        entry={'command':command}
        try:
            r=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=120)
            entry.update(exit_code=r.returncode,stdout=r.stdout,stderr=r.stderr)
        except Exception as error:entry.update(exit_code=None,error=str(error))
        report['commands'].append(entry);save();print(('PASS ' if entry.get('exit_code')==0 else 'FAIL ')+str(command),flush=True)
        if entry.get('exit_code')!=0:return 1
    protected=json.loads((qa/'offers-before/protected-sha256.json').read_text(encoding='utf8'))
    report['protected_source_unchanged']=all(digest(ROOT/p)==value for p,value in protected.items())
    report['source_unchanged_during_checks']=before==verifier['inputs']()
    for name in ['offer-actions-checks.json','dashboard-layout-checks.json','dashboard-checks.json','editor-refresh-checks.json','row-actions-checks.json','offer-contract-checks.json']:
        data=json.loads((qa/name).read_text(encoding='utf8'))
        report[name]={'ok':data.get('ok') is True,'checks':len(data.get('checks',[])),'sha256':digest(qa/name)}
    expected=json.loads((qa/'offer-candidate-dist-sha256.json').read_text(encoding='utf8'))
    report['dist_sha256']={p.relative_to(ROOT/'dist').as_posix():digest(p) for p in sorted((ROOT/'dist').rglob('*')) if p.is_file()}
    report['served_build_is_tested_candidate']=expected==report['dist_sha256']
    with urllib.request.urlopen('http://127.0.0.1:8788/rfq',timeout=10) as r:report['live_index_matches']=r.read()==(ROOT/'dist/index.html').read_bytes()
    with urllib.request.urlopen('http://127.0.0.1:8791/api/ai/status',timeout=10) as r:report['mcp_service_responds']=json.load(r).get('service')=='rfq-ai-bridge'
    report['mcp_scope']='No auth, private proposal or intake writes. Original backend/owner-review/editor assets unchanged; approved offer contract covered by request-rule/parser tests.'
    report['ok']=all(report[k] for k in ['protected_source_unchanged','source_unchanged_during_checks','served_build_is_tested_candidate','live_index_matches','mcp_service_responds']) and all(report[name]['ok'] for name in ['offer-actions-checks.json','dashboard-layout-checks.json','dashboard-checks.json','editor-refresh-checks.json','row-actions-checks.json','offer-contract-checks.json'])
    save();print('FOCUSED_OFFER_RELEASE_OK='+str(report['ok']));return 0 if report['ok'] else 1
if __name__=='__main__':sys.exit(main())