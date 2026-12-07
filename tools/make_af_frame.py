"""Pack, verify, and run Q31 reference inference on B:\\Z62AF.FRM frames for Z62APP.BIN AF replay.

Frame binary contract (`AF_FILE_BYTES = 110,600`):
  - `[0..110591]`     : `192 x 192 x 3` HWC BGR `int8` pixels, letterboxed & quantized via
                        `clip(round(bgr_u8 * 127.0 / 127.5 - 127.0), -127, 127)`
  - `[110592..110595]`: little-endian `u32` magic `0x3146415A` (`'ZAF1'`)
  - `[110596..110599]`: little-endian `u32` IEEE CRC-32 over `[0..110591]`

Works identically both in-repo (`work/z6ii_precapture/make_af_frame.py`) and inside an
extracted standalone sideload pack (`tools/make_af_frame.py`).
"""
from __future__ import annotations

import argparse
import binascii
import json
import re
import struct
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN_SIZE = 192
AF_PIXELS = IN_SIZE * IN_SIZE * 3
AF_FILE_BYTES = AF_PIXELS + 8
ZAF1_MAGIC = 0x3146415A
GATE_MIN_Q16 = 42770
MODE_NAMES = {1: 'Aircraft', 2: 'Vehicle', 3: 'Vessel'}


def resolve_af_assets() -> tuple[Path, Path]:
    for base in (HERE / 'plugin', HERE.parent / 'src' / 'plugin'):
        hdr = base / 'af28_model_data.h'
        wts = base / 'af28_weights.bin'
        if hdr.is_file() and wts.is_file():
            return hdr, wts
    raise FileNotFoundError(f'af28_model_data.h / af28_weights.bin not found near {HERE}')


def synth_int8_pixels(size: int = IN_SIZE) -> np.ndarray:
    yy, xx, cc = np.meshgrid(np.arange(size, dtype=np.int64),
                             np.arange(size, dtype=np.int64),
                             np.arange(3, dtype=np.int64), indexing='ij')
    return ((xx * 7 + yy * 13 + cc * 29) % 255 - 127).astype(np.int8)


def empty_int8_pixels(size: int = IN_SIZE) -> np.ndarray:
    return np.full((size, size, 3), -127, dtype=np.int8)


def image_to_int8_pixels(image_path: Path, size: int = IN_SIZE) -> np.ndarray:
    try:
        import cv2
        img = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError(f'cv2.imread failed on {image_path}')
        h, w = img.shape[:2]
        scale = min(size / w, size / h)
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized_bgr = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
    except ImportError:
        from PIL import Image
        im = Image.open(image_path).convert('RGB')
        w, h = im.size
        scale = min(size / w, size / h)
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized_rgb = np.asarray(im.resize((nw, nh), Image.Resampling.BOX), dtype=np.uint8)
        resized_bgr = resized_rgb[:, :, ::-1]
    canvas = np.zeros((size, size, 3), dtype=np.uint8)
    ox, oy = (size - nw) // 2, (size - nh) // 2
    canvas[oy:oy + nh, ox:ox + nw] = resized_bgr
    q = np.clip(np.round(canvas.astype(np.float64) * 127.0 / 127.5 - 127.0), -127, 127)
    return q.astype(np.int8)


def pack_zaf1(pixels_i8: np.ndarray) -> bytes:
    arr = np.ascontiguousarray(pixels_i8, dtype=np.int8)
    if arr.shape != (IN_SIZE, IN_SIZE, 3):
        raise ValueError(f'Expected ({IN_SIZE}, {IN_SIZE}, 3) int8 array, got {arr.shape}')
    raw = arr.tobytes()
    crc = binascii.crc32(raw) & 0xFFFFFFFF
    return raw + struct.pack('<II', ZAF1_MAGIC, crc)


def unpack_zaf1(blob: bytes) -> np.ndarray:
    if len(blob) != AF_FILE_BYTES:
        raise ValueError(f'Expected {AF_FILE_BYTES} bytes, got {len(blob)}')
    magic, crc = struct.unpack_from('<II', blob, AF_PIXELS)
    if magic != ZAF1_MAGIC:
        raise ValueError(f'Bad ZAF1 magic {magic:#010x}')
    calc = binascii.crc32(blob[:AF_PIXELS]) & 0xFFFFFFFF
    if calc != crc:
        raise ValueError(f'CRC32 mismatch: file={crc:#010x} computed={calc:#010x}')
    return np.frombuffer(blob[:AF_PIXELS], dtype=np.int8).reshape(IN_SIZE, IN_SIZE, 3).copy()


