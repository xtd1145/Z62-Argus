"""Build and K8-sign the Nikon Z 6II C 1.70 SD-host firmware container (B:\\Z62APP.BIN loader).

Places the <8 KiB loader inside eg1850_mas_01700's verified empty tail cave (f=0x2478300,
VA 0x12498300), keeping the exact stock 49,002,888-byte container and NOR layout.

Works both in-repo (`work/z6ii_precapture/build_z6ii_host.py`) and inside an extracted
sideload pack (`tools/build_z6ii_host.py --repo-root <repo-root> ...`).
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
BSS_NEW  = (0xC18AEDB4, 0x1298A9C)
JPEG_PRE_VA = 0x102C3D36
JPEG_PRE_LEN = 14
SCATTER_C610_FN_OFF = 0x1403C
SCATTER_COPY_FN = 0x1002006C
SCATTER_ZERO_FN = 0x10020088

NOR_ASSET_VA = 0x12600000
NOR_ASSET_OFF = NOR_ASSET_VA - BASE  # 0x25E0000
NOR_ASSET_MAGIC = 0x4132365A         # 'Z62A'
NOR_ASSET_HDR_BYTES = 64
NOR_ASSET_MAX_BYTES = 0x003C0000 - NOR_ASSET_HDR_BYTES  # 3.75 MiB (stops at 0x129C0000)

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
    try:
        import ziglang  # type: ignore
        zp = Path(ziglang.__file__).resolve().parent / 'zig.exe'
        if zp.is_file():
            return str(zp)
    except ImportError:
        pass
    raise SystemExit('zig not found in ZIG env, tools/zig, PATH, WinGet packages, or ziglang pip package')


def thumb_jump(site: int, length: int, target: int) -> bytes:
    padding = (-site) % 4
    code = struct.pack('<HH', 0xF8DF, 0xF000 | (4 if padding else 0))
    code += b'\x00\xbf' * (padding // 2) + struct.pack('<I', target | 1)
    if len(code) > length or (length - len(code)) % 2:
        raise ValueError('Hook does not fit instruction window')
    return code + b'\x00\xbf' * ((length - len(code)) // 2)


def assemble_jpeg_gate_jump(zig: str, gate_va: int) -> bytes:
    """Assemble exact 14-byte Thumb-2 trampoline: movw/movt r12, orr.w r12,#1, bx r12."""
    src = (
        '.syntax unified\n.thumb\n.text\n'
        f'movw r12, #:lower16:0x{gate_va:08x}\n'
        f'movt r12, #:upper16:0x{gate_va:08x}\n'
        'orr.w r12, r12, #1\n'
        'bx r12\n'
    )
    with tempfile.TemporaryDirectory(prefix='z62-jgate-') as tmp:
        td = Path(tmp)
        s_f, o_f, b_f = td / 'j.S', td / 'j.o', td / 'j.bin'
        s_f.write_text(src, encoding='ascii')
        subprocess.run([zig, 'cc', '-target', 'thumb-freestanding-eabi', '-mcpu=cortex_a9',
                        '-mthumb', '-c', str(s_f), '-o', str(o_f)], check=True)
        subprocess.run([zig, 'objcopy', '-O', 'binary', str(o_f), str(b_f)], check=True)
        out = b_f.read_bytes()
    if len(out) != JPEG_PRE_LEN:
        raise ValueError(f'Expected 14 B JPEG gate jump, got {len(out)} B')
    return out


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
        if nm in ('.data', '.bss') and s[5] != 0:
            raise ValueError(f'Host ELF must have zero {nm} (NOR cave is read-only!), found {s[5]} B')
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
        entry_o, host_o, push_o, elf = td / 'entry.o', td / 'host.o', td / 'push.o', td / 'host.elf'
        common = [zig, 'cc', '-target', 'thumb-freestanding-eabi', '-mcpu=cortex_a9',
                  '-mthumb', '-mfloat-abi=soft', '-Os', '-ffreestanding', '-fno-builtin',
                  '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                  '-fno-stack-protector', '-I', str(sdk_dir)]
        subprocess.run(common + ['-c', str(host_dir / 'entry.S'), '-o', str(entry_o)], check=True)
        subprocess.run(common + ['-Wall', '-Wextra', '-Werror',
                                 '-c', str(host_dir / 'host.c'), '-o', str(host_o)], check=True)
        objs = [str(entry_o), str(host_o)]
        if (host_dir / 'push.c').is_file():
            subprocess.run(common + ['-Wall', '-Wextra', '-Werror',
                                     '-c', str(host_dir / 'push.c'), '-o', str(push_o)], check=True)
            objs.append(str(push_o))
        subprocess.run([zig, 'ld.lld', '-T', str(host_dir / 'host.ld'),
                        '--no-undefined', *objs, '-o', str(elf)], check=True)
        return parse_elf_symbols_and_section(elf.read_bytes(), '.extension')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo-root', type=Path, help='path to z6ii_fw_lab repo containing Z6_2_0170.dec & keys')
    ap.add_argument('--out', type=Path, help='output firmware path')
    ap.add_argument('--compile-only', type=Path, help='compile host loader ELF section to path without Nikon ROM')
    ap.add_argument('--legacy-v1-flashed', action='store_true',
                    help='reproduce exact v1 host firmware (fe19de28...) without 0x1403c scatter-zero patch')
    ap.add_argument('--no-ptp', action='store_true', help='omit 44-byte read-only 0xF032 PTP cave')
    ap.add_argument('--no-push', action='store_true', help='omit 0x100C/0x100D PTP remote-push table hooks')
    ap.add_argument('--no-nor', action='store_true', help='compatibility flag; raw NOR export disabled')
    ap.add_argument('--nor-asset', type=Path,
                    help='optional read-only blob to embed at NOR 0x12600000 (Z62A slot, up to 3.75 MiB)')
    ap.add_argument('--nor-asset-flags', type=lambda s: int(s, 0), default=0,
                    help='optional 32-bit user flags stored in Z62A header (default 0)')
    args = ap.parse_args()

    sdk_dir, host_dir = resolve_src_dirs()
    if args.legacy_v1_flashed:
        if args.no_ptp or args.nor_asset:
            ap.error('exact v1 reproduction does not accept --no-ptp or --nor-asset')
        legacy = HERE.parent / 'legacy_v1' / 'src'
        sdk_dir, host_dir = legacy / 'sdk', legacy / 'host'
    if args.nor_asset_flags & 3:
        ap.error('v2.2 reserves legacy module flags 1 and 2. NOR is data only.')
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
    import decrypt_firmware as fw
    import repack_firmware as rp
    key_file = Path(os.environ.get('Z62_KEY_JSON', root / 'key.json'))
    sig_file = Path(os.environ.get('Z62_SIG_FILE', root / 'k8.json'))
    key = fw.load_key(str(key_file))
    k8 = (bytes.fromhex(sig_file.read_text('ascii').strip()) if sig_file.suffix.lower() == '.txt'
          else rp.load_sig(str(sig_file)))
    stock_path = os.environ.get('Z62_STOCK_BIN')
    plain = (fw.decrypt(Path(stock_path).read_bytes(), *key) if stock_path
             else (root / 'Z6_2_0170.dec').read_bytes())
    if len(plain) != EXPECT_LEN or len(k8) != 8 or rp.sign(plain[fw.HDR:], k8) != plain[:20]:
        raise SystemExit('stock signature or size mismatch')
    stock_body = bytearray(plain[fw.HDR:])
    stock_mods = fw.validate_firmware(memoryview(stock_body))
    _, start, length = next(m for m in stock_mods if m[0] == 'eg1850_mas_01700')
    original = stock_body[start:start+length]
    if sha(original) != 'bb83613121f843d65101da936d942acdc513d86dbd3abc26259d0d870d03f5d4':
        raise SystemExit('unexpected stock master module')
    mas = original[:-2]
    out = args.out or (root / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin')
    if stock_path and out.resolve() == Path(stock_path).resolve():
        raise SystemExit('refusing to overwrite stock firmware')
    if struct.unpack_from('<II', mas, BSS_OFF) != BSS_ORIG:
        raise SystemExit('stock BSS boundary mismatch at 0x140c4')
    if struct.unpack_from('<I', mas, SCATTER_C610_FN_OFF)[0] != SCATTER_COPY_FN:
        raise SystemExit('stock scatter-load handler mismatch at 0x1403c')
    if mas[CAVE_OFF:CAVE_OFF + len(code)] != bytes(len(code)):
        raise SystemExit(f'tail cave 0x{CAVE_OFF:x}..0x{CAVE_OFF+len(code):x} is not all zero')

    hook_bytes = thumb_jump(INIT_HOOK_VA, INIT_HOOK_LEN, init_sym)
    bss = (0xC18AEDB8, 0x1298A98) if args.legacy_v1_flashed else BSS_NEW
    bss_bytes = struct.pack('<II', *bss)
    scatter_zero_bytes = struct.pack('<I', SCATTER_ZERO_FN)

    specs = [
        f'eg1850_mas:{INIT_HOOK_VA - BASE:#x}:{hook_bytes.hex()}',
        f'eg1850_mas:{BSS_OFF:#x}:{bss_bytes.hex()}',
    ]
    if not args.legacy_v1_flashed:
        specs.append(f'eg1850_mas:{SCATTER_C610_FN_OFF:#x}:{scatter_zero_bytes.hex()}')
    specs.append(f'eg1850_mas:{CAVE_OFF:#x}:{code.hex()}')
    if not args.legacy_v1_flashed and not args.no_push and 'push_info' in syms and 'push_send' in syms:
        pi = syms['push_info'] | 1
        ps = syms['push_send'] | 1
        specs.append(f'eg1850_mas:0x19708e4:{struct.pack("<I", pi).hex()}')
        specs.append(f'eg1850_mas:0x19708ec:{struct.pack("<I", ps).hex()}')
    if not args.legacy_v1_flashed and 'z62_jpeg_pre_gate' in syms:
        jgate_va = syms['z62_jpeg_pre_gate'] & ~1
        jgate_bytes = assemble_jpeg_gate_jump(zig, jgate_va)
        specs.append(f'eg1850_mas:{JPEG_PRE_VA - BASE:#x}:{jgate_bytes.hex()}')
    if not args.no_ptp:
        # Existing read-only telemetry and version label shared with the v1 baseline.
        specs.extend(['eg1850_mas:0x4a96ac:67f0a8b300bf',
                      'eg1850_mas:0x910e00:58b94ff23201894507d04ff20101894503d04af2040498f753b498f765b4',
                      'eg1850_mas:0x11f878e:48004b0052003100'])
    for spec in specs:
        rp.apply_patch(stock_body, stock_mods, spec)
    digest = rp.reseal(stock_body, stock_mods, k8)
    expected = digest + plain[20:fw.HDR] + bytes(stock_body)
    raw = fw.decrypt(expected, *key)
    check = fw.decrypt(raw, *key)
    if check != expected:
        raise SystemExit('firmware round trip failed')
    body = check[fw.HDR:]
    if args.legacy_v1_flashed and sha(raw) != 'fe19de28f2b0ad3e402bc0c0e6a7d483e15a77ce1e199eab5425c8c74f1c5cf0':
        raise SystemExit('legacy reproduction differs from the known v1 firmware')

    if args.nor_asset:
        import binascii
        payload = args.nor_asset.read_bytes()
        if not 0 < len(payload) <= NOR_ASSET_MAX_BYTES:
            raise SystemExit(f'--nor-asset size {len(payload)} out of range 1..{NOR_ASSET_MAX_BYTES}')
        pcrc32 = binascii.crc32(payload) & 0xFFFFFFFF
        hdr_prefix = struct.pack('<IIIII', NOR_ASSET_MAGIC, 1, len(payload),
                                 args.nor_asset_flags & 0xFFFFFFFF, pcrc32)
        hcrc32 = binascii.crc32(hdr_prefix) & 0xFFFFFFFF
        z62a_blob = hdr_prefix + struct.pack('<I', hcrc32) + bytes(NOR_ASSET_HDR_BYTES - 24) + payload

        mods = fw.validate_firmware(memoryview(body))
        # Rebuild body with eg1850_mas extended with 0xFF padding up to 0x12600000 + z62a_blob
        mod_bytes = []
        for nm, moff, mlen in mods:
            mb = bytearray(body[moff:moff + mlen])
            if nm.startswith('eg1850_mas'):
                mas_body = mb[:-2]
                if len(mas_body) > NOR_ASSET_OFF:
                    raise SystemExit(f'eg1850_mas ({len(mas_body):#x}) overlaps NOR_ASSET_OFF ({NOR_ASSET_OFF:#x})')
                ext = bytearray(mas_body) + b'\xff' * (NOR_ASSET_OFF - len(mas_body)) + z62a_blob
                mcrc = binascii.crc_hqx(ext, 0)
                mb = ext + struct.pack('>H', mcrc)
            mod_bytes.append((nm, bytes(mb)))

        new_body = bytearray(struct.pack('>4I', len(mod_bytes), mods[0][1], 0, 0))
        cur_off = mods[0][1]
        for nm, mb in mod_bytes:
            nm_b = nm.encode('ascii').ljust(16, b'\x00')[:16]
            new_body += struct.pack('>16s4I', nm_b, cur_off, len(mb), 0, 0)
            cur_off += len(mb)
        if len(new_body) != mods[0][1]:
            raise SystemExit('container directory size mismatch')
        for _nm, mb in mod_bytes:
            new_body += mb
        bcrc = binascii.crc_hqx(new_body, 0)
        new_body += struct.pack('>H', bcrc) + bytes(fw.TRAILER - 2)
        new_digest = hashlib.sha1(bytes(new_body) + k8).digest()
        new_dec = new_digest + check[20:fw.HDR] + bytes(new_body)
        raw = fw.decrypt(new_dec, *key)
        check = fw.decrypt(raw, *key)
        body = check[fw.HDR:]
        print(f'nor_asset  {args.nor_asset} ({len(payload)} B) at 0x{NOR_ASSET_VA:08x}, crc32=0x{pcrc32:08x}')

    mods = fw.validate_firmware(memoryview(body))
    _, off, ln = next(m for m in mods if m[0].startswith('eg1850_mas'))
    pcrc = struct.unpack_from('>H', body, len(body) - fw.TRAILER)[0]
    module = bytes(body[off:off + ln])

    if rp.sign(body, k8) != check[:20] or module[CAVE_OFF:CAVE_OFF+len(code)] != code:
        raise SystemExit('final host authentication or loader comparison failed')
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as tmp:
        tmp.write(raw)
        temp_out = Path(tmp.name)
    temp_out.replace(out)

    nor_meta = None
    manifest = {
        'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'variant': 'v1-flashed' if args.legacy_v1_flashed else 'Argus v2.2 dual-slot card-only module loader',
        'loader_sha256': sha(code),
        'mas_sha256': sha(module),
        'bss_new': [hex(x) for x in bss],
        'push': {'info_hook': hex(pi), 'send_hook': hex(ps)} if not args.legacy_v1_flashed and not args.no_push else None,
        'jpeg_pre_channel': {'gate_va': hex(jgate_va), 'hook_va': hex(JPEG_PRE_VA), 'hook_len': JPEG_PRE_LEN} if not args.legacy_v1_flashed else None,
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
