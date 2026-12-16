/* SPDX-License-Identifier: MIT */
/* Z 6II C 1.70 side-loaded burst helper (SIDELOAD_SPEC.md / BURST_SIDELOAD.md).
 *
 * Included by z62_precapture_main.c after pre_capture.c.  Runs from the
 * pre-capture worker (first pass installs, idle passes poll):
 *
 *   1. read-only probe of real SIF-common (0x1032C9CC, file_off=0x30C9CC)
 *      and SIF-table-B (0x1032CC50) in eg1850_mas_01700 (MAS_BASE=0x10020000)
 *   2. 32-word (128 B) snapshot of the verified SIF Active Mode Parameter
 *      Block at 0xC1867E38..0xC1867EB7 (inside SIF state cluster 0xC1867D38)
 *   3. fail-closed B:\Z62BURST.CFG parser + optional idle-only DRAM masked
 *      field writes (default enable=0, 0 writes on any syntax/range error)
 *   4. verified SDK setting overrides:
 *        - silent=0|1   -> 0x104D273B(&u8_val), verified via 0x1063F9E9(0x057A)
 *        - release=<code> -> 0x104D4B45(&u16_le_mode), verified via 0x104D4A2F()
 *          (e.g. 0x8019 = Continuous H*, updating props 0x0209=1, 0x020A=2)
 *   5. 64 B read-only PTP 0xF032 telemetry block at 0xC5EFFEC0 ('Z6BR')
 *
 * Runtime code-page patching is strictly prohibited: eg1850_mas code pages are
 * mapped read-only by MMU.  All operations here touch only verified DRAM.
 */
#ifndef Z62_BURST_H
#define Z62_BURST_H

#define Z62_BURST_TELEM          0xC5EFFEC0u
#define Z62_BURST_MAGIC          0x5242365Au /* 'Z6BR' */
#define Z62_BURST_PROF_MAGIC     0x3242365Au /* 'Z6B2': poll samples plus completed-cycle evidence */

/* Verified read-only CAPSEQ & Capture SDK timing addresses (MAS_BASE=0x10020000):
 *   - 0x103A54F8: CNTVCT / 48 -> 1 us (48 MHz hardware counter)
 *   - 0xC23D8DB8: 64-bit CAPSEQ shot start timestamp (us), written at 0x1039AC20
 *   - 0xC23D8EB0: 624 B active CAPSEQ shot descriptor (+0x20..0x22 mode, +0x40 target_us)
 *   - 0xC1868290: CAPSEQ state (+0x00 active, +0xAC [0xC186833C] pacer gate)
 *   - 0xC18692D4: Capture SDK continuous state (+1 state_d5, +8 state_dc, +0x44 quota/accum)
 */
#define Z62_CAPSEQ_CNTVCT_HZ     48000000u
#define Z62_CAPSEQ_START_US      0xC23D8DB8u
#define Z62_CAPSEQ_DESC          0xC23D8EB0u
#define Z62_CAPSEQ_STATE         0xC1868290u
#define Z62_CAPSEQ_RUN_GAP_US    2000000u    /* >2.0 s idle gap starts a fresh burst run */

/* Real SIF-common entry in eg1850_mas_01700: MAS_BASE (0x10020000) + 0x30C9CC */
#define Z62_BURST_ENTRY          0x1032C9CCu
#define Z62_BURST_ENTRY_0        0x47F0E92Du /* push.w {r4..sl, lr}          */
#define Z62_BURST_ENTRY_1        0x540BE9DDu /* ldrd r5, r4, [sp, #0x2c]     */

/* Secondary probe: SIF-table-B mode cache writer at 0x1032CC50 */
#define Z62_BURST_ENTRY_B        0x1032CC50u
#define Z62_BURST_ENTRY_B0       0x4FFFE92Du /* push.w {r0..fp, lr}          */
#define Z62_BURST_ENTRY_B1       0x68C04606u /* mov r6, r0 ; ldr r0,[r0,#12] */

