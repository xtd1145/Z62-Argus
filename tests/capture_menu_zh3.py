r"""Try Z6 II menu tab navigation variants and screenshot each step.

    C:/Python314/python.exe work/z6ii_precapture/capture_menu_zh3.py

Sequence (each step screenshotted): MENU -> UP -> LEFT -> RIGHT -> DOWN x2.
Short holds (0.3 s wall) so the guest does not see a long press.
"""
from __future__ import annotations

import argparse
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
    ap.add_argument('--card', type=Path, default=ROOT / '.local' / 'sdcard_z62app_v4.raw')
    ap.add_argument('--guest-target', type=float, default=3.2)
    ap.add_argument('--outdir', type=Path, default=ROOT / '.local' / 'menu_try')
    args = ap.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)

    M = C.Machine()
    cfg = dict(master=str(qc.to_mas(ROOT / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin')),
               slave=str(ROOT / 'fw_verified' / 'eg1850_sla_01700'),
               controller=str(ROOT / 'fw_verified' / 'ex1850_012000.bi'),
               card=str(args.card), aux=qc.AUX, profile='z62-dual',
               main_screen=True, logport=True, clear_status=True)
    if not M.start(cfg).get('ok'):
        return 2
    try:
        begin = time.monotonic()
        while time.monotonic() - begin < 900:
            g = M.guest_seconds()
            print(f'[{time.monotonic() - begin:6.1f}s] guest={g}', flush=True)
            if g is not None and g >= args.guest_target:
                break
            time.sleep(10)

        steps = [('menu', 0.3), ('up', 0.3), ('left', 0.3), ('right', 0.3),
                 ('down', 0.3), ('down', 0.3), ('ok', 0.3)]
        for i, (key, hold) in enumerate(steps):
            M.press(key, hold)
            time.sleep(2.0)
            path = M.shot()
            if path and Path(path).exists():
                out = args.outdir / f'{i:02d}_{key}.png'
                Path(path).replace(out)
                print(f'{i:02d} {key} -> {out}', flush=True)
    finally:
        M.stop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
