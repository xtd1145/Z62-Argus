/* SPDX-License-Identifier: MIT */
/* Z6 II C 1.70 (eg1850_mas_01700) AF SDK entry relocation metadata.
 * Auto-generated from eg1850_mas_01700 disassembly:
 *   AF_SDK_START = 0x103bcb0a  AF_SDK_BYTES = 0x59c  FNV-1a = 0x112e7af
 *   af_sdk_input_mask call site offset = 0xd4 (target 0x1022ba51)
 */
#define AF_SDK_START 0x103bcb0au
#define AF_SDK_BYTES 0x59cu
#define AF_SDK_STUB_BASE 0x5a0u
static const z72_u32 af_sdk_calls[][2]={
    {0xeu,0x103c3115u},
    {0x22u,0x101004cfu},
    {0x32u,0x103f4653u},
    {0x46u,0x1035d3bfu},
    {0x50u,0x1035d37bu},
    {0xa0u,0x1032660du},
    {0xa8u,0x102280f9u},
    {0xb4u,0x1034c37fu},
    {0xbau,0x103be0ddu},
    {0xc2u,0x103be145u},
    {0xceu,0x1022ad39u},
    {0xd4u,0x1022ba51u},
    {0xdau,0x1022c743u},
    {0xe4u,0x103be009u},
    {0xf4u,0x1034c37fu},
    {0x102u,0x1034c37fu},
    {0x10cu,0x1034c37fu},
    {0x134u,0x1034c37fu},
    {0x14eu,0x1034c37fu},
    {0x15cu,0x1034c37fu},
    {0x170u,0x1034c37fu},
    {0x17eu,0x1034c37fu},
    {0x192u,0x1034c37fu},
    {0x1b2u,0x10229b59u},
    {0x1beu,0x10229b59u},
    {0x1cau,0x10229b59u},
    {0x1d6u,0x10229b59u},
    {0x1e0u,0x1022b7c5u},
    {0x1f0u,0x1034c37fu},
    {0x1feu,0x1034c37fu},
    {0x208u,0x10229e59u},
    {0x218u,0x103be0a5u},
    {0x224u,0x1022a0a5u},
    {0x22au,0x103be0a5u},
    {0x234u,0x103bc297u},
    {0x24eu,0x1050b5b9u},
    {0x256u,0x1034c37fu},
    {0x274u,0x1034c37fu},
    {0x2aeu,0x1034c37fu},
    {0x2b8u,0x1034c37fu},
    {0x2dau,0x1034c37fu},
    {0x2eau,0x1034c37fu},
    {0x2feu,0x1035d1ecu},
    {0x30eu,0x103be0a5u},
    {0x31eu,0x103bb6b7u},
    {0x324u,0x103bc2d9u},
    {0x338u,0x103be047u},
    {0x33cu,0x10509a45u},
    {0x34eu,0x103bb6b7u},
    {0x360u,0x103bc6b5u},
    {0x36cu,0x103bdf81u},
    {0x37eu,0x1034c37fu},
    {0x38eu,0x103bc4ebu},
    {0x396u,0x103be047u},
    {0x39au,0x10509a45u},
    {0x3acu,0x103bb6b7u},
    {0x3b2u,0x103be083u},
    {0x3bau,0x103bdf81u},
    {0x3c0u,0x1034c37fu},
    {0x3d6u,0x1034c37fu},
    {0x3e0u,0x103be4c5u},
    {0x3ecu,0x103be0a5u},
    {0x3f2u,0x103be457u},
    {0x3feu,0x103bdfa3u},
    {0x406u,0x103bdfc5u},
    {0x422u,0x1034c37fu},
    {0x456u,0x1034c37fu},
    {0x462u,0x103be083u},
    {0x46au,0x103be083u},
    {0x470u,0x103bc74bu},
    {0x478u,0x103be083u},
    {0x47eu,0x103bc7e5u},
    {0x486u,0x103be0c1u},
    {0x48au,0x103be047u},
    {0x48eu,0x10509a45u},
    {0x4b2u,0x103bb6b7u},
    {0x4beu,0x103bc3dbu},
    {0x4c6u,0x103be0a5u},
    {0x4d2u,0x103bdfc5u},
    {0x4d8u,0x103bdfa3u},
    {0x4e2u,0x103bc56fu},
    {0x4ecu,0x103bb7e7u},
    {0x4f8u,0x103be0c1u},
    {0x4fcu,0x103be047u},
    {0x500u,0x10509a45u},
    {0x512u,0x103bb6b7u},
    {0x51cu,0x103be083u},
    {0x522u,0x103bdfc5u},
    {0x528u,0x103bdfa3u},
    {0x52eu,0x103bdf81u},
    {0x538u,0x103bc7e5u},
    {0x544u,0x103bc74bu},
    {0x548u,0x103be047u},
    {0x54cu,0x10509a45u},
    {0x55eu,0x103bb6b7u},
    {0x56cu,0x103be083u},
    {0x572u,0x103bdfc5u},
    {0x578u,0x103bdfa3u},
    {0x57eu,0x103bdf81u},
    {0x584u,0x103be0a5u},
    {0x590u,0x102280f9u},
};

