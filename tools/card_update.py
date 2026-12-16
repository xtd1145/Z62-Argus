"""Update only the card module from a computer. Never writes camera firmware."""
import argparse
import hashlib
import os
from pathlib import Path
import struct
import tempfile
import zlib


def validate(data):
    if not 128 <= len(data) <= 1048576:
        raise ValueError('invalid module length')
    magic, abi, target, length, image, bss, entry, count, crc = struct.unpack_from('<9I', data)
    if ((magic, abi, target, length) != (0x4d32365a, 1, 0x01700062, len(data))
            or not image or image % 64 or image+bss > 1048576 or entry % 2 or entry >= image
            or 64+image+4*count != length or any(data[36:64])
            or zlib.crc32(data[:32]+bytes(4)+data[36:]) != crc):
        raise ValueError('invalid Z62M v1 module or CRC')
    previous = -1
    for (off,) in struct.iter_unpack('<I',data[64+image:]):
        if (off <= previous or off % 4 or off+4 > image or
                struct.unpack_from('<I',data,64+off)[0] >= image+bss):
            raise ValueError('invalid relocation')
        previous = off


def preserve(root, data, suffix):
    with tempfile.NamedTemporaryFile(dir=root, prefix="ARGUS-", suffix=suffix, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    path = Path(f.name)
    if path.read_bytes() != data:
        raise OSError(f'readback failed: {path}')
    return path


def update(root, source):
    if root.is_symlink() or not root.is_dir():
        raise ValueError('specify an existing card root')
    data = source.read_bytes()
    validate(data)
    dest = root/'Z62APP.BIN'
    if dest.is_symlink() or (dest.exists() and not dest.is_file()):
        raise ValueError('unexpected target')
    old = dest.read_bytes() if dest.exists() else None
    if old == data:
        print('Already installed')
        return
    if old is not None:
        backup = preserve(root, old, '.BAK')
        print('Verified backup', backup)
    tmp = preserve(root, data, '.TMP')
    try:
        if dest.is_symlink() or (dest.read_bytes() if dest.exists() else None) != old:
            raise RuntimeError('card changed during update')
        os.replace(tmp, dest)
        if dest.read_bytes() != data:
            raise OSError('final verification failed, keep backup')
        print('Verified module SHA-256', hashlib.sha256(data).hexdigest())
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('root', type=Path, help='mounted memory card root directory')
    ap.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1]/'artifacts/Z62APP.BIN')
    args = ap.parse_args()
    update(args.root, args.source)
