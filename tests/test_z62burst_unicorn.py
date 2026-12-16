r"""Side-loaded burst helper regression (Unicorn, real eg1850_mas_01700 ROM).

Verifies V4 burst side-load helper against REAL eg1850_mas_01700 ROM code:
  T_B1  install read-only probes real SIF-common (0x1032C9CC) & SIF-table-B (0x1032CC50) -> status=0, probe=3
  T_B2  worker idle poll snapshots verified SIF Active Mode Block (0xC1867E38, 32 words) & increments seq
  T_B3  CFG field= rule (both 0x hex and decimal, plus UTF-8 BOM) masks & writes 0xC1867E38+off when idle
  T_B4  ROM entry mismatch -> status=1, zero code/DRAM writes, pre-capture unaffected
  T_B5  Fail-Closed (Invariant I2): malformed/out-of-bounds CFG -> cfg_state=2, errors>0, ZERO DRAM/setting writes
  T_B6  silent=1 & silent=0 execute REAL ROM 0x104D273B (& readback 0x1063F9E9(0x057A))
  T_B7  release=0x8019 (H*) & invalid release=0x9999 execute REAL ROM 0x104D4B45 + 0x104D4A2F (props 0x0209/0x020A)
  T_B8  active capture busy gate skips background burst poll/writes while in_flight=1
  T_B9  Z6BP sideload burst profiler (t[7] -> struct z62_burst_prof): tracks 64-bit CAPSEQ
        0xC23D8DB8 shot timestamps (14 fps / 12 fps min/max/span), >2s run reset, & CAPSEQ/SDK flags
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_z62app_unicorn as base  # noqa: E402


def _resolve_paths() -> tuple[Path, Path]:
    env_r = os.environ.get('Z62_REPO_ROOT')
    roots = ([Path(env_r).resolve()] if env_r else []) + [HERE.parent, HERE.parents[1], *HERE.parents]
    mod = None
    mas = None
    for cand in (HERE.parent / 'artifacts' / 'Z62APP.BIN',
                 HERE.parents[1] / 'dist' / 'precapture' / 'Z62APP.BIN'):
        if cand.is_file():
            mod = cand
            break
    for r in roots:
        m = r / 'all_modules' / 'Z6_2_0170' / 'eg1850_mas_01700'
        if m.is_file():
            mas = m
            if mod is None and (r / 'dist' / 'precapture' / 'Z62APP.BIN').is_file():
                mod = r / 'dist' / 'precapture' / 'Z62APP.BIN'
            break
    if mod is None or mas is None:
        raise SystemExit('cannot locate Z62APP.BIN or eg1850_mas_01700 (set Z62_REPO_ROOT if running outside repo)')
    return mod, mas


MOD, MAS = _resolve_paths()
TELEM = 0xC5EFFEC0
MAGIC = 0x5242365A
ENTRY_A = 0x1032C9CC
ENTRY_B = 0x1032CC50
SIF_GLOBAL = 0xC1867E38
CFG_PATH = 'B:\\Z62BURST.CFG'


def install_real_rom_prop_backend(h, silent=0, prop_209=0, prop_20a=0, prop_008=0):
    """Hook ONLY the low-level RTOS property store so REAL ROM functions
    0x1063F9E9, 0x104D273B, 0x104D4A2F, and 0x104D4B45 execute natively!"""
    props = {
        0x057A: silent,
        0x0209: prop_209,
        0x020A: prop_20a,
        0x0008: prop_008,
        0x1B15: 0,
    }
    # Remove high-level stubs from Z62Harness so real ROM executes at 0x1063f9e8 & 0x104d4a2e
    h._stubs.pop(0x1063F9E8, None)
    h._stubs.pop(0x104D4A2E, None)

    def _prop_valid():
        h._ret(1)

    def _prop_get():
        pid = h.mu.reg_read(base.UC_ARM_REG_R0)
        h._ret(props.get(pid, 0))

    def _prop_set_one():
        pid = h.mu.reg_read(base.UC_ARM_REG_R0)
        val = h.mu.reg_read(base.UC_ARM_REG_R1)
        props[pid] = val
        h._ret(1)

    def _prop_set_multi():
        ids_ptr = h.mu.reg_read(base.UC_ARM_REG_R0)
        vals_ptr = h.mu.reg_read(base.UC_ARM_REG_R1)
        cnt = h.mu.reg_read(base.UC_ARM_REG_R2)
        for idx in range(cnt):
            pid = struct.unpack('<I', h.mu.mem_read(ids_ptr + 4 * idx, 4))[0]
            val = struct.unpack('<I', h.mu.mem_read(vals_ptr + 4 * idx, 4))[0]
            props[pid] = val
        h._ret(1)

    leaf_stubs = {
        0x103F7B98: _prop_valid,
        0x10100490: _prop_get,
        0x103F7C98: _prop_set_one,
        0x103F7D9A: _prop_set_multi,
        0x10508408: lambda: h._ret(0),
        0x10506B64: lambda: h._ret(0),
        0x10506B68: lambda: h._ret(0),
    }
    h._stubs.update(leaf_stubs)

    def _leaf_dispatch(_uc, addr, _sz, _u):
        fn = h._stubs.get(addr)
        if fn:
            fn()

    for addr in leaf_stubs:
        h.mu.hook_add(base.UC_HOOK_CODE, _leaf_dispatch, begin=addr, end=addr + 2)
    return props


def new_harness(vfs=None, silent=0, prop_209=0, prop_20a=0):
    img, bss, entry, rel = base.parse_z62m(MOD.read_bytes())
    h = base.Z62Harness(MAS.read_bytes(), img, bss, entry, rel, vfs=vfs)
    h.props = install_real_rom_prop_backend(h, silent=silent, prop_209=prop_209, prop_20a=prop_20a)
    return h


def telem(h):
    w = list(struct.unpack('<16I', h.mu.mem_read(TELEM, 64)))
    return dict(
        magic=w[0], status=w[1], probe=w[2], seq=w[3], hits=w[4],
        cfg=w[5], nfields=w[6] & 0xFFFF, errors=w[6] >> 16,
        prof_ptr=w[7],
        snap4=w[8:12],
        silent_before=w[12] & 0xFF,
        silent_after=(w[12] >> 8) & 0xFF,
        silent_cfg=(w[12] >> 16) & 0xFF,
        set_err=(w[12] >> 24) & 0xFF,
        rel_before=w[13],
        rel_after=w[14],
        inv=w[15],
    )


def read_prof(h):
    t = telem(h)
    pw = list(struct.unpack('<16I', h.mu.mem_read(t['prof_ptr'], 64)))
    return dict(
        magic=pw[0], cntvct_hz=pw[1], samples=pw[2], intervals=pw[3],
        last_dt_us=pw[4], min_dt_us=pw[5], max_dt_us=pw[6], run_span_us=pw[7],
        run_shots=pw[8], start_us_lo=pw[9], target_us_lo=pw[10],
        capseq_flags=pw[11], capseq_pacer=pw[12], sdk_counts=pw[13],
        precap_counts=pw[14], inv=pw[15],
    )


def t_b1():
    h = new_harness()
    h.boot()
    h.step_worker(1)
    t = telem(h)
    ok = (t['magic'] == MAGIC and t['status'] == 0 and t['probe'] == 3
          and t['seq'] >= 1 and t['inv'] == (~MAGIC & 0xFFFFFFFF))
    print(f'{"PASS" if ok else "FAIL"}  T_B1 magic={t["magic"]:#x} status={t["status"]} '
          f'probe={t["probe"]} seq={t["seq"]}')
    return ok


def t_b2():
    h = new_harness()
    h.mu.mem_write(SIF_GLOBAL, struct.pack('<4I', 0xA1A2A3A4, 0xB1B2B3B4, 0xC1C2C3C4, 0xD1D2D3D4))
    h.boot()
    h.step_worker(3)
    t = telem(h)
    ok = (t['magic'] == MAGIC and t['seq'] >= 3
          and t['snap4'] == [0xA1A2A3A4, 0xB1B2B3B4, 0xC1C2C3C4, 0xD1D2D3D4])
    print(f'{"PASS" if ok else "FAIL"}  T_B2 seq={t["seq"]} snap0={t["snap4"][0]:#x}')
    return ok


def t_b3():
    # Include UTF-8 BOM and both hex + decimal field directives up to 0x7C boundary
    cfg = b'\xef\xbb\xbfZ6BR1 # header\nenable=1\nfield=0x10,0xffffffff,0x12345678\nfield=124,255,42\n'
    h = new_harness({CFG_PATH: cfg})
    h.boot()
    h.step_worker(2)
    t = telem(h)
    val10 = struct.unpack('<I', h.mu.mem_read(SIF_GLOBAL + 0x10, 4))[0]
    val7c = struct.unpack('<I', h.mu.mem_read(SIF_GLOBAL + 0x7C, 4))[0]
    ok = (t['magic'] == MAGIC and t['cfg'] == 1 and t['nfields'] == 2 and t['errors'] == 0
          and val10 == 0x12345678 and (val7c & 0xFF) == 42 and t['hits'] >= 2)
    print(f'{"PASS" if ok else "FAIL"}  T_B3 cfg={t["cfg"]} fields={t["nfields"]} '
          f'val10={val10:#x} val7c={val7c:#x} hits={t["hits"]}')
    return ok


def t_b4():
    cfg = b'Z6BR1\nenable=1\nfield=0x10,0xffffffff,0xdeadbeef\n'
    h = new_harness({CFG_PATH: cfg})
    h.mu.mem_write(SIF_GLOBAL + 0x10, struct.pack('<I', 0x55AA55AA))
    h.mu.mem_write(ENTRY_A, struct.pack('<II', 0x11111111, 0x22222222))
    h.boot()
    h.step_worker(2)
    t = telem(h)
    after_rom = bytes(h.mu.mem_read(ENTRY_A, 8))
    after_dram = struct.unpack('<I', h.mu.mem_read(SIF_GLOBAL + 0x10, 4))[0]
    ok = (t['status'] == 1 and (t['probe'] & 1) == 0 and t['hits'] == 0
          and after_rom == struct.pack('<II', 0x11111111, 0x22222222)
          and after_dram == 0x55AA55AA)
    print(f'{"PASS" if ok else "FAIL"}  T_B4 status={t["status"]} probe={t["probe"]} '
          f'dram={after_dram:#x}')
    return ok


def t_b5():
    # Fail-Closed (Invariant I2): malformed line + misaligned offset MUST reject entire file (0 writes!)
    cfg = b'Z6BR1\nenable=1\nsilent=1\nbogus\nfield=0x10,0xffff,0xabcd\nfield=0x11,1,1\n'
    h = new_harness({CFG_PATH: cfg}, silent=0)
    h.mu.mem_write(SIF_GLOBAL + 0x10, struct.pack('<I', 0x00001111))
    h.boot()
    h.step_worker(2)
    t = telem(h)
    val = struct.unpack('<I', h.mu.mem_read(SIF_GLOBAL + 0x10, 4))[0]
    ok = (t['cfg'] == 2 and t['nfields'] == 0 and t['errors'] == 2
          and t['hits'] == 0 and val == 0x00001111 and h.props[0x057A] == 0)
    print(f'{"PASS" if ok else "FAIL"}  T_B5 fail-closed cfg={t["cfg"]} errors={t["errors"]} '
          f'hits={t["hits"]} val={val:#x} silent={h.props[0x057A]}')
    return ok


def check_burst_enable():
    for flags, state in ((b'', 1), (b'enable=0\n', 1),
                         (b'enable=0\nenable=1\n', 2), (b'enable=1\nenable=1\n', 2)):
        cfg = b'Z6BR1\n' + flags + b'silent=1\nrelease=0x8019\n'
        h = new_harness({CFG_PATH: cfg})
        assert h.boot() == 0
        before = h.props.copy()
        h.step_worker(2)
        t = telem(h)
        assert t['cfg'] == state and t['hits'] == 0, (flags, t)
        assert h.props == before, (flags, before, h.props)
        assert not h.faults
    print('PASS  missing, disabled or repeated enable leaves camera settings unchanged')


def t_b6():
    # Test BOTH silent=1 (0 -> 1) and silent=0 (1 -> 0) via REAL ROM 0x104D273B!
    h1 = new_harness({CFG_PATH: b'Z6BR1\nenable=1\nsilent=1\n'}, silent=0)
    h1.boot()
    h1.step_worker(1)
    t1 = telem(h1)

    h0 = new_harness({CFG_PATH: b'Z6BR1\nenable=1\nsilent=0\n'}, silent=1)
    h0.boot()
    h0.step_worker(1)
    t0 = telem(h0)

    ok = (t1['silent_before'] == 0 and t1['silent_after'] == 1 and t1['set_err'] == 0 and h1.props[0x057A] == 1
          and t0['silent_before'] == 1 and t0['silent_after'] == 0 and t0['set_err'] == 0 and h0.props[0x057A] == 0)
    print(f'{"PASS" if ok else "FAIL"}  T_B6 silent=1({t1["silent_before"]}->{t1["silent_after"]}) '
          f'silent=0({t0["silent_before"]}->{t0["silent_after"]})')
    return ok


def t_b7():
    # Test REAL ROM 0x104D4B45 + 0x104D4A2F: Single (0x0001) -> Continuous H* (0x8019 => 0x0209=1, 0x020A=2)
    # AND verify property 0x057B is NEVER touched!
    h = new_harness({CFG_PATH: b'Z6BR1\nenable=1\nrelease=0x8019\n'}, silent=1, prop_209=0, prop_20a=0)
    h.boot()
    h.step_worker(1)
    t = telem(h)

    # Also test invalid release code 0x9999 -> ROM returns 0x201C -> set_err bit 1 set!
    h_bad = new_harness({CFG_PATH: b'Z6BR1\nenable=1\nrelease=0x9999\n'}, silent=1, prop_209=0, prop_20a=0)
    h_bad.boot()
    h_bad.step_worker(1)
    tb = telem(h_bad)

    ok = (t['rel_before'] == 0x0001 and t['rel_after'] == 0x8019 and t['set_err'] == 0
          and h.props[0x0209] == 1 and h.props[0x020A] == 2 and (0x057B not in h.props)
          and tb['rel_before'] == 0x0001 and tb['rel_after'] == 0x0001 and (tb['set_err'] & 2) == 2)
    print(f'{"PASS" if ok else "FAIL"}  T_B7 release 0x{t["rel_before"]:04x}->0x{t["rel_after"]:04x} '
          f'(0x209={h.props[0x0209]}, 0x20a={h.props[0x020A]}) bad_err={tb["set_err"]}')
    return ok


def t_b8():
    # Verify capture-busy gate: while pre-capture is active/half-latched, burst poll pauses cleanly
    cfg = b'Z6BR1\nenable=1\nfield=0x10,0xffffffff,0x77777777\n'
    h = new_harness({CFG_PATH: cfg}, silent=1, prop_209=1, prop_20a=2)
    h.boot()
    h.enable_from_menu()
    h.step_worker(1)
    seq1 = telem(h)['seq']
    # Trigger SW1 half-press so half_latch becomes 1
    h.sw1_down = 1
    h.send_input(0)
    h.step_worker(3)
    seq2 = telem(h)['seq']
    ok = (seq1 >= 1 and seq2 == seq1)
    print(f'{"PASS" if ok else "FAIL"}  T_B8 busy-gate paused poll during half-press (seq {seq1} -> {seq2})')
    return ok


def t_b9():
    # Verify Z6BP sideload burst profiler: 4-shot ~14 fps run followed by >2.0 s gap + 2-shot 12 fps run
    h = new_harness(silent=1, prop_209=1, prop_20a=2)
    h.boot()
    h.step_worker(1)
    p0 = read_prof(h)
    assert p0['magic'] == 0x3242365A and p0['cntvct_hz'] == 48_000_000 and p0['inv'] == (~0x3242365A & 0xFFFFFFFF)
    assert p0['samples'] == 0 and p0['min_dt_us'] == 0xFFFFFFFF

    # Populate CAPSEQ & SDK read-only status fields and simulate 4 shots around 14 fps (~71,429 us)
    h.mu.mem_write(0xC1868290, b'\x01')
    h.mu.mem_write(0xC186833C, struct.pack('<I', 1))
    h.mu.mem_write(0xC23D8ED0, bytes([0, 1, 0]))
    h.mu.mem_write(0xC23D8F00, b'\x02')
    h.mu.mem_write(0xC18692D5, b'\x03')
    h.mu.mem_write(0xC18692DC, struct.pack('<I', 3))
    h.mu.mem_write(0xC1869318, struct.pack('<II', 8, 4))

    run1_ts = [1_000_000, 1_071_400, 1_142_900, 1_214_286]  # dt = 71,400, 71,500, 71,386 us -> span 214,286 us
    for ts in run1_ts:
        h.mu.mem_write(0xC23D8DB8, struct.pack('<Q', ts))
        h.mu.mem_write(0xC23D8EF0, struct.pack('<Q', ts + 71_429))
        h.step_worker(1)
    p1 = read_prof(h)
    fps_x100 = round((p1['run_shots'] - 1) * 1_000_000 * 100 / p1['run_span_us'])

    # Now advance >2.0 s (to 5,000,000 us) and fire 2 shots at 12 fps (83,333 us)
    for ts in (5_000_000, 5_083_333):
        h.mu.mem_write(0xC23D8DB8, struct.pack('<Q', ts))
        h.mu.mem_write(0xC23D8EF0, struct.pack('<Q', ts + 83_333))
        h.step_worker(1)
    p2 = read_prof(h)

    ok = (p1['samples'] == 4 and p1['intervals'] == 3 and p1['run_shots'] == 4
          and p1['min_dt_us'] == 71_386 and p1['max_dt_us'] == 71_500
          and p1['run_span_us'] == 214_286 and fps_x100 == 1400
          and p1['capseq_flags'] == (1 | (0 << 8) | (1 << 16) | (0 << 24))
          and p1['capseq_pacer'] == (1 | (2 << 8) | (3 << 16) | (3 << 24))
          and p1['sdk_counts'] == (8 | (4 << 16))
          and p2['samples'] == 6 and p2['intervals'] == 4 and p2['run_shots'] == 2
          and p2['min_dt_us'] == 83_333 and p2['max_dt_us'] == 83_333 and p2['run_span_us'] == 83_333)
    print(f'{"PASS" if ok else "FAIL"}  T_B9 Z6BP run1={fps_x100/100:.2f}fps '
          f'(min={p1["min_dt_us"]}us max={p1["max_dt_us"]}us) run2_dt={p2["run_span_us"]}us')
    return ok


def t_b10():
    # Drive the normal button and native file callbacks, including both siblings.
    # The first pair is exactly at the configured boundary or just outside it.
    for ms, age in [(500, 501), (1000, 1000), (1500, 1501), (2000, 2000), (3000, 3000)]:
        cfg = f'Z6BR1\nenable=1\nsilent=1\nrelease=0x8019\nwindow_ms={ms}\n'.encode()
        h = new_harness({CFG_PATH: cfg})
        h.boot()
        h.enable_from_menu()
        h.step_worker(1)
        pt = telem(h)
        assert (pt['cfg'], pt['silent_after'], pt['rel_after'], pt['set_err']) == (1, 1, 0x8019, 0)
        h.sw1_down = 1
        h.send_input(0)
        h.step_worker(3, dt_ms=120)
        def pair(n):
            return [(base.make_dcf_id(1, 100, n, fmt), bool(fmt), 17 + fmt) for fmt in (1, 0)]
        h.emit_local_exposure(101, pair(101))
        h.tick_ms += age
        h.emit_local_exposure(102, pair(102))
        h.send_input(1)
        h.send_input(2)
        h.emit_local_exposure(103, pair(103), post_trigger=True)
        h.sw1_down = 0
        h.send_input(3)
        h.step_worker(1, dt_ms=60)
        h.finish_stream_0075()
        h.step_worker(6, dt_ms=60)
        included = age <= ms
        files = {k.rsplit('\\', 1)[-1] for k in h.vfs if '\\DCIM\\' in k}
        expected = {f'DSC_{n:04d}.{ext}' for n in range(101 if included else 102, 104)
                    for ext in ('NEF', 'JPG')}
        assert files == expected, (ms, age, files)
        record = struct.unpack('<10I', h.mu.mem_read(pt['prof_ptr'] + 64, 40))
        assert record == (ms, 2, 3, 3, 6, 4 if included else 2, age if included else 0,
                          ms, 0, 0), (ms, record)
    for bad in ['window_ms=600', 'window_ms=500\nwindow_ms=1500', 'window_ms=4294967796']:
        h = new_harness({CFG_PATH: f'Z6BR1\nenable=1\nsilent=1\n{bad}\n'.encode()})
        h.boot()
        h.step_worker(1)
        assert telem(h)['cfg'] == 2 and h.props[0x057A] == 0
    print('PASS  T_B10 five window lengths, persisted file pairs, cycle counters and CFG rejection')
    return True


def main() -> int:
    import zlib
    check_burst_enable()
    raw=b'Z6BR1\nenable=1\nsilent=1\n# comment\n'
    sealed=f'#Z22:{zlib.crc32(raw):08X}\n'.encode()+raw
    for content,val in [(sealed,1),(sealed[:-3],0),(sealed[:10],0)]:
        h=new_harness({CFG_PATH:content})
        h.boot()
        h.step_worker(2)
        assert h.props[0x057A]==val
    print('PASS  Disabled, absent, repeated enable and partial remote CFG')
    results = [t_b1(), t_b2(), t_b3(), t_b4(), t_b5(), t_b6(), t_b7(), t_b8(), t_b9(), t_b10()]
    print(f'\n{"ALL 10 BURST SUITES PASS" if all(results) else "SOME FAILED"}')
    return 0 if all(results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
