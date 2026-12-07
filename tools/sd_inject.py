"""Inject a small file into the FAT32 SD image (superfloppy layout, LBA 0 BPB).

    C:/Python314/python.exe work/z6ii_precapture/sd_inject.py SRC.raw DST.raw Z62APP.BIN Z62APP.BIN

Only supports FAT32 with 8.3 names, which is what the lab card uses.  Writes the
data clusters, both FAT copies, one root-directory slot and the FSInfo counters.
"""
from __future__ import annotations

import shutil
import struct
import sys
from pathlib import Path


def main() -> int:
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    host_file, card_name = Path(sys.argv[3]), sys.argv[4]
    data = host_file.read_bytes()
    if not dst.exists() or dst.stat().st_size != src.stat().st_size:
        print('copying %s -> %s (%.1f GiB)' % (src, dst, src.stat().st_size / 2**30))
        shutil.copyfile(src, dst)

    with dst.open('r+b') as f:
        bpb = f.read(512)
        bps, spc, rsv, nfat = struct.unpack_from('<HBHB', bpb, 11)
        fatsz = struct.unpack_from('<I', bpb, 36)[0]
        root = struct.unpack_from('<I', bpb, 44)[0]
        if bps != 512:
            raise SystemExit('unexpected sector size %d' % bps)
        csize = bps * spc
        data_lba = rsv + nfat * fatsz
        fat_lba = rsv

        def clus_lba(c):
            return data_lba + (c - 2) * spc

        def read_fat(n_sectors=1):
            f.seek(fat_lba * 512)
            return bytearray(f.read(fatsz * 512))

        fat = read_fat()
        used = {struct.unpack_from('<I', fat, 4 * i)[0] & 0x0FFFFFFF
                for i in range(len(fat) // 4)}
        need = (len(data) + csize - 1) // csize
        chain = []
        c = 3
        while len(chain) < need:
            if (struct.unpack_from('<I', fat, 4 * c)[0] & 0x0FFFFFFF) == 0 \
                    and c != root and (c not in (3, 0x68, 0x69)):
                chain.append(c)
            c += 1
            if c > 0x0FFFFFF0:
                raise SystemExit('no free clusters')
        print('clusters', [hex(x) for x in chain[:8]], '...' if need > 8 else '')
        for i, c in enumerate(chain):
            nxt = chain[i + 1] if i + 1 < len(chain) else 0x0FFFFFFF
            struct.pack_into('<I', fat, 4 * c, nxt & 0x0FFFFFFF)
        for c in chain:
            f.seek(clus_lba(c) * 512)
            off = chain.index(c) * csize
            f.write(data[off:off + csize].ljust(csize, b'\0'))
        # both FATs
        for k in range(nfat):
            f.seek((fat_lba + k * fatsz) * 512)
            f.write(fat)
        # FSInfo counters (sector 1): free count @488, next free @492
        f.seek(512)
        fsi = bytearray(f.read(512))
        if fsi[:4] == b'RRaA':
            free = struct.unpack_from('<I', fsi, 488)[0]
            struct.pack_into('<I', fsi, 488, max(0, free - need))
            struct.pack_into('<I', fsi, 492, chain[-1] + 1)
            f.seek(512)
            f.write(fsi)
        # root directory entry
        f.seek(clus_lba(root) * 512)
        rootdir = bytearray(f.read(csize))
        slot = None
        for i in range(csize // 32):
            if rootdir[i * 32] in (0x00, 0xE5):
                slot = i
                break
        if slot is None:
            raise SystemExit('root directory is full')
        stem, _, ext = card_name.partition('.')
        name = (stem.upper()[:8].ljust(8) + ext.upper()[:3].ljust(3)).encode('ascii')
        e = bytearray(32)
        e[0:11] = name
        e[11] = 0x20
        struct.pack_into('<H', e, 20, (chain[0] >> 16) & 0xFFFF)
        struct.pack_into('<H', e, 26, chain[0] & 0xFFFF)
        struct.pack_into('<I', e, 28, len(data))
        rootdir[slot * 32:(slot + 1) * 32] = e
        if slot + 1 < csize // 32:
            rootdir[(slot + 1) * 32] = 0
        f.seek(clus_lba(root) * 512)
        f.write(rootdir)
    print('injected %s as %s (%d B, cluster %#x)' % (host_file, card_name, len(data), chain[0]))
    return 0


if __name__ == '__main__':
    sys.exit(main())
