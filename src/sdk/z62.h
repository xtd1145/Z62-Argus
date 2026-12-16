/* SPDX-License-Identifier: MIT */
/* Z6 II C 1.70 native extension ABI (ported from JKWTCN/z7ii-extensions). */
#ifndef Z62_H
#define Z62_H
typedef unsigned int z62_u32;
typedef z62_u32 z72_u32;
#define Z62_ABI 1u
#define Z62_ABI_V2 2u
#define Z62_API_V2_SIZE 28u
#define Z62_TARGET 0x01700062u

/* Host JPEG pre-process channel slot (pre-BSS zeroed window, adjacent to ANCHOR). */
#define Z62_CH_SLOT       0xC18AEDB4u
#define Z62_CHAN_MAGIC    0x4332365Au /* 'Z62C' */
#define Z62_CHAN_VER      1u
#define Z62_CH_JPEG_PRE   1u

struct z62_chan_hdr {
    z62_u32 magic;
    z62_u32 ver;
    z62_u32 count;
};

struct z62_chan_ent {
    z62_u32 id;
    z62_u32 fn; /* offset inside module image */
};

struct z62_jpeg_pre {
    z62_u32 r0, r1, r2, r3;
    z62_u32 desc;
    z62_u32 hook;
    z62_u32 lr;
};

/* Generic read-only NOR asset slot (128 KiB sector-aligned, 3.75 MiB cap:
 * 0x12600000..0x129BFFFF, leaving >940 KiB after MAIN 1.70 and 256 KiB before
 * the 0x12A00000 factory asset region). */
#define Z62_NOR_ASSET_BASE      0x12600000u
#define Z62_NOR_ASSET_MAGIC     0x4132365Au /* 'Z62A' */
#define Z62_NOR_ASSET_VERSION   1u
#define Z62_NOR_ASSET_HDR_BYTES 64u
#define Z62_NOR_ASSET_MAX_BYTES (0x003C0000u - Z62_NOR_ASSET_HDR_BYTES)
#define Z62_NOR_FLAG_MODULE     1u /* legacy bit0: ignored module payload, never boot */
#define Z62_NOR_FLAG_INSTANT    2u /* legacy bit1: no automatic NOR boot */

struct z62_nor_asset_header {
    z62_u32 magic;       /* 'Z62A' = 0x4132365A */
    z62_u32 version;     /* 1 */
    z62_u32 size;        /* payload bytes (1..Z62_NOR_ASSET_MAX_BYTES) */
    z62_u32 flags;       /* user-defined tag/flags */
    z62_u32 crc32;       /* IEEE CRC-32 of payload[0..size) */
    z62_u32 hdr_crc32;   /* IEEE CRC-32 of bytes [0x00..0x14) */
    z62_u32 reserved[10];
};

/* Valid for the lifetime of a successfully initialized module. */
struct z62_api {
    z62_u32 abi, size, target;
    z62_u32 (*system_mode)(void);
    /* Extended fields available when api->size >= Z62_API_V2_SIZE (28 B): */
    z62_u32 boot_drive;      /* 'A' (0x41) = CFexpress/XQD, 'B' (0x42) = SD */
    z62_u32 nor_asset_va;    /* Z62_NOR_ASSET_BASE + 64 if valid Z62A present, else 0 */
    z62_u32 nor_asset_size;  /* payload byte size if valid Z62A present, else 0 */
};

static inline void z62_card_path(char *dst, char drive, const char *filename)
{
    dst[0] = (drive == 'A' || drive == 'B') ? drive : 'B';
    dst[1] = ':';
    dst[2] = '\\';
    z62_u32 i = 0;
    while (filename[i]) {
        dst[3u + i] = filename[i];
        ++i;
    }
    dst[3u + i] = '\0';
}

/* Return zero to retain the image and its BSS until power-off.
 * On failure return nonzero, with no outstanding tasks or callbacks.
 */
z62_u32 z62_main(const struct z62_api *api);
#endif
