"""Rebuild the supplied editor/preview without running its reference Node server."""
from pathlib import Path
import zipfile,re,shutil,hashlib,json
ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'sources/rfq-editor-source.zip'
OUT=ROOT/'public/rfq-module'
def neutralize(text):
    text=re.sub(r'وفقاً لبروتوكول دعم الصناعة الوطنية،[^\n]*?المعتمدة\.', 'تُدار الطلبات وبيانات التواصل حسب الصلاحيات وسياسة المنصة.', text)
    text=text.replace('Under the national industry support protocol, priority is given to Egyptian manufacturers and companies certified under the Made in Egypt mark.', 'Requests and contact details follow platform access rules.')
    for old in ['شبكة صنع في مصر للأعمال','شبكة صنع في مصر B2B','Made in Egypt B2B network','Made in Egypt B2B Network','Made in Egypt Gate','جمهورية مصر العربية','Arab Republic of Egypt','صنع في مصر','Made in Egypt']:
        text=text.replace(old,'RFQ Desk')
    for old,new in {'#851926':'#102b4e','#6e131e':'#1b416d','#751521':'#1b416d','#64111c':'#102b4e','#fdf2f3':'#edf3f8','#fbe6e8':'#d7e3ef','#fbf2f3':'#edf3f8','#f2cfd4':'#d7e3ef','#2a1115':'#1c2b3d','#4a151e':'#2a394c','#ffadb9':'#adc7e6','#ffadbb':'#adc7e6'}.items():
        text=text.replace(old,new)
    text=re.sub(r'<div\b[^>]*>\s*<img\b[^>]*logo-site\.png[^>]*>\s*</div>', '', text)
    return text
for tool in ['editor-tools-addon.js','editor-tools.css','editor-safe-markup.js']:
    if not (ROOT/'tools'/tool).is_file(): raise SystemExit('Missing advanced-editor source: ' + tool)