static _Alignas(64) unsigned char af_sdk_code[2432];
static z72_u32 af_stats[8];
static z72_u32 local_af_active(void)
{
    if (!(LOAD(control)&~7u) || (!LOAD(half_latch) && !LOAD(in_flight) &&
        !destination_phase && !LOAD(release_pending)) || (view_blockers()&0x1fu)) return 0;
    if (CALL(0x1022ba51u,z72_u32,void)()!=1 ||
        !CALL(0x1022ce23u,z72_u32,z72_u32)(0x5a)) return 0;
    return CALL(0x1022ba51u,z72_u32,void)()==1;
}

static z72_u32 af_sdk_input_mask(void)
{
    z72_u32 mask=CALL(0x1022ba51u,z72_u32,void)();
    af_stats[2]=mask;
    if (mask==1 && local_af_active()) { ++af_stats[4]; return 0; }
    return mask;
}

static z72_u32 local_control_busy(void)
{
    z72_u32 busy=WORD(0xc1869320u) || WORD(0xc1869324u);
    if (busy && local_af_active()) { ++af_stats[5]; return 0; }
    return busy;
}

static z72_u32 af_sdk_prepare(void)
{
    z72_u32 hash=2166136261u;
    for (z72_u32 i=0;i<AF_SDK_BYTES;++i) hash=(hash^BYTE(AF_SDK_START+i))*16777619u;
    if (hash!=0x112e7afu) { af_stats[0]=1; return 1; }
    unsigned char *entry=af_sdk_code+2;
    for (z72_u32 i=0;i<AF_SDK_BYTES;++i) entry[i]=BYTE(AF_SDK_START+i);
    z72_u32 count=sizeof(af_sdk_calls)/sizeof(af_sdk_calls[0]);
    for (z72_u32 i=0;i<count;++i) {
        z72_u32 site=(z72_u32)entry+af_sdk_calls[i][0];
        z72_u32 stub=(z72_u32)af_sdk_code+AF_SDK_STUB_BASE+8*i;
        z72_u32 target=af_sdk_calls[i][1];
        if (af_sdk_calls[i][0]==0xd4u) target=(z72_u32)af_sdk_input_mask;
        WORD(stub)=0xf000f8dfu;
        WORD(stub+4)=target;
        z72_u32 delta=stub-site-4,s=delta>>24&1u;
        z72_u32 j1=1u^((delta>>23&1u)^s),j2=1u^((delta>>22&1u)^s);
        *(volatile unsigned short *)site=(unsigned short)(0xf000u|(s<<10)|(delta>>12&0x3ffu));
        *(volatile unsigned short *)(site+2)=(unsigned short)(0xd000u|(j1<<13)|(j2<<11)|(delta>>1&0x7ffu));
    }
    for (z72_u32 p=(z72_u32)af_sdk_code;p<(z72_u32)af_sdk_code+sizeof(af_sdk_code);p+=32)
        __asm__ volatile("mcr p15,0,%0,c7,c11,1" :: "r"(p) : "memory");
    z72_u32 zero=0;
    __asm__ volatile("dsb sy\n mcr p15,0,%0,c7,c1,0\n dsb sy\n isb sy" :: "r"(zero) : "memory");
    af_stats[0]=0; return 0;
}

__attribute__((noinline)) static z72_u32 af_capture(const z72_u32 *request,void *callback)
{
    ++af_stats[1];
    return CALL((z72_u32)af_sdk_code+3u,z72_u32,const z72_u32 *,void *)(request,callback);
}
