/* SPDX-License-Identifier: MIT */
/* Observe the real SDK input listener; never consume native count/end events. */
static void stream_event(z72_u32 event,z72_u32 argument)
{
    z72_u32 state=LOAD(stream[0]);
    z72_u32 card=Z72_PRE_CARD_STREAM && fallback[7]==CARD_SHOT;
    z72_u32 owned=fallback[7]==1 || card;
    z72_u32 active=(state==1 || state==2) && owned;
    if (state==3 && owned && event==0x04100074u)
        __atomic_fetch_or(&stream[3],0x80,__ATOMIC_RELAXED);
    if (active && event==0x04100074u) {
        if (!pre_capture_ram(argument,4) || !WORD(argument) || WORD(argument)>0xffffffffu-LOAD(stream[1]))
            __atomic_fetch_or(&stream[3],1,__ATOMIC_RELAXED);
        else __atomic_fetch_add(&stream[1],WORD(argument),__ATOMIC_RELEASE);
        STORE(stream[7],tick());
    }
    /* The original terminal handler resets its accounting. Retain the actual
     * exposure count before forwarding, then require genuine SDK retirement. */
    z72_u32 final=active && event==0x04100075u ? WORD(0xc186931cu) : 0;
    CALL(STREAM_NATIVE,void,z72_u32,z72_u32)(event,argument);
    if (active && event==0x04100075u && !BYTE(0xc18692dcu) && !BYTE(0xc18692ddu) && !BYTE(0xc18692e3u)) {
        if (LOAD(stream[0])==1 && !card) __atomic_fetch_or(&stream[3],2,__ATOMIC_RELAXED);
        if (final!=LOAD(stream[1])) __atomic_fetch_or(&stream[3],4,__ATOMIC_RELAXED);
        STORE(stream[2],final);
        if (card) STORE(card_expected,final);
        else STORE(batch_expected,final);

        ++stream[6]; STORE(stream[11],tick()); STORE(stream[0],3);
    }
}

static z72_u32 stream_expired(z72_u32 now,z72_u32 stamp)
{
    z72_u32 elapsed=now-stamp;
    return elapsed>=20000u && elapsed<0x80000000u;
}

/* Verify all tracked card records have reached scalar done state (2).
 * Never dereference card_jobs[i][0..2] (req/owner/context) here: native card
 * tasks free and reuse those heap blocks (0xC2C7xxxx..0xC2DBxxxx) immediately
 * after 0x041b0031 retires each request. */
static z72_u32 card_owners_idle(void)
{
    z72_u32 tracked=LOAD(card_tracked);
    if (tracked>CARD_RECORDS) return 0;
    for (z72_u32 i=0;i<tracked;++i) {
        if (!LOAD(card_jobs[i][3])) continue;
        if (LOAD(card_jobs[i][4])!=2) return 0;
    }
    return 1;
}

