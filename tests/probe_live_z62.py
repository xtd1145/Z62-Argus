"""Read-only live PTP (0xF032 ONLY) verification probe for Nikon Z 6II C 1.70:
  1. SD-host ANCHOR (0xC18AEDB8) & loader state
  2. Pre-capture V3/V4 telemetry (0xC5EFFE80, 'Z6CP') & z62_cfg persistence state
  3. Burst side-load V4.1 telemetry (0xC5EFFEC0, 'Z6BR') & SIF Active Mode Block (0xC1867E38, 128 B)
  4. All 12 RAM callback slots
  5. 0xC5EFF000..0xC5EFFE7F read-only differential vs 2026-11-18 baseline dump
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'work' / 'ptpread'))
import ptp_read as P  # noqa: E402

STATUS_NAMES = {
    0: 'INIT', 1: 'NO_CARD', 2: 'NO_FILE', 3: 'BAD_SIZE', 4: 'ALLOC_FAILED',
    5: 'READ_FAILED', 6: 'CLOSE_FAILED', 7: 'BAD_HEADER', 8: 'BAD_CRC',
    9: 'BAD_RELOC', 10: 'MODULE_FAILED', 11: 'LOADED',
}

SLOTS = [
    ('STREAM_SLOT', 0xC18694C8, 0x103BBBFB),
    ('INPUT_SLOT',  0xC23E3EF8, 0x10228B11),
    ('FILE_SLOT',   0xC239B388, 0x102C20AF),
    ('CARD_SLOT',   0xC239B35C, 0x102C2347),
    ('GUI_SLOT',    0xC1821B6C, 0x104E9845),
    ('REVIEW_SLOT', 0xC1821B68, 0x104E9A79),
    ('GUI_CAP_0',   0xC1821B90, 0x104E9D07),
    ('GUI_CAP_1',   0xC1821BB4, 0x104E9D07),
    ('FILE_NOTIFY', 0xC1864D94, 0x103CF819),
    ('PEER_SLOT',   0xC28F8D70, 0x104F14E9),
    ('CARD_PEER',   0xC28EC730, 0x104F15E1),
    ('IMAGE_SLOT',  0xC1888A30, 0x106D627D),
]


def read_range(link, addr: int, total: int, step: int = 512) -> bytes:
    out = bytearray()
    for off in range(0, total, step):
        n = min(step, total - off)
        out += link.read_mem(addr + off, n)
    return bytes(out)


def main() -> int:
    dev, ep_in, ep_out = P.open_usb(None, 6000)
    link = P.Link(dev, ep_in, ep_out, 6000)
    report: dict = {'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S%z')}
    try:
        link.open_session(reuse=True)

        # 1. SD-host ANCHOR @ 0xC18AEDB8 (and 0xC18AEDB0..BF)
        anc16 = struct.unpack('<4I', link.read_mem(0xC18AEDB0, 16))
        anc_p, anc_inv = anc16[2], anc16[3]
        valid = anc_p != 0 and (anc_p ^ anc_inv) == 0xFFFFFFFF
        print(f'1) SD-HOST ANCHOR @ 0xC18AEDB8: ptr=0x{anc_p:08x} inv=0x{anc_inv:08x} valid={valid}')
        report['anchor'] = {'raw_b0_bf': [f'0x{x:08x}' for x in anc16], 'valid': valid}
        img_lo = img_hi = 0
        if valid and 0xC1800000 <= anc_p < 0xC8000000:
            st = struct.unpack('<12I', link.read_mem(anc_p, 48))
            sname = STATUS_NAMES.get(st[10], f'UNKNOWN({st[10]})')
            img_lo = st[8]
            img_hi = st[8] + st[9]
            print(f'   loader: task=0x{st[0]:08x} entry=0x{st[1]:08x} stack=0x{st[3]:x} '
                  f'image=0x{st[8]:08x} mem_sz={st[9]} ({st[9]:#x}) '
                  f'status={st[10]}({sname}) z62_main_ret={st[11]}')
            report['loader'] = {
                'task': f'0x{st[0]:08x}', 'entry': f'0x{st[1]:08x}', 'stack': f'0x{st[3]:x}',
                'image': f'0x{st[8]:08x}', 'mem_bytes': st[9],
                'status': st[10], 'status_name': sname, 'main_ret': st[11],
            }

        # 2. Pre-capture Telemetry @ 0xC5EFFE80 (64 B)
        tel = struct.unpack('<16I', link.read_mem(0xC5EFFE80, 64))
        pre_ok = tel[0] == 0x5043365A and tel[15] == (~0x5043365A & 0xFFFFFFFF)
        slots_n = tel[2] & 0xFFFF
        ver_n = tel[2] >> 16
        dur_idx = tel[4] & 0xFF
        boot_src = (tel[4] >> 8) & 0xFF
        saves_ok = (tel[4] >> 16) & 0xFF
        save_err = (tel[4] >> 24) & 0xFF
        start_md = tel[5] & 0xFF
        menu_inst = (tel[5] >> 8) & 0xFF
        cfg_seq = tel[5] >> 16
        print(f'\n2) PRE-CAPTURE TELEM @ 0xC5EFFE80: magic=0x{tel[0]:08x} valid={pre_ok}')
        if pre_ok:
            print(f'   status={tel[1]} version=V{ver_n} ring_slots={slots_n} '
                  f'ring_cap={tel[3] >> 20} MiB task_result={tel[14]}')
            print(f'   menu_installed={menu_inst} dur_idx={dur_idx} start_mode={start_md} '
                  f'cfg=(boot_src={boot_src}, seq={cfg_seq}, saves_ok={saves_ok}, save_err={save_err})')
            en = struct.unpack('<I', link.read_mem(tel[6], 4))[0]
            rc = struct.unpack('<I', link.read_mem(tel[7], 4))[0]
            rp = struct.unpack('<I', link.read_mem(tel[8], 4))[0]
            cs = struct.unpack('<I', link.read_mem(tel[9], 4))[0]
            afs = struct.unpack('<8I', link.read_mem(tel[10], 32))
            stm = struct.unpack('<13I', link.read_mem(tel[11], 52))
            cbs = struct.unpack('<4I', link.read_mem(tel[12], 16))
            print(f'   live state: enabled={en} ring_count={rc} ring_peak={rp} cache_saves={cs}')
            print(f'   af_stats={afs[:7]} af_replay_ptr=0x{afs[7]:08x} card_burst_stats={cbs} stream_state={stm[0]}')
            af_rep = None
            if 0xC1800000 <= afs[7] < 0xC8000000:
                afw = struct.unpack('<8IiI', link.read_mem(afs[7], 40))
                if afw[0] == 0x31524641:  # 'AFR1'
                    st_names = ['OFF', 'RUNNING', 'MISSING', 'INVALID', 'EMPTY', 'HIT', 'TASK_ERROR']
                    md_names = ['Off', 'Aircraft', 'Vehicle', 'Vessel']
                    st_nm = st_names[afw[3]] if afw[3] < len(st_names) else f'ERR({afw[3]})'
                    box = [afw[6] & 0xFFFF, afw[6] >> 16, afw[7] & 0xFFFF, afw[7] >> 16] if afw[3] == 5 else None
                    print(f'   AF replay (AFR1): mode={md_names[afw[1] & 3]} req=0x{afw[1]:x} '
                          f'done=0x{afw[2]:x} status={st_nm} layer={afw[4]}/21 '
                          f'gate_q16={afw[8]} box={box} logits=0x{afw[5]:08x} live_ptr=0x{afw[9]:08x}')
                    af_live_rep = None
                    if 0xC1800000 <= afw[9] < 0xC8000000:
                        afl = struct.unpack('<39Ii8I', link.read_mem(afw[9], 192))
                        if afl[0] == 0x314C4641:  # 'AFL1'
                            ver_lo = afl[1] & 0xFFFF
                            cfg_st = (afl[1] >> 16) & 0xFF
                            col_src = (afl[1] >> 24) & 0xFF
                            ncx, ncy = afl[27] & 0xFFFF, afl[27] >> 16
                            nw, nh = afl[28] & 0xFFFF, afl[28] >> 16
                            nsc = afl[29] & 0xFFFF
                            icx, icy = afl[44] & 0xFFFF, afl[44] >> 16
                            iw, ih = afl[45] & 0xFFFF, afl[45] >> 16
                            rx = struct.unpack('<hh', struct.pack('<I', afl[31]))
                            rw = struct.unpack('<hh', struct.pack('<I', afl[32]))
                            s3d8 = [afl[25] & 0xFF, (afl[25] >> 8) & 0xFF, (afl[25] >> 16) & 0xFF, afl[25] >> 24]
                            print(f'   AF live (AFL1 v{ver_lo}, cfg_st={cfg_st}, color_src={col_src}): '
                                  f'hooked=0x{afl[2]:04x} active_slots=0x{afl[3]:03x} '
                                  f'fdsv={afl[4]} disp={afl[5]} track=({afl[6]},{afl[7]})')
                            print(f'      slot_hits={list(afl[8:18])}')
                            print(f'      img3b0=0x{afl[21]:08x}({afl[22] & 0xFFFF}x{afl[22] >> 16}) '
                                  f'img3d8=0x{afl[23]:08x}({afl[24] & 0xFFFF}x{afl[24] >> 16}, center_p012_st={s3d8}) '
                                  f'res_buf=0x{afl[20]:08x}')
                            print(f'      native: cnt={afl[26]} box=({ncx},{ncy},{nw}x{nh},score={nsc}) '
                                  f'disp_rect0=({rx[0]},{rx[1]},{rw[0]}x{rw[1]},req=0x{afl[30]:06x}) '
                                  f'track_pos=0x{afl[33]:08x}')
                            print(f'      live_v28: fstate={afl[34]} grabbed={afl[35]} infer={afl[36]} '
                                  f'hits={afl[37]} last_ms={afl[38]}ms gate_q16={afl[39]} '
                                  f'valid={afl[40]}(mode={afl[41]}) '
                                  f'injected={afl[46]}@({icx},{icy},{iw}x{ih}) dropped_native={afl[47]}')
                            af_live_rep = {
                                'valid': True, 'version': ver_lo, 'cfg_status': cfg_st, 'color_src': col_src,
                                'hooked_mask': f'0x{afl[2]:04x}', 'active_slot_mask': f'0x{afl[3]:03x}',
                                'fdsv_calls': afl[4], 'disp_hits': afl[5],
                                'track_hits': [afl[6], afl[7]], 'slot_hits': list(afl[8:18]),
                                'last_job': f'0x{afl[18]:08x}', 'last_ctx': f'0x{afl[19]:08x}',
                                'last_res_buf': f'0x{afl[20]:08x}',
                                'img3b0_ptr': f'0x{afl[21]:08x}',
                                'img3b0_size': [afl[22] & 0xFFFF, afl[22] >> 16],
                                'img3d8_p0': f'0x{afl[23]:08x}',
                                'img3d8_size': [afl[24] & 0xFFFF, afl[24] >> 16],
                                'img3d8_center_p012_stride': s3d8,
                                'native_count': afl[26],
                                'native_box': [ncx, ncy, nw, nh, nsc],
                                'disp_req': f'0x{afl[30]:06x}',
                                'disp_rect0': [rx[0], rx[1], rw[0], rw[1]],
                                'track_pos_ext': f'0x{afl[33]:08x}',
                                'frame_state': afl[34], 'lv_frames_grabbed': afl[35],
                                'lv_inferences': afl[36], 'lv_hits': afl[37],
                                'lv_last_ms': afl[38], 'lv_gate_q16': afl[39],
                                'box_valid': afl[40], 'box_mode': afl[41],
                                'box_192': [afl[42] & 0xFFFF, afl[42] >> 16, afl[43] & 0xFFFF, afl[43] >> 16],
                                'injected_box_384x256': [icx, icy, iw, ih],
                                'injected_count': afl[46], 'dropped_native': afl[47],
                            }
                    af_rep = {
                        'valid': True, 'mode': md_names[afw[1] & 3], 'request': afw[1],
                        'completed': afw[2], 'status': afw[3], 'status_name': st_nm,
                        'layer': afw[4], 'logits': f'0x{afw[5]:08x}', 'gate_q16': afw[8], 'box': box,
                        'live_ptr': f'0x{afw[9]:08x}', 'af_live': af_live_rep,
                    }
            report['precapture'] = {
                'valid': True, 'status': tel[1], 'version': ver_n, 'ring_slots': slots_n,
                'ring_mib': tel[3] >> 20, 'menu_installed': menu_inst, 'enabled': en,
                'dur_idx': dur_idx, 'start_mode': start_md, 'boot_source': boot_src,
                'cfg_seq': cfg_seq, 'saves_ok': saves_ok, 'save_err': save_err,
                'ring_count': rc, 'ring_peak': rp, 'cache_saves': cs, 'task_result': tel[14],
                'af_replay': af_rep,
            }
        else:
            print(f'   raw[0..3]={[hex(x) for x in tel[:4]]} (Z62APP pre-capture not active yet)')
            report['precapture'] = {'valid': False, 'raw': [f'0x{x:08x}' for x in tel]}

        # 3. Burst Sideload Telemetry @ 0xC5EFFEC0 (64 B) & SIF Active Mode Block @ 0xC1867E38 (128 B)
        bt = struct.unpack('<16I', link.read_mem(0xC5EFFEC0, 64))
        br_ok = bt[0] == 0x5242365A and bt[15] == (~0x5242365A & 0xFFFFFFFF)
        print(f'\n3) BURST SIDELOAD TELEM @ 0xC5EFFEC0: magic=0x{bt[0]:08x} valid={br_ok}')
        if br_ok:
            print(f'   status={bt[1]} probe={bt[2]} seq={bt[3]} hits={bt[4]} '
                  f'cfg_state={bt[5]} fields={bt[6] & 0xFFFF} errors={bt[6] >> 16}')
            print(f'   snap[0..3]={[hex(x) for x in bt[8:12]]}')
            print(f'   silent: before={bt[12] & 0xFF} after={(bt[12] >> 8) & 0xFF} '
                  f'cfg_enc={(bt[12] >> 16) & 0xFF} set_err={(bt[12] >> 24) & 0xFF}')
            print(f'   release: before=0x{bt[13]:04x} after=0x{bt[14]:04x} prof_ptr=0x{bt[7]:08x}')
            z6bp_rep = None
            if 0xC1800000 <= bt[7] < 0xC8000000:
                bpw = struct.unpack('<16I', link.read_mem(bt[7], 64))
                if bpw[0] == 0x5042365A and bpw[15] == (~0x5042365A & 0xFFFFFFFF):
                    fps = round((bpw[8] - 1) * 1_000_000.0 / bpw[7], 2) if (bpw[8] >= 2 and bpw[7] > 0) else 0.0
                    min_u = None if bpw[5] == 0xFFFFFFFF else bpw[5]
                    print(f'   Z6BP profiler: hz={bpw[1]} samples={bpw[2]} run_shots={bpw[8]} '
                          f'span={bpw[7]}us ({fps:.2f} fps) min={min_u}us max={bpw[6]}us '
                          f'cseq_flags=0x{bpw[11]:08x} pacer=0x{bpw[12]:08x} sdk=0x{bpw[13]:08x}')
                    z6bp_rep = {
                        'valid': True, 'cntvct_hz': bpw[1], 'samples': bpw[2], 'intervals': bpw[3],
                        'last_dt_us': bpw[4], 'min_dt_us': min_u, 'max_dt_us': bpw[6],
                        'run_span_us': bpw[7], 'run_shots': bpw[8], 'run_fps': fps,
                        'start_us_lo': bpw[9], 'target_us_lo': bpw[10],
                        'capseq_flags': f'0x{bpw[11]:08x}', 'capseq_pacer': f'0x{bpw[12]:08x}',
                        'sdk_counts': f'0x{bpw[13]:08x}', 'precap_counts': f'0x{bpw[14]:08x}',
                    }
            report['burst'] = {
                'valid': True, 'status': bt[1], 'probe': bt[2], 'seq': bt[3], 'hits': bt[4],
                'cfg_state': bt[5], 'fields': bt[6] & 0xFFFF, 'errors': bt[6] >> 16,
                'prof_ptr': f'0x{bt[7]:08x}', 'z6bp': z6bp_rep,
                'snap0_3': [f'0x{x:08x}' for x in bt[8:12]],
                'silent_word': f'0x{bt[12]:08x}',
                'release_before': f'0x{bt[13]:04x}', 'release_after': f'0x{bt[14]:04x}',
            }
        else:
            print(f'   raw[0..3]={[hex(x) for x in bt[:4]]} (V4 burst helper not active on card yet)')
            report['burst'] = {'valid': False, 'raw': [f'0x{x:08x}' for x in bt]}

        sif_raw = link.read_mem(0xC1867E38, 128)
        sif_w = struct.unpack('<32I', sif_raw)
        sil_cache = link.read_mem(0xC188C214, 8)[5]
        rel_cache = struct.unpack_from('<H', link.read_mem(0xC188C40C, 8), 4)[0]
        print(f'\n4) LIVE CAMERA SENSOR/MODE CACHES:')
        print(f'   Silent cache [0xC188C219] = {sil_cache} | Release cache [0xC188C410] = 0x{rel_cache:04x}')
        print(f'   SIF Active Mode Block @ 0xC1867E38 [w0..w7]: ' + ' '.join(f'{w:08x}' for w in sif_w[:8]))
        report['camera_caches'] = {
            'silent_cache': sil_cache,
            'release_cache': f'0x{rel_cache:04x}',
            'sif_0xc1867e38': [f'0x{w:08x}' for w in sif_w],
        }

        # 5. All 12 RAM callback slots
        print('\n5) RAM CALLBACK SLOTS:')
        slot_rep = []
        for nm, a, exp in SLOTS:
            v = struct.unpack('<I', link.read_mem(a, 4))[0]
            in_mod = img_lo <= (v & ~1) < img_hi if img_hi > img_lo else (0xC0000000 <= v < 0xC8000000)
            tag = 'NATIVE_STOCK' if v == exp else ('MODULE_HOOKED' if in_mod else 'UNEXPECTED!')
            print(f'   {nm:<12s} @ 0x{a:08x} = 0x{v:08x} (stock 0x{exp:08x}) [{tag}]')
            slot_rep.append({'name': nm, 'addr': f'0x{a:08x}', 'val': f'0x{v:08x}', 'tag': tag})
        report['slots'] = slot_rep

        # 6. Full 4 KiB read-only check of 0xC5EFF000..0xC5EFFFFF (twice, 0.3s apart, + compare vs 2026-11-18)
        win_r1 = read_range(link, 0xC5EFF000, 4096, 512)
        time.sleep(0.3)
        win_r2 = read_range(link, 0xC5EFF000, 4096, 512)
        r1_r2_diff_pre = sum(1 for a, b in zip(win_r1[:0xE80], win_r2[:0xE80]) if a != b)
        hp_magic = struct.unpack_from('<I', win_r1, 0)[0]
        ref_path = ROOT / 'dist/census_report/Z62-CENSUS-20261118/recheck/target_0xC5EFF000_ptp_read_4096.bin'
        ref_diff_pre = None
        if ref_path.is_file():
            ref = ref_path.read_bytes()
            ref_diff_pre = sum(1 for a, b in zip(win_r1[:0xE80], ref[:0xE80]) if a != b)
        print(f'\n6) 0xC5EFF000..0xC5EFFE7F (3,712 B below sideload telem) READ-ONLY CHECK:')
        print(f'   head32 = {win_r1[:32].hex()}')
        print(f'   hookpack magic? {hp_magic == 0x4B48365A} (0x{hp_magic:08x})')
        print(f'   live r1 vs r2 diff (0..0xE7F): {r1_r2_diff_pre} / 3712 B')
        if ref_diff_pre is not None:
            print(f'   vs 2026-11-18 dump diff (0..0xE7F): {ref_diff_pre} / 3712 B')

        outdir = ROOT / 'runs' / 'live_verify_20261126'
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / 'win_0xC5EFF000_r1.bin').write_bytes(win_r1)
        (outdir / 'win_0xC5EFF000_r2.bin').write_bytes(win_r2)
        (outdir / 'sif_0xC1867E38.bin').write_bytes(sif_raw)
        report['window_0xc5eff000'] = {
            'head16_hex': win_r1[:16].hex(),
            'r1_sha256': hashlib.sha256(win_r1).hexdigest(),
            'r1_r2_diff_0_e7f': r1_r2_diff_pre,
            'vs_20261118_diff_0_e7f': ref_diff_pre,
        }
        (outdir / 'live_probe_report.json').write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8'
        )
        print(f'\nSaved live snapshot -> {outdir / "live_probe_report.json"}')
        return 0
    finally:
        try:
            import usb.util as util
            util.dispose_resources(dev)
        except Exception:
            pass


if __name__ == '__main__':
    raise SystemExit(main())
