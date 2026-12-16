#!/usr/bin/env python3
"""Remote-push CLI for Nikon Z 6II Z62-Argus v2.2 host, create only (PTP 0x100C / 0x100D 'Z62P').

Usage:
  python tools/push.py usb  artifacts/Z62APP.BIN
  python tools/push.py usb  artifacts/Z62BURST.CFG --chunk 16384
  python tools/push.py usb  artifacts/Z62APP.BIN --drive A
  python tools/push.py wifi 192.168.1.1 artifacts/Z62APP.BIN
  python tools/push.py status
"""
from __future__ import annotations

import argparse
import socket
import struct
import time
import zlib
from pathlib import Path

MAGIC = 0x5032365A  # 'Z62P'
MAX_FILE = 1048576
ALLOWED = {'Z62APP.BIN', 'Z62BURST.CFG', 'Z62AF.CFG', 'Z62AF.FRM'}
STATE_NAMES = {0: 'IDLE', 1: 'INFO', 2: 'RECEIVING', 3: 'DONE', 4: 'ERROR'}
ERR_NAMES = {0: 'OK', 1: 'OOM', 2: 'BAD_FRAME', 3: 'BAD_CRC', 4: 'WRITE_FAIL', 5: 'BUSY', 6: 'NO_TARGET', 7: 'EXISTS'}


class UsbPtpLink:
    """Minimal Nikon Z 6II USB PTP bulk-in/bulk-out transport via pyusb."""

    def __init__(self, timeout_ms: int = 15000) -> None:
        import usb.core  # type: ignore
        import usb.util  # type: ignore

        dev = usb.core.find(idVendor=0x04B0)
        if dev is None:
            raise SystemExit('Nikon USB camera (VID 0x04B0) not found')
        try:
            if dev.is_kernel_driver_active(0):
                dev.detach_kernel_driver(0)
        except Exception:
            pass
        dev.set_configuration()
        cfg = dev.get_active_configuration()
        intf = cfg[(0, 0)]
        ep_out = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT
            and (e.bmAttributes & 3) == 2
        )
        ep_in = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN
            and (e.bmAttributes & 3) == 2
        )
        if ep_out is None or ep_in is None:
            raise SystemExit('PTP bulk endpoints not found')
        self.dev = dev
        self.ep_out = ep_out
        self.ep_in = ep_in
        self.timeout = timeout_ms
        self.tx_id = 0

    def _next_tx(self) -> int:
        self.tx_id += 1
        return self.tx_id

    def _read_pkt(self) -> tuple[int, int, int, bytes]:
        raw = bytes(self.ep_in.read(65536, timeout=self.timeout))
        length, ptype, code, tx = struct.unpack_from('<IHHI', raw, 0)
        buf = bytearray(raw)
        while len(buf) < length:
            buf += bytes(self.ep_in.read(65536, timeout=self.timeout))
        return ptype, code, tx, bytes(buf[12:length])

    def transact_out(self, opcode: int, params: list[int], data: bytes) -> int:
        tx = self._next_tx()
        cmd = struct.pack('<IHHI', 12 + 4 * len(params), 1, opcode, tx) + struct.pack(f'<{len(params)}I', *params)
        self.ep_out.write(cmd, timeout=self.timeout)
        dpkt = struct.pack('<IHHI', 12 + len(data), 2, opcode, tx) + data
        self.ep_out.write(dpkt, timeout=self.timeout)
        ptype, code, _rtx, _payload = self._read_pkt()
        if ptype != 3:
            raise RuntimeError(f'Unexpected PTP packet type {ptype}')
        return code

    def transact_in(self, opcode: int, params: list[int]) -> tuple[int, bytes]:
        tx = self._next_tx()
        cmd = struct.pack('<IHHI', 12 + 4 * len(params), 1, opcode, tx) + struct.pack(f'<{len(params)}I', *params)
        self.ep_out.write(cmd, timeout=self.timeout)
        data = b''
        while True:
            ptype, code, _rtx, payload = self._read_pkt()
            if ptype == 2:
                data = payload
            elif ptype == 3:
                return code, data

    def open_session(self) -> None:
        code, _ = self.transact_in(0x1002, [1])
        if code not in (0x2001, 0x201E):  # OK or SessionAlreadyOpen
            raise RuntimeError(f'OpenSession failed: 0x{code:04x}')

    def close_session(self) -> None:
        self.transact_in(0x1003, [])

    def read_mem(self, addr: int, length: int) -> bytes:
        code, data = self.transact_in(0x94FF, [0xF032, addr, length, 0, 0])
        if code != 0x2001:
            raise RuntimeError(f'0xF032 read(0x{addr:08x}, {length}) failed: 0x{code:04x}')
        return data


