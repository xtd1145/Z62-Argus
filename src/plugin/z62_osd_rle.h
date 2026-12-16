/* SPDX-License-Identifier: MIT */
/* Z6 II C 1.70 Argus Sideload Submodule: Ultra-Compact RLE OSD Telemetry ('Z6OR' v3)
 *
 * Keeps total Z62APP.BIN (image + bss) strictly under 1.00 MiB (< 1,048,576 B)
 * so it loads cleanly on both Argus v1 and v2 hosts:
 *   - 2x2 subsampled 512x341 OSD plane (87,296 pairs -> 4x faster Cortex-A9 scan)
 *   - 4-byte/pair encoding (Y0, Y1, U4|V4, A0_4|A1_4) in a single 56 KiB BSS buffer
 *   - Busy-bit sequence lock (bit31 of seq) for tear-free host 0xF032 reads
 *   - ~40-50 KiB payload -> <2 ms over USB 3.0!
 */
#ifndef Z62_OSD_RLE_H
#define Z62_OSD_RLE_H

#define Z62_OSD_RLE_TELEM     0xC5EFFF00u
#define Z62_OSD_RLE_MAGIC     0x524F365Au /* 'Z6OR' */
#define Z62_OSD_RLE_VER       3u          /* v3: 512x341, 4 bytes per 2-pixel pair */

#define Z62_OSD_SRC_W         1024u
#define Z62_OSD_SRC_H         682u
#define Z62_OSD_SRC_PAIRS_ROW (Z62_OSD_SRC_W / 2u) /* 512 pairs per source row */
#define Z62_OSD_W             512u
#define Z62_OSD_H             341u
#define Z62_OSD_PAIRS_ROW     (Z62_OSD_W / 2u)     /* 256 pairs per output row */
#define Z62_OSD_PAIRS         (Z62_OSD_PAIRS_ROW * Z62_OSD_H) /* 87296 */
#define Z62_OSD_ALPHA_OFFSET  0x00155000u

/* Verified OSD state block base (osd-sync-ram-map.json, E1). Non-zero once UI is active. */
#define Z62_OSD_STATE_BASE    0xC202BF40u
#define Z62_OSD_BANK_0        0xDC4A7000u
#define Z62_OSD_BANK_1        0xDC82B000u
#define Z62_OSD_BANK_2        0xDCBAF000u

#define Z62_OSD_RLE_CAP       (56u * 1024u) /* 56 KiB BSS -> total module < 1.00 MiB */
#define Z62_OSD_MAX_RUN       4095u
#define Z62_OSD_POLL_DIV      4u            /* 4 * 50 ms = 200 ms (~5 Hz) */
#define Z62_OSD_MIN_NZ_SAMPLE 3u
#define Z62_OSD_MIN_NZ_PX     250u          /* 1/4 of 1000 px at half-res */

static unsigned char z62_osd_rle_buf[Z62_OSD_RLE_CAP];
static z62_u32 z62_osd_seq;
static z62_u32 z62_osd_last_fp;
static z62_u32 z62_osd_last_bank;
static z62_u32 z62_osd_pack_ticks;
static z62_u32 z62_osd_div_cnt;
static z62_u32 z62_osd_bank_hash[3];

static void z62_osd_publish_header(
    z62_u32 seq_word,
    z62_u32 status,
    z62_u32 rle_bytes,
    z62_u32 hash,
    z62_u32 bank_color,
    z62_u32 nonzero_px
)
{
    volatile z62_u32 *t = (volatile z62_u32 *)Z62_OSD_RLE_TELEM;
    t[0] = Z62_OSD_RLE_MAGIC;
    t[1] = Z62_OSD_RLE_VER;
    t[3] = status;
    t[4] = Z62_OSD_W;
    t[5] = Z62_OSD_H;
    t[6] = (z62_u32)z62_osd_rle_buf;
    t[7] = rle_bytes;
    t[8] = hash;
    t[9] = bank_color;
    t[10] = bank_color ? (bank_color + Z62_OSD_ALPHA_OFFSET) : 0u;
    t[11] = nonzero_px;
    t[12] = z62_osd_pack_ticks;
    t[13] = Z62_OSD_RLE_CAP;
    t[14] = 0u;
    t[15] = ~Z62_OSD_RLE_MAGIC;
    __asm__ volatile("dmb sy" ::: "memory");
    t[2] = seq_word;
}

