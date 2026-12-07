/* SPDX-License-Identifier: MIT */
/* Pre-trigger interception in the original card output tasks for both JPEG
 * (mode 0, 3) and NEF RAW / TIFF (mode 1, 2), single-card and dual-card
 * (Overflow, Backup, RAW Slot 1 + JPEG Slot 2). Keeps only owned pool copies
 * and unopened native DCF file reservations.
 */
static z72_u32 card_queue_pre_slot(z72_u32 id)
{
    for (z72_u32 i=0;i<CARD_RECORDS && id;++i) {
        if (LOAD(card_jobs[i][3])!=id) continue;
        /* track_card claims each DCF ID once per admission. A post-trigger
         * or retired match can go straight back to the native card writer. */
        if (LOAD(card_jobs[i][4])==1 && !(card_queue_frames[i].control&FROZEN)) return i;
        break;
    }
    return CARD_RECORDS;
}

static z72_u32 card_queue_copy(z72_u32 slot,z72_u32 record,z72_u32 mode)
{
    z72_u32 context=WORD(record+8),result=3;
    if (mode<=3u && WORD(record)==LOAD(card_jobs[slot][3]) &&
        (BYTE(context+0x27fa)==0 || BYTE(context+0x27fa)==2) && !BYTE(context+0xe7) &&
        WORD(context+0x2858)==card_queue_frames[slot].exposure) {
        _Alignas(8) const struct capture_job stamp={
            .request=slot+1,
            .observed_tick=card_queue_frames[slot].tick,
            .observed_control=card_queue_frames[slot].control,
            .order=card_queue_frames[slot].exposure
        };
        result=ring_copy_jpeg(record,mode,&stamp);
    }
    if (!card_queue_frames[slot].cached) STORE(card_queue_frames[slot].discard,1);

    __atomic_fetch_add(&card_queue_pre_done,1,__ATOMIC_ACQ_REL);
    return result;
}

static z72_u32 card_queue_local(void)
{
    z72_u32 request=WORD(FILE_STATE+0x2c);
    if (!pre_capture_ram(request,0x4bb8) || WORD(request+4)) return 0;
    z72_u32 count=WORD(request+0x7c);
    if (!count || count>4u) return 0;

    /* Native 0x102c22ae: entry = request + count * 0xb8 - 0x38, record = entry + 0x58. */
    z72_u32 entry=request+count*0xb8u-0x38u;
    z72_u32 rec_ptr=entry+0x58u;
    z72_u32 id=WORD(rec_ptr);
    z72_u32 slot=card_queue_pre_slot(id);
    if (slot==CARD_RECORDS || LOAD(card_routes[slot])!=1 || card_jobs[slot][0]!=request)
        return 0;

    z72_u32 owner=WORD(request+0xc);
    if (owner!=card_jobs[slot][1] || !pre_capture_ram(owner,0x4f8))
        return 0;

    z72_u32 context=WORD(owner+0x4f4);
    z72_u32 lease_slot=owner+0x41cu+count*4u;
    if (context!=card_jobs[slot][2] || !pre_capture_ram(context,0x3400) ||
        WORD(rec_ptr+8u)!=context || !WORD(owner+0x41c) || !WORD(lease_slot))
        return 0;

    z72_u32 format=CALL(0x1050c19fu,z72_u32,z72_u32)(id);
    if (format>3u) return 0;
    _Alignas(8) z72_u32 record[14];
    for (z72_u32 i=0;i<13;++i) record[i]=WORD(rec_ptr+4u*i);
    record[13]=0; /* Stock local card wrapper supplies source flag 0. */

    /* Preserve 0x102c2278 / 0x102c2347 enter/leave, per-record lease release,
     * count decrement, terminal 0x041b0002 notice (only when count reaches 0),
     * sidecar pass, and ready signal. */
    CALL(0x103c1951u,void,z72_u32)(0xc239b390u);
    z72_u32 result=card_queue_copy(slot,(z72_u32)record,format);
    BYTE(entry+0xb4u)=(unsigned char)result;
    if (result) WORD(request+0x4bb4)=0;
    CALL(0x10309d9fu,void,z72_u32,z72_u32)(WORD(lease_slot),0xd);
    WORD(lease_slot)=0;
    z72_u32 rem=count-1u;
    WORD(request+0x7c)=rem;
    if (!rem) {
        CALL(WORD(FILE_STATE+0x14),void,z72_u32,z72_u32)(0x041b0002u,0);
        WORD(request+0x78)|=2u;
        if (WORD(owner+0x4e8) || WORD(owner+0x4ec) || WORD(owner+0x4f0))
            CALL(0x102c2111u,void,z72_u32)(request);
    }
    CALL(0x103c1941u,void,z72_u32,z72_u32)(0xc239b390u,200);
    CALL(0x1035d375u,void,z72_u32,z72_u32)(FILE_STATE+0x24,1);
    return 1;
}

