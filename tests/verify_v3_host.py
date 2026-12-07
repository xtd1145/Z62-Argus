r"""V3 Z62APP.BIN full-machine acceptance gate (SD host + injected card).

Boots `dist/precapture/Z6_2_0170_sdhost.bin` in the full `nikon-z62-dual-lab`
machine with the card that carries `B:\Z62APP.BIN`, waits until the guest clock
passes `--guest-target`, then reads the 64 B telemetry block (`0xC5EFFE80`), the
loader anchor (`0xC18AEDB0`) and the loader state, and asserts the V3 contract:

  * card module bytes == `dist/precapture/Z62APP.BIN` (SHA-256)
  * telemetry magic 'Z6CP', status 0
  * RING_SLOTS 64, V3 tag 3, ring bytes 544 MiB (384 RAW + 160 JPEG)
  * Setup Menu installed (=1), task_result 0, ~magic tail
  * anchor == 0xc2cc0030 | 0x3d33ffcf (the 10 B AUTOOP hook really ran)
  * loader task entry 0x1249840f, stack 0x2000

Unlike `diag_v3_boot.py` (which only samples clocks and PCs), this script makes
a yes/no decision, writes a JSON result next to the deliverable and exits
non-zero when any check fails.

    C:/Python314/python.exe work/z6ii_precapture/verify_v3_host.py
    C:/Python314/python.exe work/z6ii_precapture/verify_v3_host.py --card=.local/sdcard_z62app_v3.raw --guest-target=3.2
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import time
from pathlib import Path

ROOT = Path(r'D:\z6ii_fw_lab')
sys.path.insert(0, str(ROOT / 'work' / 'hookpack'))
sys.path.insert(0, str(ROOT / 'z62_webui'))
sys.path.insert(0, str(ROOT))
import qemu_check as qc  # noqa: E402
import console as C  # noqa: E402

TELEM = 0xC5EFFE80
MAGIC = 0x5043365A           # 'Z6CP'
RING_SLOTS = 64
VERSION_TAG = 3
RING_BYTES = 544 * 1024 * 1024   # 384 MiB RAW + 160 MiB JPEG, 0x22000000
ANCHOR_ADDR = 0xC18AEDB0
ANCHOR_SENTINEL = 0x3D33FFCF
LOADER_ENTRY = 0x1249840F
LOADER_STACK = 0x2000


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def read_card_file(card: Path, name: str) -> bytes:
    """Read one 8.3 file from the lab's FAT32 superfloppy card image."""
    name = name.upper()
    with card.open('rb') as f:
        bpb = f.read(512)
        bps, spc, rsv, nfat = struct.unpack_from('<HBHB', bpb, 11)
        fatsz = struct.unpack_from('<I', bpb, 36)[0]
        root = struct.unpack_from('<I', bpb, 44)[0]
        if bps != 512:
            raise SystemExit(f'unexpected sector size {bps} in {card}')
        data_lba = rsv + nfat * fatsz
        fat_lba = rsv

        def cluster_off(c: int) -> int:
            return (data_lba + (c - 2) * spc) * bps

        def fat_next(c: int) -> int:
            f.seek(fat_lba * bps + c * 4)
            return struct.unpack('<I', f.read(4))[0] & 0x0FFFFFFF

        found = None
        c = root
        while 2 <= c < 0x0FFFFFF8:
            f.seek(cluster_off(c))
            block = f.read(spc * bps)
            for off in range(0, len(block), 32):
                entry = block[off:off + 32]
                if entry[0] == 0:
                    break
                if entry[0] == 0xE5 or entry[11] & 0x18:
                    continue
                base = entry[0:8].decode('ascii', 'ignore').strip()
                ext = entry[8:11].decode('ascii', 'ignore').strip()
                label = (base + ('.' + ext if ext else '')).upper()
                if label == name:
                    found = entry
                    break
            if found:
                break
            c = fat_next(c)
        if not found:
            raise SystemExit(f'{name} not in root directory of {card}')
        size = struct.unpack_from('<I', found, 28)[0]
        first = (struct.unpack_from('<H', found, 20)[0] << 16) | \
                struct.unpack_from('<H', found, 26)[0]
        blob = bytearray()
        c = first
        while 2 <= c < 0x0FFFFFF8 and len(blob) < size:
            f.seek(cluster_off(c))
            blob += f.read(spc * bps)
            c = fat_next(c)
    return bytes(blob[:size])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', type=Path, default=ROOT / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin')
    ap.add_argument('--card', type=Path, default=ROOT / '.local' / 'sdcard_z62app_v3.raw')
    ap.add_argument('--module', type=Path, default=ROOT / 'dist' / 'precapture' / 'Z62APP.BIN')
    ap.add_argument('--guest-target', type=float, default=3.2)
    ap.add_argument('--seconds', type=float, default=900.0, help='wall-clock cap')
    ap.add_argument('--every', type=float, default=10.0)
    ap.add_argument('--out', type=Path,
                    default=ROOT / 'dist' / 'precapture' / 'Z62APP_v3_host_result.json')
    args = ap.parse_args()

    if not args.image.exists():
        raise SystemExit(f'missing host image {args.image}')
    if not args.card.exists():
        raise SystemExit(f'missing card image {args.card} (run sd_inject.py first)')

    checks: list[dict] = []

    def check(name: str, ok: bool, detail='') -> None:
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail})

    started = time.time()
    image_sha = sha256(args.image)
    module_sha = sha256(args.module)
    card_mod = read_card_file(args.card, 'Z62APP.BIN')
    card_sha = hashlib.sha256(card_mod).hexdigest()
    check('card_module_matches_deliverable', card_sha == module_sha,
          f'card={card_sha} deliverable={module_sha}')

    master = qc.to_mas(args.image)
    M = C.Machine()
    cfg = dict(master=str(master), slave=str(ROOT / 'fw_verified' / 'eg1850_sla_01700'),
               controller=str(ROOT / 'fw_verified' / 'ex1850_012000.bi'),
               card=str(args.card), aux=qc.AUX, profile='z62-dual',
               main_screen=True, logport=True, clear_status=True)
    ok = M.start(cfg)
    if not ok.get('ok'):
        M.stop()
        raise SystemExit(f'machine failed to start: {ok!r}')

    guest = None
    reached = False
    try:
        begin = time.monotonic()
        while time.monotonic() - begin < args.seconds:
            time.sleep(args.every)
            try:
                guest = M.guest_seconds()
            except Exception as exc:  # noqa: BLE001
                print(f'guest_seconds failed: {exc!r}', flush=True)
                break
            print(f'[{time.monotonic() - begin:6.1f}s] guest={guest}', flush=True)
            if guest is not None and guest >= args.guest_target:
                reached = True
                break

        words = qc.parse_xp(M.hmp.cmd(f'xp/16wx {TELEM:#x}'))
        anchor = qc.parse_xp(M.hmp.cmd(f'xp/4wx {ANCHOR_ADDR:#x}'))
        loader = []
        if len(anchor) >= 3 and 0xC1800000 <= anchor[2] < 0xC6100000:
            loader = qc.parse_xp(M.hmp.cmd(f'xp/12wx {anchor[2]:#x}'))
    finally:
        try:
            M.stop()
        except Exception:  # noqa: BLE001
            pass

    wall = round(time.time() - started, 1)
    t = (words + [0] * 16)[:16]

    check('guest_reached_target', reached,
          f'guest={guest} target={args.guest_target}')
    check('telemetry_magic', t[0] == MAGIC, f'0x{t[0]:08x}')
    check('status_zero', t[1] == 0, f'0x{t[1]:08x}')
    check('ring_slots_64', (t[2] & 0xFFFF) == RING_SLOTS, f'{(t[2] & 0xFFFF)}')
    check('version_tag_3', (t[2] >> 16) == VERSION_TAG, f'{(t[2] >> 16)}')
    check('ring_bytes_544M', t[3] == RING_BYTES, f'0x{t[3]:08x}')
    check('menu_installed', ((t[5] >> 8) & 0xFF) == 1, f'menu={((t[5] >> 8) & 0xFF)}')
    check('task_result_zero', t[14] == 0, f'0x{t[14]:08x}')
    check('telemetry_inverse', t[15] == ((~MAGIC) & 0xFFFFFFFF), f'0x{t[15]:08x}')
    check('anchor_executed',
          len(anchor) >= 4 and 0xC1800000 <= anchor[2] < 0xC6100000
          and anchor[3] == ANCHOR_SENTINEL,
          ' '.join(f'{w:08x}' for w in anchor))
    check('loader_entry', len(loader) >= 2 and loader[1] == LOADER_ENTRY,
          ' '.join(f'{w:08x}' for w in loader[:4]))
    check('loader_stack', len(loader) >= 4 and loader[3] == LOADER_STACK,
          ' '.join(f'{w:08x}' for w in loader[:4]))

    verdict = 'PASS' if all(c['ok'] for c in checks) else 'FAIL'
    result = {
        'verdict': verdict,
        'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'image': str(args.image), 'image_sha256': image_sha,
        'card': str(args.card), 'module_sha256': module_sha,
        'card_module_sha256': card_sha,
        'guest_target': args.guest_target, 'guest_seconds': guest,
        'wall_seconds': wall,
        'telemetry_addr': hex(TELEM),
        'telemetry': [f'0x{w:08x}' for w in t],
        'parsed': {
            'magic': 'Z6CP' if t[0] == MAGIC else f'0x{t[0]:08x}',
            'status': t[1], 'ring_slots': t[2] & 0xFFFF, 'version': t[2] >> 16,
            'ring_bytes': t[3], 'duration_index': t[4] & 0xFF,
            'boot_source': (t[4] >> 8) & 0xFF,
            'saves_ok': (t[4] >> 16) & 0xFF, 'save_errors': (t[4] >> 24) & 0xFF,
            'start_mode': t[5] & 0xFF, 'menu_installed': (t[5] >> 8) & 0xFF,
            'seq': (t[5] >> 16) & 0xFFFF,
            'enabled_ptr': f'0x{t[6]:08x}', 'ring_count_ptr': f'0x{t[7]:08x}',
            'card_burst_stats_ptr': f'0x{t[12]:08x}',
            'cfg_ptr': f'0x{t[13]:08x}', 'task_result': t[14],
        },
        'anchor': [f'0x{w:08x}' for w in anchor],
        'loader_state': [f'0x{w:08x}' for w in loader],
        'checks': checks,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')

    for c in checks:
        print(f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']}  {c['detail']}")
    print(f'{verdict}: {args.out}  (wall {wall}s, guest {guest}s)')
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
