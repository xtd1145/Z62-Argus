r"""V4 (pre-capture + side-loaded burst helper) full-machine acceptance gate.

Boots `Z6_2_0170_sdhost.bin` with the card carrying `B:\Z62APP.BIN` (V4), waits
for the guest clock, then checks both read-only telemetry blocks:

  0xC5EFFE80  pre-capture  'Z6CP' status=0 slots=64 V3 544 MiB menu=1 task_result=0
  0xC5EFFEC0  burst        'Z6BR' status=0 probe=3 (SIF-common 0x1032C9CC + SIF-table-B 0x1032CC50)

The burst helper is DRAM-only (zero runtime writes to read-only ROM code pages)
and snapshots the verified 32-word SIF Active Mode Parameter Block at 0xC1867E38.

    C:/Python314/python.exe work/z6ii_precapture/verify_v4_host.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(r'D:\z6ii_fw_lab')
sys.path.insert(0, str(HERE / 'work' / 'hookpack'))
sys.path.insert(0, str(HERE / 'z62_webui'))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'work' / 'z6ii_precapture'))
import qemu_check as qc  # noqa: E402
import console as C  # noqa: E402
from verify_v3_host import read_card_file, sha256  # noqa: E402

PRECAP_TELEM = 0xC5EFFE80
PRECAP_MAGIC = 0x5043365A
BURST_TELEM = 0xC5EFFEC0
BURST_MAGIC = 0x5242365A
RING_SLOTS = 64
RING_BYTES = 544 * 1024 * 1024
ANCHOR_ADDR = 0xC18AEDB0
ANCHOR_SENTINEL = 0x3D33FFCF
LOADER_ENTRY = 0x1249840F
LOADER_STACK = 0x2000


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', type=Path, default=HERE / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin')
    ap.add_argument('--card', type=Path, default=HERE / '.local' / 'sdcard_z62app_v4.raw')
    ap.add_argument('--module', type=Path, default=HERE / 'dist' / 'precapture' / 'Z62APP.BIN')
    ap.add_argument('--guest-target', type=float, default=3.2)
    ap.add_argument('--seconds', type=float, default=900.0)
    ap.add_argument('--every', type=float, default=10.0)
    ap.add_argument('--out', type=Path,
                    default=HERE / 'dist' / 'precapture' / 'Z62APP_v4_host_result.json')
    args = ap.parse_args()

    if not args.image.exists():
        raise SystemExit(f'missing host image {args.image}')
    if not args.card.exists():
        raise SystemExit(f'missing card image {args.card} (run sd_inject.py first)')

    checks: list[dict] = []

    def check(name, ok, detail=''):
        checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)})

    started = time.time()
    image_sha = sha256(args.image)
    module_sha = sha256(args.module)
    card_mod = read_card_file(args.card, 'Z62APP.BIN')
    card_sha = hashlib.sha256(card_mod).hexdigest()
    check('card_module_matches_deliverable', card_sha == module_sha,
          f'card={card_sha} deliverable={module_sha}')

    master = qc.to_mas(args.image)
    M = C.Machine()
    cfg = dict(master=str(master), slave=str(HERE / 'fw_verified' / 'eg1850_sla_01700'),
               controller=str(HERE / 'fw_verified' / 'ex1850_012000.bi'),
               card=str(args.card), aux=qc.AUX, profile='z62-dual',
               main_screen=True, logport=True, clear_status=True)
    start = M.start(cfg)
    if not start.get('ok'):
        M.stop()
        raise SystemExit(f'machine failed to start: {start!r}')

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

        pre = qc.parse_xp(M.hmp.cmd(f'xp/16wx {PRECAP_TELEM:#x}'))
        burst = qc.parse_xp(M.hmp.cmd(f'xp/16wx {BURST_TELEM:#x}'))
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
    p = (pre + [0] * 16)[:16]
    b = (burst + [0] * 16)[:16]

    check('guest_reached_target', reached, f'guest={guest} target={args.guest_target}')
    check('precap_magic', p[0] == PRECAP_MAGIC, f'0x{p[0]:08x}')
    check('precap_status_zero', p[1] == 0, f'0x{p[1]:08x}')
    check('precap_ring_slots_64', (p[2] & 0xFFFF) == RING_SLOTS, f'{p[2] & 0xFFFF}')
    check('precap_ring_bytes_544M', p[3] == RING_BYTES, f'0x{p[3]:08x}')
    check('precap_menu_installed', ((p[5] >> 8) & 0xFF) == 1, f'menu={(p[5] >> 8) & 0xFF}')
    check('precap_task_result_zero', p[14] == 0, f'0x{p[14]:08x}')
    check('precap_telemetry_inverse', p[15] == (~PRECAP_MAGIC) & 0xFFFFFFFF, f'0x{p[15]:08x}')
    check('burst_magic', b[0] == BURST_MAGIC, f'0x{b[0]:08x}')
    check('burst_status_zero', b[1] == 0, f'0x{b[1]:08x}')
    check('burst_probe', b[2] == 3, f'probe={b[2]}')
    check('burst_polled', b[3] >= 1, f'seq={b[3]}')
    check('burst_telemetry_inverse', b[15] == (~BURST_MAGIC) & 0xFFFFFFFF, f'0x{b[15]:08x}')
    check('anchor_executed',
          len(anchor) >= 4 and 0xC1800000 <= anchor[2] < 0xC6100000
          and anchor[3] == ANCHOR_SENTINEL, ' '.join(f'{w:08x}' for w in anchor))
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
        'guest_target': args.guest_target, 'guest_seconds': guest, 'wall_seconds': wall,
        'precap_telemetry': [f'0x{w:08x}' for w in p],
        'burst_telemetry': [f'0x{w:08x}' for w in b],
        'burst_parsed': {
            'magic': 'Z6BR' if b[0] == BURST_MAGIC else f'0x{b[0]:08x}',
            'status': b[1], 'probe': b[2], 'seq': b[3], 'hits': b[4],
            'cfg_state': b[5], 'fields': b[6] & 0xFFFF, 'errors': b[6] >> 16,
            'snap0': f'0x{b[8]:08x}', 'snap1': f'0x{b[9]:08x}', 'snap2': f'0x{b[10]:08x}',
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
