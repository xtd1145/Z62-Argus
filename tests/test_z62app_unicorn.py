r"""Comprehensive Unicorn ARM Thumb-2 hardware-accurate regression suite for Z62APP.BIN V3.

Executes the actual compiled dist/precapture/Z62APP.BIN against the real Nikon Z 6II
C 1.70 master ROM (eg1850_mas_01700, including real 0x104f1b71 component_id,
0x104f1b1d part_info, 0x1050c19f/a5 DCF ID validators, and AF SDK relocation) across:
  T1   Z62M header, ABI, target (0x01700062), and CRC32 valid
  T2-4 Cold boot without CFG -> hooks 11 slots, installs 44-row Setup Menu ("Pre-capture"),
       publishes V3 telemetry (RING_SLOTS=64, 544 MiB combined RAW+JPEG cap)
  T5   Fail-open safety when any native slot mismatches (returns 2, 0 slots touched)
  T6   Dual-record CRC on-card persistence (B:\Z62APP.CFG & B:\Z62APP.CF2 alternating writes,
       readback verification, corrupted-record power-loss fallback, and cold-boot restore;
       boot_source covers slot A / slot B / odd-seq-B fallback / defaults)
  T7   RAW (NEF 4-part TIFF) + JPEG (6-part) same-DCF-number pair assembly, separate
       Pool 0x50 (RAW) & Pool 0x0f (JPEG) allocation, byte-exact card write & readback
  T8   Dual-Card Backup & RAW Primary (Slot 1) + JPEG Secondary (Slot 2) with independent
       per-slot DCF numbering and exposure-ordered 0x041f0002 playback notifications
  T9a  Late pre-trigger retention (7132, 7134 pre-SW2 -> SW2 -> 7133 late -> 7135 post:
       retains 7132, 7133, 7134 in exposure order + 7135, 8 files total, matching R70)
  T9b  RAW pool memory pressure -> evicts oldest exposure group #1 together, retains #2, #3, #4 (R68)
  T9c  Half-press cancel without full-press -> 0 card writes, all 4 DCF IDs rolled back via
       0x10509ce9, 0 leaked pool leases, followed by clean Round 2 capture (R38/R66)

Input bit order follows the native registrations 0..3 = half-down, full-down, full-up,
half-up (see input_dispatch in pre_capture.c), i.e. send_input(0)=SW1 down,
1=SW2 down, 2=SW2 up, 3=SW1 up.
"""
from __future__ import annotations

import binascii
import os
import struct
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_MEM_UNMAPPED, UC_HOOK_CODE
from unicorn.arm_const import *

HERE = Path(__file__).resolve().parent


def _resolve_test_paths() -> tuple[Path, Path, Path]:
    env_r = os.environ.get('Z62_REPO_ROOT')
    roots = ([Path(env_r).resolve()] if env_r else []) + [HERE.parents[1], *HERE.parents]
    repo_root = HERE.parents[1]
    for r in roots:
        if (r / 'all_modules' / 'Z6_2_0170' / 'eg1850_mas_01700').is_file():
            repo_root = r
            break
    mod_cand = HERE.parent / 'artifacts' / 'Z62APP.BIN'
    mod_path = mod_cand if mod_cand.is_file() else (repo_root / 'dist' / 'precapture' / 'Z62APP.BIN')
    return repo_root, repo_root / 'all_modules' / 'Z6_2_0170' / 'eg1850_mas_01700', mod_path


ROOT, STOCK_MAS, MOD_PATH = _resolve_test_paths()

BASE = 0x10020000
LOAD_ADDR = 0xC4000000
API_ADDR = 0xC4400000
SCRATCH = 0xC4600000
STACK = 0xC4580000
AF_STACK = 0xC4540000
RET = 0x30000000
TELEM = 0xC5EFFE80
TELEM_MAGIC = 0x5043365A
SDK_OK = 0x043a0080

SLOTS = {
    'STREAM_SLOT':            (0xc18694c8, 0x103bbbfb),
    'INPUT_SLOT':             (0xc23e3ef8, 0x10228b11),
    'FILE_SLOT':              (0xc239b388, 0x102c20af),
    'CARD_SLOT':              (0xc239b35c, 0x102c2347),
    'GUI_SLOT':               (0xc1821b6c, 0x104e9845),
    'REVIEW_SLOT':            (0xc1821b68, 0x104e9a79),
    'GUI_CAPTURE_SLOT':       (0xc1821b90, 0x104e9d07),
    'GUI_CAPTURE_OTHER_SLOT': (0xc1821bb4, 0x104e9d07),
    'FILE_STATE+0x14':        (0xc1864d94, 0x103cf819),
    'PEER_SLOT':              (0xc28f8d70, 0x104f14e9),
    'CARD_PEER_SLOT':         (0xc28ec730, 0x104f15e1),
    'IMAGE_SLOT':             (0xc1888a30, 0x106d627d),
}

HOOKED_NAMES = [
    'STREAM_SLOT', 'INPUT_SLOT', 'FILE_SLOT', 'CARD_SLOT', 'REVIEW_SLOT',
    'GUI_CAPTURE_SLOT', 'GUI_CAPTURE_OTHER_SLOT', 'FILE_STATE+0x14',
    'PEER_SLOT', 'CARD_PEER_SLOT', 'IMAGE_SLOT',
]

SETUP_PAGE     = 0xc2b9c6e8
CHOICE_PAGE    = 0xc2b9722c
Z62_SETUP_MENU = 0xc1853e24
STOCK_CHOICE   = 0xc185461c
LABEL_TBL      = 0xc2028884
FILE_STATE     = 0xc1864d80
INPUT_CBS      = 0xc23e3e94
POOL_BASE_TBL  = 0xc26a0c90


def make_dcf_id(medium: int, folder: int, file_no: int, fmt: int) -> int:
    return ((medium & 3) << 29) | ((folder & 0x3FF) << 19) | ((file_no & 0x3FFF) << 5) | (fmt & 0xF)


def parse_z62m(raw: bytes):
    h = struct.unpack_from('<16I', raw, 0)
    magic, abi, target, size, image_sz, bss_sz, entry, relocs, crc = h[:9]
    assert magic == 0x4D32365A, f'bad magic {magic:#x}'
    assert abi == 1 and target == 0x01700062 and size == len(raw)
    chk = bytearray(raw)
    chk[32:36] = b'\x00\x00\x00\x00'
    assert binascii.crc32(chk) == crc, 'CRC32 mismatch'
    img = raw[64:64 + image_sz]
    rel = list(struct.unpack_from(f'<{relocs}I', raw, 64 + image_sz))
    return img, bss_sz, entry, rel


