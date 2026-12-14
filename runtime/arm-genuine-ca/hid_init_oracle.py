"""Pure controlled-init transcript oracle. A refused init is an observation,
not a successful HID server/source. No Apple load or synthetic callbacks."""
import json
import struct
SCOPE=('registered','discovered','classified','actual_input','ui_passed','presentation_passed','tap')
CONTROL='dev.frostline.frostline.hid-init.CONTROL'

def _lookup_body(wire,routine):
    """Read the same finite inline lookup grammar as pinned bootstrap_wire.h.
    Unknown interfaces stay unsupported; this never decodes generic XPC/ports.
    Name bytes follow the emitter's byte-preserving JSON escaping (Latin-1).
    """
    if routine not in (207,804):return None
    body=wire[24:];offset=0
    def take(n):
        nonlocal offset
        if n<0 or n>len(body)-offset:raise ValueError('truncated lookup')
        value=body[offset:offset+n];offset+=n;return value
    def u32():return struct.unpack('<I',take(4))[0]
    def pad():
        while offset&3:
            if take(1)!=b'\0':raise ValueError('lookup padding')
    try:
        if (u32(),u32(),u32())!=(0x7870633f,5,0xf000):return None
        length=u32()
        if length!=len(body)-offset:return None
        expected={'handle','instance','flags','name','type','targetpid'} if routine==207 else {'handle','flags','name','type','lookup-handle'}
        if u32()!=len(expected):return None
        values={'instance':bytes(16),'targetpid':0,'lookup-handle':0};seen=set()
        tags={'handle':0x4000,'instance':0xa000,'flags':0x4000,'name':0x9000,'type':0x4000,'targetpid':0x3000,'lookup-handle':0x4000}
        for _ in expected:
            key=bytearray()
            for _ in range(16):
                char=take(1)
                if char==b'\0':break
                key.extend(char)
            else:raise ValueError('lookup key length')
            pad();key=key.decode('ascii')
            if key not in expected or key in seen or u32()!=tags[key]:return None
            seen.add(key)
            if key=='instance':value=take(16)
            elif key=='name':
                size=u32()
                if not 1<=size<=129:return None
                value=take(size)
                if value[-1:]!=b'\0' or b'\0' in value[:-1]:return None
                value=value[:-1].decode('latin1');pad()
            else:value=struct.unpack('<q' if key=='targetpid' else '<Q',take(8))[0]
            values[key]=value
        return values if seen==expected and offset==len(body) else None
    except (ValueError,struct.error):return None

def _received_framing(wire):
    bits,size,remote,local,voucher,message=struct.unpack_from('<6I',wire)
    if not (0<remote<0xffffffff and 0<local<0xffffffff and voucher==0 and bits&0xff==18):return False
    if not bits&0x80000000:return True
    # The only complex refusal accepted by the unchanged native receiver.
    if bits!=0x80001112 or size!=80 or message!=0x400002c8 or len(wire)!=80:return False
    if struct.unpack_from('<I',wire,24)[0]!=1:return False
    port,padding=struct.unpack_from('<II',wire,28)
    payload=bytes.fromhex('3f6370780500000000f000001800000001000000')+b'service-port\0\0\0\0'+bytes.fromhex('00d00000')
    return bool(port) and padding==0 and wire[36:40]==b'\0\0\x11\0' and wire[40:]==payload