#define Z62_BURST_CFG            "B:\\Z62BURST.CFG"
/* Verified 128-byte (32-word) SIF Active Mode Parameter Block [0xC1867E38..0xC1867EB7] */
#define Z62_BURST_SIF_GLOBAL     0xC1867E38u
#define Z62_BURST_SNAP_WORDS     32u
#define Z62_BURST_FIELDS         8u

/* Verified Z 6II C 1.70 Silent Photography & Release Mode getters/setters: */
#define Z62_BURST_SILENT_GET     0x1063F9E9u /* u32 get_prop(0x057A) -> 0|1           */
#define Z62_BURST_SILENT_PUT     0x104D273Bu /* u32 set_silent(const u8 *) -> 0x2001  */
#define Z62_BURST_SET_SILENT_ID  0x057Au
#define Z62_BURST_RELEASE_GET    0x104D4A2Fu /* u32 get_release_mode(void) -> 0x8019  */
#define Z62_BURST_RELEASE_PUT    0x104D4B45u /* u32 set_release(const u8[2]) -> 0x2001*/
#define Z62_BURST_PTP_OK         0x2001u

enum {
    Z62_BURST_OK = 0,
    Z62_BURST_E_ENTRY = 1,    /* ROM entry bytes do not match stock C 1.70 */
    Z62_BURST_E_INTERNAL = 2,
};

enum {
    Z62_BURST_CFG_NONE = 0,
    Z62_BURST_CFG_LOADED = 1,
    Z62_BURST_CFG_INVALID = 2,
};

struct z62_burst_field { z62_u32 off, mask, value; };
struct z62_burst_snap { z62_u32 seq, tlo, thi, w[Z62_BURST_SNAP_WORDS]; };
struct z62_burst_prof {
    z62_u32 magic;           /* [0]  'Z6BP' (0x5042365A) */
    z62_u32 cntvct_hz;       /* [1]  48000000 (CNTVCT / 48 = 1 us) */
    z62_u32 samples;         /* [2]  distinct non-zero CAPSEQ start_us count */
    z62_u32 burst_intervals; /* [3]  total intra-burst intervals (<= 2.0 s) */
    z62_u32 last_dt_us;      /* [4]  latest shot-to-shot delta (us) */
    z62_u32 min_dt_us;       /* [5]  min dt_us in current contiguous burst run */
    z62_u32 max_dt_us;       /* [6]  max dt_us in current contiguous burst run */
    z62_u32 run_span_us;     /* [7]  (last_start_us - run_first_us) of current run */
    z62_u32 run_shots;       /* [8]  shots in current contiguous burst run */
    z62_u32 start_us_lo;     /* [9]  latest [0xC23D8DB8] low 32 bits */
    z62_u32 target_us_lo;    /* [10] latest [0xC23D8EF0] scheduled target low 32 bits */
    z62_u32 capseq_flags;    /* [11] active | (b1<<8) | (b2<<16) | (b3<<24) */
    z62_u32 capseq_pacer;    /* [12] pacer_on | (b50<<8) | (d5<<16) | (dc<<24) */
    z62_u32 sdk_counts;      /* [13] quota16 | (accum16 << 16) */
    z62_u32 precap_counts;   /* [14] card_bursts16 | (card_exposures16 << 16) */
    z62_u32 inv_magic;       /* [15] ~Z62_BURST_PROF_MAGIC */
    volatile z62_u32 active_ms; /* [16] effective window at last idle poll */
    volatile z62_u32 cycle_seq; /* [17] even=stable, zero=no finished cycle */
    z62_u32 completed[8];       /* [18..25] captured only after physical release */

};

