/* SPDX-License-Identifier: MIT */
/* Z 6II C 1.70 Pre-Capture V3 (Z62APP.BIN):
 *   - Setup Menu -> "Pre-capture" (Switch On/Off, Time 0.3/0.5/0.7/1.0 s, Start Half-press/AF-ON/Either)
 *   - Dual-record CRC on-card config persistence (B:\Z62APP.CFG & B:\Z62APP.CF2, readback-verified)
 *   - RAW (NEF 12/14-bit) + JPEG + Dual-Card support (Overflow / Backup / RAW Slot 1 + JPEG Slot 2)
 *   - Independent RAW (Pool 0x50/0x00, 384 MiB) & JPEG (Pool 0x0f, 160 MiB) budgets + oldest-exposure eviction
 *   - Exposure-sequence grouping & out-of-order notice protection (RING_SLOTS=64, CARD_RECORDS=384)
 *   - Read-only PTP telemetry block at 0xC5EFFE80 (readable over 0xF032)
 */
#include "z62.h"
static char z62_boot_drive = 'B';
__attribute__((unused)) static z62_u32 z62_nor_asset_va = 0u;
__attribute__((unused)) static z62_u32 z62_nor_asset_size = 0u;
#include "z62_menu.h"
#include "z62_config.h"

#define Z72_JPEG_PRE_CAPTURE 1
#define Z72_SETUP_MENU Z62_SETUP_MENU
#define Z62_CONFIG_HOOK 1

/* Map pre_capture_jpeg_menu.h text IDs to Z6 II native dynamic ASCII label slots 255..267. */
#define Z72_TEXT_PRECAP_TITLE  Z62_LBL_TITLE
#define Z72_TEXT_PRECAP_SWITCH Z62_LBL_SWITCH
#define Z72_TEXT_PRECAP_TIME   Z62_LBL_TIME
#define Z72_TEXT_PRECAP_START  Z62_LBL_START
#define Z72_TEXT_PRECAP_ON     Z62_LBL_ON
#define Z72_TEXT_PRECAP_OFF    Z62_LBL_OFF
#define Z72_TEXT_PRECAP_03     Z62_LBL_03
#define Z72_TEXT_PRECAP_05     Z62_LBL_05
#define Z72_TEXT_PRECAP_07     Z62_LBL_07
#define Z72_TEXT_PRECAP_10     Z62_LBL_10
#define Z72_TEXT_PRECAP_SW1    Z62_LBL_SW1
#define Z72_TEXT_PRECAP_AFON   Z62_LBL_AFON
#define Z72_TEXT_PRECAP_EITHER Z62_LBL_EITHER
#define Z72_TEXT_PRECAP_HINT1  0u

#define CALL(addr, ret, ...) ((ret (*)(__VA_ARGS__))(addr))
#define WORD(addr) (*(volatile z62_u32 *)(addr))
#define BYTE(addr) (*(volatile unsigned char *)(addr))

static void publish_telemetry(z62_u32 status);
static void af_replay_request(z62_u32 mode);
static z62_u32 af_replay_mode(void);
static const char *af_replay_label(void);
static void af_live_install(void);
static void af_z8ui_poll(void);
static z62_u32 af_z8ui_is_open(void);

/* Burst side-load helper lives in plugin/z62_burst.c; the pre-capture worker
 * installs it on its first pass so a fault there can only kill that task. */
extern z62_u32 z62_burst_install(void);
extern void z62_burst_poll(void);
static void z62_burst_cycle_finished(void);

static inline z62_u32 z62_cfg_desired_enabled(void)
{
    return z62_cfg.desired.enabled;
}

static void z62_on_menu_config(z62_u32 en, z62_u32 dur, z62_u32 start)
{
    z62_cfg_request_save(en, dur, start);
    publish_telemetry(0);
}

static void z62_osd_rle_init(void);
static void z62_osd_rle_poll(void);

static void z62_worker_idle_hook(void)
{
    if (z62_cfg_service_idle())
        publish_telemetry(0);
    z62_osd_rle_poll();
}

__attribute__((unused)) static void sound_shutter_event(z62_u32 fn) { (void)fn; }
static z62_u32 pre_capture_menu_source(z62_u32 header) { (void)header; return 0; }

