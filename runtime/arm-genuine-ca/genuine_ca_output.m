#import "genuine_ca_output.h"
#include "genuine_ca_startup.h"
#import "ca_fixture_api.h"
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <errno.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <math.h>

@interface NSObject (CVGCAGetters)
- (CGRect)bounds;
- (CGSize)nativeSize;
- (uint32_t)displayId;
- (CALayer *)layer;
@end
@protocol CVGCAScale
- (CGFloat)scale;
@end
@interface CVGCANumericHost : CALayer
@property(nonatomic) uint32_t contextId;
@property(nonatomic, readonly) id hostingToken;
@end
static NSString *const QCPin=@"674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51";
/* Same typed named-display export as foreign_layer_fixture.m, pinned 23F77.
 * RenderLayer hardcodes defaultDisplay; the retained display is named LCD. */
typedef bool (*CVRenderDisplayLayer)(mach_port_t,CFStringRef,uint32_t,CALayer *,CFTypeRef,int,int,
    const CATransform3D *,double,uint32_t);
static atomic_bool claimed;
static BOOL fail(NSError **error,int code,NSString *why) {
    if(error)*error=[NSError errorWithDomain:@"org.ios-linux-lab.GenuineCAOutput"
        code:code userInfo:@{NSLocalizedDescriptionKey:why}];
    return NO;
}
static NSString *sha(NSData *data) {
    if(!data || data.length>UINT32_MAX)return nil;
    unsigned char digest[32];CC_SHA256(data.bytes,(CC_LONG)data.length,digest);
    NSMutableString *s=[NSMutableString stringWithCapacity:64];
    for(unsigned i=0;i<32;i++)[s appendFormat:@"%02x",digest[i]];return s;
}
static NSString *readableImage(const char *path) {
    if(!path)return nil;NSString *s=@(path);
    if(access(path,R_OK) && [s hasPrefix:@"/"])s=[@"/Volumes/SystemRoot" stringByAppendingString:s];return s;
}
static BOOL at(const void *function,const void *base,uintptr_t offset) {
    Dl_info i={0};return function && dladdr(function,&i) && i.dli_fbase==base &&
        (uintptr_t)function-(uintptr_t)base==offset;
}
static BOOL method(Class c,const char *sel,const char *types,BOOL cls,
                   const void *base,uintptr_t offset) {
    Method m=cls?class_getClassMethod(c,sel_registerName(sel)):class_getInstanceMethod(c,sel_registerName(sel));
    return m && !strcmp(method_getTypeEncoding(m),types) && at((const void *)method_getImplementation(m),base,offset);
}
static uint64_t nowNS(void) {
    struct timespec t;if(clock_gettime(CLOCK_MONOTONIC,&t))return UINT64_MAX;
    return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;
}
static BOOL same(const struct cv_provider_resource *a,const struct cv_provider_resource *b) {
    return a->framebuffer_fd==b->framebuffer_fd && a->framebuffer_address==b->framebuffer_address &&
        a->framebuffer_bytes==b->framebuffer_bytes && a->row_bytes==b->row_bytes &&
        a->width==b->width && a->height==b->height && a->scale==b->scale &&
        a->display_id==b->display_id && a->provider_pid==b->provider_pid &&
        a->generation==b->generation && a->registry==b->registry && a->bks==b->bks &&
        a->ca==b->ca && a->workspace==b->workspace && a->mode_address==b->mode_address &&
        a->mode_allocation_bytes==b->mode_allocation_bytes &&
        !memcmp(a->display_uuid,b->display_uuid,sizeof(a->display_uuid));
}
@implementation CVGenuineCAOutput {
    CVCAAPI _api; CVRenderDisplayLayer _renderDisplayLayer;
    void *_image; const void *_base;
    CVWindowServer *_server; CVVirtualDisplay *_display; CVCAContext *_context;
    CVRenderBuffer _buffer; mach_port_t _port;
    uint32_t _width,_height; NSDictionary *_geometry; NSData *_previous;
    CALayer *_root; BOOL _busy;
    BOOL _firstHostedAttempted,_firstHostedCalling,_firstHostedPending,_firstHostedReadbackPending;
    CVSceneLayerRecord _firstHostedRecord; CALayer *_firstHostedRoot;
    BOOL _nextHostedReady,_nextHostedCalling,_nextHostedReadbackPending;
    struct cv_provider_resource _hostedResource;
    BOOL _hostedFirstSucceeded,_currentMode,_currentCalling,_currentRetired,_currentReadbackPending;
    CVSceneLayerRecord _currentRecord; CALayer *_currentRoot,*_currentPendingRoot;
    uint64_t _generation; audit_token_t _child;
}
- (instancetype)initWithPinnedQuartzCore:(NSString *)path width:(uint32_t)w
                                 height:(uint32_t)h error:(NSError **)error {
    self=[super init];if(!self)return nil;
    if(!path.isAbsolutePath || !w || !h || w>4096 || h>4096 || getenv("CA_FORCE_LOCAL_SERVER")) {
        fail(error,EINVAL,@"Need bounded geometry and fresh provider without inherited local-server flag.");return nil;}
    if(![sha([NSData dataWithContentsOfFile:path]) isEqual:QCPin]) {
        fail(error,EACCES,@"QuartzCore file pin mismatch before initialization.");return nil;}
    bool expected=false;
    if(!atomic_compare_exchange_strong(&claimed,&expected,true)) {
        fail(error,EBUSY,@"One init attempt per fresh provider process.");return nil;}
    BOOL ok=NO;
    if(setenv("CA_FORCE_LOCAL_SERVER","1",1)) {fail(error,errno,@"Provider-only local selection failed.");return nil;}
    @try {ok=[self initializeImage:path width:w height:h error:error];}
    @finally {if(unsetenv("CA_FORCE_LOCAL_SERVER")) {
        ok=NO;fail(error,errno,@"Flag removal failed; terminate provider before child creation.");}}
    return ok?self:nil;
}
- (BOOL)initializeImage:(NSString *)path width:(uint32_t)w height:(uint32_t)h error:(NSError **)error {
    _width=w;_height=h;
    _image=dlopen(path.fileSystemRepresentation,RTLD_NOW|RTLD_LOCAL);
    if(!_image)return fail(error,ENOENT,@"Pinned QuartzCore dlopen failed.");
    Dl_info origin={0};void *anchor=dlsym(_image,"CARenderServerStart");
    if(!anchor || !dladdr(anchor,&origin) ||
        ![sha([NSData dataWithContentsOfFile:readableImage(origin.dli_fname)]) isEqual:QCPin])
        return fail(error,EACCES,@"Mapped QuartzCore origin/hash mismatch.");
    _base=origin.dli_fbase;
#define LOAD(field,symbol,offset) do { *(void **)(&_api.field)=dlsym(_image,symbol); \
    if(!at((const void *)_api.field,_base,offset))return fail(error,EPROTO,@symbol); } while(0)
    LOAD(start,"CARenderServerStart",0x1431e0);LOAD(isRunning,"CARenderServerIsRunning",0x1431cc);
    LOAD(serverPort,"CARenderServerGetServerPort",0x13db5c);LOAD(createBuffer,"CARenderServerCreateBuffer",0x13d850);
    LOAD(bufferType,"CARenderServerBufferGetTypeID",0x13da14);LOAD(width,"CARenderServerGetBufferWidth",0x13db18);
    LOAD(height,"CARenderServerGetBufferHeight",0x13db24);LOAD(rowBytes,"CARenderServerGetBufferRowBytes",0x13db30);
    LOAD(dataSize,"CARenderServerGetBufferDataSize",0x13db4c);LOAD(data,"CARenderServerGetBufferData",0x13db3c);
