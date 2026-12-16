/* SPDX-License-Identifier: MIT */
/* Nikon Z 6II C 1.70 Dual-Slot (A:\ CFexpress/XQD & B:\ SD) host loader for Z62APP.BIN.
 * When Z62APP.BIN is absent on both cards, the host installs no module callbacks.
 * Also probes optional read-only Z62A asset slot at 0x12600000 (never executed/touched
 * unless a valid card module is loaded).
 */
#include "push.h"

#define HEADER 64u
#define MAX_FILE 1048576u
#define MAX_MEMORY 4194304u
#define READ_CHUNK MAX_FILE /* Single-transaction read up to 1 MiB */
#define DIAG_MAGIC 0x4744365Au /* 'Z6DG' */
#define FS_MISSING 0x043a0084u
enum { NO_CARD=1, NO_FILE, BAD_SIZE, ALLOC_FAILED, READ_FAILED, CLOSE_FAILED,
       BAD_HEADER, BAD_CRC, BAD_RELOC, MODULE_FAILED, LOADED, CLEAN_BOOT, OPEN_ERR };

static u32 mode(void) { return *(const volatile u8 *)0xc1818d38; }
#define ANCHOR ((volatile u32 *)0xc18aedb8)
struct state *host_state(void)
{
    u32 p=ANCHOR[0];
    if(!p || (p^ANCHOR[1])!=~0u) return 0;
    return (struct state *)p;
}

void host_copy(u8 *dst, const u8 *src, u32 size)
{
    if (!(((u32)dst | (u32)src) & 3u)) {
        u32 *d32 = (u32 *)dst;
        const u32 *s32 = (const u32 *)src;
        u32 words = size >> 2;
        for (u32 i = 0; i < words; ++i) d32[i] = s32[i];
        u32 rem = words << 2;
        for (u32 i = rem; i < size; ++i) dst[i] = src[i];
        return;
    }
    for (u32 i=0; i<size; ++i) dst[i] = src[i];
}

static void zero_mem(u8 *dst, u32 size)
{
    u32 i = 0;
    if (!((u32)dst & 3u)) {
        u32 *d32 = (u32 *)dst;
        u32 words = size >> 2;
        for (u32 w = 0; w < words; ++w) d32[w] = 0;
        i = words << 2;
    }
    for (; i < size; ++i) dst[i] = 0;
}

static const u32 crc_nibble[16] = {
    0x00000000u, 0x1db71064u, 0x3b6e20c8u, 0x26d930acu,
    0x76dc4190u, 0x6b6b51f4u, 0x4db26158u, 0x5005713cu,
    0xedb88320u, 0xf00f9344u, 0xd6d6a3e8u, 0xcb61b38cu,
    0x9b64c2b0u, 0x86d3d2d4u, 0xa00ae278u, 0xbdbdf21cu
};

static u32 checksum_range(const u8 *data, u32 size, u32 zero_off, u32 zero_len)
{
    u32 crc = ~0u;
    for (u32 i=0; i<size; ++i) {
        u8 b = (i >= zero_off && i < zero_off + zero_len) ? 0u : data[i];
        crc = (crc >> 4) ^ crc_nibble[(crc ^ b) & 0x0fu];
        crc = (crc >> 4) ^ crc_nibble[(crc ^ (b >> 4)) & 0x0fu];
    }
    return ~crc;
}

u32 host_crc32(const u8 *data, u32 size)
{
    return checksum_range(data, size, 0u, 0u);
}

static u32 probe_nor_asset(struct z62_api *out_api)
{
    if (out_api) {
        out_api->nor_asset_va = 0u;
        out_api->nor_asset_size = 0u;
    }
    const volatile struct z62_nor_asset_header *hdr =
        (const volatile struct z62_nor_asset_header *)Z62_NOR_ASSET_BASE;
    if (hdr->magic != Z62_NOR_ASSET_MAGIC)
        return 0u;
    if (hdr->version != Z62_NOR_ASSET_VERSION || (hdr->flags & Z62_NOR_FLAG_MODULE))
        return 0u;
    u32 sz = hdr->size;
    if (!sz || sz > Z62_NOR_ASSET_MAX_BYTES)
        return 0u;
    if (checksum_range((const u8 *)Z62_NOR_ASSET_BASE, 20u, 0u, 0u) != hdr->hdr_crc32)
        return 0u;
    const u8 *payload = (const u8 *)(Z62_NOR_ASSET_BASE + Z62_NOR_ASSET_HDR_BYTES);
    if (checksum_range(payload, sz, 0u, 0u) != hdr->crc32)
        return 0u;
    if (out_api) {
        out_api->nor_asset_va = Z62_NOR_ASSET_BASE + Z62_NOR_ASSET_HDR_BYTES;
        out_api->nor_asset_size = sz;
    }
    return 1u;
}

