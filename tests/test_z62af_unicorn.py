"""Unicorn ARM Thumb-2 hardware-accurate regression suite for Z62APP.BIN AF replay (`z62_af_replay.h`).

Executes the actual compiled `Z62APP.BIN` against the real Nikon Z 6II C 1.70 master ROM
(`eg1850_mas_01700`) across:
  AF-T1  Cold-boot Off state (`AFR1`, zero extra worker task, 4-row Pre-capture menu + AF submenu + Time restore)
  AF-T2  Missing `B:\\Z62AF.FRM` -> lazy worker spawn, Fail-Closed `AF_MISSING`, live UI refresh
  AF-T3  Truncated / bad-magic / bad-CRC32 `B:\\Z62AF.FRM` -> Fail-Closed `AF_INVALID`, 0 logits published
  AF-T4  Full 21-layer INT8 forward in Thumb-2 on `192x192x3` frame -> `1296/1296` byte-exact head
         logits match vs Q31 reference (+ `student_int8.npz` cross-check) + capture-busy pause gate
  AF-T5  Positive `AF_HIT` target detection, tier filtering (`Aircraft` / `Vehicle` / `Vessel`),
         2%..45% area filter, Q16 box decode exact match, real validation photo replay, and Off reset
"""
from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(HERE.parent / "tools"))

import test_z62app_unicorn as base  # noqa: E402
import make_af_frame as af_ref      # noqa: E402

AFR1_MAGIC = 0x31524641
AF_OFF, AF_RUNNING, AF_MISSING, AF_INVALID, AF_EMPTY, AF_HIT, AF_TASK_ERROR = range(7)


def read_af_state(h: base.Z62Harness) -> tuple[int, dict]:
    tel = struct.unpack('<16I', h.mu.mem_read(base.TELEM, 64))
    af_stats_ptr = tel[10]
    af_stats = struct.unpack('<8I', h.mu.mem_read(af_stats_ptr, 32))
    af_ptr = af_stats[7]
    magic, req, comp, status, layer, logits, xy0, xy1, gate_q16, live_ptr = struct.unpack(
        '<8IiI', h.mu.mem_read(af_ptr, 40)
    )
    return af_ptr, {
        'magic': magic, 'request': req, 'completed': comp, 'status': status,
        'layer': layer, 'logits': logits, 'xy0': xy0, 'xy1': xy1,
        'gate_q16': gate_q16, 'live_ptr': live_ptr,
    }


def read_af_live(h: base.Z62Harness) -> dict:
    _, st = read_af_state(h)
    lp = st['live_ptr']
    assert 0xC1800000 <= lp < 0xC6200000, f'bad live_ptr {lp:#x}'
    w = struct.unpack('<39Ii8I', h.mu.mem_read(lp, 192))
    return {
        'magic': w[0],
        'version': w[1] & 0xFFFF,
        'cfg_status': (w[1] >> 16) & 0xFF,
        'color_src': (w[1] >> 24) & 0xFF,
        'hooked_mask': w[2],
        'active_slot_mask': w[3],
        'fdsv_calls': w[4],
        'disp_hits': w[5],
        'track_hits': (w[6], w[7]),
        'slot_hits': list(w[8:18]),
        'last_job': w[18],
        'last_ctx': w[19],
        'last_res_buf': w[20],
        'img3b0_ptr': w[21],
        'img3b0_geom': w[22],
        'img3d8_p0': w[23],
        'img3d8_geom': w[24],
        'img3d8_sample': w[25],
        'native_count': w[26],
        'native_cx_cy': w[27],
        'native_w_h': w[28],
        'native_score_kind': w[29],
        'disp_last_req': w[30],
        'disp_rect0_xy': w[31],
        'disp_rect0_wh': w[32],
        'track_pos_ext': w[33],
        'frame_state': w[34],
        'lv_frames_grabbed': w[35],
        'lv_inferences': w[36],
        'lv_hits': w[37],
        'lv_last_ms': w[38],
        'lv_gate_q16': w[39],
        'box_valid': w[40],
        'box_mode': w[41],
        'box_xy0': w[42],
        'box_xy1': w[43],
        'injected_cx_cy': w[44],
        'injected_w_h': w[45],
        'injected_count': w[46],
        'dropped_native': w[47],
    }


LV_MERGE_SLOTS = [
    0xC186B0D4, 0xC186B5BC, 0xC186BCD4, 0xC186C410,
    0xC186C9EC, 0xC186CED4, 0xC186D610,
]
LV_PUB_SLOTS = [0xC186B7D4, 0xC186BEEC, 0xC186D0EC]
FDSV_SLOTS = LV_MERGE_SLOTS + LV_PUB_SLOTS
TRACK_SLOTS = [0xC186C4F8, 0xC186D6F8]
DISP_SLOT = 0xC181A5EC