(OUT/'assets/logo-site.png').unlink(missing_ok=True)
assert hashlib.sha256(SOURCE.read_bytes()).hexdigest()=='829720a679a0a0d7da5fcfd718cf62e9a767f8ce5e1eef68405192ae635b92c9'
with zipfile.ZipFile(SOURCE) as z:
    for info in z.infolist():
        if info.filename.startswith('public/') and not info.is_dir() and not info.filename.endswith('/logo-site.png'):
            rel=Path(info.filename.removeprefix('public/'))
            assert not rel.is_absolute() and '..' not in rel.parts
            dst=OUT/rel; dst.parent.mkdir(parents=True,exist_ok=True)
            content=z.read(info)
            if dst.suffix in {'.js','.html','.css','.md'}: content=neutralize(content.decode('utf8').replace('\r\r\n','\n').replace('\r\n','\n')).encode('utf8')
            dst.write_bytes(content)
    for name in ['editor.html','preview.html']:
        p=OUT/name; text=p.read_text(encoding='utf8')
        text=re.sub(r'<link[^>]*href="https://fonts\.[^>]+>','',text)
        text=text.replace('<script src="https://cdn.tailwindcss.com?plugins=forms"></script>','<link rel="stylesheet" href="assets/preview-utilities.css">')
        text=re.sub(r'<script>\s*tailwind.config\s*=.*?</script>','',text,flags=re.S)
        notice='<div class="rfq-prototype-notice" style="padding:8px 16px;background:#fff7df;color:#684b00;font:12px Tahoma,Arial;text-align:center">نموذج محلي ببيانات تجريبية — لا نشر أو إرسال إلى المنصات</div>'
        text=re.sub(r'(<body[^>]*>)',lambda m:m[1]+notice,text,count=1)
        text=text.replace('</head>','<link rel="stylesheet" href="assets/unified.css"><link rel="stylesheet" href="assets/editor-tools.css"><style>body{font-family:"IBM Plex Sans Arabic",system-ui,-apple-system,sans-serif!important}button,input,select,textarea{font:inherit}#request-frame{background:white}</style><script src="assets/host-theme.js" defer></script><link rel="stylesheet" href="assets/neumorphic.css"></head>')
        text=text.replace('</head>','<script type="module" src="assets/workspace-context.js"></script></head>')
        p.write_text(text,encoding='utf8')
    editor=OUT/'assets/editor.js'; text=editor.read_text(encoding='utf8')
    text=text.replace("applyLanguage(preference('rfq-language'));","applyLanguage(new URLSearchParams(location.search).get('lang') || preference('rfq-language'));")
    text=text.replace('await storage.writeDraft(item);', '''if (explicit && new URLSearchParams(location.search).get('workspace') === 'offer') {
        if (typeof window.rfqOfferSaveToHost !== 'function') throw new Error('Offer host unavailable');
        await window.rfqOfferSaveToHost(item);
      } else if (explicit && new URLSearchParams(location.search).get('workspace') === 'request') {
        if (typeof window.rfqRequestSaveToHost !== 'function') throw new Error('Request host unavailable');
        await window.rfqRequestSaveToHost(item);
      }
      await storage.writeDraft(item);
      if (explicit && window.parent !== window && !['offer','request'].includes(new URLSearchParams(location.search).get('workspace'))) {
        const hostId = new URLSearchParams(location.search).get('record');
        if (hostId) window.parent.postMessage({type:'rfq-prototype-saved', id:hostId, record:{...item,id:hostId}},location.origin);
      }''')
    direction_anchor = "if (block.getAttribute('dir') !== 'auto') block.dir = 'auto';"
    assert text.count(direction_anchor) == 1, 'Legacy direction hook changed'
    text=text.replace(direction_anchor, "if (!['auto','rtl','ltr'].includes(block.getAttribute('dir'))) block.dir = 'auto';")
    icons=json.loads((ROOT/'tools/editor-icons.json').read_text(encoding='utf8'))
    text += '\n;\nconst RFQ_EDITOR_ICONS=' + json.dumps(icons,ensure_ascii=False) + ';\n' + (ROOT/'tools/editor-tools-addon.js').read_text(encoding='utf8')
    editor.write_text(text,encoding='utf8')
    supplier=OUT/'assets/supplier.js'; text=supplier.read_text(encoding='utf8').replace("if(edit)edit.href='../_2/code.html';","if(edit)edit.hidden=true;")
    supplier.write_text(text,encoding='utf8')
    request_page=OUT/'assets/request-page.js'
    text=request_page.read_text(encoding='utf8')
    preview_empty="if (!content.textContent.trim()) content.textContent"
    assert text.count(preview_empty) == 1, 'Preview empty-content hook changed'
    text=text.replace(preview_empty, "if (!content.textContent.trim() && !content.querySelector('img,table,hr')) content.textContent")
    review_anchor="const verifyCard = aside.children[2] || null;"
    assert text.count(review_anchor)==1, 'Review preview verification hook changed'
    text=text.replace(review_anchor,review_anchor+"\n  if(params.get('review')==='1')verifyCard?.remove();")
    workflow_anchor="const pending = f.publication === 'pending';"
    assert text.count(workflow_anchor)==1, 'Preview workflow hook changed'
    text=text.replace(workflow_anchor,workflow_anchor+"\n      const workflowLabel=()=>{if(draft)return L('مسودة','Draft');const labels={draft:L('مسودة','Draft'),pending:L('بانتظار الاعتماد','Awaiting approval'),approved:L('معتمد محليًا','Locally approved'),published:L('نشر محاكى','Simulated publication'),closed:L('مغلق','Closed')};return labels[f.hostStatus]||(pending?L('للمراجعة','For review'):closed?L('مغلق','Closed'):L('منشور','Published'))};")
    info_status="addInfo('الحالة', 'Status', draft ? L('مسودة','Draft') : pending ? L('للمراجعة','For review') : closed ? L('مغلق','Closed') : L('منشور','Published'));"
    assert text.count(info_status)==1, 'Preview status row hook changed'
    text=text.replace(info_status,"addInfo('الحالة','Status',workflowLabel()); const workflowInfoValue=infoBody.lastElementChild?.lastElementChild;")
    hero_status="const label = draft ? L('مسودة','Draft') : pending ? L('قيد المراجعة','Under review') : closed ? L('مغلق','Closed') : L('منشور','Published');"
    assert text.count(hero_status)==1, 'Preview hero status hook changed'
    text=text.replace(hero_status,"const label=workflowLabel(); if(workflowInfoValue)workflowInfoValue.textContent=label;")
    request_page.write_text(text,encoding='utf8')
    for name in ['storage.js','host-theme.js','unified.css','neumorphic.css']:
        shutil.copyfile(ROOT/'tools'/('embed-'+name),OUT/'assets'/name)
shutil.copyfile(ROOT/'tools/editor-safe-markup.js', OUT/'assets/safe-markup.js')
shutil.copyfile(ROOT/'tools/editor-tools.css', OUT/'assets/editor-tools.css')
shutil.copyfile(ROOT/'tools/embed-workspace-context.js', OUT/'assets/workspace-context.js')
manifest={p.relative_to(OUT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in OUT.rglob('*') if p.is_file()}
(ROOT/'embed-source-manifest.json').write_text(json.dumps({'source_sha256':hashlib.sha256(SOURCE.read_bytes()).hexdigest(),'adaptation':'Original supplied HTML and rendering code. Local prototype storage, offline utility CSS, no reference server. Guest/member are labeled fixture projections only.','files':manifest},indent=2),encoding='utf8')
print('Rebuilt supplied module:',len(manifest),'files')
