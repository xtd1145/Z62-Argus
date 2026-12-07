"""Build and K8-sign the Nikon Z 6II C 1.70 SD-host firmware container (B:\\Z62APP.BIN loader).

Places the ~1.5 KiB loader inside eg1850_mas_01700's verified empty tail cave (f=0x2478300,
VA 0x12498300), keeping the exact stock 49,002,888-byte container and NOR layout.

Works both in-repo (`work/z6ii_precapture/build_z6ii_host.py`) and inside an extracted
sideload pack (`tools/build_z6ii_host.py --repo-root D:/z6ii_fw_lab ...`).
Pass `--legacy-v1-flashed` to deterministically reproduce the exact v1 host firmware
(`fe19de28f2b0ad3e402bc0c0e6a7d483e15a77ce1e199eab5425c8c74f1c5cf0`) flashed on real hardware.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent


def resolve_repo_root(explicit: Path | None = None) -> Path:
    cands = []
    if explicit:
        cands.append(explicit.resolve())
    env_r = os.environ.get('Z62_REPO_ROOT')
    if env_r:
        cands.append(Path(env_r).resolve())
    cands.extend([HERE.parents[1], *HERE.parents])
    for c in cands:
        if (c / 'repack_firmware.py').is_file() and (c / 'decrypt_firmware.py').is_file():
            return c
    return HERE.parents[1]


def resolve_src_dirs() -> tuple[Path, Path]:
    for base in (HERE, HERE.parent / 'src'):
        if (base / 'sdk' / 'z62.h').is_file() and (base / 'host' / 'host.c').is_file():
            return base / 'sdk', base / 'host'
    raise SystemExit(f'cannot locate sdk/ and host/ sources near {HERE}')


BASE = 0x10020000
CAVE_OFF = 0x2478300
CAVE_VA = BASE + CAVE_OFF      # 0x12498300
CAVE_MAX = 8192
INIT_HOOK_VA = 0x1045063C
INIT_HOOK_LEN = 10
BSS_OFF = 0x140C4
BSS_ORIG = (0xC18AEDC0, 0x1298A90)
BSS_NEW  = (0xC18AEDB8, 0x1298A98)
SCATTER_C610_FN_OFF = 0x1403C
SCATTER_COPY_FN = 0x1002006C
SCATTER_ZERO_FN = 0x10020088

DEFAULT_DUMP = Path(r'C:\Users\BI\Downloads\背面MT28FW01GABA1L(RB162)@BGA64_20261114_164254.BIN')
EXPECT_LEN = 49_002_888
NOR_OFF = 0x20000
NOR_LEN = 134_218_752


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def find_zig(root: Path) -> str:
    env_zig = os.environ.get('ZIG')
    if env_zig and Path(env_zig).is_file():
        return env_zig
    for anc in (root, HERE, *HERE.parents):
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
    raise SystemExit('zig not found in ZIG env, tools/zig, PATH, or WinGet packages')


def thumb_jump(site: int, length: int, target: int) -> bytes:
    padding = (-site) % 4
    code = struct.pack('<HH', 0xF8DF, 0xF000 | (4 if padding else 0))
    code += b'\x00\xbf' * (padding // 2) + struct.pack('<I', target | 1)
    if len(code) > length or (length - len(code)) % 2:
        raise ValueError('Hook does not fit instruction window')
    return code + b'\x00\xbf' * ((length - len(code)) // 2)


def parse_elf_symbols_and_section(elf_bytes: bytes, sec_name: str = '.extension'):
    if elf_bytes[:7] != b'\x7fELF\x01\x01\x01':
        raise ValueError('Expected ELF32 ARM')
    shoff = struct.unpack_from('<I', elf_bytes, 32)[0]
    shsize, shnum, shstrndx = struct.unpack_from('<HHH', elf_bytes, 46)
    secs = [struct.unpack_from('<10I', elf_bytes, shoff + i * shsize) for i in range(shnum)]
    shstr = secs[shstrndx]
    shnames = elf_bytes[shstr[4]:shstr[4] + shstr[5]]

    ext_bytes = None
    symbols = {}
    for s in secs:
        nm = shnames[s[0]:].split(b'\0', 1)[0].decode('ascii', 'ignore')
        if nm == sec_name:
            ext_bytes = elf_bytes[s[4]:s[4] + s[5]]
        if s[1] == 2:  # SHT_SYMTAB
            strsec = secs[s[6]]
            strtab = elf_bytes[strsec[4]:strsec[4] + strsec[5]]
            for off in range(s[4], s[4] + s[5], 16):
                st_name, st_val, _sz, _info, _oth, st_shndx = struct.unpack_from('<IIIBBH', elf_bytes, off)
                if st_shndx != 0:
                    sn = strtab[st_name:].split(b'\0', 1)[0].decode('ascii', 'ignore')
                    if sn:
                        symbols[sn] = st_val
    if ext_bytes is None:
        raise ValueError(f'section {sec_name} not found in ELF')
    return ext_bytes, symbols


def compile_host(zig: str, sdk_dir: Path | None = None, host_dir: Path | None = None) -> tuple[bytes, dict]:
    if sdk_dir is None or host_dir is None:
        sdk_dir, host_dir = resolve_src_dirs()
    with tempfile.TemporaryDirectory(prefix='z62-host-') as tmp:
        td = Path(tmp)
        entry_o, host_o, elf = td / 'entry.o', td / 'host.o', td / 'host.elf'
        common = [zig, 'cc', '-target', 'thumb-freestanding-eabi', '-mcpu=cortex_a9',
                  '-mthumb', '-mfloat-abi=soft', '-Os', '-ffreestanding', '-fno-builtin',
                  '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                  '-fno-stack-protector', '-I', str(sdk_dir)]
        subprocess.run(common + ['-c', str(host_dir / 'entry.S'), '-o', str(entry_o)], check=True)
        subprocess.run(common + ['-Wall', '-Wextra', '-Werror',
                                 '-c', str(host_dir / 'host.c'), '-o', str(host_o)], check=True)
        subprocess.run([zig, 'ld.lld', '-T', str(host_dir / 'host.ld'),
                        '--no-undefined', str(entry_o), str(host_o), '-o', str(elf)], check=True)
        return parse_elf_symbols_and_section(elf.read_bytes(), '.extension')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo-root', type=Path, help='path to z6ii_fw_lab repo containing Z6_2_0170.dec & keys')
    ap.add_argument('--out', type=Path, help='output firmware path')
    ap.add_argument('--compile-only', type=Path, help='compile host loader ELF section to path without Nikon ROM')
    ap.add_argument('--legacy-v1-flashed', action='store_true',
                    help='reproduce exact v1 host firmware (fe19de28...) without 0x1403c scatter-zero patch')
    ap.add_argument('--no-ptp', action='store_true', help='omit 44-byte read-only 0xF032 PTP cave')
    ap.add_argument('--no-nor', action='store_true')
    args = ap.parse_args()

    sdk_dir, host_dir = resolve_src_dirs()
    root = resolve_repo_root(args.repo_root)
    zig = find_zig(root)
    print(f'compiler   {zig}')
    code, syms = compile_host(zig, sdk_dir, host_dir)
    if not 0 < len(code) <= CAVE_MAX:
        raise SystemExit(f'unexpected host size: {len(code)} B')
    init_sym = syms['extension_init_hook'] & ~1
    print(f'host       {len(code)} B at VA 0x{CAVE_VA:08x}, extension_init_hook=0x{init_sym:08x}')

    if args.compile_only:
        args.compile_only.parent.mkdir(parents=True, exist_ok=True)
        args.compile_only.write_bytes(code)
        print(f'compiled   {args.compile_only} ({len(code)} B) sha256={sha(code)}')
        return

    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / 'work' / 'ptpread'))
    import decrypt_firmware as fw  # noqa: E402
    import ptp_edits as PT         # noqa: E402

    stock_dec = root / 'Z6_2_0170.dec'
    stock_mas = root / 'all_modules' / 'Z6_2_0170' / 'eg1850_mas_01700'
    if not stock_dec.is_file() or not stock_mas.is_file():
        raise SystemExit(
            f'stock ROM files not found under {root}; pass --repo-root <d:/z6ii_fw_lab> '
            f'or --compile-only <out.bin> for standalone loader compilation'
        )

    out = args.out or (root / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin')
    mas = bytearray(stock_mas.read_bytes()[:-2])
    if struct.unpack_from('<II', mas, BSS_OFF) != BSS_ORIG:
        raise SystemExit('stock BSS boundary mismatch at 0x140c4')
    if struct.unpack_from('<I', mas, SCATTER_C610_FN_OFF)[0] != SCATTER_COPY_FN:
        raise SystemExit('stock scatter-load handler mismatch at 0x1403c')
    if mas[CAVE_OFF:CAVE_OFF + len(code)] != bytes(len(code)):
        raise SystemExit(f'tail cave 0x{CAVE_OFF:x}..0x{CAVE_OFF+len(code):x} is not all zero')

    hook_bytes = thumb_jump(INIT_HOOK_VA, INIT_HOOK_LEN, init_sym)
    bss_bytes = struct.pack('<II', *BSS_NEW)
    scatter_zero_bytes = struct.pack('<I', SCATTER_ZERO_FN)

    specs = [
        f'eg1850_mas:{INIT_HOOK_VA - BASE:#x}:{hook_bytes.hex()}',
        f'eg1850_mas:{BSS_OFF:#x}:{bss_bytes.hex()}',
    ]
    if not args.legacy_v1_flashed:
        specs.append(f'eg1850_mas:{SCATTER_C610_FN_OFF:#x}:{scatter_zero_bytes.hex()}')
    specs.append(f'eg1850_mas:{CAVE_OFF:#x}:{code.hex()}')
    if not args.no_ptp:
        specs += [f'eg1850_mas:{off:#x}:{new.hex()}' for _n, off, _o, new, _w in PT.EDITS]

    plain = stock_dec.read_bytes()
    if len(plain) != EXPECT_LEN:
        raise SystemExit(f'stock is {len(plain)} B')
    key = fw.load_key(str(root / 'key.json'))
    enc = fw.decrypt(plain, *key)

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix='z62_stock_enc_', suffix='.bin', delete=False) as tf:
        tmp_enc = Path(tf.name)
        tf.write(enc)
    try:
        cmd = [sys.executable, str(root / 'repack_firmware.py'),
               '--key', str(root / 'key.json'), '--sig', str(root / 'k8.json'),
               '--firmware', str(tmp_enc), '--out', str(out), '--force']
        for s in specs:
            cmd += ['--patch-module', s]
        r = subprocess.run(cmd, capture_output=True, text=True)
    finally:
        tmp_enc.unlink(missing_ok=True)
    if r.returncode:
        print(r.stdout[-2000:])
        print(r.stderr[-2000:])
        raise SystemExit(f'repack failed {r.returncode}')
    print('repack     ' + r.stdout.strip().splitlines()[-1])

    raw = out.read_bytes()
    check = fw.decrypt(raw, *key)
    body = check[fw.HDR:]
    k8 = bytes.fromhex(json.load(open(root / 'k8.json', encoding='utf-8'))['K8'])
    if hashlib.sha1(body + k8).digest() != check[:20]:
        raise SystemExit('header digest mismatch')
    mods = fw.validate_firmware(memoryview(body))
    _, off, ln = next(m for m in mods if m[0].startswith('eg1850_mas'))
    pcrc = struct.unpack_from('>H', body, len(body) - fw.TRAILER)[0]
    module = bytes(body[off:off + ln])

    nor_meta = None
    if not args.no_nor and DEFAULT_DUMP.exists():
        img = bytearray(DEFAULT_DUMP.read_bytes())
        if len(img) == NOR_LEN and bytes(img[NOR_OFF:NOR_OFF + 6]) == mas[:6]:
            img[NOR_OFF:NOR_OFF + len(module)] = module
            nor = out.with_name(out.stem + '_nor.bin')
            nor.write_bytes(img)
            nor_meta = {'file': nor.name, 'sha256': sha(bytes(img))}
            print(f'nor        {nor.name} sha256={nor_meta["sha256"]}')

    manifest = {
        'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'variant': ('Z6 II C 1.70 SD-host loader '
                    + ('v1-flashed' if args.legacy_v1_flashed else 'v2')
                    + ' (B:\\Z62APP.BIN)'
                    + ('' if args.no_ptp else ' + read-only PTP 0xF032')),
        'package': out.name,
        'package_size': len(raw),
        'package_sha256': sha(raw),
        'header_digest': check[:20].hex(),
        'package_crc16': f'{pcrc:04x}',
        'host_va': f'0x{CAVE_VA:08x}',
        'host_bytes': len(code),
        'scatter_zero_fix': not args.legacy_v1_flashed,
        'init_hook': {'va': f'0x{INIT_HOOK_VA:08x}', 'len': INIT_HOOK_LEN, 'target': f'0x{init_sym:08x}'},
        'anchor': '0xc18aedb8',
        'symbols': {k: f'0x{v:08x}' for k, v in sorted(syms.items()) if k.startswith('extension_')},
        'nor': nor_meta,
    }
    mp = out.with_suffix('.manifest.json')
    mp.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(f'package    {out} ({len(raw)} B) sha256={manifest["package_sha256"]}')
    print(f'manifest   {mp}')


if __name__ == '__main__':
    main()