def setup_af_live_env(h: base.Z62Harness, mas: bytes) -> dict:
    """Populate all 13 LiveView AF RAM callback slots directly from real `eg1850_mas_01700`
    `rec[0]` (`0x02381C14 -> 0xC1800000`) and construct a realistic 60 Hz `0x1298`-byte
    LiveView `job` with `384x256` NV12 (`Y` @ `0x8CD96180`, `UV` @ `0x8CDAE180`)."""
    for s in LV_MERGE_SLOTS:
        foff = 0x02381C14 + (s - 0xC1800000)
        val = struct.unpack_from('<I', mas, foff)[0]
        assert val == 0x10273051, f'ROM merge slot {s:#x} expected 0x10273051, got {val:#x}'
        h.mu.mem_write(s, struct.pack('<I', val))
    for s in LV_PUB_SLOTS:
        foff = 0x02381C14 + (s - 0xC1800000)
        val = struct.unpack_from('<I', mas, foff)[0]
        assert val == 0x10273447, f'ROM pub slot {s:#x} expected 0x10273447, got {val:#x}'
        h.mu.mem_write(s, struct.pack('<I', val))
    for s in TRACK_SLOTS:
        foff = 0x02381C14 + (s - 0xC1800000)
        val = struct.unpack_from('<I', mas, foff)[0]
        assert val == 0x10272459, f'ROM track slot {s:#x} expected 0x10272459, got {val:#x}'
        h.mu.mem_write(s, struct.pack('<I', val))
    disp_foff = 0x02381C14 + (DISP_SLOT - 0xC1800000)
    disp_val = struct.unpack_from('<I', mas, disp_foff)[0]
    assert disp_val == 0x1076C6AD, f'ROM disp slot {DISP_SLOT:#x} expected 0x1076c6ad, got {disp_val:#x}'
    h.mu.mem_write(DISP_SLOT, struct.pack('<I', disp_val))

    # Map live 384x256 NV12 DRAM region (`0x8CD80000..0x8CE00000`) matching real Z 6II `0x8CD96180`
    h.mu.mem_map(0x8CD80000, 0x00080000)
    y_buf = 0x8CD96180
    uv_buf = y_buf + 384 * 256  # 0x8CDAE180
    job = 0xC3D00000            # 0x1298-byte LiveView job
    ctx = 0xC186BC78            # #0x201 Auto-area AF (People) root
    pub_out = 0xC3D02000        # 28-byte [job + 0x1A4] output packet
    cb_1ac = 0x1022F4C1         # ROM AF-servo event consumer

    h.mu.mem_write(job + 0x00, struct.pack('<I', 0x8102))
    h.mu.mem_write(job + 0x0C, struct.pack('<I', ctx))
    h.mu.mem_write(job + 0x1C, b'\x3b')  # publish(0x20)|animal(0x10)|sec(0x08)|eye(0x02)|face(0x01)
    h.mu.mem_write(job + 0xBA, struct.pack('<HH', 384, 256))
    h.mu.mem_write(job + 0xF4, struct.pack('<H', 384))
    h.mu.mem_write(job + 0x102, struct.pack('<HH', 384, 256))
    h.mu.mem_write(job + 0x124, struct.pack('<II', y_buf, uv_buf))
    h.mu.mem_write(job + 0x1A4, struct.pack('<I', pub_out))
    h.mu.mem_write(job + 0x1AC, struct.pack('<I', cb_1ac))

    h.mu.mem_write(y_buf, bytes([128]) * (384 * 256))
    h.mu.mem_write(uv_buf, bytes([128]) * (384 * 128))
    mid_y = 128 * 384 + 192
    mid_uv = 64 * 384 + 192
    h.mu.mem_write(y_buf + mid_y, bytes([140]))
    h.mu.mem_write(uv_buf + mid_uv, bytes([112, 156]))

    env = {
        'job': job, 'ctx': ctx, 'pub_out': pub_out,
        'y_buf': y_buf, 'uv_buf': uv_buf,
        'sim_faces': [(172, 142, 160, 160, 0, 0, 800, 1, 2)],
        'merge_seen': [],
        'pub_events': [],
    }

    def populate_native_face():
        faces = env['sim_faces']
        h.mu.mem_write(job + 0x1C, b'\x3b')
        h.mu.mem_write(job + 0x1C4, struct.pack('<I', len(faces)))
        for idx, rec in enumerate(faces):
            ent = job + 0x1C8 + 56 * idx
            h.mu.mem_write(ent, b'\x00' * 56)
            h.mu.mem_write(ent, struct.pack('<9h', *rec))

    env['populate_native_face'] = populate_native_face

    def _hw_merge():
        j = h.mu.reg_read(base.UC_ARM_REG_R0)
        f1c = h.mu.mem_read(j + 0x1C, 1)[0]
        cnt = struct.unpack('<I', h.mu.mem_read(j + 0x1C4, 4))[0] if (f1c & 1) else 0
        rec = struct.unpack('<9h', h.mu.mem_read(j + 0x1C8, 18)) if cnt >= 1 else None
        env['merge_seen'].append((f1c, cnt, rec))
        h._ret(0)

    def _hw_pub():
        h._ret(0)

    def _hw_cb1ac():
        ev_code = h.mu.reg_read(base.UC_ARM_REG_R0)
        pkt_ptr = h.mu.reg_read(base.UC_ARM_REG_R1)
        pkt = struct.unpack('<IHHIHHHHHHi', h.mu.mem_read(pkt_ptr, 28))
        env['pub_events'].append((ev_code, pkt))
        h._ret(0)

    def _hw_track():
        h.mu.mem_write(0xC23E7A70 + 0x44, struct.pack('<hh', -320, 180))
        h._ret(0)

    def _hw_disp():
        # Native AF_DISP_DRAW_NATIVE populates [request+0x14]=buf_start, +0x18=31, +0x1C=buf_end (100 cmds)
        req_p = h.mu.reg_read(base.UC_ARM_REG_R2)
        h.mu.mem_write(req_p + 0x14, struct.pack('<IHHI', 0xC3D03000, 31, 0, 0xC3D03640))
        h._ret(0)

    def _hw_osd_fill():
        cnt_p = h.mu.reg_read(base.UC_ARM_REG_R1)
        rect_p = h.mu.reg_read(base.UC_ARM_REG_R2)
        col = h.mu.reg_read(base.UC_ARM_REG_R3)
        x, y, w, hh = struct.unpack('<hhhh', h.mu.mem_read(rect_p, 8))
        cur = struct.unpack('<H', h.mu.mem_read(cnt_p, 2))[0]
        h.mu.mem_write(cnt_p, struct.pack('<H', cur + 1))
        env.setdefault('osd_rects', []).append((x, y, w, hh, col))
        h._ret(0)

    for addr, fn in (
        (0x10273050, _hw_merge),
        (0x10273446, _hw_pub),
        (0x1022F4C0, _hw_cb1ac),
        (0x10272458, _hw_track),
        (0x1076C6AC, _hw_disp),
        (0x1076D0BC, _hw_osd_fill),
    ):
        h._stubs[addr] = fn
        h.mu.hook_add(base.UC_HOOK_CODE, lambda uc, a, sz, _u: h._stubs[a & ~1](), begin=addr, end=addr + 2)
    return env