def check_hid_init(rows,record,require,fixture_sha):
    def one(role,stage):
        xs=[x for x in rows if x.get('role')==role and x.get('stage')==stage]
        require(len(xs)==1,'expected one '+str((role,stage)));return xs[0]
    def probe(stage):
        xs=[x for x in rows if x.get('kind')=='owned-software-hid-init-discriminator' and x.get('stage')==stage]
        require(len(xs)==1,'expected probe '+stage);return xs[0]
    def order(xs):require(all(rows.index(a)<rows.index(b) for a,b in zip(xs,xs[1:])),'checkpoint order differs')
    for role in ('provider','client'):require(one(role,'init-identity')['fixture_sha256']==fixture_sha,'fixture identity differs')
    registry=one('provider','registry-created');launched=one('provider','client-exec');exe=one('client','exec')
    grant=one('provider','grant');matched=one('client','grant-matched');cf=one('client','final');pf=one('provider','final')
    require(registry['registry_port']>0 and registry['registered_services']==0 and registry['hid_responder_created'] is False,'namespace not empty/owned')
    audit=grant['audit_words'];require(type(audit) is list and len(audit)==8 and all(type(x) is int and 0<=x<2**32 for x in audit),'invalid full audit')
    require(audit==exe['audit_words']==matched['audit_words']==cf['audit_words']==pf['audit_words'] and
            audit[5]==exe['pid']==launched['child_pid'] and type(exe['bootstrap_port']) is int and exe['bootstrap_port']>0 and
            grant['generation']==matched['generation']==cf['generation']==pf['generation']==1,'child audit/generation/namespace differs')
    requests=[x for x in rows if x.get('stage')=='bootstrap-request'];returns=[x for x in rows if x.get('stage')=='bootstrap-return']
    require(1<=len(requests)<=128 and len(returns)==len(requests)==pf['requests']==pf['replies'],'request bound/count differs')
    for i,(req,ret) in enumerate(zip(requests,returns)):
        wire=bytes.fromhex(req['raw_message_hex']);trailer=bytes.fromhex(req['raw_trailer_hex'])
        require(req['index']==ret['index']==i and 32<=req['size']<=8192-52 and len(wire)==req['size'] and len(trailer)==52 and struct.unpack_from('<II',trailer)==(0,52) and
                struct.unpack_from('<I',wire,4)[0]==req['size'] and struct.unpack_from('<i',wire,20)[0]==req['message_id'] and
                req['routine']==req['message_id']&0xffff and req['message_id']&0xffff0000==0x40000000 and
                req['audit_words']==audit and list(struct.unpack_from('<8I',trailer,20))==audit and
                req['audit_admitted'] is True and req['framing_valid'] is True,'raw kernel request capture/admission differs')
        require(req['role']==ret['role']=='provider' and _received_framing(wire),'actual received reply-right framing differs')
        require(req['planned_error']==ret['error'] and ret['error'] in (45,124) and ret['reply_rc']==0 and ret['port_provided'] is False,'invented service/check-in success or failed reply')
        decoded=_lookup_body(wire,req['routine'])
        require(type(req['decoded']) is bool and req['decoded']==(decoded is not None),'raw lookup decode classification differs')
        if decoded is not None:
            require(req['name']==decoded['name'] and req['flags']==decoded['flags'],'raw lookup name/flags differ from record')
        else:require(req['name']=='<unsupported-interface>' and req['flags']==0 and ret['error']==45,'unsupported interface reply differs')
        order([req,ret])
    order([registry,*[x for pair in zip(requests,returns) for x in pair],pf])
    controls=[x for x in requests if x['decoded'] and x['name']==CONTROL]
    require(len(controls)==1 and controls[0]['routine']==207 and controls[0]['flags']==8,'one explicit CONTROL priming required')
    control=controls[0];actual=_lookup_body(bytes.fromhex(control['raw_message_hex']),207)
    require(actual=={'handle':0,'instance':bytes(16),'flags':8,'name':CONTROL,'type':7,'targetpid':0,'lookup-handle':0} and
            control['planned_error']==returns[control['index']]['error']==124,'raw CONTROL shape/refusal differs')
    # Client bootstrap API translates the unchanged wire124 to BOOTSTRAP_UNKNOWN_SERVICE1102.
    control_return=one('client','CONTROL-return');require(type(control_return['error']) is int and control_return['error']==1102 and control_return['port']==0,'CONTROL bootstrap error translation/right differs')
    order([registry,controls[0],returns[controls[0]['index']],grant,matched])
    require(rows.index(control_return)<rows.index(grant),'grant preceded completed CONTROL')
    all_probe=[x for x in rows if x.get('kind')=='owned-software-hid-init-discriminator']
    before=probe('lease-before-create');enter=probe('enter-genuine-create');returned=probe('return-genuine-create');after=probe('lease-after-create')
    result=cf['probe_result'];require(result==pf['probe_result']==pf['child_exit'] and result in (68,69,78),'unexpected probe/child result')
    if result==68:
        require(returned['created'] is False,'NULL outcome substituted')
        stages=['lease-before-create','enter-genuine-create','return-genuine-create','lease-after-create','stop-create-null-suberror-unexposed']
        outcome='create-null';nchecks=2
    else:
        require(returned['created'] is True,'Open without genuine Create object')
        op=probe('return-genuine-open');require(op['created'] is True and op['opened'] is (result==78),'Open Boolean outcome differs')
        stages=['lease-before-create','enter-genuine-create','return-genuine-create','lease-after-create','lease-before-open','enter-genuine-open','return-genuine-open','lease-after-open',
                'stop-open-false-suberror-unexposed' if result==69 else 'stop-init-only-no-source-claim']
        outcome='open-false' if result==69 else 'both-returned-init-only';nchecks=4
    require([x['stage'] for x in all_probe]==stages,'extra/repeated/missing factory stages')
    require(all_probe[-1]['code']==result,'first-refusal stop code differs')
    for x in all_probe:
        stage=x['stage'];created=result!=68 and stage not in ('lease-before-create','enter-genuine-create')
        opened=result==78 and stage in ('return-genuine-open','lease-after-open','stop-init-only-no-source-claim')
        require(type(x['code']) is int and x['code']==(result if stage==stages[-1] else 0) and
                x['created'] is created and x['opened'] is opened,'factory checkpoint code/object state differs')
        require(x['audit_words']==audit and x['generation']==1 and all(x[k] is False for k in SCOPE) and
                x['metadata_observed'] is False and x['service_id'] is None and x['source32'] is None and x['properties'] is None,'init/source/audit claims differ')
    for x in (cf,pf):require(all(x[k] is False for k in SCOPE),'terminal scope flags differ')
    leases=[x for x in rows if x.get('stage')=='lease']
    require(len(leases)==cf['lease_checks']==pf['lease_checks']==nchecks and pf['retired'] is True,'live lease count/retirement differs')
    for i,x in enumerate(leases):require(x['sequence']==i+1 and x['live'] is True and x['audit_words']==audit and x['generation']==1,'independent lease changed/stale')
    order([matched,leases[0],before,enter,returned,leases[1],after])
    if nchecks==4:order([after,leases[2],probe('lease-before-open'),probe('enter-genuine-open'),probe('return-genuine-open'),leases[3],probe('lease-after-open')])
    order([all_probe[-1],cf,pf])
    require(not [x for x in rows if x.get('stage')=='infrastructure-refusal'],'infrastructure refused')
    record['final']=pf
    record['genuine_hid_init_observations']={'observation_complete':True,'outcome':outcome,'init_success_claimed':False,
        'source_registration_count':0,'registered':False,'discovered':False,'classified':False,'actual_input':False,'ui_passed':False,'presentation_passed':False,'tap':False,
        'requests':requests,'request_returns':returns,'audit_words':audit,'generation':1,'probe_result':result}