static z72_u32 card_stream_drain(z72_u32 now)
{
    z72_u32 phase=LOAD(stream[0]);
    if (phase==1) {
        z72_u32 reason=0;
        if (LOAD(control)&FROZEN) {
            if (!continue_held() && (LOAD(card_queue_post_seen) || now-LOAD(trigger_tick)>=2000u)) reason|=1;
        } else if (!LOAD(half) || !LOAD(half_latch)) reason|=1;
        /* Reserve room for terminal multi-format / dual-card outputs admitted by SDK. */
        if (LOAD(stream[1])>=CARD_GROUPS-16u || LOAD(card_tracked)>=CARD_RECORDS-48u) reason|=2;
        if (io_result || LOAD(stream[3]) || LOAD(card_burst_stats[3]) ||
            (Z72_PRE_NATIVE_QUEUE && LOAD(gate_fault))) reason|=4;
        if (!LOAD(enabled) || LOAD(enable_request)==1 || (view_blockers()&0x1cu) ||
            capture_warning() || stream_expired(now,LOAD(stream[7]))) reason|=8;
        if (reason) {
            card_queue_cancel_review();
            if (reason==1 && (LOAD(control)&FROZEN) &&
                (continue_held() || (!LOAD(card_queue_post_seen) && now-LOAD(trigger_tick)<2000u))) return 0;
            z72_u32 running=1;
            if (!__atomic_compare_exchange_n(&stream[0],&running,2,0,
                    __ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) return 0;
            STORE(stream[8],now); ++stream[5];
            if ((LOAD(control)&(CANCELLED_GENERATION|FROZEN))==CANCELLED_GENERATION) {
                z72_u32 state=BYTE(CAPTURE_CONTEXT);
                z72_u32 review=LOAD(WORD(CAPTURE_IMAGE_REVIEW));
                z72_u32 cleared=state==1 && review==1;
                if (cleared) STORE(WORD(CAPTURE_IMAGE_REVIEW),0);
            }
            z72_u32 mode=0;
            if (CALL(0x103bd0a7u,z72_u32,const z72_u32 *)(&mode))
                __atomic_fetch_or(&stream[3],8,__ATOMIC_RELAXED);
        }
        return 0;
    }
    if (phase==3 && !(LOAD(stream[3])&0x84u) && !LOAD(card_peer_inflight) &&
        !LOAD(peer_active) && !LOAD(ring_busy) &&
        !card_native_busy() && !WORD(FILE_STATE+0x2c) &&
        LOAD(card_exposures)==LOAD(stream[2]) &&
        LOAD(card_tracked)>=LOAD(stream[2]) &&
        LOAD(card_finished)==LOAD(card_tracked) &&
        card_owners_idle() &&
        LOAD(card_image_next)==LOAD(card_image_count) &&
        (io_result || LOAD(card_image_count)+LOAD(card_queue_pre_done)==LOAD(card_tracked))) {
        if (LOAD(stream[3])) STORE(enabled,0);
        return 1;
    }
    if ((phase==2 || phase==3) && !(LOAD(stream[3])&0x20u) &&
        stream_expired(now,phase==2 ? LOAD(stream[8]) : LOAD(stream[11]))) {
        STORE(enabled,0);
        __atomic_fetch_or(&stream[3],0x20,__ATOMIC_RELAXED);
    }
    return 0;
}

static z72_u32 stream_drain(z72_u32 now)
{
    z72_u32 state=LOAD(stream[0]);
    if (state==1) {
        z72_u32 menu_state=BYTE(0xc1824f20u),playback=BYTE(0xc18281b8u);
        if (!LOAD(enabled) ||
            !LOAD(half) || !LOAD(half_latch) ||
            (LOAD(control)&FROZEN) ||
            LOAD(enable_request)==1 || io_result || copy_failures || LOAD(gate_fault) || LOAD(stream[3]) ||
            (menu_state>=1 && menu_state<=3) || (playback>=1 && playback<=3) ||
            WORD(0xc253dab8u) || capture_warning() || stream_expired(now,LOAD(stream[7]))) {
            z72_u32 running=1;
            if (!__atomic_compare_exchange_n(&stream[0],&running,2,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) return 0;
            STORE(stream[8],now); ++stream[5];
            z72_u32 mode=0;
            z72_u32 result=CALL(0x103bd0a7u,z72_u32,const z72_u32 *)(&mode);
            if (result) { __atomic_fetch_or(&stream[3],8,__ATOMIC_RELAXED); STORE(enabled,0); }
        }
        return 0;
    }
    if (state==3 && !(LOAD(stream[3])&0x80u) && !LOAD(peer_active) && !LOAD(gate_active) && !LOAD(ring_busy) &&
        !BYTE(0xc18692dcu) && !BYTE(0xc18692ddu) && !BYTE(0xc18692e3u) &&
        LOAD(batch_created)==LOAD(stream[2]) && LOAD(batch_seen)==LOAD(stream[2])) {
        if (LOAD(stream[3])) {
            STORE(enabled,0); STORE(fallback[3],0);
        }
        return 1;
    }
    if ((state==2 || state==3) && stream_expired(now,state==2 ? LOAD(stream[8]) : LOAD(stream[11]))) {
        STORE(enabled,0); __atomic_fetch_or(&stream[3],0x20,__ATOMIC_RELAXED);
    }
    return 0;
}
