/* SPDX-License-Identifier: MIT */
/* C 1.70 Photo components (JPEG + NEF RAW / TIFF) -> separately owned native
 * pool allocations with independent RAW (Pool 0x50/0x00/0x2c) and JPEG (Pool 0x0f)
 * budgets and oldest-exposure-group eviction. No borrowed image pointer survives
 * its native output callback / slave acknowledgement.
 */
#define RING_SLOTS 64u /* Z6 II: up to 32 RAW+JPEG pairs or 64 single-format frames */
#define RING_JPEG_BYTES (160u*1024u*1024u) /* Pool 0x0f (211.1 MiB total) cap */
#define RING_RAW_BYTES  (384u*1024u*1024u) /* Pool 0x50/0x00 (748-953 MiB total) cap */
#define RING_BYTES (RING_JPEG_BYTES + RING_RAW_BYTES)
#define RING_FULL_BYTES (Z72_PRE_SEQUENCE ? RING_BYTES : RING_BYTES)
#define MAX_PHOTO_BYTES (128u*1024u*1024u)
#define BURST_FRAMES 32u
#define BATCH_JOBS 64u
#define COPY_ERROR_FIELDS 16u
#define Z62_POOL_BASE_TABLE 0xc26a0c90u

struct cached_jpeg {
    z72_u32 lease,address,capacity,size,ready_tick,generation,order,state;
    z72_u32 pool_id,mode;
    unsigned char raw_dt[12]; /* [0..9]=native context+0x2864 datetime, [10]=valid */
};
struct capture_job {
    z72_u32 request,token,slot,context,order,claimed;
    z72_u32 observed_tick,observed_control;
};
static struct cached_jpeg ring[RING_SLOTS];
/* Job index plus one, zero after a save attempt. Protected by ring_busy. */
static z72_u32 ring_card_job[RING_SLOTS];
static struct capture_job jobs[BATCH_JOBS];
static volatile z72_u32 ring_busy,ring_count,ring_bytes,ring_peak,ring_drops;
static volatile z72_u32 ring_jpeg_bytes,ring_raw_bytes,ring_raw_peak,ring_jpeg_peak;
static volatile z72_u32 batch_expected,batch_seen,batch_created,job_sequence;
static z72_u32 batch_calls,pool_failures,copy_failures,map_failures,cache_saves;
static z72_u32 expired_frames,busy_drops,last_copy_ms,max_copy_ms,window_limited;
static z72_u32 duration_index=1,cycle_pre_saves,cycle_first_file,cycle_last_file;
static z72_u32 choice_time,save_failures,quarantined_bytes,incomplete_pairs;
static volatile z72_u32 layout_failures,pre_failed,copy_error[COPY_ERROR_FIELDS];
/* Last saved cycle: count, first/last observation, trigger; cumulative late
 * publications, post-trigger exclusions, window exclusions; saved window. */
static z72_u32 window_stats[8];
static const z72_u32 durations[]={300,500,700,1000};
/* A valid SD profile overrides the menu for this boot only. */
static volatile z72_u32 card_window_ms;
static z72_u32 pre_window_ms(void)
{
    z72_u32 override=LOAD(card_window_ms);
    return override ? override : durations[duration_index];
}
static const char *const duration_labels[]={"0.3 s","0.5 s","0.7 s","1 s"};
static const char *const time_labels[]={"Pre-capture time: 0.3 s","Pre-capture time: 0.5 s",
    "Pre-capture time: 0.7 s","Pre-capture time: 1 s"};
static _Alignas(64) unsigned char ring_zeros[512],ring_signature[64];

static inline z72_u32 photo_is_raw(z72_u32 mode)
{
    return mode==1u || mode==2u;
}

static inline z72_u32 photo_sig_valid(z72_u32 mode,const unsigned char *sig)
{
    if (photo_is_raw(mode)) {
        return (sig[0]=='I' && sig[1]=='I' && sig[2]==42u && sig[3]==0u) ||
               (sig[0]=='M' && sig[1]=='M' && sig[2]==0u && sig[3]==42u);
    }
    return sig[0]==0xffu && sig[1]==0xd8u;
}

static inline z72_u32 ring_age_exceeds(z72_u32 ref_tick,z72_u32 obs_tick,z72_u32 window)
{
    /* Guard against unsigned underflow when a reordered pre-trigger notice
     * stamps obs_tick slightly after ref_tick: only expire when ref_tick is
     * genuinely later than obs_tick by more than window. */
    z72_u32 diff=ref_tick-obs_tick;
    return diff<0x80000000u && diff>window;
}

