"""Ten consecutive strict cold boots of the SD-host image + module telemetry probe.

Reuses work/hookpack/qemu_check.run_once's criteria, but the SD-host build has no
hookpack STATUS block: the contract here is "boots stock-identical when no
B:\\Z62APP.BIN is on the card".  So status is *expected absent* (no_status=True)
and the module telemetry window 0xC5EFFE80 is probed to prove the fail-open path
left nothing behind.

    C:/Python314/python.exe work/z6ii_precapture/qemu_check_sdhost10.py \
        dist/precapture/Z6_2_0170_sdhost.bin

Summary -> <stem>_sdhost10_result.json next to the image.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(r'D:\z6ii_fw_lab')
sys.path.insert(0, str(ROOT / 'work' / 'hookpack'))
sys.path.insert(0, str(ROOT / 'z62_webui'))
sys.path.insert(0, str(ROOT / 'work'))
import qemu_check as qc  # noqa: E402

N = 10
TEL = 0xC5EFFE80
BAD = re.compile(r'Taking exception|Data Abort|Prefetch Abort|undefined instruction'
                 r'|PANIC|panic:|assert|qemu: fatal|HardFault', re.I)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def xp(m, addr, words):
    if not m.qmp:
        return []
    resp = m.qmp.send({'execute': 'human-monitor-command',
                       'arguments': {'command-line': 'xp/%dwx %#x' % (words, addr)}})
    return qc.parse_xp(resp.get('return', '') if isinstance(resp, dict) else '')


def run_once(src: Path, tag: str) -> dict:
    """One strict cold boot, stock-fail-open contract."""
    master = qc.to_mas(src)
    import os
    os.environ['Z62_GATE_STRICT'] = '1'
    os.environ.pop('Z62_GATE_TIMEOUT_MS', None)
    import console as C
    m = C.Machine()
    cfg = dict(master=str(master),
               slave=str(ROOT / 'fw_verified' / 'eg1850_sla_01700'),
               controller=str(ROOT / 'fw_verified' / 'ex1850_012000.bi'),
               card=str(ROOT / '.local' / 'sdcard.raw'),
               aux=qc.AUX, profile='z62-dual', main_screen=True, logport=False,
               clear_status=True)
    ok = m.start(cfg)
    if not ok.get('ok'):
        return dict(tag=tag, passed=False, error='START FAIL %s' % ok.get('error'))
    t0 = time.time()
    guest = None
    while time.time() - t0 < 240:
        time.sleep(3)
        if not m.running():
            m.stop()
            return dict(tag=tag, passed=False,
                        error='EXITED early after %.1fs' % (time.time() - t0))
        guest = m.guest_seconds()
        if guest is not None and guest >= 2.6:
            break
    wall = round(time.time() - t0, 1)
    gpu = m.gpu_counters()
    pcs = {c['cpu']: c['pc'] for c in m.cores()}
    shot = m.shot()
    from boot_one import png_nonblack  # noqa: E402
    px = png_nonblack(shot) if shot else 0
    st = xp(m, qc.STATUS, 12)
    tel = xp(m, TEL, 16)
    log_path = Path(m.log_path)
    log = log_path.read_text(errors='replace') if log_path.exists() else ''
    m.stop()

    up = gpu.get('successful-uploads') or 0
    rnd = gpu.get('rendered-commands') or 0
    cpu0 = pcs.get(0)
    boot_ok = ((guest or 0) >= 2.4 and up >= 250 and rnd >= 200 and px > 30
               and cpu0 != qc.DEADLOOP)
    hits = BAD.findall(log)
    modes = re.findall(r'z62\.gate mode=(\S+)', log)
    accepted = len(re.findall(r'z62\.gate submit=[^\n]*accepted', log))
    rejected = len(re.findall(r'z62\.gate submit=[^\n]*rejected', log))
    strict_ok = (sum(1 for x in modes if x == 'strict') >= 2
                 and not any(x != 'strict' for x in modes)
                 and accepted > 0 and rejected == 0)
    magic = st[0] if st else 0
    count = st[4] if len(st) > 4 else 0
    tel_magic = tel[0] if tel else 0
    passed = bool(boot_ok and not hits and strict_ok
                  and magic != qc.SMAGIC and count == 0 and tel_magic != 0x5A364350)
    return dict(tag=tag, passed=passed, guest=guest, up=up, rnd=rnd, px=px,
                cpu0=cpu0, wall_s=wall, faults=hits[:5], gate_modes=modes,
                gate_accepted=accepted, gate_rejected=rejected,
                strict_ok=strict_ok, status_magic=magic, status_count=count,
                tel_magic=tel_magic, log_path=str(log_path), words=st, tel=tel)


def print_row(r: dict):
    if 'error' in r:
        print('%-10s FAIL %s' % (r['tag'], r['error']), flush=True)
        return
    print('%-10s %s guest=%s up=%s rnd=%s px=%s wall=%ss gate=%d/%d faults=%d '
          'status=%#x/%d tel=%#x'
          % (r['tag'], 'PASS' if r['passed'] else 'FAIL', r['guest'], r['up'],
             r['rnd'], r['px'], r['wall_s'], r['gate_accepted'],
             r['gate_rejected'], len(r['faults']), r['status_magic'],
             r['status_count'], r['tel_magic']), flush=True)
    if r['faults']:
        print('           faults: ' + '; '.join(r['faults']), flush=True)


def main() -> int:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else \
        ROOT / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin'
    if not src.is_file():
        raise SystemExit('no such image: %s' % src)
    digest = sha256(src)
    print('image  %s' % src)
    print('sha256 %s' % digest)
    print('mode   strict cold boot, no B:\\Z62APP.BIN on card (fail-open contract)')
    print('plan   %d consecutive QEMU cold boots\n' % N)
    runs, t_start = [], time.time()
    for i in range(1, N + 1):
        r = run_once(src, 'run%d/%d' % (i, N))
        print_row(r)
        runs.append({k: v for k, v in r.items() if k not in ('words', 'tel')})
        print(flush=True)
    ok = len(runs) == N and all(r.get('passed') for r in runs)
    summary = dict(image=str(src), sha256=digest, requested_runs=N,
                   completed_runs=len(runs), verdict='PASS' if ok else 'FAIL',
                   elapsed_s=round(time.time() - t_start, 1),
                   guest_min=min(r.get('guest') or 0 for r in runs),
                   guest_max=max(r.get('guest') or 0 for r in runs),
                   px_min=min(r.get('px') or 0 for r in runs),
                   up_min=min(r.get('up') or 0 for r in runs), runs=runs)
    out = src.with_name(src.stem + '_sdhost10_result.json')
    out.write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print('=== VERDICT: %s (%d/%d) in %ss, guest %s..%s, px_min=%s, up_min=%s ==='
          % (summary['verdict'], len(runs), N, summary['elapsed_s'],
             summary['guest_min'], summary['guest_max'], summary['px_min'],
             summary['up_min']))
    print('summary: %s' % out)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