def latest_switch_label(h: base.Z62Harness) -> str:
    vals = [s for slot, s in h.labels_set if slot == 256]
    return vals[-1] if vals else ''


def tick_ui_refresh(h: base.Z62Harness):
    gui_cb = h.slot_fn('GUI_CAPTURE_SLOT')
    h.call(gui_cb, 0, 0, 0, 0)


def run_af_until_done(h: base.Z62Harness, max_steps: int = 800) -> tuple[int, dict]:
    st = {}
    for step in range(1, max_steps + 1):
        h.step_af_worker(1)
        _, st = read_af_state(h)
        if st['completed'] == st['request']:
            return step, st
    raise AssertionError(f'AF replay did not complete within {max_steps} slices: {st}')


def check_af_create_failure(mas, img, bss_sz, entry, rel, task_id):
    h = base.Z62Harness(mas, img, bss_sz, entry, rel)
    assert h.boot() == 0
    main_ctrl = h.spawned_tasks[0][0]
    created, started = [], []

    def fail_create():
        ctrl = h.mu.reg_read(base.UC_ARM_REG_R0)
        created.append(ctrl)
        h.mu.mem_write(ctrl, struct.pack('<i', task_id))
        h._ret(0)  # The task ID is in the control block.

    def record_start():
        started.append(h.mu.reg_read(base.UC_ARM_REG_R0))
        h._ret(0)

    h._stubs[0x103debc6] = fail_create
    h._stubs[0x1035c986] = record_start
    assert h.open_setup_precap_menu() == 0
    assert h.menu_pick_choice_row(3) == 0 and h.menu_pick_choice_row(1) == 0
    _, st = read_af_state(h)
    assert len(created) == 1 and created[0] != main_ctrl
    assert not started, f'attempted to start AF task with id {task_id}'
    assert st['status'] == AF_TASK_ERROR and st['request'] == st['completed']
    h.step_worker(2)
    assert not h.faults