static struct {
    z62_u32 enable;
    z62_u32 fields;
    z62_u32 errors;
    z62_u32 window_ms;
    z62_u32 silent_set;  /* 1 if silent=0|1 was explicitly specified */
    z62_u32 silent_val;  /* 0 or 1 */
    z62_u32 release_set; /* 1 if release=<code> was explicitly specified */
    z62_u32 release_val; /* 16-bit SDK mode: 0x0001, 0x8010, 0x0002, 0x8019, 0x8011 */
    struct z62_burst_field field[Z62_BURST_FIELDS];
} z62_burst_cfg;

static volatile z62_u32 z62_burst_silent_before;
static volatile z62_u32 z62_burst_silent_after;
static volatile z62_u32 z62_burst_release_before;
static volatile z62_u32 z62_burst_release_after;
static volatile z62_u32 z62_burst_set_err;
static volatile z62_u32 z62_burst_settings_pending;

static struct z62_burst_snap z62_burst_ring[64];
static volatile z62_u32 z62_burst_seq;
static volatile z62_u32 z62_burst_hits;
static volatile z62_u32 z62_burst_status;
static volatile z62_u32 z62_burst_probe;
static volatile z62_u32 z62_burst_cfg_state; /* 0 none, 1 loaded, 2 invalid (fail-closed) */
static volatile z62_u32 z62_burst_installed;
static volatile z62_u32 z62_burst_snap[Z62_BURST_SNAP_WORDS];
static struct z62_burst_prof z62_burst_prof;
static void z62_burst_cycle_finished(void)
{
    struct z62_burst_prof *p=&z62_burst_prof;
    __atomic_add_fetch(&p->cycle_seq,1u,__ATOMIC_ACQ_REL);
    p->completed[0]=LOAD(stream[2]);       /* SDK terminal exposure count */
    p->completed[1]=LOAD(card_exposures); /* unique native exposure groups */
    p->completed[2]=LOAD(card_finished);  /* retired native file requests */
    p->completed[3]=cycle_pre_saves;      /* successfully saved pre files */
    p->completed[4]=cycle_pre_saves ? LOAD(trigger_tick)-window_stats[1] : 0;
    p->completed[5]=pre_window_ms();
    p->completed[6]=LOAD(stream[3]);
    p->completed[7]=save_failures;
    __atomic_add_fetch(&p->cycle_seq,1u,__ATOMIC_RELEASE);
}
static unsigned long long z62_prof_prev_us;
static unsigned long long z62_prof_run_first_us;

/* Guard background polls & setting mutations while capture/DMA/card queues are active. */
static inline z62_u32 z62_burst_capture_idle(void)
{
    return !LOAD(physical_sw1) && !LOAD(in_flight) && !LOAD(half_latch) && !LOAD(full_latch) &&
           !LOAD(ring_busy) && !LOAD(peer_active) && !destination_phase;
}

/* ---- Fail-closed CFG parser ------------------------------------------- */

static void z62_burst_cfg_reset(void)
{
    z62_burst_cfg.window_ms = 0u;
    z62_burst_cfg.enable = 0u;
    z62_burst_cfg.fields = 0u;
    z62_burst_cfg.errors = 0u;
    z62_burst_cfg.silent_set = 0u;
    z62_burst_cfg.silent_val = 0u;
    z62_burst_cfg.release_set = 0u;
    z62_burst_cfg.release_val = 0u;
}

static z62_u32 z62_burst_starts(const unsigned char *p, const unsigned char *e, const char *lit)
{
    while (*lit) {
        if (p >= e || *p++ != (unsigned char)*lit++) return 0u;
    }
    return 1u;
}

