"""Build a relocatable Z6 II C 1.70 native Thumb module (Z62M -> Z62APP.BIN) using zig cc + ld.lld.

Works identically both inside `work/z6ii_precapture/` and inside an extracted
standalone sideload pack (`tools/build_z6ii_module.py src/z62_precapture_main.c ...`).
"""
from __future__ import annotations

import argparse
import binascii
import json
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TARGET = 0x01700062
HEADER = 64
MAX_FILE = 1 << 20
MAX_MEMORY = 4 << 20


def find_zig() -> str:
    env_zig = os.environ.get('ZIG')
    if env_zig and Path(env_zig).is_file():
        return env_zig
    for anc in (HERE, *HERE.parents):
        cand = anc / 'tools' / 'zig'
        if cand.is_dir():
            for p in sorted(cand.glob('**/zig.exe')):
                if p.is_file():
                    return str(p)
    z = shutil.which('zig')
    if z:
        return z
    local = Path(os.environ.get('LOCALAPPDATA', ''))
    for pat in ('Microsoft/WinGet/Packages/zig.zig*/**/zig.exe',
                'Microsoft/WinGet/Links/zig.exe'):
        for p in sorted(local.glob(pat)):
            if p.is_file():
                return str(p)
    try:
        import ziglang  # type: ignore
        zp = Path(ziglang.__file__).resolve().parent / 'zig.exe'
        if zp.is_file():
            return str(zp)
    except ImportError:
        pass
    raise SystemExit('zig not found in ZIG env, tools/zig, PATH, WinGet packages, or ziglang pip package')


def resolve_sdk_dir(source: Path) -> Path:
    src_dir = source.resolve().parent
    for cand in (src_dir / 'sdk', HERE / 'sdk', HERE.parent / 'src' / 'sdk'):
        if (cand / 'module.ld').is_file() and (cand / 'z62.h').is_file():
            return cand
    raise SystemExit(f'sdk/ directory (z62.h, module.ld) not found near {source} or {HERE}')


def seal(data: bytes) -> bytes:
    buf = bytearray(data)
    buf[32:36] = bytes(4)
    struct.pack_into('<I', buf, 32, binascii.crc32(buf))
    return bytes(buf)


def from_elf(data: bytes) -> tuple[bytes, dict]:
    if data[:7] != b'\x7fELF\x01\x01\x01' or struct.unpack_from('<H', data, 18)[0] != 40:
        raise ValueError('Expected little-endian ELF32 ARM')
    entry, _, shoff = struct.unpack_from('<III', data, 24)
    shsize, count = struct.unpack_from('<HH', data, 46)
    if shsize != 40:
        raise ValueError('Unexpected section format')
    sections = [struct.unpack_from('<10I', data, shoff + i * 40) for i in range(count)]
    symbols = {}
    for section in sections:
        if section[1] != 2:
            continue
        strings = sections[section[6]]
        names = data[strings[4]:strings[4] + strings[5]]
        for off in range(section[4], section[4] + section[5], 16):
            name, value, _, _, _, index = struct.unpack_from('<IIIBBH', data, off)
            label = names[name:].split(b'\0', 1)[0].decode()
            if index == 0 and label:
                raise ValueError('Undefined module symbol: ' + label)
            symbols[label] = value
    image_size, memory_size = symbols['__image_end'], symbols['__memory_end']
    z62_sym = symbols.get('z62_main', 0)
    if not 0 < image_size <= memory_size or not (z62_sym & 1) or (entry & ~1) >= image_size:
        raise ValueError(
            f'Invalid module image or Thumb entry: entry={entry:#x} sym={z62_sym:#x} '
            f'img={image_size:#x} mem={memory_size:#x}'
        )
    if memory_size > MAX_MEMORY:
        raise ValueError(f'Module image and BSS exceed {MAX_MEMORY >> 20} MiB limit')
    image = bytearray(image_size)
    for _, kind, flags, addr, off, size, *_ in sections:
        if flags & 2 and kind != 8 and size:
            if addr + size > image_size:
                raise ValueError('Allocated section outside image')
            image[addr:addr + size] = data[off:off + size]
    relocations = []
    relative = {0, 3, 10, 25, 26, 28, 29, 30, 42, 45, 46, 49, 50, 51}
    for section in sections:
        if section[1] != 9 or not sections[section[7]][2] & 2:
            continue
        for off in range(section[4], section[4] + section[5], 8):
            address, info = struct.unpack_from('<II', data, off)
            kind = info & 255
            if kind == 2:  # R_ARM_ABS32
                if address % 4 or address + 4 > image_size:
                    raise ValueError('Unaligned or out-of-bounds pointer relocation')
                value, = struct.unpack_from('<I', image, address)
                if value >= memory_size:
                    raise ValueError('Absolute pointer outside module')
                relocations.append(address)
            elif kind not in relative:
                raise ValueError(f'Unsupported ARM relocation {kind} at {address:#x}')
    relocations.sort()
    if len(set(relocations)) != len(relocations):
        raise ValueError('Duplicate relocation')
    file_size = HEADER + image_size + 4 * len(relocations)
    if file_size > MAX_FILE:
        raise ValueError(f'Module exceeds {MAX_FILE >> 20} MiB file limit')
    header = struct.pack('<4s15I', b'Z62M', 1, TARGET, file_size, image_size,
                         memory_size - image_size, entry & ~1, len(relocations), 0, *([0] * 7))
    packed = seal(header + image + b''.join(struct.pack('<I', off) for off in relocations))
    return packed, dict(
        magic='Z62M', target=hex(TARGET), file_bytes=len(packed),
        image_bytes=image_size, bss_bytes=memory_size - image_size,
        entry_offset=entry & ~1, relocations=len(relocations),
    )


def build(source: Path, extra_inc: list[Path] | None = None) -> tuple[bytes, dict]:
    zig = find_zig()
    sdk_dir = resolve_sdk_dir(source)
    src_dir = source.resolve().parent
    with tempfile.TemporaryDirectory(prefix='z62-mod-') as folder:
        obj, elf = Path(folder) / 'module.o', Path(folder) / 'module.elf'
        cmd = [zig, 'cc', '-target', 'thumb-freestanding-eabi', '-mcpu=cortex_a9', '-mthumb',
               '-mfloat-abi=soft', '-Os', '-fPIC', '-fvisibility=hidden',
               '-ffreestanding', '-fno-builtin', '-fno-unwind-tables',
               '-fno-asynchronous-unwind-tables', '-fno-stack-protector',
               '-Wall', '-Wextra', '-Wno-c23-extensions',
               '-I', str(sdk_dir), '-I', str(src_dir)]
        for inc in (extra_inc or []):
            cmd += ['-I', str(inc)]
        cmd += ['-c', str(source), '-o', str(obj)]
        subprocess.run(cmd, check=True)
        subprocess.run([zig, 'ld.lld', '-T', str(sdk_dir / 'module.ld'),
                        '--emit-relocs', '--no-undefined', str(obj), '-o', str(elf)], check=True)
        return from_elf(elf.read_bytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('source', type=Path)
    ap.add_argument('--output', required=True, type=Path)
    ap.add_argument('--include', action='append', default=[])
    args = ap.parse_args()
    mod, rep = build(args.source, [Path(x) for x in args.include])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(mod)
    print(json.dumps(rep, indent=2))


if __name__ == '__main__':
    main()