class Z62Harness:
    def __init__(self, mas: bytes, img: bytes, bss_sz: int, entry: int, rel: list[int],
                 vfs: dict[str, bytes] | None = None, corrupt_slot: str | None = None,
                 card_mode: int = 1, raw_max_leases: int = 16):
        self.mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        self.img_len = len(img)
        self.bss_sz = bss_sz
        self.entry = entry
        self.vfs: dict[str, bytes] = dict(vfs or {})
        self.open_wr: dict[int, list] = {}
        self.next_fd = 10
        self.card_mode = card_mode
        self.raw_max_leases = raw_max_leases

        self.tick_ms = 10_000
        self.sw1_down = 0
        self.afon_down = 0
        self.dest_prop = 0
        self.worker_fn = 0
        self.af_worker_fn = 0
        self.spawned_tasks: list[tuple[int, int]] = []
        self.af_capture_calls = 0
        self.stop_stream_calls = 0
        self.af_accepted = 8

        self.active_leases: dict[int, dict[int, tuple[int, int, int]]] = {0x0f: {}, 0x50: {}, 0x00: {}}
        self.pool_peak: dict[int, int] = {0x0f: 0, 0x50: 0, 0x00: 0}
        self.lease_meta_ptr = 0xC4800000
        self.raw_buf_ptr = 0x82600000
        self.jpg_buf_ptr = 0xDD800000
        self.source_leases_freed: list[tuple[int, int]] = []
        self.rolled_back_ids: list[int] = []
        self.image_notices: list[int] = []
        self.dcf_objects: dict[int, dict] = {}
        self.next_obj_addr = 0xC4900000
        self.peer_unpack_fn = None
        self.fail_dcf_write_ids: set[int] = set()
        self.faults: list = []
        self.labels_set: list[tuple[int, str]] = []
        self.next_fixture_addr = 0xC4A00000

        self.mu.mem_map(0x10000000, 0x02600000)
        self.mu.mem_write(BASE, mas)
        self.mu.mem_map(0xC1800000, 0x04A00000)
        self.mu.mem_map(0x82500000, 0x02000000)
        self.mu.mem_map(0xDD700000, 0x01000000)
        self.mu.mem_map(RET, 0x2000)
        self.mu.mem_write(RET, b'\x70\x47')

        body = bytearray(img + b'\x00' * bss_sz)
        for off in rel:
            v = struct.unpack_from('<I', body, off)[0]
            struct.pack_into('<I', body, off, v + LOAD_ADDR)
        self.mu.mem_write(LOAD_ADDR, bytes(body))

        for nm, (slot, native) in SLOTS.items():
            val = (native ^ 0x100) if nm == corrupt_slot else native
            self.mu.mem_write(slot, struct.pack('<I', val))

        # Native input registrations 0..3 are half-down, full-down, full-up, half-up
        # (see pre_capture.c input_dispatch). send_input(bit) maps to this order.
        native_in = [0x1022a8ff, 0x1022a8d9, 0x1022a8a1, 0x1022a869]
        for idx, fn in enumerate(native_in):
            self.mu.mem_write(INPUT_CBS + idx * 4, struct.pack('<I', fn))

        self.mu.mem_write(0xc181d3cc, struct.pack('<I', 1))
        self.mu.mem_write(0xc181dabd, b'\x00')
        self.mu.mem_write(POOL_BASE_TBL + 0x50 * 4, struct.pack('<I', 0x82500000))
        self.mu.mem_write(POOL_BASE_TBL + 0x0f * 4, struct.pack('<I', 0xDD700000))

        self.mu.mem_write(SETUP_PAGE, struct.pack('<I', 0x01ed0002))
        self.mu.mem_write(SETUP_PAGE + 0x28, struct.pack('<I', Z62_SETUP_MENU))
        self.mu.mem_write(Z62_SETUP_MENU, struct.pack('<6I', 0x1002, 0x1188268c, 0x117c8a2c, 0x117d844c, 0x11816ecc, 0x8002b))
        self.mu.mem_write(STOCK_CHOICE, struct.pack('<6I', 0x9008, 0x118827bc, 0x117d23ac, 0x117da618, 0x118173a0, 0x20002))
        for s in range(255, 268):
            self.mu.mem_write(LABEL_TBL + s * 12 + 4, struct.pack('<I', 0xc2027f8d + (s - 255) * 0x33))

        self.mu.mem_write(API_ADDR, struct.pack('<IIII', 1, 16, 0x01700062, RET | 1))
        self.fake_desc = 0xC4400100
        self.mu.mem_write(self.fake_desc, b'\x01' + b'\x00' * 27)

        self.mu.hook_add(UC_HOOK_MEM_UNMAPPED,
                         lambda uc, a, addr, sz, val, u: u.append((a, hex(addr), sz)), self.faults)
        self._install_stubs()

    def _read_cstr(self, ptr: int, max_len: int = 64) -> str:
        return bytes(self.mu.mem_read(ptr, max_len)).split(b'\0', 1)[0].decode('utf-8', 'ignore')

    def _ret(self, r0: int | None = None):
        if r0 is not None:
            self.mu.reg_write(UC_ARM_REG_R0, r0 & 0xFFFFFFFF)
        self.mu.reg_write(UC_ARM_REG_PC, self.mu.reg_read(UC_ARM_REG_LR))

    def _install_stubs(self):
        stubs = {}
        stubs[0x106317d4] = lambda: self._ret(self.tick_ms)
        stubs[0x103dec94] = lambda: self.mu.emu_stop()
        stubs[0x1034bdac] = lambda: self._ret(0)
        stubs[0x1034bde8] = lambda: self._ret(0)
        stubs[0x103deb78] = lambda: self._ret(0)
        stubs[0x103deb5a] = lambda: self._ret(0)
        stubs[0x103c1950] = lambda: self._ret(0)
        stubs[0x103c1940] = lambda: self._ret(0)
        stubs[0x1035d374] = lambda: self._ret(0)

        stubs[0x103d655a] = lambda: self._ret(self.fake_desc)
        def _task_cre():
            ctrl = self.mu.reg_read(UC_ARM_REG_R0)
            fn = self.mu.reg_read(UC_ARM_REG_R1)
            tid = 7 + len(self.spawned_tasks)
            self.spawned_tasks.append((ctrl, fn))
            if not self.worker_fn:
                self.worker_fn = fn
            else:
                self.af_worker_fn = fn
            self.mu.mem_write(ctrl, struct.pack('<I', tid))
            self._ret(0)
        stubs[0x103debc6] = _task_cre
        stubs[0x1035c986] = lambda: self._ret(0)
        stubs[0x10620cce] = lambda: self._ret(CHOICE_PAGE)
        stubs[0x1063dd8a] = lambda: self._ret(0)
        stubs[0x106378a2] = lambda: self._ret(0)
        def _set_lbl():
            s = self._read_cstr(self.mu.reg_read(UC_ARM_REG_R0))
            slot = self.mu.reg_read(UC_ARM_REG_R1)
            self.labels_set.append((slot, s))
            self._ret(0)
        stubs[0x10639c5a] = _set_lbl

        stubs[0x104994aa] = lambda: self._ret(self.card_mode)
        stubs[0x1063f9e8] = lambda: self._ret(1 if self.mu.reg_read(UC_ARM_REG_R0) == 0x057a else 0)
        stubs[0x104d4a2e] = lambda: self._ret(0x8019)
        stubs[0x1022ce22] = lambda: self._ret(
            1 if self.mu.reg_read(UC_ARM_REG_R0) == 0x58 and self.sw1_down else
            self.sw1_down if self.mu.reg_read(UC_ARM_REG_R0) == 0x5a else
            (self.afon_down if self.mu.reg_read(UC_ARM_REG_R0) == 0x5c else 0)
        )
        stubs[0x103be144] = lambda: self._ret(0)
        stubs[0x1022ad38] = lambda: self._ret(0)
        stubs[0x1022ba50] = lambda: self._ret(1 if self.sw1_down else 0)
        stubs[0x1022c742] = lambda: self._ret(0)
        stubs[0x10229e58] = lambda: self._ret(1)
        stubs[0x103be0a4] = lambda: self._ret(2)
        stubs[0x1034c37e] = lambda: self._ret(self.dest_prop)
        def _set_dest():
            self.dest_prop = self.mu.reg_read(UC_ARM_REG_R1)
            self._ret(0)
        stubs[0x1034c36c] = _set_dest

        stubs[0x10228b10] = lambda: self._ret(0)
        stubs[0x103bbbfa] = lambda: self._ret(0)
        stubs[0x103cf818] = lambda: self._ret(0)
        stubs[0x104acc6a] = lambda: self._ret(0)
        stubs[0x104e9a78] = lambda: self._ret(0)
        stubs[0x104e9d06] = lambda: self._ret(0)
        stubs[0x102c2346] = lambda: self._ret(0)
        stubs[0x104f15e0] = lambda: self._ret(0)
        stubs[0x102c2110] = lambda: self._ret(0)
        def _image_native():
            ev = self.mu.reg_read(UC_ARM_REG_R0)
            arg = self.mu.reg_read(UC_ARM_REG_R1)
            if ev == 0x041f0002:
                fid = struct.unpack('<I', self.mu.mem_read(arg, 4))[0]
                self.image_notices.append(fid)
            self._ret(0)
        stubs[0x106d627c] = _image_native
        def _stop_stream():
            self.stop_stream_calls += 1
            self._ret(0)
        stubs[0x103bd0a6] = _stop_stream

        def _af_sdk_intercept():
            self.af_capture_calls += 1
            self.mu.mem_write(0xc1869318, struct.pack('<I', self.af_accepted))
            sp = self.mu.reg_read(UC_ARM_REG_SP) + 0x144
            regs = struct.unpack('<9I', self.mu.mem_read(sp + 8, 36))
            for reg_id, val in zip(
                [UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
                 UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_PC],
                regs
            ):
                if reg_id == UC_ARM_REG_PC:
                    self.mu.reg_write(UC_ARM_REG_SP, sp + 44)
                self.mu.reg_write(reg_id, val)
            self.mu.reg_write(UC_ARM_REG_R0, 0)
        stubs[0x103c3114] = _af_sdk_intercept

        def _pool_avail():
            pid = self.mu.reg_read(UC_ARM_REG_R0)
            active = len(self.active_leases.get(pid, {}))
            if pid == 0x50:
                rem = max(0, self.raw_max_leases - active)
                self._ret(3 if rem >= 1 else 2)
            elif pid in self.active_leases:
                self._ret(8)
            else:
                self._ret(0)
        stubs[0x10299f74] = _pool_avail

        def _pool_alloc():
            owner_tag = self.mu.reg_read(UC_ARM_REG_R0)
            pid = self.mu.reg_read(UC_ARM_REG_R1)
            sz = self.mu.reg_read(UC_ARM_REG_R2)
            if pid == 0x50 and len(self.active_leases[0x50]) >= self.raw_max_leases:
                self._ret(0)
                return
            lease = self.lease_meta_ptr
            node = lease + 16
            self.lease_meta_ptr += 32
            if pid == 0x50:
                buf = self.raw_buf_ptr
                self.raw_buf_ptr += (sz + 4095) & ~4095
            else:
                buf = self.jpg_buf_ptr
                self.jpg_buf_ptr += (sz + 4095) & ~4095
            self.mu.mem_write(lease, struct.pack('<II', owner_tag, node))
            self.mu.mem_write(node, struct.pack('<III', buf, sz, lease))
            self.active_leases.setdefault(pid, {})[lease] = (node, buf, sz)
            self.pool_peak[pid] = max(self.pool_peak.get(pid, 0), len(self.active_leases[pid]))
            self._ret(lease)
        stubs[0x10299e4a] = _pool_alloc

        def _pool_free():
            lease = self.mu.reg_read(UC_ARM_REG_R0)
            pid = self.mu.reg_read(UC_ARM_REG_R1)
            assert lease in self.active_leases.get(pid, {}), f'Bad pool free lease={lease:#x} pid={pid:#x}'
            del self.active_leases[pid][lease]
            self._ret(1)
        stubs[0x10299ec0] = _pool_free

        def _src_lease_free():
            self.source_leases_freed.append((self.mu.reg_read(UC_ARM_REG_R0), self.mu.reg_read(UC_ARM_REG_R1)))
            self._ret(1)
        stubs[0x10309d9e] = _src_lease_free

        stubs[0x1038a892] = lambda: self._ret(self.mu.reg_read(UC_ARM_REG_R1))
        def _dma_copy():
            dst = self.mu.reg_read(UC_ARM_REG_R0)
            src = self.mu.reg_read(UC_ARM_REG_R1)
            cnt = self.mu.reg_read(UC_ARM_REG_R2)
            self.mu.mem_write(dst, bytes(self.mu.mem_read(src, cnt)))
            self._ret(0)
        stubs[0x105bf104] = _dma_copy
        stubs[0x1038aa6e] = lambda: self._ret(1)

        def _peer_unpack():
            if self.peer_unpack_fn:
                self.peer_unpack_fn(
                    self.mu.reg_read(UC_ARM_REG_R0),
                    self.mu.reg_read(UC_ARM_REG_R1),
                    self.mu.reg_read(UC_ARM_REG_R2),
                    self.mu.reg_read(UC_ARM_REG_R3),
                    struct.unpack('<I', self.mu.mem_read(self.mu.reg_read(UC_ARM_REG_SP), 4))[0],
                )
            self._ret(0)
        stubs[0x104f12d2] = _peer_unpack

        def _fs_init():
            fobj = self.mu.reg_read(UC_ARM_REG_R0)
            path = self._read_cstr(self.mu.reg_read(UC_ARM_REG_R1))
            pbuf = SCRATCH + 0x70000
            self.mu.mem_write(pbuf, path.encode('ascii') + b'\0')
            self.mu.mem_write(fobj, struct.pack('<I', pbuf))
            self._ret(0)
        stubs[0x104d67a4] = _fs_init

        def _fs_open_rd():
            fobj = self.mu.reg_read(UC_ARM_REG_R0)
            pbuf = struct.unpack('<I', self.mu.mem_read(fobj, 4))[0]
            path = self._read_cstr(pbuf)
            if path not in self.vfs:
                self._ret(0x043a0084)
                return
            data = self.vfs[path]
            self.mu.mem_write(fobj + 24, struct.pack('<II', len(data), 0))
            self._ret(SDK_OK)
        stubs[0x104d67a8] = _fs_open_rd

        def _fs_read():
            fobj = self.mu.reg_read(UC_ARM_REG_R0)
            req = self.mu.reg_read(UC_ARM_REG_R1)
            want = self.mu.reg_read(UC_ARM_REG_R2)
            act_ptr = self.mu.reg_read(UC_ARM_REG_R3)
            pbuf = struct.unpack('<I', self.mu.mem_read(fobj, 4))[0]
            path = self._read_cstr(pbuf)
            _, dst, cap = struct.unpack('<III', self.mu.mem_read(req, 12))
            blob = self.vfs[path][:min(want, cap)]
            self.mu.mem_write(dst, blob)
            self.mu.mem_write(act_ptr, struct.pack('<I', len(blob)))
            self._ret(SDK_OK)
        stubs[0x104d6926] = _fs_read
        stubs[0x104d6834] = lambda: self._ret(SDK_OK)

        def _fs_open_wr():
            path = self._read_cstr(self.mu.reg_read(UC_ARM_REG_R0))
            fd = self.next_fd
            self.next_fd += 1
            self.open_wr[fd] = [path, bytearray()]
            self._ret(fd)
        stubs[0x105c1896] = _fs_open_wr

        def _fs_write():
            fd = self.mu.reg_read(UC_ARM_REG_R0)
            req = self.mu.reg_read(UC_ARM_REG_R1)
            sz = self.mu.reg_read(UC_ARM_REG_R2)
            act_ptr = self.mu.reg_read(UC_ARM_REG_R3)
            _, buf, _ = struct.unpack('<III', self.mu.mem_read(req, 12))
            self.open_wr[fd][1].extend(bytes(self.mu.mem_read(buf, sz)))
            self.mu.mem_write(act_ptr, struct.pack('<I', sz))
            self._ret(0)
        stubs[0x105c17e4] = _fs_write

        def _fs_close_wr():
            fd = self.mu.reg_read(UC_ARM_REG_R0)
            path, content = self.open_wr.pop(fd)
            self.vfs[path] = bytes(content)
            self._ret(0)
        stubs[0x105c1748] = _fs_close_wr

        def _dcf_rollback():
            self.rolled_back_ids.append(self.mu.reg_read(UC_ARM_REG_R0))
            self._ret(0)
        stubs[0x10509ce8] = _dcf_rollback

        def _dcf_get_obj():
            fid = self.mu.reg_read(UC_ARM_REG_R0)
            if fid not in self.dcf_objects:
                m = (fid >> 29) & 3
                fol = (fid >> 19) & 0x3FF
                num = (fid >> 5) & 0x3FFF
                fmt = fid & 0xF
                drv = 'A' if m == 0 else 'B'
                ext = 'NEF' if fmt in (1, 2) else 'JPG'
                path = f'{drv}:\\DCIM\\{fol}NCZ_6\\DSC_{num:04d}.{ext}'
                oaddr = self.next_obj_addr
                paddr = oaddr + 16
                self.next_obj_addr += 64
                self.mu.mem_write(paddr, path.encode('ascii') + b'\0')
                self.dcf_objects[fid] = {'obj': oaddr, 'path_ptr': paddr, 'path': path, 'id': fid, 'data': b''}
            self._ret(self.dcf_objects[fid]['obj'])
        stubs[0x1056a91c] = _dcf_get_obj

        def _obj_by_addr(oaddr: int) -> dict:
            for d in self.dcf_objects.values():
                if d['obj'] == oaddr:
                    return d
            raise KeyError(hex(oaddr))

        stubs[0x1056ac74] = lambda: self._ret(_obj_by_addr(self.mu.reg_read(UC_ARM_REG_R0))['path_ptr'])
        stubs[0x1056a59e] = lambda: self._ret(0)
        stubs[0x1056a9c2] = lambda: self._ret(SDK_OK)
        def _obj_write():
            d = _obj_by_addr(self.mu.reg_read(UC_ARM_REG_R0))
            src = self.mu.reg_read(UC_ARM_REG_R1)
            sz = self.mu.reg_read(UC_ARM_REG_R2)
            act = self.mu.reg_read(UC_ARM_REG_R3)
            if d['id'] in self.fail_dcf_write_ids:
                self.mu.mem_write(act, struct.pack('<I', 0))
                self._ret(0x043a0087)
                return
            _, addr, _ = struct.unpack('<III', self.mu.mem_read(src, 12))
            d['data'] = bytes(self.mu.mem_read(addr, sz))
            self.mu.mem_write(act, struct.pack('<I', sz))
            self._ret(SDK_OK)
        stubs[0x1056aac0] = _obj_write

        def _card_finalize():
            d = _obj_by_addr(self.mu.reg_read(UC_ARM_REG_R0))
            err = self.mu.reg_read(UC_ARM_REG_R1)
            rec = self.mu.reg_read(UC_ARM_REG_R2)
            if err == 0:
                self.vfs[d['path']] = d['data']
                pay = SCRATCH + 0x71000
                fid = struct.unpack('<I', self.mu.mem_read(rec, 4))[0]
                self.mu.mem_write(pay, struct.pack('<5I', fid, 1, 0, 0, 0))
                img_cb = self.slot_fn('IMAGE_SLOT')
                orig_lr = self.mu.reg_read(UC_ARM_REG_LR)
                tramp = RET + 0x200
                sp = self.mu.reg_read(UC_ARM_REG_SP) - 8
                self.mu.mem_write(sp, struct.pack('<II', 0, orig_lr))
                self.mu.mem_write(tramp, struct.pack('<H', 0xBD01))  # pop {r0, pc}
                self.mu.reg_write(UC_ARM_REG_SP, sp)
                self.mu.reg_write(UC_ARM_REG_R0, 0x041f0002)
                self.mu.reg_write(UC_ARM_REG_R1, pay)
                self.mu.reg_write(UC_ARM_REG_LR, tramp | 1)
                self.mu.reg_write(UC_ARM_REG_PC, img_cb)
                return
            self._ret(err)
        stubs[0x104f1fbe] = _card_finalize
        stubs[0x1056ad12] = lambda: self._ret(0)
        stubs[0x10560eb0] = lambda: self._ret(1)

        self._stubs = stubs
        def dispatch(uc, addr, sz, _u):
            fn = self._stubs.get(addr & ~1)
            if fn:
                fn()
        for a in stubs:
            self.mu.hook_add(UC_HOOK_CODE, dispatch, begin=a, end=a + 2)

    def call(self, fn_addr: int, *args: int) -> int:
        for i, v in enumerate(args[:4]):
            self.mu.reg_write([UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3][i], v & 0xFFFFFFFF)
        self.mu.reg_write(UC_ARM_REG_SP, STACK)
        self.mu.reg_write(UC_ARM_REG_LR, RET | 1)
        self.mu.emu_start(fn_addr | 1, RET, timeout=5_000_000, count=3_000_000)
        return self.mu.reg_read(UC_ARM_REG_R0)

    def boot(self) -> int:
        return self.call(LOAD_ADDR + self.entry, API_ADDR)

    def enable_from_menu(self):
        assert self.open_setup_precap_menu() == 0
        assert self.menu_pick_choice_row(0) == 0
        assert self.menu_pick_choice_row(0) == 0
        ptr = struct.unpack('<I', self.mu.mem_read(TELEM+24,4))[0]
        assert struct.unpack('<I', self.mu.mem_read(ptr,4))[0] == 1

    def step_worker(self, n: int = 1, dt_ms: int = 60):
        for _ in range(n):
            self.tick_ms += dt_ms
            self.mu.reg_write(UC_ARM_REG_R0, 0)
            self.mu.reg_write(UC_ARM_REG_SP, STACK)
            self.mu.reg_write(UC_ARM_REG_LR, RET | 1)
            self.mu.emu_start(self.worker_fn | 1, RET, timeout=5_000_000, count=3_000_000)

    def step_af_worker(self, n: int = 1, dt_ms: int = 50):
        assert self.af_worker_fn, 'af_replay_worker has not been spawned yet'
        for _ in range(n):
            self.tick_ms += dt_ms
            self.mu.reg_write(UC_ARM_REG_R0, 0)
            self.mu.reg_write(UC_ARM_REG_SP, AF_STACK)
            self.mu.reg_write(UC_ARM_REG_LR, RET | 1)
            self.mu.emu_start(self.af_worker_fn | 1, RET, timeout=30_000_000, count=15_000_000)

    def slot_fn(self, name: str) -> int:
        return struct.unpack('<I', self.mu.mem_read(SLOTS[name][0], 4))[0]

    def send_input(self, bit: int):
        self.call(self.slot_fn('INPUT_SLOT'), 1 << bit)

    def menu_pick_choice_row(self, row: int) -> int:
        """Click `row` in the currently displayed CHOICE_PAGE view."""
        hdr = struct.unpack('<I', self.mu.mem_read(CHOICE_PAGE + 0x28, 4))[0]
        maps_ptr = struct.unpack('<I', self.mu.mem_read(hdr + 16, 4))[0]
        ev_map = struct.unpack('<I', self.mu.mem_read(maps_ptr + row * 4, 4))[0]
        for i in range(16):
            ev, fn, _, _ = struct.unpack('<4I', self.mu.mem_read(ev_map + i * 16, 16))
            if ev == 0x258 and fn:
                return self.call(fn, 0, 0, 0, 0)
        raise AssertionError('No OK action in choice row')

    def open_setup_precap_menu(self) -> int:
        hdr = struct.unpack('<6I', self.mu.mem_read(Z62_SETUP_MENU, 24))
        ev_map = struct.unpack('<I', self.mu.mem_read(hdr[4], 4))[0]
        for i in range(61):
            ev, fn, _, _ = struct.unpack('<4I', self.mu.mem_read(ev_map + i * 16, 16))
            if ev == 0x258 and fn:
                return self.call(fn, 0, 0, 0, 0)
        raise AssertionError('No open_jpeg_menu callback on row 0')

    def build_photo_parts(self, dcf_id: int, exposure: int, is_raw: bool, tag: int):
        """Allocate and populate Nikon component descriptors in DRAM for either
        4-part NEF RAW (mode 1) or 6-part JPEG (mode 0), returning (rec_words, ctx_addr, hdrs_addr, extra_words, expected_bytes)."""
        base_mem = self.next_fixture_addr
        self.next_fixture_addr += 0x4000
        ctx = base_mem
        hdrs = base_mem + 0x2900
        extra = base_mem + 0x2A00
        data_area = base_mem + 0x2B00

        self.mu.mem_write(ctx + 0x27fa, b'\x00')
        self.mu.mem_write(ctx + 0x2858, struct.pack('<I', exposure))
        self.mu.mem_write(ctx + 0x2864, struct.pack('<HBBBBBBH', 2026, 11, 24, 18, (exposure // 60) % 60, exposure % 60, 0, 123))

        if is_raw:
            p0 = b'MM\x00\x2a\x00\x00\x00\x08' + bytes([tag]) * 56
            p6 = b'META' + bytes([tag ^ 0x55]) * 60
            p3 = b'NEFRAW' + bytes([(tag + i) & 0xFF for i in range(506)])
            expected = p0 + p6 + p3
            a0, a6, a3 = data_area, data_area + 0x100, data_area + 0x200
            d6, d3 = hdrs + 0x50, hdrs + 0x70
            self.mu.mem_write(a0, p0)
            self.mu.mem_write(a6, p6)
            self.mu.mem_write(a3, p3)
            extra_words = [a0, len(p0), len(p0), 0, 0, 0, 0, 0, 0]
            self.mu.mem_write(extra, struct.pack('<9I', *extra_words))
            self.mu.mem_write(d6 + 8, struct.pack('<II', a6, len(p6)))
            self.mu.mem_write(d3 + 8, struct.pack('<II', a3, len(p3)))
            self.mu.mem_write(hdrs + 0x08, struct.pack('<I', d3))
            self.mu.mem_write(hdrs + 0x38, struct.pack('<I', d6))
            rec_words = [dcf_id, 0, ctx, hdrs, extra, 0, len(expected), 0, 0, 0, len(p6), len(p3), 0, 0]
        else:
            p0 = b'\xff\xd8\xff\xdb\x00\x04\x00\x01\xff\xc0\x00\x0b\x08\x0f\xa0\x17\x70\x01\x01\x11\x00'
            p3 = bytes([(tag + i * 3) & 0xFF for i in range(180)]) + b'\xff\xd9'
            expected = p0 + p3
            a0, a3 = data_area, data_area + 0x100
            d3 = hdrs + 0x50
            self.mu.mem_write(a0, p0)
            self.mu.mem_write(a3, b'\xff\xd8' + p3)  # 0x104f1ae4 skips 2-byte SOI on comp 3!
            extra_words = [a0, len(p0), len(p0), 0, 0, 0, 0, 0, 0]
            self.mu.mem_write(extra, struct.pack('<9I', *extra_words))
            self.mu.mem_write(d3 + 8, struct.pack('<II', a3, len(p3) + 2))
            self.mu.mem_write(hdrs + 0x00, struct.pack('<I', d3))
            rec_words = [dcf_id, 0, ctx, hdrs, extra, 0, len(expected), 0, 0, 0, 0, len(p3), 0, 0]
        return rec_words, ctx, hdrs, extra_words, expected

    def emit_local_exposure(self, exposure: int, specs: list[tuple[int, bool, int]], post_trigger: bool = False):
        """Simulate a complete native local card request with 1..4 records (e.g. RAW+JPEG)
        stepping request+0x7c down from len(specs) to 0 through 0030 -> CARD_SLOT -> 0031!"""
        req = self.next_fixture_addr
        self.next_fixture_addr += 0x5000
        owner = self.next_fixture_addr
        self.next_fixture_addr += 0x600

        built = [self.build_photo_parts(fid, exposure, is_raw, tag) for fid, is_raw, tag in specs]
        # Share one capture context across all files of this exposure!
        shared_ctx = built[0][1]
        self.mu.mem_write(req + 0x0c, struct.pack('<I', owner))
        self.mu.mem_write(owner + 0x4f4, struct.pack('<I', shared_ctx))
        self.mu.mem_write(owner + 0x41c, struct.pack('<I', 0xBEEF0000 | exposure))

        count = len(built)
        self.mu.mem_write(req + 0x7c, struct.pack('<I', count))
        expected_map = {}
        # Populate entries idx=count down to 1 (first in specs is processed first at idx=count)
        for k, (rec_words, _, _, _, exp_bytes) in enumerate(built):
            idx = count - k
            rec_words = list(rec_words)
            rec_words[2] = shared_ctx
            entry = req + idx * 0xb8 - 0x38
            self.mu.mem_write(entry + 0x58, struct.pack('<13I', *rec_words[:13]))
            self.mu.mem_write(owner + 0x41c + idx * 4, struct.pack('<I', 0xCAFE0000 | (exposure << 4) | idx))
            expected_map[rec_words[0]] = exp_bytes

        # Step through count -> 0 just like 0x102c98d2 + CARD_SLOT + 0x102c9900!
        for step in range(count):
            rem_before = struct.unpack('<I', self.mu.mem_read(req + 0x7c, 4))[0]
            assert rem_before == count - step
            self.call(self.slot_fn('FILE_STATE+0x14'), 0x041b0030, req)
            self.mu.mem_write(FILE_STATE + 0x2c, struct.pack('<I', req))
            self.call(self.slot_fn('CARD_SLOT'), 1)
            rem_after = struct.unpack('<I', self.mu.mem_read(req + 0x7c, 4))[0]
            if post_trigger:
                # Simulate native CARD_NATIVE writing post-trigger record & emitting 0x041f0002!
                assert rem_after == rem_before, 'Post-trigger frame was wrongly intercepted as pre!'
                idx = rem_before
                entry = req + idx * 0xb8 - 0x38
                fid = struct.unpack('<I', self.mu.mem_read(entry + 0x58, 4))[0]
                self.mu.mem_write(entry + 0xb4, b'\x00')
                self.mu.mem_write(owner + 0x41c + idx * 4, struct.pack('<I', 0))
                self.mu.mem_write(req + 0x7c, struct.pack('<I', rem_before - 1))
                # Write formal file to VFS & emit 0x041f0002
                m = (fid >> 29) & 3
                fol = (fid >> 19) & 0x3FF
                num = (fid >> 5) & 0x3FFF
                fmt = fid & 0xF
                path = f'{"A" if m == 0 else "B"}:\\DCIM\\{fol}NCZ_6\\DSC_{num:04d}.{"NEF" if fmt in (1, 2) else "JPG"}'
                self.vfs[path] = expected_map[fid]
                pay = SCRATCH + 0x72000
                self.mu.mem_write(pay, struct.pack('<5I', fid, 1, 0, 0, 0))
                self.call(self.slot_fn('IMAGE_SLOT'), 0x041f0002, pay)
            else:
                assert rem_after == rem_before - 1, f'Pre-trigger record not intercepted! rem={rem_after}'
            self.mu.mem_write(FILE_STATE + 0x2c, struct.pack('<I', 0))
            self.call(self.slot_fn('FILE_STATE+0x14'), 0x041b0031, req)

        # Owner retires master lease 0x41c when done, then native heap immediately frees & reuses req/owner!
        self.mu.mem_write(owner + 0x41c, struct.pack('<I', 0))
        self.mu.mem_write(req + 0x7c, struct.pack('<I', 0x04000077))
        self.mu.mem_write(owner + 0x420, struct.pack('<I', 0x00C00000))
        self.mu.mem_write(owner + 0x4e8, struct.pack('<3I', 0x00FFFF01, 0x100, 0))
        # Notify STREAM_SLOT of 1 completed exposure unit (0x04100074)
        arg_p = SCRATCH + 0x73000
        self.mu.mem_write(arg_p, struct.pack('<I', 1))
        cur_cnt = struct.unpack('<I', self.mu.mem_read(0xc186931c, 4))[0]
        self.mu.mem_write(0xc186931c, struct.pack('<I', cur_cnt + 1))
        self.call(self.slot_fn('STREAM_SLOT'), 0x04100074, arg_p)
        return expected_map

    def finish_stream_0075(self):
        self.call(self.slot_fn('STREAM_SLOT'), 0x04100075, 0)
        self.mu.mem_write(0xc186931c, struct.pack('<I', 0))


def main():
    mas = STOCK_MAS.read_bytes()
    raw = MOD_PATH.read_bytes()
    img, bss_sz, entry, rel = parse_z62m(raw)
    print(f'PASS  T1  Z62M header/CRC32 valid ({len(raw)} B, img={len(img)} B, bss={bss_sz} B, relocs={len(rel)})')

    # T2-T4: Cold boot without CFG
    h = Z62Harness(mas, img, bss_sz, entry, rel)
    rv = h.boot()
    t2 = (rv == 0 and not h.faults and h.worker_fn != 0)
    print(f'{"PASS" if t2 else "FAIL"}  T2  z62_main(&api) -> {rv}, worker=0x{h.worker_fn:08x}, faults={h.faults[:3]}')

    bad_slots = [nm for nm in HOOKED_NAMES
                 if not (LOAD_ADDR <= h.slot_fn(nm) < LOAD_ADDR + len(img) and (h.slot_fn(nm) & 1))]
    t3 = (len(bad_slots) == 0)
    print(f'{"PASS" if t3 else "FAIL"}  T3  all {len(HOOKED_NAMES)} callback slots hooked into module (bad={bad_slots})')

    telem = struct.unpack('<16I', h.mu.mem_read(TELEM, 64))
    en_val = struct.unpack('<I', h.mu.mem_read(telem[6], 4))[0]
    setup_hdr = struct.unpack('<6I', h.mu.mem_read(Z62_SETUP_MENU, 24))
    t4 = (telem[0] == TELEM_MAGIC and telem[15] == (~TELEM_MAGIC & 0xFFFFFFFF)
          and telem[1] == 0 and (telem[2] & 0xFFFF) == 64 and (telem[2] >> 16) == 3
          and telem[3] == (160 + 384) * 1024 * 1024
          and (telem[4] & 0xFF) == 3 and (telem[5] & 0xFF) == 2 and ((telem[5] >> 8) & 1) == 1
          and en_val == 0 and setup_hdr[5] == 0x8002c and h.labels_set[0][1] == 'Pre-capture')
    print(f'{"PASS" if t4 else "FAIL"}  T4  V3 telemetry & Setup Menu: slots={telem[2]&0xFFFF} '
          f'ver=V{telem[2]>>16} cap={telem[3]>>20}MiB title="{h.labels_set[0][1]}" enabled={en_val}')

    off = Z62Harness(mas,img,bss_sz,entry,rel)
    assert off.boot()==0
    off.sw1_down=1
    off.send_input(0)
    off.step_worker(3)
    assert off.af_capture_calls==0 and not off.faults
    print('PASS  T4b default Off: no pre-capture on half press')
    # T5: Fail-open
    h5 = Z62Harness(mas, img, bss_sz, entry, rel, corrupt_slot='CARD_SLOT')
    rv5 = h5.boot()
    untouched = all(h5.slot_fn(nm) == SLOTS[nm][1] for nm in HOOKED_NAMES if nm != 'CARD_SLOT')
    t5 = (rv5 == 2 and not h5.faults and untouched)
    print(f'{"PASS" if t5 else "FAIL"}  T5  fail-open on slot mismatch -> ret={rv5}, untouched={untouched}')

    # T6: Dual-record CRC on-card config persistence + corrupt-slot fallback + cold reboot
    h.open_setup_precap_menu()
    h.menu_pick_choice_row(1)  # Open Pre-capture time -> pick row 1 (0.5 s)
    h.menu_pick_choice_row(1)
    h.menu_pick_choice_row(2)  # Open Start pre-capture -> pick row 1 (AF-ON)
    h.menu_pick_choice_row(1)
    h.menu_pick_choice_row(0)  # Open Switch -> pick row 1 (Off)
    h.menu_pick_choice_row(1)
    h.step_worker(2)           # Idle worker writes Slot A (B:\Z62APP.CFG, seq=1) & readback-verifies!
    cfg_a = h.vfs.get('B:\\Z62APP.CFG', b'')

    # Toggle Switch back On -> alternates to Slot B (B:\Z62APP.CF2, seq=2)
    h.menu_pick_choice_row(0)
    h.menu_pick_choice_row(0)  # Pick On
    h.step_worker(2)
    cfg_b = h.vfs.get('B:\\Z62APP.CF2', b'')

    # Cold boot #1: both A (seq=1) and B (seq=2) valid -> picks B (enabled=1, dur=1, start=1, boot_source=2)
    hb1 = Z62Harness(mas, img, bss_sz, entry, rel, vfs={'B:\\Z62APP.CFG': cfg_a, 'B:\\Z62APP.CF2': cfg_b})
    hb1.boot()
    tb1 = struct.unpack('<16I', hb1.mu.mem_read(TELEM, 64))
    en_b1 = struct.unpack('<I', hb1.mu.mem_read(tb1[6], 4))[0]

    # Cold boot #2: corrupt Slot B (simulating interrupted write) -> falls back to Slot A (enabled=0, dur=1, start=1, boot_source=1)!
    corrupt_b = bytearray(cfg_b)
    corrupt_b[12] ^= 0xFF
    hb2 = Z62Harness(mas, img, bss_sz, entry, rel, vfs={'B:\\Z62APP.CFG': cfg_a, 'B:\\Z62APP.CF2': bytes(corrupt_b)})
    hb2.boot()
    tb2 = struct.unpack('<16I', hb2.mu.mem_read(TELEM, 64))
    en_b2 = struct.unpack('<I', hb2.mu.mem_read(tb2[6], 4))[0]

    # Cold boot #3: only Slot B is valid (even seq = newest) -> boot_source=2, not a fallback.
    hb3 = Z62Harness(mas, img, bss_sz, entry, rel, vfs={'B:\\Z62APP.CF2': cfg_b})
    hb3.boot()
    tb3 = struct.unpack('<16I', hb3.mu.mem_read(TELEM, 64))
    en_b3 = struct.unpack('<I', hb3.mu.mem_read(tb3[6], 4))[0]

    # Cold boot #4: only Slot B survives but carries an odd seq (newer A lost) -> boot_source=3.
    odd_b = bytearray(cfg_b)
    struct.pack_into('<I', odd_b, 8, 3)            # seq = 3
    struct.pack_into('<I', odd_b, 16, (~3) & 0xFFFFFFFF)  # complement
    odd_b[28:32] = b'\x00\x00\x00\x00'
    struct.pack_into('<I', odd_b, 28, binascii.crc32(odd_b[:28]))
    hb4 = Z62Harness(mas, img, bss_sz, entry, rel, vfs={'B:\\Z62APP.CF2': bytes(odd_b)})
    hb4.boot()
    tb4 = struct.unpack('<16I', hb4.mu.mem_read(TELEM, 64))
    en_b4 = struct.unpack('<I', hb4.mu.mem_read(tb4[6], 4))[0]

    t6 = (len(cfg_a) == 32 and len(cfg_b) == 32
          and en_b1 == 1 and (tb1[4] & 0xFF) == 1 and (tb1[5] & 0xFF) == 1 and ((tb1[4] >> 8) & 0xFF) == 2 and (tb1[5] >> 16) == 2
          and en_b2 == 0 and (tb2[4] & 0xFF) == 1 and (tb2[5] & 0xFF) == 1 and ((tb2[4] >> 8) & 0xFF) == 1 and (tb2[5] >> 16) == 1
          and en_b3 == 1 and ((tb3[4] >> 8) & 0xFF) == 2 and (tb3[5] >> 16) == 2
          and en_b4 == 1 and ((tb4[4] >> 8) & 0xFF) == 3 and (tb4[5] >> 16) == 3)
    print(f'{"PASS" if t6 else "FAIL"}  T6  dual-record CRC config persistence: A={len(cfg_a)}B B={len(cfg_b)}B '
          f'cold_latest=(en={en_b1},dur={tb1[4]&0xFF},st={tb1[5]&0xFF},seq={tb1[5]>>16}) '
          f'cold_only_A=(en={en_b2},src={(tb2[4]>>8)&0xFF},seq={tb2[5]>>16}) '
          f'cold_only_B=(en={en_b3},src={(tb3[4]>>8)&0xFF}) cold_odd_B=(en={en_b4},src={(tb4[4]>>8)&0xFF})')

    # T7: RAW (NEF 4-part) + JPEG (6-part) same-DCF-number pair assembly + separate Pool 0x50/0x0f + readback
    h7 = Z62Harness(mas, img, bss_sz, entry, rel)
    h7.boot()
    h7.enable_from_menu()
    h7.sw1_down = 1
    h7.send_input(0)     # SW1 half-press down
    h7.step_worker(3, dt_ms=120)
    assert h7.af_capture_calls == 1, 'Pre-capture stream did not start'

    id_nef_10 = make_dcf_id(1, 100, 10, 1)
    id_jpg_10 = make_dcf_id(1, 100, 10, 0)
    exp10 = h7.emit_local_exposure(10, [(id_nef_10, True, 0x11), (id_jpg_10, False, 0x22)], post_trigger=False)

    h7.tick_ms += 80
    h7.send_input(1)     # SW2 full-press down -> freezes pre-capture window!
    h7.send_input(2)     # SW2 up
    id_nef_11 = make_dcf_id(1, 100, 11, 1)
    id_jpg_11 = make_dcf_id(1, 100, 11, 0)
    exp11 = h7.emit_local_exposure(11, [(id_nef_11, True, 0x33), (id_jpg_11, False, 0x44)], post_trigger=True)

    h7.sw1_down = 0
    h7.send_input(3)     # SW1 up
    h7.step_worker(1, dt_ms=60)   # Requests stream stop
    h7.finish_stream_0075()
    h7.step_worker(6, dt_ms=60)   # Drains, reserves, commits pre-frames, replays post notices, retires!

    nef10_disk = h7.vfs.get('B:\\DCIM\\100NCZ_6\\DSC_0010.NEF', b'')
    jpg10_disk = h7.vfs.get('B:\\DCIM\\100NCZ_6\\DSC_0010.JPG', b'')
    leaks7 = sum(len(v) for v in h7.active_leases.values())
    # Notice publication has two paths: pre-trigger frames are published in ring
    # arrival order only after they are committed, post-trigger frames are held by
    # card_stream_close() and republished in (exposure, medium, id) order. Here the
    # pre pair arrives NEF-then-JPEG and the post pair is reordered JPEG-first.
    t7 = (nef10_disk == exp10[id_nef_10] and jpg10_disk == exp10[id_jpg_10]
          and h7.pool_peak[0x50] >= 1 and h7.pool_peak[0x0f] >= 1
          and leaks7 == 0 and not h7.faults
          and h7.image_notices == [id_nef_10, id_jpg_10, id_jpg_11, id_nef_11])
    print(f'{"PASS" if t7 else "FAIL"}  T7  RAW(NEF)+JPEG pair assembly & readback: '
          f'NEF={len(nef10_disk)}B(Pool 0x50 peak={h7.pool_peak[0x50]}) '
          f'JPG={len(jpg10_disk)}B(Pool 0x0f peak={h7.pool_peak[0x0f]}) leaks={leaks7}')

    # T8: Dual-Card (card_mode=2): Slot 1 CFexpress (DSC_0500.NEF) + Slot 2 SD (DSC_0012.JPG) via peer + local!
    h8 = Z62Harness(mas, img, bss_sz, entry, rel, card_mode=2)
    h8.boot()
    h8.enable_from_menu()
    h8.sw1_down = 1
    h8.send_input(0)
    h8.step_worker(3, dt_ms=120)

    # Exposure 20 (pre-trigger): Slot 0 NEF #500 + Slot 1 JPG #12 via peer 0x041b0090 + CARD_PEER_SLOT!
    s0_nef_500 = make_dcf_id(0, 100, 500, 1)
    s1_jpg_012 = make_dcf_id(1, 101, 12, 0)
    r_nef, ctx20, h_nef, ex_nef, bytes_nef500 = h8.build_photo_parts(s0_nef_500, 20, True, 0x61)
    r_jpg, _,     h_jpg, ex_jpg, bytes_jpg012 = h8.build_photo_parts(s1_jpg_012, 20, False, 0x62)
    req20 = h8.next_fixture_addr; h8.next_fixture_addr += 0x5000
    own20 = h8.next_fixture_addr; h8.next_fixture_addr += 0x600
    h8.mu.mem_write(req20 + 0x0c, struct.pack('<I', own20))
    h8.mu.mem_write(own20 + 0x4f4, struct.pack('<I', ctx20))
    # owner+0x10: 2 groups, 1 ID each -> Slot 0 NEF + Slot 1 JPEG!
    h8.mu.mem_write(own20 + 0x10, struct.pack('<7I', 2, 1, s0_nef_500, 0, 1, s1_jpg_012, 0))
    h8.call(h8.slot_fn('FILE_STATE+0x14'), 0x041b0090, req20)

    def send_peer_card(dcf_id: int, mode: int, rec_w: list[int], hdr_addr: int, ex_w: list[int]):
        pkt = SCRATCH + 0x74000
        h8.mu.mem_write(pkt, struct.pack('<IIII', 3, 0, (mode << 8) | 0, 0x12345678))
        def _unpack(_p8, wire_p, rec_p, ctx_p, hdr_p):
            h8.mu.mem_write(ctx_p, bytes(h8.mu.mem_read(ctx20, 0x2900)))
            h8.mu.mem_write(hdr_p, bytes(h8.mu.mem_read(hdr_addr, 22 * 4)))
            # Fix internal descriptor pointers in hdr_p? hdr_p[0] / hdr_p[2] / hdr_p[14] point to d3/d6 in DRAM, still valid!
            rw = list(rec_w)
            rw[2] = ctx_p
            rw[3] = hdr_p
            rw[13] = 1
            h8.mu.mem_write(rec_p, struct.pack('<14I', *rw))
            h8.mu.mem_write(wire_p + 0x120, struct.pack('<9I', *ex_w))
        h8.peer_unpack_fn = _unpack
        h8.call(h8.slot_fn('CARD_PEER_SLOT'), 0x42070001, pkt)
        h8.peer_unpack_fn = None

    send_peer_card(s0_nef_500, 1, r_nef, h_nef, ex_nef)
    send_peer_card(s1_jpg_012, 0, r_jpg, h_jpg, ex_jpg)
    arg_p = SCRATCH + 0x73000
    h8.mu.mem_write(arg_p, struct.pack('<I', 1))
    h8.mu.mem_write(0xc186931c, struct.pack('<I', 1))
    h8.call(h8.slot_fn('STREAM_SLOT'), 0x04100074, arg_p)

    # Full press + Exposure 21 (post-trigger): Slot 0 NEF #501 + Slot 1 JPG #13 (arrive out-of-order: Slot 1 closes first!)
    h8.tick_ms += 70
    h8.send_input(1)
    h8.send_input(2)
    s0_nef_501 = make_dcf_id(0, 100, 501, 1)
    s1_jpg_013 = make_dcf_id(1, 101, 13, 0)
    _, ctx21, _, _, _ = h8.build_photo_parts(s0_nef_501, 21, True, 0x71)
    req21 = h8.next_fixture_addr; h8.next_fixture_addr += 0x5000
    own21 = h8.next_fixture_addr; h8.next_fixture_addr += 0x600
    h8.mu.mem_write(req21 + 0x0c, struct.pack('<I', own21))
    h8.mu.mem_write(own21 + 0x4f4, struct.pack('<I', ctx21))
    h8.mu.mem_write(own21 + 0x10, struct.pack('<7I', 2, 1, s0_nef_501, 0, 1, s1_jpg_013, 0))
    h8.call(h8.slot_fn('FILE_STATE+0x14'), 0x041b0090, req21)
    # Close Slot 1 JPG first, then Slot 0 NEF!
    for fid_close in (s1_jpg_013, s0_nef_501):
        pay = SCRATCH + 0x72000
        h8.mu.mem_write(pay, struct.pack('<5I', fid_close, 1, 0, 0, 0))
        h8.call(h8.slot_fn('IMAGE_SLOT'), 0x041f0002, pay)
    h8.mu.mem_write(arg_p, struct.pack('<I', 1))
    h8.mu.mem_write(0xc186931c, struct.pack('<I', 2))
    h8.call(h8.slot_fn('STREAM_SLOT'), 0x04100074, arg_p)

    h8.sw1_down = 0
    h8.send_input(3)
    h8.step_worker(1, dt_ms=60)
    h8.finish_stream_0075()
    h8.step_worker(6, dt_ms=60)

    t8 = (h8.vfs.get('A:\\DCIM\\100NCZ_6\\DSC_0500.NEF') == bytes_nef500
          and h8.vfs.get('B:\\DCIM\\101NCZ_6\\DSC_0012.JPG') == bytes_jpg012
          and sum(len(v) for v in h8.active_leases.values()) == 0
          and h8.image_notices == [s0_nef_500, s1_jpg_012, s0_nef_501, s1_jpg_013])
    print(f'{"PASS" if t8 else "FAIL"}  T8  Dual-Card RAW(A:0500.NEF)+JPEG(B:0012.JPG) peer/split & ordered notices')

    # T9a: Reordered notifications (7132, 7134 pre-SW2 -> SW2 -> 7133 late -> 7135 post => 8 files saved in order!)
    h9a = Z62Harness(mas, img, bss_sz, entry, rel)
    h9a.boot()
    h9a.enable_from_menu()
    h9a.sw1_down = 1
    h9a.send_input(0)
    h9a.step_worker(3, dt_ms=120)

    def pair_ids(fnum: int):
        return [(make_dcf_id(1, 100, fnum, 1), True, fnum & 0xFF),
                (make_dcf_id(1, 100, fnum, 0), False, (fnum + 1) & 0xFF)]

    h9a.emit_local_exposure(7132, pair_ids(7132), post_trigger=False)
    h9a.tick_ms += 40
    h9a.emit_local_exposure(7134, pair_ids(7134), post_trigger=False)
    h9a.tick_ms += 20
    h9a.send_input(1)  # SW2 full press!
    h9a.send_input(2)
    h9a.tick_ms += 15  # 7133 arrives AFTER SW2, out of order!
    h9a.emit_local_exposure(7133, pair_ids(7133), post_trigger=False)
    h9a.tick_ms += 30
    h9a.emit_local_exposure(7135, pair_ids(7135), post_trigger=True)
    h9a.sw1_down = 0
    h9a.send_input(3)
    h9a.step_worker(1, dt_ms=60)
    h9a.finish_stream_0075()
    h9a.step_worker(6, dt_ms=60)

    saved_9a = sorted(k for k in h9a.vfs if k.startswith('B:\\DCIM\\'))
    expected_9a = [f'B:\\DCIM\\100NCZ_6\\DSC_{n:04d}.{ext}' for n in (7132, 7133, 7134, 7135) for ext in ('JPG', 'NEF')]
    # Frames already committed when the window froze (7132, 7134) and the late 7133
    # are published in exposure order with the pair order preserved; the post-trigger
    # 7135 is republished last in (medium, id) order.
    expected_notices_9a = ([make_dcf_id(1, 100, 7132, 1), make_dcf_id(1, 100, 7132, 0),
                            make_dcf_id(1, 100, 7133, 1), make_dcf_id(1, 100, 7133, 0),
                            make_dcf_id(1, 100, 7134, 1), make_dcf_id(1, 100, 7134, 0)]
                           + [make_dcf_id(1, 100, 7135, 0), make_dcf_id(1, 100, 7135, 1)])
    late_kept = all(make_dcf_id(1, 100, 7133, fmt) in h9a.image_notices for fmt in (0, 1))
    late_index = h9a.image_notices.index(make_dcf_id(1, 100, 7133, 1)) if late_kept else -1
    t9a = (saved_9a == sorted(expected_9a) and len(saved_9a) == 8
           and late_kept and h9a.image_notices == expected_notices_9a)
    print(f'{"PASS" if t9a else "FAIL"}  T9a late pre-trigger retention (7132,7134->SW2->7133->7135): '
          f'saved={len(saved_9a)}/8, late 7133 reinserted at #{late_index}, notices={len(h9a.image_notices)}')

    # T9b: RAW Pool memory pressure (raw_max_leases=3 -> 4 pre exposures evict #1 group together, keeping #2, #3, #4 + #5 post!)
    h9b = Z62Harness(mas, img, bss_sz, entry, rel, raw_max_leases=3)
    h9b.boot()
    h9b.enable_from_menu()
    h9b.sw1_down = 1
    h9b.send_input(0)
    h9b.step_worker(3, dt_ms=120)
    for exp_n in (1, 2, 3, 4):
        h9b.tick_ms += 40
        h9b.emit_local_exposure(exp_n, pair_ids(100 + exp_n), post_trigger=False)
    h9b.tick_ms += 40
    h9b.send_input(1)
    h9b.send_input(2)
    h9b.emit_local_exposure(5, pair_ids(105), post_trigger=True)
    h9b.sw1_down = 0
    h9b.send_input(3)
    h9b.step_worker(1, dt_ms=60)
    h9b.finish_stream_0075()
    h9b.step_worker(6, dt_ms=60)

    nums_9b = sorted({int(k.split('DSC_')[1][:4]) for k in h9b.vfs if 'DSC_' in k})
    t9b = (nums_9b == [102, 103, 104, 105]
           and len(h9b.rolled_back_ids) == 2
           and sum(len(v) for v in h9b.active_leases.values()) == 0)
    print(f'{"PASS" if t9b else "FAIL"}  T9b RAW pool pressure eviction: saved={nums_9b} (evicted #101 pair, rolled_back={len(h9b.rolled_back_ids)})')

    # T9c: Half-press release cancel without full-press -> 0 files written, all 4 DCF IDs rolled back, then Round 2 succeeds!
    h9c = Z62Harness(mas, img, bss_sz, entry, rel)
    h9c.boot()
    h9c.enable_from_menu()
    h9c.sw1_down = 1
    h9c.send_input(0)
    h9c.step_worker(3, dt_ms=120)
    h9c.emit_local_exposure(1, pair_ids(201), post_trigger=False)
    h9c.emit_local_exposure(2, pair_ids(202), post_trigger=False)
    # Release SW1 WITHOUT full-press!
    h9c.sw1_down = 0
    h9c.send_input(3)
    h9c.step_worker(1, dt_ms=60)
    h9c.finish_stream_0075()
    h9c.step_worker(6, dt_ms=60)
    r1_files = [k for k in h9c.vfs if 'DSC_' in k]
    r1_rollbacks = len(h9c.rolled_back_ids)
    r1_leaks = sum(len(v) for v in h9c.active_leases.values())

    # Round 2 in same boot: SW1 -> 203 pre -> SW2 -> 204 post!
    h9c.sw1_down = 1
    h9c.send_input(0)
    h9c.step_worker(3, dt_ms=120)
    h9c.emit_local_exposure(3, pair_ids(203), post_trigger=False)
    h9c.tick_ms += 40
    h9c.send_input(1)
    h9c.send_input(2)
    h9c.emit_local_exposure(4, pair_ids(204), post_trigger=True)
    h9c.sw1_down = 0
    h9c.send_input(3)
    h9c.step_worker(1, dt_ms=60)
    h9c.finish_stream_0075()
    h9c.step_worker(6, dt_ms=60)
    r2_nums = sorted({int(k.split('DSC_')[1][:4]) for k in h9c.vfs if 'DSC_' in k})
    t9c = (len(r1_files) == 0 and r1_rollbacks == 4 and r1_leaks == 0
           and r2_nums == [203, 204] and sum(len(v) for v in h9c.active_leases.values()) == 0)
    print(f'{"PASS" if t9c else "FAIL"}  T9c half-press cancel & Round 2 re-arm: r1_files={len(r1_files)} '
          f'rollbacks={r1_rollbacks}/4 r2_saved={r2_nums}')

    all_ok = all([t2, t3, t4, t5, t6, t7, t8, t9a, t9b, t9c])
    print(f'\n{"ALL 10 SUITES PASS" if all_ok else "SOME FAILED"}')
    return 0 if all_ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
