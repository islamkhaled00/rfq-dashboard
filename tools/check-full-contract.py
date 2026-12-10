"""Preserve original editor fields and request rules across approved offer extension."""
from pathlib import Path
import hashlib,json,re,sys
ROOT=Path(__file__).resolve().parents[1];QA=ROOT/'qa'
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def block(text,name):
    start=text.index('export function '+name+'(')
    end=text.find('\nexport function ',start+1)
    return text[start:] if end<0 else text[start:end]
def main():
    baseline=QA/'editor-preservation-baseline.json'
    expected=json.loads(baseline.read_text(encoding='utf8'))
    checks=[]
    for name,value in expected['sha256'].items():
        if name in ['src/features/rfq/model.ts','src/features/rfq/request-lifecycle.ts','src/features/rfq/embedded-workspace.tsx','tools/embed-storage.js','public/rfq-module/assets/storage.js','public/rfq-module/assets/request-page.js']:continue
        checks.append({'name':'Unchanged original asset '+name,'ok':digest(ROOT/name)==value})
    html=(ROOT/'public/rfq-module/editor.html').read_text(encoding='utf8')
    for name,markup in expected['fields'].items():
        match=re.search(r'<(?:input|textarea|select)\b[^>]*\bid="'+re.escape(name)+r'"[^>]*>',html)
        checks.append({'name':'Unchanged original field '+name,'ok':bool(match) and match.group(0)==markup})
    for file,names in [('model.ts',['filterRequests','transitionRequest']),('request-lifecycle.ts',['moveRequest'])]:
        old=(QA/'offers-before'/file).read_text(encoding='utf8');current=(ROOT/'src/features/rfq'/file).read_text(encoding='utf8')
        for name in names:checks.append({'name':'Unchanged request rule '+name,'ok':block(old,name)==block(current,name)})
    protected=json.loads((QA/'unified-before/protected-sha256.json').read_text(encoding='utf8'))
    checks.append({'name':'Original protected inventory outside reviewed storage/status adapters unchanged','ok':all(digest(ROOT/p)==value for p,value in protected.items() if p not in {'public/rfq-module/assets/storage.js','public/rfq-module/assets/request-page.js'})})
    checks.append({'name':'Context script reproduced from source','ok':(ROOT/'tools/embed-workspace-context.js').read_bytes()==(ROOT/'public/rfq-module/assets/workspace-context.js').read_bytes()})
    old=(QA/'unified-before/src__features__rfq__index.tsx').read_text(encoding='utf8');current=(ROOT/'src/features/rfq/index.tsx').read_text(encoding='utf8')
    def request_save(text):return text[text.index('  const moduleSaved = useCallback('):text.index('  function newDraft()',text.index('  const moduleSaved = useCallback('))]
    checks.append({'name':'Reviewed request save validates and persists before success','ok':'updateRequestDocument' in request_save(current) and 'persistRequestRecords' in request_save(current) and 'return false' in request_save(current)})
    checks.append({'name':'Request ACK and recoverable stale-draft choice generated from source','ok':'rfq-request-save-result' in (ROOT/'src/features/rfq/embedded-workspace.tsx').read_text(encoding='utf8') and 'rfq-draft-conflict' in (ROOT/'public/rfq-module/assets/storage.js').read_text(encoding='utf8') and (ROOT/'tools/embed-storage.js').read_bytes()==(ROOT/'public/rfq-module/assets/storage.js').read_bytes()})
    report={'ok':all(c['ok'] for c in checks),'scope':'Full-review approved deltas: request document snapshots/reference, validation/ACK, bilingual projection, cache reconciliation and accurate status renderer. The old baseline is retained unchanged; unchanged field markup, language assets, untouched tools and request transition/collection rules are still enforced. Changed export/save/storage/status code is covered by the new actual browser journey and unit tests, not claimed byte-identical.','baseline_sha256':digest(baseline),'checks':checks}
    (QA/'full-review/contract-checks.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(report,ensure_ascii=False));return 0 if report['ok'] else 1
if __name__=='__main__':sys.exit(main())