static z62_u32 z62_burst_num(const unsigned char **pp, const unsigned char *e, z62_u32 *out)
{
    const unsigned char *p = *pp;
    z62_u32 v = 0u, any = 0u;
    while (p < e && (*p == ' ' || *p == '\t')) ++p;
    if (p + 2 <= e && p[0] == '0' && (p[1] == 'x' || p[1] == 'X')) {
        p += 2;
        while (p < e) {
            z62_u32 d;
            if (*p >= '0' && *p <= '9') d = (z62_u32)(*p - '0');
            else if (*p >= 'a' && *p <= 'f') d = (z62_u32)(*p - 'a' + 10);
            else if (*p >= 'A' && *p <= 'F') d = (z62_u32)(*p - 'A' + 10);
            else break;
            if (v > 0x0fffffffu) return 0u;
            v = (v << 4) | d;
            ++p;
            any = 1u;
        }
    } else {
        while (p < e && *p >= '0' && *p <= '9') {
            z62_u32 d = (z62_u32)(*p - '0');
            if (v > (0xffffffffu - d) / 10u) return 0u;
            v = v * 10u + d;
            ++p;
            any = 1u;
        }
    }
    while (p < e && (*p == ' ' || *p == '\t')) ++p;
    *pp = p;
    *out = v;
    return any;
}

static z62_u32 z62_burst_parse(const unsigned char *b, z62_u32 n)
{
    z62_burst_cfg_reset();
    z62_u32 i = 0u, fields = 0u, err = 0u, en = 0u, seen_en = 0u, seen_hdr = 0u;
    z62_u32 silent_set = 0u, silent_val = 0u, release_set = 0u, release_val = 0u;
    z62_u32 window_ms = 0u;
    struct z62_burst_field tmp_fields[Z62_BURST_FIELDS];

    /* Strip optional UTF-8 BOM added by Windows Notepad / PowerShell. */
    if (n >= 3u && b[0] == 0xEFu && b[1] == 0xBBu && b[2] == 0xBFu)
        i = 3u;

    while (i < n) {
        z62_u32 s = i;
        while (i < n && b[i] != '\n' && b[i] != '\r') ++i;
        z62_u32 e = i;
        while (i < n && (b[i] == '\n' || b[i] == '\r')) ++i;

        const unsigned char *p = b + s;
        const unsigned char *le = b + e;
        while (p < le && (*p == ' ' || *p == '\t')) ++p;
        if (p >= le || *p == '#') continue;

        if (!seen_hdr) {
            if (z62_burst_starts(p, le, "Z6BR1")) {
                p += 5;
                while (p < le && (*p == ' ' || *p == '\t')) ++p;
                if (p == le || *p == '#') {
                    seen_hdr = 1u;
                    continue;
                }
            }
            ++err;
            continue;
        }

        if (z62_burst_starts(p, le, "enable=")) {
            p += 7;
            z62_u32 v = 0u;
            if (z62_burst_num(&p, le, &v) && (p == le || *p == '#') && v <= 1u) {
                if (seen_en) ++err;
                en = v;
                seen_en = 1u;
            } else {
                ++err;
            }
        } else if (z62_burst_starts(p, le, "window_ms=")) {
            p += 10;
            z62_u32 v = 0u;
            if (!window_ms && z62_burst_num(&p, le, &v) && (p == le || *p == '#') &&
                (v == 500 || v == 1000 || v == 1500 || v == 2000 || v == 3000))
                window_ms = v;
            else
                ++err;
        } else if (z62_burst_starts(p, le, "silent=")) {
            p += 7;
            z62_u32 v = 0u;
            if (z62_burst_num(&p, le, &v) && (p == le || *p == '#') && v <= 1u) {
                silent_set = 1u;
                silent_val = v;
            } else {
                ++err;
            }
        } else if (z62_burst_starts(p, le, "release=")) {
            p += 8;
            z62_u32 v = 0u;
            if (z62_burst_num(&p, le, &v) && (p == le || *p == '#') && v <= 0xFFFFu) {
                if (v == 0u) {
                    release_set = 0u;
                    release_val = 0u;
                } else {
                    release_set = 1u;
                    release_val = v;
                }
            } else {
                ++err;
            }
        } else if (z62_burst_starts(p, le, "field=")) {
            p += 6;
            z62_u32 f[3], k = 0u;
            while (k < 3u) {
                if (!z62_burst_num(&p, le, &f[k])) break;
                ++k;
                if (k < 3u && p < le && *p == ',') { ++p; continue; }
                break;
            }
            if (k != 3u || (p != le && *p != '#') || f[0] > 0x7Cu || (f[0] & 3u) ||
                fields >= Z62_BURST_FIELDS) {
                ++err;
            } else {
                tmp_fields[fields].off = f[0];
                tmp_fields[fields].mask = f[1];
                tmp_fields[fields].value = f[2];
                ++fields;
            }
        } else {
            ++err;
        }
    }

    if (!seen_hdr || (window_ms && (!seen_en || !en))) ++err;

    /* Invariant I2 (Fail-Closed): ANY syntax or range error rejects the entire
     * file so a corrupted/truncated CFG never applies partial mutations. */
    if (err != 0u) {
        z62_burst_cfg.errors = err;
        return 0u;
    }

    z62_burst_cfg.enable = (seen_en && en) ? 1u : 0u;
    z62_burst_cfg.window_ms = window_ms;
    z62_burst_cfg.fields = fields;
    z62_burst_cfg.errors = 0u;
    z62_burst_cfg.silent_set = silent_set;
    z62_burst_cfg.silent_val = silent_val;
    z62_burst_cfg.release_set = release_set;
    z62_burst_cfg.release_val = release_val;
    for (z62_u32 k = 0u; k < fields; ++k)
        z62_burst_cfg.field[k] = tmp_fields[k];
    return 1u;
}

