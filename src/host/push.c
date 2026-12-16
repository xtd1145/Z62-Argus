/* SPDX-License-Identifier: MIT */
/* Host-side PTP SendObjectInfo (0x100C) / SendObject (0x100D) receiver ('Z62P').
 * Lives in the 0x12498300 flat cave (.text/.rodata only: zero .data/.bss).
 * Non-Z62P requests tail-call the stock Nikon handlers unchanged.
 */
#include "push.h"

#define PUSH_MAGIC   0x5032365Au /* 'Z62P' */
#define PUSH_TAG     0x50555348u /* 'PUSH' */
#define PUSH_MAX     1048576u
#define PUSH_INFO_SZ 32u
#define PUSH_CHUNK_SZ 32u
#define PUSH_OK      0x2001u
/* v3 only. Reject legacy writers. */
#define DRIVE_A 2u
#define DRIVE_B 4u
#define PUSH_BUSY    0x2015u
#define PUSH_BAD     0x2020u

#define ORIG_INFO    0x107718CBu /* stock 0x100C handler (Thumb) */
#define ORIG_SEND    0x1077194Bu /* stock 0x100D handler (Thumb) */

struct push_info_pkt {
    u32 magic;
    u16 ver;
    u16 flags; /* 0 auto, 2 A, 4 B, 8 cancel */
    u32 total;
    u32 crc;
    char name[16];
};

struct push_chunk_pkt {
    u32 magic;
    u16 ver;
    u16 flags;
    u32 seq;
    u32 off;
    u32 total;
    u32 len;
    u32 fcrc;
    u32 ccrc;
};

static int str_eq(const char *a, const char *b)
{
    for (u32 i = 0; i < 16u; ++i) {
        if (a[i] != b[i]) return 0;
        if (a[i] == 0) return 1;
    }
    return 0;
}

static int name_allowed(const char *n)
{
    /* Ensure NUL-terminated within 16 bytes and strictly in the 4-file whitelist. */
    u32 len = 0;
    while (len < 16u && n[len]) ++len;
    if (!len || len >= 16u) return 0;
    return str_eq(n, "Z62APP.BIN") ||
           str_eq(n, "Z62BURST.CFG") ||
           str_eq(n, "Z62AF.CFG") ||
           str_eq(n, "Z62AF.FRM");
}

static int app_idle_ready(void)
{
    const volatile u8 *app = (const volatile u8 *)0xc1811e50;
    return (app[0] == 1 && app[24] == 2);
}

static int write_card_file(char drive, const char *name, const u8 *buf, u32 len)
{
    char path[20];
    z62_card_path(path, drive, name);
    int fd = FN(0x105c1897, int, const char *, u32)(path, 0);
    if (fd < 0) return 0;
    struct { u32 kind; void *buffer; u32 capacity; } req = { 1u, (void *)buf, len };
    u32 actual = 0;
    FN(0x1034bdad, void, void *, u32)((void *)buf, len);
    u32 wr = FN(0x105c17e5, u32, int, void *, u32, u32 *)(fd, &req, len, &actual);
    u32 cl = FN(0x105c1749, u32, int)(fd);
    return (wr == 0u && cl == 0u && actual == len);
}

#define IO_FAILED 0x2002u
#define EXISTS 0x200cu
#define NO_TARGET 0x2013u
#define MISSING 0x043a0084u
#define CANCEL 8u

static u32 finish(struct state *s, u32 rc, u32 error)
{
    struct push_state *p=&s->push;
    if (p->buf_raw) release((void *)p->buf_raw);
    p->buf_raw=0; p->buf=0; p->error=error;
    p->state=error ? 4u : 3u;
    return rc;
}

/* No verified exclusive-create or atomic rename in the camera API.
 * Check twice, fail closed on unknown errors. Caller must be the only writer. */
static u32 inspect(char drive, const char *name, struct push_state *verify)
{
    u32 file[10];
    for (u32 i=0; i<10; ++i) ((volatile u32 *)file)[i]=0;
    char path[20];
    z62_card_path(path,drive,name);
    FN(0x104d67a5,void,u32 *,const char *)(file,path);
    u32 rc=FN(0x104d67a9,u32,u32 *,u32,u32)(file,0,0);
    if (rc!=FS_OK) return !verify && rc==MISSING ? PUSH_OK : IO_FAILED;
    u32 result=EXISTS;
    if (verify) {
        result=IO_FAILED;
        u32 n=verify->total, actual=0;
        if (!file[7] && file[6]==n) {
            u8 *buf=verify->buf;
            for (u32 i=0;i<n;++i) buf[i]^=0xffu;
            FN(0x1034bdad,void,void *,u32)(buf,n);
            struct {u32 kind; u8 *buffer; u32 capacity;} req={1,buf,n+1};
            invalidate(buf,n+64);
            rc=FN(0x104d6927,u32,u32 *,void *,u32,u32 *)(file,&req,n+1,&actual);
            invalidate(buf,n+64);
            if (rc==FS_OK && actual==n && host_crc32(buf,n)==verify->file_crc)
                result=PUSH_OK;
        }
    }
    return FN(0x104d6835,u32,u32 *)(file)==FS_OK ? result : IO_FAILED;
}

