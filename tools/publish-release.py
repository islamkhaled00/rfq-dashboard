"""Publish the Beta.2 prerelease and verify the public downloads.

The token is read from GH_TOKEN (set in the environment by the caller from the credential
store); it is never printed, never written to disk, and never placed in a URL.

Steps: create (or reuse) the release for the tag, upload each asset, then download every asset
from its public URL without authentication and compare the SHA-256 with the local file.
"""
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = 'islamkhaled00/rfq-dashboard'
TAG = os.environ.get('TAG', 'v19.0.0-beta.2')
NAME = os.environ.get('NAME', 'RFQ Desk ' + TAG)
TOKEN = os.environ.get('GH_TOKEN', '')
if not TOKEN:
    sys.exit('GH_TOKEN is not set')

ASSETS = [
    'dist/RFQ-Desk-v19-beta.2-secured.zip',
    'dist/RFQ-Desk-Engineer-Integration-v19-beta.2.zip',
    'SHA256SUMS-release.txt',
    'SECURITY_HARDENING_REPORT.md',
    'SECURITY_TEST_REPORT.md',
    'FUNCTIONAL_ACCEPTANCE_REPORT.md',
    'PRODUCTION_READINESS_CHECKLIST.md',
]

ASSETS = [x.strip() for x in os.environ.get('PUBLISH_ASSETS', '').splitlines() if x.strip()] or ASSETS

BODY = """Beta.2 security-hardening prerelease.

Local acceptance (commands and outcomes in SECURITY_TEST_REPORT.md):

- backend suite 188 passing tests, including 28 against real workerd + D1;
- attachment transfers 29 (4 KiB to 25 MiB, byte-for-byte with SHA-256);
- independent owner approvals 13, decided by the Owner Gateway only;
- supplier isolation 12, backup/restore 5, rate limits 5, production safety 8;
- IndexedDB migration 11 in a real browser, vitest 88, reverse proxy 11 over HTTPS.

Not claimed: independent security certification, live platform publication, actual ChatGPT
connectivity (RC.1), and any Cloudflare deployment.
"""

if os.environ.get('BODY_FILE'):
    BODY = Path(os.environ['BODY_FILE']).read_text(encoding='utf-8')


def api(path, method='GET', payload=None, raw=None, content_type='application/json'):
    url = path if path.startswith('http') else f'https://api.github.com{path}'
    data = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header('Authorization', f'Bearer {TOKEN}')
    request.add_header('Accept', 'application/vnd.github+json')
    request.add_header('X-GitHub-Api-Version', '2022-11-28')
    if data is not None:
        request.add_header('Content-Type', content_type)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            body = response.read()
            return response.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as failure:
        detail = failure.read().decode('utf-8', 'ignore')[:300]
        return failure.code, {'error': detail}


def main():
    for asset in ASSETS:
        if not (ROOT / asset).exists():
            sys.exit(f'missing asset: {asset}')

    status, release = api(f'/repos/{REPO}/releases/tags/{TAG}')
    if status == 404:
        status, release = api(f'/repos/{REPO}/releases', 'POST', {
            'tag_name': TAG, 'name': NAME, 'body': BODY, 'prerelease': True, 'draft': False})
        print('created release', status, release.get('html_url'))
    else:
        print('release exists', status, release.get('html_url'))
    if status not in (200, 201):
        sys.exit(f'cannot create or read the release: {status} {release}')

    existing = {item['name'] for item in release.get('assets', [])}
    upload_url = release['upload_url'].split('{')[0]
    for asset in ASSETS:
        name = Path(asset).name
        if name in existing:
            print('asset already present:', name)
            continue
        blob = (ROOT / asset).read_bytes()
        status, answer = api(f'{upload_url}?name={urllib.parse.quote(name)}', 'POST', raw=blob,
                             content_type='application/octet-stream')
        print('uploaded', name, status, answer.get('size', answer.get('error', '')))

    print('\npublic verification')
    failures = 0
    for asset in ASSETS:
        local = hashlib.sha256((ROOT / asset).read_bytes()).hexdigest()
        url = f'https://github.com/{REPO}/releases/download/{TAG}/{urllib.parse.quote(Path(asset).name)}'
        try:
            with urllib.request.urlopen(url, timeout=300) as response:
                remote = hashlib.sha256(response.read()).hexdigest()
        except urllib.error.HTTPError as failure:
            remote = f'HTTP {failure.code}'
        ok = remote == local
        failures += 0 if ok else 1
        print(f"{'OK  ' if ok else 'BAD '} {Path(asset).name} {local} -> {remote[:16]}")
    print('\nall assets verified' if not failures else f'\n{failures} asset(s) failed verification')
    return 1 if failures else 0


if __name__ == '__main__':
    import urllib.parse
    raise SystemExit(main())
