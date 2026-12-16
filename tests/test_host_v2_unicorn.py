r"""Unicorn verification for Z62-Argus v2 host loader (0x12498300):
  H1  Clean-boot combo (MENU + OK) -> CLEAN_BOOT (12), zero hooks
  H2  Single-transaction FS_READ + A:\ (Slot 0 CFexpress/XQD) sideloading
  H3  Z62A NOR asset slot (0x12600000): valid CRC passes ptr+size, bad CRC -> 0,0
"""
from __future__ import annotations

import binascii
import os
import struct
import sys
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import *

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SDK_OK = 0x043a0080
RET = 0x30000000


def _load_host_mas_from_fw(fw_path: Path) -> bytes:
    # Keep unpublished firmware inputs out of the checkout.
    if os.environ.get("Z62_TEST_FIRMWARE_DIR"):
        fw_path = Path(os.environ["Z62_TEST_FIRMWARE_DIR"]) / fw_path.name
    if not fw_path.is_file():
        raise SystemExit("Set Z62_TEST_FIRMWARE_DIR to the local host firmware directory")
    env_root = os.environ.get('Z62_REPO_ROOT')
    if env_root and (Path(env_root) / 'decrypt_firmware.py').is_file():
        sys.path.insert(0, env_root)
        import decrypt_firmware as fw
        key = fw.load_key(os.environ.get('Z62_KEY_JSON', str(Path(env_root) / 'key.json')))
        plain = fw.decrypt(fw_path.read_bytes(), *key)
        body = plain[fw.HDR:]
        mods = fw.validate_firmware(memoryview(body))
        _, off, ln = next(m for m in mods if m[0] == 'eg1850_mas_01700')
        return bytes(body[off:off + ln - 2])
    raise SystemExit("Set Z62_REPO_ROOT to the directory containing decrypt_firmware.py")


