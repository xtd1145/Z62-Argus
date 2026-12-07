/* SPDX-License-Identifier: MIT */
/* Nikon Z 6II C 1.70 (eg1850_mas_01700) Setup Menu row & dynamic ASCII label binding. */
#ifndef Z62_MENU_H
#define Z62_MENU_H
#include "z62.h"

#define Z62_SETUP_MENU  0xc1853e24u
#define Z62_MENU_SLOT   255u
#define Z62_MENU_ROW_ID 0x2fffu
#define Z62_MENU_ROWS   43u
#define Z62_MENU_EVENTS 61u
#ifndef Z62_MENU_EXTRA_ROWS
#define Z62_MENU_EXTRA_ROWS 2u
#endif

/* Dynamic ASCII label slots 255..267 (13 slots, verified live at 0xc2028884). */
enum {
    Z62_LBL_TITLE  = 255u,
    Z62_LBL_SWITCH = 256u,
    Z62_LBL_TIME   = 257u,
    Z62_LBL_START  = 258u,
    Z62_LBL_ON     = 259u,
    Z62_LBL_OFF    = 260u,
    Z62_LBL_03     = 261u,
    Z62_LBL_05     = 262u,
    Z62_LBL_07     = 263u,
    Z62_LBL_10     = 264u,
    Z62_LBL_SW1    = 265u,
    Z62_LBL_AFON   = 266u,
    Z62_LBL_EITHER = 267u,
};

typedef z62_u32 (*z72_menu_callback)(z62_u32, z62_u32, z62_u32, z62_u32);
struct z62_menu_row {
    const char *label;
    z72_menu_callback callback;
    z62_u32 value;
};
struct z62_menu_storage {
    z62_u32 rows[Z62_MENU_ROWS + Z62_MENU_EXTRA_ROWS][7];
    z62_u32 maps[Z62_MENU_ROWS + Z62_MENU_EXTRA_ROWS];
    z62_u32 events[Z62_MENU_EXTRA_ROWS][Z62_MENU_EVENTS][4];
};

static inline void z62_set_dyn_label(z62_u32 slot, const char *label)
{
    ((void (*)(const char *, z62_u32, z62_u32))0x10639c5bu)(label, slot, 0);
}

static inline z62_u32 z62_init_precap_labels(void)
{
    for (z62_u32 s = Z62_LBL_TITLE; s <= Z62_LBL_EITHER; ++s) {
        if (!*(volatile z62_u32 *)(0xc2028884u + s * 12u + 4u))
            return 1;
    }
    /* Dynamic ASCII label slots are 8-bit: the firmware font has no CJK glyphs
     * (QEMU shows one hollow circle per UTF-8 byte).  Chinese labels need the
     * static localized text bank or a custom draw; see SIDELOAD_SPEC.md §14. */
    z62_set_dyn_label(Z62_LBL_TITLE,  "Pre-capture");
    z62_set_dyn_label(Z62_LBL_SWITCH, "AF replay");
    z62_set_dyn_label(Z62_LBL_TIME,   "Pre-capture time");
    z62_set_dyn_label(Z62_LBL_START,  "Start pre-capture");
    z62_set_dyn_label(Z62_LBL_ON,     "On");
    z62_set_dyn_label(Z62_LBL_OFF,    "Off");
    z62_set_dyn_label(Z62_LBL_03,     "0.3 s");
    z62_set_dyn_label(Z62_LBL_05,     "0.5 s");
    z62_set_dyn_label(Z62_LBL_07,     "0.7 s");
    z62_set_dyn_label(Z62_LBL_10,     "1.0 s");
    z62_set_dyn_label(Z62_LBL_SW1,    "Half-press");
    z62_set_dyn_label(Z62_LBL_AFON,   "AF-ON");
    z62_set_dyn_label(Z62_LBL_EITHER, "Half-press or AF-ON");
    return 0;
}

static inline void z62_menu_prepare_row(struct z62_menu_storage *storage, z62_u32 index,
                                        z62_u32 ordinal, z72_menu_callback callback, z62_u32 value)
{
    const z62_u32 *stock_row = (const z62_u32 *)0x117d844cu + (Z62_MENU_ROWS - 1u) * 7u;
    const z62_u32 *events = (const z62_u32 *)0x11811a0cu;
    z62_u32 *item = storage->rows[index];
    for (z62_u32 col = 0; col < 7u; ++col) item[col] = stock_row[col];
    item[5] = value;
    item[6] = Z62_MENU_ROW_ID - ordinal;
    for (z62_u32 i = 0; i < Z62_MENU_EVENTS; ++i) {
        z62_u32 ev = events[i * 4u], fn = events[i * 4u + 1u];
        z62_u32 pred = events[i * 4u + 2u], dest = events[i * 4u + 3u];
        if (ev == 0x258u || ev == 0x25du || ev == 0x271u || ev == 0x27eu) {
            fn = (z62_u32)callback; pred = 0; dest = 0x435u;
        } else if (fn != 0x1063e0c1u && fn != 0x1063e0cdu && fn != 0x1063e0d9u &&
                   fn != 0x1063e0ddu && fn != 0x1063e0dfu && fn != 0x1063e105u) {
            fn = 0; pred = 0; dest = dest == 0x436u ? 0x436u : 0x435u;
        }
        storage->events[ordinal][i][0] = ev;
        storage->events[ordinal][i][1] = fn;
        storage->events[ordinal][i][2] = pred;
        storage->events[ordinal][i][3] = dest;
    }
    storage->maps[index] = (z62_u32)storage->events[ordinal];
}

static inline z62_u32 z62_menu_install_precap(struct z62_menu_storage *storage,
                                              z72_menu_callback open_cb)
{
    volatile z62_u32 *header = (volatile z62_u32 *)Z62_SETUP_MENU;
    const z62_u32 *rows = (const z62_u32 *)0x117d844cu;
    const z62_u32 *maps = (const z62_u32 *)0x11816eccu;
    const z62_u32 *events = (const z62_u32 *)0x11811a0cu;
    if (header[3] != (z62_u32)rows || header[4] != (z62_u32)maps ||
        header[5] != 0x8002bu || events[(Z62_MENU_EVENTS - 1u) * 4u] != 0x31bu)
        return 1;
    if (z62_init_precap_labels())
        return 1;
    for (z62_u32 r = 0; r < Z62_MENU_ROWS; ++r) {
        for (z62_u32 c = 0; c < 7u; ++c) storage->rows[r + 1u][c] = rows[r * 7u + c];
        storage->maps[r + 1u] = maps[r];
    }
    z62_menu_prepare_row(storage, 0, 0, open_cb, 0xd7u);
    storage->rows[0][0] = Z62_LBL_TITLE;
    storage->rows[0][4] = 0x1201u; /* Native dynamic ASCII label. */
    __asm__ volatile("dmb sy" ::: "memory");
    header[3] = (z62_u32)storage->rows;
    header[4] = (z62_u32)storage->maps;
    header[5] = 0x8002bu + 1u;
    return 0;
}
#endif
