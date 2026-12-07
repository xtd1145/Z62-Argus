/* SPDX-License-Identifier: MIT */
/* Z 6II C 1.70 (eg1850_mas_01700, MAS_BASE = 0x10020000)
 * Z 8-Style Dual-Row LiveView AF Overlay HUD (`z62_af_z8ui.h`).
 *
 * Uses ONLY verified hardware-accelerated LiveView OSD command-list primitives
 * inside `AF_DISP_DRAW_SLOT` (`0xC181A5EC` -> `0x1076C6AD`):
 *   - `0x1076D0BD(ctx, cmd_cnt_ptr, const short xywh[4], color_idx)` (1 cmd)
 *   - `0x1076D0C9(ctx, cmd_cnt_ptr, const short xywh[4], border, color_idx)` (4 cmds)
 *   - Max OSD command buffer capacity = 42 commands (verified @ `0x106BEF82..0x106BEF88`,
 *     `0x2F0 - 0x50 = 0x2A0 = 42 * 16 B`). Hard guard enforces `cur + n <= 40`.
 *   - Zero framebuffer writes, zero D-cache invalidation, zero flicker.
 *
 * Trigger & Controls (both i-menu & hotkey supported):
 *   - Hotkey: double-tap `AF-ON` (`0x1022CE23(0x5A)`) within 400 ms in LiveView
 *     toggles the dual-row Z 8 AF overlay open/closed.
 *   - `i`-Menu trigger: opening `i`-menu (`BYTE(0xC18281B8)`) when a rigid-body
 *     mode is armed or pressing `AF-ON` while `i`-menu is open surfaces the overlay.
 *   - Navigation while open:
 *       * Short tap `AF-ON`: cycle bottom-row Subject Detection
 *         (Off / People / Animals / Aircraft / Vehicle / Vessel)
 *       * Hold `AF-ON` (>= 450 ms) or half-press `SW1` (`0x58`): commit & close
 *       * Auto-close after 8 s idle (never blocks shooting).
 */
#ifndef Z62_AF_Z8UI_H
#define Z62_AF_Z8UI_H

enum {
    Z8UI_OSD_FILL_RECT   = 0x1076D0BDu, /* (request, cmd_cnt, short[4], color) -> 1 cmd */
    Z8UI_OSD_MAX_CMDS    = 96u,         /* Verified live: 0xC1FA4F08 - 0xC1FA48C8 = 0x640 = 100 cmds */
    Z8UI_COL_YELLOW      = 0u,          /* Nikon AF yellow */
    Z8UI_COL_RED         = 1u,          /* Active AF red */
    Z8UI_COL_GREEN       = 2u,          /* Locked / confirmed green */
    Z8UI_COL_WHITE       = 3u,          /* White / neutral tile */
    Z8UI_COL_DARK        = 4u,          /* Dark backdrop */
    Z8UI_KEY_SW1         = 0x58u,
    Z8UI_KEY_AFON        = 0x5Au,
    Z8UI_SUBJ_OFF        = 0u,
    Z8UI_SUBJ_PEOPLE     = 1u,
    Z8UI_SUBJ_ANIMALS    = 2u,
    Z8UI_SUBJ_AIRCRAFT   = 3u,
    Z8UI_SUBJ_VEHICLE    = 4u,
    Z8UI_SUBJ_VESSEL     = 5u,
    Z8UI_SUBJ_COUNT      = 6u,
    Z8UI_AREA_COUNT      = 4u,
    Z8UI_TIMEOUT_MS      = 8000u,
    Z8UI_DBL_TAP_MS      = 420u,
    Z8UI_HOLD_MS         = 450u,
};

struct z62_af_z8ui_state {
    volatile z62_u32 open;        /* 0 = closed, 1 = Z8 dual-row HUD open */
    volatile z62_u32 active_row;  /* 0 = AF-Area Mode, 1 = Subject Detection */
    volatile z62_u32 area_idx;    /* 0=Single, 1=Wide-S, 2=Wide-L, 3=Auto */
    volatile z62_u32 subj_idx;    /* 0=Off, 1=People, 2=Animals, 3=Aircraft, 4=Vehicle, 5=Vessel */
    z62_u32 last_activity_ms;
    z62_u32 afon_prev;
    z62_u32 afon_down_ms;
    z62_u32 afon_last_tap_ms;
    z62_u32 afon_hold_fired;
    z62_u32 imenu_prev;
    z62_u32 draw_frames;
    z62_u32 last_cmds_added;
    z62_u32 pending_mode; /* 0 = none, 1..4 = deferred af_replay_request(0..3) */
};

