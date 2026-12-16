"""Card and task stubs for the compiled host. Module entry is intercepted."""
from __future__ import annotations

import binascii
import json
import struct
import sys
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import *

SDK_OK = 0x043a0080
RET = 0x30000000


def setup_vm(mas: bytes, files: dict[str, bytes], slot_ready_fn, *,
             write_fail_mode: str | None = None,
             mode: int = 3):
    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    mu.mem_map(0x10000000, 0x04000000)
    mu.mem_write(0x10020000, mas)
    mu.mem_write(0x12600000, b"\xff" * 64)
    mu.mem_map(0xC0000000, 0x08000000)
    mu.mem_map(RET, 0x1000)

    mu.mem_write(0xc1818d80, struct.pack("<I", 0))
    mu.mem_write(0xc1811e50 + 0, b"\x01")
    mu.mem_write(0xc1811e50 + 16, bytes([mode]))
    mu.mem_write(0xc1811e50 + 24, b"\x02")

    heap = [0xC4000000]
    opened_rd: dict[int, tuple[str, int]] = {}
    opened_wr: dict[int, str] = {}
    slot_objs = {0: 0xC1001000, 1: 0xC1002000}
    worker_entry = [0]
    task_struct = [0]
    freed, allocated, delays, reads = [], {}, [], []
    delay_calls = [0]
    ch_slot_at_main_entry = []
    orig = []
    write_attempts = []
    disk = dict(files)

    def read_cstr(addr: int) -> str:
        return bytes(mu.mem_read(addr, 64)).split(b"\x00", 1)[0].decode("ascii", "replace")

    STUBS = {
        0x1034c1f0, 0x1034c23e, 0x103dec94, 0x1034bde8, 0x1034bdac,
        0x104e3238, 0x103d655a, 0x103debc6, 0x1035c986, 0x101045f0,
        0x1050c050, 0x1049853c, 0x104d67a4, 0x104d67a8, 0x104d6926,
        0x104d6834, 0x1035d32a, 0x105c1896, 0x105c17e4, 0x105c1748,
        0x107718ca, 0x1077194a,
    }

    def hook_code(uc: Uc, addr: int, _sz: int, _ud):
        if addr in (RET, 0x1045064a):
            uc.emu_stop()
            return
        if addr in STUBS:
            lr = uc.reg_read(UC_ARM_REG_LR)
            r0 = uc.reg_read(UC_ARM_REG_R0)
            r1 = uc.reg_read(UC_ARM_REG_R1)
            r2 = uc.reg_read(UC_ARM_REG_R2)
            r3 = uc.reg_read(UC_ARM_REG_R3)
            ret_val = 0
            if addr == 0x1034c1f0:
                p = heap[0]
                heap[0] = (p + r0 + 63) & ~63
                ret_val = p
                allocated[p]=r0
            elif addr == 0x1034c23e:
                assert r0 in allocated and r0 not in freed
                freed.append(r0)
            elif addr == 0x103dec94:
                delay_calls[0] += 1
                delays.append(r0)
            elif addr == 0x103d655a:
                uc.mem_write(0xC1003000, bytes(28))
                ret_val = 0xC1003000
            elif addr == 0x103debc6:
                task_struct[0] = r0
                worker_entry[0] = r1
                uc.mem_write(r0, struct.pack("<I", 1))
                ret_val = 1
            elif addr == 0x101045f0:
                uc.emu_stop()
                return
            elif addr == 0x1050c050:
                ret_val = slot_objs.get(r0, 0)
            elif addr == 0x1049853c:
                idx = 0 if r0 == slot_objs[0] else 1
                ready = slot_ready_fn(idx, delay_calls[0])
                uc.mem_write(r2, struct.pack("<I", 1 if ready else 0))
                uc.mem_write(r3, struct.pack("<I", 1))
                ret_val = SDK_OK
            elif addr == 0x104d67a4:
                uc.mem_write(r0, struct.pack("<I", r1))
            elif addr == 0x104d67a8:
                path = read_cstr(struct.unpack("<I", uc.mem_read(r0, 4))[0])
                if path in disk:
                    opened_rd[r0] = (path, 0)
                    uc.mem_write(r0 + 24, struct.pack("<II", len(disk[path]), 0))
                    ret_val = SDK_OK
                else:
                    ret_val = 0x043a0084
            elif addr == 0x104d6926:
                path, off = opened_rd[r0]
                _k, buf, cap = struct.unpack("<III", uc.mem_read(r1, 12))
                data = disk[path]
                n = min(len(data) - off, cap - 1 if off + cap > len(data) else cap)
                uc.mem_write(buf, data[off:off + n])
                reads.append(n)
                opened_rd[r0] = (path, off + n)
                uc.mem_write(r3, struct.pack("<I", n))
                ret_val = SDK_OK
            elif addr == 0x104d6834:
                opened_rd.pop(r0, None)
                ret_val = SDK_OK
            elif addr == 0x105c1896:  # open_wr(path, 0) -> truncates/creates file
                path = read_cstr(r0)
                write_attempts.append(path)
                if path.startswith("B:") and not slot_ready_fn(1, delay_calls[0]):
                    ret_val = 0xFFFFFFFF  # -1: card not present
                elif path.startswith("A:") and not slot_ready_fn(0, delay_calls[0]):
                    ret_val = 0xFFFFFFFF
                else:
                    opened_wr[1] = path
                    disk[path] = b""  # native open_wr truncates existing file!
                    ret_val = 1
            elif addr == 0x105c17e4:  # write(fd, req, len, &actual)
                path = opened_wr[r0]
                _k, buf, cap = struct.unpack("<III", uc.mem_read(r1, 12))
                payload = bytes(uc.mem_read(buf, cap))
                if write_fail_mode == "partial":
                    disk[path] = payload[:cap // 2]
                    uc.mem_write(r3, struct.pack("<I", cap // 2))
                    ret_val = 1  # write error
                else:
                    disk[path] = payload if write_fail_mode!="corrupt" else bytes(cap)
                    uc.mem_write(r3, struct.pack("<I", cap))
                    ret_val = 0
            elif addr == 0x105c1748:
                opened_wr.pop(r0, None)
                ret_val = 0
            elif addr in (0x107718ca, 0x1077194a):
                orig.append(addr)
                ret_val = 0x2001
            uc.reg_write(UC_ARM_REG_R0, ret_val)
            uc.reg_write(UC_ARM_REG_PC, lr)
            return

        if addr >= 0xC4000000:
            ch_val = struct.unpack("<I", uc.mem_read(0xC18AEDB4, 4))[0]
            ch_slot_at_main_entry.append(ch_val)
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    for pc in STUBS | {RET, 0x1045064a}:
        mu.hook_add(UC_HOOK_CODE,hook_code,begin=pc,end=pc)
    mu.hook_add(UC_HOOK_CODE,hook_code,begin=0xc4000000,end=0xc7ffffff)
    sp = 0xC4580000
    mu.reg_write(UC_ARM_REG_SP, sp)
    mu.reg_write(UC_ARM_REG_LR, RET | 1)
    mu.emu_start(0x1045063d, 0x1045064a, timeout=2_000_000)

    mu.reg_write(UC_ARM_REG_SP, sp)
    mu.reg_write(UC_ARM_REG_R0, task_struct[0])
    mu.reg_write(UC_ARM_REG_LR, RET | 1)
    mu.emu_start(worker_entry[0] | 1, RET, timeout=5_000_000)

    return {
        "mu": mu, "reads": reads, "delays": delays, "allocated": allocated, "freed": freed,
        "task_struct": task_struct[0],
        "disk": disk,
        "delay_calls": delay_calls[0],
        "ch_slot_at_main_entry": ch_slot_at_main_entry,
        "write_attempts": write_attempts, "orig":orig,
    }


def call_ptp(mu: Uc, fn_addr: int, data_bytes: bytes) -> int:
    buf = 0xC5080000
    req = 0xC5070000
    mu.mem_write(buf, data_bytes)
    mu.mem_write(req + 0x1c, struct.pack("<II", len(data_bytes), buf))
    mu.reg_write(UC_ARM_REG_SP, 0xC4580000)
    mu.reg_write(UC_ARM_REG_R0, req)
    mu.reg_write(UC_ARM_REG_R1, 0xC5071000)
    mu.reg_write(UC_ARM_REG_LR, RET | 1)
    mu.emu_start(fn_addr, RET, timeout=2_000_000)
    return mu.reg_read(UC_ARM_REG_R0)
