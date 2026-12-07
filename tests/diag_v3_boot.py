"""Boot the V3 module image in the full QEMU machine and sample guest time / PCs.

The v3 module image (64 slots, 544 MiB, on-card config load) made the previous
probe run much slower than v2, so this samples the 48 MHz counter and every
core's PC through the HMP socket (which has a 10 s timeout) to see whether the
guest is advancing or stopped.

    C:/Python314/python.exe -u work/z6ii_precapture/diag_v3_boot.py --card=.local/sdcard_z62app_v3.raw --seconds=120
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

ROOT = Path(r'D:\z6ii_fw_lab')
sys.path.insert(0, str(ROOT / 'work' / 'hookpack'))
sys.path.insert(0, str(ROOT / 'z62_webui'))
sys.path.insert(0, str(ROOT))
import qemu_check as qc  # noqa: E402
import console as C  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', type=Path, default=ROOT / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin')
    ap.add_argument('--card', type=Path, default=None)
    ap.add_argument('--seconds', type=float, default=120.0)
    ap.add_argument('--every', type=float, default=10.0)
    ap.add_argument('--log', type=Path, default=ROOT / '.local' / 'diag_v3_boot.log')
    ap.add_argument('--no-cores', action='store_true',
                    help='skip per-core PC sampling; HMP register reads slow the icount clock a lot')
    ap.add_argument('--guest-target', type=float, default=None,
                    help='stop (and dump) as soon as the guest clock passes this many seconds')
    args = ap.parse_args()

    log = args.log.open('w', encoding='utf-8')

    def note(text):
        print(text, flush=True)
        log.write(text + '\n')
        log.flush()

    master = qc.to_mas(args.image)
    M = C.Machine()
    cfg = dict(master=str(master), slave=str(ROOT / 'fw_verified' / 'eg1850_sla_01700'),
               controller=str(ROOT / 'fw_verified' / 'ex1850_012000.bi'),
               card=str(args.card) if args.card else None,
               aux=qc.AUX, profile='z62-dual', main_screen=True, logport=True, clear_status=True)
    ok = M.start(cfg)
    note(f'start {ok}')
    if not ok.get('ok'):
        return 2

    begin = time.monotonic()
    last = None
    while time.monotonic() - begin < args.seconds:
        time.sleep(args.every)
        try:
            g = M.guest_seconds()
        except Exception as exc:  # noqa: BLE001
            note(f'[{time.monotonic() - begin:6.1f}s] guest_seconds failed: {exc!r}')
            break
        try:
            cores = [] if args.no_cores else M.cores()
        except Exception as exc:  # noqa: BLE001
            cores = [{'error': repr(exc)}]
        note(f'[{time.monotonic() - begin:6.1f}s] guest={g}' + (f' cores={cores}' if cores else ''))
        if g is not None and last is not None and g == last:
            note('guest counter did not advance in this window')
        last = g
        if args.guest_target is not None and g is not None and g >= args.guest_target:
            note(f'guest target {args.guest_target} reached')
            break

    try:
        words = qc.parse_xp(M.hmp.cmd('xp/16wx 0xC5EFFE80'))
        note('telemetry: ' + ' '.join(f'{w:08x}' for w in words))
        anchor = qc.parse_xp(M.hmp.cmd('xp/4wx 0xC18AEDB0'))
        note('anchor: ' + ' '.join(f'{w:08x}' for w in anchor))
        if len(anchor) >= 2 and 0xC1800000 <= anchor[2] < 0xC6100000:
            state = qc.parse_xp(M.hmp.cmd(f'xp/12wx {anchor[2]:#x}'))
            note('loader state: ' + ' '.join(f'{w:08x}' for w in state))
    except Exception as exc:  # noqa: BLE001
        note(f'memory dump failed: {exc!r}')

    M.stop()
    note('stopped')
    log.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
