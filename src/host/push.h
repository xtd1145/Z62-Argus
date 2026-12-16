/* SPDX-License-Identifier: MIT */
#ifndef Z62_HOST_PUSH_H
#define Z62_HOST_PUSH_H

#include "platform.h"

struct push_state {
    u32 magic;        /* 0x30: 'PUSH' = 0x50555348 */
    u32 version;      /* 0x34: 3 */
    u32 state;        /* 0x38: 0 idle, 1 info, 2 receiving, 3 done, 4 error */
    u32 error;        /* 0x3C: 0 ok, 1 oom, 2 bad frame, 3 crc, 4 write, 5 busy */
    u32 total;        /* 0x40: total file bytes */
    u32 received;     /* 0x44: monotonic high-water bytes received */
    u32 file_crc;     /* 0x48: full-file IEEE CRC-32 */
    u32 last_seq;     /* 0x4C: last chunk sequence number */
    u32 buf_raw;      /* 0x50: raw allocate() pointer */
    u8 *buf;          /* 0x54: 64-byte aligned staging buffer */
    char name[16];    /* 0x58..0x67: 8.3 uppercase filename + NUL */
};

enum {
    STAGE_INIT = 0,
    STAGE_TASK_STARTED = 1,
    STAGE_WAIT_SLOT = 2,
    STAGE_OPEN_FILE = 3,
    STAGE_READ_FILE = 4,
    STAGE_VERIFY = 5,
    STAGE_EXEC_MAIN = 6,
    STAGE_LOADED = 7,
    STAGE_FAILED = 8,
    STAGE_CLEAN_BOOT = 9
};

struct host_diag {
    u32 magic;       /* 0x70: 'Z6DG' = 0x4744365A */
    u32 version;     /* 0x74: 1 */
    u32 stage;       /* 0x78: current/final STAGE_* */
    u32 fail_stage;  /* 0x7C: stage where first failure occurred (0 if ok) */
    u32 attempts;    /* 0x80: worker polling attempts */
    u32 slot_idx;    /* 0x84: 0=A:, 1=B:, 0xFFFFFFFF=none */
    u32 fs_open_rc;  /* 0x88: raw return code from FS_OPEN_RD */
    u32 fs_err_rc;   /* 0x8C: first raw error code from FS_READ / FS_CLOSE_RD */
};

struct state {
    u32 task[8];             /* 0x00..0x1F */
    u8 *image;               /* 0x20 */
    u32 memory_size;         /* 0x24 */
    u32 last_status;         /* 0x28 */
    u32 last_result;         /* 0x2C */
    struct push_state push;  /* 0x30..0x67 (56 B) */
    u32 boot_drive;          /* 0x68: 'A', 'B', or 0 */
    u32 nor_asset_size;      /* 0x6C: Z62A payload bytes or 0 */
    struct host_diag diag;   /* 0x70..0x8F (32 B) */
    struct z62_api api;      /* 0x90..0xAB (28 B, writable in heap RAM, never NOR!) */
    u32 push_target;         /* fixed for the transaction, after existing telemetry */
    u32 push_version, push_flags, push_lock;
};

_Static_assert(sizeof(struct push_state) == 56u, "push_state layout");
_Static_assert(__builtin_offsetof(struct state, push) == 0x30u, "push telemetry offset");
_Static_assert(__builtin_offsetof(struct state, diag) == 0x70u, "diag telemetry offset");
_Static_assert(__builtin_offsetof(struct state, api) == 0x90u, "api heap offset");

int host_slot_ready(u32 idx);
struct state *host_state(void);
void host_copy(u8 *dst, const u8 *src, u32 size);
u32 host_crc32(const u8 *data, u32 size);

u32 push_info(void *req, void *resp);
u32 push_send(void *req, void *resp);

#endif