class WifiPtpIpLink:
    """PTP/IP (ISO 15740, TCP 15740) transport for Nikon Z 6II AP/STA mode."""

    def __init__(self, host: str, port: int = 15740, timeout: float = 15.0) -> None:
        self.cmd_sock = socket.create_connection((host, port), timeout=timeout)
        guid = b'\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb\xcc\xdd\xee\xff\x00'
        name_u16 = 'Z62Push\x00'.encode('utf-16-le')
        init_cmd = guid + name_u16 + struct.pack('<I', 0x00010000)
        self._send(self.cmd_sock, 1, init_cmd)
        ptype, payload = self._recv(self.cmd_sock)
        if ptype != 2:
            raise RuntimeError(f'PTP/IP InitCmdAck failed: type={ptype}')
        conn_id = struct.unpack_from('<I', payload, 0)[0]

        self.evt_sock = socket.create_connection((host, port), timeout=timeout)
        self._send(self.evt_sock, 3, struct.pack('<I', conn_id))
        ptype, _ = self._recv(self.evt_sock)
        if ptype != 4:
            raise RuntimeError(f'PTP/IP InitEventAck failed: type={ptype}')
        self.tx_id = 0

    def _send(self, sock: socket.socket, ptype: int, body: bytes) -> None:
        sock.sendall(struct.pack('<II', 8 + len(body), ptype) + body)

    def _recv(self, sock: socket.socket) -> tuple[int, bytes]:
        hdr = b''
        while len(hdr) < 8:
            chunk = sock.recv(8 - len(hdr))
            if not chunk:
                raise RuntimeError('PTP/IP EOF')
            hdr += chunk
        length, ptype = struct.unpack('<II', hdr)
        rem = length - 8
        buf = bytearray()
        while len(buf) < rem:
            chunk = sock.recv(rem - len(buf))
            if not chunk:
                raise RuntimeError('PTP/IP EOF')
            buf += chunk
        return ptype, bytes(buf)

    def open_session(self) -> None:
        code, _ = self.transact_in(0x1002, [1])
        if code not in (0x2001, 0x201E):
            raise RuntimeError(f'OpenSession failed: 0x{code:04x}')

    def close_session(self) -> None:
        self.transact_in(0x1003, [])
        self.cmd_sock.close()
        self.evt_sock.close()

    def transact_out(self, opcode: int, params: list[int], data: bytes) -> int:
        self.tx_id += 1
        tx = self.tx_id
        cmd = struct.pack('<IHI', 2, opcode, tx) + struct.pack(f'<{len(params)}I', *params)
        self._send(self.cmd_sock, 6, cmd)
        self._send(self.cmd_sock, 9, struct.pack('<IQ', tx, len(data)))
        self._send(self.cmd_sock, 12, struct.pack('<I', tx) + data)
        ptype, payload = self._recv(self.cmd_sock)
        if ptype != 7:
            raise RuntimeError(f'Unexpected PTP/IP packet type {ptype}')
        return struct.unpack_from('<H', payload, 0)[0]

    def transact_in(self, opcode: int, params: list[int]) -> tuple[int, bytes]:
        self.tx_id += 1
        tx = self.tx_id
        cmd = struct.pack('<IHI', 1, opcode, tx) + struct.pack(f'<{len(params)}I', *params)
        self._send(self.cmd_sock, 6, cmd)
        data = bytearray()
        while True:
            ptype, payload = self._recv(self.cmd_sock)
            if ptype == 9:
                continue
            if ptype in (10, 12):
                data += payload[4:]
            elif ptype == 7:
                return struct.unpack_from('<H', payload, 0)[0], bytes(data)


ERRORS = {0x2002: 'I/O or allocation failure. Inspect card before retrying',
          0x200c: 'file exists. Use a card reader to update it',
          0x2013: 'no usable drive or ambiguous selection. Check card and --drive',
          0x2015: 'busy or unfinished transaction',
          0x2020: 'protocol v3 required or invalid file/packet'}


def prepare(name, blob):
    if name.endswith('.CFG'):
        if blob.startswith(b'#Z22:'):
            if blob[:14] != f'#Z22:{zlib.crc32(blob[14:]):08X}\n'.encode():
                raise ValueError('damaged CFG checksum')
            blob = blob[14:]
        if not 0 < len(blob) <= (498 if name=='Z62AF.CFG' else 1009):
            raise ValueError('invalid CFG size')
        blob = f'#Z22:{zlib.crc32(blob):08X}\n'.encode() + blob
    return blob