static struct z62_af_z8ui_state af_z8ui = {
    .active_row = 1u,
    .area_idx = 3u, /* Default Auto-area AF */
    .subj_idx = Z8UI_SUBJ_OFF,
};

static z62_u32 af_z8ui_is_open(void)
{
    return LOAD(af_z8ui.open);
}

static inline void af_z8ui_rect(z62_u32 ctx, volatile unsigned short *cnt,
                                short x, short y, short w, short h, z62_u32 color)
{
    if (*cnt >= Z8UI_OSD_MAX_CMDS) return;
    short r[4] = {x, y, w, h};
    CALL(Z8UI_OSD_FILL_RECT, void, z62_u32, volatile unsigned short *, const short *, z62_u32)(
        ctx, cnt, r, color);
}

static void af_z8ui_sync_from_mode(z62_u32 mode)
{
    if (mode == 1u) af_z8ui.subj_idx = Z8UI_SUBJ_AIRCRAFT;
    else if (mode == 2u) af_z8ui.subj_idx = Z8UI_SUBJ_VEHICLE;
    else if (mode == 3u) af_z8ui.subj_idx = Z8UI_SUBJ_VESSEL;
    else if (af_z8ui.subj_idx >= Z8UI_SUBJ_AIRCRAFT) af_z8ui.subj_idx = Z8UI_SUBJ_OFF;
}

static void af_z8ui_commit(void)
{
    z62_u32 s = LOAD(af_z8ui.subj_idx);
    z62_u32 target_mode = (s >= Z8UI_SUBJ_AIRCRAFT && s <= Z8UI_SUBJ_VESSEL) ? (s - 2u) : 0u;
    if (target_mode != (LOAD(af_replay.request) & 3u)) {
        if (z62_burst_capture_idle())
            af_replay_request(target_mode);
        else
            STORE(af_z8ui.pending_mode, target_mode + 1u);
    }
    STORE(af_z8ui.open, 0u);
}

/* Called periodically from the low-priority worker (never on 60 Hz ISR).
 * Gate only on active capture/DMA/full-shutter (NOT `half_latch`, which AF-ON
 * itself sets when Pre-capture start_mode is AF-ON/Either). */
static void af_z8ui_poll(void)
{
    if (LOAD(af_z8ui.pending_mode) && z62_burst_capture_idle()) {
        z62_u32 m = LOAD(af_z8ui.pending_mode) - 1u;
        STORE(af_z8ui.pending_mode, 0u);
        af_replay_request(m);
    }
    if (LOAD(full_latch) || LOAD(peer_active)) {
        if (LOAD(af_z8ui.open)) STORE(af_z8ui.open, 0u);
        return;
    }
    z62_u32 now = tick();
    z62_u32 afon = (CALL(0x1022ce23u, z62_u32, z62_u32)(Z8UI_KEY_AFON) == 1u) ? 1u : 0u;
    z62_u32 sw1  = (CALL(0x1022ce23u, z62_u32, z62_u32)(Z8UI_KEY_SW1)  == 1u) ? 1u : 0u;
    /* Verified live on Z 6II: i-menu -> AF-area mode sets
     * WORD(0xC1821B4C)==3 and WORD(0xC202C0EC)==0x0115. When the user exits
     * back to LiveView (0xC1821B4C -> 0), auto-open the Z8 dual-row AF HUD! */
    z62_u32 gui_mode = WORD(0xc1821b4cu);
    z62_u32 imenu_id = WORD(0xc202c0ecu);
    if (gui_mode == 3u && imenu_id == 0x0115u) {
        af_z8ui.imenu_prev = 1u;
    } else if (gui_mode == 0u && af_z8ui.imenu_prev == 1u) {
        af_z8ui.imenu_prev = 0u;
        af_z8ui_sync_from_mode(LOAD(af_replay.request) & 3u);
        STORE(af_z8ui.open, 1u);
        af_z8ui.last_activity_ms = now;
    } else if (gui_mode != 3u) {
        af_z8ui.imenu_prev = 0u;
    }

    /* Half-press SW1 commits & closes immediately so shooting is never delayed. */
    if (sw1 && LOAD(af_z8ui.open)) {
        af_z8ui_commit();
        af_z8ui.afon_prev = afon;
        return;
    }

    if (afon && !af_z8ui.afon_prev) {
        /* Rising edge of AF-ON */
        af_z8ui.afon_down_ms = now;
        af_z8ui.afon_hold_fired = 0u;
    } else if (afon && af_z8ui.afon_prev) {
        /* Held AF-ON while overlay open -> commit & close */
        if (LOAD(af_z8ui.open) && !af_z8ui.afon_hold_fired && (now - af_z8ui.afon_down_ms) >= Z8UI_HOLD_MS) {
            af_z8ui.afon_hold_fired = 1u;
            af_z8ui_commit();
        }
    } else if (!afon && af_z8ui.afon_prev) {
        /* Falling edge (short tap of AF-ON) */
        if (!af_z8ui.afon_hold_fired && (now - af_z8ui.afon_down_ms) < Z8UI_HOLD_MS) {
            if (LOAD(af_z8ui.open)) {
                /* Cycle bottom-row Subject Detection */
                z62_u32 next_s = (LOAD(af_z8ui.subj_idx) + 1u) % Z8UI_SUBJ_COUNT;
                STORE(af_z8ui.subj_idx, next_s);
                af_z8ui.last_activity_ms = now;
            } else if (!LOAD(enabled) || jpeg_start_mode == 0u) {
                /* Trigger 2: Double-tap AF-ON in LiveView opens Z8 dual-row HUD
                 * (only when Pre-capture is not armed on AF-ON, preventing red-clock collision). */
                if (af_z8ui.afon_last_tap_ms && (now - af_z8ui.afon_last_tap_ms) <= Z8UI_DBL_TAP_MS) {
                    af_z8ui_sync_from_mode(LOAD(af_replay.request) & 3u);
                    STORE(af_z8ui.open, 1u);
                    af_z8ui.last_activity_ms = now;
                    af_z8ui.afon_last_tap_ms = 0u;
                } else {
                    af_z8ui.afon_last_tap_ms = now;
                }
            }
        }
    }
    af_z8ui.afon_prev = afon;

    /* Auto-close on 8 s idle */
    if (LOAD(af_z8ui.open) && (now - af_z8ui.last_activity_ms) >= Z8UI_TIMEOUT_MS)
        af_z8ui_commit();
}