#undef LOAD
    _renderDisplayLayer=(CVRenderDisplayLayer)dlsym(_image,"CARenderServerRenderDisplayLayerWithTransformTimeOffsetAndFlags");
    if(!at((const void *)_renderDisplayLayer,_base,0x142590) || !at(&CATransform3DIdentity,_base,0x2d1060))
        return fail(error,EPROTO,@"Pinned named-display render ABI mismatch.");
#define M(c,s,t,k,o) if(!method(NSClassFromString(@c),s,t,k,_base,o))return fail(error,EPROTO,@c @" " @s)
    M("CAContext","remoteContextWithOptions:","@24@0:8@16",YES,0x2917b4);
    M("CAContext","contextId","I16@0:8",NO,0x28f2e8);
    M("CAContext","setLayer:","v24@0:8@16",NO,0x28fb18);
    M("CAContext","layer","@16@0:8",NO,0x28fb0c);
    M("CAContext","invalidate","v16@0:8",NO,0x28f250);
    M("CAWindowServer","serverWithOptions:","@24@0:8@16",YES,0x214ebc);
    M("CAWindowServer","serverIfRunning","@16@0:8",YES,0x214f14);
    M("CAWindowServer","addDisplay:","v24@0:8@16",NO,0x208e9c);
    M("CAWindowServer","displays","@16@0:8",NO,0x20988c);
    M("CAWindowServerVirtualDisplay","initWithOptions:","@24@0:8@16",NO,0x215304);
    M("CAWindowServerDisplay","setDisablesUpdates:","v20@0:8B16",NO,0x2104e8);
    M("CAWindowServerDisplay","bounds","{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8",NO,0x20ad8c);
    M("CAWindowServerDisplay","nativeSize","{CGSize=dd}16@0:8",NO,0x20ae64);
    M("CAWindowServerDisplay","scale","d16@0:8",NO,0x20aee4);
    M("CAWindowServerDisplay","name","@16@0:8",NO,0x20b248);
    M("CAWindowServerDisplay","displayId","I16@0:8",NO,0x20b284);
    M("CATransaction","synchronize","v16@0:8",YES,0x267480);
