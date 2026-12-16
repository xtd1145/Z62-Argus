"""Generate / validate B:\\Z62BURST.CFG (side-loaded burst helper fields).

    C:/Python314/python.exe work/z6ii_precapture/make_burst_cfg.py --out dist/precapture/Z62BURST.CFG
    C:/Python314/python.exe work/z6ii_precapture/make_burst_cfg.py --enable \
        --field 0x10,0x0000ffff,0x00000002 --out dist/precapture/Z62BURST.CFG
    C:/Python314/python.exe work/z6ii_precapture/make_burst_cfg.py --check dist/precapture/Z62BURST.CFG

Format (text, UTF-8/ASCII, < 1024 B, first non-comment line must be Z6BR1):

    Z6BR1
    enable=0
    # silent=1          (0=Off, 1=On via 0x104D273B -> prop 0x057A)
    # release=0x8019    (SDK mode via 0x104D4B45: 0x0001=S, 0x8010=CL, 0x0002=CH, 0x8019=H*)
    # field = offset, mask, value   (applied to 0xC1867E38 + offset; offset 4-byte aligned <= 0x7C)

Fail-Closed (Invariant I2): any syntax/range error causes the module to reject
the entire file (cfg_state=2) and perform zero DRAM or setting writes.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HEADER = 'Z6BR1'
MAX_FIELDS = 8
MAX_BYTES = 1023  # B:\Z62BURST.CFG must be strictly < 1024 B
VALID_RELEASES = {0x0000, 0x0001, 0x0002, 0x8010, 0x8011, 0x8019}
WINDOWS_MS = (500, 1000, 1500, 2000, 3000)


def _parse_u32(tok: str) -> int:
    s = tok.strip()
    if not s:
        raise ValueError('empty integer')
    v = int(s, 16) if s.lower().startswith('0x') else int(s, 10)
    if not (0 <= v <= 0xFFFFFFFF):
        raise ValueError(f'out of u32 range: {tok}')
    return v


def parse(text: str) -> tuple[bool, list[str], list[str]]:
    if text.startswith('\ufeff'):
        text = text[1:]
    if len(text.encode('utf-8')) > MAX_BYTES:
        return False, [], [f'CFG exceeds {MAX_BYTES}-byte limit']

    enable = False
    seen_en = False
    seen_hdr = False
    seen_window = False
    fields: list[str] = []
    errors: list[str] = []

    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        if not seen_hdr:
            if line == HEADER:
                seen_hdr = True
            else:
                errors.append(f'first non-comment line must be {HEADER}: {line}')
            continue
        if line.startswith('enable='):
            try:
                v = _parse_u32(line[7:])
                if seen_en or v not in (0, 1):
                    raise ValueError
                enable = v == 1
                seen_en = True
            except ValueError:
                errors.append(f'invalid or repeated enable: {line}')
            continue
        if line.startswith('window_ms='):
            try:
                if seen_window or _parse_u32(line[10:]) not in WINDOWS_MS:
                    raise ValueError
            except ValueError:
                errors.append(f'invalid or repeated window_ms: {line}')
            seen_window = True
            continue
        if line.startswith('silent='):
            try:
                v = _parse_u32(line[7:])
                if v not in (0, 1):
                    raise ValueError('must be 0 or 1')
            except ValueError:
                errors.append(f'bad silent value: {line}')
            continue
        if line.startswith('release='):
            try:
                v = _parse_u32(line[8:])
                if v not in VALID_RELEASES:
                    errors.append(
                        f'unsupported release mode 0x{v:x} '
                        f'(valid: 0, 0x1=S, 0x8010=CL, 0x2=CH, 0x8019=H*, 0x8011=Timer)'
                    )
            except ValueError:
                errors.append(f'bad release value: {line}')
            continue
        if line.startswith('field='):
            parts = line[6:].split(',')
            if len(parts) != 3:
                errors.append(f'bad field syntax (expected 3 comma-separated u32): {line}')
                continue
            try:
                off, mask, val = (_parse_u32(p) for p in parts)
            except ValueError as exc:
                errors.append(f'bad field number ({exc}): {line}')
                continue
            if (off & 3) or off > 0x7C:
                errors.append(f'field offset must be 4-byte aligned and <= 0x7C: {line}')
                continue
            if len(fields) >= MAX_FIELDS:
                errors.append(f'too many fields (max {MAX_FIELDS}): {line}')
                continue
            fields.append(f'field=0x{off:02x},0x{mask:08x},0x{val:08x}')
            continue
        errors.append(f'unknown directive: {line}')

    if not seen_hdr:
        errors.append(f'missing {HEADER} header')
    if seen_window and not enable:
        errors.append('window_ms requires enable=1')
    if (not seen_en or not enable) and fields:
        errors.append('fields present while enable=0 (they stay inert)')
    return (seen_en and enable), fields, errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', type=Path, help='validate an existing file')
    ap.add_argument('--enable', action='store_true', help='allow settings and field writes')
    ap.add_argument('--window-ms', type=int, choices=WINDOWS_MS)
    ap.add_argument('--silent', choices=('0', '1'), help='set silent photography (0=Off, 1=On)')
    ap.add_argument('--release', type=lambda s: int(s, 0),
                    help='SDK release mode via 0x104D4B45 (e.g. 0x8019 for Continuous H*)')
    ap.add_argument('--field', action='append', default=[], metavar='OFFSET,MASK,VALUE')
    ap.add_argument('--out', type=Path, default=Path('dist/precapture/Z62BURST.CFG'))
    args = ap.parse_args()

    if args.check:
        text = args.check.read_text(encoding='utf-8')
        enable, fields, errors = parse(text)
        print(f'{args.check}: enable={int(enable)} fields={len(fields)}')
        for f in fields:
            print(f'  {f}')
        for e in errors:
            print(f'  ERROR {e}')
        return 1 if errors else 0

    if not args.enable and (args.silent is not None or args.release is not None):
        ap.error('--silent and --release require --enable')
    lines = [HEADER, f'enable={1 if args.enable else 0}']
    if args.window_ms is not None:
        lines.append(f'window_ms={args.window_ms}')
    if args.silent is not None:
        lines.append(f'silent={args.silent}')
    if args.release is not None:
        lines.append(f'release=0x{args.release:x}')
    lines.append('# silent=0|1: set silent photography (electronic shutter, prop 0x057A via 0x104D273B)')
    lines.append('# release=0x8019: set release mode via 0x104D4B45 (0x1=S, 0x8010=CL, 0x2=CH, 0x8019=H*)')
    lines.append('# field = offset, mask, value   (applied to SIF Active Mode Block 0xC1867E38 + offset)')
    lines.append('# offset: 4-byte aligned, <= 0x7C (decimal or 0x hex); fail-closed on any syntax error')
    if not args.field:
        lines.append('# example (disabled by default): field=0x10,0x0000ffff,0x0002')
    for f in args.field:
        lines.append('field=' + f)

    text = '\n'.join(lines) + '\n'
    _en, _fields, errors = parse(text)
    if errors:
        raise SystemExit('generated CFG would not parse: ' + '; '.join(errors))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding='utf-8')
    print(f'wrote {args.out} ({len(text)} B, enable={int(args.enable)}, fields={len(args.field)})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