def push_file(link, file_path: Path, name: str, chunk_size: int, drive: str | None) -> None:
    blob = file_path.read_bytes()
    name = name.upper()
    if name not in ALLOWED:
        raise SystemExit(f'Disallowed filename {name!r}; allowed: {sorted(ALLOWED)}')
    if not 0 < len(blob) <= MAX_FILE:
        raise SystemExit(f'File size {len(blob)} out of range 1..{MAX_FILE}')

    blob = prepare(name, blob)
    total = len(blob)
    fcrc = zlib.crc32(blob) & 0xFFFFFFFF
    if chunk_size <= 0:
        raise ValueError('chunk_size must be positive')
    flags_drive = {None: 0, 'A': 2, 'B': 4}[drive.upper() if drive else None]
    version = 3
    active = False
    t0 = time.monotonic()
    link.open_session()
    try:
        info = struct.pack('<IHHII16s', MAGIC, version, flags_drive, total, fcrc, name.encode('ascii'))
        code = link.transact_out(0x100C, [], info)
        if code != 0x2001:
            raise RuntimeError(f'SendObjectInfo (0x100C) rejected: 0x{code:04x} {ERRORS.get(code, "unknown")}')
        active = True

        seq = 0
        for off in range(0, total, chunk_size):
            part = blob[off:off + chunk_size]
            is_last = 1 if (off + len(part) == total) else 0
            hdr = struct.pack(
                '<IHHIIIIII',
                MAGIC, version, is_last | flags_drive, seq, off, total, len(part),
                fcrc, zlib.crc32(part) & 0xFFFFFFFF,
            )
            payload = hdr + part
            for _attempt in range(5):
                code = link.transact_out(0x100D, [], payload)
                if code == 0x2001:
                    break
                if code != 0x2015:
                    raise RuntimeError(f'SendObject (0x100D) seq={seq} failed: 0x{code:04x} {ERRORS.get(code, "unknown")}')
                time.sleep(0.2)
            else:
                raise RuntimeError(f'SendObject (0x100D) seq={seq} busy retries exhausted')
            active = not is_last
            seq += 1
            pct = (off + len(part)) * 100 // total
            print(f'\rPushing {name}: {off + len(part)}/{total} B ({pct}%)', end='', flush=True)
        print(f'\nDone in {time.monotonic() - t0:.2f}s ({seq} chunks). Power-cycle camera to load.')
    finally:
        if active:
            try:
                cancel = struct.pack('<IHHII16s', MAGIC, version, 8, 0, fcrc, name.encode('ascii'))
                link.transact_out(0x100C, [], cancel)
            except Exception:
                print('Cancellation unconfirmed. Check the card and restart before retrying.')
        try:
            link.close_session()
        except Exception:
            pass


def print_status(link: UsbPtpLink) -> None:
    link.open_session()
    try:
        ptr, inv = struct.unpack('<II', link.read_mem(0xC18AEDB8, 8))
        if not ptr or (ptr ^ inv) != 0xFFFFFFFF:
            print('Host anchor inactive (stock firmware or early boot)')
            return
        raw = link.read_mem(ptr + 0x28, 104)
        last_st, last_res = struct.unpack_from('<II', raw, 0)
        magic, ver, st, err, total, rec, fcrc, seq, _raw, _buf = struct.unpack_from('<10I', raw, 8)
        nm = raw[48:64].split(b'\x00', 1)[0].decode('ascii', 'replace')
        drive, nor_sz = struct.unpack_from('<II', raw, 64)
        dmagic, dver, dstage, dfail, datt, dslot, dopen, derr = struct.unpack_from('<8I', raw, 72)
        print(f'state_ptr=0x{ptr:08x}  last_status={last_st}  last_result={last_res}  '
              f'boot_drive={chr(drive) if drive in (65, 66) else drive}  nor_asset={nor_sz} B')
        if dmagic == 0x4744365A:
            print(f'DIAG v{dver}: stage={dstage} fail_stage={dfail} attempts={datt} '
                  f'slot={dslot} open_rc=0x{dopen:08x} err_rc=0x{derr:08x}')
        if magic == 0x50555348:
            print(f'PUSH v{ver}: state={STATE_NAMES.get(st, st)} error={ERR_NAMES.get(err, err)} '
                  f'{rec}/{total} B file={nm!r} crc=0x{fcrc:08x} last_seq={seq}')
        else:
            print(f'PUSH: idle (magic=0x{magic:08x})')
    finally:
        link.close_session()


def main() -> int:
    ap = argparse.ArgumentParser(description='Nikon Z 6II Z62-Argus remote push CLI')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_usb = sub.add_parser('usb', help='Push file over USB PTP')
    p_usb.add_argument('file', type=Path)
    p_usb.add_argument('--name', help='Target 8.3 name on card (default: file basename)')
    p_usb.add_argument('--chunk', type=int, default=16384)
    p_usb.add_argument('--drive', choices=['A', 'B', 'a', 'b'], help='Force A or B (requires v2.2)')

    p_wifi = sub.add_parser('wifi', help='Push file over WiFi PTP/IP (TCP 15740)')
    p_wifi.add_argument('host', help='Camera IP (e.g. 192.168.1.1)')
    p_wifi.add_argument('file', type=Path)
    p_wifi.add_argument('--name', help='Target 8.3 name on card (default: file basename)')
    p_wifi.add_argument('--chunk', type=int, default=16384)
    p_wifi.add_argument('--drive', choices=['A', 'B', 'a', 'b'], help='Force A or B (requires v2.2)')

    sub.add_parser('status', help='Read host & push telemetry via 0xF032 over USB')

    args = ap.parse_args()
    if args.cmd == 'status':
        print_status(UsbPtpLink())
    elif args.cmd == 'usb':
        push_file(UsbPtpLink(), args.file, args.name or args.file.name, args.chunk, args.drive)
    elif args.cmd == 'wifi':
        push_file(WifiPtpLink(args.host), args.file, args.name or args.file.name, args.chunk, args.drive)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