#undef M
    Class ws=NSClassFromString(@"CAWindowServer"),vd=NSClassFromString(@"CAWindowServerVirtualDisplay");
    if(_api.isRunning() || [(id)ws serverIfRunning])return fail(error,EBUSY,@"Existing CA owner refused.");
    if(!_api.start() || !_api.isRunning())return fail(error,EIO,@"Genuine receiver did not start.");
    _port=_api.serverPort(NULL);mach_port_type_t type=0;
    if(!MACH_PORT_VALID(_port) || mach_port_type(mach_task_self(),_port,&type) ||
        !(type&MACH_PORT_TYPE_SEND) || !(type&MACH_PORT_TYPE_RECEIVE))
        return fail(error,EPROTO,@"No genuine in-process receive/send endpoint.");
    _server=[(id)ws serverWithOptions:@{@"local":@YES}];
    if(!_server || _server.displays.count)return fail(error,EBUSY,@"Need empty genuine window server.");
    _display=[(CVVirtualDisplay *)[vd alloc] initWithOptions:@{@"kCAVirtualDisplayWidth":@(w),
        /* Pinned customer-build QuartzCore query_displays (0x17f00..0x1816c) makes only a display
         * named "LCD" main ("CAVirtualMainDisplay" only on internal builds); our display is created
         * with that name (app-h84-N-DNS-20261101T030823Z-a6c6a1: "defaultDisplay" left mainDisplay nil). */
        @"kCAVirtualDisplayHeight":@(h),@"kCAVirtualDisplayName":@"LCD"}];
    if(!_display)return fail(error,ENODEV,@"No genuine virtual display.");
    _display.disablesUpdates=YES;[_server addDisplay:_display];
    CGRect bounds=[(id)_display bounds];CGSize native=[(id)_display nativeSize];
    CGFloat scale=[(id<CVGCAScale>)_display scale];uint32_t did=[(id)_display displayId];
    if(![_server.displays containsObject:_display] || ![_display.name isEqual:@"LCD"] ||
        !CGRectEqualToRect(bounds,CGRectMake(0,0,w,h)) ||
        /* Genuine -[CAWindowServerDisplay nativeSize] (QC 0x20ae64) returns the record's native-mode size,
         * {0,0} for this virtual display with no native mode (genuine-ca-20261101T025625Z-629ffc); bounds
         * (0x20ad8c) is the authoritative geometry. Accept only exactly that zero size or the requested size. */
        !(CGSizeEqualToSize(native,CGSizeMake(w,h)) || CGSizeEqualToSize(native,CGSizeZero)) ||
        scale!=1 || !did)return fail(error,ENODEV,[NSString stringWithFormat:
            @"Actual display getter geometry/scale/id refused; no synthetic replacement. actual: contained=%d name=%@ "
            @"bounds={%g,%g,%g,%g} nativeSize={%g,%g} scale=%g displayId=%u requested=%ux%u",
            (int)[_server.displays containsObject:_display],_display.name,bounds.origin.x,bounds.origin.y,
            bounds.size.width,bounds.size.height,native.width,native.height,(double)scale,did,w,h]);
    _geometry=@{@"name":_display.name,@"display_id":@(did),@"width":@(w),@"height":@(h),
        @"native_size":@[@(native.width),@(native.height)],
        @"scale":@(scale),@"bounds":@[@(bounds.origin.x),@(bounds.origin.y),@(bounds.size.width),@(bounds.size.height)]};
    return YES;
}
- (BOOL)prepareOwnedOutput:(NSError **)error {
    if(_context && _buffer)return YES;
    _context=[(id)NSClassFromString(@"CAContext") remoteContextWithOptions:@{}];
    if(!_context || !_context.contextId)return fail(error,EIO,@"Host remote RegisterClient failed.");
    _buffer=_api.createBuffer(_width,_height);
    if(!_buffer || CFGetTypeID(_buffer)!=_api.bufferType() || ![self packed:error])
        return fail(error,EIO,@"Genuine buffer allocation/accessor validation failed.");
    return YES;
}
- (mach_port_t)borrowedServerPort {return _port;}
- (NSDictionary *)displaySnapshot {return [_geometry copy];}
- (NSData *)packed:(NSError **)error {
    size_t row=_api.rowBytes(_buffer),size=_api.dataSize(_buffer);
    const unsigned char *p=_api.data(_buffer);
    if(_api.width(_buffer)!=_width || _api.height(_buffer)!=_height || !p ||
        row<(size_t)_width*4 || row>SIZE_MAX/_height || size<row*_height || size>256*1024*1024) {
        fail(error,EOVERFLOW,@"Genuine buffer dimensions/stride/allocation bounds.");return nil;}
    NSMutableData *d=[NSMutableData dataWithLength:(size_t)_width*_height*4];
    for(size_t y=0;y<_height;y++)memcpy((unsigned char *)d.mutableBytes+y*_width*4,p+y*row,_width*4);
    return d;
}
- (NSArray<NSDictionary *> *)prepareNumericReferences:(const CVSceneLayerRecord *)records
                                                  count:(NSUInteger)count error:(NSError **)error {
    if(!records || !count || count>64) {fail(error,EINVAL,@"Need bounded actual ordered FBS records.");return nil;}
    Class host=NSClassFromString(@"CALayerHost"),token=NSClassFromString(@"CAHostingToken");
    if(!method(host,"init","@16@0:8",NO,_base,0x2496d4) ||
        !method(host,"setContextId:","v20@0:8I16",NO,_base,0x249eac) ||
        !method(host,"contextId","I16@0:8",NO,_base,0x249e30) ||
        !method(host,"hostingToken","@16@0:8",NO,_base,0x249f80) || !token) {
        fail(error,EPROTO,@"Pinned numeric CALayerHost ABI mismatch.");return nil;}
    NSMutableArray *out=[NSMutableArray arrayWithCapacity:count];
    for(NSUInteger i=0;i<count;i++) {
        CVSceneLayerRecord r=records[i];
        if(!r.context_id || !isfinite(r.level)) {fail(error,EINVAL,@"Invalid actual FBS record.");return nil;}
        CVGCANumericHost *node=(CVGCANumericHost *)[[host alloc] init];node.contextId=r.context_id;
        if(node.contextId!=r.context_id || ![node.hostingToken isKindOfClass:token]) {
            fail(error,EPROTO,@"Genuine numeric token construction failed.");return nil;}
        [out addObject:@{@"layer":node,@"context":@(r.context_id),@"render":@(r.render_id),
            @"level":@(r.level),@"ordinal":@(i),@"attached":@NO}];
    }
    return [out copy];
}
- (BOOL)attachSceneLayers:(id)settings error:(NSError **)error {
    (void)settings;return fail(error,ENOTSUP,
        @"Unmeasured FBS renderID/root binding, geometry and remote commit/seed fence; no attachment or completion ACK.");
}
- (BOOL)validateHostedViewport:(NSError **)error {
    CGRect bounds=[(id)_display bounds];CGFloat scale=[(id<CVGCAScale>)_display scale];
    if(!isfinite(bounds.origin.x) || !isfinite(bounds.origin.y) ||
        !isfinite(bounds.size.width) || !isfinite(bounds.size.height) || !isfinite(scale) ||
        !CGRectEqualToRect(bounds,CGRectMake(0,0,_width,_height)) || scale!=1 ||
        ![_display.name isEqual:_geometry[@"name"]] ||
        [(id)_display displayId]!=[_geometry[@"display_id"] unsignedIntValue]) {
        fail(error,ENOTSUP,@"Actual retained display must remain a finite origin-zero scale-one viewport.");return NO;}
    return YES;
}
- (CALayer *)newHostedRootForRecord:(CVSceneLayerRecord)record bounds:(CGRect)bounds
    scale:(CGFloat)scale error:(NSError **)error {
    NSArray<NSDictionary *> *references=[self prepareNumericReferences:&record count:1 error:error];
    if(!references)return nil;
    CALayer *host=references[0][@"layer"],*root=[CALayer layer];
    /* Transparent provider container: only the genuine foreign numeric host
     * supplies pixels. No provider contents/background/opaque fill. */
    [CATransaction begin];
    @try {
        [CATransaction setDisableActions:YES];
        root.frame=bounds;root.contentsScale=scale;
        host.frame=root.bounds;host.contentsScale=scale;
        [root addSublayer:host];
    } @finally {[CATransaction commit];}
    return root;
}
/* Private binding is reachable only with current mode's reserved lane, SAME
 * resource/child/generation already validated and existing own context/buffer.
 * Retain the candidate on an uncertain setter/getter failure; no rollback claim.
 * The caller retains the old root through the entire bind+render+copy call. */
