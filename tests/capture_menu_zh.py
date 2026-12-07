r"""Boot V4 with the injected card, open the Setup Menu and screenshot the Chinese labels.

    C:/Python314/python.exe work/z6ii_precapture/capture_menu_zh.py --card=.local/sdcard_z62app_v4.raw

Saves .local/menu_zh_0.png (after MENU) and menu_zh_1..3.png (after each RIGHT, i.e.
the four menu tabs).  The pre-capture row is the first row of the Setup Menu.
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
    args = ap.parse_args()

    master = qc.to_mas(args.image)
    M = C.Machine()
    cfg = dict(master=str(master), slave=str(ROOT / 'fw_verified' / 'eg1850_sla_01700'),
               controller=str(ROOT / 'fw_verified' / 'ex1850_012000.bi'),
               card=str(args.card), aux=qc.AUX, profile='z62-dual',
               main_screen=True, logport=True, clear_status=True)
    ok = M.start(cfg)
    print(f'start ok={ok.get("ok")}', flush=True)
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

        for i in range(5):
            name = 'menu' if i == 0 else 'right'
            M.press(name)
            target = args.outdir / f'menu_zh_{i}.png'
            path = M.shot()
            if path and Path(path).exists():
                Path(path).replace(target)
                print(f'[{i}] {name} -> {target}', flush=True)
            else:
                print(f'[{i}] {name} -> screenshot failed', flush=True)
            time.sleep(1.0)
    finally:
        M.stop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
