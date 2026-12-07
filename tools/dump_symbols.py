"""Build the module ELF (kept on disk) and dump symbol addresses for Unicorn debugging.

Works both in-repo (`work/z6ii_precapture/dump_symbols.py`) and inside an extracted
sideload pack (`tools/dump_symbols.py`).
"""
from __future__ import annotations

import argparse
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_z6ii_module as bm  # noqa: E402


def _default_src() -> Path:
    for cand in (HERE / 'z62_precapture_main.c', HERE.parent / 'src' / 'z62_precapture_main.c'):
        if cand.is_file():
            return cand
    return HERE / 'z62_precapture_main.c'


OUT = (HERE.parent if (HERE.parent / 'src').is_dir() else HERE.parents[1]) / '.local' / 'z62dbg'
OBJ = OUT / 'module.o'
ELF = OUT / 'module.elf'

DEFAULT_SYMS = [
    'enabled', 'in_flight', 'file_done', 'fallback', 'stream', 'card_jobs',
    'card_routes', 'card_local_idx', 'card_expected', 'card_finished',
    'card_tracked', 'card_exposures', 'card_groups', 'card_image_count',
    'card_image_next', 'card_queue_pre_done', 'card_queue_post_seen',
    'card_peer_inflight', 'peer_active', 'ring_busy', 'gate_active',
    'half', 'half_latch', 'control', 'triggered', 'full_latch', 'cycle_done',
    'z62_cfg', 'z62_burst_cfg', 'z62_burst_snap', 'af_replay', 'pre_capture_ready', 'z62_main',
    '__image_end', '__memory_end',
]


def build(src: Path) -> None:
    zig = bm.find_zig()
    sdk_dir = bm.resolve_sdk_dir(src)
    OUT.mkdir(parents=True, exist_ok=True)
    subprocess.run([zig, 'cc', '-target', 'thumb-freestanding-eabi', '-mcpu=cortex_a9',
                    '-mthumb', '-mfloat-abi=soft', '-Os', '-fPIC', '-fvisibility=hidden',
                    '-ffreestanding', '-fno-builtin', '-fno-unwind-tables',
                    '-fno-asynchronous-unwind-tables', '-fno-stack-protector',
                    '-Wall', '-Wextra', '-Wno-c23-extensions',
                    '-I', str(sdk_dir), '-I', str(src.resolve().parent),
                    '-c', str(src), '-o', str(OBJ)], check=True)
    subprocess.run([zig, 'ld.lld', '-T', str(sdk_dir / 'module.ld'),
                    '--emit-relocs', '--no-undefined', str(OBJ), '-o', str(ELF)], check=True)


def symbols() -> dict[str, int]:
    data = ELF.read_bytes()
    _, _, shoff = struct.unpack_from('<III', data, 24)
    _shsize, count = struct.unpack_from('<HH', data, 46)
    sections = [struct.unpack_from('<10I', data, shoff + i * 40) for i in range(count)]
    out: dict[str, int] = {}
    for section in sections:
        if section[1] != 2:
            continue
        strings = sections[section[6]]
        names = data[strings[4]:strings[4] + strings[5]]
        for off in range(section[4], section[4] + section[5], 16):
            name, value, _size, _, _, _index = struct.unpack_from('<IIIBBH', data, off)
            label = names[name:].split(b'\0', 1)[0].decode()
            if label:
                out[label] = value
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', type=Path, default=_default_src())
    ap.add_argument('--sym', action='append', default=[])
    ap.add_argument('--rebuild', action='store_true')
    args = ap.parse_args()
    if args.rebuild or not ELF.exists():
        build(args.source)
    syms = symbols()
    want = args.sym or DEFAULT_SYMS
    for name in want:
        if name in syms:
            print(f'{name:24s} 0x{syms[name]:08x}')
        else:
            print(f'{name:24s} <missing>')
    return 0


if __name__ == '__main__':
    sys.exit(main())
