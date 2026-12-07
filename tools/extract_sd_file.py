"""Extract a file from the lab's FAT32 superfloppy SD image (inverse of sd_inject.py).

    C:/Python314/python.exe work/z6ii_precapture/extract_sd_file.py .local/sdcard_z62app.raw Z62APP.BIN .local/Z62APP_old.bin
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path


def main() -> int:
    src, name, dst = Path(sys.argv[1]), sys.argv[2].upper(), Path(sys.argv[3])
    with src.open('rb') as f:
        bpb = f.read(512)
        bps, spc, rsv, nfat = struct.unpack_from('<HBHB', bpb, 11)
        fatsz = struct.unpack_from('<I', bpb, 36)[0]
        root = struct.unpack_from('<I', bpb, 44)[0]
        if bps != 512:
            raise SystemExit(f'unexpected sector size {bps}')
        data_lba = rsv + nfat * fatsz
        fat_lba = rsv

        def cluster_off(c):
            return (data_lba + (c - 2) * spc) * bps

        def fat_next(c):
            f.seek(fat_lba * bps + c * 4)
            return struct.unpack('<I', f.read(4))[0] & 0x0FFFFFFF

        # walk root directory chain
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
            raise SystemExit(f'{name} not in root directory')
        size = struct.unpack_from('<I', found, 28)[0]
        first = (struct.unpack_from('<H', found, 20)[0] << 16) | struct.unpack_from('<H', found, 26)[0]
        blob = bytearray()
        c = first
        while 2 <= c < 0x0FFFFFF8 and len(blob) < size:
            f.seek(cluster_off(c))
            blob += f.read(spc * bps)
            c = fat_next(c)
    dst.write_bytes(bytes(blob[:size]))
    print(f'{name}: {size} B, first cluster {first:#x} -> {dst}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