static void z62_osd_rle_init(void)
{
    z62_osd_seq = 0u;
    z62_osd_last_fp = 0u;
    z62_osd_last_bank = 0u;
    z62_osd_pack_ticks = 0u;
    z62_osd_div_cnt = 0u;
    z62_osd_bank_hash[0] = 0u;
    z62_osd_bank_hash[1] = 0u;
    z62_osd_bank_hash[2] = 0u;
    z62_osd_publish_header(0u, 1u, 0u, 0u, 0u, 0u);
}

/* Lightweight prime-stride fingerprint over full source bank (~1,358 samples). */
static z62_u32 z62_osd_bank_fingerprint(z62_u32 bank_color, z62_u32 *out_nz)
{
    const volatile z62_u32 *color_u32 = (const volatile z62_u32 *)bank_color;
    const volatile unsigned short *alpha_u16 =
        (const volatile unsigned short *)(bank_color + Z62_OSD_ALPHA_OFFSET);
    const z62_u32 src_pairs = Z62_OSD_SRC_PAIRS_ROW * Z62_OSD_SRC_H;
    z62_u32 h = 2166136261u ^ bank_color;
    z62_u32 nz = 0u;
    for (z62_u32 p = 0u; p < src_pairs; p += 257u) {
        z62_u32 a16 = (z62_u32)alpha_u16[p];
        if (!a16)
            continue;
        ++nz;
        h ^= (p ^ (a16 << 16) ^ color_u32[p]);
        h *= 16777619u;
    }
    if (out_nz)
        *out_nz = nz;
    return h;
}

/* Sample one 512x341 output pair (out_p) from source even row y*2, even pairs x*2 and x*2+1. */
static inline z62_u32 z62_osd_sample_alpha_pair(
    const volatile unsigned short *alpha_u16,
    z62_u32 out_y,
    z62_u32 out_pair_x
)
{
    z62_u32 base = (out_y * 2u) * Z62_OSD_SRC_PAIRS_ROW + (out_pair_x * 2u);
    z62_u32 a0 = (z62_u32)(alpha_u16[base] & 0xFFu);
    z62_u32 a1 = (z62_u32)(alpha_u16[base + 1u] & 0xFFu);
    return ((a0 >> 4) & 0x0Fu) | (((a1 >> 4) & 0x0Fu) << 4);
}