static z62_u32 z62_burst_cfg_load(void)
{
    z62_u32 file[10], actual = 0u, ok = 0u;
    _Alignas(64) unsigned char buf[1024];
    for (z62_u32 i = 0u; i < 10u; ++i) ((volatile z62_u32 *)file)[i] = 0u;
    for (z62_u32 i = 0u; i < sizeof(buf); ++i) buf[i] = 0u;

    z62_burst_cfg_reset();
    char path[20];
    z62_card_path(path, z62_boot_drive, "Z62BURST.CFG");
    Z62_CFG_FN(Z62_FN_FS_INIT, void, z62_u32 *, const char *)(file, path);
    if (Z62_CFG_FN(Z62_FN_FS_OPEN_RD, z62_u32, z62_u32 *, z62_u32, z62_u32)(file, 0, 0) != Z62_CFG_FS_OK)
        return Z62_BURST_CFG_NONE;

    z62_u32 size = file[6];
    /* Strict < sizeof(buf): native reader requires capacity = size + 1 <= 1024. */
    if (size > 0u && size < sizeof(buf) && file[7] == 0u) {
        struct { z62_u32 kind; void *buffer; z62_u32 capacity; } req = {1u, buf, size + 1u};
        Z62_CFG_FN(Z62_FN_DCACHE_INV, void, void *, z62_u32)(buf, sizeof(buf));
        z62_u32 r = Z62_CFG_FN(Z62_FN_FS_READ, z62_u32, z62_u32 *, void *, z62_u32, z62_u32 *)(
            file, &req, size + 1u, &actual);
        Z62_CFG_FN(Z62_FN_DCACHE_INV, void, void *, z62_u32)(buf, sizeof(buf));
        ok = (r == Z62_CFG_FS_OK && actual == size);
    }
    z62_u32 closed = Z62_CFG_FN(Z62_FN_FS_CLOSE_RD, z62_u32, z62_u32 *)(file);
    z62_u32 start = ok ? z62_cfg_body(buf, size) : size;
    if (!ok || closed != Z62_CFG_FS_OK || start == size) {
        z62_burst_cfg.errors = 1u;
        return Z62_BURST_CFG_INVALID;
    }
    return z62_burst_parse(buf+start, size-start) ? Z62_BURST_CFG_LOADED : Z62_BURST_CFG_INVALID;
}

/* ---- telemetry + poll ------------------------------------------------- */