static void executable(u8 *image, u32 size)
{
    /* Clean modified data to PoU before publishing executable code. */
    for (u32 p=(u32)image; p<(u32)image+size; p+=32)
        __asm__ volatile("mcr p15, 0, %0, c7, c11, 1" :: "r"(p) : "memory");
    u32 zero=0;
    __asm__ volatile("dsb sy\n mcr p15, 0, %0, c7, c1, 0\n dsb sy\n isb sy"
                     :: "r"(zero) : "memory");
}

__attribute__((noinline)) u32 extension_call(u8 *image, u32 entry, const struct z62_api *mod_api)
{
    return ((u32 (*)(const struct z62_api *))((u32)image + entry + 1))(mod_api);
}
__attribute__((noinline)) void extension_result(u32 status, void *image, u32 result)
{
    struct state *s=host_state();
    if (s) {
        s->last_result=result;
        s->boot_drive=status==LOADED ? s->api.boot_drive : 0;
        s->nor_asset_size=status==LOADED ? s->api.nor_asset_size : 0;
        __atomic_store_n(&s->last_status,status,__ATOMIC_RELEASE);
    }
    __asm__ volatile("" :: "r"(status), "r"(image), "r"(result) : "memory");
}

static u32 load_image(const u8 *raw, u32 size, char drive, u32 slot_idx,
                      u8 **retained, u32 *module_result)
{
    struct state *s = host_state();
    if (s) {
        s->diag.stage = STAGE_VERIFY;
        s->diag.slot_idx = slot_idx;
    }
    if (size < HEADER + 2u || size > MAX_FILE) {
        if (s && !s->diag.fail_stage) s->diag.fail_stage = STAGE_VERIFY;
        return BAD_SIZE;
    }
    const u32 *h = (const u32 *)raw;
    u32 status = 0u, abi_ver = h[1], image = h[4], bss = h[5], entry = h[6], relocs = h[7];
    /* Magic 'Z62M' = 0x4d32365a prevents accidentally loading a Z7 II binary. */
    if (h[0] != 0x4d32365au || (abi_ver != Z62_ABI && abi_ver != Z62_ABI_V2) ||
        h[2] != Z62_TARGET || h[3] != size ||
        !image || image % 64u || image > MAX_FILE - HEADER || bss > MAX_MEMORY - image ||
        entry % 2u || entry >= image || relocs > (MAX_FILE - HEADER - image) / 4u ||
        size != HEADER + image + 4u * relocs) status = BAD_HEADER;
    u32 res_start = (abi_ver == Z62_ABI_V2) ? 11u : 9u;
    for (u32 i = res_start; i < 16u; ++i) if (h[i]) status = BAD_HEADER;
    u32 chan_off = (abi_ver == Z62_ABI_V2) ? h[9] : 0u;
    u32 chan_cnt = (abi_ver == Z62_ABI_V2) ? h[10] : 0u;
    if (!status && checksum_range(raw, size, 32u, 4u) != h[8]) status = BAD_CRC;
    if (status) {
        if (s && !s->diag.fail_stage) s->diag.fail_stage = STAGE_VERIFY;
        return status;
    }

    void *allocation = allocate(image + bss + 63u);
    if (!allocation) {
        if (s && !s->diag.fail_stage) s->diag.fail_stage = STAGE_VERIFY;
        return ALLOC_FAILED;
    }
    u8 *body = (u8 *)(((u32)allocation + 63u) & ~63u);
    host_copy(body, raw + HEADER, image);
    zero_mem(body + image, bss);
    const u32 *rel = (const u32 *)(raw + HEADER + image);
    u32 previous = 0u;
    for (u32 i = 0u; i < relocs; ++i) {
        u32 off = rel[i];
        if (off % 4u || off > image - 4u || (i && off <= previous) || *(u32 *)(body + off) >= image + bss) {
            status = BAD_RELOC;
            break;
        }
        *(u32 *)(body + off) += (u32)body;
        previous = off;
    }
    if (status) {
        if (s && !s->diag.fail_stage) s->diag.fail_stage = STAGE_VERIFY;
        release(allocation);
        return status;
    }
    executable(body, image + bss);

    u32 ch_cb = 0u;
    if (abi_ver == Z62_ABI_V2 && chan_cnt && (chan_off % 4u) == 0u &&
        chan_off <= image && image - chan_off >= 12u &&
        chan_cnt <= (image - chan_off - 12u) / 8u) {
        const struct z62_chan_hdr *ch = (const struct z62_chan_hdr *)(body + chan_off);
        if (ch->magic == Z62_CHAN_MAGIC && ch->ver == Z62_CHAN_VER && ch->count == chan_cnt) {
            const struct z62_chan_ent *ents = (const struct z62_chan_ent *)(ch + 1);
            for (u32 i = 0u; i < chan_cnt; ++i) {
                if (ents[i].id == Z62_CH_JPEG_PRE && !(ents[i].fn & 1u) && ents[i].fn < image) {
                    ch_cb = (u32)body + ents[i].fn + 1u;
                    break;
                }
            }
        }
    }
    *(volatile u32 *)Z62_CH_SLOT = 0u;
    __asm__ volatile("dmb sy" ::: "memory");

    if (!s) {
        *(volatile u32 *)Z62_CH_SLOT = 0u;
        release(allocation);
        return ALLOC_FAILED;
    }
    s->api.abi = abi_ver;
    s->api.size = sizeof(s->api);
    s->api.target = Z62_TARGET;
    s->api.system_mode = mode;
    s->api.boot_drive = (u32)(unsigned char)drive;
    probe_nor_asset(&s->api);

    s->image = body;
    s->memory_size = image + bss;
    s->diag.stage = STAGE_EXEC_MAIN;
    *module_result = extension_call(body, entry, &s->api);
    if (*module_result) {
        *(volatile u32 *)Z62_CH_SLOT = 0u;
        __asm__ volatile("dmb sy" ::: "memory");
        if (s) {
            s->image = 0;
            s->memory_size = 0;
            if (!s->diag.fail_stage) s->diag.fail_stage = STAGE_EXEC_MAIN;
        }
        release(allocation);
        return MODULE_FAILED;
    }
    __asm__ volatile("dmb sy" ::: "memory");
    /* Only an initialized, retained module can receive JPEG callbacks. */
    *(volatile u32 *)Z62_CH_SLOT = ch_cb;
    __asm__ volatile("dmb sy" ::: "memory");
    *retained = body;
    return LOADED;
}

