/* SPDX-License-Identifier: MIT */
/* Z 6II C 1.70 (eg1850_mas_01700, MAS_BASE = 0x10020000) AF v28.2 Engine:
 *   1) Offline photo replay (`B:\Z62AF.FRM`, 192x192x3 ZAF1 + CRC-32 -> AFR1)
 *   2) Step 1 pass-through telemetry on all 13 writable LiveView AF RAM slots:
 *        - 7 LiveView 60 Hz subject-merge slots (0xC186B0D4..0xC186D610 -> stock 0x10273051)
 *        - 3 LiveView 60 Hz 0x041D0005 AF-box publisher slots (0xC186B7D4/BEEC/D0EC -> stock 0x10273447)
 *        - 2 manual subject-tracker step slots (0xC186C4F8 / 0xC186D6F8 -> stock 0x10272459)
 *        - 1 LiveView AF overlay primary draw slot (0xC181A5EC -> stock 0x1076C6AD)
 *   3) Step 2 live in-camera 384x256 NV12 (Y + UV) -> 192x192x3 BGR v28.2 Q31 inference
 *      + real-time 18 B subject-box injection into `job + 0x1C4` (-> 0x102EF97E) and
 *      `0x041D0005` (`[job + 0x1AC]` / `0xC23E7D18`) when Aircraft (1), Vehicle (2),
 *      or Vessel (3) is selected (100% stock pass-through when Off).
 *   4) Optional Fail-Closed on-card tuning file `B:\Z62AF.CFG` (Invariant I2).
 */
#include "af28_model_data.h"

static _Alignas(4) const unsigned char af_weights[] = {
#embed "af28_weights.bin"
};
_Static_assert(sizeof(af_weights) == 273600, "v28.2 tensor layout");

enum {
    AF_PIXELS = 192 * 192 * 3,
    AF_PLANE = 96 * 96 * 24,
    AF_FILE_BYTES = AF_PIXELS + 8,
    AF_LV_SLICES_PER_TURN = 4,
    AF_LV_IDLE = 0,
    AF_LV_WANT = 1,
    AF_LV_READY = 2,
    AF_LV_FILLING = 3,
};

static _Alignas(64) signed char af_planes[2][AF_PLANE];
enum { AF_OFF, AF_RUNNING, AF_MISSING, AF_INVALID, AF_EMPTY, AF_HIT, AF_TASK_ERROR };
#ifdef Z62_ENABLE_3DTRACK
enum { AF_MODE_MASK = 7u, AF_MODE_MAX = 4u, AF_MODE_3DTRACK = 4u, AF_TICKET_STEP = 8u };
#include "z62_af_3dtrack.h"
#else
enum { AF_MODE_MASK = 3u, AF_MODE_MAX = 3u, AF_TICKET_STEP = 4u };
#endif

/* Exact 256-entry quantizer matching Python `clip(round(u8 * 127.0 / 127.5 - 127.0), -127, 127)`. */
static const signed char AF_U8_TO_I8[256] = {
    -127,-126,-125,-124,-123,-122,-121,-120,-119,-118,-117,-116,-115,-114,-113,-112,
    -111,-110,-109,-108,-107,-106,-105,-104,-103,-102,-101,-100, -99, -98, -97, -96,
     -95, -94, -93, -92, -91, -90, -89, -88, -87, -86, -85, -84, -83, -82, -81, -80,
     -79, -78, -77, -76, -75, -74, -73, -72, -71, -70, -69, -68, -67, -66, -65, -64,
     -63, -62, -61, -60, -59, -58, -57, -56, -55, -54, -53, -52, -51, -50, -49, -48,
     -47, -46, -45, -44, -43, -42, -41, -40, -39, -38, -37, -36, -35, -34, -33, -32,
     -31, -30, -29, -28, -27, -26, -25, -24, -23, -22, -21, -20, -19, -18, -17, -16,
     -15, -14, -13, -12, -11, -10,  -9,  -8,  -7,  -6,  -5,  -4,  -3,  -2,  -1,   0,
       0,   1,   2,   3,   4,   5,   6,   7,   8,   9,  10,  11,  12,  13,  14,  15,
      16,  17,  18,  19,  20,  21,  22,  23,  24,  25,  26,  27,  28,  29,  30,  31,
      32,  33,  34,  35,  36,  37,  38,  39,  40,  41,  42,  43,  44,  45,  46,  47,
      48,  49,  50,  51,  52,  53,  54,  55,  56,  57,  58,  59,  60,  61,  62,  63,
      64,  65,  66,  67,  68,  69,  70,  71,  72,  73,  74,  75,  76,  77,  78,  79,
      80,  81,  82,  83,  84,  85,  86,  87,  88,  89,  90,  91,  92,  93,  94,  95,
      96,  97,  98,  99, 100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111,
     112, 113, 114, 115, 116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127
};

/* Request low two bits: off/aircraft/vehicle/vessel. Only a matching
 * completed ticket owns the result and logits. Cold boot starts at Off.
 * +0x24 `live_ptr` points to the 192-byte `af_live` ('AFL1') telemetry block. */
static struct {
    z62_u32 magic, request, completed, status, layer, logits, xy0, xy1;
    int gate_q16;
    z62_u32 live_ptr;
} af_replay = {.magic = 0x31524641u}; /* AFR1 */

/* Fixed 192-byte (48 x u32) live AF hook & injection telemetry ('AFL1'). */
struct z62_af_live {
    z62_u32 magic;            /* +0x00: 'AFL1' (0x314C4641) */
    z62_u32 version;          /* +0x04: low16=1, byte2=cfg_status, byte3=color_src */
    z62_u32 hooked_mask;      /* +0x08: bit0..9=FDSV[0..9], bit10..11=TRACK_202/205, bit12=DISP */
    z62_u32 active_slot_mask; /* +0x0C: bitmask of FDSV slots that have fired */

    z62_u32 fdsv_calls;       /* +0x10: total FDSV Wrapper B calls */
    z62_u32 disp_hits;        /* +0x14: total WIDE_DISPLAY_DRAW_SLOT calls */
    z62_u32 track_hits_202;   /* +0x18: TRACK_STEP_202 calls */
    z62_u32 track_hits_205;   /* +0x1C: TRACK_STEP_205 calls */

    z62_u32 slot_hits[10];    /* +0x20..+0x47: per-slot FDSV hit counters */

    z62_u32 last_job;         /* +0x48: most recent FDSV job ptr */
    z62_u32 last_ctx;         /* +0x4C: [job + 0x0C] ctx ptr */
    z62_u32 last_res_buf;     /* +0x50: [ctx + 0x4F4] + 0x1FC4 result buffer ptr */
    z62_u32 img3b0_ptr;       /* +0x54: [img3b0 + 0x44] 384x256 planar Y ptr */
    z62_u32 img3b0_geom;      /* +0x58: stride_u16 | (height_u16 << 16) */
    z62_u32 img3d8_p0;        /* +0x5C: [img3d8 + 0x44] 3-plane buffer plane0 ptr */
    z62_u32 img3d8_geom;      /* +0x60: width_u16 | (height_u16 << 16) */
    z62_u32 img3d8_sample;    /* +0x64: center bytes p0 | (p1<<8) | (p2<<16) | (stride<<24) */

    z62_u32 native_count;     /* +0x68: latest native CVP detection count (0..5) */
    z62_u32 native_cx_cy;     /* +0x6C: native box0 u16(cx) | (u16(cy) << 16) */
    z62_u32 native_w_h;       /* +0x70: native box0 u16(w)  | (u16(h)  << 16) */
    z62_u32 native_score_kind;/* +0x74: native box0 score_u16 | (pose_u8<<16) | (kind_u8<<24) */

    z62_u32 disp_last_req;    /* +0x78: req0 | (count << 8) | (display << 16) */
    z62_u32 disp_rect0_xy;    /* +0x7C: LCD rect[0] u16(x) | (u16(y) << 16) */
    z62_u32 disp_rect0_wh;    /* +0x80: LCD rect[0] u16(w) | (u16(h) << 16) */
    z62_u32 track_pos_ext;    /* +0x84: TRACK_WORK +0x44 position (or +0x10 extent) */