def run_host_case(mas: bytes, *, files: dict[str, bytes], slots_ready: tuple[int, int],
                  keys_down: set[int], nor_blob: bytes | None = None, main_ret: int = 0,
                  app_mode: int = 3) -> dict:
    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    # Map ROM 0x10000000..0x13FFFFFF (64 MiB), DRAM 0xC0000000..0xC8000000 (128 MiB), RET page
    mu.mem_map(0x10000000, 0x04000000)
    mu.mem_write(0x10020000, mas)
    if nor_blob is not None:
        mu.mem_write(0x12600000, nor_blob)
    else:
        mu.mem_write(0x12600000, b'\xff' * 64)

    mu.mem_map(0xC0000000, 0x08000000)
    mu.mem_map(RET, 0x1000)

    # Enable VFP/CP15 basics if needed
    if 0x58 in keys_down and 0x5A in keys_down:
        mu.mem_write(0xc1818d80, struct.pack('<I', 0x8001))
    else:
        mu.mem_write(0xc1818d80, struct.pack('<I', 0))
    # App ready state at 0xc1811e50: app[0]=1, app[16]=app_mode, app[24]=2
    mu.mem_write(0xc1811e50 + 0, b'\x01')
    mu.mem_write(0xc1811e50 + 16, bytes([app_mode & 0xFF]))
    mu.mem_write(0xc1811e50 + 24, b'\x02')

    # Heap allocator & FS stubs
    heap = [0xC4000000]
    opened: dict[int, tuple[str, int]] = {}
    fs_reads: list[tuple[str, int]] = []
    api_seen: list[tuple[int, int, int, int]] = []
    slot_objs = {0: 0xC1001000, 1: 0xC1002000}

    def read_cstr(addr: int) -> str:
        raw = mu.mem_read(addr, 64)
        return raw.split(b'\x00', 1)[0].decode('ascii', 'replace')

    # Stub addresses used by host.c
    STUBS = {
        0x1034c1f0,  # allocate(size, align)
        0x1034c23e,  # release(p)
        0x103dec94,  # delay(ticks)
        0x1034bde8,  # invalidate(p, n)
        0x104e3238,  # init_sub
        0x103d655a,  # get_task_desc
        0x103debc6,  # create_task(s, entry, desc)
        0x1035c986,  # start_task(s)
        0x101045f0,  # tk_ext_tsk
        0x1050c050,  # slot_get(idx)
        0x1049853c,  # slot_ready(slot, 0, &ready, &answered)
        0x104d67a4,  # fs_init(file, path)
        0x104d67a8,  # fs_open_rd(file, 0, 0)
        0x104d6926,  # fs_read(file, req, cap, &actual)
        0x104d6834,  # fs_close_rd(file)
        0x1022ce22,  # key_pressed(code)
    }

    worker_entry = [0]
    task_struct = [0]

    def hook_code(uc: Uc, addr: int, size: int, _ud):
        if addr == RET:
            uc.emu_stop()
            return
        if addr == 0xC4000000 + 0x100:  # not used; dynamic module calls handled below
            return
        if addr in STUBS:
            lr = uc.reg_read(UC_ARM_REG_LR)
            r0 = uc.reg_read(UC_ARM_REG_R0)
            r1 = uc.reg_read(UC_ARM_REG_R1)
            r2 = uc.reg_read(UC_ARM_REG_R2)
            r3 = uc.reg_read(UC_ARM_REG_R3)
            ret_val = 0
            if addr == 0x1034c1f0:  # allocate
                p = heap[0]
                heap[0] = (p + r0 + 63) & ~63
                ret_val = p
            elif addr == 0x103d655a:  # task_desc
                uc.mem_write(0xC1003000, bytes(28))
                ret_val = 0xC1003000
            elif addr == 0x103debc6:  # create_task(s, fn, desc)
                task_struct[0] = r0
                worker_entry[0] = r1
                uc.mem_write(r0, struct.pack('<I', 1))
                ret_val = 1
            elif addr == 0x101045f0:  # tk_ext_tsk -> stop worker
                uc.emu_stop()
                return
            elif addr == 0x1050c050:
                ret_val = slot_objs.get(r0, 0)
            elif addr == 0x1049853c:
                idx = 0 if r0 == slot_objs[0] else 1
                uc.mem_write(r2, struct.pack('<I', slots_ready[idx]))
                uc.mem_write(r3, struct.pack('<I', 1))
                ret_val = SDK_OK
            elif addr == 0x104d67a4:  # fs_init
                uc.mem_write(r0, struct.pack('<I', r1))
            elif addr == 0x104d67a8:  # fs_open_rd
                p_addr = struct.unpack('<I', uc.mem_read(r0, 4))[0]
                path = read_cstr(p_addr)
                if path in files:
                    opened[r0] = (path, 0)
                    uc.mem_write(r0 + 24, struct.pack('<II', len(files[path]), 0))
                    ret_val = SDK_OK
                else:
                    ret_val = 0x043a0084
            elif addr == 0x104d6926:  # fs_read
                path, off = opened[r0]
                _kind, buf, cap = struct.unpack('<III', uc.mem_read(r1, 12))
                data = files[path]
                rem = len(data) - off
                n = min(rem, cap - 1 if off + cap > len(data) else cap)
                uc.mem_write(buf, data[off:off + n])
                opened[r0] = (path, off + n)
                fs_reads.append((path, n))
                uc.mem_write(r3, struct.pack('<I', n))
                ret_val = SDK_OK
            elif addr == 0x104d6834:  # fs_close_rd
                opened.pop(r0, None)
                ret_val = SDK_OK
            elif addr == 0x1022ce22:  # key_pressed
                ret_val = 1 if r0 in keys_down else 0

            uc.reg_write(UC_ARM_REG_R0, ret_val)
            uc.reg_write(UC_ARM_REG_PC, lr)
            return

        # Intercept module entry call (in allocated heap >= 0xC4000000)
        if addr >= 0xC4000000:
            assert uc.mem_read(0xc18aedb4,4)==bytes(4), "callback published before entry returned"
            r0 = uc.reg_read(UC_ARM_REG_R0)
            vals = struct.unpack('<7I', uc.mem_read(r0, 28))
            api_seen.append(vals)
            lr = uc.reg_read(UC_ARM_REG_LR)
            uc.reg_write(UC_ARM_REG_R0, main_ret)
            uc.reg_write(UC_ARM_REG_PC, lr)

    mu.hook_add(UC_HOOK_CODE, hook_code)

    # Call extension_boot (from manifest/symbol or read bl at 0x12498300+...)
    # Find extension_boot via host.c anchor setup: call 0x12498301 (extension_init_hook) -> no, call extension_boot
    # Wait: extension_init_hook at 0x12498300 calls 0x1035d32b then extension_boot. Let's stub 0x1035d32a too!
    STUBS.add(0x1035d32a)
    # Better: call extension_boot directly? We can just run 0x12498301? No, it ends with ldr pc,=0x1045064b!
    # So stop if addr == 0x1045064a!
    STUBS.add(0x1045064a)

    # Actually let's hook 0x1045064a to stop
    def hook_boot_ret(uc: Uc, addr: int, _size: int, _ud):
        if addr == 0x1045064a:
            uc.emu_stop()
    mu.hook_add(UC_HOOK_CODE, hook_boot_ret, begin=0x1045064a, end=0x1045064c)

    sp = 0xC4580000
    mu.reg_write(UC_ARM_REG_SP, sp)
    mu.reg_write(UC_ARM_REG_LR, RET | 1)
    mu.emu_start(0x12498301, 0x1045064a, timeout=2_000_000)

    assert worker_entry[0] != 0, 'extension_boot did not create worker task'
    mu.reg_write(UC_ARM_REG_SP, sp)
    mu.reg_write(UC_ARM_REG_R0, task_struct[0])
    mu.reg_write(UC_ARM_REG_LR, RET | 1)
    mu.emu_start(worker_entry[0] | 1, RET, timeout=5_000_000)

    st = struct.unpack('<8I5I14I2I8I', mu.mem_read(task_struct[0], 148))
    ch_slot = struct.unpack('<I', mu.mem_read(0xC18AEDB4, 4))[0]
    return {
        'image': st[8],
        'mem_size': st[9],
        'last_status': st[10],
        'last_result': st[11],
        'boot_drive': st[26],
        'nor_asset_size': st[27],
        'diag': st[28:36],
        'ch_slot': ch_slot,
        'fs_reads': fs_reads,
        'api_seen': api_seen,
    }