static u32 load(char drive, u32 slot_idx, u8 **retained, u32 *module_result)
{
    struct state *s=host_state();
    if (s) {
        s->diag.stage = STAGE_OPEN_FILE;
        s->diag.slot_idx = slot_idx;
    }
    u32 file[10];
    for(u32 i=0;i<10;++i) ((volatile u32 *)file)[i]=0;
    char path[16];
    z62_card_path(path, drive, "Z62APP.BIN");
    FN(0x104d67a5, void, u32 *, const char *)(file, path);
    u32 open_rc = FN(0x104d67a9, u32, u32 *, u32, u32)(file, 0, 0);
    if (s) s->diag.fs_open_rc = open_rc;
    if (open_rc != FS_OK) {
        if (open_rc == FS_MISSING)
            return NO_FILE;
        if (s && !s->diag.fail_stage) s->diag.fail_stage = STAGE_OPEN_FILE;
        return OPEN_ERR;
    }
    u32 size=file[6], status=BAD_SIZE;
    void *raw_alloc=0;
    u8 *raw=0;
    if (!file[7] && size>=HEADER+2 && size<=MAX_FILE) {
        /* 64 B aligned + >=64 B tail room for native capacity=count+1 EOF read. */
        raw_alloc=allocate(size+128u);
        if (!raw_alloc) { status=ALLOC_FAILED; if (s && !s->diag.fail_stage) s->diag.fail_stage = STAGE_READ_FILE; }
        else {
            if (s) s->diag.stage = STAGE_READ_FILE;
            raw=(u8 *)(((u32)raw_alloc+63u)&~63u);
            status=0;
            for (u32 offset=0; offset<size;) {
                u32 count=size-offset, actual=0;
                if (count>READ_CHUNK) count=READ_CHUNK;
                u32 capacity=count+(offset+count==size);
                struct { u32 kind; u8 *buffer; u32 capacity; } request={1,raw+offset,capacity};
                invalidate(raw+offset, capacity+63u);
                u32 result=FN(0x104d6927,u32,u32 *,void *,u32,u32 *)(file,&request,capacity,&actual);
                invalidate(raw+offset, capacity+63u);
                if (result!=FS_OK || actual!=count) {
                    status=READ_FAILED;
                    if (s && !s->diag.fail_stage) {
                        s->diag.fail_stage = STAGE_READ_FILE;
                        s->diag.fs_err_rc = result;
                    }
                    break;
                }
                offset+=count;
            }
        }
    } else if (s && !s->diag.fail_stage) {
        s->diag.fail_stage = STAGE_VERIFY;
    }
    u32 close_rc = FN(0x104d6835,u32,u32 *)(file);
    if (close_rc != FS_OK && !status) {
        status = CLOSE_FAILED;
        if (s && !s->diag.fail_stage) {
            s->diag.fail_stage = STAGE_READ_FILE;
            s->diag.fs_err_rc = close_rc;
        }
    }
    if (status) { if(raw_alloc) release(raw_alloc); return status; }
    status = load_image(raw, size, drive, slot_idx, retained, module_result);
    release(raw_alloc);
    return status;
}

