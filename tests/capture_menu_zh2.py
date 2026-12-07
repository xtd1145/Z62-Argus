r"""Navigate to the Setup Menu tab and screenshot the first rows (pre-capture row).

    C:/Python314/python.exe work/z6ii_precapture/capture_menu_zh2.py --card=.local/sdcard_z62app_v4.raw

MENU -> LEFT (tab column) -> DOWN x4 (wrench) -> RIGHT (enter) -> screenshot;
then DOWN x2 with a screenshot after each.  Saves .local/setup_0.png ...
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
    ap.add_argument('--image', type=Path, default=ROOT / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin')
    ap.add_argument('--card', type=Path, default=ROOT / '.local' / 'sdcard_z62app_v4.raw')
    ap.add_argument('--guest-target', type=float, default=3.2)
    ap.add_argument('--outdir', type=Path, default=ROOT / '.local')
    ap.add_argument('--tab-downs', type=int, default=4)
    args = ap.parse_args()

    master = qc.to_mas(args.image)
    M = C.Machine()
    cfg = dict(master=str(master), slave=str(ROOT / 'fw_verified' / 'eg1850_sla_01700'),
               controller=str(ROOT / 'fw_verified' / 'ex1850_012000.bi'),
               card=str(args.card), aux=qc.AUX, profile='z62-dual',
               main_screen=True, logport=True, clear_status=True)
    ok = M.start(cfg)
    if not ok.get('ok'):
        return 2
    try:
        begin = time.monotonic()
        while time.monotonic() - begin < 900:
            g = M.guest_seconds()
            print(f'[{time.monotonic() - begin:6.1f}s] guest={g}', flush=True)
            if g is not None and g >= args.guest_target:
                break
            time.sleep(10)

        def snap(name):
            path = M.shot()
            if path and Path(path).exists():
                out = args.outdir / name
                Path(path).replace(out)
                print(f'{name} <- {out}', flush=True)

        M.press('menu')
        snap('setup_a_menu.png')
        M.press('left')
        snap('setup_b_tabs.png')
        for _ in range(args.tab_downs):
            M.press('down')
        snap('setup_c_tab.png')
        M.press('right')
        snap('setup_0.png')
        M.press('down')
        snap('setup_1.png')
        M.press('down')
        snap('setup_2.png')
    finally:
        M.stop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
