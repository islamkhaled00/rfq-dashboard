"""Re-check committed PDF evidence without the bridge, the network or a test fixture.

Two modes:

    # 1. Re-verify every artifact recorded in the evidence manifest (used by CI)
    python tools/pdf/verify_isolation.py --evidence qa/pdf/isolation-evidence.json

    # 2. Ask an ad-hoc question about one file
    python tools/pdf/verify_isolation.py --pdf qa/pdf/iso-eg-2-en.pdf \
        --present REF-ISO-EG-2 --present 4444.44 --absent REF-ISO-EG-1

Exit code 0 means every required token was found and no forbidden token leaked; 1 means at
least one artifact failed (the violation is printed), 2 means the evidence itself is unusable.
Path resolution is relative to the manifest, so the check works from any working directory.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent.parent))

from tools.pdf import pdf_inspect  # noqa: E402  (path bootstrap must run first)


def check_file(path: Path, present=(), absent=()) -> dict:
    if not path.is_file():
        return {'file': str(path), 'ok': False, 'error': 'missing file'}
    blob = path.read_bytes()
    if not pdf_inspect.is_pdf(blob):
        return {'file': str(path), 'ok': False, 'error': 'not a PDF'}
    text = pdf_inspect.extract_text(blob)
    result = pdf_inspect.verdict(text, present, absent)
    result.update({'file': str(path), 'rfq_id': None, 'sha256': pdf_inspect.sha256(blob),
                   'bytes': len(blob), 'pages': pdf_inspect.page_count(blob),
                   'references': pdf_inspect.references(text),
                   'amounts': pdf_inspect.amounts(text),
                   'filenames': pdf_inspect.filenames(text),
                   'checked_present': list(present), 'checked_absent': list(absent)})
    return result


def check_evidence(manifest: Path) -> list:
    document = json.loads(manifest.read_text(encoding='utf-8'))
    folder = manifest.parent
    results = []
    for artifact in document.get('artifacts') or []:
        result = check_file(folder / artifact['file'], artifact.get('present') or [],
                            artifact.get('absent') or [])
        result['rfq_id'] = artifact.get('rfq_id')
        result['recorded_sha256'] = artifact.get('sha256')
        # Bytes must still be the bytes the test saw: a hand-edited artifact is not evidence.
        if result.get('sha256') and artifact.get('sha256') != result['sha256']:
            result['ok'] = False
            result.setdefault('error', 'sha256_mismatch')
        results.append(result)
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--evidence', type=Path, help='evidence manifest produced by the test suite')
    parser.add_argument('--pdf', type=Path, help='single PDF to inspect')
    parser.add_argument('--present', action='append', default=[], help='token that must appear')
    parser.add_argument('--absent', action='append', default=[], help='token that must not appear')
    parser.add_argument('--dump-text', action='store_true', help='print the extracted text')
    parser.add_argument('--json', type=Path, help='write the results here')
    args = parser.parse_args(argv)

    if args.evidence:
        results = check_evidence(args.evidence)
    elif args.pdf:
        results = [check_file(args.pdf, args.present, args.absent)]
        if args.dump_text and args.pdf.is_file():
            print(pdf_inspect.extract_text(args.pdf.read_bytes()))
    else:
        parser.error('one of --evidence or --pdf is required')
        return 2

    for result in results:
        status = 'PASS' if result.get('ok') else 'FAIL'
        print(f"{status} {result.get('file')} rfq={result.get('rfq_id')}")
        for token in result.get('missing') or []:
            print(f"     missing: {token!r}")
        for token in result.get('leaked') or []:
            print(f"     leaked:  {token!r}")
        if result.get('error'):
            print(f"     error:   {result['error']}")
        print(f"     references={result.get('references')} amounts={result.get('amounts')}")
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if results and all(result.get('ok') for result in results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
