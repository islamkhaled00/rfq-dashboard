"""Preflight: refuse to start on a port this app does not own, and say why in Arabic."""
from pathlib import Path
import json, socket, sys, urllib.request

ROOT = Path(__file__).resolve().parents[1]
UI_PORT, API_PORT = 8797, 8798


def occupied(port: int) -> bool:
    for _ in range(6):
        with socket.socket() as sock:
            sock.settimeout(.3)
            if sock.connect_ex(('127.0.0.1', port)) == 0:
                return True
    return False


def index_matches() -> bool:
    try:
        expected = (ROOT / 'dist/index.html').read_bytes()
        with urllib.request.urlopen(f'http://127.0.0.1:{UI_PORT}/rfq', timeout=2) as got:
            return got.read(len(expected) + 1) == expected
    except OSError:
        return False


def main() -> int:
    report = {'ui_port': UI_PORT, 'api_port': API_PORT, 'built_index': (ROOT / 'dist/index.html').is_file()}
    if not report['built_index']:
        report['ok'] = False
        report['reason_ar'] = 'البناء غير موجود. شغّل البناء أولًا.'
        report['reason_en'] = 'Built index missing.'
    elif occupied(API_PORT):
        report['ok'] = False
        report['reason_ar'] = f'المنفذ {API_PORT} مستخدم بالفعل. اقفل الخدمة القديمة ثم أعد المحاولة؛ لن نوقف خدمة لا نملكها.'
        report['reason_en'] = f'Port {API_PORT} is in use; nothing was stopped.'
    elif occupied(UI_PORT) and not index_matches():
        report['ok'] = False
        report['reason_ar'] = f'المنفذ {UI_PORT} يخدم بناءً مختلفًا. لن نستخدمه.'
        report['reason_en'] = f'Port {UI_PORT} serves a different build.'
    else:
        report['ok'] = True
        report['ui_ready'] = occupied(UI_PORT)
        gate = ROOT / 'qa/v16-final-acceptance.json'
        if gate.is_file():
            try:
                report['last_gate_ok'] = json.loads(gate.read_text(encoding='utf8')).get('ok')
            except ValueError:
                report['last_gate_ok'] = None
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