int host_slot_ready(u32 idx)
{
    void *slot=FN(0x1050c051,void *,u32)(idx);
    u32 ready=0,answered=0;
    return slot && FN(0x1049853d,u32,void *,u32,u32 *,u32 *)(slot,0,&ready,&answered)==FS_OK && ready;
}

static void worker(void *task)
{
    struct state *s=(struct state *)task;
    if (s) s->diag.stage = STAGE_WAIT_SLOT;
    u32 status=NO_CARD, result=0;
    u8 *image=0;
    for(u32 attempt=0;attempt<500;++attempt) {
        if (s) s->diag.attempts = attempt + 1u;
        const volatile u8 *app=(const volatile u8 *)0xc1811e50;
        /* Relaxed gate: accept any active app mode (app[16] != 0, covering USB/MTP/Menu/LiveView),
         * and after 2s (attempt >= 100) allow app[0]==1 && app[24]==2 even if USB MTP holds app[16]==0. */
        if(app[0]==1 && app[24]==2 && (app[16]!=0 || attempt>=100u)) {
            /* Clean-boot bypass: hold MENU (bit15) + OK (bit0) in 0xC1818D80
             * (verified via live Z6II DRAM diff) to skip card loading. */
            if((*(const volatile u32 *)0xc1818d80u & 0x8001u) == 0x8001u) {
                status=CLEAN_BOOT;
                if (s) s->diag.stage = STAGE_CLEAN_BOOT;
                goto done;
            }
            /* Poll Slot 0 (A:\ CFexpress/XQD) first, then Slot 1 (B:\ SD). */
            for(u32 slot_idx=0; slot_idx<2; ++slot_idx) {
                if (host_slot_ready(slot_idx)) {
                    status=load(slot_idx==0 ? 'A' : 'B', slot_idx, &image, &result);
                    if(status!=NO_FILE) goto done;
                }
            }
        }
        delay(20);
    }
done:
    if (s) {
        if (status == LOADED) s->diag.stage = STAGE_LOADED;
        else if (status != CLEAN_BOOT) {
            s->diag.stage = STAGE_FAILED;
            if (!s->diag.fail_stage) s->diag.fail_stage = STAGE_WAIT_SLOT;
        }
    }
    extension_result(status,image,result);
    /* Native tk_ext_tsk makes this task dormant; its stack is kept until reboot. */
    for(;;) FN(0x101045f1,void,void)();
}

/* Called once by the original AUTOOP initialization, without changing inputs. */
void extension_boot(void)
{
    FN(0x104e3239,void,void)();
    if(host_state()) return;
    struct state *s=allocate(sizeof(*s));
    if(!s) return;
    for(u32 i=0;i<sizeof(*s)/4;++i) ((volatile u32 *)s)[i]=0;
    s->diag.magic = DIAG_MAGIC;
    s->diag.version = 1u;
    s->diag.stage = STAGE_TASK_STARTED;
    s->diag.slot_idx = ~0u;
    s->api.abi = Z62_ABI;
    s->api.size = sizeof(s->api);
    s->api.target = Z62_TARGET;
    s->api.system_mode = mode;
    s->api.boot_drive = 0;
    _Alignas(4) u8 descriptor[28];
    const u8 *original=FN(0x103d655b,const u8 *,u32)(0x10005);
    host_copy(descriptor,original,sizeof(descriptor));
    descriptor[0]=1;
    *(u32 *)(descriptor+8)=8192;
    *(u16 *)(descriptor+26)=0;
    FN(0x103debc7,int,void *,void (*)(void *),void *)(s,worker,descriptor);
    if((int)s->task[0]<=0) { release(s); return; }
    ANCHOR[0]=(u32)s;
    ANCHOR[1]=~(u32)s;
    __asm__ volatile("dmb sy" ::: "memory");
    FN(0x1035c987,int,void *)(s);
}