static void z62_osd_rle_poll(void)
{
    if (WORD(Z62_OSD_STATE_BASE) == 0u && WORD(Z62_OSD_STATE_BASE + 4u) == 0u)
        return;

    if (++z62_osd_div_cnt < Z62_OSD_POLL_DIV)
        return;
    z62_osd_div_cnt = 0u;

    const z62_u32 banks[3] = { Z62_OSD_BANK_0, Z62_OSD_BANK_1, Z62_OSD_BANK_2 };
    z62_u32 picked_bank = 0u;
    z62_u32 picked_fp = 0u;
    z62_u32 best_nz = 0u;

    for (z62_u32 b = 0u; b < 3u; ++b) {
        z62_u32 nz = 0u;
        z62_u32 fp = z62_osd_bank_fingerprint(banks[b], &nz);
        if (z62_osd_seq != 0u && fp != z62_osd_bank_hash[b] && nz >= Z62_OSD_MIN_NZ_SAMPLE) {
            picked_bank = banks[b];
            picked_fp = fp;
        }
        z62_osd_bank_hash[b] = fp;
        if (z62_osd_seq == 0u && nz >= best_nz && nz >= Z62_OSD_MIN_NZ_SAMPLE) {
            best_nz = nz;
            picked_bank = banks[b];
            picked_fp = fp;
        }
    }

    ++z62_osd_pack_ticks;
    if (!picked_bank || (z62_osd_seq != 0u && picked_bank == z62_osd_last_bank && picked_fp == z62_osd_last_fp)) {
        volatile z62_u32 *t = (volatile z62_u32 *)Z62_OSD_RLE_TELEM;
        t[12] = z62_osd_pack_ticks;
        return;
    }

    const volatile z62_u32 *color_u32 = (const volatile z62_u32 *)picked_bank;
    const volatile unsigned short *alpha_u16 =
        (const volatile unsigned short *)(picked_bank + Z62_OSD_ALPHA_OFFSET);

    /* Mark buffer busy (bit31) while writing in-place. */
    volatile z62_u32 *t = (volatile z62_u32 *)Z62_OSD_RLE_TELEM;
    t[2] = z62_osd_seq | 0x80000000u;
    __asm__ volatile("dmb sy" ::: "memory");

    z62_u32 out = 0u;
    z62_u32 status = 0u;
    z62_u32 nonzero_px = 0u;
    z62_u32 p = 0u;

    while (p < Z62_OSD_PAIRS) {
        if ((p & 16383u) == 0u && p != 0u)
            delay(1);

        while (p < Z62_OSD_PAIRS) {
            z62_u32 oy = p >> 8; /* / 256 */
            z62_u32 ox = p & 255u;
            if (z62_osd_sample_alpha_pair(alpha_u16, oy, ox) != 0u)
                break;
            ++p;
        }
        if (p >= Z62_OSD_PAIRS)
            break;

        z62_u32 run_start = p;
        z62_u32 run_len = 0u;
        while (p < Z62_OSD_PAIRS && run_len < Z62_OSD_MAX_RUN) {
            z62_u32 oy = p >> 8;
            z62_u32 ox = p & 255u;
            if (z62_osd_sample_alpha_pair(alpha_u16, oy, ox) == 0u)
                break;
            ++p;
            ++run_len;
        }

        z62_u32 need = 4u + run_len * 4u + 4u;
        if (out + need > Z62_OSD_RLE_CAP) {
            status = 2u;
            break;
        }

        z62_u32 hdr = (run_start & 0xFFFFFu) | ((run_len & 0xFFFu) << 20);
        z62_osd_rle_buf[out++] = (unsigned char)(hdr & 0xFFu);
        z62_osd_rle_buf[out++] = (unsigned char)((hdr >> 8) & 0xFFu);
        z62_osd_rle_buf[out++] = (unsigned char)((hdr >> 16) & 0xFFu);
        z62_osd_rle_buf[out++] = (unsigned char)((hdr >> 24) & 0xFFu);

        for (z62_u32 k = 0u; k < run_len; ++k) {
            z62_u32 idx = run_start + k;
            z62_u32 oy = idx >> 8;
            z62_u32 ox = idx & 255u;
            z62_u32 src_base = (oy * 2u) * Z62_OSD_SRC_PAIRS_ROW + (ox * 2u);
            z62_u32 c0 = color_u32[src_base];
            z62_u32 c1 = color_u32[src_base + 1u];
            z62_u32 aa = z62_osd_sample_alpha_pair(alpha_u16, oy, ox);
            z62_u32 u4 = (c0 >> 20) & 0x0Fu;
            z62_u32 v4 = (c0 >> 28) & 0x0Fu;
            z62_osd_rle_buf[out++] = (unsigned char)(c0 & 0xFFu); /* Y0 */
            z62_osd_rle_buf[out++] = (unsigned char)(c1 & 0xFFu); /* Y1 */
            z62_osd_rle_buf[out++] = (unsigned char)(u4 | (v4 << 4));
            z62_osd_rle_buf[out++] = (unsigned char)aa;
            if (aa & 0x0Fu) ++nonzero_px;
            if (aa & 0xF0u) ++nonzero_px;
        }
    }

    z62_osd_rle_buf[out++] = 0u;
    z62_osd_rle_buf[out++] = 0u;
    z62_osd_rle_buf[out++] = 0u;
    z62_osd_rle_buf[out++] = 0u;

    z62_u32 post_nz = 0u;
    z62_u32 post_fp = z62_osd_bank_fingerprint(picked_bank, &post_nz);
    if (nonzero_px < Z62_OSD_MIN_NZ_PX || post_fp != picked_fp || post_nz < Z62_OSD_MIN_NZ_SAMPLE) {
        /* Restore previous clean seq (clear busy bit). */
        t[2] = z62_osd_seq;
        return;
    }

    z62_osd_seq = (z62_osd_seq + 1u) & 0x7FFFFFFFu;
    if (z62_osd_seq == 0u) z62_osd_seq = 1u;
    z62_osd_last_fp = picked_fp;
    z62_osd_last_bank = picked_bank;
    z62_osd_publish_header(z62_osd_seq, status, out, picked_fp, picked_bank, nonzero_px);
}

#endif