static void z62_burst_prof_init(void)
{
    z62_burst_prof.magic = Z62_BURST_PROF_MAGIC;
    z62_burst_prof.cntvct_hz = Z62_CAPSEQ_CNTVCT_HZ;
    z62_burst_prof.min_dt_us = 0xFFFFFFFFu;
    z62_burst_prof.inv_magic = ~Z62_BURST_PROF_MAGIC;
}

static void z62_burst_sample_capseq(void)
{
    z62_burst_prof.active_ms = pre_window_ms();
    z62_u32 s_lo = WORD(Z62_CAPSEQ_START_US);
    z62_u32 s_hi = WORD(Z62_CAPSEQ_START_US + 4u);
    unsigned long long s_us = ((unsigned long long)s_hi << 32) | (unsigned long long)s_lo;

    if (s_us != 0ull && s_us != z62_prof_prev_us) {
        ++z62_burst_prof.samples;
        if (z62_prof_prev_us != 0ull && s_us > z62_prof_prev_us) {
            unsigned long long dt = s_us - z62_prof_prev_us;
            z62_u32 dt32 = (dt > 0xFFFFFFFFull) ? 0xFFFFFFFFu : (z62_u32)dt;
            z62_burst_prof.last_dt_us = dt32;
            if (dt <= (unsigned long long)Z62_CAPSEQ_RUN_GAP_US) {
                ++z62_burst_prof.burst_intervals;
                ++z62_burst_prof.run_shots;
                if (dt32 < z62_burst_prof.min_dt_us)
                    z62_burst_prof.min_dt_us = dt32;
                if (dt32 > z62_burst_prof.max_dt_us)
                    z62_burst_prof.max_dt_us = dt32;
                unsigned long long span = s_us - z62_prof_run_first_us;
                z62_burst_prof.run_span_us = (span > 0xFFFFFFFFull) ? 0xFFFFFFFFu : (z62_u32)span;
            } else {
                z62_prof_run_first_us = s_us;
                z62_burst_prof.run_shots = 1u;
                z62_burst_prof.run_span_us = 0u;
                z62_burst_prof.min_dt_us = 0xFFFFFFFFu;
                z62_burst_prof.max_dt_us = 0u;
            }
        } else {
            z62_prof_run_first_us = s_us;
            z62_burst_prof.run_shots = 1u;
            z62_burst_prof.run_span_us = 0u;
            z62_burst_prof.min_dt_us = 0xFFFFFFFFu;
            z62_burst_prof.max_dt_us = 0u;
        }
        z62_prof_prev_us = s_us;
    }

    z62_burst_prof.start_us_lo = s_lo;
    z62_burst_prof.target_us_lo = WORD(Z62_CAPSEQ_DESC + 0x40u);
    z62_burst_prof.capseq_flags = (z62_u32)BYTE(Z62_CAPSEQ_STATE)
                                | ((z62_u32)BYTE(Z62_CAPSEQ_DESC + 0x20u) << 8)
                                | ((z62_u32)BYTE(Z62_CAPSEQ_DESC + 0x21u) << 16)
                                | ((z62_u32)BYTE(Z62_CAPSEQ_DESC + 0x22u) << 24);
    z62_burst_prof.capseq_pacer = (WORD(Z62_CAPSEQ_STATE + 0xACu) ? 1u : 0u)
                                | ((z62_u32)BYTE(Z62_CAPSEQ_DESC + 0x50u) << 8)
                                | ((z62_u32)BYTE(0xC18692D5u) << 16)
                                | ((WORD(0xC18692DCu) & 0xFFu) << 24);
    z62_burst_prof.sdk_counts = (WORD(0xC1869318u) & 0xFFFFu)
                              | ((WORD(0xC186931Cu) & 0xFFFFu) << 16);
    z62_burst_prof.precap_counts = (shot[3] & 0xFFFFu)
                                 | ((LOAD(card_exposures) & 0xFFFFu) << 16);
}