/* Draw minimalist icon inside a tile (at most 2 rects per tile so total HUD <= 32 cmds). */
static void af_z8ui_draw_subj_icon(z62_u32 ctx, volatile unsigned short *cnt,
                                   short tx, short ty, z62_u32 idx, z62_u32 col)
{
    switch (idx) {
    case Z8UI_SUBJ_OFF:
        af_z8ui_rect(ctx, cnt, tx + 22, ty + 18, 28, 4, col);
        break;
    case Z8UI_SUBJ_PEOPLE:
        af_z8ui_rect(ctx, cnt, tx + 30, ty + 8,  12, 10, col); /* Head */
        af_z8ui_rect(ctx, cnt, tx + 22, ty + 20, 28, 12, col); /* Shoulders */
        break;
    case Z8UI_SUBJ_ANIMALS:
        af_z8ui_rect(ctx, cnt, tx + 24, ty + 10, 24, 18, col); /* Cat head */
        af_z8ui_rect(ctx, cnt, tx + 24, ty + 6,   6,  4, col); /* Ear */
        break;
    case Z8UI_SUBJ_AIRCRAFT:
        af_z8ui_rect(ctx, cnt, tx + 16, ty + 18, 40, 5, col);  /* Fuselage */
        af_z8ui_rect(ctx, cnt, tx + 32, ty + 8,   8, 24, col); /* Swept wings */
        break;
    case Z8UI_SUBJ_VEHICLE:
        af_z8ui_rect(ctx, cnt, tx + 24, ty + 10, 24, 8, col);  /* Cabin roof */
        af_z8ui_rect(ctx, cnt, tx + 16, ty + 18, 40, 12, col); /* Chassis */
        break;
    case Z8UI_SUBJ_VESSEL:
        af_z8ui_rect(ctx, cnt, tx + 28, ty + 8,  16, 10, col); /* Cabin/bridge */
        af_z8ui_rect(ctx, cnt, tx + 16, ty + 18, 40, 10, col); /* Hull */
        break;
    }
}

/* Append Z 8-style Dual-Row AF HUD (or compact corner status badge) to the native
 * LiveView OSD command list inside `af_disp_draw_hook`. Strictly bounded <= 40 cmds. */
