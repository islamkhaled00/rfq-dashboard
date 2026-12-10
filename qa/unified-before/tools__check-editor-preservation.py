"""Guard the user's existing language setup and record fields during toolbar-only work."""
from pathlib import Path
import hashlib,json,re,sys
ROOT=Path(__file__).resolve().parents[1]
BASELINE=ROOT/'qa/editor-preservation-baseline.json'
OUTPUT=ROOT/'qa/editor-preservation-checks.json'
FILES=['public/rfq-module/assets/language.js','public/rfq-module/assets/supplier-language.js','src/features/rfq/model.ts','src/features/rfq/request-lifecycle.ts','src/features/rfq/embedded-workspace.tsx','tools/embed-storage.js','sources/rfq-editor-source.zip']
FIELDS=['title','company','phone','email','expiry','reference','status','publication','delivery-location','delivery-terms']
def snapshot():
    html=(ROOT/'public/rfq-module/editor.html').read_text(encoding='utf8')
    fields={}
    for identifier in FIELDS:
        match=re.search(r'<(?:input|textarea|select)\b[^>]*\bid="'+re.escape(identifier)+r'"[^>]*>',html)
        if not match: raise ValueError('Missing original field: '+identifier)
        fields[identifier]=match.group(0)
    return {'sha256':{name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in FILES},'fields':fields}
if '--capture' in sys.argv:
    if BASELINE.exists(): raise SystemExit('Existing baseline is immutable; capture refused.')
    BASELINE.write_text(json.dumps(snapshot(),ensure_ascii=False,indent=2),encoding='utf8')
    print('Captured immutable language/field baseline')
else:
    expected=json.loads(BASELINE.read_text(encoding='utf8')); actual=snapshot()
    differences=[name for name,digest in expected['sha256'].items() if actual['sha256'].get(name)!=digest]
    differences += ['field:'+name for name,markup in expected['fields'].items() if actual['fields'].get(name)!=markup]
    result={'ok':not differences,'scope':'Original language assets, field markup and host record contract unchanged','differences':differences,'baseline_sha256':hashlib.sha256(BASELINE.read_bytes()).hexdigest()}
    OUTPUT.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(result,ensure_ascii=False))
    sys.exit(0 if result['ok'] else 1)