    z62_u32 frame_state;      /* +0x88: 0=IDLE, 1=WANT, 2=READY, 3=FILLING */
    z62_u32 lv_frames_grabbed;/* +0x8C: LiveView frames sampled into 192x192x3 */
    z62_u32 lv_inferences;    /* +0x90: completed live 21-layer v28.2 passes */
    z62_u32 lv_hits;          /* +0x94: live v28.2 passes with AF_HIT */
    z62_u32 lv_last_ms;       /* +0x98: duration (ms) of latest live 21-layer pass */
    int     lv_gate_q16;      /* +0x9C: latest live frame gate_q16 */

    z62_u32 box_valid;        /* +0xA0: 1 = active target box valid (1=FRM seed, 2=LiveView) */
    z62_u32 box_mode;         /* +0xA4: 1=Aircraft, 2=Vehicle, 3=Vessel */
    z62_u32 box_xy0;          /* +0xA8: x0 | (y0 << 16) in 192x192 space */
    z62_u32 box_xy1;          /* +0xAC: x1 | (y1 << 16) in 192x192 space */
    z62_u32 injected_cx_cy;   /* +0xB0: last injected u16(cx) | (u16(cy) << 16) in 384x256 */
    z62_u32 injected_w_h;     /* +0xB4: last injected u16(w)  | (u16(h)  << 16) in 384x256 */
    z62_u32 injected_count;   /* +0xB8: total FDSV frames with v28.2 box injected */
    z62_u32 dropped_native;   /* +0xBC: total native person/animal frames cleared in mode 1..3 */
};
_Static_assert(sizeof(struct z62_af_live) == 192, "AFL1 telemetry size");

static struct z62_af_live af_live = {
    .magic = 0x314C4641u, /* 'AFL1' */
    .version = 1u,
};

/* Fail-Closed optional tuning parameters (`B:\Z62AF.CFG`). */
enum {
    AF_CFG_NONE = 0,
    AF_CFG_OK = 1,
    AF_CFG_ERR_READ = 2,
    AF_CFG_ERR_SYNTAX = 3,
    AF_CFG_ERR_RANGE = 4,
};
static struct {
    z62_u32 live_enable;   /* 0..1, default 1 */
    z62_u32 inject_enable; /* 0..1, default 1 */
    int     gate_q16;      /* -65536..262144, default 42770 (logit 0.6526) */
    z62_u32 hold_misses;   /* 0..16, default 4 */
    z62_u32 score;         /* 100..1000, default 850 */
    z62_u32 color_src;     /* 0=NV12(Cb,Cr), 1=NV21(Cr,Cb), 2=Luma(Y,Y,Y) */
    z62_u32 cfg_status;
} af_cfg = {1u, 1u, 42770, 4u, 850u, 0u, AF_CFG_NONE};

static z62_u32 af_task_control[8], af_task_attempted, af_ticket, af_x, af_y, af_side;
static z62_u32 af_crc, af_checked;
static unsigned af_lv_phase, af_lv_layer, af_miss_streak;
static z62_u32 af_lv_start_ms, af_last_fdsv_seen;


/* Verified Z 6II C 1.70 (`eg1850_mas_01700`, MAS_BASE = 0x10020000) AF addresses. */
enum {
    AF_LV_MERGE_NATIVE      = 0x10273051u,
    AF_LV_PUB_NATIVE        = 0x10273447u,
    AF_LV_PUB_EVENT         = 0x041D0005u,
    AF_LV_PUB_MIRROR        = 0xC23E7D18u,
    AF_TRACK_STEP_202       = 0xC186C4F8u,
    AF_TRACK_STEP_205       = 0xC186D6F8u,
    AF_TRACK_STEP_NATIVE    = 0x10272459u,
    AF_TRACK_WORK           = 0xC23E7A70u,
    AF_DISP_RENDERER        = 0xC181A5E8u,
    AF_DISP_DRAW_SLOT       = 0xC181A5ECu,
    AF_DISP_DRAW_NATIVE     = 0x1076C6ADu,
    AF_DISP_RECT_ARRAY      = 0xC1FA3BC0u,
    AF_DISP_REQ_ARRAY       = 0xC1FA3DC8u,
};

static const z62_u32 af_lv_slots[10] = {
    0xC186B0D4u, 0xC186B5BCu, 0xC186BCD4u, 0xC186C410u, 0xC186C9ECu,
    0xC186CED4u, 0xC186D610u, 0xC186B7D4u, 0xC186BEECu, 0xC186D0ECu,
};

struct af_disp_rect { short x, y, w, h; z62_u32 attr; };
/* Verified against 0x10273462..0x1027349A & live Z 6II 0xC23E7D18 (28 B):
 * +0x00 frame_id(u32), +0x04 res_w(u16), +0x06 res_h(u16), +0x08 id(u32),
 * +0x0C sub_type(u16), +0x0E x0(u16), +0x10 y0(u16), +0x12 bw(u16),
 * +0x14 bh(u16), +0x16 pad(u16), +0x18 kind(s32: 2=subject). */
struct af_pub_pkt {
    z62_u32 frame_id;
    unsigned short res_w, res_h;
    z62_u32 id;
    unsigned short sub_type, x0, y0, bw, bh, pad;
    int kind;
};
_Static_assert(sizeof(struct af_pub_pkt) == 28, "0x041D0005 packet size");

struct af_candidate {
    z62_u32 request, slot, ctx, captured_ms, xy0, xy1;
};
static struct af_candidate af_sample, af_cur_sample, af_target;
static unsigned af_target_lock;

static int af_ctrl_ram_ok(z62_u32 p, z62_u32 n)
{
    return !(p & 3u) && p >= 0xC1800000u && p <= 0xC7EF0000u - n;
}

static int af_pix_ram_ok(z62_u32 p, z62_u32 n)
{
    if ((p & 3u) || !n) return 0;
    if (p >= 0x80000000u && p <= 0xBFF24A00u - n) return 1;
    if (p >= 0xC1800000u && p <= 0xC7EF0000u - n) return 1;
    if (p >= 0xCCB00000u && p <= 0xFFFC2800u - n) return 1;
    return 0;
}

static unsigned char af_u8(int v)
{
    return v < 0 ? 0 : v > 255 ? 255 : (unsigned char)v;
}

/* Sample 384x256 NV12/NV21 (or luma-only fallback when UV is absent/separate)
 * into the 192x192x3 BGR letterboxed input tensor. Do NOT call DCACHE_INV on
 * EXPEED shared pixel buffers here (unaligned invalidate corrupts adjacent OSD lines). */
static void af_sample_nv12(z62_u32 yp, z62_u32 uvp, unsigned stride, int have_uv)
{
    const unsigned char *y = (const unsigned char *)yp;
    const unsigned char *uv = (const unsigned char *)uvp;
    signed char *dst = af_planes[0];
    for (unsigned i = 0; i < 32u * 192 * 3; ++i) {
        dst[i] = -127;
        dst[160u * 192 * 3 + i] = -127;
    }
    for (unsigned row = 0; row < 128; ++row) {
        const unsigned char *b = y + (2u * row + 1u) * stride;
        const unsigned char *a = row ? b - stride : b;
        signed char *out = dst + (32u + row) * 192u * 3u;
        for (unsigned x = 0; x < 384u; x += 2u) {
            int lum = (a[x] + a[x + 1] + b[x] + b[x + 1] + 2) >> 2;
            int cb = 0, cr = 0;
            if (have_uv) {
                cb = uv[row * stride + x + af_cfg.color_src] - 128;
                cr = uv[row * stride + x + 1u - af_cfg.color_src] - 128;
            }
            *out++ = AF_U8_TO_I8[af_u8(lum + ((454 * cb + 128) >> 8))];
            *out++ = AF_U8_TO_I8[af_u8(lum - ((88 * cb + 183 * cr + 128) >> 8))];
            *out++ = AF_U8_TO_I8[af_u8(lum + ((359 * cr + 128) >> 8))];
        }
    }
}

