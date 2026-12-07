"""Read-only PTP 0xF032 deep diagnostic reader for live Z62APP.BIN internal variables."""
from __future__ import annotations

import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / 'work' / 'ptpread'))
import dump_symbols as ds  # noqa: E402
import ptp_read as P       # noqa: E402


def main() -> int:
    ds.build(HERE / 'z62_precapture_main.c')
    syms = ds.symbols()

    dev, ep_in, ep_out = P.open_usb(None, 6000)
    link = P.Link(dev, ep_in, ep_out, 6000)
    try:
        link.open_session(reuse=True)
        anc = struct.unpack('<II', link.read_mem(0xC18AEDB8, 8))[0]
        st = struct.unpack('<12I', link.read_mem(anc, 48))
        img = st[8]
        print(f'Module base = 0x{img:08x}, mem_sz = {st[9]}, z62_main = 0x{syms.get("z62_main", 0):x}')

        def r_u32(name: str, cnt: int = 1):
            if name not in syms:
                return None
            addr = img + syms[name]
            vals = struct.unpack(f'<{cnt}I', link.read_mem(addr, 4 * cnt))
            return vals[0] if cnt == 1 else vals

        for nm in [
            'enabled', 'enable_request', 'enable_servicing', 'in_flight', 'file_done',
            'half', 'half_latch', 'triggered', 'full_latch', 'full_released', 'control',
            'frames', 'published', 'cycle_done', 'owned', 'continuation', 'cycle_card_count',
            'task_result', 'backend_result', 'io_result', 'close_result', 'last_id', 'saved_id',
            'file_calls', 'file_format', 'destination_before', 'destination_value', 'destination_phase',
            'destination_target', 'destination_set_result', 'destination_restore_result',
            'card_expected', 'card_finished', 'card_tracked', 'card_exposures',
            'card_image_count', 'card_image_next', 'card_peer_inflight', 'reordered_notices',
            'card_queue_pre_done', 'card_queue_post_seen', 'card_queue_cancelled',
            'ring_count', 'ring_peak', 'ring_bytes', 'ring_raw_bytes', 'ring_jpeg_bytes',
            'ring_busy', 'cache_saves', 'drain_timed_out', 'peer_active',
        ]:
            v = r_u32(nm, 1)
            if v is not None:
                print(f'  {nm:28s} = {v} (0x{v:08x})')

        for nm, cnt in [
            ('stream', 13), ('checks', 8), ('fallback', 8), ('shot', 8), ('card', 8),
            ('cycle_stats', 8), ('store_plan', 8), ('store_stats', 12),
            ('card_close_stats', 4), ('card_burst_stats', 4), ('metadata_stats', 5),
            ('peer_recovery', 5), ('admission', 6), ('file_observed', 11),
            ('z62_burst_snap', 32),
        ]:
            v = r_u32(nm, cnt)
            if v is not None:
                print(f'  {nm:20s}[{cnt:2d}] = {[hex(x) if x > 255 else x for x in v]}')
        return 0
    finally:
        import usb.util as util
        util.dispose_resources(dev)


if __name__ == '__main__':
    raise SystemExit(main())