/* Keep the first fault even when later outputs are merely drained. The
 * descriptor snapshot contains metadata, never pixel contents.
 */
static void ring_error(z72_u32 reason,z72_u32 record,z72_u32 mode,z72_u32 sum,
    z72_u32 component,const z72_u32 *part,z72_u32 offset,z72_u32 result,z72_u32 order)
{
    if (reason<=6) __atomic_fetch_add(&layout_failures,1,__ATOMIC_RELAXED);
    z72_u32 empty=0;
    if (!__atomic_compare_exchange_n(&copy_error[0],&empty,0xffffffffu,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) return;
    copy_error[1]=tick(); copy_error[2]=WORD(record); copy_error[3]=mode;
    copy_error[4]=WORD(record+0x18); copy_error[5]=sum; copy_error[6]=component;
    copy_error[7]=WORD(record+0x34);
    for (z72_u32 i=0;i<4;++i) copy_error[8+i]=part ? part[i] : 0;
    copy_error[12]=offset; copy_error[13]=result; copy_error[14]=order;
    STORE(copy_error[0],reason);
}

static z72_u32 ring_enter(void)
{
    z72_u32 empty=0;
    return __atomic_compare_exchange_n(&ring_busy,&empty,1,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE);
}
static void ring_leave(void) { STORE(ring_busy,0); }

static void ring_release_one(z72_u32 i)
{
    struct cached_jpeg *f=&ring[i];
    if (!f->lease || f->state==3 || (Z72_PRE_PROMOTE && f->state==4)) return;
    if (ring_card_job[i]) {
        STORE(card_queue_frames[ring_card_job[i]-1].discard,1);
        ring_card_job[i]=0;
    }
    /* Release back to the exact native pool from which this lease came. */
    CALL(0x10299ec1u,z72_u32,z72_u32,z72_u32)(f->lease,f->pool_id);
    if (photo_is_raw(f->mode)) ring_raw_bytes-=f->capacity;
    else ring_jpeg_bytes-=f->capacity;
    ring_bytes-=f->capacity;
    if (f->state==2) --ring_count;
    for (z72_u32 j=0;j<sizeof(*f)/4;++j) ((volatile z72_u32 *)f)[j]=0;
}
static void ring_release(z72_u32 i)
{
    ring_release_one(i);
}

/* Evict the oldest cached exposure group so RAW+JPEG / Backup pairs stay
 * aligned on the newest window under memory or slot pressure (R68/R69). */
static z72_u32 ring_evict_oldest_group(z72_u32 raw_target,z72_u32 allow_any)
{
    z72_u32 found=0,oldest_order=0;
    for (z72_u32 i=0;i<RING_SLOTS;++i) {
        if (ring[i].state!=2) continue;
        if (photo_is_raw(ring[i].mode)!=raw_target) continue;
        if (!found || ring[i].order<oldest_order) {
            oldest_order=ring[i].order;
            found=1;
        }
    }
    if (!found && allow_any) {
        for (z72_u32 i=0;i<RING_SLOTS;++i) {
            if (ring[i].state!=2) continue;
            if (!found || ring[i].order<oldest_order) {
                oldest_order=ring[i].order;
                found=1;
            }
        }
    }
    if (!found) return 0;
    z72_u32 evicted=0;
    for (z72_u32 i=0;i<RING_SLOTS;++i) {
        if (ring[i].state==2 && ring[i].order==oldest_order) {
            ring_release(i);
            ++ring_drops;
            ++window_limited;
            ++evicted;
        }
    }
    return evicted;
}

static void ring_expire(z72_u32 now,z72_u32 generation)
{
    for (z72_u32 i=0;i<RING_SLOTS;++i) if (ring[i].state==2 &&
        (ring[i].generation!=generation ||
         ring_age_exceeds(now,ring[i].ready_tick,pre_window_ms()))) {
        ring_release(i); ++expired_frames;
    }
}
static void ring_maintain(void)
{
    if (!LOAD(enabled) || LOAD(fallback[3]) || LOAD(cycle_done) || !ring_enter()) return;
    z72_u32 now=tick(),current=LOAD(control);
    if (!(current&FROZEN)) ring_expire(now,current&~7u);
    ring_leave();
}

static z72_u32 ring_select_pool(z72_u32 is_raw,z72_u32 bytes)
{
    if (!is_raw) {
        return CALL(0x10299f75u,z72_u32,z72_u32,z72_u32)(0x0fu,bytes)>=3u ? 0x0fu : 0xffffffffu;
    }
    /* Active Z6 II RAW pools in Photo mode: 0x50 (953 MiB), 0x00 (748/187 MiB), 0x2c (223-773 MiB). */
    static const unsigned char raw_pools[3]={0x50u,0x00u,0x2cu};
    z72_u32 any_configured=0;
    for (z72_u32 k=0;k<3u;++k) {
        z72_u32 pid=raw_pools[k];
        if (WORD(Z62_POOL_BASE_TABLE+pid*4u)) {
            any_configured=1;
            if (CALL(0x10299f75u,z72_u32,z72_u32,z72_u32)(pid,bytes)>=3u) return pid;
        }
    }
    /* Fallback for minimal harnesses where Z62_POOL_BASE_TABLE is unpopulated. */
    if (!any_configured && CALL(0x10299f75u,z72_u32,z72_u32,z72_u32)(0x0fu,bytes)>=3u)
        return 0x0fu;
    return 0xffffffffu;
}

static z72_u32 ring_reserve(z72_u32 bytes,z72_u32 mode)
{
    z72_u32 is_raw=photo_is_raw(mode);
    z72_u32 budget=is_raw ? RING_RAW_BYTES : RING_JPEG_BYTES;
    if (bytes>budget) { ++pool_failures; return RING_SLOTS; }

    for (z72_u32 retry=0;retry<2u;++retry) {
        z72_u32 slot=RING_SLOTS,pool_id=0xffffffffu;
        for (z72_u32 tries=0;tries<=RING_SLOTS;++tries) {
            slot=RING_SLOTS;
            for (z72_u32 i=0;i<RING_SLOTS;++i) if (!ring[i].lease) { slot=i; break; }
            z72_u32 used=is_raw ? ring_raw_bytes : ring_jpeg_bytes;
            pool_id=(slot<RING_SLOTS && used<=budget-bytes) ? ring_select_pool(is_raw,bytes) : 0xffffffffu;
            if (slot<RING_SLOTS && pool_id!=0xffffffffu) break;
            if ((LOAD(control)&FROZEN) || !ring_evict_oldest_group(is_raw,slot==RING_SLOTS)) {
                ++pool_failures; return RING_SLOTS;
            }
        }
        if (slot==RING_SLOTS || pool_id==0xffffffffu) return RING_SLOTS;

        struct cached_jpeg *f=&ring[slot];
        z72_u32 lease=CALL(0x10299e4bu,z72_u32,z72_u32,z72_u32,z72_u32)((z72_u32)f,pool_id,bytes);
        if (!lease) {
            if (!retry && !(LOAD(control)&FROZEN) && ring_evict_oldest_group(is_raw,1u))
                continue;
            ++pool_failures; return RING_SLOTS;
        }
        z72_u32 used=is_raw ? ring_raw_bytes : ring_jpeg_bytes;
        z72_u32 node=pre_capture_ram(lease,8) ? WORD(lease+4) : 0;
        /* Note: Pool 0x50/0x00/0x0f pixel blocks reside in 0x82500000..0xfd800000,
         * while lease & node descriptors themselves reside in master DRAM 0xc1800000..0xc6100000. */
        if (!pre_capture_ram(node,12) || WORD(node+8)!=lease || !WORD(node) || WORD(node+4)<bytes ||
            WORD(node+4)>budget-used || WORD(node)>0xffffffffu-WORD(node+4)) {
            CALL(0x10299ec1u,z72_u32,z72_u32,z72_u32)(lease,pool_id);
            ++pool_failures; return RING_SLOTS;
        }
        f->lease=lease; f->address=WORD(node); f->capacity=WORD(node+4);
        f->pool_id=pool_id; f->mode=mode; f->state=1;
        if (is_raw) {
            ring_raw_bytes+=f->capacity;
            if (ring_raw_bytes>ring_raw_peak) ring_raw_peak=ring_raw_bytes;
        } else {
            ring_jpeg_bytes+=f->capacity;
            if (ring_jpeg_bytes>ring_jpeg_peak) ring_jpeg_peak=ring_jpeg_bytes;
        }
        ring_bytes+=f->capacity;
        if (ring_bytes>ring_peak) ring_peak=ring_bytes;
        return slot;
    }
    return RING_SLOTS;
}

static z72_u32 ring_copy_bytes(z72_u32 dest,z72_u32 source,z72_u32 bytes,z72_u32 foreign)
{
    if (!bytes) return 0;
    CALL(0x103deb79u,void,z72_u32)(0xc1808a80u);
    z72_u32 mapped=foreign ? CALL(0x1038a893u,z72_u32,z72_u32,z72_u32,z72_u32)(3,source,bytes) : source;
    z72_u32 result=3;
    if (mapped==0xffffffffu) ++map_failures;
    else result=CALL(0x105bf105u,z72_u32,z72_u32,z72_u32,z72_u32)(dest,mapped,bytes);
    CALL(0x103deb5bu,void,z72_u32)(0xc1808a80u);
    return result;
}

static z72_u32 ring_copy_jpeg(z72_u32 record,z72_u32 mode,const struct capture_job *job)
{
    z72_u32 source_tick=tick(),current=LOAD(control);
    z72_u32 observed=job->observed_tick,order=job->order;
    if (!LOAD(enabled) || (!(current&FROZEN) && !LOAD(half)) ||
        (current&~7u)!=(frame_control&~7u) ||
        (current&~7u)!=(job->observed_control&~7u) ||
        !__atomic_compare_exchange_n(&control,&current,current,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) return 0;
    z72_u32 post=(job->observed_control&FROZEN)!=0;
    if (post && !Z72_PRE_PROMOTE) { ++window_stats[5]; return 0; }
    if (!post && (current&FROZEN) &&
        ring_age_exceeds(LOAD(trigger_tick),observed,pre_window_ms())) {
        ++window_stats[6]; return 0;
    }
    if (!ring_enter()) {
        ++busy_drops; ++ring_drops; ++window_limited;
        return 0;
    }
    z72_u32 total=WORD(record+0x18),parts[6][4],sum=0,n=0,result=0;
    z72_u32 max_comp=photo_is_raw(mode) ? 4u : 6u;
    if (WORD(record+0x1c) || total<8 || total>MAX_PHOTO_BYTES || WORD(record+0x34)>1) {
        ring_error(2,record,mode,0,0,0,0,WORD(record+0x1c),order); result=3;
    }
    for (z72_u32 i=0;!result && i<max_comp;++i) {
        z72_u32 component=CALL(0x104f1b71u,z72_u32,z72_u32,z72_u32)(mode,i);
        z72_u32 r=CALL(0x104f1b1du,z72_u32,z72_u32,z72_u32,z72_u32,void *)(mode,record,component,parts[n]);
        if (r==1) continue;
        if (r || !parts[n][0] || parts[n][1]<parts[n][2] || parts[n][2]>sizeof(ring_zeros)) {
            ring_error(r ? 3 : 4,record,mode,sum,i,parts[n],0,r,order); result=3; break;
        }
        z72_u32 bytes=parts[n][1]-parts[n][2];
        if (bytes>total-sum || parts[n][2]>total-sum-bytes || parts[n][0]>0xffffffffu-bytes) {
            ring_error(5,record,mode,sum,i,parts[n],0,0,order); result=3; break;
        }
        sum+=bytes+parts[n][2]; ++n;
    }
    if (!result && sum!=total) {
        ring_error(6,record,mode,sum,max_comp,n ? parts[n-1] : 0,0,0,order); result=3;
    }
    z72_u32 slot=RING_SLOTS;
    if (!result) {
        ring_expire((LOAD(control)&FROZEN) ? LOAD(trigger_tick) : tick(),current&~7u);
        slot=ring_reserve((total+511u)&~511u,mode);
        if (slot==RING_SLOTS) {
            ++ring_drops; ++window_limited;
        }
    }
    if (!result && slot<RING_SLOTS) {
        struct cached_jpeg *f=&ring[slot];
        z72_u32 offset=0;
        CALL(0x1034bdadu,void,const void *,z72_u32)(ring_zeros,sizeof(ring_zeros));
        for (z72_u32 i=0;i<n && !result;++i) {
            z72_u32 bytes=parts[i][1]-parts[i][2],done=0;
            while (done<bytes && !result) {
                z72_u32 count=bytes-done;
                if (count>0x100000u) count=0x100000u;
                result=ring_copy_bytes(f->address+offset,parts[i][0]+done,count,WORD(record+0x34));
                if (result) ring_error(7,record,mode,sum,i,parts[i],offset,result,order);
                done+=count; offset+=count;
            }
            if (!result && parts[i][2]) {
                result=ring_copy_bytes(f->address+offset,(z72_u32)ring_zeros,parts[i][2],0);
                if (result) ring_error(8,record,mode,sum,i,parts[i],offset,result,order);
                offset+=parts[i][2];
            }
        }
        if (!result) {
            CALL(0x1034bde9u,void,void *,z72_u32)(ring_signature,sizeof(ring_signature));
            result=ring_copy_bytes((z72_u32)ring_signature,f->address,8,0);
            CALL(0x1034bde9u,void,void *,z72_u32)(ring_signature,sizeof(ring_signature));
            if (result) ring_error(9,record,mode,sum,max_comp,0,0,result,order);
            else if (!photo_sig_valid(mode,ring_signature)) {
                ring_error(10,record,mode,sum,max_comp,0,0,WORD((z72_u32)ring_signature),order); result=3;
            }
        }
        if (result) {
            f->state=3; quarantined_bytes+=f->capacity; ++copy_failures;
        } else {
            f->size=total; f->ready_tick=observed; f->generation=current&~7u;
            f->order=order; f->mode=mode;
            z72_u32 ctx=WORD(record+8);
            f->raw_dt[10]=0;
            if (pre_capture_ram(ctx,0x2870u)) {
                z72_u32 yr=BYTE(ctx+0x2864u)|((z72_u32)BYTE(ctx+0x2865u)<<8);
                if (yr>=1980u && yr<=2107u) {
                    for (z72_u32 b=0;b<10u;++b) f->raw_dt[b]=BYTE(ctx+0x2864u+b);
                    f->raw_dt[10]=1u;
                }
            }
            if (job->request && job->request<=CARD_RECORDS) {
                ring_card_job[slot]=job->request;
                card_queue_frames[job->request-1].cached=1;
            }
            f->state=2; ++ring_count; ++published; complete_tick=tick();
            if (current&FROZEN) ++window_stats[4];
        }
    }
    last_copy_ms=tick()-source_tick;
    if (last_copy_ms>max_copy_ms) max_copy_ms=last_copy_ms;
    ring_leave(); return result;
}

static void batch_track(z72_u32 event,z72_u32 request)
{
    if (fallback[7]!=1 || (event!=0x041b0001u && event!=0x041b0090u && event!=0x041b0095u &&
        !(Z72_PRE_CONTINUOUS && !event)) ||
        !pre_capture_ram(request,0x4bdc)) return;
    z72_u32 owner=WORD(request+0xc),context=pre_capture_ram(owner,0x4f8) ? WORD(owner+0x4f4) : 0;
    if (!pre_capture_ram(context,0x3400) || (BYTE(context+0x27fa)!=1 && BYTE(context+0x27fa)!=2)) return;
    z72_u32 token=WORD(request+0x4bd8),slot=WORD(request+0x4bc8);
    for (z72_u32 i=0;i<BATCH_JOBS;++i) if (LOAD(jobs[i].request)==request &&
        LOAD(jobs[i].claimed)==2 && jobs[i].token==token && jobs[i].slot==slot && jobs[i].context==context)
    {
        if (event) return;
        ++stream[12]; break;
    }
    for (z72_u32 i=0;i<BATCH_JOBS;++i) if (LOAD(jobs[i].request)==request && LOAD(jobs[i].claimed)!=2) {
        if (!LOAD(jobs[i].claimed)) { jobs[i].token=token; jobs[i].slot=slot; jobs[i].context=context; }
        return;
    }
    for (z72_u32 attempt=0;attempt<=Z72_PRE_CONTINUOUS;++attempt)
    for (z72_u32 i=0;i<BATCH_JOBS;++i) {
        z72_u32 empty=0;
        if (attempt && stream_reusable(i)) empty=2;
        if (__atomic_compare_exchange_n(&jobs[i].claimed,&empty,3,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) {
            if (empty==2) stream_recycled(i);
            jobs[i].token=token; jobs[i].slot=slot; jobs[i].context=context;
            jobs[i].observed_tick=tick(); jobs[i].observed_control=LOAD(control);
            jobs[i].order=__atomic_add_fetch(&job_sequence,1,__ATOMIC_RELAXED);
            STORE(jobs[i].request,request); STORE(jobs[i].claimed,0);
            if (!empty) {
                z72_u32 created=__atomic_add_fetch(&batch_created,1,__ATOMIC_RELEASE);
                if (created>stream[10]) stream[10]=created;
            } else ++batch_created;
            return;
        }
    }
}
static z72_u32 batch_claim(z72_u32 request)
{
    for (z72_u32 i=0;i<BATCH_JOBS;++i) if (LOAD(jobs[i].request)==request) {
        z72_u32 unclaimed=0;
        if (__atomic_compare_exchange_n(&jobs[i].claimed,&unclaimed,1,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE))
            return i+1;
    }
    return 0;
}