/* Sample real Z 6II LiveView 176x118 3-plane YCbCr 4:4:4 (job+0x124/128/12C)
 * into the 192x192x3 BGR letterboxed input tensor (rows 32..159) with zero
 * integer division on Cortex-A9. */
static void af_sample_ycbcr_3p(z62_u32 yp, z62_u32 cbp, z62_u32 crp, unsigned stride, int have_c)
{
    const unsigned char *y = (const unsigned char *)yp;
    const unsigned char *p1 = (const unsigned char *)(af_cfg.color_src == 1u ? crp : cbp);
    const unsigned char *p2 = (const unsigned char *)(af_cfg.color_src == 1u ? cbp : crp);
    signed char *dst = af_planes[0];
    for (unsigned i = 0; i < 32u * 192u * 3u; ++i) {
        dst[i] = -127;
        dst[160u * 192u * 3u + i] = -127;
    }
    for (unsigned row = 0; row < 128u; ++row) {
        unsigned sy = (row * 118u) >> 7;
        const unsigned char *yr = y + sy * stride;
        const unsigned char *cbr = p1 + sy * stride;
        const unsigned char *crr = p2 + sy * stride;
        signed char *out = dst + (32u + row) * 192u * 3u;
        unsigned sx = 0, acc = 0;
        for (unsigned col = 0; col < 192u; ++col) {
            int lum = yr[sx];
            int cb = 0, cr = 0;
            if (have_c) {
                cb = cbr[sx] - 128;
                cr = crr[sx] - 128;
            }
            *out++ = AF_U8_TO_I8[af_u8(lum + ((454 * cb + 128) >> 8))];
            *out++ = AF_U8_TO_I8[af_u8(lum - ((88 * cb + 183 * cr + 128) >> 8))];
            *out++ = AF_U8_TO_I8[af_u8(lum + ((359 * cr + 128) >> 8))];
            acc += 176u;
            if (acc >= 192u) { acc -= 192u; ++sx; }
        }
    }
}

static int af_take_target_lock(void)
{
    unsigned expected = 0;
    return __atomic_compare_exchange_n(&af_target_lock, &expected, 1, 0, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED);
}

static int af_get_active_box(z62_u32 ctx, z62_u32 request, int *ox0, int *oy0, int *ox1, int *oy1)
{
    (void)ctx;
    if (!af_cfg.inject_enable || LOAD(af_live.box_valid) != 2u || !af_take_target_lock())
        return 0;
    struct af_candidate box = af_target;
    STORE(af_target_lock, 0u);
    if (box.request != request ||
        tick() - box.captured_ms > 2500u || LOAD(af_live.box_valid) != 2u ||
        LOAD(af_replay.request) != request || !z62_burst_capture_idle())
        return 0;

    int x0 = (int)(box.xy0 & 65535u) * 2;
    int x1 = (int)(box.xy1 & 65535u) * 2;
    int y0 = ((int)(box.xy0 >> 16) - 32) * 2;
    int y1 = ((int)(box.xy1 >> 16) - 32) * 2;
    if (y0 < 0) y0 = 0;
    if (y1 > 256) y1 = 256;
    if (x0 >= x1 || y0 >= y1 || x1 > 384) return 0;
    *ox0 = x0; *oy0 = y0; *ox1 = x1; *oy1 = y1;
    return 1;
}

static int af_merge_target(z62_u32 job, z62_u32 ctx, z62_u32 request)
{
    int x0, y0, x1, y1;
    if (!af_get_active_box(ctx, request, &x0, &y0, &x1, &y1)) return 0;
    /* 0x102efaf2..0x102efb1c consumes 18 + 14 + 24 bytes per candidate. */
    unsigned short record[28] = {0};
    record[0] = (unsigned short)((x0 + x1) / 2);
    record[1] = (unsigned short)((y0 + y1) / 2);
    record[2] = (unsigned short)(x1 - x0);
    record[3] = (unsigned short)(y1 - y0);
    record[6] = (unsigned short)af_cfg.score;
    record[7] = 1u;
    record[8] = 2u;
    volatile unsigned short *dst = (volatile unsigned short *)(job + 0x1c8u);
    for (unsigned i = 0; i < 28u; ++i) dst[i] = record[i];
    WORD(job + 0x1c4u) = 1u;
    af_live.injected_cx_cy = record[0] | ((z62_u32)record[1] << 16);
    af_live.injected_w_h = record[2] | ((z62_u32)record[3] << 16);
    ++af_live.injected_count;
    return 1;
}

static int af_pub_target(z62_u32 job, z62_u32 ctx, z62_u32 request)
{
    int x0, y0, x1, y1;
    if (!af_get_active_box(ctx, request, &x0, &y0, &x1, &y1)) return 0;
    z62_u32 out = WORD(job + 0x1a4u);
    z62_u32 cb = WORD(job + 0x1acu);
    if (!af_ctrl_ram_ok(out, sizeof(struct af_pub_pkt)) || cb < 0x10020000u || cb >= 0x12520000u)
        return 0;
    struct af_pub_pkt pkt = {
        .frame_id = WORD(job + 0x00u),
        .res_w = 384u,
        .res_h = 256u,
        .id = 1u,
        .sub_type = 0u,
        .x0 = (unsigned short)x0,
        .y0 = (unsigned short)y0,
        .bw = (unsigned short)(x1 - x0),
        .bh = (unsigned short)(y1 - y0),
        .pad = 0u,
        .kind = 2,
    };
    __aeabi_memcpy((void *)out, &pkt, sizeof(pkt));
    __aeabi_memcpy((void *)AF_LV_PUB_MIRROR, &pkt, sizeof(pkt));
    CALL(cb, void, z62_u32, z62_u32)(AF_LV_PUB_EVENT, out);
    return 1;
}

/* Stock merge takes one job (`sizeof(job) = 0x1298`). Bind a private shadow copy
 * in rigid-body modes so other pipeline stages keep the original job intact. */