def load_c_model_tables() -> dict:
    hdr_path, wts_path = resolve_af_assets()
    text = hdr_path.read_text(encoding='utf-8')
    layers = []
    for m in re.finditer(
        r'\{(\d+),(\d+),(\d+),(\d+),(\d+),(\d+),\s*(\d+)u,(\d+)u,(\d+)u,(\d+)u\}', text
    ):
        vals = [int(x) for x in m.groups()]
        layers.append(dict(
            kind=vals[0], cin=vals[1], cout=vals[2], k=vals[3], stride=vals[4],
            relu6=vals[5], w_off=vals[6], b_off=vals[7], m_fix=vals[8], hi=vals[9],
        ))

    def _arr(name: str) -> list[int]:
        sec = re.search(rf'{name}\[\d+\]\s*=\s*\{{([^}}]+)\}}', text, re.S)
        if not sec:
            raise ValueError(f'Missing {name} in {hdr_path}')
        return [int(x.rstrip('u')) for x in re.findall(r'\d+u?', sec.group(1))]

    return {
        'layers': layers,
        'head_q16': _arr('HEAD_Q16'),
        'sig_tab': _arr('SIG_TAB'),
        'exp_tab': _arr('EXP_TAB'),
        'weights': wts_path.read_bytes(),
    }


def forward_q31_reference(pixels_i8: np.ndarray, model: dict | None = None) -> np.ndarray:
    """Bit-exact Python replica of `af_layer_slice()` Q31 fixed-point inference."""
    if model is None:
        model = load_c_model_tables()
    wts = model['weights']
    x = pixels_i8.astype(np.int64)
    for g in model['layers']:
        cin, cout, s = g['cin'], g['cout'], g['stride']
        side = x.shape[0]
        nxt = side if s == 1 else (side + 1) // 2
        bias = np.frombuffer(wts, dtype='<i4', count=cout, offset=g['b_off']).astype(np.int64)
        if g['kind'] == 0:
            wk = np.frombuffer(wts, dtype=np.int8, count=cout * 9, offset=g['w_off']).reshape(cout, 3, 3).astype(np.int64)
            xp = np.zeros((side + 2, side + 2, cin), dtype=np.int64)
            xp[1:1 + side, 1:1 + side, :] = x
            acc = np.broadcast_to(bias[None, None, :], (nxt, nxt, cout)).copy()
            for ky in range(3):
                for kx in range(3):
                    xs = xp[ky:ky + s * (nxt - 1) + 1:s, kx:kx + s * (nxt - 1) + 1:s, :]
                    acc += xs * wk[:, ky, kx][None, None, :]
        else:
            wk = np.frombuffer(wts, dtype=np.int8, count=cout * cin, offset=g['w_off']).reshape(cout, cin).T.astype(np.int64)
            acc = np.einsum('hwc,co->hwo', x, wk) + bias[None, None, :]
        val = (acc * int(g['m_fix']) + (1 << 30)) >> 31
        lo = 0 if g['relu6'] else -127
        x = np.clip(val, lo, int(g['hi'])).astype(np.int8).astype(np.int64)
    return x.astype(np.int8)


