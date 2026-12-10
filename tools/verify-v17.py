"""V17 acceptance: build, units, backend, feature suite and the v16 regressions."""
from pathlib import Path
import datetime, hashlib, json, os, shutil, socket, subprocess, sys, time, urllib.request

R = Path(__file__).resolve().parents[1]
PROJECT = R.parent.parent
Q = R / 'qa'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inputs():
    out = {}
    for folder in ['src', 'public', 'dist', 'ai_bridge', 'tools']:
        for path in (R / folder).rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts:
                out[path.relative_to(R).as_posix()] = sha(path)
    return out


def main():
    receipt = Q / 'v17-acceptance.json'
    if receipt.exists():
        shutil.copyfile(receipt, Q / ('v17-history-' + datetime.datetime.now().strftime('%Y%m%dT%H%M%S') + '.json'))
    before = inputs()
    report = {'ok': False, 'timestamp_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'scope': 'Local v17 acceptance; synthetic state only, no live platform connector', 'input_sha256': before, 'commands': []}
    ui = None

    def save():
        receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')

    try:
        with socket.socket() as probe:
            probe.settimeout(.3)
            if probe.connect_ex(('127.0.0.1', 8798)) == 0:
                raise RuntimeError('Port8798 in use (running launcher?). Stop it before the gate.')

        expected = (R / 'dist/index.html').read_bytes()
        with socket.socket() as probe:
            probe.settimeout(.3)
            busy = probe.connect_ex(('127.0.0.1', 8797)) == 0
        if busy:
            with urllib.request.urlopen('http://127.0.0.1:8797/rfq', timeout=3) as got:
                if got.read(len(expected) + 1) != expected:
                    raise RuntimeError('Port8797 serves a different build; not touched')
        else:
            ui = subprocess.Popen([sys.executable, 'tools/serve-layout-candidate.py', '--directory', 'dist', '--port', '8797'], cwd=R, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 20
            ready = False
            while time.monotonic() < deadline:
                if ui.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen('http://127.0.0.1:8797/rfq', timeout=2) as got:
                        ready = got.read(len(expected) + 1) == expected
                    if ready:
                        break
                except OSError:
                    pass
                time.sleep(.2)
            if not ready:
                raise RuntimeError('Owned UI server did not serve the built index')
        report['ui_served_by_gate'] = ui is not None

        env = dict(os.environ, RFQ_REPORT_QA_BASE='http://127.0.0.1:8797', NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost')
        commands = [
            ['node', 'node_modules/prettier/bin/prettier.cjs', '--check', 'src/features/rfq'],
            ['node', 'node_modules/typescript/bin/tsc', '-b'],
            ['node', 'node_modules/eslint/bin/eslint.js', '.'],
            ['node', 'node_modules/vitest/vitest.mjs', 'run', '--config', 'vitest.rfq.config.ts'],
            [sys.executable, '-m', 'unittest', 'ai_bridge.test_central', '-v'],
            [sys.executable, '-m', 'ai_bridge.check_backend'],
            [sys.executable, 'tools/preflight.py'],
            [sys.executable, 'tools/check-v17.py'],
            [sys.executable, 'tools/check-approvals-volume.py'],
            ['node', 'tools/check-sync-preserved.mjs'],
            ['node', 'tools/check-platform-reports.mjs'],
        ]
        for command in commands:
            entry = {'command': command}
            report['commands'].append(entry)
            save()
            try:
                done = subprocess.run(command, cwd=R, env=env, capture_output=True, text=True, encoding='utf8', errors='replace', timeout=300)
                entry.update(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)
            except subprocess.TimeoutExpired as error:
                entry.update(exit_code=None, error='Timeout')
            save()
            print(('PASS ' if entry.get('exit_code') == 0 else 'FAIL ') + str(command), flush=True)
            if entry.get('exit_code') != 0:
                raise RuntimeError('Command failed: ' + str(command))
    except Exception as error:
        report['error'] = str(error)
    finally:
        if ui and ui.poll() is None:
            ui.terminate()
            try:
                ui.wait(timeout=10)
            except subprocess.TimeoutExpired:
                ui.kill()

    try:
        report['source_unchanged'] = before == inputs()
        reports = {}
        for name in ['v17-feature-checks.json', 'approvals-volume.json', 'sync-preserved.json', 'platform-reports-checks.json', 'ai-backend-checks.json']:
            data = json.loads((Q / name).read_text(encoding='utf8'))
            reports[name] = {'ok': data.get('ok', data.get('passed', False)), 'sha256': sha(Q / name)}
        report['reports'] = reports
        report['ok'] = report['source_unchanged'] and all(row['ok'] for row in reports.values()) and 'error' not in report
    except Exception as error:
        report['ok'] = False
        report['error'] = report.get('error') or str(error)
    save()
    print('V17_ACCEPTANCE=' + str(report['ok']), flush=True)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