- (BOOL)bindCurrentRoot:(CALayer *)root record:(CVSceneLayerRecord)record error:(NSError **)error {
    if(!_currentCalling || !_currentMode || !_busy || _currentRetired || !root ||
        !_context || !_buffer || _root!=_currentRoot || _context.layer!=_root)
        return fail(error,ESTALE,@"Current root binding lost its private reserved scope.");
    _currentPendingRoot=root;
    _context.layer=root;
    if(_context.layer!=root)return fail(error,EIO,@"Own context did not retain the requested genuine host root; retire.");
    _root=root;_currentRoot=root;_currentRecord=record;_currentPendingRoot=nil;
    return YES;
}
- (NSDictionary *)renderFirstHostedSceneFrame:(const CVSceneLayerRecord *)records
    count:(NSUInteger)count enabled:(BOOL)enabled
    expected:(const struct cv_provider_resource *)r child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease deadlineNS:(uint64_t)deadline error:(NSError **)error {
    if(!enabled){fail(error,ENOTSUP,@"First hosted scene frame is default-off; explicit trusted-scope opt-in required.");return nil;}
    if(!records || !count){fail(error,EINVAL,@"Need actual decoded scene records.");return nil;}
    if(count!=1){fail(error,ENOTSUP,@"Only one viewport layer is supported; no records are dropped or reordered.");return nil;}
    const CVSceneLayerRecord record=records[0];
    if(!record.context_id || !isfinite(record.level)) {
        fail(error,EINVAL,@"Need nonzero full32 contextID and finite level.");return nil;}
    if(record.level!=0){fail(error,ENOTSUP,@"Only level zero is supported; no level-to-zPosition mapping.");return nil;}
    struct cv_provider_resource frozen={0};if(r){frozen=*r;r=&frozen;}
    CALayer *root=nil;
    @synchronized(self) {
        if(_busy || _firstHostedCalling || _nextHostedCalling || _currentCalling || _currentMode || (_firstHostedAttempted && !_firstHostedPending) ||
            (!_firstHostedAttempted && (_root || _context || _buffer || _previous))) {
            fail(error,EBUSY,@"First hosted frame needs a serial unused or readback-pending output; no second visible copy.");return nil;}
        if(_firstHostedAttempted && (record.context_id!=_firstHostedRecord.context_id ||
            record.render_id!=_firstHostedRecord.render_id || record.level!=_firstHostedRecord.level)) {
            _firstHostedPending=NO;
            fail(error,ESTALE,@"Pending first frame cannot rebind context/root provenance.");return nil;}
        /* Reserve the lane before any Apple work. renderOwnedRoot refuses other
         * roots while this attempt prepares and after it finishes/fails. */
        _firstHostedAttempted=YES;_firstHostedCalling=YES;_firstHostedPending=NO;_firstHostedReadbackPending=NO;
        _firstHostedRecord=record;root=_firstHostedRoot;
    }
    @try {
        if(![self validateHostedViewport:error])return nil;
        CGRect bounds=[(id)_display bounds];CGFloat scale=[(id<CVGCAScale>)_display scale];
        if(!root) {
            root=[self newHostedRootForRecord:record bounds:bounds scale:scale error:error];
            if(!root)return nil;
            @synchronized(self) {_firstHostedRoot=root;}
        }
        NSDictionary *copy=[self renderOwnedRoot:root expected:r child:child withLease:withLease
            requireChanged:NO deadlineNS:deadline error:error];
        if(!copy) {
            @synchronized(self) {_firstHostedPending=_firstHostedReadbackPending;}
            return nil;
        }
        NSMutableDictionary *result=[copy mutableCopy];
        [result addEntriesFromDictionary:@{@"first_hosted_frame_copied":@YES,
            @"scene_layer":@{@"context":@(record.context_id),@"render":@(record.render_id),
                @"level":@(record.level),@"ordinal":@0},@"display":self.displaySnapshot,
            @"scope":@"trusted_private_provider_authenticated_child_scene_first_frame_only",
            @"producer_root_render_id_verified":@NO,@"foreign_commit_fence_established":@NO,
            @"server_pid_ownership_proved":@NO}];
        NSDictionary *finished=[result copy];
        @synchronized(self) {_hostedResource=*r;_nextHostedReady=YES;_hostedFirstSucceeded=YES;}
        return finished;
    } @finally {@synchronized(self) {_firstHostedCalling=NO;}}
}
- (NSDictionary *)renderNextHostedSceneFrame:(const CVSceneLayerRecord *)records
    count:(NSUInteger)count enabled:(BOOL)enabled
    expected:(const struct cv_provider_resource *)r child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease deadlineNS:(uint64_t)deadline error:(NSError **)error {
    if(!enabled){fail(error,ENOTSUP,@"Later hosted snapshot is default-off; explicit trusted-scope opt-in required.");return nil;}
    CALayer *root=nil;
    @synchronized(self) {
        if(_busy || _firstHostedCalling || _nextHostedCalling || _currentCalling || _currentMode || !_nextHostedReady) {
            fail(error,EBUSY,@"Need completed first hosted copy and a serial, unretired update lane.");return nil;}
        /* Reserve BEFORE validation/private calls. Only success or the existing
         * no-copy readback gate can rearm; exceptions/other failures retire. */
        _nextHostedCalling=YES;_nextHostedReady=NO;_nextHostedReadbackPending=NO;
        root=_firstHostedRoot;
    }
    @try {
        if(!records || !r || !withLease){fail(error,EINVAL,@"Missing actual record/resource/owner lease.");return nil;}
        if(count!=1){fail(error,ENOTSUP,@"Only the same single ordered viewport layer is supported.");return nil;}
        const CVSceneLayerRecord record=records[0];
        struct cv_provider_resource frozen=*r;r=&frozen;
        if(record.context_id!=_firstHostedRecord.context_id || record.render_id!=_firstHostedRecord.render_id ||
            !isfinite(record.level) || record.level!=0 || record.level!=_firstHostedRecord.level ||
            !same(r,&_hostedResource) || r->genuine_ca_server!=_hostedResource.genuine_ca_server ||
            memcmp(r->genuine_display_name,_hostedResource.genuine_display_name,sizeof(r->genuine_display_name)) ||
            memcmp(&_child,&child,sizeof(child)) || r->generation!=_generation ||
            !root || _root!=root || !_context || !_buffer || !_previous || _context.layer!=root) {
            fail(error,ESTALE,@"Later snapshot cannot change record/child/generation/resource/own root or context.");return nil;}
        if(![self validateHostedViewport:error])return nil;
        NSError *readbackError=nil;
        NSDictionary *copy=[self renderOwnedRoot:root expected:r child:child withLease:withLease
            requireChanged:YES deadlineNS:deadline error:&readbackError];
        if(!copy) {
            @synchronized(self) {_nextHostedReady=_nextHostedReadbackPending;}
            if(error)*error=readbackError;
            return nil;
        }
        NSMutableDictionary *result=[copy mutableCopy];
        [result addEntriesFromDictionary:@{@"next_hosted_frame_copied":@YES,
            @"scene_layer":@{@"context":@(record.context_id),@"render":@(record.render_id),
                @"level":@(record.level),@"ordinal":@0},@"display":self.displaySnapshot,
            @"scope":@"trusted_private_provider_authenticated_child_scene_finite_later_snapshot",
            @"producer_root_render_id_verified":@NO,@"foreign_commit_fence_established":@NO,
            @"server_pid_ownership_proved":@NO}];
        NSDictionary *finished=[result copy];
        @synchronized(self) {_nextHostedReady=YES;}
        return finished;
    } @finally {@synchronized(self) {_nextHostedCalling=NO;}}
}
- (NSDictionary *)renderCurrentSceneSnapshot:(const CVSceneLayerRecord *)records
    count:(NSUInteger)count enabled:(BOOL)enabled
    expected:(const struct cv_provider_resource *)r child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease deadlineNS:(uint64_t)deadline error:(NSError **)error {
    if(!enabled){fail(error,ENOTSUP,@"Current scene snapshots are default-off.");return nil;}
    @synchronized(self) {
        if(_busy || _firstHostedCalling || _nextHostedCalling || _currentCalling || !_hostedFirstSucceeded) {
            fail(error,EBUSY,@"Need completed first hosted copy and a serial current-scene lane.");return nil;}
        if(_currentRetired){fail(error,ESTALE,@"Current-scene lane is retired; no revival.");return nil;}
        _currentCalling=YES;_busy=YES;_currentReadbackPending=NO;
    }
    if(error)*error=nil;
    BOOL keep=NO;
    /* Both previous and candidate roots survive the full transition; on failure
     * the lane retires with its observed binding, without a rollback assertion. */
    __attribute__((objc_precise_lifetime)) CALayer *priorRoot=_root;
    @try {
        if(!r || !withLease){fail(error,EINVAL,@"Missing original resource or live owner lease.");return nil;}
        struct cv_provider_resource frozen=*r;r=&frozen;
        struct stat st={0};
        if(!same(r,&_hostedResource) || r->genuine_ca_server!=_hostedResource.genuine_ca_server ||
            memcmp(r->genuine_display_name,_hostedResource.genuine_display_name,sizeof(r->genuine_display_name)) ||
            memcmp(&_child,&child,sizeof(child)) || r->generation!=_generation ||
            fstat(r->framebuffer_fd,&st) || !S_ISREG(st.st_mode) || st.st_size!=(off_t)r->framebuffer_bytes) {
            fail(error,ESTALE,@"Current snapshot changed original full child/generation/resource/FD scope.");return nil;}
        uint64_t now=nowNS();
        if(now>=deadline || deadline-now>20000000000ull){fail(error,ETIMEDOUT,@"Need live current-snapshot deadline within 20 seconds.");return nil;}
        if(!priorRoot || priorRoot!=(_currentMode?_currentRoot:_firstHostedRoot) ||
            !_context || !_buffer || !_previous || _context.layer!=priorRoot) {
            fail(error,ESTALE,@"Original own context/buffer/root/baseline no longer bound.");return nil;}
        if(![self validateHostedViewport:NULL]) {
            fail(error,ESTALE,@"Actual owned display viewport changed; retire current mode.");return nil;}
        if(nowNS()>=deadline){fail(error,ETIMEDOUT,@"Deadline after current-scope validation; no render/copy.");return nil;}
        @synchronized(self) {
            if(!_currentMode){_currentMode=YES;_nextHostedReady=NO;_currentRoot=priorRoot;_currentRecord=_firstHostedRecord;}
        }
        /* Count is checked BEFORE records access: no filtering/sorting, including
         * NULL for the actual zero-layer snapshot. Shape failures are recoverable
         * only through a later finite owner clock with actual accepted settings. */
        if(!count){keep=YES;fail(error,ENODATA,@"Actual current scene has no layers; no render/copy.");return nil;}
        if(count!=1){keep=YES;fail(error,ENOTSUP,@"Current snapshot supports zero or one actual ordered layer; no composition.");return nil;}
        if(!records){fail(error,EINVAL,@"Missing actual current record.");return nil;}
        const CVSceneLayerRecord record=records[0];
        if(!record.context_id || !isfinite(record.level) || record.level!=0) {
            keep=YES;fail(error,ENOTSUP,@"Current snapshot needs one nonzero CID at finite level zero.");return nil;}
        CALayer *root=_currentRoot;
        BOOL replaced=record.context_id!=_currentRecord.context_id || record.render_id!=_currentRecord.render_id ||
            record.level!=_currentRecord.level;
        if(replaced) {
            CGRect bounds=[(id)_display bounds];CGFloat scale=[(id<CVGCAScale>)_display scale];
            root=[self newHostedRootForRecord:record bounds:bounds scale:scale error:error];
            if(!root || ![self bindCurrentRoot:root record:record error:error])return nil;
        }
        NSError *readbackError=nil;
        NSDictionary *copy=[self renderReservedRoot:root expected:r child:child withLease:withLease
            requireChanged:YES deadlineNS:deadline error:&readbackError];
        if(!copy){keep=_currentReadbackPending;if(error)*error=readbackError;return nil;}
        NSMutableDictionary *result=[copy mutableCopy];
        [result addEntriesFromDictionary:@{@"current_scene_snapshot_copied":@YES,@"host_root_replaced":@(replaced),
            @"scene_layer":@{@"context":@(record.context_id),@"render":@(record.render_id),@"level":@(record.level),@"ordinal":@0},
            @"display":self.displaySnapshot,@"scope":@"trusted_private_provider_authenticated_current_scene_finite_snapshot",
            @"producer_root_render_id_verified":@NO,@"foreign_commit_fence_established":@NO,
            @"server_pid_ownership_proved":@NO,@"numeric_host_namespace_only":@YES}];
        NSDictionary *finished=[result copy];keep=YES;return finished;
    } @catch(id exception) {(void)exception;keep=NO;@throw;}
    @finally {
        /* Keep the lane reserved through error annotation as well as copy. An
         * exception while reporting a recoverable result must still retire. */
        @try {
            if(error && *error) {
                NSError *cause=*error;
                NSMutableDictionary *info=[NSMutableDictionary dictionaryWithDictionary:cause.userInfo?:@{}];
                info[@"current_scene_snapshot_retryable"]=@(keep);
                info[@"current_scene_snapshot_lane_retired"]=@(!keep);
                *error=[NSError errorWithDomain:cause.domain code:cause.code userInfo:info];
            }
        } @catch(id exception) {(void)exception;keep=NO;@throw;}
        @finally {
            @synchronized(self) {if(!keep)_currentRetired=YES;_currentCalling=NO;_busy=NO;}
        }
    }
}
- (NSDictionary *)renderOwnedRoot:(CALayer *)root expected:(const struct cv_provider_resource *)r
    child:(audit_token_t)child withLease:(CVGCAWithLease)withLease requireChanged:(BOOL)requireChanged
    deadlineNS:(uint64_t)deadline error:(NSError **)error {
    if(!root || !r || !withLease || ![root isKindOfClass:CALayer.class]) {
        fail(error,EINVAL,@"Missing real provider tree/resource/lease gate.");return nil;}
    @synchronized(self){if(_busy || _currentCalling || _currentMode || (_firstHostedAttempted && root!=_firstHostedRoot)) {
        fail(error,EBUSY,@"Single serial render lane required; first hosted root is reserved.");return nil;}
        _busy=YES;_firstHostedReadbackPending=NO;_nextHostedReadbackPending=NO;}
    @try {return [self renderReservedRoot:root expected:r child:child withLease:withLease
        requireChanged:requireChanged deadlineNS:deadline error:error];}
    @finally {@synchronized(self){_busy=NO;}}
}
/* Shared mechanics, private: callers own the serial lane. Generic cross-child,
 * generation and root checks below are unchanged. Current mode explicitly binds
 * its root in bindCurrentRoot BEFORE entering this renderer, never via public
 * first/next/renderOwnedRoot. No second server/display/context/buffer. */
