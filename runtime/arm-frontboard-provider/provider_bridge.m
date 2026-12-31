#import "provider_bridge.h"
#import "host_scene.h"
#ifdef ARM_GENUINE_CA_FIRST_FRAME
#import "genuine_ca_output.h" /* reviewed module header; needs -I arm-genuine-ca */
#endif
#ifdef ARM_GENUINE_CA_LATE_FRAMES
#ifndef ARM_GENUINE_CA_FIRST_FRAME
#error "later hosted frames require the first hosted frame"
#endif
/* The reviewed genuine_ca_output.h supplies the actual later-frame API. */

#endif
#ifdef ARM_GENUINE_CA_FOLLOW_SCENE
#ifndef ARM_GENUINE_CA_LATE_FRAMES
#error "follow-scene sampling requires the later hosted frames build"
#endif
/* Actual reviewed module header supplies the current-scene selector. */
#endif
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
#ifndef ARM_GENUINE_CA_FOLLOW_SCENE
#error "the owned portrait compositor requires the follow-scene build"
#endif
/* Reviewed module selector renderOwnedPortraitSceneSnapshot: plus the C
 * snapshot authority (owned_scene_snapshot.h, through host_scene.h). */
#endif
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include "../arm-genuine-ca/cached_images.h"   /* a framework that an iOS build has only in its library cache */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <time.h>
#include "../arm-display/screen_geometry.h"
#include "pin_memo.h"   /* lab 4 L4-0070: positive-only memo of per-frame pin lookups */
#define dladdr cvMemoDladdr

@interface CVFrontBoardHostScene (SceneForeground)   /* host_scene.m: device home / device foreground */
- (void)followSceneForeground;
- (void)followPush;
- (void)followPrivacy;
- (void)followFace;
- (void)followLocation;
- (void)followActivity;
- (void)followMedia;
@end

@interface NSObject (CVProviderAPI)
+ (id)defaultContext;
+ (id)mainDisplay;
+ (id)displays;
- (id)displayConfiguration;
- (unsigned int)displayId;
- (id)name;
- (CGRect)bounds;
- (CGSize)pixelSize;
@end
@protocol CVProviderScale
- (CGFloat)scale;
@end
static const char *const imageClasses[CV_IMAGE_COUNT] = {
    "BSAuditToken", "BSServiceConnection", "FBSWorkspaceServiceSpecification",
    "CADisplay", "UISDisplayContext", "UIApplicationSceneSettings"
};
static NSString *const imageHashes[CV_IMAGE_COUNT] = {
    @"e4c4e2f5db9db66a2882114ae27fe0cb1dd330ff6eaaab03838a27160c1c35bc",
    @"2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260",
    @"a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152",
    @"674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51",
    @"a06f3f3e1d34bdfc48c962ff0142a08255b9367042ae9a331e84d19d19a7f24e",
    @"f5177ba651c3b539f77626b97f78473a6ea173a96349959b9e697ed322c03295"
};
static NSError *bridgeError(int code, NSString *why) {
    return [NSError errorWithDomain:@"org.ios-linux-lab.ProviderBridge" code:code
                          userInfo:@{NSLocalizedDescriptionKey:why}];
}
/* L4-0070: the full comparison below runs once per (class, selector, types, resolved IMP) */
static BOOL signatureUncached(id obj, SEL sel, const char *types);
static BOOL signature(id obj, SEL sel, const char *types) {
    IMP imp=NULL; if (cvSigMemoHit(obj,sel,types,&imp)) return YES;
    BOOL ok=signatureUncached(obj,sel,types); if (ok) cvSigMemoStore(obj,sel,types,imp); return ok;
}
static BOOL signatureUncached(id obj, SEL sel, const char *types) {
    if (!obj || ![obj respondsToSelector:sel]) return NO;
    NSMethodSignature *a=[obj methodSignatureForSelector:sel];
    NSMethodSignature *b=[NSMethodSignature signatureWithObjCTypes:types];
    if (!a || a.numberOfArguments!=b.numberOfArguments || strcmp(a.methodReturnType,b.methodReturnType)) return NO;
    for (NSUInteger i=0;i<a.numberOfArguments;i++)
        if (strcmp([a getArgumentTypeAtIndex:i],[b getArgumentTypeAtIndex:i])) return NO;
    return YES;
}
static int hashFile(NSString *path, NSString *expected) {
    const struct fl_cached_image *cached=fl_cached_path(path.fileSystemRepresentation);   /* no file: known by its UUID */
    if(cached)return fl_cached_is(cached,expected.UTF8String) ? 0 : EACCES;
    int fd=open(path.fileSystemRepresentation,O_RDONLY);
    if (fd<0) return errno;
    struct stat st;
    if (fstat(fd,&st) || !S_ISREG(st.st_mode)) { int e=errno ?: EINVAL;close(fd);return e; }
    CC_SHA256_CTX ctx; CC_SHA256_Init(&ctx);
    unsigned char bytes[65536],digest[32];ssize_t n;
    while ((n=read(fd,bytes,sizeof(bytes)))>0) CC_SHA256_Update(&ctx,bytes,(CC_LONG)n);
    int e=n<0 ? errno : 0;close(fd);if(e)return e;
    CC_SHA256_Final(digest,&ctx);
    NSMutableString *hex=[NSMutableString stringWithCapacity:64];
    for(unsigned i=0;i<sizeof(digest);i++)[hex appendFormat:@"%02x",digest[i]];
    return [hex isEqual:expected] ? 0 : EACCES;
}
static BOOL sameResource(const struct cv_provider_resource *a,const struct cv_provider_resource *b) {
    /* Field comparisons avoid padding/indeterminate-byte comparisons. */
    return a->framebuffer_fd==b->framebuffer_fd && a->framebuffer_address==b->framebuffer_address &&
        a->framebuffer_bytes==b->framebuffer_bytes && a->row_bytes==b->row_bytes &&
        a->width==b->width && a->height==b->height && a->scale==b->scale &&
        a->display_id==b->display_id && a->provider_pid==b->provider_pid &&
        a->generation==b->generation && a->registry==b->registry && a->bks==b->bks &&
        a->ca==b->ca && a->workspace==b->workspace && a->mode_address==b->mode_address &&
        a->mode_allocation_bytes==b->mode_allocation_bytes &&
        !memcmp(a->display_uuid,b->display_uuid,sizeof(a->display_uuid)) &&
        a->genuine_ca_server==b->genuine_ca_server &&
        !strncmp(a->genuine_display_name,b->genuine_display_name,sizeof(a->genuine_display_name));
}

/* Same shape as CVGCAWithLease (arm-genuine-ca/genuine_ca_output.h). */
typedef int (^CVBridgeWithLease)(const struct cv_provider_resource *expected,
    audit_token_t child, int (^copy)(const struct cv_provider_resource *live));
#ifdef ARM_GENUINE_CA_FIRST_FRAME
_Static_assert(__builtin_types_compatible_p(CVBridgeWithLease, CVGCAWithLease), "owner lease gate must be CVGCAWithLease");
#endif
/* C owner calls this exactly once under its lease lock; it only invokes the
 * renderer's copy block (memcpy/compare inside it, no Apple call). */