def capture_partial_init(path,record):
    """Preserve completed JSON rows/last checkpoint after a hardstop or error.
    Never turns timeout, malformed output, or absent finals into a passing run."""
    rows=[];bad=0
    for line in path.read_text(errors='replace').splitlines():
        if line.startswith('{'):
            try:rows.append(json.loads(line))
            except (ValueError,TypeError):bad+=1
    checkpoints=[x for x in rows if x.get('kind')=='owned-software-hid-init-discriminator']
    requests=[x for x in rows if x.get('stage')=='bootstrap-request']
    returns=[x for x in rows if x.get('stage')=='bootstrap-return']
    last=requests[-1] if requests else None
    matching=[x for x in returns if last is not None and x.get('index')==last.get('index')]
    enters=[rows.index(x) for x in checkpoints if x.get('stage')=='enter-genuine-create']
    factory_requests=[x for x in requests if enters and rows.index(x)>enters[0]]
    record['genuine_hid_init_partial']={'observation_complete':False,'init_success_claimed':False,
        'last_checkpoint':checkpoints[-1] if checkpoints else None,'last_actual_request':requests[-1] if requests else None,
        'last_actual_request_return':matching[-1] if matching else None,'last_factory_request':factory_requests[-1] if factory_requests else None,'complete_JSON_rows':len(rows),'unparsed_JSON_lines':bad,
        'registered':False,'discovered':False,'classified':False,'actual_input':False,'ui_passed':False,'presentation_passed':False,'tap':False}