#include "plugin/pre_capture.c"
#include "plugin/z62_burst.c"
#include "plugin/z62_af_replay.h"
#include "plugin/z62_osd_rle.h"

static struct z62_menu_storage z62_setup_storage;
static z62_u32 z62_menu_installed;

/* Telemetry block in the verified cold DRAM window (0xC5EFFE80..0xC5EFFEBF, 64 B). */
#define Z62_PRECAP_TELEM 0xC5EFFE80u
#define Z62_PRECAP_MAGIC 0x5043365Au /* 'Z6CP' */

static void publish_telemetry(z62_u32 status)
{
    volatile z62_u32 *t = (volatile z62_u32 *)Z62_PRECAP_TELEM;
    t[0] = Z62_PRECAP_MAGIC;
    t[1] = status;            /* 0 = ok, 1 = pre_capture_ready fail, 2 = task fail */
    t[2] = RING_SLOTS | (3u << 16); /* low16: RING_SLOTS=64, high16: V3 */
    t[3] = RING_BYTES;        /* 544 MiB combined (384 MiB RAW + 160 MiB JPEG) */
    t[4] = duration_index | (z62_cfg.boot_source << 8) | ((z62_cfg.saves_ok & 0xffu) << 16) |
           ((z62_cfg.save_errors & 0xffu) << 24);
    t[5] = jpeg_start_mode | (z62_menu_installed << 8) | ((z62_cfg.seq & 0xffffu) << 16);
    t[6] = (z62_u32)&enabled;
    t[7] = (z62_u32)&ring_count;
    t[8] = (z62_u32)&ring_peak;
    t[9] = (z62_u32)&cache_saves;
    af_replay.live_ptr = (z62_u32)&af_live;
#ifdef Z62_ENABLE_3DTRACK
    af_stats[6] = (z62_u32)&tr3d_telem;
#endif
    af_stats[7] = (z62_u32)&af_replay;
    t[10] = (z62_u32)af_stats;
    t[11] = (z62_u32)stream;
    t[12] = (z62_u32)card_burst_stats;
    t[13] = (z62_u32)&z62_cfg;
    t[14] = task_result;
    t[15] = ~Z62_PRECAP_MAGIC;
}

__attribute__((visibility("default"))) z62_u32 z62_main(const struct z62_api *api)
{
    if (!api || api->abi != Z62_ABI || api->target != Z62_TARGET)
        return 1;
    if (api->size >= Z62_API_V2_SIZE) {
        z62_boot_drive = (api->boot_drive == 'A' || api->boot_drive == 'B')
                             ? (char)api->boot_drive
                             : 'B';
        z62_nor_asset_va = api->nor_asset_va;
        z62_nor_asset_size = api->nor_asset_size;
    }
    if (!pre_capture_ready()) {
        publish_telemetry(1);
        return 2;
    }

    /* Prepare Setup Menu -> Pre-capture (fail-open: if menu checks fail,
     * pre-capture engine still installs and runs normally). */
    if (!jpeg_menu_prepare() && !z62_menu_install_precap(&z62_setup_storage, open_jpeg_menu)) {
        volatile z62_u32 *page = (volatile z62_u32 *)CHOICE_PAGE;
        page[1]  = WORD(SETUP_PAGE + 4u);
        page[4]  = (z62_u32)jpeg_menu_views[0].callbacks;
        page[10] = (z62_u32)jpeg_menu_views[0].header;
        __asm__ volatile("dmb sy" ::: "memory");
        page[0]  = 2u;
        z62_menu_installed = 1;
    }

    /* Load persisted user settings from B:\Z62APP.CFG / B:\Z62APP.CF2 (falls back
     * cleanly to defaults enabled=0, duration=1.0 s, start=Either on first boot). */
    z62_cfg_boot_load();
    duration_index = z62_cfg.current.duration_index;
    jpeg_start_mode = z62_cfg.current.start_mode;

    for (z62_u32 g = 0; g < CARD_GROUPS; ++g)
        card_groups[g].exposure = 0xffffffffu;

    pre_capture_install();
    z62_osd_rle_init();
    if (task_result) {
        publish_telemetry(2);
        /* The menu or capture slots can already reference this module. */
        return 0;
    }
    if (z62_cfg.current.enabled)
        choose_on(0, 0, 0, 0);
    else
        jpeg_menu_refresh();

    publish_telemetry(0);
    return 0;
}