def make_dummy_z62m(abi: int = 1, chan_off: int = 0, chan_cnt: int = 0,
                    chan_blob: bytes = b'', fail_main: bool = False) -> bytes:
    # Minimal valid Z62M module (64 B header + 64+ B code/channel)
    # z62_main: movs r0, #0 (or #1); bx lr
    code = (b'\x01\x20\x70\x47' if fail_main else b'\x00\x20\x70\x47')
    if chan_blob:
        code = code.ljust(chan_off, b'\x00') + chan_blob
    img_len = ((len(code) + 63) // 64) * 64
    img = code.ljust(img_len, b'\x00')
    total = 64 + img_len
    hdr = bytearray(struct.pack('<11I', 0x4D32365A, abi, 0x01700062, total, img_len, 0, 0, 0, 0, chan_off, chan_cnt) + bytes(20))
    raw = bytearray(hdr + img)
    crc = binascii.crc32(raw) & 0xFFFFFFFF
    struct.pack_into('<I', raw, 32, crc)
    return bytes(raw)


def main() -> int:
    fw_path = ROOT / 'artifacts' / 'Z6_2_0170_sdhost.bin'
    mas = _load_host_mas_from_fw(fw_path)
    z62m = make_dummy_z62m()

    # H1: Clean-boot combo (MENU + OK via 0xC1818D80) skips loading even with A:\Z62APP.BIN present
    r1 = run_host_case(mas, files={'A:\\Z62APP.BIN': z62m}, slots_ready=(1, 1), keys_down={0x58, 0x5A})
    assert r1['last_status'] == 12 and r1['image'] == 0 and not r1['fs_reads'], f'H1 failed: {r1}'
    print(f'PASS  H1  clean-boot combo (MENU+OK @ 0xC1818D80) -> status={r1["last_status"]} (CLEAN_BOOT), reads=0')

    # H2: Single-transaction read from A:\ (Slot 0 CFexpress/XQD)
    big_z62m = ROOT / 'artifacts' / 'Z62APP.BIN'
    mod_bytes = big_z62m.read_bytes()
    r2 = run_host_case(mas, files={'A:\\Z62APP.BIN': mod_bytes}, slots_ready=(1, 0), keys_down=set())
    assert r2['last_status'] == 11 and r2['boot_drive'] == ord('A'), f'H2 status/drive failed: {r2}'
    assert len(r2['fs_reads']) == 1 and r2['fs_reads'][0] == ('A:\\Z62APP.BIN', len(mod_bytes)), f'H2 reads: {r2["fs_reads"]}'
    assert r2['api_seen'][0][4] == ord('A') and r2['api_seen'][0][5] == 0, f'H2 api: {r2["api_seen"]}'
    print(f'PASS  H2  A:\\ CFexpress single-transaction read ({len(mod_bytes)} B in 1 FS_READ), drive=A')

    # H3: Z62A NOR asset slot (valid CRC -> passes VA+size; bad CRC -> 0,0)
    payload = b'USER_CUSTOM_NOR_ASSET_V1_' + bytes(range(256))
    pcrc = binascii.crc32(payload) & 0xFFFFFFFF
    hpfx = struct.pack('<IIIII', 0x4132365A, 1, len(payload), 0x1234, pcrc)
    hcrc = binascii.crc32(hpfx) & 0xFFFFFFFF
    z62a = hpfx + struct.pack('<I', hcrc) + bytes(40) + payload
    r3 = run_host_case(mas, files={'B:\\Z62APP.BIN': z62m}, slots_ready=(0, 1), keys_down=set(), nor_blob=z62a)
    assert r3['last_status'] == 11 and r3['boot_drive'] == ord('B'), f'H3a failed: {r3}'
    assert r3['api_seen'][0][5] == 0x12600040 and r3['api_seen'][0][6] == len(payload), f'H3a api: {r3["api_seen"]}'

    bad_z62a = bytearray(z62a)
    bad_z62a[-1] ^= 0xFF
    r3b = run_host_case(mas, files={'B:\\Z62APP.BIN': z62m}, slots_ready=(0, 1), keys_down=set(), nor_blob=bytes(bad_z62a))
    assert r3b['last_status'] == 11 and r3b['api_seen'][0][5] == 0 and r3b['api_seen'][0][6] == 0, f'H3b failed: {r3b}'
    print(f'PASS  H3  Z62A NOR asset slot: valid -> 0x12600040 ({len(payload)} B), bad CRC -> fail-closed (0, 0)')

    # H4-H6: real CLI paired with compiled PTP handlers.
    from test_push22 import run_push_tests
    run_push_tests(mas,z62m)

    # H7: 0x102C3D36 JPEG gate pass-through when Z62_CH_SLOT == 0
    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    mu.mem_map(0x10000000, 0x04000000)
    mu.mem_write(0x10020000, mas)
    mu.mem_map(0xC0000000, 0x08000000)
    mu.mem_write(0xC18AEDB4, struct.pack('<I', 0))
    mu.mem_write(0xC4000000 + 0x4f4, struct.pack('<I', 0xC4001000))
    mu.mem_write(0xC4001000 + 0xe0, struct.pack('<I', 2))

    mu.mem_map(RET, 0x1000)
    def run_gate(r0_val: int, desc_kind: int = 2) -> tuple[int, int]:
        sp = 0xC4580000
        mu.mem_write(sp, struct.pack('<4I', 0x41, 0x51, 0x61, RET | 1))
        mu.mem_write(0xC40010e0, struct.pack('<I', desc_kind))
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_R0, r0_val)
        mu.reg_write(UC_ARM_REG_R4, 0xC4000000)
        mu.reg_write(UC_ARM_REG_LR, 0x102C3D01)
        seen = []
        def stop_hook(uc: Uc, addr: int, _sz: int, _ud):
            if addr in (0x102C3D44, 0x102C3E08, 0x102C3D46, RET):
                seen.append((addr, uc.reg_read(UC_ARM_REG_CPSR) & 32, uc.reg_read(UC_ARM_REG_SP)))
            if addr in (RET, 0x102C3D46):
                uc.emu_stop()
        h_id = mu.hook_add(UC_HOOK_CODE, stop_hook)
        try:
            mu.emu_start(0x102C3D37, 0xFFFFFFFF, timeout=500_000, count=100)
        finally:
            mu.hook_del(h_id)
        escape = not r0_val or desc_kind == 1
        expected = [(0x102C3E08, 32, sp), (RET, 32, sp+16)] if escape else [
            (0x102C3D44, 32, sp), (0x102C3D46, 32, sp)]
        assert seen == expected, (seen, expected)
        if escape:
            assert mu.reg_read(UC_ARM_REG_R0) == 0 and mu.reg_read(UC_ARM_REG_R4) == 0x41
        else:
            assert mu.reg_read(UC_ARM_REG_R0) == 0xC4001000 and mu.reg_read(UC_ARM_REG_R1) == desc_kind
        return seen[0][0], seen[0][2]

    run_gate(0)
    run_gate(7, 1)
    run_gate(7, 2)
    print('PASS  H7 Thumb state, stack, original branch and return verified on all three inputs')

    # H8: ABI v2 module with Z62C channel table sets Z62_CH_SLOT and invokes callback
    # Callback at offset 16: return immediately (bx lr = 0x4770), plus Z62C table at offset 32
    cb_off = 16
    z62c = struct.pack('<5I', 0x4332365A, 1, 1, 1, cb_off)
    v2_mod = bytearray(make_dummy_z62m(abi=2, chan_off=32, chan_cnt=1, chan_blob=z62c))
    v2_mod[64 + cb_off:64 + cb_off + 2] = b'\x70\x47'
    struct.pack_into('<I', v2_mod, 32, 0)
    struct.pack_into('<I', v2_mod, 32, binascii.crc32(v2_mod) & 0xFFFFFFFF)

    # Check host loader sets Z62_CH_SLOT to image + cb_off + 1
    r8 = run_host_case(mas, files={'B:\\Z62APP.BIN': bytes(v2_mod)}, slots_ready=(0, 1), keys_down=set())
    assert r8['last_status'] == 11 and r8['ch_slot'] == r8['image'] + cb_off + 1, f'H8 load failed: {r8}'
    # Also test gate with non-zero Z62_CH_SLOT pointing to Thumb bx lr in DRAM
    mu.mem_write(0xC4002000, b'\x70\x47')  # bx lr
    mu.mem_write(0xC18AEDB4, struct.pack('<I', 0xC4002001))
    cb_hits = [0]
    def cb_watch(_uc: Uc, addr: int, _sz: int, _ud):
        if addr == 0xC4002000:
            cb_hits[0] += 1
            r0 = _uc.reg_read(UC_ARM_REG_R0)
            r1 = _uc.reg_read(UC_ARM_REG_R1)
            pkt = struct.unpack('<7I', _uc.mem_read(r0, 28))
            assert r1 == 0xC4000000 and pkt[0] == 7 and pkt[4] == 0xC4000000 and pkt[5] == 0xC4002001
    hw = mu.hook_add(UC_HOOK_CODE, cb_watch, begin=0xC4002000, end=0xC4002002)
    pc_res2, sp3 = run_gate(7)
    mu.hook_del(hw)
    assert cb_hits[0] == 1 and pc_res2 == 0x102C3D44 and sp3 == 0xC4580000
    print('PASS  H8  ABI v2 Z62C channel sets Z62_CH_SLOT & gate invokes callback with z62_jpeg_pre')

    # H9: Malformed Z62C channel table is ignored gracefully (loads OK, slot=0)
    bad_z62c = struct.pack('<5I', 0xDEADBEEF, 1, 1, 1, cb_off)
    v2_bad_ch = make_dummy_z62m(abi=2, chan_off=32, chan_cnt=1, chan_blob=bad_z62c)
    r9 = run_host_case(mas, files={'B:\\Z62APP.BIN': v2_bad_ch}, slots_ready=(0, 1), keys_down=set())
    assert r9['last_status'] == 11 and r9['ch_slot'] == 0, f'H9 failed: {r9}'
    print('PASS  H9  malformed Z62C channel ignored gracefully (status=11 LOADED, slot=0)')

    # H10: Failed v2 module (z62_main != 0) clears Z62_CH_SLOT back to 0
    v2_fail = make_dummy_z62m(abi=2, chan_off=32, chan_cnt=1, chan_blob=z62c, fail_main=True)
    r10 = run_host_case(mas, files={'B:\\Z62APP.BIN': v2_fail}, slots_ready=(0, 1), keys_down=set(), main_ret=2)
    assert r10['last_status'] == 10 and r10['ch_slot'] == 0, f'H10 failed: {r10}'
    print('PASS  H10 failed v2 module returns MODULE_FAILED (10) & clears slot to 0')

    # H11: Z6DG diagnostics & scatter-zeroing stale ANCHOR (0xC18AEDB4..0xC18AEDBF)
    assert r8['diag'][0] == 0x4744365A and r8['diag'][1] == 1 and r8['diag'][2] == 7 and r8['diag'][3] == 0, f'H11a diag: {r8["diag"]}'
    assert r10['diag'][0] == 0x4744365A and r10['diag'][2] == 8 and r10['diag'][3] == 6, f'H11b diag: {r10["diag"]}'

    for off in [0x14030,0x140c0]:
     src,dest,length,fn=struct.unpack_from('<4I',mas,off)
     print('entry',hex(off),'src',hex(src),'dst',hex(dest),'size',hex(length),'handler',hex(fn))
     assert (dest,length)=={0x14030:(0xc6100000,0x7c478), 0x140c0:(0xc18aedb4,0x1298a9c)}[off]
     assert fn==0x10020088
     u=Uc(UC_ARCH_ARM,UC_MODE_THUMB)
     u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A9)
     u.mem_map(0x10000000,0x4000000)
     u.mem_write(0x10020000,mas)
     u.mem_map(0xc0000000,0x8000000)
     u.mem_write(dest-4,b'\xa5'*(length+8))
     # Run dispatcher with one real entry, stop at next-entry check
     u.reg_write(UC_ARM_REG_R10,0x10020000+off)
     u.reg_write(UC_ARM_REG_R11,0x10020000+off+16)
     u.emu_start(0x1002004f,0x10020046,timeout=5000000)
     print(hex(u.reg_read(UC_ARM_REG_PC)),u.mem_read(dest,12).hex(),u.mem_read(dest-4,4).hex(),u.mem_read(dest+length,4).hex())
     assert u.reg_read(UC_ARM_REG_PC)==0x10020046
     assert u.mem_read(dest,length)==bytes(length)
     assert u.mem_read(dest-4,4)==u.mem_read(dest+length,4)==b'\xa5'*4
     print('PASS',length,'bytes cleared, 4-byte guards intact')
    print("PASS  H11 two real scatter entries, diagnostics and guard words")

    # H12: Relaxed 0xC1811E50 gate (USB/MTP mode app[16]==1 immediate, app[16]==0 after 2s)
    r12a = run_host_case(mas, files={'B:\\Z62APP.BIN': z62m}, slots_ready=(0, 1), keys_down=set(), app_mode=1)
    assert r12a['last_status'] == 11 and r12a['diag'][4] == 1, f'H12a failed: {r12a}'
    r12b = run_host_case(mas, files={'B:\\Z62APP.BIN': z62m}, slots_ready=(0, 1), keys_down=set(), app_mode=0)
    assert r12b['last_status'] == 11 and r12b['diag'][4] == 101, f'H12b failed: {r12b}'
    print(f'PASS  H12 relaxed app gate: app[16]=1 -> attempt=1 LOADED; app[16]=0 -> attempt=101 LOADED')

    # H13: legacy embedded module flags cannot bypass card-only boot.
    for flags in (1, 3):
        nor_pfx = struct.pack('<IIIII', 0x4132365A, 1, len(z62m), flags, binascii.crc32(z62m))
        blob = nor_pfx + struct.pack('<I', binascii.crc32(nor_pfx)) + bytes(40) + z62m
        for keys, slots, files, expected in [
            (set(), (0,0), {}, 1), (set(), (1,1), {}, 2), ({0x58,0x5A}, (0,0), {}, 12),
            (set(), (0,1), {'B:\\Z62APP.BIN': z62m[:-1]+b'\x01'}, 8),
            (set(), (0,1), {'B:\\Z62APP.BIN': z62m}, 11)]:
            r = run_host_case(mas, files=files, slots_ready=slots, keys_down=keys, nor_blob=blob)
            assert r['last_status'] == expected and r['boot_drive'] != ord('N'), r
            if expected != 11:
                assert not r['image'] and not r['ch_slot'] and not r['api_seen'], r
            else:
                assert r['api_seen'][0][4:7] == (ord('B'), 0, 0)
    print('PASS  H13 legacy NOR flags 1/3 inert, no card, missing/bad/good module, clean boot')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