static void z62_burst_publish(z62_u32 status)
{
    volatile z62_u32 *t = (volatile z62_u32 *)Z62_BURST_TELEM;
    z62_u32 silent_cfg_enc = z62_burst_cfg.silent_set
                                 ? (1u | ((z62_burst_cfg.silent_val & 1u) << 1))
                                 : 0u;
    t[0] = Z62_BURST_MAGIC;
    t[1] = status;
    t[2] = z62_burst_probe;
    t[3] = z62_burst_seq;
    t[4] = z62_burst_hits;
    t[5] = z62_burst_cfg_state;
    t[6] = (z62_burst_cfg.fields & 0xffffu) | ((z62_burst_cfg.errors & 0xffffu) << 16);
    t[7] = (z62_u32)&z62_burst_prof;
    for (z62_u32 i = 0u; i < 4u; ++i) t[8u + i] = z62_burst_snap[i];
    t[12] = (z62_burst_silent_before & 0xffu)
          | ((z62_burst_silent_after & 0xffu) << 8)
          | ((silent_cfg_enc & 0xffu) << 16)
          | ((z62_burst_set_err & 0xffu) << 24);
    t[13] = z62_burst_release_before;
    t[14] = z62_burst_release_after;
    t[15] = ~Z62_BURST_MAGIC;
    __asm__ volatile("dmb sy" ::: "memory");
}

/* ---- burst optimisation: verified Silent & Release Mode SDK setters --- */

static z62_u32 z62_burst_apply_settings(void)
{
    z62_u32 err = 0u;
    z62_u32 before = CALL(Z62_BURST_SILENT_GET, z62_u32, z62_u32)(Z62_BURST_SET_SILENT_ID);
    z62_burst_silent_before = before;
    z62_burst_silent_after = before;
    if (z62_burst_cfg_state == Z62_BURST_CFG_LOADED && z62_burst_cfg.enable && z62_burst_cfg.silent_set) {
        z62_u32 target = z62_burst_cfg.silent_val & 1u;
        if (before != target) {
            unsigned char raw_val = (unsigned char)target;
            z62_u32 rc = CALL(Z62_BURST_SILENT_PUT, z62_u32, const unsigned char *)(&raw_val);
            z62_u32 after = CALL(Z62_BURST_SILENT_GET, z62_u32, z62_u32)(Z62_BURST_SET_SILENT_ID);
            z62_burst_silent_after = after;
            if (rc != Z62_BURST_PTP_OK || after != target)
                err |= 1u;
        }
    }

    z62_u32 rel_before = CALL(Z62_BURST_RELEASE_GET, z62_u32, void)();
    z62_burst_release_before = rel_before;
    z62_burst_release_after = rel_before;
    if (z62_burst_cfg_state == Z62_BURST_CFG_LOADED && z62_burst_cfg.enable && z62_burst_cfg.release_set) {
        z62_u32 target_rel = z62_burst_cfg.release_val & 0xFFFFu;
        if (rel_before != target_rel) {
            unsigned char raw_mode[2] = {
                (unsigned char)(target_rel & 0xFFu),
                (unsigned char)((target_rel >> 8) & 0xFFu),
            };
            z62_u32 rc = CALL(Z62_BURST_RELEASE_PUT, z62_u32, const unsigned char *)(raw_mode);
            z62_u32 rel_after = CALL(Z62_BURST_RELEASE_GET, z62_u32, void)();
            z62_burst_release_after = rel_after;
            if (rc != Z62_BURST_PTP_OK || rel_after != target_rel)
                err |= 2u;
        }
    }

    if (!err && z62_burst_cfg_state == Z62_BURST_CFG_LOADED && z62_burst_cfg.enable)
        STORE(card_window_ms,z62_burst_cfg.window_ms);
    z62_burst_set_err = err;
    return err;
}

