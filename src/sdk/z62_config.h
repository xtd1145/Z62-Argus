/* SPDX-License-Identifier: MIT */
/* Z 6II C 1.70 (eg1850_mas_01700) Dual-Record CRC On-Card Config Persistence.
 *
 * Alternates writes between B:\Z62APP.CFG (slot 0) and B:\Z62APP.CF2 (slot 1)
 * with monotonic sequence numbers, bitwise complements, IEEE CRC-32, and
 * immediate readback verification. Boot picks the newest valid record so an
 * interrupted write falls back cleanly to the previous valid record.
 *
 * All card writes run asynchronously on worker_step() only when capture,
 * ring DMA, and native card queues are completely idle.
 */
#ifndef Z62_CONFIG_H
#define Z62_CONFIG_H

#include "z62.h"

#define Z62_CFG_FN(a, ret, ...) ((ret (*)(__VA_ARGS__))(a))
#define Z62_CFG_FS_OK      0x043a0080u
#define Z62_CFG_MAGIC      0x3143365Au /* 'Z6C1' */
#define Z62_CFG_VERSION    1u
#define Z62_CFG_BYTES      32u

/* Verified Z 6II C 1.70 (eg1850_mas_01700) synchronous SD file-object API: */
#define Z62_FN_FS_INIT     0x104d67a5u
#define Z62_FN_FS_OPEN_RD  0x104d67a9u
#define Z62_FN_FS_READ     0x104d6927u
#define Z62_FN_FS_CLOSE_RD 0x104d6835u
#define Z62_FN_FS_OPEN_WR  0x105c1897u
#define Z62_FN_FS_WRITE    0x105c17e5u
#define Z62_FN_FS_CLOSE_WR 0x105c1749u
#define Z62_FN_DCACHE_CLN  0x1034bdadu
#define Z62_FN_DCACHE_INV  0x1034bde9u

struct z62_precap_cfg {
    z62_u32 enabled;        /* 0 = Off, 1 = On */
    z62_u32 duration_index; /* 0..3 -> 0.3, 0.5, 0.7, 1.0 s */
    z62_u32 start_mode;     /* 0 = Half-press, 1 = AF-ON, 2 = Either */
};

struct z62_cfg_state {
    struct z62_precap_cfg current;
    struct z62_precap_cfg desired;
    z62_u32 seq;
    z62_u32 next_slot;      /* 0 -> B:\Z62APP.CFG, 1 -> B:\Z62APP.CF2 */
    volatile z62_u32 dirty;
    z62_u32 boot_source;    /* 0 = defaults, 1 = slot A, 2 = slot B, 3 = fallback */
    z62_u32 saves_ok;
    z62_u32 save_errors;
    z62_u32 last_error;
};

static struct z62_cfg_state z62_cfg = {
    .current = {0u, 3u, 2u},
    .desired = {0u, 3u, 2u},
    .seq = 0u,
    .next_slot = 0u,
    .dirty = 0u,
};

static const char *const z62_cfg_names[2] = {
    "Z62APP.CFG",
    "Z62APP.CF2",
};

static inline z62_u32 z62_crc32_update(z62_u32 crc,const void *buf,z62_u32 len)
{
    const unsigned char *p = (const unsigned char *)buf;
    for (z62_u32 i = 0; i < len; ++i) {
        crc ^= (z62_u32)p[i];
        for (z62_u32 b = 0; b < 8; ++b)
            crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
    }
    return crc;
}

static inline z62_u32 z62_cfg_crc32(const void *buf, z62_u32 len)
{
    return ~z62_crc32_update(0xffffffffu,buf,len);
}

/* Remote CFG starts with "#Z22:" followed by eight hex CRC digits and LF.
 * A valid prefix protects everything after it, including any UTF-8 BOM. */
static inline z62_u32 z62_cfg_body(const unsigned char *b, z62_u32 n)
{
    if (n < 5u || b[0]!='#' || b[1]!='Z' || b[2]!='2' || b[3]!='2' || b[4]!=':') return 0u;
    if (n<=14u || b[13]!='\n') return n;
    z62_u32 crc=0;
    for(z62_u32 i=5u;i<13u;++i) {
        unsigned char c=b[i];
        if(c>='0' && c<='9') crc=crc*16u+c-'0';
        else if(c>='A' && c<='F') crc=crc*16u+c-'A'+10u;
        else return n;
    }
    return ~z62_crc32_update(~0u,b+14u,n-14u)==crc ? 14u : n;
}

