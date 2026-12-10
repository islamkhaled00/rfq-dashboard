"""Finite local prototype acceptance; no live API/mail and no tool installation."""
from pathlib import Path
import subprocess,hashlib,json,sys,re,datetime
ROOT=Path(__file__).resolve().parents[1]
QA=ROOT/'qa'; QA.mkdir(exist_ok=True)

def inputs():
    roots=['src','public','tools','ai_bridge']
    paths=[p for folder in roots for p in (ROOT/folder).rglob('*') if p.is_file() and '__pycache__' not in p.parts]
    paths += [p for p in ROOT.iterdir() if p.is_file() and p.suffix in {'.json','.yaml','.ts','.js','.html'}]
    paths += list((ROOT/'sources').glob('*.zip'))
    return {p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(set(paths))}

def report_ok(name, data, expected_source=None):
    if not isinstance(data, dict):
        return False
    if name == 'ai-backend-checks.json':
        smoke = data.get('cli_smoke')
        return (
            data.get('passed') is True
            and ('ok' not in data or data['ok'] is True)
            and type(data.get('returncode')) is int and data['returncode'] == 0
            and isinstance(smoke, dict)
            and smoke.get('passed') is True
            and smoke.get('owned_process_stopped') is True
            and smoke.get('bootstrap_code_logged') is False
            and bool(expected_source)
            and data.get('source_sha256') == expected_source
        )
    return data.get('ok') is True and (name != 'advanced-editor-checks.json' or data.get('fixture') is False)


def backend_sources():
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((ROOT / 'ai_bridge').rglob('*.py')) if '__pycache__' not in p.parts}


def main():
    before=inputs()
    receipt={'timestamp_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'scope':'local synthetic prototype only; not PHP/platform/entitlement integration','source_sha256':before,'commands':[],'ok':False}
    target=QA/'final-verification.json'
    def save(): target.write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf8')
    save()
    commands=[
      [sys.executable,'tools/test-receipt-contract.py'],
      ['node','node_modules/typescript/bin/tsc','-b'],
      ['node','node_modules/eslint/bin/eslint.js','.'],
      ['node','node_modules/prettier/bin/prettier.cjs','--check','src/features/rfq','src/routes/rfq.tsx'],
      ['node','node_modules/vitest/vitest.mjs','run','--config','vitest.rfq.config.ts'],
      ['node','node_modules/vite/bin/vite.js','build'],
      ['node','tools/check-embedded.mjs'],
      ['node','tools/check-dashboard.mjs'],
      ['node','tools/check-dashboard-layout.mjs'],
      ['node','tools/check-editor-refresh.mjs'],
      ['node','tools/check-row-actions.mjs'],
      ['node','tools/check-offer-collections.mjs'],
      ['node','tools/check-unified-flows.mjs'],
      [sys.executable,'tools/check-unified-contract.py'],
      ['node','tools/check-richtext-safety.mjs'],
      ['node','tools/check-advanced-editor.mjs'],
      ['node','tools/check-editor-boundaries.mjs'],
      ['node','tools/check-editor-icons.mjs'],
      [sys.executable,'-m','ai_bridge.check_backend'],
      [sys.executable,'tools/check-ai-integration.py'],
    ]
    for command in commands:
        run={'command':command,'cwd':str(ROOT)}
        try:
            result=subprocess.run(command,cwd=ROOT,text=True,encoding='utf8',errors='replace',capture_output=True,timeout=180 if command[-1]=='tools/check-ai-integration.py' else 100)
            run.update(exit_code=result.returncode,stdout=result.stdout,stderr=result.stderr)
        except Exception as e: run.update(exit_code=None,error=str(e))
        receipt['commands'].append(run);save()
        print(('PASS' if run.get('exit_code')==0 else 'FAIL')+' '+str(command),flush=True)
        if run.get('exit_code')!=0: return 1
    receipt['source_unchanged']=before==inputs()
    for name in ['embedded-checks.json','dashboard-checks.json','dashboard-layout-checks.json','editor-refresh-checks.json','row-actions-checks.json','offer-collections-checks.json','unified-flows-checks.json','unified-contract-checks.json','richtext-safety-checks.json','advanced-editor-checks.json','editor-boundary-checks.json','editor-icon-checks.json','ai-backend-checks.json','ai-ui-checks.json','ai-integration-checks.json']:
        data=json.loads((QA/name).read_text(encoding='utf8'))
        receipt[name]={'ok':report_ok(name, data, backend_sources()),'checks':len(data.get('checks',[])),'sha256':hashlib.sha256((QA/name).read_bytes()).hexdigest()}
    dist=[p for p in (ROOT/'dist').rglob('*') if p.is_file()]
    required=['index.html','rfq-module/editor.html','rfq-module/preview.html','rfq-module/assets/preview-utilities.css']
    receipt['required_outputs_exist']=all((ROOT/'dist'/p).is_file() for p in required)
    receipt['dist_sha256']={p.relative_to(ROOT/'dist').as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(dist)}
    receipt['ok']=receipt['source_unchanged'] and receipt['required_outputs_exist'] and all(receipt[n]['ok'] for n in ['embedded-checks.json','dashboard-checks.json','dashboard-layout-checks.json','editor-refresh-checks.json','row-actions-checks.json','offer-collections-checks.json','unified-flows-checks.json','unified-contract-checks.json','richtext-safety-checks.json','advanced-editor-checks.json','editor-boundary-checks.json','editor-icon-checks.json','ai-backend-checks.json','ai-ui-checks.json','ai-integration-checks.json'])
    save();print('FINAL_LOCAL_PROTOTYPE_OK='+str(receipt['ok']),flush=True)
    return 0 if receipt['ok'] else 1
if __name__=='__main__':sys.exit(main())