- (NSDictionary *)renderReservedRoot:(CALayer *)root expected:(const struct cv_provider_resource *)r
    child:(audit_token_t)child withLease:(CVGCAWithLease)withLease requireChanged:(BOOL)requireChanged
    deadlineNS:(uint64_t)deadline error:(NSError **)error {
    if(!_busy || (_currentMode && (!_currentCalling || _currentRetired || root!=_currentRoot))) {
        fail(error,EBUSY,@"Private renderer requires its bound reserved lane.");return nil;}
    struct cv_provider_resource frozen=*r;r=&frozen;
    NSDictionary *result=nil;
    struct stat st={0};
    if(r->provider_pid!=(uint32_t)getpid() || !r->generation || child.val[5]==0 ||
        r->ca!=_port || r->width!=_width || r->height!=_height || r->scale!=1 ||
        r->display_id!=[_geometry[@"display_id"] unsignedIntValue] ||
        r->row_bytes!=(size_t)_width*4 || r->framebuffer_bytes!=r->row_bytes*_height ||
        r->framebuffer_fd<0 || !r->framebuffer_address || r->framebuffer_address==MAP_FAILED ||
        fstat(r->framebuffer_fd,&st) || !S_ISREG(st.st_mode) || st.st_size!=(off_t)r->framebuffer_bytes) {
        fail(error,ESTALE,@"Owned RGBA lease identity/geometry/FD mismatch.");return nil;}
    if((_generation && (_generation!=r->generation || memcmp(&_child,&child,sizeof(child)))) ||
        (_root && _root!=root)) {fail(error,ESTALE,@"No cross-generation/child/tree baseline reuse.");return nil;}
    uint64_t now=nowNS();
    if(now>=deadline || deadline-now>25000000000ull){fail(error,ETIMEDOUT,@"Need live deadline within 25 seconds before flush.");return nil;}
    if(![self prepareOwnedOutput:error])return nil;
    /* Freeze scope even if the first readback is blank; later event-driven
     * first-frame attempts may not reuse this tree across child/generation. */
    _generation=r->generation;_child=child;_root=root;_context.layer=root;
    [CATransaction flush];
    Method sync=class_getClassMethod(CATransaction.class,sel_registerName("synchronize"));
    if(!method(CATransaction.class,"synchronize","v16@0:8",YES,_base,0x267480)) {
        fail(error,EPROTO,@"Synchronize origin changed.");return nil;}
    ((void (*)(id,SEL))method_getImplementation(sync))(CATransaction.class,sel_registerName("synchronize"));
    if(nowNS()>=deadline){fail(error,ETIMEDOUT,@"Deadline after synchronize; no render/copy.");return nil;}
    NSString *displayName=_display.name;
    if(![displayName isEqual:_geometry[@"name"]] || [(id)_context layer]!=root ||
        !_renderDisplayLayer(_port,(__bridge CFStringRef)displayName,_context.contextId,root,_buffer,
            0,0,&CATransform3DIdentity,0.0,0)) {
        fail(error,EIO,@"Genuine synchronous named-display render failed.");return nil;}
    if(nowNS()>=deadline){fail(error,ETIMEDOUT,@"Deadline after render; no copy.");return nil;}
    NSData *actual=[self packed:error];if(!actual)return nil;
    const unsigned char *p=actual.bytes;BOOL nonzero=NO;
    for(NSUInteger i=0;i<actual.length;i++)if(p[i]){nonzero=YES;break;}
    BOOL changed=_previous && ![actual isEqualToData:_previous];
    if(!nonzero || (_previous && !changed) || (requireChanged && !_previous)) {
        _firstHostedReadbackPending=_firstHostedAttempted && root==_firstHostedRoot && !_previous;
        _nextHostedReadbackPending=_nextHostedCalling && root==_firstHostedRoot && _previous!=nil;
        _currentReadbackPending=_currentCalling && _currentMode;
        fail(error,nonzero?EAGAIN:ENODATA,@"No changed actual nonblank readback; framebuffer untouched.");return nil;}
    __attribute__((objc_precise_lifetime)) NSMutableData *rgba=[NSMutableData dataWithLength:actual.length];
    unsigned char *q=rgba.mutableBytes;
    for(NSUInteger i=0;i<actual.length;i+=4){q[i]=p[i+2];q[i+1]=p[i+1];q[i+2]=p[i];q[i+3]=p[i+3];}
    /* Resolve NSData getters before the owner acquires its copy lock. */
    const void *rgbaBytes=rgba.bytes;const NSUInteger rgbaLength=rgba.length;
    __block unsigned calls=0;
    int e=withLease(r,child,^int(const struct cv_provider_resource *live){
        if(calls++)return EPROTO;
        if(!live || !same(live,r))return ESTALE;
        if(nowNS()>=deadline)return ETIMEDOUT;
        memcpy(live->framebuffer_address,rgbaBytes,rgbaLength);
        if(memcmp(live->framebuffer_address,rgbaBytes,rgbaLength))return EIO;
        return nowNS()>=deadline?ETIMEDOUT:0;
    });
    if(e || calls!=1){fail(error,e?:EPROTO,@"Owner lease gate/copy failed; stop this run, no frame credit.");return nil;}
    _previous=[actual copy];_generation=r->generation;_child=child;
    result=@{@"actual_bgra_sha256":sha(actual),@"owned_rgba_sha256":sha(rgba),@"bytes":@(actual.length),
        @"changed_from_prior_copy":@(changed),@"host_context":@(_context.contextId),
        @"generation":@(_generation),@"presentation_passed":@NO,@"foreign_attachment_supported":@NO};
    return result;
}
- (void)dealloc {
    /* Owner retires admission and finishes all render calls before release.
     * Genuine server/display and image stay process-owned. Never destroy port,
     * stop the receiver or dlclose an ObjC image. Task exit reclaims them. */
    if(_buffer)CFRelease(_buffer);
    if(MACH_PORT_VALID(_port))mach_port_deallocate(mach_task_self(),_port);
}
@end