static int valid_blob(struct push_state *p)
{
    u32 n=p->total, *h=(u32 *)p->buf;
    if (str_eq(p->name,"Z62APP.BIN")) {
        if (n<128 || h[0]!=0x4d32365a || (h[1]!=1 && h[1]!=2) ||
            h[2]!=Z62_TARGET || h[3]!=n) return 0;
        u32 expected=h[8]; h[8]=0;
        u32 crc=host_crc32(p->buf,n); h[8]=expected;
        return crc==expected;
    }
    if (str_eq(p->name,"Z62AF.FRM"))
        return n==110600 && h[27648]==0x3146415a && h[27649]==host_crc32(p->buf,n-8);
    const u8 *b=p->buf;
    if (n<=14 || n>(str_eq(p->name,"Z62AF.CFG") ? 512u : 1023u) ||
        b[0]!='#'||b[1]!='Z'||b[2]!='2'||b[3]!='2'||b[4]!=':'||b[13]!='\n') return 0;
    u32 crc=host_crc32(b+14,n-14);
    for (int i=12;i>=5;--i,crc>>=4)
        if (b[i]!="0123456789ABCDEF"[crc&15]) return 0;
    return 1;
}

static u32 begin(struct state *s, const struct push_info_pkt *in, u32 len)
{
    struct push_state *p=&s->push;
    if (len!=PUSH_INFO_SZ || in->ver!=3 || !name_allowed(in->name)) return PUSH_BAD;
    if (in->flags==CANCEL && !in->total) {
        if (p->state!=2 || p->file_crc!=in->crc || !str_eq(p->name,in->name)) return PUSH_BAD;
        finish(s,PUSH_OK,0); p->state=0;
        return PUSH_OK;
    }
    if ((in->flags && in->flags!=DRIVE_A && in->flags!=DRIVE_B) ||
        !in->total || in->total>PUSH_MAX) return PUSH_BAD;
    if (p->state==2 || !__atomic_load_n(&s->last_status,__ATOMIC_ACQUIRE) ||
        !app_idle_ready()) return PUSH_BUSY;
    if (s->last_status==12u) return NO_TARGET; /* clean boot */
    u32 drive=in->flags==DRIVE_A ? 'A' : in->flags==DRIVE_B ? 'B' : s->boot_drive;
    if (!drive) {
        int a=host_slot_ready(0), b=host_slot_ready(1);
        if (a==b) return NO_TARGET;
        drive=a?'A':'B';
    }
    if (!host_slot_ready(drive-'A')) return NO_TARGET;
    u32 rc=inspect(drive,in->name,0);
    if (rc!=PUSH_OK) return rc;
    p->magic=PUSH_TAG; p->version=3;
    p->buf_raw=(u32)allocate(in->total+128u);
    if (!p->buf_raw) return finish(s,IO_FAILED,1);
    p->buf=(u8 *)((p->buf_raw+63u)&~63u);
    p->total=in->total; p->received=0; p->file_crc=in->crc;
    s->push_version=in->ver; s->push_flags=in->flags; s->push_target=drive;
    p->last_seq=~0u; p->error=0; p->state=2;
    for (u32 i=0;i<16;++i) p->name[i]=in->name[i];
    return PUSH_OK;
}

static u32 receive(struct state *s, const struct push_chunk_pkt *c, u32 len)
{
    struct push_state *p=&s->push;
    if (p->state!=2 || !p->buf) return PUSH_BAD;
    if (len<PUSH_CHUNK_SZ || c->ver!=s->push_version || c->total!=p->total ||
        c->fcrc!=p->file_crc || (c->flags&~1u)!=s->push_flags) return PUSH_BAD;
    if (!c->len || c->len!=len-PUSH_CHUNK_SZ || c->off!=p->received ||
        c->seq!=p->last_seq+1u || c->len>p->total-c->off ||
        (c->flags&1u)!=(c->off+c->len==p->total)) return finish(s,PUSH_BAD,2);
    if (!app_idle_ready()) return PUSH_BUSY;
    const u8 *data=(const u8 *)(c+1);
    if (host_crc32(data,c->len)!=c->ccrc) return finish(s,PUSH_BAD,3);
    host_copy(p->buf+c->off,data,c->len);
    if (c->flags&1u) {
        if (host_crc32(p->buf,p->total)!=p->file_crc || !valid_blob(p))
            return finish(s,PUSH_BAD,3);
        char drive=(char)s->push_target;
        if (!host_slot_ready(drive-'A')) return finish(s,NO_TARGET,6);
        u32 rc=inspect(drive,p->name,0);
        if (rc!=PUSH_OK) return finish(s,rc,rc==EXISTS?7:4);
        if (!app_idle_ready()) return PUSH_BUSY;
        if (!write_card_file(drive,p->name,p->buf,p->total) ||
            inspect(drive,p->name,p)!=PUSH_OK) return finish(s,IO_FAILED,4);
    }
    p->last_seq=c->seq; p->received+=c->len;
    return (c->flags&1u) ? finish(s,PUSH_OK,0) : PUSH_OK;
}

static u32 dispatch(void *req, void *resp, u32 original)
{
    if (!req) return PUSH_BAD;
    u8 *data=*(u8 **)((u8 *)req+0x20);
    u32 len=*(u32 *)((u8 *)req+0x1c);
    if (!data || len<4u || *(u32 *)data!=PUSH_MAGIC)
        return ((u32 (*)(void *,void *))original)(req,resp);
    struct state *s=host_state();
    if (!s || __atomic_exchange_n(&s->push_lock,1u,__ATOMIC_ACQUIRE)) return PUSH_BUSY;
    u32 rc=original==ORIG_INFO ? begin(s,(const void *)data,len) : receive(s,(const void *)data,len);
    __atomic_store_n(&s->push_lock,0u,__ATOMIC_RELEASE);
    return rc;
}

__attribute__((visibility("default"))) u32 push_info(void *req,void *resp)
{ return dispatch(req,resp,ORIG_INFO); }
__attribute__((visibility("default"))) u32 push_send(void *req,void *resp)
{ return dispatch(req,resp,ORIG_SEND); }
