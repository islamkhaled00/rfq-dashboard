"""Run synthetic acceptance and a real CLI smoke; write secret-free evidence."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
import httpx2

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / 'qa'


def main():
    started = datetime.now(timezone.utc).isoformat()
    inputs = {str(p.relative_to(ROOT)).replace('\\', '/'): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT / 'ai_bridge').glob('*.py'))}
    run = subprocess.run([sys.executable, '-m', 'unittest', 'ai_bridge.test_bridge', '-v'], cwd=ROOT, capture_output=True, text=True, timeout=45)
    scratch = ROOT.parent / 'rfq-ai-test-scratch'
    scratch.mkdir(exist_ok=True)
    smoke = {'passed': False}
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        command = [sys.executable, '-m', 'ai_bridge', '--port', str(port), '--data-dir', directory, '--ui-origin', 'http://127.0.0.1:8788']
        process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            with httpx2.Client(timeout=1) as client:
                until = time.monotonic() + 10
                while time.monotonic() < until:
                    try:
                        response = client.get(f'http://127.0.0.1:{port}/api/ai/status')
                        if response.status_code == 200:
                            status = response.json()
                            smoke = {'passed': status == {'service': 'rfq-ai-bridge', 'enabled': False, 'authenticated': False, 'endpoint': f'http://127.0.0.1:{port}/mcp', 'publish_connected': False, 'central_api_version':19, 'ui_origin':'http://127.0.0.1:8788', 'kill_switch': False}, 'status': status, 'owner_file_exists': (Path(directory) / 'owner-access.html').is_file(), 'loopback_host': '127.0.0.1'}
                            smoke['passed'] = smoke['passed'] and smoke['owner_file_exists']
                            break
                    except httpx2.HTTPError:
                        pass
                    if process.poll() is not None:
                        break
                    time.sleep(.1)
        finally:
            process.terminate()
            output, _ = process.communicate(timeout=10)
            smoke['owned_process_stopped'] = process.poll() is not None
            smoke['bootstrap_code_logged'] = 'code=' in output
            smoke['passed'] = smoke['passed'] and not smoke['bootstrap_code_logged'] and smoke['owned_process_stopped']
    record = {'started_at': started, 'completed_at': datetime.now(timezone.utc).isoformat(), 'command': 'python -m unittest ai_bridge.test_bridge -v', 'returncode': run.returncode, 'stdout': run.stdout, 'stderr': run.stderr, 'source_sha256': inputs, 'cli_smoke': smoke, 'passed': run.returncode == 0 and smoke['passed'], 'external_connections': False, 'real_user_store_opened': False}
    QA.mkdir(exist_ok=True)
    (QA / 'ai-backend-checks.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    print(run.stdout + run.stderr)
    print('CLI smoke:', json.dumps(smoke))
    print('Evidence: qa/ai-backend-checks.json')
    return 0 if record['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