__attribute__((noinline, used)) void z62_burst_poll(void)
{
    /* Never contend with active burst capture, ring DMA, or card drain. */
    if (!z62_burst_capture_idle())
        return;

    if (__atomic_load_n(&z62_burst_settings_pending, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&z62_burst_settings_pending, 0u, __ATOMIC_RELEASE);
        if (z62_burst_status == Z62_BURST_OK)
            z62_burst_apply_settings();
    }

    z62_u32 n = __atomic_add_fetch(&z62_burst_seq, 1u, __ATOMIC_RELAXED);
    z62_u32 lo, hi;
    __asm__ volatile("mrrc p15, 0, %0, %1, c14" : "=r"(lo), "=r"(hi));

    volatile z62_u32 *g = (volatile z62_u32 *)Z62_BURST_SIF_GLOBAL;
    for (z62_u32 i = 0u; i < Z62_BURST_SNAP_WORDS; ++i)
        z62_burst_snap[i] = g[i];

    if (z62_burst_status == Z62_BURST_OK &&
        z62_burst_cfg_state == Z62_BURST_CFG_LOADED &&
        z62_burst_cfg.enable) {
        for (z62_u32 k = 0u; k < z62_burst_cfg.fields; ++k) {
            const struct z62_burst_field *f = &z62_burst_cfg.field[k];
            volatile z62_u32 *p = (volatile z62_u32 *)(Z62_BURST_SIF_GLOBAL + f->off);
            z62_u32 updated = (*p & ~f->mask) | (f->value & f->mask);
            *p = updated;
            z62_burst_snap[f->off >> 2] = updated;
            ++z62_burst_hits;
        }
    }

    struct z62_burst_snap *r = &z62_burst_ring[n & 63u];
    r->seq = n;
    r->tlo = lo;
    r->thi = hi;
    for (z62_u32 i = 0u; i < Z62_BURST_SNAP_WORDS; ++i)
        r->w[i] = z62_burst_snap[i];

    z62_burst_sample_capseq();
    z62_burst_publish(z62_burst_status);
}

/* ---- install (read-only ROM probe, zero code writes) ------------------ */

__attribute__((used)) z62_u32 z62_burst_install(void)
{
    if (__atomic_load_n(&z62_burst_installed, __ATOMIC_ACQUIRE))
        return z62_burst_status;
    __atomic_store_n(&z62_burst_installed, 1u, __ATOMIC_RELEASE);

    z62_burst_prof_init();
    z62_burst_sample_capseq();

    volatile const z62_u32 *site_a = (volatile const z62_u32 *)Z62_BURST_ENTRY;
    volatile const z62_u32 *site_b = (volatile const z62_u32 *)Z62_BURST_ENTRY_B;
    z62_u32 ok_a = (site_a[0] == Z62_BURST_ENTRY_0 && site_a[1] == Z62_BURST_ENTRY_1);
    z62_u32 ok_b = (site_b[0] == Z62_BURST_ENTRY_B0 && site_b[1] == Z62_BURST_ENTRY_B1);
    z62_u32 st = (ok_a && ok_b) ? Z62_BURST_OK : Z62_BURST_E_ENTRY;

    __atomic_store_n(&z62_burst_probe, (ok_a ? 1u : 0u) | (ok_b ? 2u : 0u), __ATOMIC_RELEASE);
    __atomic_store_n(&z62_burst_status, st, __ATOMIC_RELEASE);
    z62_burst_publish(st);

    /* Read CFG after initial gate publish so a slow card never hides telemetry. */
    z62_burst_cfg_state = z62_burst_cfg_load();
    if (st == Z62_BURST_OK) {
        if (z62_burst_capture_idle())
            z62_burst_apply_settings();
        else
            __atomic_store_n(&z62_burst_settings_pending, 1u, __ATOMIC_RELEASE);
    }
    z62_burst_publish(st);
    return st;
}

#endif /* Z62_BURST_H */