static _Alignas(4) unsigned char af_merge_job[0x1298];
static z62_u32 af_merge_busy;
static z62_u32 af_lv_dispatch(unsigned slot, z62_u32 job)
{
    __atomic_fetch_or(&af_live.active_slot_mask, 1u << slot, __ATOMIC_RELAXED);
    __atomic_fetch_add(&af_live.slot_hits[slot], 1u, __ATOMIC_RELAXED);
    z62_u32 req = LOAD(af_replay.request);
    if (slot >= 7u) {
        if ((req & AF_MODE_MASK) && af_cfg.inject_enable && z62_burst_capture_idle() &&
            af_ctrl_ram_ok(job, sizeof(af_merge_job)) && !WORD(job + 4u) && !WORD(job + 0x80u)) {
            if (af_pub_target(job, WORD(job + 0x0cu), req))
                return 0u;
        }
        return CALL(AF_LV_PUB_NATIVE, z62_u32, z62_u32)(job);
    }
    __atomic_fetch_add(&af_live.fdsv_calls, 1u, __ATOMIC_RELAXED);
    if (!af_ctrl_ram_ok(job, sizeof(af_merge_job)) || WORD(job + 4u) || WORD(job + 0x80u) ||
        !(BYTE(job + 0x1cu) & 0x20u) || !z62_burst_capture_idle())
        return CALL(AF_LV_MERGE_NATIVE, z62_u32, z62_u32)(job);
    z62_u32 ctx = WORD(job + 0x0cu), y = WORD(job + 0x124u), uv = WORD(job + 0x128u);
    af_live.last_job = job;
    af_live.last_ctx = ctx;
    if (WORD(job + 0x1c4u) && (BYTE(job + 0x1cu) & 1u)) {
        af_live.native_cx_cy = WORD(job + 0x1c8u);
        af_live.native_w_h = WORD(job + 0x1ccu);
        af_live.native_score_kind = WORD(job + 0x1d4u);
    }
    af_live.native_count = (BYTE(job + 0x1cu) & 1u) ? WORD(job + 0x1c4u) : 0u;
    af_live.last_res_buf = job + 0x1c4u;
    unsigned stride = *(volatile unsigned short *)(job + 0xf4u);
    unsigned w = *(volatile unsigned short *)(job + 0x102u);
    unsigned h = *(volatile unsigned short *)(job + 0x104u);
    z62_u32 p2 = WORD(job + 0x12cu);
    int is_3p = (w == 176u && h == 118u && stride >= 176u && stride <= 256u && af_pix_ram_ok(y, stride * 118u));
    int is_nv12 = (!is_3p && w == 384u && h == 256u && stride >= 384u && stride <= 512u && af_pix_ram_ok(y, stride * 256u));
    if (!is_3p && !is_nv12)
        return CALL(AF_LV_MERGE_NATIVE, z62_u32, z62_u32)(job);
    int have_c = 0;
    if (is_3p) {
        have_c = (af_cfg.color_src != 2u) && af_pix_ram_ok(uv, stride * 118u) && af_pix_ram_ok(p2, stride * 118u);
        af_live.img3b0_ptr = y;
        af_live.img3b0_geom = stride | (118u << 16);
        af_live.img3d8_p0 = have_c ? uv : 0u;
        af_live.img3d8_geom = have_c ? (176u | (118u << 16)) : 0u;
        unsigned char s_cb = have_c ? BYTE(uv + 59u * stride + 88u) : 128u;
        unsigned char s_cr = have_c ? BYTE(p2 + 59u * stride + 88u) : 128u;
        af_live.img3d8_sample = BYTE(y + 59u * stride + 88u) | ((unsigned)s_cb << 8) |
                                ((unsigned)s_cr << 16) | ((stride & 0xffu) << 24);
    } else {
        have_c = (af_cfg.color_src != 2u) && af_pix_ram_ok(uv, stride * 128u);
        af_live.img3b0_ptr = y;
        af_live.img3b0_geom = stride | (256u << 16);
        af_live.img3d8_p0 = have_c ? uv : 0u;
        af_live.img3d8_geom = have_c ? (192u | (128u << 16)) : 0u;
        unsigned char s_cb = have_c ? BYTE(uv + 64u * stride + 192u) : 128u;
        unsigned char s_cr = have_c ? BYTE(uv + 64u * stride + 193u) : 128u;
        af_live.img3d8_sample = BYTE(y + 128u * stride + 192u) | ((unsigned)s_cb << 8) |
                                ((unsigned)s_cr << 16) | (192u << 24);
    }
    if (req & AF_MODE_MASK) {
        unsigned expected = AF_LV_WANT;
        if (af_cfg.live_enable && __atomic_compare_exchange_n(&af_live.frame_state, &expected, AF_LV_FILLING,
                0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            af_sample = (struct af_candidate){req, slot, ctx, tick(), 0, 0};
#ifdef Z62_ENABLE_3DTRACK
            if ((req & AF_MODE_MASK) == AF_MODE_3DTRACK) {
                if (is_3p)
                    tr3d_sample_ycbcr_3p(y, uv, p2, stride, have_c, af_cfg.color_src);
                else
                    tr3d_sample_nv12(y, uv, stride, have_c, af_cfg.color_src);
            } else
#endif
            if (is_3p)
                af_sample_ycbcr_3p(y, uv, p2, stride, have_c);
            else
                af_sample_nv12(y, uv, stride, have_c);
            ++af_live.lv_frames_grabbed;
            __asm__ volatile("dmb sy" ::: "memory");
            STORE(af_live.frame_state, AF_LV_READY);
        }
        unsigned char f1c = BYTE(job + 0x1cu);
        int has_native = ((f1c & 1u) && WORD(job + 0x1c4u)) ||
                         ((f1c & 0x10u) && WORD(job + 0x708u)) ||
                         ((f1c & 8u) && WORD(job + 0xcbcU));
        unsigned unlocked = 0;
        if (af_cfg.inject_enable && (has_native || LOAD(af_live.box_valid) == 2u) &&
            __atomic_compare_exchange_n(&af_merge_busy, &unlocked, 1u, 0, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) {
            z62_u32 shadow = (z62_u32)af_merge_job;
            __aeabi_memcpy(af_merge_job, (const void *)job, sizeof(af_merge_job));
            WORD(shadow + 0x1c4u) = 0u;
            WORD(shadow + 0x708u) = 0u;
            WORD(shadow + 0xcbcU) = 0u;
            if (has_native)
                ++af_live.dropped_native;
            if (af_merge_target(shadow, ctx, req))
                BYTE(shadow + 0x1cu) = (BYTE(shadow + 0x1cu) & ~0x1au) | 0x21u;
            else
                BYTE(shadow + 0x1cu) = BYTE(shadow + 0x1cu) & ~0x1bu;
            unsigned result = CALL(AF_LV_MERGE_NATIVE, z62_u32, z62_u32)(shadow);
            STORE(af_merge_busy, 0u);
            return result;
        }
    }
    return CALL(AF_LV_MERGE_NATIVE, z62_u32, z62_u32)(job);
}
#define AF_THUNK(i) static z62_u32 af_lv_##i(z62_u32 job) { return af_lv_dispatch(i,job); }
AF_THUNK(0) AF_THUNK(1) AF_THUNK(2) AF_THUNK(3) AF_THUNK(4)
AF_THUNK(5) AF_THUNK(6) AF_THUNK(7) AF_THUNK(8) AF_THUNK(9)
#undef AF_THUNK
static z62_u32 (*const af_lv_thunks[10])(z62_u32)={
    af_lv_0,af_lv_1,af_lv_2,af_lv_3,af_lv_4,af_lv_5,af_lv_6,af_lv_7,af_lv_8,af_lv_9
};
static z62_u32 af_track_step_202_hook(z62_u32 job, z62_u32 a1, z62_u32 a2, z62_u32 a3)
{
    ++af_live.track_hits_202;
    z62_u32 r = CALL(AF_TRACK_STEP_NATIVE, z62_u32, z62_u32, z62_u32, z62_u32, z62_u32)(job, a1, a2, a3);
    if (af_ctrl_ram_ok(AF_TRACK_WORK, 0x50u)) {
        z62_u32 pos = WORD(AF_TRACK_WORK + 0x44u);
        af_live.track_pos_ext = pos ? pos : WORD(AF_TRACK_WORK + 0x10u);
    }
    return r;
}

static z62_u32 af_track_step_205_hook(z62_u32 job, z62_u32 a1, z62_u32 a2, z62_u32 a3)
{
    ++af_live.track_hits_205;
    z62_u32 r = CALL(AF_TRACK_STEP_NATIVE, z62_u32, z62_u32, z62_u32, z62_u32, z62_u32)(job, a1, a2, a3);
    if (af_ctrl_ram_ok(AF_TRACK_WORK, 0x50u)) {
        z62_u32 pos = WORD(AF_TRACK_WORK + 0x44u);
        af_live.track_pos_ext = pos ? pos : WORD(AF_TRACK_WORK + 0x10u);
    }
    return r;
}

static void af_replay_request(z62_u32 mode);
#include "z62_af_z8ui.h"

static z62_u32 af_disp_draw_hook(z62_u32 renderer, const struct af_disp_rect *rect,
                                 unsigned char *request, z62_u32 count, z62_u32 display)
{
    ++af_live.disp_hits;
    if ((z62_u32)rect == AF_DISP_RECT_ARRAY && (z62_u32)request == AF_DISP_REQ_ARRAY && count >= 1u) {
        af_live.disp_last_req = (z62_u32)request[0] | ((count & 0xffu) << 8) | ((display & 0xffu) << 16);
        af_live.disp_rect0_xy = (z62_u32)(unsigned short)rect[0].x | ((z62_u32)(unsigned short)rect[0].y << 16);
        af_live.disp_rect0_wh = (z62_u32)(unsigned short)rect[0].w | ((z62_u32)(unsigned short)rect[0].h << 16);
    }
    z62_u32 rc = CALL(AF_DISP_DRAW_NATIVE, z62_u32, z62_u32, const struct af_disp_rect *,
                      unsigned char *, z62_u32, z62_u32)(renderer, rect, request, count, display);
    if ((z62_u32)renderer == AF_DISP_RENDERER && (z62_u32)request == AF_DISP_REQ_ARRAY)
        af_z8ui_draw(renderer, request);
    return rc;
}

/* Fail-Closed parser for optional `B:\Z62AF.CFG` (Invariant I2: 0 partial writes on error). */
static void af_load_cfg(void)
{
    z62_u32 file[10] = {0}, actual = 0;
    _Alignas(64) unsigned char buf[576];
    for (unsigned i = 0; i < sizeof(buf); ++i) buf[i] = 0;
    char path[16];
    z62_card_path(path, z62_boot_drive, "Z62AF.CFG");
    Z62_CFG_FN(Z62_FN_FS_INIT, void, z62_u32 *, const char *)(file, path);
    if (Z62_CFG_FN(Z62_FN_FS_OPEN_RD, z62_u32, z62_u32 *, z62_u32, z62_u32)(file, 0, 0) != Z62_CFG_FS_OK) {
        af_cfg.cfg_status = AF_CFG_NONE;
        return;
    }
    z62_u32 sz = file[6], hi = file[7], rc = 0;
    if (sz > 0u && sz <= 512u && !hi) {
        struct { z62_u32 kind; void *buffer; z62_u32 capacity; } req = {1, buf, sz+1u};
        Z62_CFG_FN(Z62_FN_DCACHE_INV, void, void *, z62_u32)(buf, sizeof(buf));
        rc = Z62_CFG_FN(Z62_FN_FS_READ, z62_u32, z62_u32 *, void *, z62_u32, z62_u32 *)(
            file, &req, sz+1u, &actual);
        Z62_CFG_FN(Z62_FN_DCACHE_INV, void, void *, z62_u32)(buf, sizeof(buf));
    }
    z62_u32 closed = Z62_CFG_FN(Z62_FN_FS_CLOSE_RD, z62_u32, z62_u32 *)(file);
    if (closed != Z62_CFG_FS_OK || rc != Z62_CFG_FS_OK || !sz || sz > 512u || hi || actual != sz) {
        af_cfg.cfg_status = AF_CFG_ERR_READ;
        return;
    }

    z62_u32 p_live = af_cfg.live_enable, p_inj = af_cfg.inject_enable;
    int     p_gate = af_cfg.gate_q16;
    z62_u32 p_hold = af_cfg.hold_misses, p_score = af_cfg.score, p_col = af_cfg.color_src;
#ifdef Z62_ENABLE_3DTRACK
    struct z62_tr3d_cfg p_tr = tr3d_cfg;
#endif
    z62_u32 pos = z62_cfg_body(buf, sz), keys_seen = 0;
    if (pos == sz) { af_cfg.cfg_status = AF_CFG_ERR_READ; return; }
    if (sz-pos >= 3u && buf[pos] == 0xEFu && buf[pos+1] == 0xBBu && buf[pos+2] == 0xBFu) pos += 3u;

    while (pos < sz) {
        while (pos < sz && (buf[pos] == ' ' || buf[pos] == '\t' || buf[pos] == '\r' || buf[pos] == '\n')) ++pos;
        if (pos >= sz) break;
        if (buf[pos] == '#' || buf[pos] == ';') {
            while (pos < sz && buf[pos] != '\n') ++pos;
            continue;
        }
        z62_u32 ks = pos;
        while (pos < sz && ((buf[pos] >= 'a' && buf[pos] <= 'z') || (buf[pos] >= 'A' && buf[pos] <= 'Z') ||
                            (buf[pos] >= '0' && buf[pos] <= '9') || buf[pos] == '_')) ++pos;
        z62_u32 kl = pos - ks;
        while (pos < sz && (buf[pos] == ' ' || buf[pos] == '\t')) ++pos;
        if (!kl || pos >= sz || buf[pos] != '=') { af_cfg.cfg_status = AF_CFG_ERR_SYNTAX; return; }
        ++pos;
        while (pos < sz && (buf[pos] == ' ' || buf[pos] == '\t')) ++pos;
        int neg = 0;
        if (pos < sz && buf[pos] == '-') { neg = 1; ++pos; }
        z62_u32 vs = pos;
        long long val = 0;
        while (pos < sz && buf[pos] >= '0' && buf[pos] <= '9') {
            val = val * 10 + (int)(buf[pos] - '0');
            if (val > 1000000LL) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            ++pos;
        }
        if (pos == vs) { af_cfg.cfg_status = AF_CFG_ERR_SYNTAX; return; }
        if (neg) val = -val;
        while (pos < sz && (buf[pos] == ' ' || buf[pos] == '\t')) ++pos;
        if (pos < sz && buf[pos] != '\r' && buf[pos] != '\n' && buf[pos] != '#' && buf[pos] != ';') {
            af_cfg.cfg_status = AF_CFG_ERR_SYNTAX;
            return;
        }
        if (pos < sz && (buf[pos] == '#' || buf[pos] == ';')) {
            while (pos < sz && buf[pos] != '\n') ++pos;
        }

        const unsigned char *k = buf + ks;
        if (kl == 4u && k[0]=='l' && k[1]=='i' && k[2]=='v' && k[3]=='e') {
            if (val < 0 || val > 1) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_live = (z62_u32)val;
        } else if (kl == 6u && k[0]=='i' && k[1]=='n' && k[2]=='j' && k[3]=='e' && k[4]=='c' && k[5]=='t') {
            if (val < 0 || val > 1) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_inj = (z62_u32)val;
        } else if (kl == 8u && k[0]=='g' && k[1]=='a' && k[2]=='t' && k[3]=='e' && k[4]=='_' && k[5]=='q' && k[6]=='1' && k[7]=='6') {
            if (val < -65536 || val > 262144) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_gate = (int)val;
        } else if (kl == 11u && k[0]=='h' && k[1]=='o' && k[2]=='l' && k[3]=='d' && k[4]=='_' && k[5]=='m' && k[6]=='i' && k[7]=='s' && k[8]=='s' && k[9]=='e' && k[10]=='s') {
            if (val < 0 || val > 16) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_hold = (z62_u32)val;
        } else if (kl == 5u && k[0]=='s' && k[1]=='c' && k[2]=='o' && k[3]=='r' && k[4]=='e') {
            if (val < 100 || val > 1000) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_score = (z62_u32)val;
        } else if (kl == 9u && k[0]=='c' && k[1]=='o' && k[2]=='l' && k[3]=='o' && k[4]=='r' && k[5]=='_' && k[6]=='s' && k[7]=='r' && k[8]=='c') {
            if (val < 0 || val > 2) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_col = (z62_u32)val;
#ifdef Z62_ENABLE_3DTRACK
        } else if (kl == 9u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='a' && k[7]=='r' && k[8]=='m') {
            if (val < 0 || val > 3) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.arm_mode = (z62_u32)val;
        } else if (kl == 8u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='c' && k[7]=='x') {
            if (val < 16 || val > 175) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.start_cx = (z62_u32)val;
        } else if (kl == 8u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='c' && k[7]=='y') {
            if (val < 16 || val > 111) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.start_cy = (z62_u32)val;
        } else if (kl == 8u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='s' && k[7]=='z') {
            if (val < 16 || val > 64) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.box_sz = (z62_u32)val;
        } else if (kl == 10u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='d' && k[7]=='r' && k[8]=='o' && k[9]=='p') {
            if (val < 1 || val > 30) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.drop_frames = (z62_u32)val;
        } else if (kl == 11u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='s' && k[7]=='c' && k[8]=='o' && k[9]=='r' && k[10]=='e') {
            if (val < 0 || val > 1024) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.min_score = (z62_u32)val;
        } else if (kl == 10u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='p' && k[7]=='e' && k[8]=='a' && k[9]=='k') {
            if (val < 0 || val > 1024) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.min_peak = (z62_u32)val;
        } else if (kl == 11u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='c' && k[7]=='o' && k[8]=='l' && k[9]=='o' && k[10]=='r') {
            if (val < 0 || val > 1024) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.min_color = (z62_u32)val;
        } else if (kl == 14u && k[0]=='t' && k[1]=='r' && k[2]=='a' && k[3]=='c' && k[4]=='k' && k[5]=='_' && k[6]=='i' && k[7]=='d' && k[8]=='l' && k[9]=='e' && k[10]=='_' && k[11]=='b' && k[12]=='o' && k[13]=='x') {
            if (val < 0 || val > 1) { af_cfg.cfg_status = AF_CFG_ERR_RANGE; return; }
            p_tr.show_idle_box = (z62_u32)val;
#endif
        } else {
            af_cfg.cfg_status = AF_CFG_ERR_SYNTAX;
            return;
        }
        ++keys_seen;
    }

    if (!keys_seen) {
        af_cfg.cfg_status = AF_CFG_ERR_SYNTAX;
        return;
    }
    af_cfg.live_enable   = p_live;
    af_cfg.inject_enable = p_inj;
    af_cfg.gate_q16      = p_gate;
    af_cfg.hold_misses   = p_hold;
    af_cfg.score         = p_score;
    af_cfg.color_src     = p_col;
#ifdef Z62_ENABLE_3DTRACK
    tr3d_cfg             = p_tr;
    tr3d_reset();
#endif
    af_cfg.cfg_status    = AF_CFG_OK;
}

static void af_live_install(void)
{
    af_replay.live_ptr = (z62_u32)&af_live;
    af_load_cfg();
#ifdef Z62_ENABLE_3DTRACK
    af_live.version = 0x8001u | ((af_cfg.cfg_status & 0xffu) << 16) | ((af_cfg.color_src & 0xffu) << 24);
#else
    af_live.version = 1u | ((af_cfg.cfg_status & 0xffu) << 16) | ((af_cfg.color_src & 0xffu) << 24);
#endif

    z62_u32 mask = 0u;
    for (unsigned i = 0; i < 10u; ++i) {
        z62_u32 slot = af_lv_slots[i];
        z62_u32 expected = (i < 7u) ? AF_LV_MERGE_NATIVE : AF_LV_PUB_NATIVE;
        if (WORD(slot) == (z62_u32)af_lv_thunks[i] ||
            __atomic_compare_exchange_n(&WORD(slot), &expected, (z62_u32)af_lv_thunks[i],
                                        0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            mask |= (1u << i);
        }
    }
    {
        z62_u32 exp202 = AF_TRACK_STEP_NATIVE;
        if (WORD(AF_TRACK_STEP_202) == (z62_u32)af_track_step_202_hook ||
            __atomic_compare_exchange_n(&WORD(AF_TRACK_STEP_202), &exp202, (z62_u32)af_track_step_202_hook,
                                        0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            mask |= (1u << 10);
    }
    {
        z62_u32 exp205 = AF_TRACK_STEP_NATIVE;
        if (WORD(AF_TRACK_STEP_205) == (z62_u32)af_track_step_205_hook ||
            __atomic_compare_exchange_n(&WORD(AF_TRACK_STEP_205), &exp205, (z62_u32)af_track_step_205_hook,
                                        0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            mask |= (1u << 11);
    }
    {
        z62_u32 exp_disp = AF_DISP_DRAW_NATIVE;
        if (WORD(AF_DISP_DRAW_SLOT) == (z62_u32)af_disp_draw_hook ||
            __atomic_compare_exchange_n(&WORD(AF_DISP_DRAW_SLOT), &exp_disp, (z62_u32)af_disp_draw_hook,
                                        0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            mask |= (1u << 12);
    }
    __asm__ volatile("dmb sy" ::: "memory");
    af_live.hooked_mask = mask;
}

static z62_u32 af_replay_mode(void) { return LOAD(af_replay.request) & AF_MODE_MASK; }

static const char *af_replay_label(void)
{
    z62_u32 request = LOAD(af_replay.request);
    z62_u32 mode = request & AF_MODE_MASK;
    if (!mode) return "AF replay: Off";
#ifdef Z62_ENABLE_3DTRACK
    if (mode == AF_MODE_3DTRACK) {
        if (LOAD(tr3d_telem.state) == TR3D_TRACKING) return "AF 3D-Track: Locked";
        if (LOAD(tr3d_telem.state) == TR3D_LOST)     return "AF 3D-Track: Lost";
        return "AF 3D-Track: Ready";
    }
#endif
    if (LOAD(af_replay.completed) != request) return "AF replay: Pending";
    switch (LOAD(af_replay.status)) {
        case AF_MISSING: return "AF replay: File unavailable";
        case AF_INVALID: return "AF replay: Invalid frame";
        case AF_EMPTY:   return "AF replay: No target";
        case AF_HIT:     return "AF replay: Target found";
        default:         return "AF replay: Task error";
    }
}

static z62_u32 af_read_frame(void)
{
    z62_u32 file[10] = {0}, actual = 0;
    unsigned char *data = (unsigned char *)af_planes[0];
    char path[16];
    z62_card_path(path, z62_boot_drive, "Z62AF.FRM");
    Z62_CFG_FN(Z62_FN_FS_INIT, void, z62_u32 *, const char *)(file, path);
    if (Z62_CFG_FN(Z62_FN_FS_OPEN_RD, z62_u32, z62_u32 *, z62_u32, z62_u32)(file, 0, 0) != Z62_CFG_FS_OK)
        return AF_MISSING;
    z62_u32 rc = 0;
    if (file[6] == AF_FILE_BYTES && !file[7]) {
        struct { z62_u32 kind; void *buffer; z62_u32 capacity; } req = {1, data, AF_FILE_BYTES + 1};
        Z62_CFG_FN(Z62_FN_DCACHE_INV, void, void *, z62_u32)(data, AF_FILE_BYTES + 64);
        rc = Z62_CFG_FN(Z62_FN_FS_READ, z62_u32, z62_u32 *, void *, z62_u32, z62_u32 *)(
            file, &req, req.capacity, &actual);
        Z62_CFG_FN(Z62_FN_DCACHE_INV, void, void *, z62_u32)(data, AF_FILE_BYTES + 64);
    }
    z62_u32 closed = Z62_CFG_FN(Z62_FN_FS_CLOSE_RD, z62_u32, z62_u32 *)(file);
    if (closed != Z62_CFG_FS_OK || rc != Z62_CFG_FS_OK || actual != AF_FILE_BYTES ||
        WORD(data + AF_PIXELS) != 0x3146415au) return AF_INVALID; /* ZAF1 */
    return AF_RUNNING;
}

/* Exact Q31 bit-accurate slice (110,592 MAC budget per slice), unrolled 4x on
 * pw1x1 and fast-pathed on interior dw3x3 pixels for ~3x faster Cortex-A9 execution. */
static void af_layer_slice_at(volatile z62_u32 *layer_ptr)
{
    unsigned layer = *layer_ptr;
    const layer_t *g = &LAYERS[layer];
    const signed char *in = af_planes[layer & 1], *weights = (const signed char *)(af_weights + g->w_off);
    const int *bias = (const int *)(const void *)(af_weights + g->b_off);
    signed char *out = af_planes[(layer + 1) & 1];
    unsigned side = af_side, next = g->stride == 1 ? side : (side + 1) / 2;
    unsigned cin = g->cin, cout = g->cout;
    unsigned cost = cout * (g->kind ? cin : 9u);
    int lo = g->relu6 ? 0 : -127, hi = (int)g->hi, m_fix = (int)g->m_fix;

    for (unsigned budget = 110592u; budget >= cost && af_y < next; budget -= cost) {
        int y = (int)(af_y * g->stride), x = (int)(af_x * g->stride);
        signed char *dst = out + (af_y * next + af_x) * cout;
        if (g->kind) {
            const signed char *src = in + ((unsigned)y * side + (unsigned)x) * cin;
            for (unsigned c = 0; c < cout; ++c) {
                const signed char *w = weights + c * cin;
                int acc = bias[c];
                unsigned i = 0;
                for (; i + 4u <= cin; i += 4u) {
                    acc += src[i] * w[i] + src[i + 1u] * w[i + 1u] +
                           src[i + 2u] * w[i + 2u] + src[i + 3u] * w[i + 3u];
                }
                for (; i < cin; ++i) acc += src[i] * w[i];
                int val = (int)(((long long)acc * m_fix + (1LL << 30)) >> 31);
                dst[c] = (signed char)(val < lo ? lo : val > hi ? hi : val);
            }
        } else if (y > 0 && (unsigned)(y + 1) < side && x > 0 && (unsigned)(x + 1) < side) {
            unsigned row_step = side * cin;
            const signed char *p0 = in + ((unsigned)(y - 1) * side + (unsigned)(x - 1)) * cin;
            const signed char *p1 = p0 + row_step;
            const signed char *p2 = p1 + row_step;
            for (unsigned c = 0; c < cout; ++c) {
                const signed char *w = weights + c * 9u;
                int acc = bias[c];
                acc += p0[c] * w[0] + p0[c + cin] * w[1] + p0[c + 2u * cin] * w[2];
                acc += p1[c] * w[3] + p1[c + cin] * w[4] + p1[c + 2u * cin] * w[5];
                acc += p2[c] * w[6] + p2[c + cin] * w[7] + p2[c + 2u * cin] * w[8];
                int val = (int)(((long long)acc * m_fix + (1LL << 30)) >> 31);
                dst[c] = (signed char)(val < lo ? lo : val > hi ? hi : val);
            }
        } else {
            for (unsigned c = 0; c < cout; ++c) {
                const signed char *w = weights + c * 9u;
                int acc = bias[c];
                for (int ky = 0; ky < 3; ++ky) {
                    for (int kx = 0; kx < 3; ++kx) {
                        unsigned iy = (unsigned)(y + ky - 1), ix = (unsigned)(x + kx - 1);
                        if (iy < side && ix < side)
                            acc += in[(iy * side + ix) * cin + c] * w[ky * 3 + kx];
                    }
                }
                int val = (int)(((long long)acc * m_fix + (1LL << 30)) >> 31);
                dst[c] = (signed char)(val < lo ? lo : val > hi ? hi : val);
            }
        }
        if (++af_x == next) { af_x = 0; ++af_y; }
    }
    if (af_y == next) {
        af_side = next;
        af_y = 0;
        *layer_ptr = layer + 1u;
    }
}

static int af_lookup(int x, int offset, int last, const unsigned short *table)
{
    int p = x + offset;
    if (p <= 0) return table[0];
    if (p >= last * 4096) return table[last];
    int i = p >> 12;
    return table[i] + (((int)table[i + 1] - table[i]) * (p & 4095) >> 12);
}

static unsigned af_bound(int q16)
{
    return q16 <= 0 ? 0u : q16 >= 192 * 65536 ? 192u : (unsigned)q16 >> 16;
}

#define AF_MIN_AREA_1PCT  ((((192LL * 192LL) << 32) * 1LL) / 100LL)
#define AF_MIN_AREA_2PCT  ((((192LL * 192LL) << 32) * 2LL) / 100LL)
#define AF_MAX_AREA_45PCT ((((192LL * 192LL) << 32) * 45LL) / 100LL)

static unsigned af_decode_common(unsigned mode, int gate_min_q16, long long min_area,
                                 int *out_gate_q16, z62_u32 *out_xy0, z62_u32 *out_xy1)
{
    const signed char *head = af_planes[NLAYERS & 1];
    int sum = 0, best = -192968; /* logit(0.05) in Q16 */
    for (unsigned p = 0; p < 144u; ++p) sum += head[9u * p + 8u];
    int gate = sum * (int)HEAD_Q16[8] / 144;
    *out_gate_q16 = gate;
    if (gate < gate_min_q16) return AF_EMPTY;
    unsigned result = AF_EMPTY;
    long long max_area = AF_MAX_AREA_45PCT;
    for (unsigned p = 0; p < 144u; ++p) {
        const signed char *h = head + 9u * p;
        int obj = h[4] * (int)HEAD_Q16[4];
        if (obj <= best) continue;
        unsigned cls = 5u;
        for (unsigned k = 6u; k < 8u; ++k)
            if (h[k] * (int)HEAD_Q16[k] > h[cls] * (int)HEAD_Q16[cls]) cls = k;
        if (cls - 4u != mode) continue;
        int w = af_lookup(h[2] * (int)HEAD_Q16[2], 163840, 80, EXP_TAB) * 256;
        int height = af_lookup(h[3] * (int)HEAD_Q16[3], 163840, 80, EXP_TAB) * 256;
        long long area = (long long)w * height;
        if (area < min_area || area > max_area) continue;
        int cx = ((int)(p % 12u) * 65536 + af_lookup(h[0] * (int)HEAD_Q16[0], 524288, 256, SIG_TAB)) * 16;
        int cy = ((int)(p / 12u) * 65536 + af_lookup(h[1] * (int)HEAD_Q16[1], 524288, 256, SIG_TAB)) * 16;
        unsigned x0 = af_bound(cx - w / 2), x1 = af_bound(cx + w / 2);
        unsigned y0 = af_bound(cy - height / 2), y1 = af_bound(cy + height / 2);
        if (x0 >= x1 || y0 >= y1) continue;
        *out_xy0 = x0 | (y0 << 16);
        *out_xy1 = x1 | (y1 << 16);
        best = obj;
        result = AF_HIT;
    }
    return result;
}

static void af_finish(unsigned status)
{
    STORE(af_replay.status, status);
    STORE(af_replay.completed, af_ticket);
}

/* Returns sleep duration in ms (2 ms while actively computing, 50 ms when idle). */
static z62_u32 af_replay_step(void)
{
    unsigned req = LOAD(af_replay.request);
    unsigned mode = req & AF_MODE_MASK;
    if (!mode) {
        af_lv_phase = 0;
        if (LOAD(af_live.frame_state) == AF_LV_WANT || LOAD(af_live.frame_state) == AF_LV_READY)
            STORE(af_live.frame_state, AF_LV_IDLE);
        STORE(af_live.box_valid, 0u);
#ifdef Z62_ENABLE_3DTRACK
        tr3d_reset();
#endif
        return 50u;
    }
    if (!z62_burst_capture_idle()) return 20u;

    /* Wait cleanly if FDSV thread is mid-copy (`AF_LV_FILLING`). */
    if (LOAD(af_live.frame_state) == AF_LV_FILLING) return 2u;

    /* Priority 1: Service a new menu ticket via `B:\Z62AF.FRM` one-shot replay (or arm 3D-Track). */
    if (req != LOAD(af_replay.completed)) {
        af_lv_phase = 0;
        STORE(af_live.frame_state, AF_LV_IDLE);
#ifdef Z62_ENABLE_3DTRACK
        if (mode == AF_MODE_3DTRACK) {
            af_ticket = req;
            tr3d_reset();
            af_replay.xy0 = af_replay.xy1 = 0u;
            af_replay.gate_q16 = 0;
            af_replay.layer = 0u;
            af_replay.logits = (z62_u32)&tr3d_telem;
            af_last_fdsv_seen = LOAD(af_live.fdsv_calls);
            STORE(af_live.box_valid, 0u);
            af_finish(AF_RUNNING);
            return 2u;
        }
#endif
        if (req != af_ticket) {
            af_ticket = req;
            af_replay.xy0 = af_replay.xy1 = af_replay.logits = 0;
            af_replay.gate_q16 = 0;
            af_replay.layer = 0;
            af_x = af_y = af_checked = 0;
            af_crc = 0xffffffffu;
            af_side = IN_SIZE;
            af_miss_streak = 0;
            STORE(af_live.box_valid, 0u);
            STORE(af_replay.status, AF_RUNNING);
            unsigned status = af_read_frame();
            if (status != AF_RUNNING) {
                af_last_fdsv_seen = LOAD(af_live.fdsv_calls);
                af_finish(status);
            }
            return 2u;
        }
        if (af_checked < AF_PIXELS) {
            unsigned bytes = AF_PIXELS - af_checked;
            if (bytes > 4096u) bytes = 4096u;
            af_crc = z62_crc32_update(af_crc, af_planes[0] + af_checked, bytes);
            af_checked += bytes;
            if (af_checked == AF_PIXELS && ~af_crc != WORD(af_planes[0] + AF_PIXELS + 4))
                af_finish(AF_INVALID);
            return 2u;
        }
        af_layer_slice_at(&af_replay.layer);
        if (af_replay.layer == NLAYERS) {
            int gate = 0;
            z62_u32 xy0 = 0, xy1 = 0;
            unsigned st = af_decode_common(mode, 42770, AF_MIN_AREA_2PCT, &gate, &xy0, &xy1);
            af_replay.gate_q16 = gate;
            af_replay.xy0 = xy0;
            af_replay.xy1 = xy1;
            af_replay.logits = (z62_u32)af_planes[NLAYERS & 1];
            af_last_fdsv_seen = LOAD(af_live.fdsv_calls);
            af_finish(st);
        }
        return 2u;
    }

    /* Priority 2: Continuous LiveView 384x256 -> 192x192 v28.2 inference. */
    if (!af_cfg.live_enable) return 50u;

    if (af_lv_phase == 0u) {
        z62_u32 cur_fdsv = LOAD(af_live.fdsv_calls);
        if (cur_fdsv == af_last_fdsv_seen) return 20u;
        af_last_fdsv_seen = cur_fdsv;
        STORE(af_live.frame_state, AF_LV_WANT);
        af_lv_phase = 1u;
        return 5u;
    }
    if (af_lv_phase == 1u) {
        if (LOAD(af_live.frame_state) != AF_LV_READY) return 5u;
        __asm__ volatile("dmb sy" ::: "memory");
        af_cur_sample = af_sample;
        STORE(af_live.frame_state, AF_LV_IDLE);
#ifdef Z62_ENABLE_3DTRACK
        if (mode == AF_MODE_3DTRACK) {
            z62_u32 t0 = tick();
            int valid = 0, x0 = 0, y0 = 0, x1 = 0, y1 = 0;
            int held = tr3d_read_held();
            tr3d_step_frame(held, t0, tick(), &valid, &x0, &y0, &x1, &y1);
            z62_u32 now = tick();
            tr3d_telem.last_ms = now - t0;
            af_live.lv_last_ms = now - t0;
            ++af_live.lv_inferences;
            if (valid) {
                z62_u32 xy0 = (z62_u32)x0 | ((z62_u32)y0 << 16);
                z62_u32 xy1 = (z62_u32)x1 | ((z62_u32)y1 << 16);
                if (af_take_target_lock()) {
                    af_cur_sample.captured_ms = now;
                    af_cur_sample.xy0 = xy0;
                    af_cur_sample.xy1 = xy1;
                    af_target = af_cur_sample;
                    STORE(af_target_lock, 0u);
                }
                ++af_live.lv_hits;
                af_live.box_mode = AF_MODE_3DTRACK;
                af_live.box_xy0  = xy0;
                af_live.box_xy1  = xy1;
                STORE(af_live.box_valid, 2u);
                af_replay.xy0 = xy0;
                af_replay.xy1 = xy1;
                STORE(af_replay.status, tr3d_telem.state == TR3D_TRACKING ? AF_HIT : AF_RUNNING);
            } else {
                STORE(af_live.box_valid, 0u);
                STORE(af_replay.status, AF_EMPTY);
            }
            af_last_fdsv_seen = LOAD(af_live.fdsv_calls);
            af_lv_phase = 0u;
            return 1u;
        }
#endif
        af_lv_layer = 0u;
        af_x = af_y = 0u;
        af_side = IN_SIZE;
        af_lv_start_ms = tick();
        af_lv_phase = 2u;
    }
    if (af_lv_phase == 2u) {
        volatile z62_u32 lyr = af_lv_layer;
        for (unsigned s = 0; s < AF_LV_SLICES_PER_TURN && lyr < NLAYERS; ++s) {
            if (!z62_burst_capture_idle() || LOAD(af_replay.request) != req) {
                af_lv_layer = lyr;
                return 1u;
            }
            af_layer_slice_at(&lyr);
        }
        af_lv_layer = lyr;
        if (lyr == NLAYERS) {
            int gate = 0;
            z62_u32 xy0 = 0, xy1 = 0;
            /* Live 3:2 frame occupies 192x128 (66.7% of 192x192); 1% of 192x192 ~= 1.5% of 3:2 frame. */
            unsigned st = af_decode_common(mode, af_cfg.gate_q16, AF_MIN_AREA_1PCT, &gate, &xy0, &xy1);
            af_live.lv_last_ms = tick() - af_lv_start_ms;
            af_live.lv_gate_q16 = gate;
            ++af_live.lv_inferences;
            if (st == AF_HIT) {
                if (af_take_target_lock()) {
                    af_cur_sample.captured_ms = tick();
                    af_cur_sample.xy0 = xy0;
                    af_cur_sample.xy1 = xy1;
                    af_target = af_cur_sample;
                    STORE(af_target_lock, 0u);
                }
                ++af_live.lv_hits;
                af_miss_streak = 0u;
                af_live.box_mode = mode;
                af_live.box_xy0  = xy0;
                af_live.box_xy1  = xy1;
                STORE(af_live.box_valid, 2u); /* 2 = LiveView lock */
                af_replay.gate_q16 = gate;
                af_replay.xy0 = xy0;
                af_replay.xy1 = xy1;
                STORE(af_replay.status, AF_HIT);
            } else {
                if (LOAD(af_live.box_valid) && af_miss_streak < af_cfg.hold_misses) {
                    ++af_miss_streak;
                } else {
                    STORE(af_live.box_valid, 0u);
                    STORE(af_replay.status, AF_EMPTY);
                }
            }
            af_last_fdsv_seen = LOAD(af_live.fdsv_calls);
            af_lv_phase = 0u;
        }
        return 1u;
    }
    return 20u;
}

static void af_replay_worker(void *unused)
{
    (void)unused;
    for (;;) {
        z62_u32 wait_ms = af_replay_step();
        delay(wait_ms);
    }
}

static void af_replay_request(z62_u32 mode)
{
    if (mode > AF_MODE_MAX) return;
    z62_u32 ticket = ((LOAD(af_replay.request) + AF_TICKET_STEP) & ~AF_MODE_MASK) | mode;
    if (!mode) {
        STORE(af_live.box_valid, 0u);
#ifdef Z62_ENABLE_3DTRACK
        tr3d_reset();
#endif
        STORE(af_replay.status, AF_OFF);
        STORE(af_replay.completed, ticket);
        STORE(af_replay.request, ticket);
        return;
    }
    if (!af_task_attempted) {
        if (task_result || (int)task_control[0] <= 0) {
            af_task_attempted = 2u;
        } else if (!z62_burst_capture_idle()) {
            return;
        } else {
            af_task_attempted = 1u;
            CALL(0x103debc7u, int, void *, void (*)(void *), void *)(af_task_control, af_replay_worker, task_descriptor);
            if ((int)af_task_control[0] <= 0 || CALL(0x1035c987u, z62_u32, void *)(af_task_control))
                af_task_attempted = 2u;
        }
    }
    if (af_task_attempted == 2u) {
        STORE(af_replay.status, AF_TASK_ERROR);
        STORE(af_replay.completed, ticket);
    }
    STORE(af_replay.request, ticket);
}