/* C entry point for display.c. Returns only genuine server/display readiness.
 * The owner publishes the port AFTER this succeeds and before UIS/UIKit loads. */
int cv_gca_provider_startup(const char *path,uint32_t width,uint32_t height,
    void **retained_owner,struct cv_gca_startup_result *out) {
    if(!path || !retained_owner || !out || *retained_owner)return EINVAL;
    memset(out,0,sizeof(*out));
    @autoreleasepool {
        NSError *error=nil;
        CVGenuineCAOutput *backend=[[CVGenuineCAOutput alloc]
            initWithPinnedQuartzCore:@(path) width:width height:height error:&error];
        if(!backend)return (int)(error.code?:EPROTO);
        NSDictionary *g=backend.displaySnapshot;const char *name=[g[@"name"] UTF8String];
        if(!name || strlen(name)>=sizeof(out->name) || getenv("CA_FORCE_LOCAL_SERVER"))return EPROTO;
        out->server_port=backend.borrowedServerPort;
        out->display_id=[g[@"display_id"] unsignedIntValue];
        out->width=[g[@"width"] unsignedIntValue];out->height=[g[@"height"] unsignedIntValue];
        out->scale=[g[@"scale"] doubleValue];
        for(unsigned i=0;i<4;i++)out->bounds[i]=[g[@"bounds"][i] doubleValue];
        memcpy(out->name,name,strlen(name)+1);
        *retained_owner=(__bridge_retained void *)backend;
        return 0;
    }
}