static inline z62_u32 z62_cfg_pack(const struct z62_precap_cfg *c)
{
    return (c->enabled & 1u) |
           ((c->duration_index & 0xffu) << 8) |
           ((c->start_mode & 0xffu) << 16);
}

static inline z62_u32 z62_cfg_unpack(z62_u32 packed, struct z62_precap_cfg *out)
{
    z62_u32 en = packed & 0xffu;
    z62_u32 dur = (packed >> 8) & 0xffu;
    z62_u32 st = (packed >> 16) & 0xffu;
    z62_u32 hi = (packed >> 24) & 0xffu;
    if (en > 1u || dur > 3u || st > 2u || hi != 0u)
        return 0;
    out->enabled = en;
    out->duration_index = dur;
    out->start_mode = st;
    return 1;
}

static inline z62_u32 z62_cfg_read_slot(z62_u32 slot, struct z62_precap_cfg *out, z62_u32 *seq_out)
{
    z62_u32 file[10], actual = 0;
    _Alignas(64) z62_u32 data[16];
    for (z62_u32 i = 0; i < 10; ++i) ((volatile z62_u32 *)file)[i] = 0;
    for (z62_u32 i = 0; i < 16; ++i) ((volatile z62_u32 *)data)[i] = 0;

    char path[16];
    z62_card_path(path, z62_boot_drive, z62_cfg_names[slot & 1u]);
    Z62_CFG_FN(Z62_FN_FS_INIT, void, z62_u32 *, const char *)(file, path);
    if (Z62_CFG_FN(Z62_FN_FS_OPEN_RD, z62_u32, z62_u32 *, z62_u32, z62_u32)(file, 0, 0) != Z62_CFG_FS_OK)
        return 0;

    z62_u32 size = file[6], result = 1;
    if (size == Z62_CFG_BYTES && file[7] == 0) {
        /* Native reader requires capacity = size + 1 beyond EOF. */
        struct { z62_u32 kind; void *buffer; z62_u32 capacity; } req = {1, data, Z62_CFG_BYTES + 1u};
        Z62_CFG_FN(Z62_FN_DCACHE_INV, void, void *, z62_u32)(data, sizeof(data));
        result = Z62_CFG_FN(Z62_FN_FS_READ, z62_u32, z62_u32 *, void *, z62_u32, z62_u32 *)(
            file, &req, Z62_CFG_BYTES + 1u, &actual);
        Z62_CFG_FN(Z62_FN_DCACHE_INV, void, void *, z62_u32)(data, sizeof(data));
    }
    z62_u32 closed = Z62_CFG_FN(Z62_FN_FS_CLOSE_RD, z62_u32, z62_u32 *)(file);
    if (result != Z62_CFG_FS_OK || closed != Z62_CFG_FS_OK || actual != Z62_CFG_BYTES)
        return 0;
    if (data[0] != Z62_CFG_MAGIC || data[1] != Z62_CFG_VERSION || !data[2] ||
        data[4] != ~data[2] || data[5] != ~data[3] || data[6] != 0u)
        return 0;
    if (z62_cfg_crc32(data, 28u) != data[7])
        return 0;
    if (!z62_cfg_unpack(data[3], out))
        return 0;
    *seq_out = data[2];
    return 1;
}

static inline z62_u32 z62_cfg_write_slot(z62_u32 slot, const struct z62_precap_cfg *cfg, z62_u32 seq)
{
    _Alignas(64) z62_u32 data[16];
    for (z62_u32 i = 0; i < 16; ++i) ((volatile z62_u32 *)data)[i] = 0;

    z62_u32 packed = z62_cfg_pack(cfg);
    data[0] = Z62_CFG_MAGIC;
    data[1] = Z62_CFG_VERSION;
    data[2] = seq;
    data[3] = packed;
    data[4] = ~seq;
    data[5] = ~packed;
    data[6] = 0u;
    data[7] = z62_cfg_crc32(data, 28u);

    struct { z62_u32 kind; void *buffer; z62_u32 capacity; } req = {1, data, Z62_CFG_BYTES};
    z62_u32 actual = 0;
    char path[16];
    z62_card_path(path, z62_boot_drive, z62_cfg_names[slot & 1u]);
    int fd = Z62_CFG_FN(Z62_FN_FS_OPEN_WR, int, const char *, z62_u32)(path, 0);
    if (fd < 0) return 1u;

    Z62_CFG_FN(Z62_FN_DCACHE_CLN, void, const void *, z62_u32)(data, sizeof(data));
    z62_u32 wr = Z62_CFG_FN(Z62_FN_FS_WRITE, z62_u32, int, void *, z62_u32, z62_u32 *)(
        fd, &req, Z62_CFG_BYTES, &actual);
    z62_u32 cl = Z62_CFG_FN(Z62_FN_FS_CLOSE_WR, z62_u32, int)(fd);
    if (wr || cl || actual != Z62_CFG_BYTES)
        return 2u;

    /* Immediate readback verification on SD volume. */
    struct z62_precap_cfg verify = {0, 0, 0};
    z62_u32 vseq = 0;
    if (!z62_cfg_read_slot(slot & 1u, &verify, &vseq))
        return 3u;
    if (vseq != seq || z62_cfg_pack(&verify) != packed)
        return 4u;
    return 0u;
}

