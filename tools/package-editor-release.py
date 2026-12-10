"""Package only the verified local web prototype; preserve previous releases."""
from pathlib import Path
import hashlib,json,runpy,zipfile,urllib.request,argparse,re
ROOT=Path(__file__).resolve().parents[1]
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--version',default='v4');parser.add_argument('--receipt',default='qa/final-verification.json');parser.add_argument('--preview-base',default='http://127.0.0.1:8788');args=parser.parse_args();version=args.version
    from urllib.parse import urlsplit
    preview=urlsplit(args.preview_base)
    assert preview.scheme=='http' and preview.hostname in {'127.0.0.1','localhost'} and preview.path in {'','/'} and not preview.query and not preview.fragment and not preview.username,'Loopback preview base required'
    if not re.fullmatch(r'v[1-9][0-9]*',version):parser.error('Invalid release version')
    receipt_path=(ROOT/args.receipt).resolve()
    assert receipt_path.parent==(ROOT/'qa').resolve(), 'Receipt must be a local QA record'
    receipt=json.loads(receipt_path.read_text(encoding='utf8'))
    assert receipt['ok'] is True
    verifier=runpy.run_path(str(ROOT/'tools/verify-prototype.py'))
    assert verifier['inputs']()==receipt['source_sha256'],'Verified source changed'
    dist={p.relative_to(ROOT/'dist').as_posix():digest(p) for p in (ROOT/'dist').rglob('*') if p.is_file()}
    assert dist==receipt['dist_sha256'],'Built output changed'
    for name,entry in receipt.items():
        if name.endswith('-checks.json'):
            assert entry['ok'] and digest(ROOT/'qa'/name)==entry['sha256']
    previous={p.name:digest(p) for p in ROOT.parent.glob('RFQ-Desk-Shadcn-Prototype*.zip')}
    destination=ROOT.parent/f'RFQ-Desk-Shadcn-Prototype-{version}.zip'
    assert not destination.exists(),'Refuse to replace an existing release'
    paths=[]
    for folder in ['dist','src','public','sources','tools','qa','docs','ai_bridge']:
        paths.extend(p for p in (ROOT/folder).rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    paths.extend(p for p in ROOT.iterdir() if p.is_file() and (p.suffix in {'.json','.yaml','.ts','.js','.html','.md','.cmd'} or p.name in {'LICENSE','.prettierrc','.prettierignore'}))
    paths=sorted(set(paths));expected={f'rfq-shadcn-admin/{p.relative_to(ROOT).as_posix()}':p for p in paths}
    assert not any(part in {'.git','node_modules','.env'} for name in expected for part in Path(name).parts)
    with zipfile.ZipFile(destination,'x',zipfile.ZIP_DEFLATED) as archive:
        for name,p in expected.items():archive.write(p,name)
    with zipfile.ZipFile(destination) as archive:
        assert len(archive.namelist())==len(expected) and set(archive.namelist())==set(expected)
        assert archive.testzip() is None
        for name,p in expected.items():assert archive.read(name)==p.read_bytes(),name
    assert all(digest(ROOT.parent/name)==value for name,value in previous.items())
    for relative in ['index.html','rfq-module/assets/editor.js','rfq-module/assets/safe-markup.js']:
        with urllib.request.urlopen(args.preview_base.rstrip('/')+'/'+relative,timeout=10) as response:
            assert response.read()==(ROOT/'dist'/relative).read_bytes(),'Preview differs: '+relative
    report={'ok':True,'zip':str(destination),'bytes':destination.stat().st_size,'sha256':digest(destination),'members':len(expected),'archive_bytes_verified':True,'preview_matches_dist':True,'previous_releases_unchanged':True,'scope':'Local prototype, not production/platform integration'}
    (ROOT/f'qa/package-{version}.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(report,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