def main() -> int:
    mas = base.STOCK_MAS.read_bytes()
    mod_raw = base.MOD_PATH.read_bytes()
    img, bss_sz, entry, rel = base.parse_z62m(mod_raw)
    c_model = af_ref.load_c_model_tables()

    for task_id in (-1, 0):
        check_af_create_failure(mas, img, bss_sz, entry, rel, task_id)
    print('PASS  AF task creation failure skips start and leaves main worker running')

    # ---- AF-T1: Cold-boot Off, 4-row Pre-capture submenu, and Time/AF slot sharing ----
    h = base.Z62Harness(mas, img, bss_sz, entry, rel)
    assert h.boot() == 0 and not h.faults
    assert h.worker_fn != 0 and h.af_worker_fn == 0, 'AF worker must not spawn at cold boot'
    _, st = read_af_state(h)
    assert st['magic'] == AFR1_MAGIC and st['request'] == 0 and st['completed'] == 0 and st['status'] == AF_OFF

    assert h.open_setup_precap_menu() == 0
    root_hdr = struct.unpack('<I', h.mu.mem_read(base.CHOICE_PAGE + 0x28, 4))[0]
    root_counts = struct.unpack('<I', h.mu.mem_read(root_hdr + 20, 4))[0]
    assert root_counts == ((4 << 16) | 4), f'Expected 4 root rows, got {root_counts:#x}'
    assert latest_switch_label(h) == 'AF replay: Off'

    # Open AF replay view (row 3 -> view 4) -> slots 261..263 bind to Aircraft/Vehicle/Vessel
    assert h.menu_pick_choice_row(3) == 0
    af_hdr = struct.unpack('<I', h.mu.mem_read(base.CHOICE_PAGE + 0x28, 4))[0]
    af_counts = struct.unpack('<I', h.mu.mem_read(af_hdr + 20, 4))[0]
    assert af_counts == ((4 << 16) | 4)
    recent_261_263 = {slot: s for slot, s in h.labels_set if slot in (261, 262, 263)}
    assert recent_261_263 == {261: 'Aircraft', 262: 'Vehicle', 263: 'Vessel'}

    # Pick Off (row 0) -> back to root, then open Time view (row 1 -> view 2) -> slots 261..263 restore to 0.3/0.5/0.7 s
    assert h.menu_pick_choice_row(0) == 0
    assert h.menu_pick_choice_row(1) == 0
    restored_261_263 = {slot: s for slot, s in h.labels_set if slot in (261, 262, 263)}
    assert restored_261_263 == {261: '0.3 s', 262: '0.5 s', 263: '0.7 s'}
    assert h.menu_pick_choice_row(3) == 0  # Pick 1.0 s -> back to root
    print('PASS  AF-T1 Cold-boot Off state, lazy worker, and 13-slot Time/AF menu sharing verified')

    # ---- AF-T2: Missing B:\Z62AF.FRM -> Fail-Closed AF_MISSING + live UI refresh ----
    assert h.menu_pick_choice_row(3) == 0  # Open AF replay view
    assert h.menu_pick_choice_row(1) == 0  # Pick Aircraft (mode=1)
    assert h.af_worker_fn != 0, 'Selecting Aircraft must lazily spawn af_replay_worker'
    assert latest_switch_label(h) == 'AF replay: Pending'
    steps, st = run_af_until_done(h, max_steps=5)
    assert steps == 1 and st['status'] == AF_MISSING and st['logits'] == 0
    tick_ui_refresh(h)
    assert latest_switch_label(h) == 'AF replay: File unavailable'
    print('PASS  AF-T2 Missing B:\\Z62AF.FRM -> Fail-Closed AF_MISSING + live UI refresh')

    # ---- AF-T3: Truncated / bad-magic / bad-CRC32 -> Fail-Closed AF_INVALID ----
    valid_synth_frm = af_ref.pack_zaf1(af_ref.synth_int8_pixels())

    # 3a: Truncated file
    h.vfs['B:\\Z62AF.FRM'] = valid_synth_frm[:4096]
    assert h.menu_pick_choice_row(3) == 0 and h.menu_pick_choice_row(2) == 0
    _, st = run_af_until_done(h, max_steps=5)
    assert st['status'] == AF_INVALID and st['logits'] == 0

    # 3b: Bad magic
    bad_magic = bytearray(valid_synth_frm)
    bad_magic[af_ref.AF_PIXELS:af_ref.AF_PIXELS + 4] = b'BAD!'
    h.vfs['B:\\Z62AF.FRM'] = bytes(bad_magic)
    assert h.menu_pick_choice_row(3) == 0 and h.menu_pick_choice_row(3) == 0
    _, st = run_af_until_done(h, max_steps=5)
    assert st['status'] == AF_INVALID and st['logits'] == 0

    # 3c: Single-bit pixel corruption caught by streaming CRC32 before layer 0 runs
    bad_crc = bytearray(valid_synth_frm)
    bad_crc[55_555] ^= 0x01
    h.vfs['B:\\Z62AF.FRM'] = bytes(bad_crc)
    assert h.menu_pick_choice_row(3) == 0 and h.menu_pick_choice_row(1) == 0
    steps, st = run_af_until_done(h, max_steps=40)
    assert steps == 28 and st['status'] == AF_INVALID and st['layer'] == 0 and st['logits'] == 0
    tick_ui_refresh(h)
    assert latest_switch_label(h) == 'AF replay: Invalid frame'
    print('PASS  AF-T3 Truncated, bad-magic, and 1-bit CRC32 corruption -> Fail-Closed AF_INVALID')

    # ---- AF-T4: Full 21-layer INT8 inference in Thumb-2 + capture-busy pause gate ----
    h4 = base.Z62Harness(mas, img, bss_sz, entry, rel, vfs={'B:\\Z62AF.FRM': valid_synth_frm})
    assert h4.boot() == 0
    assert h4.open_setup_precap_menu() == 0
    assert h4.menu_pick_choice_row(3) == 0 and h4.menu_pick_choice_row(1) == 0

    # Advance into layer execution, then simulate active shutter half-press (sw1_down=1, pre-capture off)
    h4.step_af_worker(32)
    _, mid_before = read_af_state(h4)
    assert mid_before['status'] == AF_RUNNING and mid_before['completed'] != mid_before['request']
    h4.sw1_down = 1
    h4.send_input(0)  # SW1 half-press down -> physical_sw1=1 -> z62_burst_capture_idle() == 0
    h4.step_af_worker(5)
    _, mid_paused = read_af_state(h4)
    assert mid_paused == mid_before, f'AF worker must pause while shutter/capture busy: {mid_paused} vs {mid_before}'
    h4.sw1_down = 0
    h4.send_input(3)  # SW1 up -> release half-press cleanly
    h4.step_worker(2, dt_ms=60)

    rem_steps, st4 = run_af_until_done(h4, max_steps=600)
    assert not h4.faults
    assert st4['layer'] == 21 and st4['logits'] != 0
    fw_head = np.frombuffer(bytes(h4.mu.mem_read(st4['logits'], 1296)), dtype=np.int8)
    ref_head = af_ref.forward_q31_reference(af_ref.synth_int8_pixels(), c_model).reshape(-1)
    assert np.array_equal(fw_head, ref_head), (
        f'Logit mismatch vs Q31 ref: {int(np.count_nonzero(fw_head != ref_head))}/1296 differ'
    )
    ref_dec4 = af_ref.decode_q16_reference(ref_head, 1, c_model)
    assert st4['status'] == ref_dec4['status'] == AF_EMPTY
    assert st4['gate_q16'] == ref_dec4['gate_q16']
    tick_ui_refresh(h4)
    assert latest_switch_label(h4) == 'AF replay: No target'

    npz_path = base.ROOT / 'runs' / 'edge_student_v28_2_pchead_mix' / 'student_int8.npz'
    meta_path = base.ROOT / 'runs' / 'edge_student_v28_2_pchead_mix' / 'student_meta.json'
    if npz_path.is_file() and meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        z = np.load(npz_path)
        x_f = af_ref.synth_int8_pixels().astype(np.int64)
        act = meta['act_scales']
        for g in meta['layers']:
            k, s, idx = g['k'], g['stride'], g['idx']
            pad = k // 2
            w, b, m = z[f'w{idx}'], z[f'b{idx}'], float(z[f'm{idx}'])
            H, W, C = x_f.shape
            Ho, Wo = (H + 2 * pad - k) // s + 1, (W + 2 * pad - k) // s + 1
            if g['kind'] == 'dw':
                wk = w.reshape(C, k, k).astype(np.int64)
                xp = np.zeros((H + 2 * pad, W + 2 * pad, C), dtype=np.int64)
                xp[pad:pad + H, pad:pad + W] = x_f
                acc = np.broadcast_to(b[None, None, :], (Ho, Wo, C)).copy()
                for di in range(k):
                    for dj in range(k):
                        acc += xp[di:di + s * (Ho - 1) + 1:s, dj:dj + s * (Wo - 1) + 1:s, :] * wk[:, di, dj][None, None, :]
            else:
                acc = np.einsum('hwc,co->hwo', x_f, w.reshape(g['cout'], C).T.astype(np.int64)) + b[None, None, :]
            y = np.round(acc * m)
            x_f = np.clip(y, 0, min(127, int(round(6.0 / act[idx])))) if g['relu6'] else np.clip(y, -127, 127)
        max_fdiff = int(np.abs(fw_head.astype(np.int64) - x_f.reshape(-1).astype(np.int64)).max())
        assert max_fdiff == 0, f'Expected 1296/1296 match with student_int8.npz, got max|diff|={max_fdiff}'
    print(f'PASS  AF-T4 21-layer INT8 Thumb-2 forward: 1296/1296 exact match & capture-busy gate ({32 + rem_steps} slices)')

    # ---- AF-T5: Positive AF_HIT decode, tier filtering, and real validation photos ----
    val_dir = base.ROOT / '.local' / 'af_dataset' / 'yolo_v7c_t' / 'images' / 'val'
    val_cases = [
        (1, '1aea2f01ee4cd3d8.jpg', 'Aircraft'),
        (2, '192f02b9b061f2e2.jpg', 'Vehicle'),
        (3, '2501ce1daf566e7c.jpg', 'Vessel'),
    ]
    real_tested = 0
    if val_dir.is_dir():
        for mode, fname, label_name in val_cases:
            img_p = val_dir / fname
            if not img_p.is_file():
                continue
            px = af_ref.image_to_int8_pixels(img_p)
            h4.vfs['B:\\Z62AF.FRM'] = af_ref.pack_zaf1(px)
            assert h4.menu_pick_choice_row(3) == 0 and h4.menu_pick_choice_row(mode) == 0
            _, st_hit = run_af_until_done(h4, max_steps=600)
            ref_head_hit = af_ref.forward_q31_reference(px, c_model)
            ref_dec_hit = af_ref.decode_q16_reference(ref_head_hit, mode, c_model)
            assert st_hit['status'] == AF_HIT == ref_dec_hit['status'], f'{label_name} expected AF_HIT, got {st_hit}'
            assert st_hit['xy0'] == ref_dec_hit['xy0'] and st_hit['xy1'] == ref_dec_hit['xy1']
            assert st_hit['gate_q16'] == ref_dec_hit['gate_q16']
            x0, y0 = st_hit['xy0'] & 0xFFFF, st_hit['xy0'] >> 16
            x1, y1 = st_hit['xy1'] & 0xFFFF, st_hit['xy1'] >> 16
            assert 0 <= x0 < x1 <= 192 and 0 <= y0 < y1 <= 192
            tick_ui_refresh(h4)
            assert latest_switch_label(h4) == 'AF replay: Target found'
            real_tested += 1

    # Also verify Off reset clears label cleanly back to "AF replay: Off"
    assert h4.menu_pick_choice_row(3) == 0 and h4.menu_pick_choice_row(0) == 0
    _, st_off = read_af_state(h4)
    assert (st_off['request'] & 3) == 0
    assert latest_switch_label(h4) == 'AF replay: Off'
    assert not h4.faults
    print(f'PASS  AF-T5 Positive AF_HIT box decode (real_photos={real_tested}) & Off reset verified')

    # ---- AF-T6: Step 1 13-slot RAM hook install + Mode 0 (Off) 100% stock pass-through ----
    h6 = base.Z62Harness(mas, img, bss_sz, entry, rel)
    env6 = setup_af_live_env(h6, mas)
    assert h6.boot() == 0 and not h6.faults
    h6.step_worker(1, dt_ms=60)  # triggers af_live_install()
    lv6 = read_af_live(h6)
    assert lv6['magic'] == 0x314C4641 and lv6['version'] == 1 and lv6['cfg_status'] == 0
    assert lv6['hooked_mask'] == 0x1FFF, f'Expected all 13 AF slots hooked (0x1FFF), got {lv6["hooked_mask"]:#x}'

    # Fire #0x201 LiveView merge slot (`0xC186BCD4`, idx=2), pub slot (`0xC186BEEC`, idx=8),
    # TRACK_STEP_202, and WIDE_DISPLAY_DRAW_SLOT while mode == Off
    env6['populate_native_face']()
    merge_cb2 = struct.unpack('<I', h6.mu.mem_read(FDSV_SLOTS[2], 4))[0]
    pub_cb8 = struct.unpack('<I', h6.mu.mem_read(FDSV_SLOTS[8], 4))[0]
    assert base.LOAD_ADDR <= (merge_cb2 & ~1) < base.LOAD_ADDR + len(img)
    assert base.LOAD_ADDR <= (pub_cb8 & ~1) < base.LOAD_ADDR + len(img)
    h6.call(merge_cb2, env6['job'])
    h6.call(pub_cb8, env6['job'])

    trk_cb = struct.unpack('<I', h6.mu.mem_read(TRACK_SLOTS[0], 4))[0]
    h6.call(trk_cb, env6['job'], 0, 0, 0)

    # Simulate LCD yellow face box (296x296 at (-148, -110)) through WIDE_DISPLAY_DRAW_SLOT
    h6.mu.mem_write(0xC1FA3BC0, struct.pack('<hhhhI', -148, -110, 296, 296, 0x02010200))
    h6.mu.mem_write(0xC1FA3DC8, b'\x01\x00\x00\x00')
    disp_cb = struct.unpack('<I', h6.mu.mem_read(DISP_SLOT, 4))[0]
    sp_save = base.STACK - 16
    h6.mu.mem_write(sp_save, struct.pack('<I', 1))  # 5th arg `display = 1`
    for reg_i, v in enumerate((0xC181A5E8, 0xC1FA3BC0, 0xC1FA3DC8, 1)):
        h6.mu.reg_write([base.UC_ARM_REG_R0, base.UC_ARM_REG_R1, base.UC_ARM_REG_R2, base.UC_ARM_REG_R3][reg_i], v)
    h6.mu.reg_write(base.UC_ARM_REG_SP, sp_save)
    h6.mu.reg_write(base.UC_ARM_REG_LR, base.RET | 1)
    h6.mu.emu_start(disp_cb | 1, base.RET, timeout=5_000_000, count=500_000)

    lv6 = read_af_live(h6)
    assert lv6['active_slot_mask'] == ((1 << 2) | (1 << 8))
    assert lv6['slot_hits'][2] == 1 and lv6['slot_hits'][8] == 1 and lv6['fdsv_calls'] == 1
    assert lv6['disp_hits'] == 1 and lv6['track_hits'] == (1, 0)
    assert lv6['img3b0_ptr'] == env6['y_buf'] and lv6['img3b0_geom'] == ((256 << 16) | 384)
    assert lv6['img3d8_p0'] == env6['uv_buf'] and lv6['img3d8_sample'] == (140 | (112 << 8) | (156 << 16) | (192 << 24))
    assert lv6['native_count'] == 1
    assert lv6['native_cx_cy'] == ((142 << 16) | 172) and lv6['native_w_h'] == ((160 << 16) | 160)
    assert lv6['injected_count'] == 0 and lv6['dropped_native'] == 0 and len(env6['pub_events']) == 0
    assert env6['merge_seen'][-1] == (0x3B, 1, env6['sim_faces'][0])
    assert not h6.faults
    print('PASS  AF-T6 13-slot 60Hz LiveView AF hook install & Mode 0 (Off) zero-mutation telemetry verified')

    # ---- AF-T7: Step 2 Live 384x256 NV12 -> 192x192 v28.2 inference + 18B & 0x041D0005 injection ----
    veh_jpg = val_dir / '192f02b9b061f2e2.jpg'
    if veh_jpg.is_file():
        try:
            import cv2
            bgr384 = cv2.resize(cv2.imread(str(veh_jpg), cv2.IMREAD_COLOR), (384, 256), interpolation=cv2.INTER_AREA)
        except ImportError:
            from PIL import Image
            rgb384 = np.asarray(Image.open(veh_jpg).convert('RGB').resize((384, 256), Image.Resampling.BOX), dtype=np.uint8)
            bgr384 = rgb384[:, :, ::-1]
        b_ch, g_ch, r_ch = bgr384[:, :, 0].astype(np.int32), bgr384[:, :, 1].astype(np.int32), bgr384[:, :, 2].astype(np.int32)
        y384 = np.clip((77 * r_ch + 150 * g_ch + 29 * b_ch + 128) >> 8, 0, 255).astype(np.uint8)
        b2 = (b_ch[0::2, 0::2] + b_ch[0::2, 1::2] + b_ch[1::2, 0::2] + b_ch[1::2, 1::2] + 2) >> 2
        g2 = (g_ch[0::2, 0::2] + g_ch[0::2, 1::2] + g_ch[1::2, 0::2] + g_ch[1::2, 1::2] + 2) >> 2
        r2 = (r_ch[0::2, 0::2] + r_ch[0::2, 1::2] + r_ch[1::2, 0::2] + r_ch[1::2, 1::2] + 2) >> 2
        cb128 = np.clip(((-43 * r2 - 85 * g2 + 128 * b2 + 128) >> 8) + 128, 0, 255).astype(np.uint8)
        cr128 = np.clip(((128 * r2 - 107 * g2 - 21 * b2 + 128) >> 8) + 128, 0, 255).astype(np.uint8)
        uv384 = np.empty((128, 384), dtype=np.uint8)
        uv384[:, 0::2] = cb128
        uv384[:, 1::2] = cr128
    else:
        y384 = np.fromfunction(lambda y, x: ((x * 5 + y * 9) % 256), (256, 384), dtype=int).astype(np.uint8)
        uv384 = np.full((128, 384), 128, dtype=np.uint8)
    h6.mu.mem_write(env6['y_buf'], y384.tobytes())
    h6.mu.mem_write(env6['uv_buf'], uv384.tobytes())

    # Select Vehicle (mode=2) without any B:\Z62AF.FRM on card -> enters continuous LiveView loop!
    assert h6.open_setup_precap_menu() == 0
    assert h6.menu_pick_choice_row(3) == 0 and h6.menu_pick_choice_row(2) == 0
    _, st7_init = run_af_until_done(h6, max_steps=5)
    assert st7_init['status'] == AF_MISSING

    # Trigger one 60 Hz merge frame so af_replay_worker sees fdsv_calls advance and requests AF_LV_WANT
    env6['populate_native_face']()
    h6.call(merge_cb2, env6['job'])
    h6.step_af_worker(1, dt_ms=5)
    assert read_af_live(h6)['frame_state'] == 1, 'Expected AF_LV_WANT (1)'

    # Next 60 Hz merge frame samples 384x256 NV12 -> 192x192x3 (`AF_LV_WANT -> AF_LV_READY`)
    env6['populate_native_face']()
    h6.call(merge_cb2, env6['job'])
    lv7_grab = read_af_live(h6)
    assert lv7_grab['frame_state'] == 2 and lv7_grab['lv_frames_grabbed'] == 1

    # Step background worker until `lv_inferences == 1` (4 slices/turn => ~101 turns)
    for _ in range(130):
        h6.step_af_worker(1, dt_ms=1)
        lv7 = read_af_live(h6)
        if lv7['lv_inferences'] >= 1:
            break
    assert lv7['lv_inferences'] == 1, f'Live v28.2 did not finish: {lv7}'

    # Build exact Python NV12 -> 192x192x3 reference (including row 0 r0=r1 tag guard)
    u8_lut = np.clip(np.round(np.arange(256, dtype=np.float64) * 127.0 / 127.5 - 127.0), -127, 127).astype(np.int8)
    y_even = y384[0::2, :].copy()
    y_odd = y384[1::2, :]
    y_even[0, :] = y_odd[0, :]
    yv = ((y_even[:, 0::2].astype(np.int32) + y_even[:, 1::2].astype(np.int32) +
           y_odd[:, 0::2].astype(np.int32) + y_odd[:, 1::2].astype(np.int32) + 2) >> 2)
    cb = uv384[:, 0::2].astype(np.int32) - 128
    cr = uv384[:, 1::2].astype(np.int32) - 128
    b_rec = np.clip(yv + ((454 * cb + 128) >> 8), 0, 255)
    g_rec = np.clip(yv - ((88 * cb + 183 * cr + 128) >> 8), 0, 255)
    r_rec = np.clip(yv + ((359 * cr + 128) >> 8), 0, 255)
    ref_lv_in = np.full((192, 192, 3), -127, dtype=np.int8)
    ref_lv_in[32:160, :, 0] = u8_lut[b_rec]
    ref_lv_in[32:160, :, 1] = u8_lut[g_rec]
    ref_lv_in[32:160, :, 2] = u8_lut[r_rec]
    ref_lv_head = af_ref.forward_q31_reference(ref_lv_in, c_model)
    assert lv7['lv_gate_q16'] == af_ref.decode_q16_reference(ref_lv_head, 2, c_model)['gate_q16']

    if veh_jpg.is_file():
        assert lv7['lv_hits'] == 1 and lv7['box_valid'] == 2 and lv7['box_mode'] == 2
        fx0_exp = ((lv7['box_xy0'] & 0xFFFF) * 384) // 192
        fx1_exp = ((lv7['box_xy1'] & 0xFFFF) * 384) // 192
        fy0_exp = (((lv7['box_xy0'] >> 16) - 32) * 256) // 128
        fy1_exp = (((lv7['box_xy1'] >> 16) - 32) * 256) // 128
        iw_exp, ih_exp = fx1_exp - fx0_exp, fy1_exp - fy0_exp
        icx_exp, icy_exp = (fx0_exp + fx1_exp) // 2, (fy0_exp + fy1_exp) // 2

        env6['populate_native_face']()
        h6.call(merge_cb2, env6['job'])
        h6.call(pub_cb8, env6['job'])

        lv7_inj = read_af_live(h6)
        assert lv7_inj['injected_count'] == 1 and lv7_inj['dropped_native'] >= 1
        icx, icy = lv7_inj['injected_cx_cy'] & 0xFFFF, lv7_inj['injected_cx_cy'] >> 16
        iw, ih = lv7_inj['injected_w_h'] & 0xFFFF, lv7_inj['injected_w_h'] >> 16
        assert (icx, icy, iw, ih) == (icx_exp, icy_exp, iw_exp, ih_exp)
        # Verify stock 0x10273051 saw our injected 18 B vehicle box in `job + 0x1C4`
        assert env6['merge_seen'][-1] == (0x21, 1, (icx, icy, iw, ih, 0, 0, 850, 1, 2))
        # Verify 0x041D0005 AF-servo callback received exact 28 B `(x0, y0, w, h)` packet & 0xC23E7D18 mirror
        assert len(env6['pub_events']) == 1
        ev_code, pkt = env6['pub_events'][-1]
        assert ev_code == 0x041D0005
        assert pkt == (0x8102, 384, 256, 1, 0, icx - iw // 2, icy - ih // 2, iw, ih, 0, 2)
        mirror = struct.unpack('<IHHIHHHHHHi', h6.mu.mem_read(0xC23E7D18, 28))
        assert mirror == pkt
    assert not h6.faults
    print('PASS  AF-T7 Live 384x256 NV12->192x192 v28.2 inference, job+0x1C4 & 0x041D0005 injection verified')

    # ---- AF-T8: Fail-Closed `B:\Z62AF.CFG` (Invariant I2) ----
    import zlib
    raw=b'\xef\xbb\xbfcolor_src=1\ninject=0\n# final line\n'
    checked=f'#Z22:{zlib.crc32(raw):08X}\n'.encode()+raw
    for fragment, expected in ((checked,1),(checked[:-2],2),(checked[:9],2)):
        cfg_case=base.Z62Harness(mas,img,bss_sz,entry,rel,vfs={'B:\\Z62AF.CFG':fragment})
        setup_af_live_env(cfg_case,mas)
        assert cfg_case.boot()==0
        cfg_case.step_worker(1,dt_ms=60)
        lv = read_af_live(cfg_case)
        assert lv['cfg_status']==expected and lv['color_src']==int(expected==1)
    print('PASS  remote AF CFG CRC, BOM and truncated input')
    # 8a: Out-of-range key AFTER valid `inject=0` must reject the ENTIRE file (0 partial mutations!)
    h8a = base.Z62Harness(mas, img, bss_sz, entry, rel,
                          vfs={'B:\\Z62AF.CFG': b'inject=0\nscore=9999\n', 'B:\\Z62AF.FRM': valid_synth_frm})
    env8a = setup_af_live_env(h8a, mas)
    assert h8a.boot() == 0
    h8a.step_worker(1, dt_ms=60)
    lv8a = read_af_live(h8a)
    assert lv8a['cfg_status'] == 4, f'Expected AF_CFG_ERR_RANGE (4), got {lv8a["cfg_status"]}'
    assert h8a.open_setup_precap_menu() == 0
    assert h8a.menu_pick_choice_row(3) == 0 and h8a.menu_pick_choice_row(2) == 0
    env8a['populate_native_face']()
    h8a.call(struct.unpack('<I', h8a.mu.mem_read(FDSV_SLOTS[2], 4))[0], env8a['job'])
    assert read_af_live(h8a)['dropped_native'] == 1, 'Fail-Closed violated: partial inject=0 took effect!'

    # 8b: Valid UTF-8 BOM `B:\Z62AF.CFG` (`inject=0`, `score=910`, `color_src=1`) applies cleanly
    h8b = base.Z62Harness(mas, img, bss_sz, entry, rel,
                          vfs={'B:\\Z62AF.CFG': b'\xef\xbb\xbf# telemetry-only\ninject=0\nscore=910\ncolor_src=1\n'})
    env8b = setup_af_live_env(h8b, mas)
    assert h8b.boot() == 0
    h8b.step_worker(1, dt_ms=60)
    lv8b = read_af_live(h8b)
    assert lv8b['cfg_status'] == 1 and lv8b['color_src'] == 1
    assert h8b.open_setup_precap_menu() == 0
    assert h8b.menu_pick_choice_row(3) == 0 and h8b.menu_pick_choice_row(1) == 0
    _, _ = run_af_until_done(h8b, max_steps=5)
    m2_8b = struct.unpack('<I', h8b.mu.mem_read(FDSV_SLOTS[2], 4))[0]
    env8b['populate_native_face']()
    h8b.call(m2_8b, env8b['job'])
    h8b.step_af_worker(1, dt_ms=5)
    env8b['populate_native_face']()
    h8b.call(m2_8b, env8b['job'])
    lv8b_after = read_af_live(h8b)
    assert lv8b_after['lv_frames_grabbed'] == 1, 'color_src=1 NV21 grab failed'
    assert lv8b_after['dropped_native'] == 0 and lv8b_after['injected_count'] == 0
    assert not h8a.faults and not h8b.faults
    print('PASS  AF-T8 Fail-Closed B:\\Z62AF.CFG (0 partial writes on error + UTF-8 BOM color_src=1/inject=0) verified')

    # ---- AF-T9: Z 8-style Dual-Row LiveView AF OSD Overlay (AF-ON double-tap, cycle, commit, badge) ----
    h9 = base.Z62Harness(mas, img, bss_sz, entry, rel, vfs={})
    env9 = setup_af_live_env(h9, mas)
    h9.af_down = 0
    h9._stubs[0x1022ce22] = lambda: h9._ret(
        1 if (h9.mu.reg_read(base.UC_ARM_REG_R0) == 0x58 and h9.sw1_down) or
             (h9.mu.reg_read(base.UC_ARM_REG_R0) == 0x5a and h9.af_down) else 0
    )
    assert h9.boot() == 0
    assert h9.open_setup_precap_menu() == 0
    assert h9.menu_pick_choice_row(2) == 0 and h9.menu_pick_choice_row(0) == 0
    h9.step_worker(2, dt_ms=60)
    disp9 = struct.unpack('<I', h9.mu.mem_read(DISP_SLOT, 4))[0]

    def call_disp9():
        env9['osd_rects'] = []
        h9.mu.mem_write(0xC1FA3BC0, struct.pack('<hhhhI', -148, -110, 296, 296, 0x02010200))
        h9.mu.mem_write(0xC1FA3DC8, b'\x01' + b'\x00' * 31)
        sp_s = base.STACK - 16
        h9.mu.mem_write(sp_s, struct.pack('<I', 1))
        for ri, v in enumerate((0xC181A5E8, 0xC1FA3BC0, 0xC1FA3DC8, 1)):
            h9.mu.reg_write([base.UC_ARM_REG_R0, base.UC_ARM_REG_R1, base.UC_ARM_REG_R2, base.UC_ARM_REG_R3][ri], v)
        h9.mu.reg_write(base.UC_ARM_REG_SP, sp_s)
        h9.mu.reg_write(base.UC_ARM_REG_LR, base.RET | 1)
        h9.mu.emu_start(disp9 | 1, base.RET, timeout=5_000_000, count=500_000)
        return list(env9['osd_rects'])

    # Closed + Off mode => 0 OSD rects appended
    assert len(call_disp9()) == 0
    # Double-tap AF-ON (each tap 60ms down, 60ms up, gap 120ms <= 420ms) opens Z 8 dual-row HUD
    for _ in range(2):
        h9.af_down = 1
        h9.step_worker(1, dt_ms=60)
        h9.af_down = 0
        h9.step_worker(1, dt_ms=60)
    rects_open = call_disp9()
    assert 25 <= len(rects_open) <= 36, f'Expected Z8 dual-row HUD (25..36 cmds), got {len(rects_open)}'
    total_cnt = struct.unpack('<H', h9.mu.mem_read(0xC1FA3DC8 + 0x18, 2))[0]
    assert total_cnt <= 96, f'OSD cmd count {total_cnt} exceeded 96-cmd safety cap!'
    # Short-tap AF-ON 3 times: Off(0)->People(1)->Animals(2)->Aircraft(3)
    for _ in range(3):
        h9.af_down = 1
        h9.step_worker(1, dt_ms=60)
        h9.af_down = 0
        h9.step_worker(1, dt_ms=60)
    # Hold AF-ON (>= 450ms) commits Aircraft (mode=1) and closes HUD
    h9.af_down = 1
    h9.step_worker(1, dt_ms=60)
    h9.step_worker(1, dt_ms=500)
    h9.af_down = 0
    h9.step_worker(2, dt_ms=60)
    _, st9 = read_af_state(h9)
    assert (st9['request'] & 3) == 1, f'Expected Aircraft mode (1) after Z8 UI commit, got {st9}'
    # Closed + Aircraft active => compact 3-cmd corner badge
    rects_badge = call_disp9()
    assert len(rects_badge) == 3, f'Expected 3-cmd corner badge, got {len(rects_badge)}'
    # Simulate live-verified `i -> AF-area mode` (0xC1821B4C=3, 0xC202C0EC=0x0115) -> exit to LiveView (0) => auto-opens Z8 HUD!
    h9.mu.mem_write(0xC1821B4C, struct.pack('<I', 3))
    h9.mu.mem_write(0xC202C0EC, struct.pack('<I', 0x0115))
    h9.step_worker(1, dt_ms=60)
    h9.mu.mem_write(0xC1821B4C, struct.pack('<I', 0))
    h9.step_worker(1, dt_ms=60)
    rects_imenu = call_disp9()
    assert 25 <= len(rects_imenu) <= 36, f'Expected i->AF-area exit to auto-open Z8 HUD, got {len(rects_imenu)}'
    assert not h9.faults
    print(f'PASS  AF-T9 Z8 dual-row LiveView HUD ({len(rects_open)} cmds <= 40, AF-ON + i->AF-area auto-open & badge) verified')

    print('\nALL 9 AF REPLAY & LIVE INJECTION UNICORN SUITES PASS')
    return 0


if __name__ == '__main__':
    sys.exit(main())