def _c_div_trunc(a: int, b: int) -> int:
    return -((-a) // b) if a < 0 else (a // b)


def _af_lookup(x: int, offset: int, last: int, table: list[int]) -> int:
    p = x + offset
    if p <= 0:
        return table[0]
    if p >= last * 4096:
        return table[last]
    i = p >> 12
    return table[i] + (((table[i + 1] - table[i]) * (p & 4095)) >> 12)


def _af_bound(q16: int) -> int:
    return 0 if q16 <= 0 else (192 if q16 >= 192 * 65536 else (q16 >> 16))


def decode_q16_reference(head_i8: np.ndarray, mode: int, model: dict | None = None) -> dict:
    """Bit-exact Python replica of `af_decode()` Q16 box/tier decoder."""
    if model is None:
        model = load_c_model_tables()
    hq = model['head_q16']
    sig_tab = model['sig_tab']
    exp_tab = model['exp_tab']
    flat = head_i8.reshape(144, 9).astype(int)
    s8 = int(flat[:, 8].sum())
    gate_q16 = _c_div_trunc(s8 * hq[8], 144)
    if gate_q16 < GATE_MIN_Q16:
        return {'status': 4, 'status_name': 'AF_EMPTY', 'gate_q16': gate_q16, 'xy0': 0, 'xy1': 0, 'box': None}
    best = -192968
    xy0 = xy1 = 0
    hit = False
    for p in range(144):
        h = flat[p]
        obj = int(h[4]) * hq[4]
        if obj <= best:
            continue
        cls = 5
        for k in (6, 7):
            if int(h[k]) * hq[k] > int(h[cls]) * hq[cls]:
                cls = k
        if cls - 4 != mode:
            continue
        w = _af_lookup(int(h[2]) * hq[2], 163840, 80, exp_tab) * 256
        height = _af_lookup(int(h[3]) * hq[3], 163840, 80, exp_tab) * 256
        area = w * height
        if area < ((192 * 192 << 32) * 2 // 100) or area > ((192 * 192 << 32) * 45 // 100):
            continue
        cx = ((p % 12) * 65536 + _af_lookup(int(h[0]) * hq[0], 524288, 256, sig_tab)) * 16
        cy = ((p // 12) * 65536 + _af_lookup(int(h[1]) * hq[1], 524288, 256, sig_tab)) * 16
        x0 = _af_bound(cx - _c_div_trunc(w, 2))
        x1 = _af_bound(cx + _c_div_trunc(w, 2))
        y0 = _af_bound(cy - _c_div_trunc(height, 2))
        y1 = _af_bound(cy + _c_div_trunc(height, 2))
        if x0 >= x1 or y0 >= y1:
            continue
        xy0 = x0 | (y0 << 16)
        xy1 = x1 | (y1 << 16)
        best = obj
        hit = True
    return {
        'status': 5 if hit else 4,
        'status_name': 'AF_HIT' if hit else 'AF_EMPTY',
        'gate_q16': gate_q16,
        'xy0': xy0,
        'xy1': xy1,
        'box': [xy0 & 0xFFFF, xy0 >> 16, xy1 & 0xFFFF, xy1 >> 16] if hit else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='Pack or verify Nikon Z 6II AF replay frames (B:\\Z62AF.FRM)')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_pack = sub.add_parser('pack', help='Convert an image or preset into Z62AF.FRM')
    src = p_pack.add_mutually_exclusive_group(required=True)
    src.add_argument('--input', type=Path, help='Input JPEG/PNG/BMP image path')
    src.add_argument('--preset', choices=('synth', 'empty'), help='Built-in deterministic int8 tensor')
    p_pack.add_argument('--output', type=Path, required=True, help='Output .FRM path (e.g. B:\\Z62AF.FRM)')
    p_pack.add_argument('--infer', action='store_true', help='Also run Q31 reference inference summary')

    p_ver = sub.add_parser('verify', help='Verify ZAF1 magic/CRC32 and optionally run Q31 inference')
    p_ver.add_argument('frame', type=Path, help='Path to Z62AF.FRM')
    p_ver.add_argument('--infer', action='store_true', help='Run 21-layer Q31 reference forward + decode')

    args = ap.parse_args()
    if args.cmd == 'pack':
        if args.input is not None:
            px = image_to_int8_pixels(args.input)
        elif args.preset == 'synth':
            px = synth_int8_pixels()
        else:
            px = empty_int8_pixels()
        blob = pack_zaf1(px)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(blob)
        crc = struct.unpack_from('<I', blob, AF_PIXELS + 4)[0]
        rep: dict = {'output': str(args.output), 'bytes': len(blob), 'magic': 'ZAF1', 'crc32': f'{crc:#010x}'}
        if args.infer:
            model = load_c_model_tables()
            head = forward_q31_reference(px, model)
            rep['modes'] = {name: decode_q16_reference(head, m, model) for m, name in MODE_NAMES.items()}
        print(json.dumps(rep, indent=2))
        return 0

    blob = args.frame.read_bytes()
    px = unpack_zaf1(blob)
    crc = struct.unpack_from('<I', blob, AF_PIXELS + 4)[0]
    rep = {'frame': str(args.frame), 'bytes': len(blob), 'magic': 'ZAF1', 'crc32': f'{crc:#010x}', 'valid': True}
    if args.infer:
        model = load_c_model_tables()
        head = forward_q31_reference(px, model)
        rep['modes'] = {name: decode_q16_reference(head, m, model) for m, name in MODE_NAMES.items()}
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