static inline void z62_cfg_boot_load(void)
{
    struct z62_precap_cfg a = {0}, b = {0};
    z62_u32 seq_a = 0, seq_b = 0;
    z62_u32 ok_a = z62_cfg_read_slot(0u, &a, &seq_a);
    z62_u32 ok_b = z62_cfg_read_slot(1u, &b, &seq_b);

    if (ok_a && ok_b) {
        if ((int)(seq_b - seq_a) > 0) {
            z62_cfg.current = b;
            z62_cfg.desired = b;
            z62_cfg.seq = seq_b;
            z62_cfg.next_slot = 0u;
            z62_cfg.boot_source = 2u;
        } else {
            z62_cfg.current = a;
            z62_cfg.desired = a;
            z62_cfg.seq = seq_a;
            z62_cfg.next_slot = 1u;
            z62_cfg.boot_source = 1u;
        }
    } else if (ok_a) {
        z62_cfg.current = a;
        z62_cfg.desired = a;
        z62_cfg.seq = seq_a;
        z62_cfg.next_slot = 1u;
        /* Sequence 1,3,5.. are written to slot A by construction, so a lone
         * valid A record is the newest record, not a fallback. */
        z62_cfg.boot_source = 1u;
    } else if (ok_b) {
        z62_cfg.current = b;
        z62_cfg.desired = b;
        z62_cfg.seq = seq_b;
        z62_cfg.next_slot = 0u;
        /* Even sequences are written to slot B: a lone even B is the newest
         * record; a lone odd B means the newer slot A record is missing. */
        z62_cfg.boot_source = (seq_b & 1u) ? 3u : 2u;
    } else {
        z62_cfg.current = (struct z62_precap_cfg){0u, 3u, 2u};
        z62_cfg.desired = z62_cfg.current;
        z62_cfg.seq = 0u;
        z62_cfg.next_slot = 0u;
        z62_cfg.boot_source = 0u;
    }
    __atomic_store_n(&z62_cfg.dirty, 0u, __ATOMIC_RELEASE);
}

static inline void z62_cfg_request_save(z62_u32 en, z62_u32 dur, z62_u32 start)
{
    z62_cfg.desired.enabled = en ? 1u : 0u;
    z62_cfg.desired.duration_index = dur <= 3u ? dur : 3u;
    z62_cfg.desired.start_mode = start <= 2u ? start : 2u;
    __atomic_store_n(&z62_cfg.dirty, 1u, __ATOMIC_RELEASE);
}

static inline z62_u32 z62_cfg_service_idle(void)
{
    if (!__atomic_load_n(&z62_cfg.dirty, __ATOMIC_ACQUIRE))
        return 0u;
    __atomic_store_n(&z62_cfg.dirty, 0u, __ATOMIC_RELEASE);

    struct z62_precap_cfg snap = z62_cfg.desired;
    if (z62_cfg.seq != 0u && z62_cfg_pack(&snap) == z62_cfg_pack(&z62_cfg.current))
        return 0u;

    z62_u32 next_seq = z62_cfg.seq + 1u;
    if (!next_seq) next_seq = 1u;
    z62_u32 slot = z62_cfg.next_slot & 1u;
    z62_u32 err = z62_cfg_write_slot(slot, &snap, next_seq);
    if (!err) {
        z62_cfg.current = snap;
        z62_cfg.seq = next_seq;
        z62_cfg.next_slot = slot ^ 1u;
        ++z62_cfg.saves_ok;
        z62_cfg.last_error = 0u;
        return 1u;
    }
    ++z62_cfg.save_errors;
    z62_cfg.last_error = err;
    return 0u;
}

#endif /* Z62_CONFIG_H */