static z72_u32 card_queue_peer(z72_u32 event,z72_u32 packet)
{
    if (event!=0x42070001u || !pre_capture_ram(packet,16) || WORD(packet)!=3 ||
        BYTE(packet+8)!=0 || BYTE(packet+9)>3u || !WORD(packet+12)) return 0;

    z72_u32 waiting=0;
    for (z72_u32 i=0;i<CARD_RECORDS && !waiting;++i)
        if (LOAD(card_routes[i])==2 && LOAD(card_jobs[i][4])==1 &&
            !(card_queue_frames[i].control&FROZEN)) waiting=1;
    if (!waiting) return 0;

    z72_u32 idle=0;
    if (!__atomic_compare_exchange_n(&peer_active,&idle,1,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) return 0;
    for (z72_u32 i=0;i<sizeof(peer_wire);++i) peer_wire[i]=0;
    for (z72_u32 i=0;i<sizeof(peer_context);++i) peer_context[i]=0;
    for (z72_u32 i=0;i<14;++i) peer_record[i]=0;
    for (z72_u32 i=0;i<22;++i) peer_headers[i]=0;

    CALL(0x104f12d3u,z72_u32,z72_u32,void *,void *,void *,void *)(
        packet+8,peer_wire,peer_record,peer_context,peer_headers);
    z72_u32 slot=card_queue_pre_slot(peer_record[0]);
    z72_u32 mode=BYTE(packet+9);
    if (slot==CARD_RECORDS || LOAD(card_routes[slot])!=2 ||
        peer_record[2]!=(z72_u32)peer_context || peer_record[3]!=(z72_u32)peer_headers ||
        peer_record[13]!=1 || (peer_record[0]&15u)!=mode) {
        STORE(peer_active,0); return 0;
    }
    /* Native 0x104f1580/5a2 copies 0x24 bytes (9 words) for mode 0/3 and 0x0c
     * bytes (3 words) for mode 1/2 from wire+0x120. peer_wire is zero-cleared. */
    z72_u32 extra_words=photo_is_raw(mode) ? 3u : 9u;
    for (z72_u32 i=0;i<9u;++i)
        peer_extra[i]=i<extra_words ? WORD((z72_u32)peer_wire+0x120u+4u*i) : 0u;
    peer_record[4]=(z72_u32)peer_extra;

    z72_u32 ready=1;
    /* Mark before ACK; no pointer to this frame may be touched after ACK. */
    if (!__atomic_compare_exchange_n(&card_jobs[slot][4],&ready,3,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) {
        STORE(peer_active,0); return 0;
    }
    unsigned char result=(unsigned char)card_queue_copy(slot,(z72_u32)peer_record,mode);
    z72_u32 ack=CALL(0x1038aa6fu,z72_u32,z72_u32,z72_u32,z72_u32,const void *)(5,4,1,&result);

    if (ack==1) {
        STORE(card_jobs[slot][4],2);
        finish_card(result);
    } else STORE(gate_fault,1);
    STORE(peer_active,0);
    return 1;
}

static void card_queue_cancel_expired(void)
{
    for (z72_u32 i=0;i<CARD_RECORDS;++i)
        if (LOAD(card_queue_frames[i].discard)==1 && LOAD(card_jobs[i][4])==2) {
            STORE(card_queue_frames[i].discard,2);
            /* Native rollback for a reserved DCF ID that never opened. */
            CALL(0x10509ce9u,void,z72_u32)(LOAD(card_jobs[i][3]));
        }
}
