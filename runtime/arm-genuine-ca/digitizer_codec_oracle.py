"""Codec-only oracle. Pure transcript data; no Apple module load or callbacks.
Unknown constructor fields are compared to ACTUAL producer snapshots, never
filled with defaults. A synthetic transcript passing this is not native proof.
"""
import math
import struct

def check_digitizer_codec(rows, record, require, fixture_sha256):
    def one(role, stage, phase=None):
        xs=[x for x in rows if x.get('role')==role and x.get('stage')==stage and
            (phase is None or x.get('phase')==phase)]
        require(len(xs)==1, 'expected exactly one %s/%s/%s' % (role,stage,phase))
        return xs[0]
    def events(name, count):
        xs=[x for x in rows if x.get('event')==name]
        require(len(xs)==count, 'wrong %s count' % name)
        return xs
    def event(name): return events(name,1)[0]
    def bits(value): return struct.pack('>d',value).hex()
    ctl=record['digitizer_codec_control']
    nonce=ctl['nonce_hex']
    require(ctl['fixture_sha256']==fixture_sha256 and ctl['nonce_bytes']==8 and
            type(nonce) is str and len(nonce)==16 and bytes.fromhex(nonce).hex()==nonce and
            ctl['sender_service_registered'] is False and ctl['UIKit_ready'] is False and ctl['events']==2,
            'controller nonce/scope binding differs')
    for x in rows:
        for k in ('actual_input','ui_passed','presentation_passed','Demoapp_success','source_registered','UIKit_ready'):
            if k in x: require(x[k] is False, 'scope credit forbidden: '+k)
    for role in ('provider','client'):
        require(one(role,'digitizer-identity')['fixture_sha256']==fixture_sha256,'fixture identity differs')
    for obj,keys in [(one('provider','final'),('actual_input','ui_passed','presentation_passed','Demoapp_success','source_registered','UIKit_ready')), (one('client','final'),('actual_input','source_registered','UIKit_ready'))]:
        require(all(obj[k] is False for k in keys),'required explicit false scope flags missing')
    scratch, registered=one('provider','scratch-queue'),one('provider','serializer-registered')
    launched, exe=one('provider','client-exec'),one('client','exec')
    created,ready=one('client','created'),one('client','notification-ready')
    final,cf=one('provider','final'),one('client','final')
    opened,memory,queue=event('iohid-open'),event('iohid-queue-memory'),event('iohid-queue-create')
    start,retired=event('iohid-queue-start'),event('iohid-transport-retired')
    require(scratch['errno']==0 and scratch['events_serialized']==0 and registered['errno']==0 and
            all(scratch[k] is True for k in ('queue_created','active','memory_handle_matched','empty_dequeue_null')),
            'scratch/serializer setup refused')
    audit=opened['audit_words']
    require(type(audit) is list and len(audit)==8 and all(type(v) is int and 0<=v<2**32 for v in audit) and
            audit==exe['audit_words']==final['bound_audit_words'] and
            audit[5]==exe['pid']==launched['child_pid'] and created['client'] is True and created['type']==2 and
            opened['reply_kr']==0 and opened['client_type']==2 and opened['generation']==final['generation']==1,
            'full actual child audit/generation differs')
    lookups=[x for x in rows if x.get('stage')=='iohid-lookup']
    require(len(lookups)==1 and lookups[0]['routine']==207 and lookups[0]['flags']==8 and
            lookups[0]['error']==lookups[0]['reply_rc']==0 and lookups[0]['provided'] is True and
            lookups[0]['audit_admitted'] is True,'exact-name audited lookup refused')
    require(memory['capacity']==scratch['capacity']==final['capacity']==0x20000 and
            memory['allocate_kr']==memory['entry_kr']==memory['alias_map_kr']==0 and
            memory['alias_distinct'] is True and memory['alias_header_matched'] is True and
            final['alias_header_matched'] is True and queue['reply_kr']==0 and queue['notification_right_retained'] is True and
            memory['region_size']==memory['entry_size']==scratch['region_size']==final['region_size']==cf['expected_region_size'] and
            start['head']==start['tail']==start['drained']==0, 'shared queue setup differs')
    published=events('iohid-publish',2)
    require(not [x for x in rows if x.get('event')=='iohid-publish-refused'],'publication refused')
    for stage in ('constructed','scratch-readback','publication','acknowledged','after-handled-source'):
        require(len([x for x in rows if x.get('role')=='provider' and x.get('stage')==stage])==2,'extra provider '+stage)
    for stage in ('runloop-enter','runloop-returned','callback-copy'):
        require(len([x for x in rows if x.get('role')=='client' and x.get('stage')==stage])==2,'extra client '+stage)
    ni=int.from_bytes(bytes.fromhex(nonce)[:4],'little'); ident=int.from_bytes(bytes.fromhex(nonce)[4:],'little')
    def snapshot(x,phase):
        require(x['phase']==phase and x['sender_null'] is True and x['malformed_errors']==0 and
                x['nonce_hex']==nonce and x['UIKit_ready'] is False and x['source_registered'] is False,
                'actual snapshot scope/nonce differs')
        for name,transducer,index,identity,children in [('root',3,ni,ident,1),('leaf',2,ni^0xa5a5a5a5,ident^0x5a5a5a5a,0)]:
            n=x[name];iv=n['integer'];fv=n['floating'];touch=int(phase==0);mask=0x23 if phase==0 else 0x27
            require(all(type(n[k]) is int and 0<=n[k]<2**64 for k in ('present','type','flags','timestamp_type','parent_matches','children','timestamp','sender')) and
                    type(n['attribute_length']) is int and n['present']==1 and n['type']==11 and n['parent_matches']==1 and n['children']==children and
                    n['timestamp_type']==0 and n['sender']==n['attribute_length']==0 and
                    type(n['timestamp']) is int and 0<n['timestamp']<2**64 and
                    type(n['flags']) is int and n['flags']&0x30001==0x10001|(touch<<17) and
                    type(iv) is list and len(iv)==32 and all(type(v) is int and -(2**63)<=v<2**63 for v in iv) and
                    type(fv) is list and len(fv)==32 and all(type(v) is str and len(v)==16 and bytes.fromhex(v).hex()==v and math.isfinite(struct.unpack('>d',bytes.fromhex(v))[0]) for v in fv),
                    'raw node header/field coverage differs')
            require((iv[3],iv[4],iv[5],iv[6],iv[7],iv[8],iv[9],iv[0x16],iv[0x18],iv[0x19])==
                    (touch if name=='root' else 0,transducer,index,identity,mask,1,touch,0,mask if name=='root' else 0,0),
                    'actual root/leaf contact/mask/options relationship differs')
            for i,value in ((0,.25),(1,.75),(2,0),(0xa,.5 if touch else 0),(0xc,.125)):
                require(fv[i]==bits(value),'actual constructor scalar differs')
            if name=='leaf':
                for i,value in ((0x11,.75),(0x12,.5),(0x13,.25),(0x14,7),(0x15,5)):
                    require(fv[i]==bits(value),'actual finger quality scalar differs')
        require(x['root']['timestamp']==x['leaf']['timestamp'],'root/leaf Mach time differs')
    previous_tail=0;previous_ticks=0;previous_after=None;entry_sizes=[]
    readiness=sorted((ready,start),key=rows.index)
    ordered=[registered,*readiness]
    require(rows.index(scratch)<rows.index(registered)<rows.index(exe)<rows.index(created)<rows.index(ready) and
            rows.index(queue)<rows.index(start), 'readiness before its genuine setup')
    for phase in range(2):
        built=one('provider','constructed',phase);received=one('client','callback-copy',phase)
        readback=one('provider','scratch-readback',phase);pub=one('provider','publication',phase)
        entered=one('client','runloop-enter',phase);returned=one('client','runloop-returned',phase)
        ack=one('provider','acknowledged',phase);after=one('provider','after-handled-source',phase)
        snapshot(built,phase);snapshot(received,phase)
        # All generic fields and BOTH getter results for EVERY pinned selector,
        # not just the expected test scalars. Unknown/reserved results must match.
        require(built['root']==received['root'] and built['leaf']==received['leaf'],
                'actual constructed/callback raw fields or child relation changed')
        ticks=built['root']['timestamp'];require(ticks>previous_ticks,'down/up Mach time not increasing');previous_ticks=ticks
        require(readback['errno']==readback['enqueue_result']==0 and readback['decoded'] is True and
                readback['reencode_ok'] is True and readback['reencoded_bytes_equal'] is True and
                readback['event_type']==readback['decoded_type']==11 and readback['timestamp']==readback['decoded_timestamp']==ticks,
                'genuine scratch roundtrip differs')
        size=pub['entry_size'];entry_sizes.append(size)
        require(type(size) is int and 0<size<0x20000//2-4 and size%4==0 and size==readback['entry_size'] and
                pub['errno']==pub['ring_result']==pub['lease_commit_result']==0 and
                pub['events_published']==pub['lease_gate_calls']==pub['lease_commit_calls']==pub['serialize_calls']==phase+1 and
                pub['audit_words']==audit and pub['generation']==1 and pub['head']==previous_tail and
                pub['tail']==previous_tail+size+4 and pub['notified'] is True and pub['notify_kr']==0,
                'single owner-gated publication/notification differs')
        for k in ('errno','ring_result','entry_size','head','tail','notified','notify_kr'):
            require(published[phase][k]==pub[k],'transport/publication differs: '+k)
        require(entered['return_after_source_handled'] is True and returned['run_loop_result']==4 and
                returned['event_callbacks']==phase+1 and ack['audit_words']==audit and ack['generation']==1 and
                ack['all_fields_equal'] is True and ack['nonce_hex']==nonce and after['generation']==1 and
                after['child_held_until_release'] is True and after['head']==after['tail']==pub['tail'],
                'handled-source snapshot acknowledgement/drain differs')
        ordered += [built,readback,published[phase],pub,entered,returned,received,ack,after]
        previous_tail=pub['tail'];previous_after=after
    require(entry_sizes[0]==entry_sizes[1],'down/up tree serialized lengths differ')
    stop_rows=[(i,x) for i,x in enumerate(rows) if x.get('event')=='iohid-queue-stop']
    require(all(rows.index(previous_after)<i<rows.index(retired)<rows.index(final) and
                all(type(x[k]) is int for k in ('head','tail','drained')) and
                x['head']==x['tail']==previous_tail and x['drained']==0 for i,x in stop_rows),
            'queue stop outside drained terminal cleanup')
    require(cf['result']==0 and cf['completed']==cf['event_callbacks']==2 and cf['mapping_scan_attempted'] is False and
            cf['genuine_client_cleanup_calls_returned'] is True and ready['mapping_scan_attempted'] is False and
            final['client_exit']==final['registry_audit_refusals']==final['notification_timeouts']==0 and
            final['opened'] is True and final['queue_created'] is True and final['starts']==1 and final['retired'] is True and
            final['scratch_queue_ready'] is True and final['publish_supported'] is True and
            final['events_published']==final['notifications']==2 and final['head']==final['tail']==previous_tail and
            final['stops']==len(stop_rows) and 0<=final['stops']<=2,'client/provider terminal state differs')
    require(retired['reason'] in ('child-exited','client-connection-no-senders') and retired['generation']==1 and
            retired['opens']==retired['starts']==1 and retired['notifications']==2,'retirement counters differ')
    refusals=[x for x in rows if x.get('event')=='iohid-request-refused']
    require(not [x for x in refusals if x.get('id') not in (70001,70002,70003,70014)],
            'unexpected request refusal or service-registration attempt')
    require(final['refusals']==retired['refusals']==len(refusals),'refusal counters differ')
    ordered += [cf,final]
    require(rows.index(previous_after)<rows.index(retired)<rows.index(final),
            'retirement outside final cleanup lifetime')
    require(all(rows.index(a)<rows.index(b) for a,b in zip(ordered,ordered[1:])),'finite down/up handshake order differs')
    record['final']=final
    record['digitizer_codec_observations']={'two_genuine_digitizer_callbacks':True,'every_observed_field_equal':True,
        'fresh_nonce_equal':True,'full_child_audit_equal':True,'generation':1,'source_registration_count':0,
        'sender_id':0,'callback_sender_null':True,'UIKit_ready':False,'actual_input':False,
        'app_qualified':False,'ui_passed':False,'presentation_passed':False,'tap':False}