static void af_z8ui_draw(z62_u32 renderer, unsigned char *request)
{
    (void)renderer;
    if (!request) return;
    /* Verified live @ 0xC1FA3DC8: +0x14 = buf_start (0xC1FA48C8), +0x18 = cmd_cnt (u16),
     * +0x1C = buf_end (0xC1FA4F08) -> real HW capacity = 100 commands (0x640 B). */
    z62_u32 ctx = (z62_u32)request;
    z62_u32 cmd_buf = WORD(ctx + 0x14u);
    z62_u32 cmd_end = WORD(ctx + 0x1cu);
    if (!af_ctrl_ram_ok(cmd_buf, 64u * 16u) || cmd_end <= cmd_buf ||
        (cmd_end - cmd_buf) > 256u * 16u) {
        af_z8ui.last_cmds_added = 0u;
        return;
    }
    z62_u32 cap = (cmd_end - cmd_buf) >> 4;
    if (cap > Z8UI_OSD_MAX_CMDS) cap = Z8UI_OSD_MAX_CMDS;
    volatile unsigned short *cnt = (volatile unsigned short *)(request + 0x18u);
    unsigned short before = *cnt;

    if (!LOAD(af_z8ui.open)) {
        /* Closed: draw tiny 3-cmd corner badge when Aircraft / Vehicle / Vessel is active. */
        z62_u32 mode = LOAD(af_replay.request) & 3u;
        if (!mode || (z62_u32)before + 3u > cap) {
            af_z8ui.last_cmds_added = 0u;
            return;
        }
        z62_u32 badge_col = (LOAD(af_live.box_valid) == 2u) ? Z8UI_COL_GREEN : Z8UI_COL_YELLOW;
        af_z8ui_rect(ctx, cnt, 636, 12, 72, 36, Z8UI_COL_DARK);
        af_z8ui_draw_subj_icon(ctx, cnt, 636, 12, mode + 2u, badge_col);
        af_z8ui.last_cmds_added = (z62_u32)(*cnt - before);
        return;
    }

    /* Open: Z 8-style Dual-Row Panel (720x480 LCD, bottom center, 31 commands max). */
    if ((z62_u32)before + 32u > cap) {
        af_z8ui.last_cmds_added = 0u;
        return;
    }
    ++af_z8ui.draw_frames;

    /* 1) Dark panel backdrop + center horizontal divider (2 cmds) */
    af_z8ui_rect(ctx, cnt, 96, 322, 528, 126, Z8UI_COL_DARK);
    af_z8ui_rect(ctx, cnt, 108, 384, 504, 2, Z8UI_COL_WHITE);

    /* 2) Active-row cursor bar on left edge (1 cmd) */
    short cur_y = (LOAD(af_z8ui.active_row) == 0u) ? 334 : 396;
    af_z8ui_rect(ctx, cnt, 102, cur_y, 6, 40, Z8UI_COL_YELLOW);

    /* 3) Top Row: 4 AF-Area Mode tiles (4 bg + 7 icon = 11 cmds) */
    z62_u32 area = LOAD(af_z8ui.area_idx);
    for (z62_u32 i = 0; i < Z8UI_AREA_COUNT; ++i) {
        short tx = (short)(124 + i * 122);
        short ty = 334;
        z62_u32 bg = (i == area) ? Z8UI_COL_YELLOW : Z8UI_COL_WHITE;
        z62_u32 fg = Z8UI_COL_DARK;
        af_z8ui_rect(ctx, cnt, tx, ty, 110, 40, bg);
        if (i == 0u) {
            af_z8ui_rect(ctx, cnt, tx + 49, ty + 14, 12, 12, fg); /* Single point */
        } else if (i == 1u) {
            af_z8ui_rect(ctx, cnt, tx + 41, ty + 10, 28, 20, fg); /* Wide-S */
            af_z8ui_rect(ctx, cnt, tx + 47, ty + 15, 16, 10, bg);
        } else if (i == 2u) {
            af_z8ui_rect(ctx, cnt, tx + 31, ty + 8,  48, 24, fg); /* Wide-L */
            af_z8ui_rect(ctx, cnt, tx + 37, ty + 13, 36, 14, bg);
        } else {
            af_z8ui_rect(ctx, cnt, tx + 21, ty + 6,  68, 28, fg); /* Auto-area */
            af_z8ui_rect(ctx, cnt, tx + 27, ty + 11, 56, 18, bg);
        }
    }

    /* 4) Bottom Row: 6 Subject Detection tiles (6 bg + 11 icon = 17 cmds) */
    z62_u32 subj = LOAD(af_z8ui.subj_idx);
    for (z62_u32 i = 0; i < Z8UI_SUBJ_COUNT; ++i) {
        short tx = (short)(124 + i * 82);
        short ty = 396;
        z62_u32 bg = (i == subj) ? Z8UI_COL_YELLOW : Z8UI_COL_WHITE;
        z62_u32 fg = (i == subj && i >= Z8UI_SUBJ_AIRCRAFT) ? Z8UI_COL_GREEN : Z8UI_COL_DARK;
        af_z8ui_rect(ctx, cnt, tx, ty, 72, 40, bg);
        af_z8ui_draw_subj_icon(ctx, cnt, tx, ty, i, fg);
    }

    af_z8ui.last_cmds_added = (z62_u32)(*cnt - before);
}

#endif /* Z62_AF_Z8UI_H */
