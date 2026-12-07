"""Post-boot state probe for the SD-host image.

Answers two questions the 10x cold-boot gate cannot:
  1. did the AUTOOP init hook actually execute in QEMU (ANCHOR published)?
  2. what does the loader leave behind on the no-file path (state, card slot, tel)?

    C:/Python314/python.exe work/z6ii_precapture/probe_sdhost_state.py [image]
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

ROOT = Path(r'D:\z6ii_fw_lab')
sys.path.insert(0, str(ROOT / 'work' / 'hookpack'))
sys.path.insert(0, str(ROOT / 'z62_webui'))
sys.path.insert(0, str(ROOT))
import qemu_check as qc  # noqa: E402
import console as C  # noqa: E402


def xp(m, addr, words):
    resp = m.qmp.send({'execute': 'human-monitor-command',
                       'arguments': {'command-line': 'xp/%dwx %#x' % (words, addr)}})
    return qc.parse_xp(resp.get('return', '') if isinstance(resp, dict) else '')


def dump(tag, addr, words):
    vals = xp(M, addr, words)
    print('%s @%#x (%d w):' % (tag, addr, words))
    for i in range(0, len(vals), 4):
        print('   +%03x  %s' % (i * 4, ' '.join('%08x' % v for v in vals[i:i + 4])))
    return vals


args = [a for a in sys.argv[1:] if not a.startswith('--')]
card = ROOT / '.local' / 'sdcard.raw'
wait_s = 2.8
for a in sys.argv[1:]:
    if a.startswith('--card='):
        card = Path(a.split('=', 1)[1])
    elif a.startswith('--wait='):
        wait_s = float(a.split('=', 1)[1])
src = Path(args[0]) if args else \
    ROOT / 'dist' / 'precapture' / 'Z6_2_0170_sdhost.bin'
print('image %s\ncard  %s' % (src, card))
master = qc.to_mas(src)
M = C.Machine()
cfg = dict(master=str(master),
           slave=str(ROOT / 'fw_verified' / 'eg1850_sla_01700'),
           controller=str(ROOT / 'fw_verified' / 'ex1850_012000.bi'),
           card=str(card),
           aux=qc.AUX, profile='z62-dual', main_screen=True, logport=True,
           clear_status=True)
ok = M.start(cfg)
if not ok.get('ok'):
    raise SystemExit('start failed: %s' % ok.get('error'))
t0 = time.time()
while time.time() - t0 < 900:
    time.sleep(3)
    g = M.guest_seconds()
    if g is not None and g >= wait_s:
        break
print('guest %.2f s (target %.1f), cores %s' % (g, wait_s, M.cores()))
from boot_one import png_nonblack  # noqa: E402
shot = M.shot()
print('alive %s, px %d' % (M.running(), png_nonblack(shot) if shot else 0))

anchor = dump('ANCHOR (BSS carve)', 0xC18AEDB0, 8)
cave = dump('cave 0x12498300', 0x12498300, 20)
hook = dump('hook 0x10450630', 0x10450630, 12)
tel = dump('telemetry', 0xC5EFFE80, 16)
card = dump('card slot 0xC1811E40', 0xC1811E40, 16)
st = dump('hookpack status', 0xC5EFF000, 8)

a0, a1 = anchor[2], anchor[3]
print('\nANCHOR[0]=%#010x ANCHOR[1]=%#010x complement=%s'
      % (a0, a1, (a0 ^ a1) == 0xFFFFFFFF and a0 != 0))
if 0xC1800000 <= a0 < 0xC6100000:
    st_words = dump('loader state', a0, 12)
    names = {1: 'NO_CARD', 2: 'NO_FILE', 3: 'BAD_SIZE', 4: 'ALLOC_FAILED',
             5: 'READ_FAILED', 6: 'CLOSE_FAILED', 7: 'BAD_HEADER', 8: 'BAD_CRC',
             9: 'BAD_RELOC', 10: 'MODULE_FAILED', 11: 'LOADED'}
    print('loader last_status=%d (%s) last_result=%d image=%#x mem=%d'
          % (st_words[10], names.get(st_words[10], '?'), st_words[11],
             st_words[8], st_words[9]))
print('cave first words %s' % ' '.join('%08x' % v for v in cave[:8]))
print('hook words      %s' % ' '.join('%08x' % v for v in hook[:5]))
print('telemetry magic %#010x' % (tel[0] if tel else 0))
print('card slot bytes %s' % ' '.join('%02x' % b for b in
      [int(w) & 0xFF for w in card[:12]]))

# guest page tables: is the cave page mapped executable?
# The QMP socket has no read timeout (Channel only sets a connect timeout), and
# "info mem" walks the guest tables on the vCPU thread; under -icount that can
# take minutes while the guest is busy booting. Bound it so a slow boot cannot
# wedge the probe after every other answer has already been collected.
try:
    M.qmp.s.settimeout(30)
    out = M.qmp.send({'execute': 'human-monitor-command',
                      'arguments': {'command-line': 'info mem'}})
    txt = out.get('return', '') if isinstance(out, dict) else str(out)
    lines = [l for l in txt.splitlines() if re.search(r'1249[0-9a-f]{4}|1250', l)]
    print('\ninfo mem lines near the cave:')
    for l in lines[:12]:
        print('   ' + l)
    if not lines:
        print('   (no mapping line mentions the cave window)')
except Exception as exc:  # noqa: BLE001
    print('info mem unavailable: %s' % exc)

log = Path(M.log_path).read_text(errors='replace')
M.stop()
hits = re.findall(r'.*(?:exception|abort|unsupported|warning).*', log, re.I)
print('\nlog %s (%d lines), %d suspicious' % (M.log_path, len(log.splitlines()), len(hits)))
for h in hits[:10]:
    print('   ' + h.strip()[:160])