static int bridgeLeaseCopy(void *context, const struct cv_provider_resource *live) {
    int (^copy)(const struct cv_provider_resource *)=(__bridge int (^)(const struct cv_provider_resource *))context;
    return copy(live);
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* Owned copy gate. The C owner calls bridgeOwnedLeaseCopy EXACTLY once under its
 * framebuffer/child/resource lease lock; it nests the C-only snapshot mutex for
 * a full snapshot/geometry/epoch comparison and the one synchronous renderer
 * copy. No Apple/private call, allocation or other lock occurs in here. */
struct CVOwnedGateContext {
    CVOwnedSceneAuthority *authority;
    CVOwnedSceneSnapshot expected;   /* independent captured value */
    void *copy;                      /* borrowed renderer copy block */
    const struct cv_provider_resource *live;
    unsigned snapshot_copy_calls;
};
static int bridgeOwnedSnapshotCopy(void *context) {
    struct CVOwnedGateContext *gate=context;
    int (^copy)(const struct cv_provider_resource *)=(__bridge int (^)(const struct cv_provider_resource *))gate->copy;
    gate->snapshot_copy_calls++;
    return copy(gate->live);
}
static int bridgeOwnedLeaseCopy(void *context, const struct cv_provider_resource *live) {
    struct CVOwnedGateContext *gate=context;
    gate->live=live;
    return cv_owned_scene_with_snapshot(gate->authority,&gate->expected,bridgeOwnedSnapshotCopy,gate);
}
static NSError *ownedDisposition(int code, NSString *why, BOOL retryable) {
    return [NSError errorWithDomain:@"org.ios-linux-lab.ProviderBridge" code:code userInfo:@{NSLocalizedDescriptionKey:why,
        @"owned_portrait_snapshot_retryable":@(retryable),@"owned_portrait_snapshot_lane_retired":@(!retryable)}];
}
/* Complete typed evidence: full RID64 as decimal strings, BOOL as JSON booleans,
 * every ordinal, explicit transforms. Never a render input. */
static NSDictionary *ownedSnapshotJSON(const CVOwnedSceneSnapshot *s) {
    NSArray *(^affine)(CVGCASceneAffine)=^NSArray *(CVGCASceneAffine t){return @[@(t.a),@(t.b),@(t.c),@(t.d),@(t.tx),@(t.ty)];};
    NSArray *(^rect)(CVGCASceneRect)=^NSArray *(CVGCASceneRect r){return @[@(r.x),@(r.y),@(r.width),@(r.height)];};
    NSMutableArray *layers=[NSMutableArray arrayWithCapacity:s->count];
    for (size_t i=0;i<s->count && i<CVGCAOwnedPortraitMaxLayers;i++) {
        const CVGCAOwnedPortraitLayer *l=&s->layers[i];
        [layers addObject:@{@"ordinal":@(l->ordinal),@"context_id":@(l->context_id),
            @"render_id_decimal":[NSString stringWithFormat:@"%llu",(unsigned long long)l->render_id],
            @"level":isfinite(l->level) ? @(l->level) : @"non-finite",@"type_raw":@(l->type_raw),@"alignment_raw":@(l->alignment_raw),
            @"is_ca_context":@((BOOL)(l->is_ca_context==1)),@"is_keyboard":@((BOOL)(l->is_keyboard==1)),
            @"flags":@(l->flags),@"transform":affine(l->transform)}];
    }
    const CVGCAOwnedPortraitGeometry *g=&s->geometry;
    return @{@"epoch_decimal":[NSString stringWithFormat:@"%llu",(unsigned long long)s->epoch],@"count":@(s->count),
        @"geometry":@{@"policy":@(g->policy),@"flags":@(g->flags),
            @"settings_epoch_decimal":[NSString stringWithFormat:@"%llu",(unsigned long long)g->settings_epoch],
            @"scene_frame":rect(g->scene_frame),@"scene_bounds":rect(g->scene_bounds),
            @"interface_orientation":@(g->interface_orientation),@"scale":@(g->scale),@"scene_to_display":affine(g->scene_to_display)},
        @"layers":layers};
}
#endif
static uint64_t bridgeNowNS(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    return (uint64_t)ts.tv_sec*1000000000ull+(uint64_t)ts.tv_nsec;
}
/* The reviewed genuine first-frame API (arm-genuine-ca module; not duplicated
 * here). Called outside every bridge/host/owner lock; the owner lock is taken
 * only inside withLease for the synchronous C copy. Without the opt-in build
 * the entry refuses, so no render can be reached. */
static NSDictionary *bridgePresentFirstFrame(id genuineOwner, const CVSceneLayerRecord *records, NSUInteger count,
    const struct cv_provider_resource *expected, audit_token_t child, CVBridgeWithLease withLease,
    uint64_t deadlineNS, NSError **error) {
#ifdef ARM_GENUINE_CA_FIRST_FRAME
    if (![genuineOwner isKindOfClass:[CVGenuineCAOutput class]]) {
        if(error)*error=bridgeError(EPROTO,@"Retained owner is not the genuine CA output.");return nil;
    }
    return [(CVGenuineCAOutput *)genuineOwner renderFirstHostedSceneFrame:records count:count enabled:YES
        expected:expected child:child withLease:withLease deadlineNS:deadlineNS error:error];
#else
    (void)genuineOwner;(void)records;(void)count;(void)expected;(void)child;(void)withLease;(void)deadlineNS;
    if(error)*error=bridgeError(ENOTSUP,@"First-hosted-frame integration is not built in.");
    return nil;
#endif
}

/* Later diagnostic readback (module: only after the first copy, same
 * tuple/child/generation/root, requireChanged:YES, no module retries). */
static NSDictionary *bridgePresentLaterFrame(id genuineOwner, const CVSceneLayerRecord *records, NSUInteger count,
    const struct cv_provider_resource *expected, audit_token_t child, CVBridgeWithLease withLease,
    uint64_t deadlineNS, NSError **error) {
#ifdef ARM_GENUINE_CA_FOLLOW_SCENE
    /* Follow-scene: the latest actual single-layer tuple (a new genuine
     * CID/renderID is allowed; the module rebinds within the same lease). */
    if (![genuineOwner isKindOfClass:[CVGenuineCAOutput class]] ||
        ![genuineOwner respondsToSelector:@selector(renderCurrentSceneSnapshot:count:enabled:expected:child:withLease:deadlineNS:error:)]) {
        if(error)*error=bridgeError(EPROTO,@"Retained genuine owner lacks the reviewed current-scene API.");return nil;
    }
    return [(CVGenuineCAOutput *)genuineOwner renderCurrentSceneSnapshot:records count:count enabled:YES
        expected:expected child:child withLease:withLease deadlineNS:deadlineNS error:error];
#elif defined(ARM_GENUINE_CA_LATE_FRAMES)
    if (![genuineOwner isKindOfClass:[CVGenuineCAOutput class]] ||
        ![genuineOwner respondsToSelector:@selector(renderNextHostedSceneFrame:count:enabled:expected:child:withLease:deadlineNS:error:)]) {
        if(error)*error=bridgeError(EPROTO,@"Retained genuine owner lacks the reviewed later-frame API.");return nil;
    }
    return [(CVGenuineCAOutput *)genuineOwner renderNextHostedSceneFrame:records count:count enabled:YES
        expected:expected child:child withLease:withLease deadlineNS:deadlineNS error:error];
#else
    (void)genuineOwner;(void)records;(void)count;(void)expected;(void)child;(void)withLease;(void)deadlineNS;
    if(error)*error=bridgeError(ENOTSUP,@"Later-hosted-frame integration is not built in.");
    return nil;
#endif
}

@interface CVProviderLease : NSObject {
@public
    struct cv_provider_bridge_inputs inputs;
    struct cv_provider_resource resource;
    audit_token_t child;
    NSString *sceneIdentifier;
    int retainedFD;
    dev_t device;
    ino_t inode;
}
- (BOOL)validate:(audit_token_t)token display:(id)display error:(NSError **)error;
@end
@implementation CVProviderLease
- (instancetype)init {self=[super init];if(self)retainedFD=-1;return self;}
- (void)dealloc {if(retainedFD>=0)close(retainedFD);}
- (BOOL)validate:(audit_token_t)token display:(id)display error:(NSError **)error {
    struct cv_provider_resource now={0};audit_token_t independentlyRead={{0}};
    int e=inputs.read_resource(inputs.owner,&now);
    if (!e)e=(inputs.read_scene_child_audit ? inputs.read_scene_child_audit(inputs.owner,child.val[5],&independentlyRead) : inputs.read_owned_child_audit(inputs.owner,&independentlyRead));
    struct stat held={0},original={0};
    if (!e && (memcmp(&token,&child,sizeof(child)) || memcmp(&independentlyRead,&child,sizeof(child))))e=EACCES;
    if (!e && (!sameResource(&now,&resource) || fstat(retainedFD,&held) ||
               fstat(now.framebuffer_fd,&original) || held.st_dev!=device || held.st_ino!=inode ||
               original.st_dev!=device || original.st_ino!=inode ||
               (held.st_size!=(off_t)resource.framebuffer_bytes && !fl_picture_of_screen(held.st_size)) ||
               (original.st_size!=held.st_size && !fl_picture_of_screen(original.st_size))))e=ESTALE;   /* two screens: folded between the two looks */
    if (!e) {
        Class ca=NSClassFromString(@"CADisplay"),uis=NSClassFromString(@"UISDisplayContext");
        if (!signature(ca,@selector(mainDisplay),"@16@0:8") ||
            !signature(uis,@selector(defaultContext),"@16@0:8"))e=EPROTO;
        if (!e) {
            id main=[ca mainDisplay],context=[uis defaultContext];
            if (!signature(main,@selector(displayId),"I16@0:8") ||
                !signature(main,@selector(name),"@16@0:8") ||
                !signature(context,@selector(displayConfiguration),"@16@0:8") ||
                !signature(display,@selector(bounds),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8") ||
                !signature(display,@selector(pixelSize),"{CGSize=dd}16@0:8") ||
                !signature(display,@selector(scale),"d16@0:8"))e=EPROTO;
            /* Synthetic CA service: its enumeration names LCD. Genuine server: the name its own
             * registered virtual display reported at startup, compared, never relabeled. */
            NSString *expectedName=resource.genuine_ca_server ?
                [[NSString alloc] initWithBytes:resource.genuine_display_name
                    length:strnlen(resource.genuine_display_name,sizeof(resource.genuine_display_name))
                    encoding:NSUTF8StringEncoding] : @"LCD";
            if (!e && ([main displayId]!=resource.display_id || !expectedName.length || ![[main name] isEqual:expectedName] ||
                ![[context displayConfiguration] isEqual:display] ||
                /* lab 3 v126: apps see the 1x framebuffer's points at scale N (fl_screen_app_scale): 402N x 874N px */
                !fl_screen_app_scale() ||
                !CGSizeEqualToSize([display pixelSize],CGSizeMake(resource.width*fl_screen_app_scale(),resource.height*fl_screen_app_scale())) ||
                !CGRectEqualToRect([display bounds],CGRectMake(0,0,resource.width/resource.scale,resource.height/resource.scale)) ||
                [(id<CVProviderScale>)display scale]!=resource.scale*fl_screen_app_scale()))e=ENODEV;
        }
    }
    /* Re-read after synchronous CADisplay/UIS producer callouts. The C owner
     * cannot unmap/reuse its resources before process exit; expiry refuses. */
    struct cv_provider_resource after={0};audit_token_t afterChild={{0}};
    if (!e)e=inputs.read_resource(inputs.owner,&after);
    if (!e)e=(inputs.read_scene_child_audit ? inputs.read_scene_child_audit(inputs.owner,child.val[5],&afterChild) : inputs.read_owned_child_audit(inputs.owner,&afterChild));
    if (!e && (!sameResource(&after,&resource) || memcmp(&afterChild,&child,sizeof(child))))e=ESTALE;
    if(e && error)*error=bridgeError(e,@"Owned framebuffer/CA generation, admission or full child audit lifetime changed.");
    return e==0;
}
@end

@interface CVProviderBridge : NSObject {
@public
    struct cv_provider_bridge_inputs inputs;
    NSArray<NSString *> *paths;
    CVFrontBoardHostScene *scene;
    CVProviderLease *lease;
    id genuineOwner; /* retained genuine CA owner; nil unless the opt-in lease exists */
    BOOL loaded,loading,claimed,closed,secondary;
    NSString *launchExecutable;   /* lab 2 C184: a secondary scene's own app (nil = the process's launch orientation) */
    unsigned events;
}
- (void)record:(NSDictionary *)details;
- (int)load;
- (int)configure:(id)connection child:(audit_token_t)child;
- (void)close;
- (int)reopen;   /* lab 4 L4-0141 */
- (CVFrontBoardHostScene *)openURLTarget;   /* lab 2 C18 */
- (CVFrontBoardHostScene *)openURLTargetForChild:(const audit_token_t *)child;
@end
@implementation CVProviderBridge
- (void)record:(NSDictionary *)details {
    @synchronized(self){if(events++>=80)return;}
    NSMutableDictionary *r=[details mutableCopy];
    [r addEntriesFromDictionary:@{@"scope":@"owned-provider-frontboard-bridge",@"ui_passed":@NO,
        @"presentation_observed":@NO,@"actual_input":@NO}];
    NSData *json=[NSJSONSerialization dataWithJSONObject:r options:NSJSONWritingSortedKeys error:nil];
#ifdef ARM_GENUINE_CA_FOLLOW_SCENE
    const NSUInteger evidenceLimit=65536;
#else
    const NSUInteger evidenceLimit=8192;
#endif
    if(json && json.length<=evidenceLimit)inputs.record_json(inputs.owner,json.bytes,json.length);
#ifdef ARM_GENUINE_CA_FOLLOW_SCENE
    else if (json) {
        /* An explicit refusal replaces the WHOLE oversized row, never a prefix
         * of the genuine layer array. Metadata itself reserves envelope space. */
        NSData *failure=[NSJSONSerialization dataWithJSONObject:@{@"event":@"evidence-serialization-refused",
            @"source_event":details[@"event"] ?: [NSNull null],@"errno":@(ENOSPC),
            @"actual_bytes":@(json.length),@"limit":@(evidenceLimit)} options:0 error:nil];
        if(failure)inputs.record_json(inputs.owner,failure.bytes,failure.length);
    }
#endif
}
- (int)load {
    @synchronized(self){if(closed||loaded||loading)return EBUSY;loading=YES;}
    /* No listener/bridge monitor held during dlopen or producer calls. All
     * six source files were prehashed before even the UIS listener started. */
    struct cv_provider_resource resource={0};
    int e=inputs.read_resource(inputs.owner,&resource);
    for(unsigned i=0;!e && i<CV_IMAGE_COUNT;i++) {
        e=hashFile(paths[i],imageHashes[i]);if(e)break;
        void *handle=dlopen(paths[i].fileSystemRepresentation,RTLD_NOW|RTLD_LOCAL);
        if(!handle){e=ENOENT;break;} /* ObjC images deliberately remain loaded. */
        NSString *symbol=[@"OBJC_CLASS_$_" stringByAppendingString:@(imageClasses[i])];
        Class cls=(__bridge Class)dlsym(handle,symbol.UTF8String);Dl_info info={0};
        if(!cls || cls!=objc_getClass(imageClasses[i]) ||
            !dladdr((__bridge const void *)cls,&info) || !info.dli_fname){e=EPROTO;break;}
        NSString *mapped=@(info.dli_fname);
        const struct fl_cached_image *cached=fl_cached_image_at(info.dli_fbase);   /* no file: known by its UUID */
        if(!cached && access(mapped.fileSystemRepresentation,R_OK) && [mapped hasPrefix:@"/"])
            mapped=[@"/Volumes/SystemRoot" stringByAppendingString:mapped];
        e=cached ? (fl_cached_is(cached,imageHashes[i].UTF8String) ? 0 : EACCES) : hashFile(mapped,imageHashes[i]);
        if(!e)[self record:@{@"event":@"closure-image-authenticated",@"class":@(imageClasses[i]),
            @"mapped_path":mapped,cached ? @"library_cache_build" : @"sha256":cached ? @(cached->build) : imageHashes[i]}];
        /* display.c refuses a provider's self-lookup; do not relabel it as the
         * future app or continue after a detected self-initialization failure. */
        if(!e)e=inputs.read_resource(inputs.owner,&resource);
    }
    @synchronized(self){loading=NO;if(!e && !closed)loaded=YES;else if(!e)e=ECANCELED;}
    [self record:@{@"event":e?@"closure-load-refused":@"closure-load-complete",@"errno":@(e)}];
    if(!e)[self recordDisplayStateBeforeAdmission:&resource];
    return e;
}
/* Observation only, before any app admission: what CADisplay and the UIS default
 * context report under this provider's CA service. Nothing here gates or changes state. */
- (void)recordDisplayStateBeforeAdmission:(const struct cv_provider_resource *)r {
    NSMutableDictionary *row=[@{@"event":@"display-state-before-admission",
        @"genuine_ca_server":@(r->genuine_ca_server),@"resource_display_id":@(r->display_id),
        @"resource_genuine_display_name":@(r->genuine_display_name)} mutableCopy];
    @try {
        Class ca=NSClassFromString(@"CADisplay"),uis=NSClassFromString(@"UISDisplayContext");
        id (^describe)(id)=^id(id d){
            if(!d)return (id)[NSNull null];
            NSMutableDictionary *x=[@{@"class":NSStringFromClass([d class])} mutableCopy];
            if(signature(d,@selector(displayId),"I16@0:8"))x[@"display_id"]=@([d displayId]);
            if(signature(d,@selector(name),"@16@0:8"))x[@"name"]=[d name] ?: [NSNull null];
            if(signature(d,@selector(bounds),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8")){CGRect b=[d bounds];
                x[@"bounds"]=@[@(b.origin.x),@(b.origin.y),@(b.size.width),@(b.size.height)];}
            if(signature(d,@selector(pixelSize),"{CGSize=dd}16@0:8")){CGSize p=[d pixelSize];x[@"pixel_size"]=@[@(p.width),@(p.height)];}
            if(signature(d,@selector(scale),"d16@0:8"))x[@"scale"]=@([(id<CVProviderScale>)d scale]);
            return x;};
        if(signature(ca,@selector(displays),"@16@0:8")){NSMutableArray *all=[NSMutableArray array];
            for(id d in [ca displays]){if(all.count>=8)break;[all addObject:describe(d)];}row[@"ca_displays"]=all;}
        if(signature(ca,@selector(mainDisplay),"@16@0:8"))row[@"ca_main_display"]=describe([ca mainDisplay]);
        if(signature(uis,@selector(defaultContext),"@16@0:8")){id context=[uis defaultContext];
            if(signature(context,@selector(displayConfiguration),"@16@0:8"))row[@"uis_display_configuration"]=describe([context displayConfiguration]);}
    } @catch (NSException *exception) {row[@"exception"]=exception.name ?: @"?";}
    [self record:row];
}
- (int)configure:(id)connection child:(audit_token_t)child {
    @synchronized(self){if(closed||!loaded||claimed)return EBUSY;claimed=YES;}
    /* Failures consume this exclusive private launch; no second child,
     * connection or fabricated RBS/process identity is allowed. */
    CVProviderLease *candidate=[CVProviderLease new];candidate->inputs=inputs;candidate->child=child;
    int e=inputs.read_resource(inputs.owner,&candidate->resource);
    struct cv_provider_resource *r=&candidate->resource;
    if(!e && (r->provider_pid!=(uint32_t)getpid() || r->framebuffer_fd<0 || !r->framebuffer_address ||
        !r->generation || r->width!=FL_FRAMEBUFFER_W || r->height!=FL_FRAMEBUFFER_H || r->scale!=FL_SCREEN_SCALE || r->display_id!=1 ||
        r->row_bytes!=FL_FRAMEBUFFER_ROW_BYTES || r->framebuffer_bytes!=FL_FRAMEBUFFER_BYTES ||
        (r->genuine_ca_server ? (r->mode_address || r->mode_allocation_bytes || !r->genuine_display_name[0]) :
                                (!r->mode_address || r->mode_allocation_bytes<4096)) ||
        !MACH_PORT_VALID(r->workspace)))e=ENODEV;
    struct stat st={0};
    if(!e){candidate->retainedFD=dup(r->framebuffer_fd);if(candidate->retainedFD<0)e=errno;}
    if(!e && fstat(candidate->retainedFD,&st))e=errno;
    if(!e && (!S_ISREG(st.st_mode)||(st.st_size!=(off_t)r->framebuffer_bytes && !fl_picture_of_screen(st.st_size))))e=EINVAL;
    candidate->device=st.st_dev;candidate->inode=st.st_ino;
    /* This string identifies OUR scene record, never an Apple process. */
    /* lab 3 v75 (L3-0387): cv_provider_bridge_scene_identifier writes this same format for the initialization context's
     * defaultSceneToken; change both together. */
    if(!e)candidate->sceneIdentifier=[NSString stringWithFormat:@"org.ios-linux-lab.host.%u.%llu.legacy",
        r->provider_pid,(unsigned long long)r->generation];
    if(!e && secondary)candidate->sceneIdentifier=[candidate->sceneIdentifier stringByAppendingFormat:@".%u",child.val[5]];
    id display=nil;
    if(!e){
        Class uis=NSClassFromString(@"UISDisplayContext");
        if(!signature(uis,@selector(defaultContext),"@16@0:8"))e=EPROTO;
        else {id context=[uis defaultContext];
            if(!signature(context,@selector(displayConfiguration),"@16@0:8"))e=EPROTO;
            else display=[context displayConfiguration];}
    }
    NSError *error=nil;
    if(!e && ![candidate validate:child display:display error:&error])e=(int)(error.code ?: ENODEV);
    __weak CVProviderBridge *weakSelf=self;
    CVFrontBoardHostScene *target=nil;
    if(!e)target=[[CVFrontBoardHostScene alloc] initWithOwnedChildAuditToken:child displayConfiguration:display
        resourceLease:candidate resourceCheck:^BOOL(id value,audit_token_t token,id configuration,NSError **outError){
            if(![value isKindOfClass:[CVProviderLease class]]){
                if(outError)*outError=bridgeError(EINVAL,@"Wrong retained resource lease class.");return NO;}
            return [(CVProviderLease *)value validate:token display:configuration error:outError];
        } evidence:^(NSDictionary *record){[weakSelf record:record];} error:&error];
    if(!e && launchExecutable && ![target useLaunchOrientationOfExecutable:launchExecutable])
        {e=EPROTO;error=bridgeError(EPROTO,@"Scene launch orientation could not be set before bind.");}   /* lab 2 C184 */
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
    /* The NEW policy's dynamic getter/setter resolution and initial readback
     * need the same independent hard stop as its later captures. Existing
     * framework loading before this point keeps its original launch bound. */
    int policyWatchdog=-1;
    if(!e && inputs.with_lease){
        int we=inputs.arm_render_watchdog(inputs.owner,25,&policyWatchdog);
        if(we){e=we;error=bridgeError(we,@"Linux portrait-policy watchdog could not arm; no new settings calls.");}
    }
    @try {
        if(!e && inputs.with_lease && (!target || ![target enableOwnedPortraitPolicy:&error]))e=(int)(error.code ?: EPROTO);
#endif
    if(!e && (!target || ![target bindMinimalLegacySceneWithHostIdentifier:candidate->sceneIdentifier error:&error]))
        e=(int)(error.code ?: EPROTO);
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
    } @finally {if(policyWatchdog>=0)inputs.disarm_render_watchdog(inputs.owner,policyWatchdog);}
#endif
    /* Opt-in only: the C owner supplied its real lease and genuine CA owner. */
    if(!e && inputs.with_lease && (!r->genuine_ca_server || !genuineOwner ||
        ![target setFirstFrameConsumer:^BOOL(const CVSceneLayerRecord *records,NSUInteger count,audit_token_t token,NSError **outError){
            CVProviderBridge *owner=weakSelf;
            if(!owner){if(outError)*outError=bridgeError(ECANCELED,@"Provider bridge released.");return NO;}
            return [owner presentFirstFrame:records count:count child:token error:outError];
        } error:&error]))e=(int)(error.code ?: EPROTO);
#ifdef ARM_GENUINE_CA_LATE_FRAMES
    if(!e && inputs.with_lease &&
        ![target setLaterFrameConsumer:^BOOL(const CVSceneLayerRecord *records,NSUInteger count,audit_token_t token,NSError **outError){
            CVProviderBridge *owner=weakSelf;
            if(!owner){if(outError)*outError=bridgeError(ECANCELED,@"Provider bridge released.");return NO;}
            return [owner presentHostedFrame:YES records:records count:count child:token error:outError];
        } error:&error])e=(int)(error.code ?: EPROTO);
#endif
#ifdef ARM_GENUINE_CA_FOLLOW_SCENE
    if(!e && inputs.with_lease && ![target enableFollowScene:&error])e=(int)(error.code ?: EPROTO);
#endif
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
    if(!e && inputs.with_lease &&
        ![target setOwnedSnapshotConsumer:^BOOL(CVFrontBoardHostScene *host,NSUInteger sample,NSDictionary **row,NSError **outError){
            CVProviderBridge *owner=weakSelf;
            if(!owner){if(outError)*outError=bridgeError(ECANCELED,@"Provider bridge released.");return NO;}
            return [owner presentOwnedSnapshot:host sample:sample row:row error:outError];
        } error:&error])e=(int)(error.code ?: EPROTO);
#endif
    if(!e && ![target configureAcceptedConnection:connection error:&error])e=(int)(error.code ?: EPROTO);
    @synchronized(self){if(!e && closed)e=ECANCELED;if(!e){scene=target;lease=candidate;}}
    if(e)[target invalidate];
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
    else if(inputs.with_lease)[target followDeviceOrientation];   /* lab 2 C170: every scene (the UI-test target's is a secondary one) */
    if(!e && inputs.with_lease)[target followAppearance];   /* lab 2 t134 */
    if(!e && inputs.with_lease)[target followSceneForeground];   /* device home / device foreground */
    if(!e && inputs.with_lease)[target followPush];   /* device push */
    if(!e && inputs.with_lease)[target followPrivacy];   /* device privacy */
    if(!e && inputs.with_lease)[target followFace];   /* device face-id */
    if(!e && inputs.with_lease)[target followLocation];   /* device location */
    if(!e && inputs.with_lease)[target followActivity];   /* device open-url: universal links */
    if(!e && inputs.with_lease)[target followMedia];   /* device media add */
#endif
    [self record:@{@"event":e?@"host-lease-refused":@"host-lease-reserved",@"errno":@(e),
        @"reason":error.localizedDescription ?: [NSNull null],@"scene_identifier":candidate->sceneIdentifier ?: [NSNull null],
        @"provider_pid":@(r->provider_pid),@"generation":@(r->generation),@"display_id":@(r->display_id),
        @"framebuffer_fd":@(r->framebuffer_fd),@"retained_fd":@(candidate->retainedFD),
        @"framebuffer_address":[NSString stringWithFormat:@"%p",r->framebuffer_address],
        @"bytes":@(r->framebuffer_bytes),@"row_bytes":@(r->row_bytes),
        @"child_pid":@(child.val[5]),@"child_pidversion":@(child.val[7]),
        @"full_child_audit_revalidated":@(e==0),@"attachment_supported":@NO}];
    return e;
}
/* Called by the host scene, outside its monitor, for an authenticated applied
 * diff. Validates the retained child/scene lease before and after, freezes the
 * lease snapshot, and hands the renderer a gate into the C owner's real lease.
 * The deadline is fixed once (20 s, inside the renderer's 25 s limit). */
- (BOOL)presentFirstFrame:(const CVSceneLayerRecord *)records count:(NSUInteger)count
                    child:(audit_token_t)child error:(NSError **)error {
    return [self presentHostedFrame:NO records:records count:count child:child error:error];
}
/* Same owner/lease/watchdog path for the first frame and the later samples. */
- (BOOL)presentHostedFrame:(BOOL)later records:(const CVSceneLayerRecord *)records count:(NSUInteger)count
                     child:(audit_token_t)child error:(NSError **)error {
    if(inputs.may_present_child && !inputs.may_present_child(inputs.owner,child.val[5])){
        if(error)*error=bridgeError(EAGAIN,@"Background scene has no foreground display grant.");return NO;
    }
    NSString *kind=later ? @"later" : @"first", *Kind=later ? @"Later" : @"First";
    CVProviderLease *held; id owner;
    @synchronized(self){
        if(closed || !loaded){if(error)*error=bridgeError(ECANCELED,@"Bridge closed.");return NO;}
        held=lease; owner=genuineOwner;
    }
    if(!records || !count || !owner || !inputs.with_lease){if(error)*error=bridgeError(EINVAL,@"No records, genuine owner or owner lease.");return NO;}
    if(!held){if(error)*error=bridgeError(EAGAIN,@"No retained child/scene lease yet.");return NO;}
    if(memcmp(&held->child,&child,sizeof(child))){if(error)*error=bridgeError(EACCES,[NSString stringWithFormat:@"%@ frame requested for a different child.",Kind]);return NO;}
    int watchdog=-1;
    int watchdogError=inputs.arm_render_watchdog(inputs.owner,25,&watchdog);
    if(watchdogError){if(error)*error=bridgeError(watchdogError,[NSString stringWithFormat:@"Linux %@-frame hard watchdog could not arm; no render.",kind]);return NO;}
    @try {
    id display=nil; Class uis=NSClassFromString(@"UISDisplayContext");
    if(signature(uis,@selector(defaultContext),"@16@0:8")){id context=[uis defaultContext];
        if(signature(context,@selector(displayConfiguration),"@16@0:8"))display=[context displayConfiguration];}
    if(!display){if(error)*error=bridgeError(EPROTO,@"Genuine display configuration unavailable.");return NO;}
    if(![held validate:child display:display error:error])return NO;
    struct cv_provider_resource expected=held->resource;
    int (*withLease)(void *,const struct cv_provider_resource *,const audit_token_t *,
        int (*)(void *,const struct cv_provider_resource *),void *)=inputs.with_lease;
    void *leaseOwner=inputs.owner;
    __block unsigned gateCalls=0;
    CVBridgeWithLease gate=^int(const struct cv_provider_resource *live,audit_token_t token,
                                int (^copy)(const struct cv_provider_resource *)){
        if(gateCalls++)return EPROTO;
        if(!live || !copy || !sameResource(live,&expected))return ESTALE;
        if(memcmp(&token,&child,sizeof(token)))return EACCES;
        return withLease(leaseOwner,live,&token,bridgeLeaseCopy,(__bridge void *)copy);
    };
    uint64_t deadline=bridgeNowNS()+20000000000ull;
    NSError *frameError=nil;
    NSDictionary *frame=(later ? bridgePresentLaterFrame : bridgePresentFirstFrame)(owner,records,count,&expected,child,gate,deadline,&frameError);
    NSError *afterError=nil; BOOL after=[held validate:child display:display error:&afterError];
    @synchronized(self){if(closed || lease!=held)after=NO;}
    NSMutableDictionary *row=[@{@"event":later ? (frame && after ? @"later-frame-copied" : @"later-frame-refused") :
        (frame && after ? @"first-frame-copied" : @"first-frame-refused"),
        @"gate_calls":@(gateCalls),@"layer_count":@(count),@"generation":@(expected.generation),
        @"lease_valid_after":@(after),@"render_id_is_seed":@NO,@"context_ownership_proven":@NO,
        @"attachment_supported":@NO,@"kernel_hard_watchdog_seconds":@25} mutableCopy];
    if(frame)row[@"frame"]=[NSJSONSerialization isValidJSONObject:frame] ? frame : @{@"keys":frame.allKeys};
    if(!frame){row[@"errno"]=@(frameError.code ?: EPROTO);row[@"error"]=frameError.localizedDescription ?: [NSNull null];}
    else if(!after){row[@"errno"]=@(afterError.code ?: ESTALE);row[@"error"]=afterError.localizedDescription ?: [NSNull null];}
    [self record:row];
    if(!frame){if(error)*error=frameError ?: bridgeError(EPROTO,[NSString stringWithFormat:@"%@-frame API returned no result.",Kind]);return NO;}
    if(!after){if(error)*error=afterError ?: bridgeError(ESTALE,[NSString stringWithFormat:@"Lease changed during %@ frame; no frame credit.",kind]);return NO;}
    return YES;
    } @finally {inputs.disarm_render_watchdog(inputs.owner,watchdog);}
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* One owned clock. The caller (host clock on the SAME genuine BS queue) holds the
 * host strongly through this synchronous call. The 25 s kernel watchdog is armed
 * BEFORE every private geometry/kind/record extraction and stays armed through
 * render, gate and the after-capture; no lock is held across Apple calls. */
- (BOOL)presentOwnedSnapshot:(CVFrontBoardHostScene *)host sample:(NSUInteger)sample
                         row:(NSDictionary **)outRow error:(NSError **)error {
    *outRow=nil;
    CVProviderLease *held; id owner;
    @synchronized(self){
        if(closed || !loaded){if(error)*error=bridgeError(ECANCELED,@"Bridge closed.");return NO;}
        held=lease; owner=genuineOwner;
    }
    if(!host || !owner || !inputs.with_lease){if(error)*error=bridgeError(EINVAL,@"No host, genuine owner or owner lease.");return NO;}
    if(!held){if(error)*error=bridgeError(EAGAIN,@"No retained child/scene lease yet.");return NO;}
    if(held && inputs.may_present_child && !inputs.may_present_child(inputs.owner,held->child.val[5])){
        if(error)*error=ownedDisposition(EAGAIN,@"Background scene has no foreground display grant.",YES);return NO;
    }
    /* L4-0027: a paced tick with no damage does no capture, watchdog, render or record. lab 3 v175: nor while the lease the
     * last frame was validated against is still the live one; a moved generation (display.c re-published the framebuffer or
     * CA rights) renders at once instead of waiting for the rest beat (validate then refuses the stale lease, as before). */
    static uint64_t (*liveGeneration)(void); static dispatch_once_t liveGenerationOnce;
    dispatch_once(&liveGenerationOnce,^{liveGeneration=(uint64_t (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_frontboard_resource_generation");});
    BOOL sameLease=!liveGeneration || liveGeneration()==held->resource.generation;
    if([owner isKindOfClass:[CVGenuineCAOutput class]] && ![(CVGenuineCAOutput *)owner pacingWantsFrame] && ![host ownedChangePending] && sameLease){
        if(error){NSError *d=ownedDisposition(EAGAIN,@"Frame pacing: no damage since the last render.",YES);
            NSMutableDictionary *u=[d.userInfo mutableCopy];u[@"frostline_pacing_skip"]=@YES;
            *error=[NSError errorWithDomain:d.domain code:d.code userInfo:u];}
        return NO;
    }
    if(![owner isKindOfClass:[CVGenuineCAOutput class]] ||
        ![owner respondsToSelector:@selector(renderOwnedPortraitSceneSnapshot:count:geometry:snapshotEpoch:enabled:expected:child:withLease:deadlineNS:error:)]){
        if(error)*error=bridgeError(EPROTO,@"Retained genuine owner lacks the reviewed owned portrait API.");return NO;
    }
    /* L4-0034: bounded 1-in-8 stage samples, diagnostic only. */
    static unsigned timingFrames;
    BOOL timed=getenv("FROSTLINE_FRAME_TIMING") && timingFrames++<16384 && (timingFrames&7)==0;
    uint64_t begin=timed?bridgeNowNS():0,armed=0,capturedAt=0,rendered=0,validated=0;
    audit_token_t child=held->child;
    int watchdog=-1;
    int watchdogError=inputs.arm_render_watchdog(inputs.owner,25,&watchdog);
    if(watchdogError){if(error)*error=bridgeError(watchdogError,@"Linux owned-snapshot hard watchdog could not arm; no capture or render.");return NO;}
    @try {
    if(timed)armed=bridgeNowNS();
    NSMutableDictionary *row=[@{@"event":@"owned-portrait-snapshot",@"sample":@(sample),@"policy":@"owned_portrait_identity_v1",
        @"kernel_hard_watchdog_seconds":@25,@"watchdog_armed_before_capture":@YES,@"render_id_is_seed":@NO,
        @"context_ownership_proven":@NO,@"attachment_supported":@NO,@"same_target_after":@NO} mutableCopy];
    id display=nil; Class uis=NSClassFromString(@"UISDisplayContext");
    if(signature(uis,@selector(defaultContext),"@16@0:8")){id context=[uis defaultContext];
        if(signature(context,@selector(displayConfiguration),"@16@0:8"))display=[context displayConfiguration];}
    if(!display){if(error)*error=bridgeError(EPROTO,@"Genuine display configuration unavailable.");*outRow=row;[self record:row];return NO;}
    if(![held validate:child display:display error:error]){*outRow=row;[self record:row];return NO;}
    CVOwnedSceneSnapshot before; CVOwnedSceneAuthority *authority=NULL; NSUInteger actualCount=0; NSError *captureError=nil;
    int captured=[host captureOwnedSnapshot:&before after:NO authority:&authority layerCount:&actualCount error:&captureError];
    row[@"actual_layer_count"]=@(actualCount);
    if(!captured || captured==ENOTSUP || captured==ENODATA)row[@"snapshot"]=ownedSnapshotJSON(&before);
    row[@"snapshot_epoch"]=@(before.epoch);
    if(captured){
        BOOL retryable=captured==ENOTSUP || captured==ENODATA;
        row[@"errno"]=@(captured);row[@"error"]=captureError.localizedDescription ?: [NSNull null];row[@"renderer_called"]=@NO;
        *outRow=row;[self record:row];
        if(error)*error=ownedDisposition(captured,captureError.localizedDescription ?: @"Owned snapshot capture refused.",retryable);
        return NO;
    }
    if(timed)capturedAt=bridgeNowNS();
    struct cv_provider_resource expected=held->resource;
    int (*withLease)(void *,const struct cv_provider_resource *,const audit_token_t *,
        int (*)(void *,const struct cv_provider_resource *),void *)=inputs.with_lease;
    void *leaseOwner=inputs.owner;
    struct CVOwnedGateContext context={.authority=authority,.expected=before};
    struct CVOwnedGateContext *gateContext=&context;
    __block unsigned gateCalls=0;
    CVBridgeWithLease gate=^int(const struct cv_provider_resource *live,audit_token_t token,
                                int (^copy)(const struct cv_provider_resource *)){
        if(gateCalls++)return EPROTO;
        if(!live || !copy || !sameResource(live,&expected))return ESTALE;
        if(memcmp(&token,&child,sizeof(token)))return EACCES;
        gateContext->copy=(__bridge void *)copy;
        return withLease(leaseOwner,live,&token,bridgeOwnedLeaseCopy,gateContext);
    };
    uint64_t deadline=bridgeNowNS()+20000000000ull;
    NSError *frameError=nil;
    NSDictionary *frame=[(CVGenuineCAOutput *)owner renderOwnedPortraitSceneSnapshot:before.layers count:before.count
        geometry:&before.geometry snapshotEpoch:before.epoch enabled:YES expected:&expected child:child
        withLease:gate deadlineNS:deadline error:&frameError];
    if(timed)rendered=bridgeNowNS();
    /* After-capture under the SAME watchdog: complete snapshot, geometry, epoch. */
    CVOwnedSceneSnapshot afterSnapshot; CVOwnedSceneAuthority *afterAuthority=NULL; NSUInteger afterCount=0; NSError *afterCaptureError=nil;
    int recaptured=[host captureOwnedSnapshot:&afterSnapshot after:YES authority:&afterAuthority layerCount:&afterCount error:&afterCaptureError];
    BOOL sameSnapshot=!recaptured && afterAuthority==authority && cv_owned_scene_snapshots_equal(&before,&afterSnapshot);
    NSError *afterError=nil; BOOL leaseAfter=[held validate:child display:display error:&afterError];
    @synchronized(self){if(closed || lease!=held)leaseAfter=NO;}
    if(timed)validated=bridgeNowNS();
    [row addEntriesFromDictionary:@{@"renderer_called":@YES,@"gate_calls":@(gateCalls),
        @"snapshot_copy_calls":@(context.snapshot_copy_calls),@"generation":@(expected.generation),
        @"same_snapshot_after":@(sameSnapshot),@"after_capture_errno":@(recaptured),
        @"lease_valid_after":@(leaseAfter),@"same_target_after":@((BOOL)(sameSnapshot && leaseAfter))}];
    if(frame)row[@"frame"]=[NSJSONSerialization isValidJSONObject:frame] ? frame : @{@"keys":frame.allKeys};
    if(!frame){row[@"errno"]=@(frameError.code ?: EPROTO);row[@"error"]=frameError.localizedDescription ?: [NSNull null];
        row[@"module_retryable"]=frameError.userInfo[@"owned_portrait_snapshot_retryable"] ?: [NSNull null];
        row[@"module_lane_retired"]=frameError.userInfo[@"owned_portrait_snapshot_lane_retired"] ?: [NSNull null];}
    else if(!leaseAfter){row[@"errno"]=@(afterError.code ?: ESTALE);row[@"error"]=afterError.localizedDescription ?: [NSNull null];}
    row[@"event"]=frame && leaseAfter && sameSnapshot ? @"owned-portrait-frame-copied" : @"owned-portrait-frame-refused";
    *outRow=row;[self record:row];
    /* The module's own disposition travels unchanged; a missing one is fatal. */
    if(!frame){if(error)*error=frameError ?: ownedDisposition(EPROTO,@"Owned portrait API returned no result.",NO);return NO;}
    if(!leaseAfter){if(error)*error=ownedDisposition((int)(afterError.code ?: ESTALE),@"Lease changed during the owned copy; no credit.",NO);return NO;}
    return YES;
    } @finally {
        inputs.disarm_render_watchdog(inputs.owner,watchdog);
        if(timed)fprintf(stderr,"frostline-bridge-timing begin=%llu armed=%llu captured=%llu rendered=%llu validated=%llu end=%llu\n",
            (unsigned long long)begin,(unsigned long long)armed,(unsigned long long)capturedAt,
            (unsigned long long)rendered,(unsigned long long)validated,(unsigned long long)bridgeNowNS());
    }
}
#endif
- (int)copyHIDBinding:(audit_token_t)child generation:(uint64_t)generation
             endpoint:(id)endpoint binding:(NSDictionary **)out {
    *out=nil;CVFrontBoardHostScene *target;CVProviderLease *held;
    @synchronized(self){if(closed || !loaded)return ECANCELED;target=scene;held=lease;}
    if(!target || !held)return EAGAIN;
    if(memcmp(&held->child,&child,sizeof(child)))return EACCES;
    if(held->resource.generation!=generation)return ESTALE;
    NSError *error=nil;
    NSDictionary *binding=[target copyHIDBindingForChild:child workspaceEndpoint:endpoint error:&error];
    if(!binding)return (int)(error.code ?: EPROTO);
    @synchronized(self){if(closed || scene!=target || lease!=held)return ESTALE;}
    NSMutableDictionary *m=[binding mutableCopy];m[@"generation"]=@(generation);
    *out=[m copy];return 0;
}
- (CVFrontBoardHostScene *)openURLTarget {   /* lab 2 C18 */
    @synchronized(self){return (closed || !loaded)?nil:scene;}
}
- (CVFrontBoardHostScene *)openURLTargetForChild:(const audit_token_t *)child {
    @synchronized(self) {
        if (closed || !loaded || !lease || memcmp(&lease->child, child, sizeof(*child))) return nil;
        return scene;
    }
}
- (void)close {
    CVFrontBoardHostScene *target;
    @synchronized(self){if(closed)return;closed=YES;loaded=NO;target=scene;scene=nil;lease=nil;genuineOwner=nil;}
    [target invalidate];
}
/* lab 4 L4-0141 (app-only): the old child's scene is invalidated and its lease dropped; the next child's configure runs the full
 * resource and audit checks again against the provider's next resource generation (a new scene identifier). A bridge that was
 * closed (a refusal) stays closed: the generation ends instead. */
- (int)reopen {
    CVFrontBoardHostScene *target;
    @synchronized(self){if(closed || !loaded)return ECANCELED;target=scene;scene=nil;lease=nil;claimed=NO;events=0;}
    [target invalidate];
    [self record:@{@"event":@"host-lease-reopened",@"previous_scene":@(target!=nil)}];
    return 0;
}
@end

int cv_provider_bridge_create(const struct cv_provider_bridge_inputs *in,void **out) {
    if(!in||!out||!in->read_resource||!in->read_owned_child_audit||!in->record_json)return EINVAL;
    if(!in->with_lease!=!in->genuine_ca_owner)return EINVAL;
    if(in->with_lease && (!in->arm_render_watchdog || !in->disarm_render_watchdog))return EINVAL;
    if(!in->with_lease && (in->arm_render_watchdog || in->disarm_render_watchdog))return EINVAL;
#ifndef ARM_GENUINE_CA_FIRST_FRAME
    if(in->with_lease)return ENOTSUP;
#endif
    *out=NULL;
    @autoreleasepool {
        NSMutableArray<NSString *> *paths=[NSMutableArray array];
        for(unsigned i=0;i<CV_IMAGE_COUNT;i++){
            const char *p=in->image_paths[i];
            if(!p || p[0]!='/' || strnlen(p,4097)>4096)return EINVAL;
            NSString *path=[NSString stringWithUTF8String:p];if(!path)return EINVAL;
            int e=hashFile(path,imageHashes[i]);if(e)return e;[paths addObject:path];
        }
        CVProviderBridge *bridge=[CVProviderBridge new];bridge->inputs=*in;
        if(in->genuine_ca_owner){
            id owner=(__bridge id)in->genuine_ca_owner;Class gca=NSClassFromString(@"CVGenuineCAOutput");
            if(!gca || ![owner isKindOfClass:gca])return EPROTO;
            bridge->genuineOwner=owner;bridge->inputs.genuine_ca_owner=NULL; /* retained via ivar only */
        }
        memset(bridge->inputs.image_paths,0,sizeof(bridge->inputs.image_paths));
        bridge->paths=[paths copy];
        [bridge record:@{@"event":@"six-image-inputs-authenticated-before-listener-load"}];
        *out=(__bridge_retained void *)bridge;return 0;
    }
}
int cv_provider_bridge_load(void *opaque) {
    if(!opaque)return EINVAL;
    @autoreleasepool {CVProviderBridge *bridge=(__bridge CVProviderBridge *)opaque;
        @try{return [bridge load];}@catch(NSException *exception){
            [bridge record:@{@"event":@"closure-exception",@"name":exception.name}];[bridge close];return EPROTO;}}
}
int cv_provider_bridge_configure(void *opaque,void *connection,const audit_token_t *child) {
    if(!opaque||!connection||!child)return EINVAL;
    @autoreleasepool {CVProviderBridge *bridge=(__bridge CVProviderBridge *)opaque;
        @try{return [bridge configure:(__bridge id)connection child:*child];}@catch(NSException *exception){
            [bridge record:@{@"event":@"configure-exception",@"name":exception.name}];[bridge close];return EPROTO;}}
}
/* C123: a distinct scene/lease/authority per app, sharing only the provider-owned display and compositor. */
int cv_provider_bridge_configure_secondary(void *opaque,void *connection,const audit_token_t *child,const char *app_executable,void **out) {
    if(!opaque||!connection||!child||!out)return EINVAL;*out=NULL;
    @autoreleasepool {
        CVProviderBridge *primary=(__bridge CVProviderBridge *)opaque;
        struct cv_provider_bridge_inputs in=primary->inputs;
        if(!in.read_scene_child_audit||!in.may_present_child)return ENOTSUP;
        in.genuine_ca_owner=(__bridge void *)primary->genuineOwner;
        for(unsigned i=0;i<CV_IMAGE_COUNT;i++)in.image_paths[i]=primary->paths[i].fileSystemRepresentation;
        void *made=NULL;int e=cv_provider_bridge_create(&in,&made);
        if(!e){CVProviderBridge *bridge=(__bridge CVProviderBridge *)made;bridge->secondary=YES;
            if(app_executable)bridge->launchExecutable=[NSString stringWithUTF8String:app_executable];}   /* lab 2 C184 */
        if(!e)e=cv_provider_bridge_load(made);
        if(!e)e=cv_provider_bridge_configure(made,connection,child);
        if(e){if(made)cv_provider_bridge_release(made);return e;}
        *out=made;return 0;
    }
}
static int open_url(void *opaque, const audit_token_t *child, const char *url) {
    if(!opaque||!url||!*url||strnlen(url,8193)>8192)return EINVAL;
    @autoreleasepool {
        @try {
            CVProviderBridge *bridge=(__bridge CVProviderBridge *)opaque;
            NSURL *u=[NSURL URLWithString:[NSString stringWithUTF8String:url]];
            if(!u)return EINVAL;
            CVFrontBoardHostScene *target=child?[bridge openURLTargetForChild:child]:[bridge openURLTarget];
            if(!target)return EAGAIN;
            int e=[target deliverOpenURL:u];
            [bridge record:@{@"event":@"open-url-delivery",@"errno":@(e),@"scheme":u.scheme ?: [NSNull null]}];
            return e;
        } @catch(NSException *exception){(void)exception;return EPROTO;}
    }
}
int cv_provider_bridge_open_url(void *opaque, const char *url) {
    return open_url(opaque, NULL, url);
}
int cv_provider_bridge_open_job_url(void *opaque, const audit_token_t *child, const char *url) {
    return child ? open_url(opaque, child, url) : EINVAL;
}
int cv_provider_bridge_set_foreground(void *opaque,int foreground,const char *why) {   /* lab 2 C106: host Home */
    if(!opaque)return EINVAL;
    @autoreleasepool {
        @try {
            CVProviderBridge *bridge=(__bridge CVProviderBridge *)opaque;
            CVFrontBoardHostScene *target=[bridge openURLTarget];
            if(!target)return EAGAIN;
            return [target setSceneForeground:foreground!=0 why:[NSString stringWithUTF8String:why?why:"host"]];
        } @catch(NSException *exception){(void)exception;return EPROTO;}
    }
}
int cv_provider_bridge_set_deactivation(void *opaque,unsigned long long mask,int on,const char *why) {   /* lab 2 t120 */
    if(!opaque)return EINVAL;
    @autoreleasepool {
        @try {
            CVProviderBridge *bridge=(__bridge CVProviderBridge *)opaque;
            CVFrontBoardHostScene *target=[bridge openURLTarget];
            if(!target)return EAGAIN;
            return [target setDeactivationReasons:mask on:on!=0 why:[NSString stringWithUTF8String:why?why:"host"]];
        } @catch(NSException *exception){(void)exception;return EPROTO;}
    }
}
int cv_provider_bridge_starting(void *opaque) {
    if(!opaque)return 0;
    @autoreleasepool {
        @try { CVFrontBoardHostScene *target=[(__bridge CVProviderBridge *)opaque openURLTarget]; return !target || [target isStarting]; }
        @catch(NSException *exception){(void)exception;return 0;}
    }
}
void *cv_provider_bridge_copy_scene_settings(void *opaque) {
    if(!opaque)return NULL;
    @autoreleasepool {
        @try { return (__bridge_retained void *)[[(__bridge CVProviderBridge *)opaque openURLTarget] currentSceneSettings]; }
        @catch(NSException *exception){(void)exception;return NULL;}
    }
}
int cv_provider_bridge_send_actions(void *opaque,void *actions) {   /* lab 2 C51 */
    if(!opaque||!actions)return EINVAL;
    @autoreleasepool {
        @try {
            CVProviderBridge *bridge=(__bridge CVProviderBridge *)opaque;
            CVFrontBoardHostScene *target=[bridge openURLTarget];
            if(!target)return EAGAIN;
            return [target deliverActions:(__bridge NSSet *)actions];
        } @catch(NSException *exception){(void)exception;return EPROTO;}
    }
}
int cv_provider_bridge_copy_hid_binding(void *opaque,const audit_token_t *child,uint64_t generation,
                                        void *endpoint,void **out) {
    if(!out)return EINVAL;*out=NULL;if(!opaque || !child || !generation)return EINVAL;
    @autoreleasepool {
        @try {
            NSDictionary *binding=nil;
            int e=[(__bridge CVProviderBridge *)opaque copyHIDBinding:*child generation:generation
                endpoint:(__bridge id)endpoint binding:&binding];
            if(e)return e;if(!binding)return EPROTO;
            *out=(__bridge_retained void *)binding;return 0;
        } @catch(NSException *exception){(void)exception;return EPROTO;}
    }
}
int cv_provider_bridge_reopen(void *opaque) {   /* lab 4 L4-0141 */
    if(!opaque)return EINVAL;
    @autoreleasepool {@try{return [(__bridge CVProviderBridge *)opaque reopen];}@catch(NSException *exception){(void)exception;return EPROTO;}}
}
void cv_provider_bridge_close(void *opaque) {
    if(opaque){@autoreleasepool { [(__bridge CVProviderBridge *)opaque close]; }}
}
void cv_provider_bridge_release(void *opaque) {
    if(opaque){@autoreleasepool { CVProviderBridge *bridge=(__bridge_transfer CVProviderBridge *)opaque;[bridge close]; }}
}

/* lab 3 v75 (L3-0387): the legacy scene identifier the bridge assigns (candidate->sceneIdentifier above, same format), for the
 * initialization context's defaultSceneToken (display.c -> UIS listener). */
int cv_provider_bridge_scene_identifier(uint32_t provider_pid,uint64_t generation,char *buf,size_t size){
    if(!buf || !size)return EINVAL;
    int n=snprintf(buf,size,"org.ios-linux-lab.host.%u.%llu.legacy",provider_pid,(unsigned long long)generation);
    return n<0 || (size_t)n>=size ? ENOSPC : 0;
}
