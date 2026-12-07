"""Disassemble a VA window of the stock Z6 II master module (Thumb-2, MAS_BASE = 0x10020000).

    python work/z6ii_precapture/disasm_mas.py 0x1032C9CC 64
    python work/z6ii_precapture/disasm_mas.py 0x1032C9CC 32 --arm
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB

HERE = Path(__file__).resolve().parent
BASE = 0x10020000


def _default_mas() -> Path:
    env_r = os.environ.get('Z62_REPO_ROOT')
    roots = ([Path(env_r).resolve()] if env_r else []) + [HERE.parents[1], *HERE.parents, Path(r'D:\z6ii_fw_lab')]
    for r in roots:
        cand = r / 'all_modules' / 'Z6_2_0170' / 'eg1850_mas_01700'
        if cand.is_file():
            return cand
    return Path(r'D:\z6ii_fw_lab\all_modules\Z6_2_0170\eg1850_mas_01700')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('va', type=lambda s: int(s, 0))
    ap.add_argument('length', type=lambda s: int(s, 0))
    ap.add_argument('--arm', action='store_true')
    ap.add_argument('--mas', type=Path, default=_default_mas())
    args = ap.parse_args()

    data = args.mas.read_bytes()
    off = (args.va & ~1) - BASE
    if off < 0 or off + args.length > len(data):
        raise SystemExit(f'window out of module (MAS_BASE=0x{BASE:08x}): off=0x{off:x} len={len(data):#x}')
    mode = CS_MODE_ARM if args.arm else CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, mode)
    md.detail = False
    for i in md.disasm(data[off:off + args.length], args.va & ~1):
        print(f'{i.address:#010x}: {i.bytes.hex():<12} {i.mnemonic:<10} {i.op_str}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
