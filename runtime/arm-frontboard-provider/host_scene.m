#import "host_scene.h"
#import "cv_client_settings_consumer.h"
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <stdatomic.h>
#include <pthread.h>
#include "../arm-iohid-transport/fl_dir_watch.h"   /* lab 3 v176: DisplayHost's /frames watch */
#include <fcntl.h>
#include <unistd.h>
#include <string.h>
#include <math.h>
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <time.h>
#include <sys/stat.h>   /* lab 2 C170 */
#include <notify.h>   /* device face-id */
#include <mach/mach.h>
/* device privacy: is a TCC service registered (the iOS SDK ships no <servers/bootstrap.h>) */
extern mach_port_t bootstrap_port;
extern kern_return_t bootstrap_look_up(mach_port_t, const char *, mach_port_t *);
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
#ifndef ARM_GENUINE_CA_FOLLOW_SCENE
#error "the owned portrait policy requires the follow-scene build"
#endif
#include <stdlib.h>
#define FL_SCREEN_DISPLAY 1   /* fl_display_of_screen */
#include "../arm-display/screen_geometry.h"
#import <objc/message.h>
#include "pin_memo.h"   /* lab 4 L4-0070: positive-only memo of per-frame pin lookups */
#include "../arm-genuine-ca/dh_image.h"   /* lab 2 t176: dh_code_same (pinned code bytes with a cached image) */
#include "../arm-genuine-ca/cached_images.h"   /* a framework that an iOS build has only in its library cache */
#include "../arm-genuine-ca/fold_motion.h"   /* which way a phone folds (FM_OPENS ...); the compositor shows it */
#define dladdr cvMemoDladdr
#endif

#include "../arm-display/kept_scene.h"   /* KEPT_SCENE, forgetKeptScene */
/* Declaration encodings and block schemas are retained in *-metadata.json.
 * +interface sets server=FBSWorkspaceServiceClientInterface (host methods),
 * client=FBSWorkspaceServiceServerInterface (app methods). BS chooses the
 * local side from the connection type: this is an ACCEPTED server connection.
 * Do NOT invert it: invertedInterface is for the library's peer-client path.
 * No direct-method IMP or raw address is invoked. */
@interface NSObject (CVPinnedHostAPI)
+ (id)interface;
+ (id)defaultContext;
+ (id)mainDisplay;
+ (id)specification;
+ (id)identityForIdentifier:(NSString *)identifier workspaceIdentifier:(NSString *)workspaceIdentifier;
+ (id)parametersForSpecification:(id)specification;
- (void)setSettings:(id)settings;
- (void)setDisplayConfiguration:(id)configuration;
- (void)setFrame:(CGRect)frame;
- (void)setForeground:(BOOL)foreground;
- (void)setOccluded:(BOOL)occluded;
+ (id)currentContext;
+ (id)queueWithName:(NSString *)name;
- (void)performAfter:(double)seconds withBlock:(void (^)(void))block;
- (id)remoteProcess;
- (id)auditToken;
- (audit_token_t)realToken;
- (id)remoteTarget;
- (void)configureConnection:(void (^)(id configuration))block;
- (void)setInterface:(id)interface;
- (void)setInterfaceTarget:(id)target;
- (void)setQueue:(id)queue;
- (void)setInvalidationHandler:(void (^)(id connection))block;
- (void)setInterruptionHandler:(void (^)(id connection))block;
- (void)setMessageHandler:(void (^)(id invalidatable, id message))block;
- (void)invalidate;
- (BOOL)isValid;
- (id)specification;
- (id)settings;
- (id)clientSettings;
- (id)displayConfiguration;
- (CGRect)frame;
- (CGRect)bounds;
- (CGSize)pixelSize;
- (CGFloat)scale;
- (BOOL)isForeground;
- (BOOL)isOccluded;
- (id)identifier;
- (id)internalWorkspaceIdentifier;
- (id)hardwareIdentifier;
- (id)stringRepresentation;
- (id)layers;
- (BOOL)isCAContextLayer;
- (BOOL)isKeyboardLayer;
+ (id)tokenWithHostEndpoint:(id)endpoint workspace:(id)workspace identifier:(id)identifier;
- (void)setDeactivationReasons:(unsigned long long)reasons;
- (unsigned long long)deactivationReasons;
+ (id)diffFromSettings:(id)from toSettings:(id)to;
@end
@protocol CVPinnedDisplayScale
- (CGFloat)scale;
@end

@protocol CVPinnedSceneReceiver
- (oneway void)createSceneWithIdentity:(id)identity parameters:(id)parameters
                    transitionContext:(nullable id)context
                           completion:(void (^)(NSError * _Nullable))completion;
@end
/* lab 3 v55 L3-0306: FBSWorkspaceServiceServerInterface sceneID:updateWithSettingsDiff:transitionContext:completion:
 * (checked in protocolsMatch), the launch activation update. */
@protocol CVPinnedSceneSettingsUpdater
- (oneway void)sceneID:(id)identity updateWithSettingsDiff:(id)diff transitionContext:(nullable id)context
            completion:(nullable void (^)(NSError * _Nullable))completion;
@end
/* lab 2 C18: FBSWorkspaceServiceServerInterface (checked in protocolsMatch) and the genuine open-URL scene actions. */
@protocol CVPinnedSceneActionSender
- (oneway void)sceneID:(id)identity sendActions:(NSSet *)actions toExtension:(nullable id)extension
            completion:(nullable void (^)(NSError * _Nullable))completion;
@end
@protocol CVPinnedOpenURLAction
- (id)initWithURL:(NSURL *)url openURLOptions:(nullable id)options workspaceOriginatingProcess:(nullable id)process responder:(nullable id)responder;
- (id)initWithURL:(NSURL *)url;
@end

/* Pinned FBSSceneLayer plain getters (FrontBoardServices a24a988d), typed so
 * no NSObject-wide selector collides with SDK declarations. */
@protocol CVPinnedSceneLayerMetadata
- (long long)type;
- (long long)alignment;
- (BOOL)isCAContextLayer;
- (BOOL)isKeyboardLayer;
- (unsigned int)contextID;
- (unsigned long long)renderID;
- (double)level;
@end

/* Typed inbound BS message seam. Every selector below is called only on a
 * receiver whose class resolves it to the pinned genuine IMP (CVAdapterPins). */
@protocol CVPinnedIncomingMessage
- (BOOL)expectsReply;
- (nullable id)createReply;
- (BOOL)send;
- (void)invalidate;
- (BOOL)containsValueForKey:(NSString *)key;
- (nullable id)decodeStringForKey:(NSString *)key;
- (nullable id)decodeObjectOfClass:(Class)cls forKey:(NSString *)key;
- (nullable id)decodeCollectionOfClass:(Class)cls containingClass:(Class)contained forKey:(NSString *)key;
- (nullable id)decodeDictionaryOfClass:(Class)cls forKey:(NSString *)key;
- (void)encodeObject:(nullable id)object forKey:(NSString *)key;
- (nullable id)_finishCoding;
@end
@protocol CVPinnedServiceInterface
- (nullable id)server;
@end
@protocol CVPinnedObjCProtocol
- (nullable id)methodForSelector:(SEL)selector;
@end
@protocol CVPinnedObjCMethod
- (nullable NSArray *)arguments;
@end
@protocol CVPinnedObjCValue
- (long long)argumentIndex;
- (char)type;
- (nullable Class)objectClass;
- (nullable NSArray *)objectContainedClasses;
- (BOOL)isObjectNonnull;
- (BOOL)isXPCObject;
- (BOOL)isBlock;
- (nullable NSArray *)blockArguments;
@end

_Static_assert(sizeof(audit_token_t)==32, "full eight-word kernel token");
/* Opt-in first-frame attempts: Off unless a consumer is installed. Only a later
 * VALID diff can re-attempt, and only after EAGAIN/ENODATA, within this bound. */
enum { CVFirstFrameOff, CVFirstFramePending, CVFirstFrameInFlight, CVFirstFrameCopied, CVFirstFrameEnded };
#ifdef ARM_GENUINE_CA_FIRST_FRAME_RETRY
/* lab 3 0182: an app whose first scene content arrives after its last startup settings diff (Kickstarter: 5 diffs, 4
 * blank readbacks) never got a first copy, so the later clock never started and the display stayed white. Pending
 * first frames are re-attempted from the host's own serial BS queue every 0.5 s with the SAME validated tuple. */
#define CV_FIRST_FRAME_MAX_ATTEMPTS 124
#define CV_FIRST_FRAME_RETRY_S 0.5
#else
/* lab 3 v49 L3-0277: without the 0.5 s retry only an accepted client-settings diff re-attempts a pending first frame.
 * Diffs that arrive before the app's first content (blank readback, ENODATA) used up the old bound of 4, and the later
 * diffs that arrive after the content were refused, so the display never got a first frame. MEASURED v49 (lab 3,
 * canon4.21.1): Ice Cubes, L3-0270 status-bar height, variant nol3v25 (the kit's prebuilt record launch): attempts 1-4
 * blank, state ended, then 6 later diffs refused after ui-ready, no first UI in 240 s (3/3). With a status-bar height UIKit
 * sends its status-bar client settings early (INFERRED), so more diffs land before the first commit. With 24: ready
 * 11.8 s. Still finite: at most one attempt per accepted diff. */
#define CV_FIRST_FRAME_MAX_ATTEMPTS 24
#endif
/* lab 3 v55 L3-0306: launch activation. SpringBoard creates a launching app's scene foreground with the systemAnimation
 * deactivation reason (UIApplicationSceneDeactivationReason 5) and clears it with a settings diff once the launch
 * animation has the app's first frame, so the app sees foreground-inactive, then active. This host does the same: the
 * reason is cleared CV_LAUNCH_ACTIVATE_AFTER_COMMIT_S after the client settings first carry a layer (the app's first
 * commit), or CV_LAUNCH_ACTIVATE_FALLBACK_S after the client finished creating the scene, whichever comes first.
 * FROSTLINE_SCENE_LAUNCH_ACTIVE=1 restores the old form (scene active from creation). canon4.25 r4: outside the
 * ARM_GENUINE_CA_FIRST_FRAME_RETRY block, which builds without that flag (the baseline lab route) do not define. */
#include "../arm-display/system_alert_turn.h"
/* whether a question of the system stands on the glass (arm-display/system_alert.m) */
static BOOL questionStands(void) {
    int (*stands)(void)=(int (*)(void))dlsym(RTLD_DEFAULT,"cv_system_alert_active");
    return stands && stands();
}
#define CV_LAUNCH_ACTIVATE_AFTER_COMMIT_S 0.05
#define CV_LAUNCH_ACTIVATE_FALLBACK_S 3.0
#define CV_FIRST_FRAME_MAX_LAYERS 64   /* lab 2 t139 census row 13: 64 (was 8), = CVGCAOwnedPortraitMaxLayers */
/* lab 2 t139 (census of fixed limits, 11-18, "Make them loud"): one line per refusal of a fixed bound, at the first hit and every
 * power of two after (n = total), and once with action=high-water at 75 % of the bound. Shared format across lanes. */
static void fl_limit_line(const char *name,long value,long limit,const char *action,unsigned n){
 struct timespec ts;clock_gettime(CLOCK_MONOTONIC,&ts);
 fprintf(stderr,"frostline-limit-hit name=%s lane=lab2 pid=%d proc=%s value=%ld limit=%ld real=unbounded action=%s n=%u t_us=%llu\n",
         name,(int)getpid(),getprogname(),value,limit,action,n,(unsigned long long)ts.tv_sec*1000000ull+(unsigned long long)ts.tv_nsec/1000ull);
}
static void fl_limit_hit(const char *name,long value,long limit,const char *action,unsigned *n){
 unsigned k=__atomic_add_fetch(n,1,__ATOMIC_RELAXED);if(!(k&(k-1)))fl_limit_line(name,value,limit,action,k);
}
static void fl_limit_level(const char *name,long value,long limit,int *hw){
 if(value*4>=limit*3&&!__atomic_exchange_n(hw,1,__ATOMIC_RELAXED))fl_limit_line(name,value,limit,"high-water",1);
}
static unsigned cv_layer_cap_hits; static int cv_layer_cap_hw;
/* Later diagnostic samples, seconds after the first successful copy. */
#ifdef ARM_GENUINE_CA_EARLY_CLOCKS
#ifndef ARM_GENUINE_CA_OWNED_PORTRAIT
#error early hosted-frame clocks require the owned portrait compositor
#endif
static const uint64_t CVLaterFrameOffsets[]={2,4,6,8,10,12,14,16,18,20,22,24,26,28,30,32,34,36,38,40,42,44,46,48,50,52,54,56,58,60,62,64,66,68,70,72,74,76,78,80,82,84,86,88,90,92,94,96,98,100,102,104,106,108,110,112,114,116,118,120,122,124,126,128,130,132,134,136,138,140,142,144,146,148,150,152,154,156,158,160,162,164,166,168,170,172,174,176,178,180,182,184,186,188,190,192,194,196,198,200,202,204,206,208,210,212,214,216,218,220,222,224,226,228,230,232,234,236,238,240,242,244,246,248,250,252,254,256,258,260,262,264,266,268,270,272,274,276,278,280,282,284,286,288,290,292,294,296,298,300,302,304,306,308,310,312,314,316,318,320,322,324,326,328,330,332,334,336,338,340,342,344,346,348,350,352,354,356,358,360,362,364,366,368,370,372,374,376,378,380,382,384,386,388,390,392,394,396,398,400,402,404,406,408,410,412,414,416,418,420,422,424,426,428,430,432,434,436,438,440,442,444,446,448,450,452,454,456,458,460,462,464,466,468,470,472,474,476,478,480,482,484,486,488,490,492,494,496,498,500,502,504,506,508,510,512,514,516,518,520,522,524,526,528,530,532,534,536,538,540,542,544,546,548,550,552,554,556,558,560,562,564,566,568,570,572,574,576,578,580,582,584,586,588,590};
#define CV_LATER_FRAME_OFFSETS_JSON @[@2,@4,@6,@8,@10,@12,@14,@16,@18,@20,@22,@24,@26,@28,@30,@32,@34,@36,@38,@40,@42,@44,@46,@48,@50,@52,@54,@56,@58,@60,@62,@64,@66,@68,@70,@72,@74,@76,@78,@80,@82,@84,@86,@88,@90,@92,@94,@96,@98,@100,@102,@104,@106,@108,@110,@112,@114,@116,@118,@120,@122,@124,@126,@128,@130,@132,@134,@136,@138,@140,@142,@144,@146,@148,@150,@152,@154,@156,@158,@160,@162,@164,@166,@168,@170,@172,@174,@176,@178,@180,@182,@184,@186,@188,@190,@192,@194,@196,@198,@200,@202,@204,@206,@208,@210,@212,@214,@216,@218,@220,@222,@224,@226,@228,@230,@232,@234,@236,@238,@240,@242,@244,@246,@248,@250,@252,@254,@256,@258,@260,@262,@264,@266,@268,@270,@272,@274,@276,@278,@280,@282,@284,@286,@288,@290,@292,@294,@296,@298,@300,@302,@304,@306,@308,@310,@312,@314,@316,@318,@320,@322,@324,@326,@328,@330,@332,@334,@336,@338,@340,@342,@344,@346,@348,@350,@352,@354,@356,@358,@360,@362,@364,@366,@368,@370,@372,@374,@376,@378,@380,@382,@384,@386,@388,@390,@392,@394,@396,@398,@400,@402,@404,@406,@408,@410,@412,@414,@416,@418,@420,@422,@424,@426,@428,@430,@432,@434,@436,@438,@440,@442,@444,@446,@448,@450,@452,@454,@456,@458,@460,@462,@464,@466,@468,@470,@472,@474,@476,@478,@480,@482,@484,@486,@488,@490,@492,@494,@496,@498,@500,@502,@504,@506,@508,@510,@512,@514,@516,@518,@520,@522,@524,@526,@528,@530,@532,@534,@536,@538,@540,@542,@544,@546,@548,@550,@552,@554,@556,@558,@560,@562,@564,@566,@568,@570,@572,@574,@576,@578,@580,@582,@584,@586,@588,@590]
#else
static const uint64_t CVLaterFrameOffsets[]={300,420,540};
#define CV_LATER_FRAME_OFFSETS_JSON @[@300,@420,@540]
#endif
#define CV_LATER_FRAME_SAMPLES (sizeof(CVLaterFrameOffsets)/sizeof(*CVLaterFrameOffsets))
/* Per-child request budget: back-pressure on hosted-frame sampling, never a permanent end. */
#ifndef CV_HOST_REQUEST_BURST
#define CV_HOST_REQUEST_BURST 128
#endif
#ifndef CV_HOST_REQUEST_REFILL_MS
#define CV_HOST_REQUEST_REFILL_MS 100
#endif
#ifndef CV_HOST_REQUEST_RESUME
#define CV_HOST_REQUEST_RESUME 16
#endif
static const double CV_HOST_THROTTLED_SAMPLE_S=0.1;
/* the paced clock: damage pacing was asked for and the genuine CA output has not refused it (genuine_ca_output.m cvPacingRefused, decided before the first frame) */
static BOOL CVFramePacingOn(void) {
    const char *v=getenv("FROSTLINE_FRAME_PACING");
    int (*refused)(void)=(int (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_refused");
    return v && !strcmp(v,"damage") && !(refused && refused());
}
#ifdef ARM_GENUINE_CA_EARLY_CLOCKS
/* F14 (lab 2): the early clock no longer ends with its table (first copy + 590 s). Sample i is due at the table's
 * first offset + i periods, unbounded in count; P07's chain schedules each from the previous one. */
static double CVLaterFramePeriodS(void) {
    static double period=0;
    if (period==0) {
        const char *v=getenv("FROSTLINE_HOSTED_FRAME_PERIOD_MS"); long ms=v ? strtol(v,NULL,10) : 2000;
        if (ms<33) ms=33; if (ms>10000) ms=10000;   /* lab 2 glass phase M (P103): 33 ms = 30 fps (variant period33); canon 50 */ period=(double)ms/1000.0;
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
        /* L4-0027: with damage pacing the period is the display refresh (run.py: 1e6/Hz us), floor 8 ms. Only the
         * owned-portrait sample path has the damage gate, so other sampling modes keep the canon period. */
        const char *us=CVFramePacingOn() ? getenv("FROSTLINE_HOSTED_FRAME_PERIOD_US") : NULL;
        if (us) { long u=strtol(us,NULL,10); if (u<8000) u=8000; if (u>10000000) u=10000000; period=(double)u/1e6; }
#endif
    }
    return period;
}
#define CV_LATER_SAMPLES_EXHAUSTED(n) NO
#define CV_LATER_OFFSET_S(i) ((double)CVLaterFrameOffsets[0]+(double)(i)*CVLaterFramePeriodS())
#else
#define CV_LATER_SAMPLES_EXHAUSTED(n) ((n)>=CV_LATER_FRAME_SAMPLES)
#define CV_LATER_OFFSET_S(i) ((double)CVLaterFrameOffsets[i])
#endif
#define CV_FOLLOW_SHAPE_RECORDS 8
/* Whole metadata arrays are admitted or explicitly refused, never truncated.
 * Leave 4 KiB for the clock/bridge envelopes within the 64 KiB follow record. */
#define CV_FOLLOW_METADATA_BYTES (60u * 1024u)
static uint64_t hostNowNS(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    return (uint64_t)ts.tv_sec*1000000000ull+(uint64_t)ts.tv_nsec;
}
static NSString *firstFrameStateName(int state) {
    switch (state) {
    case CVFirstFramePending: return @"pending";
    case CVFirstFrameInFlight: return @"in-flight";
    case CVFirstFrameCopied: return @"copied";
    case CVFirstFrameEnded: return @"ended";
    default: return @"off";
    }
}
static NSError *fail(NSInteger code, NSString *reason) {
    return [NSError errorWithDomain:@"org.ios-linux-lab.FrontBoardHostScene"
        code:code userInfo:@{NSLocalizedDescriptionKey:reason}];
}
/* Whole signature comparison includes argument count/ABI, not only return type.
 * Qualifiers do not change register layout. Private protocols are checked
 * byte-for-byte separately, including their oneway/byref qualifiers. */
static const char *unqualified(const char *type) {
    while (*type && strchr("rnNoORV", *type)) ++type;
    return type;
}
/* L4-0070: the full comparison below runs once per (class, selector, types, resolved IMP) */
static BOOL signatureUncached(id object, SEL selector, const char *types);
/* lab 3 v168: FROSTLINE_SCENE_SAFE_AREA="top,bottom[,landscape_bottom]" (run.py writes it from the device profile). Two fields
 * (older runners): the landscape bottom is 20 pt (iOS 26.5 Mac, every Face ID iPhone) when the portrait bottom is not 0. */
static BOOL CVParseSceneSafeArea(const char *sa, double *top, double *bottom, double *lbottom) {
    int n=sscanf(sa,"%lf,%lf,%lf",top,bottom,lbottom);
    if (n==2) *lbottom=*bottom>0?20:0;
    return (n==2 || n==3) && *top>=0 && *bottom>=0 && *lbottom>=0;
}
static BOOL signature(id object, SEL selector, const char *types);
/* lab 3 v168 (Device Sizes blocker 2): the landscape safeAreaInsets.bottom UIKit gives a window is the scene's
 * homeAffordanceOverlayAllowance, not the bottom of safeAreaInsetsLandscapeLeft/Right. MEASURED by disassembly of 23F77
 * UIKitCore: -[UIWindowScene _safeAreaInsetsForInterfaceOrientation:] (+0x14e342c), when the scene has no populated
 * _UISceneSafeAreaSettings resolver, takes -[UIWindowScene _displayInfoProvider] (the scene's UIApplicationSceneSettings once
 * they carry safe-area insets), rotates safeAreaInsetsPortrait to the orientation on a phone, and returns
 * bottom = max(rotated bottom, homeAffordanceOverlayAllowance); in landscape the rotated bottom is the portrait left (0).
 * Unset, the allowance is 0, so every landscape window read bottom 0 (Mac: 20). The value set is the profile's landscape
 * bottom (20), not the display edge info's allowance (21, which the screen's provider keeps): 21 here would give 21. */
static void CVApplyHomeAffordanceAllowance(id settings, double allowance, const char *tag) {
    SEL set=@selector(setHomeAffordanceOverlayAllowance:);
    if (!signature(settings,set,"v24@0:8d16")) {
        Method m=class_getInstanceMethod(object_getClass(settings),set);
        fprintf(stderr,"frostline-scene-safe-area allowance abi-differs encoding=%s\n",m?method_getTypeEncoding(m):"(none)");
        return;
    }
    ((void (*)(id,SEL,double))objc_msgSend)(settings,set,allowance);
    fprintf(stderr,"frostline-scene-safe-area home-affordance-allowance=%g (%s)\n",allowance,tag);
}
static int CVAddSceneExtension(id settings, NSString *name);   /* lab 3 v190 posture P3, below */
static NSString *const CVRegionExtension=@"_UISceneRegionExtension", *const CVHingeExtension=@"_UISceneHingeStateExtension";
static BOOL signature(id object, SEL selector, const char *types) {
    IMP imp=NULL; if (cvSigMemoHit(object,selector,types,&imp)) return YES;
    BOOL ok=signatureUncached(object,selector,types); if (ok) cvSigMemoStore(object,selector,types,imp); return ok;
}
/* ---------- a phone with two screens (screen_geometry.h FROSTLINE_SCREENS) ----------
 * A scene is handed one of them; `device posture` hands every scene the other one while the app runs. This host, as the scene host,
 * says in one settings update what a device's says when it is folded: the display in the other screen's mode, the scene's frame, the
 * safe area, the status bar's height, the corners and the regions. */
static _Atomic int cvScreenRow=-1;   /* which row the scenes are handed; -1: the screen the phone was started with */
/* The posture that was asked for last (screen NULL: none was), under the class's monitor: the runner's of the start, then `device posture`'s. */
static fl_posture *CVPostureNow(void) {
    static fl_posture now; static dispatch_once_t once;
    dispatch_once(&once,^{ if (!fl_posture_read(open(FL_POSTURE_FILE,FL_POSTURE_OPEN),&now)) memset(&now,0,sizeof now); });
    return &now;
}
static const fl_screen_row *CVScreenGranted(void) {
    const fl_screen_row *r=NULL; int n=fl_screens(&r), k=atomic_load(&cvScreenRow);
    if (!n) return NULL;
    return k>=0 && k<n ? &r[k] : fl_screen_of_size(FL_SCREEN_PT_W,FL_SCREEN_PT_H);   /* not folded yet: display.c lit the start's */
}
/* the screen a scene with these settings is on; NULL on a phone with one screen */
static const fl_screen_row *CVScreenOf(id settings) {
    if (!fl_screens(NULL) || ![settings respondsToSelector:@selector(frame)]) return NULL;
    CGRect f=((CGRect (*)(id,SEL))objc_msgSend)(settings,@selector(frame)); return fl_screen_of_size(f.size.width,f.size.height);
}
typedef struct { double top,left,bottom,right; } CVScreenInsets;
typedef struct { CGSize topLeft,bottomLeft,bottomRight,topRight; } CVScreenCorners;
static id CVResolverAlloc(NSString *name, SEL init, const char *types) {   /* nil: the runtime has no such class, or another initializer */
    Class c=NSClassFromString(name); Method m=c?class_getInstanceMethod(c,init):NULL;
    if (m && !strcmp(method_getTypeEncoding(m),types)) return [c alloc];
    fprintf(stderr,"frostline-scene-screen no %s %s (%s)\n",name.UTF8String,sel_getName(init),m?method_getTypeEncoding(m):"none"); return nil;
}
static id CVResolverOf(NSString *name, SEL init, id one, id two) {
    id made=one && two ? CVResolverAlloc(name,init,"@32@0:8@16@24") : nil;
    return made ? ((id (*)(id,SEL,id,id))objc_msgSend)(made,init,one,two) : nil;
}
/* the safe area (or, CORNERS, the corner the clock takes) on the screen S in each interface orientation, for a clock across or in a column */
static id CVFourTurns(const fl_screen_row *s, int across, int hidden, BOOL corners) {
    CVScreenInsets edge[5]={0}; CVScreenCorners corner[5]; memset(corner,0,sizeof corner);
    for (int o=1;o<=4;o++) {
        double at[4], safe[4]; fl_screen_clock(s,o,across,hidden,at,safe);
        edge[o]=(CVScreenInsets){safe[0],safe[1],safe[2],safe[3]};
        CGSize size=CGSizeMake(at[2],at[3]); BOOL left=at[0]==0, top=at[1]==0;
        *(top ? left ? &corner[o].topLeft : &corner[o].topRight : left ? &corner[o].bottomLeft : &corner[o].bottomRight)=size;
    }
    /* "portait" is the class's own spelling */
    if (corners) {
        SEL init=@selector(initWithSafeAreaCornerInsetsForPortrait:landscapeLeft:portaitUpsideDown:landscapeRight:);
        #define CV_CORNERS "{_UICornerInsets={CGSize=dd}{CGSize=dd}{CGSize=dd}{CGSize=dd}}"
        id made=CVResolverAlloc(@"_UISceneSafeAreaCornerInsetConcreteResolver",init,"@272@0:8" CV_CORNERS "16" CV_CORNERS "80" CV_CORNERS "144" CV_CORNERS "208");
        return made ? ((id (*)(id,SEL,CVScreenCorners,CVScreenCorners,CVScreenCorners,CVScreenCorners))objc_msgSend)(made,init,corner[1],corner[4],corner[2],corner[3]) : nil;
    }
    SEL init=@selector(initWithSafeAreaEdgeInsetsForPortrait:landscapeLeft:portaitUpsideDown:landscapeRight:);
    id made=CVResolverAlloc(@"_UISceneSafeAreaEdgeInsetConcreteResolver",init,"@144@0:8{UIEdgeInsets=dddd}16{UIEdgeInsets=dddd}48{UIEdgeInsets=dddd}80{UIEdgeInsets=dddd}112");
    return made ? ((id (*)(id,SEL,CVScreenInsets,CVScreenInsets,CVScreenInsets,CVScreenInsets))objc_msgSend)(made,init,edge[1],edge[4],edge[2],edge[3]) : nil;
}
static id CVSafeAreaResolver(const fl_screen_row *s, BOOL corners) {
    NSString *axis=corners?@"_UISceneSafeAreaCornerInsetStatusBarAxisResolver":@"_UISceneSafeAreaEdgeInsetStatusBarAxisResolver",
             *seen=corners?@"_UISceneSafeAreaCornerInsetStatusBarVisibilityResolver":@"_UISceneSafeAreaEdgeInsetStatusBarVisibilityResolver";
    SEL byAxis=@selector(initWithStatusBarHorizontalAxisResolver:statusBarVerticalAxisResolver:), bySeen=@selector(initWithStatusBarVisibleResolver:statusBarHiddenResolver:);
    return CVResolverOf(seen,bySeen,CVResolverOf(axis,byAxis,CVFourTurns(s,1,0,corners),CVFourTurns(s,0,0,corners)),
                                    CVResolverOf(axis,byAxis,CVFourTurns(s,1,1,corners),CVFourTurns(s,0,1,corners)));
}
static BOOL CVSetResolver(id next, SEL set, id resolver) {
    if (!resolver || !signature(next,set,"v24@0:8@16")) return NO;
    ((void (*)(id,SEL,id))objc_msgSend)(next,set,resolver); return YES;
}
/* An app on the iPhone Duo's own iOS asks its scene where the bars stand and works out its safe area itself, from the clock it wants (a
 * column or a line across, or none) and its orientation: SpringBoard hands it a resolver for each (READ: +[SBSceneBarPositionResolverUtility
 * barPositionResolverForScreenType:...]; MEASURED: the values). 1: all of them are in NEXT. An older iOS has none of these classes. */
static BOOL CVGrantResolvers(id next, const fl_screen_row *s) {
    CVAddSceneExtension(next,@"_UISceneGeometryExtension"); CVAddSceneExtension(next,@"_UISceneRenderingEnvironmentExtension");
    if (![next respondsToSelector:@selector(setSafeAreaEdgeInsetResolver:)]) return NO;
    BOOL all=CVSetResolver(next,@selector(setSafeAreaEdgeInsetResolver:),CVSafeAreaResolver(s,NO));
    all&=CVSetResolver(next,@selector(setSafeAreaCornerInsetResolver:),CVSafeAreaResolver(s,YES));
    enum { CV_BAR_TOP=1, CV_BAR_RIGHT=3, CV_BAR_REGULAR=2 };
    id where=nil;
    if (s->hole) {   /* the strip with the camera: right, and it turns with the glass */
        SEL init=@selector(initWithRotatingPreferredVerticalBarPositionForPortraitAndLandscapeLeft:);
        id made=CVResolverAlloc(@"_UISceneBarPositionResolver",init,"@24@0:8q16");
        where=made ? ((id (*)(id,SEL,long))objc_msgSend)(made,init,CV_BAR_RIGHT) : nil;
    } else {
        SEL init=@selector(initWithPreferredBarPositionForPortrait:landscape:);
        id made=CVResolverAlloc(@"_UISceneBarPositionResolver",init,"@32@0:8q16q24");
        where=made ? ((id (*)(id,SEL,long,long))objc_msgSend)(made,init,CV_BAR_TOP,CV_BAR_RIGHT) : nil;
    }
    all&=CVSetResolver(next,@selector(setBarPositionResolver:),where);
    id size=CVResolverAlloc(@"_UISceneBarSizeClassResolver",@selector(initWithConstantBarSizeClass:),"@24@0:8q16");
    all&=CVSetResolver(next,@selector(setBarSizeClassResolver:),size ? ((id (*)(id,SEL,long))objc_msgSend)(size,@selector(initWithConstantBarSizeClass:),CV_BAR_REGULAR) : nil);
    id line=CVResolverAlloc(@"_UISceneBarAlignmentsResolver",@selector(initWithBarAlignments:),"@48@0:8{UIEdgeInsets=dddd}16");
    all&=CVSetResolver(next,@selector(setBarAlignmentResolver:),line ? ((id (*)(id,SEL,CVScreenInsets))objc_msgSend)(line,@selector(initWithBarAlignments:),(CVScreenInsets){48,48,48,48}) : nil);
    if (signature(next,@selector(setSystemProvidesVerticalBars:),"v20@0:8B16"))
        ((void (*)(id,SEL,BOOL))objc_msgSend)(next,@selector(setSystemProvidesVerticalBars:),YES);
    else all=NO;
    NSString *sizes=@"_UIUserInterfaceSizeClassResolver"; id across=nil;
    if (s->compact) { id made=CVResolverAlloc(sizes,@selector(initWithCompactUserInterfaceSizeClassThreshold:),"@24@0:8d16");
        across=made ? ((id (*)(id,SEL,double))objc_msgSend)(made,@selector(initWithCompactUserInterfaceSizeClassThreshold:),s->compact) : nil;
    } else { id made=CVResolverAlloc(sizes,@selector(initWithFixedUserInterfaceSizeClass:),"@24@0:8q16");
        across=made ? ((id (*)(id,SEL,long))objc_msgSend)(made,@selector(initWithFixedUserInterfaceSizeClass:),1) : nil; }
    id down=CVResolverAlloc(sizes,@selector(initWithRegularUserInterfaceSizeClassThreshold:),"@24@0:8d16");
    all&=CVSetResolver(next,@selector(setHorizontalSizeClassResolver:),across);
    all&=CVSetResolver(next,@selector(setVerticalSizeClassResolver:),down ? ((id (*)(id,SEL,double))objc_msgSend)(down,@selector(initWithRegularUserInterfaceSizeClassThreshold:),s->regular) : nil);
    return all;
}
/* the safe area of the screen S in each interface orientation, for an app that has no resolvers */
static void CVGrantSafeAreas(id next, const fl_screen_row *s, BOOL resolved) {
    SEL turns[5]={NULL,@selector(setSafeAreaInsetsPortrait:),@selector(setSafeAreaInsetsPortraitUpsideDown:),
                  @selector(setSafeAreaInsetsLandscapeRight:),@selector(setSafeAreaInsetsLandscapeLeft:)};
    for (int o=1;o<=4;o++) if (signature(next,turns[o],"v48@0:8{UIEdgeInsets=dddd}16")) {
        double at[4], safe[4]; fl_screen_clock(s,o,0,resolved,at,safe);
        if (resolved) safe[0]=safe[1]=safe[3]=0;   /* the home bar's alone, as SpringBoard says it beside the resolvers */
        ((void (*)(id,SEL,CVScreenInsets))objc_msgSend)(next,turns[o],(CVScreenInsets){safe[0],safe[1],safe[2],safe[3]});
    }
}
/* Everything of the screen S that a scene's settings carry, but the display and the frame. YES: with resolvers, as that phone's own iOS has them. */
static BOOL CVGrantScreen(id next, const fl_screen_row *s) {
    if (!s) return NO;
    BOOL resolved=CVGrantResolvers(next,s);
    CVGrantSafeAreas(next,s,resolved);
    CVApplyHomeAffordanceAllowance(next,21,"screen");
    if (signature(next,@selector(setPeripheryInsets:),"v48@0:8{UIEdgeInsets=dddd}16"))
        ((void (*)(id,SEL,CVScreenInsets))objc_msgSend)(next,@selector(setPeripheryInsets:),(CVScreenInsets){152/3.0,0,0,0});
    if (signature(next,@selector(setDefaultStatusBarHeight:forOrientation:),"v32@0:8d16q24"))
        for (long o=1;o<=4;o++) ((void (*)(id,SEL,double,long))objc_msgSend)(next,@selector(setDefaultStatusBarHeight:forOrientation:),o<3 ? s->bar : s->side_bar,o);
    /* a screen without the strip turns with the phone, whatever the app says it supports; on the other the app has its say */
    if (signature(next,@selector(setInterfaceOrientationMode:),"v24@0:8q16"))
        ((void (*)(id,SEL,long))objc_msgSend)(next,@selector(setInterfaceOrientationMode:),s->hole ? 1 : 2);
    Class conf=NSClassFromString(@"BSCornerRadiusConfiguration"); SEL four=@selector(initWithTopLeft:bottomLeft:bottomRight:topRight:);
    Method init=conf?class_getInstanceMethod(conf,four):NULL;
    if (init && !strcmp(method_getTypeEncoding(init),"@48@0:8d16d24d32d40") && signature(next,@selector(setCornerRadiusConfiguration:),"v24@0:8@16"))
        ((void (*)(id,SEL,id))objc_msgSend)(next,@selector(setCornerRadiusConfiguration:),
            ((id (*)(id,SEL,double,double,double,double))objc_msgSend)([conf alloc],four,s->radius[0],s->radius[1],s->radius[2],s->radius[3]));
    fprintf(stderr,"frostline-scene-screen %d granted resolvers=%d\n",s->id,resolved);
    return resolved;
}
/* What of the screen S changes with the app's orientation O and with the axis of its clock: the bar's height and the regions, which are
 * SPEC's (the posture's) and the clock's corner. */
static NSArray *CVSceneRegionsFromSpec(NSString *spec, NSError **error);
static id CVSceneRegion(Class region, NSString *name, CGRect frame, unsigned long type, BOOL active, CVScreenInsets margins);
static void CVStandOnScreen(id next, const fl_screen_row *s, long o, BOOL across, NSString *spec) {   /* no SPEC: the height alone */
    if (signature(next,@selector(setStatusBarHeight:),"v24@0:8d16"))
        ((void (*)(id,SEL,double))objc_msgSend)(next,@selector(setStatusBarHeight:),o<3 ? s->bar : s->side_bar);
    if (!spec || !signature(next,@selector(setSceneRegions:),"v24@0:8@16")) return;
    CVAddSceneExtension(next,CVRegionExtension);
    NSMutableArray *regions=[CVSceneRegionsFromSpec(spec,NULL) mutableCopy] ?: [NSMutableArray array];
    double at[4], safe[4]; fl_screen_clock(s,o,across,0,at,safe); fl_rect_on_glass(s,o,at);
    Class region=NSClassFromString(@"_UISceneRegion");
    id clock=region && at[2]>0 ? CVSceneRegion(region,@"com.apple.springboard.statusBarOcclusion",CGRectMake(at[0],at[1],at[2],at[3]),1,YES,(CVScreenInsets){0}) : nil;
    if (clock) [regions addObject:clock];
    ((void (*)(id,SEL,id))objc_msgSend)(next,@selector(setSceneRegions:),regions);
}
/* The orientation of an app on the screen S while the phone is held as DEVICE (UIDeviceOrientation, 0 or lying flat: upright). MASK: what the
 * app supports (0: not known). The screen with the strip asks it, as every phone's does; the other turns with the phone. */
static long CVOrientationOnScreen(const fl_screen_row *s, long device, unsigned long mask) {
    long held=fl_interface_for_device(device); if (!held) held=1;
    if (!s->hole) return fl_interface_on(s,held);
    const long order[]={held==2 ? 1 : held,1,3,4,2};
    for (int k=0;k<5;k++) if (!mask || (mask & (1UL<<order[k]))) return order[k];
    return 1;
}
static BOOL signatureUncached(id object, SEL selector, const char *types) {
    if (!object || ![object respondsToSelector:selector]) return NO;
    NSMethodSignature *actual=[object methodSignatureForSelector:selector];
    NSMethodSignature *wanted=[NSMethodSignature signatureWithObjCTypes:types];
    if (!actual || actual.numberOfArguments!=wanted.numberOfArguments ||
        strcmp(unqualified(actual.methodReturnType),unqualified(wanted.methodReturnType))) return NO;
    for (NSUInteger i=0;i<actual.numberOfArguments;i++)
        if (strcmp(unqualified([actual getArgumentTypeAtIndex:i]),
                   unqualified([wanted getArgumentTypeAtIndex:i]))) return NO;
    return YES;
}
static BOOL pinnedImage(const char *className, NSString *expected) {
    Class cls=objc_getClass(className); Dl_info info={0};
    if (!cls || !dladdr((__bridge const void *)cls,&info) || !info.dli_fname) return NO;
    const struct fl_cached_image *cached=fl_cached_image_at(info.dli_fbase);   /* no file: known by its UUID */
    if (cached) return fl_cached_is(cached,expected.UTF8String);
    int fd=open(info.dli_fname,O_RDONLY);
    if (fd<0 && info.dli_fname[0]=='/') {
        NSString *mapped=[@"/Volumes/SystemRoot" stringByAppendingString:@(info.dli_fname)];
        fd=open(mapped.UTF8String,O_RDONLY);
    }
    if (fd<0) return NO;
    CC_SHA256_CTX ctx; CC_SHA256_Init(&ctx);
    unsigned char buffer[65536],digest[CC_SHA256_DIGEST_LENGTH]; ssize_t n;
    while ((n=read(fd,buffer,sizeof(buffer)))>0) CC_SHA256_Update(&ctx,buffer,(CC_LONG)n);
    close(fd); if (n<0) return NO;
    CC_SHA256_Final(digest,&ctx); NSMutableString *hex=[NSMutableString string];
    for (unsigned i=0;i<sizeof(digest);i++) [hex appendFormat:@"%02x",digest[i]];
    return [hex isEqualToString:expected];
}
/* lab 2 C90 (FROSTLINE_SCENE_INTERFACE_ORIENTATION=1..4, set by the runner from the app's Info.plist): SpringBoard
 * launches an app in an interface orientation it supports. A landscape-only app (no Portrait in
 * UISupportedInterfaceOrientations) gets a landscape scene: UIKit lays its windows out in the rotated bounds
 * (874x402) at the scene's origin, DisplayHost's compositor rotates the scene onto the portrait display
 * (genuine_ca_output.m), the touch injector maps display points into the scene and the ui-tree reports
 * display points (MEASURED lab 2 t38, Panda Nap; the Mac iPhone 17 frame is portrait with the UI rotated).
 * UIInterfaceOrientation: 1 Portrait, 2 PortraitUpsideDown, 3 LandscapeRight, 4 LandscapeLeft (C98 corrected). Unset or invalid: 1. */
static long CVLaunchInterfaceOrientation(void) {
    const char *o=getenv("FROSTLINE_SCENE_INTERFACE_ORIENTATION");
    long v=(o && o[0]>='1' && o[0]<='4' && !o[1]) ? o[0]-'0' : 1;
    return v;
}
/* The orientations BUNDLE's Info.plist lists for this device, bit 1 to 4 as UIInterfaceOrientationMask; all but upside down when it lists none.
 * On a phone with two screens the outer one asks for them: an app started on the inner one, which turns every app, never says its own. */
static unsigned long CVBundleOrientations(NSString *bundle) {
    NSDictionary *info=[NSDictionary dictionaryWithContentsOfFile:[bundle stringByAppendingPathComponent:@"Info.plist"]];
    NSArray *names=@[@"UIInterfaceOrientationPortrait",@"UIInterfaceOrientationPortraitUpsideDown",@"UIInterfaceOrientationLandscapeRight",@"UIInterfaceOrientationLandscapeLeft"];
    id list=info[@"UISupportedInterfaceOrientations~iphone"]; if (![list isKindOfClass:[NSArray class]]) list=info[@"UISupportedInterfaceOrientations"];
    unsigned long mask=0;
    if ([list isKindOfClass:[NSArray class]]) for (id name in (NSArray *)list) { NSUInteger i=[names indexOfObject:name]; if (i!=NSNotFound) mask|=2UL<<i; }
    return mask ?: 0x1a;
}
/* lab 2 C184: run.py's launch_orientation rule (C90/C98) for another app's bundle: the iPhone key first; portrait when listed;
 * else UIInterfaceOrientation when it is listed; else LandscapeRight (3), LandscapeLeft (4), upside down (2). No readable or
 * empty list: portrait. */
static long CVBundleLaunchOrientation(NSString *bundle) {
    NSDictionary *info=[NSDictionary dictionaryWithContentsOfFile:[bundle stringByAppendingPathComponent:@"Info.plist"]];
    NSArray *names=@[@"UIInterfaceOrientationPortrait",@"UIInterfaceOrientationPortraitUpsideDown",
                     @"UIInterfaceOrientationLandscapeRight",@"UIInterfaceOrientationLandscapeLeft"];
    id list=info[fl_screen_is_pad()?@"UISupportedInterfaceOrientations~ipad":@"UISupportedInterfaceOrientations~iphone"];
    if(![list isKindOfClass:[NSArray class]])list=info[@"UISupportedInterfaceOrientations"];
    if(![list isKindOfClass:[NSArray class]])return 1;
    BOOL listed[5]={NO,NO,NO,NO,NO};
    for(id name in (NSArray *)list){NSUInteger i=[names indexOfObject:name];if(i!=NSNotFound)listed[i+1]=YES;}
    if(listed[1])return 1;
    NSUInteger first=info[@"UIInterfaceOrientation"]?[names indexOfObject:info[@"UIInterfaceOrientation"]]:NSNotFound;
    if(first!=NSNotFound && listed[first+1])return (long)first+1;
    return listed[3]?3:listed[4]?4:listed[2]?2:1;
}
/* lab 2 C98: the scene's CURRENT interface orientation after a runtime rotation, shared with the touch injector in the
 * same DisplayHost (a weak definition in both objects; the linker keeps one). 0 = never rotated (use the launch value). */
__attribute__((weak)) _Atomic long cv_live_scene_orientation=0;
/* #2606: the orientation observer service (arm-uis-initialization/listener.m) tells its clients (testmanagerd) once the app's
 * scene took a new interface orientation, as SpringBoard's FBSOrientationObserver service does; absent when not linked. */
__attribute__((weak)) void cv_uis_orientation_changed(long orientation);
/* C98 kill-switch: FROSTLINE_RUNTIME_ROTATION=0 keeps the launch orientation for the scene's lifetime (C90 only). */
#ifndef CV_DEFAULT_ORIENTATION_MODE
#define CV_DEFAULT_ORIENTATION_MODE 1   /* C98: SpringBoard's mode for app scenes; UIKit 23F77 -[UIScene _canDynamicallySpecifySupportedInterfaceOrientations] = (mode == 1) */
#endif
static BOOL CVRuntimeRotationEnabled(void) {
    const char *e=getenv("FROSTLINE_RUNTIME_ROTATION"); return !(e && e[0]=='0' && !e[1]);
}
static BOOL methodOrigin(const char *name, SEL selector, BOOL classMethod, uintptr_t offset) {
    Class cls=objc_getClass(name); Dl_info methodInfo={0}, classInfo={0};
    Method method=classMethod ? class_getClassMethod(cls,selector) : class_getInstanceMethod(cls,selector);
    IMP implementation=method ? method_getImplementation(method) : NULL;
    return implementation && dladdr((const void *)implementation,&methodInfo) &&
        dladdr((__bridge const void *)cls,&classInfo) && methodInfo.dli_fbase==classInfo.dli_fbase &&
        fl_cached_at(methodInfo.dli_fbase,offset,(const void *)implementation);
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* FrontBoardServices a24a988d: FBSSceneSettingsCore -setInterfaceOrientation:
 * types v24@0:8q16, IMP image offset 0x21450, first 32 code bytes below. */
static const char *const CVOwnedSettingsCoreClass="FBSSceneSettingsCore";
static NSString *const CVOwnedFBSImage=@"a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152";
static const uintptr_t CVOwnedOrientationSetterOffset=0x21450;
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_CODE("host-scene.fbs-orientation-setter", "/System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices", 0x21450, 0x21450, 32);
static const unsigned char CVOwnedOrientationSetterCode[32]={
    0xff,0xc3,0x00,0xd1,0xf4,0x4f,0x01,0xa9,0xfd,0x7b,0x02,0xa9,0xfd,0x83,0x00,0x91,
    0xf3,0x03,0x01,0xaa,0xf4,0x03,0x00,0xaa,0x02,0x02,0x00,0xb4,0x48,0x05,0x00,0xf0};
@protocol CVPinnedOwnedPortraitSettings
- (void)setInterfaceOrientation:(NSInteger)orientation;
- (long long)interfaceOrientation;
- (CGRect)bounds;
- (CGRect)frame;
@end
/* Live dispatch on THIS object: respondsToSelector/methodSignature admit any
 * dynamic resolution first; then the actual resolved IMP (never the forwarding
 * trampoline) must lie in the authenticated FBS image of the known Core class.
 * Inherited FBS methods need not live in the UIKit receiver-class image.
 * offset!=0 also pins the exact IMP offset. Never calls a raw address. */
static BOOL ownedFBSDispatch(id object, SEL selector, const char *types, uintptr_t offset, uintptr_t *actualOffset) {
    if (actualOffset) *actualOffset=0;
    Class core=objc_getClass(CVOwnedSettingsCoreClass); Dl_info coreInfo={0}, impInfo={0};
    if (!object || !core || !signature(object,selector,types) ||
        !dladdr((__bridge const void *)core,&coreInfo)) return NO;
    IMP imp=class_getMethodImplementation(object_getClass(object),selector);
    if (!imp || imp==(IMP)_objc_msgForward || !dladdr((const void *)imp,&impInfo) ||
        impInfo.dli_fbase!=coreInfo.dli_fbase) return NO;
    uintptr_t delta=(uintptr_t)imp-(uintptr_t)impInfo.dli_fbase;
    if (actualOffset) *actualOffset=delta;
    return !offset || fl_cached_at(impInfo.dli_fbase,offset,(const void *)imp);
}
static NSArray *ownedRectArray(CGRect r) {
    return @[@(r.origin.x),@(r.origin.y),@(r.size.width),@(r.size.height)];
}
#endif
static BOOL protocolsMatch(void) {
    const char *protocols[]={"FBSWorkspaceServiceClientInterface","FBSWorkspaceServiceServerInterface"};
    const char *selectors[][9]={
        {"handshakeWithRemnants:","workspaceID:sendActions:completion:",
         "createSceneWithOptions:completion:","requestSceneWithOptions:completion:",
         "sceneID:didUpdateClientSettingsWithDiff:transitionContext:completion:",
         "sceneID:didReceiveActions:forExtension:","sceneID:handleInvocation:completion:",
         "sceneID:sendMessage:withResponse:","sceneID:invalidateWithContext:clientError:"},
        {"createSceneWithIdentity:parameters:transitionContext:completion:",
         "reconnectSceneWithIdentity:parameters:transitionContext:completion:",
         "sceneID:updateWithSettingsDiff:transitionContext:completion:",
         "sceneID:destroyWithTransitionContext:completion:","sendActions:completion:",
         "sceneID:sendActions:toExtension:completion:","sceneID:sendMessage:completion:",
         "sceneID:handleInvocation:completion:","willTerminateWithTransitionContext:"}};
    const char *types[][9]={
        {"Vv24@0:8@16","Vv40@0:8@16@24@?32","Vv32@0:8@16@?24",
         "Vv32@0:8@16@?24","RVv48@0:8@16@24@32@?40","Vv40@0:8@16@24@32",
         "Vv40@0:8@16@24@?32","Vv40@0:8@16@24@?32","Vv40@0:8@16@24@32"},
        {"Vv48@0:8@16@24@32@?40","Vv48@0:8@16@24@32@?40",
         "Vv48@0:8@16@24@32@?40","Vv40@0:8@16@24@?32","Vv32@0:8@16@?24",
         "Vv48@0:8@16@24@32@?40","Vv40@0:8@16@24@?32",
         "Vv40@0:8@16@24@?32","Vv24@0:8@16"}};
    for (unsigned p=0;p<2;p++) {
        Protocol *proto=objc_getProtocol(protocols[p]);
        if (!proto) return NO;
        for (unsigned i=0;i<9;i++) {
            struct objc_method_description m=protocol_getMethodDescription(proto,sel_registerName(selectors[p][i]),YES,YES);
            if (!m.types || strcmp(m.types,types[p][i])) return NO;
        }
    }
    Protocol *settings=objc_getProtocol("FBSSceneSettings");
    const char *ss[]={"setDisplayConfiguration:","setFrame:","setForeground:","setOccluded:"};
    const char *st[]={"v24@0:8@16","v48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16","v20@0:8B16","v20@0:8B16"};
    if (!settings) return NO;
    for(unsigned i=0;i<4;i++) {
        struct objc_method_description m=protocol_getMethodDescription(settings,sel_registerName(ss[i]),YES,YES);
        if (!m.types || strcmp(m.types,st[i])) return NO;
    }
    return YES;
}
static NSData *peerAudit(id connection) {
    if (!signature(connection,@selector(remoteProcess),"@16@0:8")) return nil;
    id process=[connection remoteProcess];
    if (![process isKindOfClass:NSClassFromString(@"BSProcessHandle")] ||
        !signature(process,@selector(auditToken),"@16@0:8")) return nil;
    id audit=[process auditToken];
    if (![audit isKindOfClass:NSClassFromString(@"BSAuditToken")] ||
        !signature(audit,@selector(realToken),"{?=[8I]}16@0:8")) return nil;
    audit_token_t token=[audit realToken];
    return [NSData dataWithBytes:&token length:sizeof(token)];
}

/* Inbound message adapter ABI. Each owner is checked in its pinned image via an
 * anchor class already hash-pinned at init: BoardServices 2ab610ba
 * (BSServiceConnection) and BaseBoard e4c4e2f5 (BSAuditToken). Offsets/types are
 * from the BoardServices/BaseBoard class-dump diff metadata. No direct IMP call is made. */
typedef struct { const char *owner, *selector, *types, *anchor; uintptr_t offset; } CVPinnedMethod;
static const CVPinnedMethod CVAdapterPins[]={
    {"_BSServiceConnectionConfiguration","setMessageHandler:","v24@0:8@?16","BSServiceConnection",0x14eac},
    {"BSServiceInterface","server","@16@0:8","BSServiceConnection",0x2fa48},
    {"BSXPCServiceConnectionMessage","expectsReply","B16@0:8","BSServiceConnection",0x4adb0},
    {"BSXPCServiceConnectionMessage","createReply","@16@0:8","BSServiceConnection",0x4adcc},
    {"BSXPCServiceConnectionMessage","send","B16@0:8","BSServiceConnection",0x49c30},
    {"BSXPCServiceConnectionMessage","invalidate","v16@0:8","BSServiceConnection",0x4afe4},
    {"BSXPCCoder","containsValueForKey:","B24@0:8@16","BSAuditToken",0x8c88c},
    {"BSXPCCoder","decodeStringForKey:","@24@0:8@16","BSAuditToken",0x8ccb8},
    {"BSXPCCoder","decodeObjectOfClass:forKey:","@32@0:8#16@24","BSAuditToken",0x8c9ec},
    {"BSXPCCoder","decodeCollectionOfClass:containingClass:forKey:","@40@0:8#16#24@32","BSAuditToken",0x8cc28},
    {"BSXPCCoder","decodeDictionaryOfClass:forKey:","@32@0:8#16@24","BSAuditToken",0x8cc30},
    {"BSXPCCoder","encodeObject:forKey:","v32@0:8@16@24","BSAuditToken",0x8b79c},
    {"BSXPCCoder","_finishCoding","@16@0:8","BSAuditToken",0x8efbc},
    {"BSObjCProtocol","methodForSelector:","@24@0:8:16","BSAuditToken",0x294c0},
    {"BSObjCMethod","arguments","@16@0:8","BSAuditToken",0x27f18},
    {"BSObjCValue","argumentIndex","q16@0:8","BSAuditToken",0x2c1b8},
    {"BSObjCValue","type","c16@0:8","BSAuditToken",0x255b8},
    {"BSObjCValue","objectClass","#16@0:8","BSAuditToken",0x2c03c},
    {"BSObjCValue","objectContainedClasses","@16@0:8","BSAuditToken",0x2c084},
    {"BSObjCValue","isObjectNonnull","B16@0:8","BSAuditToken",0x2c1a8},
    {"BSObjCValue","isXPCObject","B16@0:8","BSAuditToken",0x2c0a8},
    {"BSObjCValue","isBlock","B16@0:8","BSAuditToken",0x2bf7c},
    {"BSObjCValue","blockArguments","@16@0:8","BSAuditToken",0x2bfa8},
};
#define CV_ADAPTER_PIN_COUNT (sizeof(CVAdapterPins)/sizeof(*CVAdapterPins))
static BOOL adapterPinsMatch(void) {
    for (size_t i=0;i<CV_ADAPTER_PIN_COUNT;i++) {
        const CVPinnedMethod *p=&CVAdapterPins[i];
        Class owner=objc_getClass(p->owner), anchor=objc_getClass(p->anchor);
        SEL selector=sel_registerName(p->selector); Dl_info ownerInfo={0}, anchorInfo={0};
        Method method=owner ? class_getInstanceMethod(owner,selector) : NULL;
        const char *types=method ? method_getTypeEncoding(method) : NULL;
        if (!types || strcmp(types,p->types) || !anchor ||
            !dladdr((__bridge const void *)owner,&ownerInfo) || !dladdr((__bridge const void *)anchor,&anchorInfo) ||
            ownerInfo.dli_fbase!=anchorInfo.dli_fbase || !methodOrigin(p->owner,selector,NO,p->offset)) return NO;
    }
    return YES;
}
/* The live receiver must be a kind of the pinned owner and resolve EVERY pinned
 * selector of that owner to the same genuine IMP (no override, no forwarding). */
static BOOL pinnedRole(id object, const char *owner) {
    Class cls=objc_getClass(owner); BOOL any=NO;
    if (!object || !cls || ![object isKindOfClass:cls]) return NO;
    for (size_t i=0;i<CV_ADAPTER_PIN_COUNT;i++) {
        if (strcmp(CVAdapterPins[i].owner,owner)) continue;
        SEL selector=sel_registerName(CVAdapterPins[i].selector);
        Method method=class_getInstanceMethod(cls,selector);
        if (!method || class_getMethodImplementation(object_getClass(object),selector)!=method_getImplementation(method)) return NO;
        any=YES;
    }
    return any;
}

/* Finite FBSWorkspaceServiceClientInterface (the accepted server side). concrete
 * = object arguments before the trailing completion block; replyArity = that
 * block's object arguments (0: no completion block, never a reply). */
typedef struct { const char *name; NSUInteger concrete, replyArity; } CVIncomingSpec;
enum { CVInHandshake, CVInWorkspaceActions, CVInCreateScene, CVInRequestScene, CVInSettingsDiff,
       CVInReceiveActions, CVInHandleInvocation, CVInSendMessage, CVInInvalidate, CVInCount };
static const CVIncomingSpec CVIncoming[CVInCount]={
    {"handshakeWithRemnants:",1,0},
    {"workspaceID:sendActions:completion:",2,1},
    {"createSceneWithOptions:completion:",1,1},
    {"requestSceneWithOptions:completion:",1,2},
    {"sceneID:didUpdateClientSettingsWithDiff:transitionContext:completion:",3,1},
    {"sceneID:didReceiveActions:forExtension:",3,0},
    {"sceneID:handleInvocation:completion:",2,2},
    {"sceneID:sendMessage:withResponse:",2,2},
    {"sceneID:invalidateWithContext:clientError:",3,0}};
/* Genuine BS wire keys (BoardServices 0x84c20 table): argument i -> @"i+1", i<=9. */
static NSString *argumentKey(NSUInteger index) {
    return index<=9 ? [NSString stringWithFormat:@"%lu",(unsigned long)index+1] : nil;
}
static BOOL objectValue(id value, NSUInteger index) {
    if (!pinnedRole(value,"BSObjCValue")) return NO;
    id<CVPinnedObjCValue> v=value; Class cls=[v objectClass]; Class connection=objc_getClass("BSXPCServiceConnection");
    if ([v argumentIndex]!=(long long)index || [v type]!='@' || [v isBlock] || [v isXPCObject] ||
        !cls || !connection || [cls isSubclassOfClass:connection]) return NO;
    NSArray *contained=[v objectContainedClasses];
    if (contained && ![contained isKindOfClass:[NSArray class]]) return NO;
    for (id element in contained) if (!object_isClass(element)) return NO;
    return !contained.count || ![cls isSubclassOfClass:[NSDictionary class]] || contained.count>=2;
}
/* Resolves the genuine server protocol schema once, before activation. Result:
 * selector name -> {index, arguments (BSObjCValue), error_key or NSNull}. */
static NSDictionary *incomingSchema(id interface, NSError **error) {
    @try {
        if (!pinnedRole(interface,"BSServiceInterface")) { if(error)*error=fail(EPROTO,@"Genuine BSServiceInterface ABI differs.");return nil; }
        id protocol=[(id<CVPinnedServiceInterface>)interface server];
        if (!pinnedRole(protocol,"BSObjCProtocol")) { if(error)*error=fail(EPROTO,@"Genuine server BSObjCProtocol ABI differs.");return nil; }
        NSMutableDictionary *schema=[NSMutableDictionary dictionary];
        for (unsigned i=0;i<CVInCount;i++) {
            const CVIncomingSpec *spec=&CVIncoming[i];
            id method=[(id<CVPinnedObjCProtocol>)protocol methodForSelector:sel_registerName(spec->name)];
            NSArray *arguments=pinnedRole(method,"BSObjCMethod") ? [(id<CVPinnedObjCMethod>)method arguments] : nil;
            NSUInteger total=spec->concrete+(spec->replyArity?1:0);
            if (![arguments isKindOfClass:[NSArray class]] || arguments.count!=total) {
                if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Server schema arity differs for %s.",spec->name]);return nil;
            }
            for (NSUInteger a=0;a<spec->concrete;a++) if (!objectValue(arguments[a],a)) {
                if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Server argument %lu schema differs for %s.",(unsigned long)a,spec->name]);return nil;
            }
            id errorKey=[NSNull null];
            if (spec->replyArity) {
                id<CVPinnedObjCValue> block=arguments.lastObject; NSArray *reply=nil;
                if (pinnedRole(block,"BSObjCValue") && [block isBlock] && [block argumentIndex]==(long long)spec->concrete)
                    reply=[block blockArguments];
                id<CVPinnedObjCValue> last=[reply isKindOfClass:[NSArray class]] && reply.count==spec->replyArity ? reply.lastObject : nil;
                BOOL valid=pinnedRole(last,"BSObjCValue") && [last type]=='@' && [last objectClass]==[NSError class] &&
                    [last argumentIndex]==(long long)(spec->replyArity-1);
                for (id value in reply) valid=valid && pinnedRole(value,"BSObjCValue");
                if (!valid) { if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Completion schema differs for %s.",spec->name]);return nil; }
                errorKey=argumentKey(spec->replyArity-1);
            }
            schema[@(spec->name)]=@{@"index":@(i),@"arguments":[arguments subarrayWithRange:NSMakeRange(0,spec->concrete)],@"error_key":errorKey};
        }
        return [schema copy];
    } @catch(NSException *exception) {
        if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Genuine server schema raised %@.",exception.name]);return nil;
    }
}
/* Mirrors +[BSXPCServiceConnectionProxy decodeArguments:...] (BS 0x75d0) for
 * object arguments: contained classes select object/dictionary/collection
 * decoding; a missing nonnull argument is malformed. Decoder exceptions propagate
 * to the adapter, which closes the owned connection. NSNull marks absent nil. */
static NSArray *decodeArguments(id<CVPinnedIncomingMessage> message, NSArray *values, NSError **error) {
    NSMutableArray *out=[NSMutableArray arrayWithCapacity:values.count];
    for (NSUInteger i=0;i<values.count;i++) {
        id<CVPinnedObjCValue> value=values[i]; NSString *key=argumentKey(i);
        Class cls=[value objectClass]; NSArray *contained=[value objectContainedClasses]; id object;
        if (!contained.count) object=[message decodeObjectOfClass:cls forKey:key];
        else if ([cls isSubclassOfClass:[NSDictionary class]]) object=[message decodeDictionaryOfClass:contained[1] forKey:key];
        else object=[message decodeCollectionOfClass:cls containingClass:contained.firstObject forKey:key];
        if ((!object && [value isObjectNonnull]) || (object && ![object isKindOfClass:cls])) {
            if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Argument %@ absent or not the schema class.",key]);return nil;
        }
        [out addObject:object ?: [NSNull null]];
    }
    return out;
}
static id argumentAt(NSArray *arguments, NSUInteger index) {
    id value=index<arguments.count ? arguments[index] : nil;
    return value==[NSNull null] ? nil : value;
}

/* clock-guard-begin (test_clock_guard.py compiles this region) */
/* Does the display's clock still go? The clock is a chain: each link runs a sample and hangs up the next one by one timer, and a wake (a commit, a touch, a
 * file in /frames) helps only a chain that went to sleep on purpose. A chain that is awake hangs on that one timer. When it is lost, the phone shows its
 * last picture for good while the app goes on and answers. MEASURED: all dispatch timers of a clock in one process hang on one kernel timer; one that was
 * set for the very moment it was set at never fired (core patch D454), and `look` then timed out until the app was started again.
 * So the thread of the /frames watch, which waits in poll() and on no dispatch timer, looks after each chain: whenever it wakes anyway (every 5 s, and
 * four times a second while somebody reads the scene) and a moment after somebody asked for a picture. A link that is overdue, or that did not run after such a request, is looked at once more (a phone that was
 * paused has late links too, and they come by themselves); then
 *  1. a new timer is set: libdispatch looks at all its timers again, and those whose time has come run;
 *  2. the link is hung up anew and runs at once, without a timer, and once more when that one does not come either;
 *  3. after two seconds of it, or when a sample does not end, the display is held: that is said, and the link is still hung up anew at each look.
 * The chain writes cg_chain on the scene's queue; cg_watch is the looking thread's own. Pure C, no Apple API. */
enum { CG_LATE_MS = 250, CG_AGAIN_MS = 100, CG_LINK_MS = 500, CG_HELD_MS = 2000, CG_SAMPLE_MS = 10000, CG_ASK_LOOKS = 40 };
typedef struct { _Atomic uint64_t due, began, ran; } cg_chain;   /* the hung-up link's time (0: none), when the running one began (0: none), when the last one began */
typedef struct { uint64_t since, at, link, seen, asked; int step, looks; } cg_watch;
enum { CG_FINE, CG_SOON, CG_TIMER, CG_LINK, CG_HELD, CG_BACK };
enum { CG_GOES, CG_LATE, CG_TIMER_SET, CG_LINK_HUNG, CG_STANDS };   /* cg_watch.step */
static inline void cg_hung(cg_chain *c, uint64_t due) { atomic_store(&c->began,0); atomic_store(&c->due,due ? due : 1); }
static inline void cg_runs(cg_chain *c, uint64_t now) { atomic_store(&c->due,0); atomic_store(&c->ran,now); atomic_store(&c->began,now ? now : 1); }
static inline void cg_rests(cg_chain *c) { atomic_store(&c->due,0); atomic_store(&c->began,0); }   /* the chain ended, or its link is parked: nothing is waited for */
static inline void cg_ask(cg_watch *w, uint64_t when) { if (!w->asked) { w->asked=when; w->looks=0; } }   /* somebody wants a picture since then: a link has to run, asleep or awake */
/* One look. CG_SOON: look again in CG_AGAIN_MS. CG_TIMER, CG_LINK: do that, and look again. CG_HELD once, CG_BACK once (w->step says what had been done). */
static inline int cg_look(cg_chain *c, cg_watch *w, uint64_t now) {
    const uint64_t ms=1000000ull, ran=atomic_load(&c->ran), due=atomic_load(&c->due), began=atomic_load(&c->began);
    if (w->asked && (ran>=w->asked || (!due && !began) || ++w->looks>CG_ASK_LOOKS)) w->asked=0;   /* answered; or the clock ended, or time itself stands (a held device clock) */
    int overdue=due && now>due && now-due>=CG_LATE_MS*ms, unanswered=due && w->asked && now-w->asked>=CG_LATE_MS*ms;
    int endless=!due && began && now>began && now-began>=CG_SAMPLE_MS*ms;
    if (w->step!=CG_GOES && (ran!=w->seen || (!due && !began))) return CG_BACK;   /* the caller sets the step back */
    if (!overdue && !unanswered && !endless) return w->step!=CG_GOES || w->asked ? CG_SOON : CG_FINE;
    if (w->step==CG_GOES) { w->since=endless ? began : overdue ? due : w->asked; w->seen=ran; w->at=now; w->step=CG_LATE; return CG_SOON; }
    if (endless) { if (w->step==CG_STANDS) return CG_FINE; w->step=CG_STANDS; return CG_HELD; }   /* the queue is busy with it: a new link would only wait behind it */
    if (w->step==CG_LINK_HUNG && now-w->at>=CG_HELD_MS*ms) { w->step=CG_STANDS; return CG_HELD; }
    if (w->step>=CG_LINK_HUNG) {
        if (now-w->link<CG_LINK_MS*ms) return w->step==CG_STANDS ? CG_FINE : CG_SOON;
        w->link=now; return CG_LINK;
    }
    if (now-w->at<CG_AGAIN_MS*ms) return CG_SOON;
    w->at=w->link=now;
    return ++w->step==CG_TIMER_SET ? CG_TIMER : CG_LINK;
}
/* How long the thread waits: until its next look, and never past the watch's own recheck of /frames, which an ask that ends the wait early must not put off. */
static inline int cg_wait(int next, int recheck, uint64_t checked, uint64_t now) {
    uint64_t spent=(now-checked)/1000000ull; int left=spent>=(uint64_t)recheck ? 0 : recheck-(int)spent;
    return next<left ? next : left;
}
/* clock-guard-end */
@interface CVFrontBoardHostScene () {
    audit_token_t _child;
    NSData *_audit;
    id _sceneDisplay;   /* what a scene is told: the display, or on a phone with two screens the one that was lit when the scene was made */
    const fl_screen_row *_sceneScreen;   /* that screen's row, NULL on a phone with one: a fold may come while the scene is made, and its frame and its orientation are of one screen */
    id _display, _caDisplay, _uisDisplay, _lease, _identity, _parameters, _connection, _queue, _clientSettings;
    NSDictionary *_incoming;
    CVHostFirstFrameConsumer _firstFrameConsumer;
    NSUInteger _firstFrameAttempts;
#ifdef ARM_GENUINE_CA_FIRST_FRAME_RETRY
    BOOL _firstFrameRetryArmed; /* lab 3 0182 */
#endif
    int _firstFrameState;
    CVSceneLayerRecord _firstFrameTuple; /* records[0] of the first-frame set */
    CVSceneLayerRecord _firstFrameSet[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger _firstFrameSetCount; /* lab 2 C42 */
    CVHostFirstFrameConsumer _laterFrameConsumer;
    uint64_t _firstCopyNS;         /* CLOCK_MONOTONIC at the first successful copy */
    NSUInteger _laterEpoch, _laterSamples, _laterDiffsApplied, _reservedEvents;
    NSUInteger _chainGen, _chainNext, _chainEpoch; BOOL _chainLinked, _chainKickable; id _chainKickQueue;   /* lab 3 v171 quiet tick; the queue is set once */
    _Atomic int _pacingQuiet;   /* lab 3 v176: this chain sleeps on a quiet delay (genuine_ca_output.m cv_gca_pacing_next_delay_q) */
    cg_chain _clock; cg_watch _clockWatch;   /* does the chain go (clock-guard above) */
    BOOL _laterEnded, _laterInFlight;
    BOOL _followScene;            /* opt-in: retain every accepted diff, sample the latest */
    BOOL _followRenderEnded;      /* independent of live settings authority / _laterEnded */
    NSUInteger _ownedSupersededRun;   /* frames dropped in a row because the scene outran them (cv_owned_frame_outcome) */
    NSError *_followRenderError;
    NSUInteger _followLayerCount; /* actual count, even when whole metadata is refused */
    BOOL _followLayerCountKnown;
    NSUInteger _shapeEvents;      /* finite follow-scene shape records */
    NSString *_lastShape;
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
    BOOL _ownedPortrait;          /* opt-in NEW owned_portrait_identity_v1 policy */
    CVOwnedSceneAuthority *_ownedAuthority; /* one per host lifetime; freed only in dealloc */
    uint32_t _ownedKeyboardContext; /* canon4.11: the keyboard window context folded into the current epoch */
    BOOL _ownedKeyboardOurs;        /* and that it is this app's, on a phone with two screens (cvKeyboardOfFoldingApp) */
    uint64_t _ownedSampledEpoch;    /* canon4.11: the epoch the last before-capture published */
    CVHostOwnedSnapshotConsumer _ownedConsumer;
    NSDictionary *_orientationProof;
#endif
    CVHostResourceCheck _check;
    void (^_evidence)(NSDictionary *);
    NSString *_phase;
    NSUInteger _events, _calls;
    double _callTokens; uint64_t _callRefillNS; BOOL _callThrottled;
    NSUInteger _callsOverBudget, _throttleEpisodes, _samplesThrottled;
    BOOL _samplingThrottled;
    BOOL _handshake, _createSent, _closed, _diffObserved;
    /* lab 3 v55 L3-0306: launch activation */
    unsigned long long _launchDeactivation; BOOL _launchActivationArmed, _launchActivated, _launchTold;
    NSString *_ownBundle;   /* the bundle id of a scene's own app (nil = the launch's app) */
    long _rotLastRequested; BOOL _rotRequestSeen; NSUInteger _emptyDiffsAccepted;   /* lab 2 C99: the client's last requested orientation (C98 acts on a change) */
    long _devicePending, _deviceApplied;   /* lab 2 C170: the device orientation to apply once the scene is up / the last one sent */
    long _launchOrientationOverride;   /* lab 2 C184: this scene's own launch orientation (0 = the process's C90 value) */
    long _appearancePending;   /* lab 2 t134: the appearance (1 light, 2 dark) to apply once the scene is up */
    NSString *_regionsPending;   /* lab 3 v189: scene regions spec to send once the scene is up (nil = none) */
    unsigned long _listedOrientations;   /* there: what its bundle's Info.plist lists, for a scene of another app than the phone was started with */
    BOOL _screenPending;   /* a phone with two screens was folded before this scene was up */
    BOOL _clockAcross;   /* there: the app wants its clock across the top, not in the column at the side */
    BOOL _hingeWanted;     /* the app listens to the hinge (its client setting wantsSceneHingeState) */
    id _sceneSettings; uint64_t _createNS;
}
- (void)hingeAsked;
- (void)pacingKickSoon;
- (BOOL)clockLook:(uint64_t)now asked:(uint64_t)asked stands:(BOOL *)stands;
- (BOOL)drawsNoMore;
@end
static void CVHostAuthorityWake(void);   /* lab 3 v176: below, with the quiet tick */
static NSArray *CVSceneRegionsFromSpec(NSString *spec, NSError **error);   /* lab 3 v189 posture P3, below */
@implementation CVFrontBoardHostScene
/* /frames is shared with the recorder. Append one line per transition and per
 * paced sample, on the same clock as display.present. Multiple local scenes
 * share the journal and are identified by their initial sampling timestamp. */
- (void)recordSamplingBudget:(char)event {
    int fd=open("/frames/frame-budget.events",O_WRONLY|O_CREAT|O_APPEND|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK,0644);
    if (fd<0) return;
    char line[80];
    int size=snprintf(line,sizeof(line),"%llu %llu %c\n",(unsigned long long)_firstCopyNS,
        (unsigned long long)hostNowNS(),event);
    if (size>0 && size<(int)sizeof(line)) (void)write(fd,line,(size_t)size);
    close(fd);
}
- (void)setSamplingThrottled:(BOOL)throttled {
    if (_samplingThrottled==throttled) return;
    _samplingThrottled=throttled;
    [self recordSamplingBudget:throttled ? 'B' : 'E'];
}
/* lab 2 C184 (t155): a scene's launch orientation. The process value (C90, FROSTLINE_SCENE_INTERFACE_ORIENTATION) is the app
 * child's; a secondary scene for another app (the UI test's app under test) carries its own, set once before bind and only
 * read after (MEASURED t155: the XCTRunner's portrait value made a landscape-only target lay out in a portrait scene). */
- (long)launchOrientation {
    const fl_screen_row *s=_sceneScreen; if (s && !s->hole) return fl_interface_on(s,1);   /* this screen turns with the phone, which is upright */
    long o=_launchOrientationOverride; return o>=1&&o<=4 ? o : CVLaunchInterfaceOrientation();
}
- (BOOL)useLaunchOrientationOfExecutable:(NSString *)executable {
    NSString *bundle=[executable stringByDeletingLastPathComponent];
    long orientation=CVBundleLaunchOrientation(bundle);
    unsigned long listed=fl_screens(NULL) ? CVBundleOrientations(bundle) : 0;
    id named=[NSDictionary dictionaryWithContentsOfFile:[bundle stringByAppendingPathComponent:@"Info.plist"]][@"CFBundleIdentifier"];
    @synchronized(self) {
        if (_identity || _connection) return NO;   /* before bind only */
        _ownBundle=[named isKindOfClass:[NSString class]] ? [named copy] : @"";
        _launchOrientationOverride=orientation; _listedOrientations=listed; return YES;
    }
}
/* what the app supports: its own word (CLIENT, its client settings), or on a phone with two screens, without one, its Info.plist's */
- (unsigned long)orientationsOf:(id)client {
    unsigned long mask=signature(client,@selector(supportedInterfaceOrientations),"Q16@0:8") ?
        ((unsigned long (*)(id,SEL))objc_msgSend)(client,@selector(supportedInterfaceOrientations)) : 0;
    if (mask || !fl_screens(NULL)) return mask;
    if (_listedOrientations) return _listedOrientations;
    const char *e=getenv("FROSTLINE_SCENE_ORIENTATIONS"); mask=e ? strtoul(e,NULL,0) & 0x1e : 0;   /* the app the phone was started with (run.py) */
    return mask ?: 0x1a;
}
- (void)record:(NSDictionary *)record {
    void (^evidence)(NSDictionary *);NSMutableDictionary *r;
    @synchronized(self) {
        if (_events++>=48) return;
        r=[record mutableCopy];evidence=_evidence;
        [r addEntriesFromDictionary:@{@"scope":@"owned-child-frontboard-host-scene",
            @"phase":_phase ?: @"new",@"foreground_observed":@NO,@"presentation_observed":@NO,
            @"ui_passed":@NO,@"actual_input":@NO}];
    }
    if(evidence)evidence(r);
}
/* Later-frame evidence (at most three samples + one end record) bypasses the
 * per-host 48-event cap so busy diff traffic cannot silently drop it. */
- (void)recordReserved:(NSDictionary *)record {
    void (^evidence)(NSDictionary *);NSMutableDictionary *r;
    @synchronized(self) {
        if (_reservedEvents++>=CV_LATER_FRAME_SAMPLES+1) return;
        r=[record mutableCopy];evidence=_evidence;
        [r addEntriesFromDictionary:@{@"scope":@"owned-child-frontboard-host-scene",
            @"phase":_phase ?: @"new",@"foreground_observed":@NO,@"presentation_observed":@NO,
            @"ui_passed":@NO,@"actual_input":@NO,@"continuous_presentation":@NO}];
    }
    if(evidence)evidence(r);
}
/* Follow-scene shape evidence: at most CV_FOLLOW_SHAPE_RECORDS, outside both the
 * per-host cap and the later-sample reservation. */
- (void)recordShape:(NSDictionary *)record {
    void (^evidence)(NSDictionary *);NSMutableDictionary *r;
    @synchronized(self) {
        if (_shapeEvents++>=CV_FOLLOW_SHAPE_RECORDS) return;
        r=[record mutableCopy];evidence=_evidence;
        [r addEntriesFromDictionary:@{@"scope":@"owned-child-frontboard-host-scene",@"phase":_phase ?: @"new",
            @"foreground_observed":@NO,@"presentation_observed":@NO,@"ui_passed":@NO,@"actual_input":@NO}];
    }
    if(evidence)evidence(r);
}
- (instancetype)initWithOwnedChildAuditToken:(audit_token_t)child
                      displayConfiguration:(id)display resourceLease:(id)lease
                             resourceCheck:(CVHostResourceCheck)check
                                  evidence:(void (^)(NSDictionary *))evidence error:(NSError **)error {
    self=[super init]; if (!self) return nil;
    if (!child.val[5] || child.val[5]>INT32_MAX || !child.val[7] || !display || !lease || !check || !evidence) {
        if (error) *error=fail(EINVAL,@"Full independently captured child identity and live display-resource reservation required."); return nil;
    }
    /* Requires the owner's existing authenticated load sequence. Never dlopen
     * UIKitCore here: loading it has initialization side effects the owner owns. */
    if (!pinnedImage("BSServiceConnection",@"2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260") ||
        !pinnedImage("FBSWorkspaceServiceSpecification",@"a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152") ||
        !pinnedImage("BSAuditToken",@"e4c4e2f5db9db66a2882114ae27fe0cb1dd330ff6eaaab03838a27160c1c35bc") ||
        !pinnedImage("UIApplicationSceneSettings",@"f5177ba651c3b539f77626b97f78473a6ea173a96349959b9e697ed322c03295") ||
        !pinnedImage("UISDisplayContext",@"a06f3f3e1d34bdfc48c962ff0142a08255b9367042ae9a331e84d19d19a7f24e") ||
        !pinnedImage("CADisplay",@"674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51") ||
        !methodOrigin("FBSWorkspaceServiceSpecification",@selector(interface),YES,0x41c24) ||
        !methodOrigin("BSServiceConnection",@selector(remoteProcess),NO,0x16850) ||
        !methodOrigin("BSServiceConnection",@selector(currentContext),YES,0x168d8) ||
        !methodOrigin("BSServiceConnection",@selector(configureConnection:),NO,0x16acc) ||
        !methodOrigin("BSServiceConnection",@selector(remoteTarget),NO,0x18d90) ||
        !methodOrigin("BSProcessHandle",@selector(auditToken),NO,0x545bc) ||
        !methodOrigin("BSAuditToken",@selector(realToken),NO,0x88be8) ||
        !protocolsMatch() || !adapterPinsMatch() || ![display isKindOfClass:NSClassFromString(@"FBSDisplayConfiguration")]) {
        if (error) *error=fail(EPROTO,@"Mapped framework pins or complete live FBS protocol ABI differ."); return nil;
    }
    Class uiDisplay=NSClassFromString(@"UISDisplayContext"), caDisplay=NSClassFromString(@"CADisplay");
    if (!signature(uiDisplay,@selector(defaultContext),"@16@0:8") ||
        !signature(caDisplay,@selector(mainDisplay),"@16@0:8")) {
        if(error)*error=fail(EPROTO,@"Genuine display-producer ABI unavailable.");return nil;
    }
    _uisDisplay=[uiDisplay defaultContext]; _caDisplay=[caDisplay mainDisplay];
    if (![_caDisplay isKindOfClass:caDisplay] || ![_uisDisplay isKindOfClass:uiDisplay] ||
        !signature(_uisDisplay,@selector(displayConfiguration),"@16@0:8") ||
        ![[_uisDisplay displayConfiguration] isEqual:display]) {
        if(error)*error=fail(ENODEV,@"Supplied configuration is not the genuine main CADisplay context.");return nil;
    }
    if (!signature(display,@selector(bounds),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8") ||
        !signature(display,@selector(pixelSize),"{CGSize=dd}16@0:8") ||
        !signature(display,@selector(scale),"d16@0:8") ||
        !CGRectEqualToRect([display bounds],CGRectMake(0,0,fl_framebuffer_w(),fl_framebuffer_h())) ||
        /* lab 3 v126: apps are told scale N (fl_screen_app_scale): 402 x 874 pt, 402N x 874N px */
        !fl_screen_app_scale() ||
        !CGSizeEqualToSize([display pixelSize],CGSizeMake(FL_FRAMEBUFFER_W*fl_screen_app_scale(),FL_FRAMEBUFFER_H*fl_screen_app_scale())) ||
        [(id<CVPinnedDisplayScale>)display scale]!=(CGFloat)(FL_SCREEN_SCALE*fl_screen_app_scale())) {
        if(error)*error=fail(ENOTSUP,@"Genuine main display must match the owned screen_geometry.h display.");return nil;
    }
    _child=child; _audit=[NSData dataWithBytes:&child length:sizeof(child)];
    _sceneScreen=CVScreenGranted(); _sceneDisplay=fl_screens(NULL) ? fl_display_of_screen(display,_sceneScreen) : display;
    if (!_sceneDisplay) { if(error)*error=fail(EPROTO,@"A phone with two screens: the runtime's display classes differ, no screen of its own.");return nil; }
    _display=display; _lease=lease; _check=[check copy]; _evidence=[evidence copy]; _phase=@"resource-bound";
    NSError *resourceError=nil;
    if (!_check(_lease,_child,_display,&resourceError)) {
        if(error)*error=resourceError ?: fail(ENODEV,@"No live owned display-resource reservation.");return nil;
    }
    return self;
}
- (BOOL)resources:(NSError **)error {
    if (_closed) { if(error)*error=fail(ECANCELED,@"Host lifetime ended.");return NO; }
    NSError *resourceError=nil;
    BOOL valid=_check(_lease,_child,_display,&resourceError);
    if (!valid && error) *error=resourceError ?: fail(ENODEV,@"No live owned display-resource reservation.");
    return valid;
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
- (BOOL)enableOwnedPortraitPolicy:(NSError **)error {
    @synchronized(self) {
        if (_closed || _connection || _identity || _ownedPortrait || _ownedAuthority) {
            if(error)*error=fail(EBUSY,@"Enable the owned portrait policy once, before the minimal scene is bound.");return NO;
        }
        if (![self resources:error]) return NO;
        if (!pinnedImage(CVOwnedSettingsCoreClass,CVOwnedFBSImage) ||
            !methodOrigin(CVOwnedSettingsCoreClass,@selector(setInterfaceOrientation:),NO,CVOwnedOrientationSetterOffset)) {
            if(error)*error=fail(EPROTO,@"Pinned FBSSceneSettingsCore orientation setter image/origin differs.");return NO;
        }
        CGSize pixels=[_sceneDisplay bounds].size;   /* lab 3 v126: points = the 1x owned framebuffer (pixelSize is 402N x 874N) */
        CVOwnedSceneAuthority *authority=calloc(1,sizeof(*authority));
        int e=authority ? cv_owned_scene_init(authority,(uint32_t)pixels.width,(uint32_t)pixels.height) : ENOMEM;
        if (e) { free(authority); if(error)*error=fail(e,@"Owned scene snapshot authority could not be initialized.");return NO; }
        _ownedAuthority=authority; _ownedPortrait=YES;
        [self record:@{@"event":@"owned-portrait-policy-enabled",@"policy":@"owned_portrait_identity_v1",
            @"new_policy_definition":@YES,@"springboard_parity":@NO,@"authority_width":@((uint32_t)pixels.width),
            @"authority_height":@((uint32_t)pixels.height),@"max_layers":@(CVGCAOwnedPortraitMaxLayers),@"attachment_supported":@NO}];
        return YES;
    }
}
/* Under the monitor, on the NEW genuine mutable settings, before the immutable
 * parameters copy. Proves the actual live dispatch, sets orientation 1 through
 * it, then reads orientation/frame/bounds back through FBS-image getters. */
- (NSError *)ownedPortraitOrientation:(id)settings {
    uintptr_t setter=0, getter=0, framed=0, bounded=0;
    if (!ownedFBSDispatch(settings,@selector(setInterfaceOrientation:),"v24@0:8q16",CVOwnedOrientationSetterOffset,&setter))
        return fail(EPROTO,@"Live setInterfaceOrientation: does not resolve to the pinned FBSSceneSettingsCore IMP.");
    IMP imp=class_getMethodImplementation(object_getClass(settings),@selector(setInterfaceOrientation:));
    const void *image=(const void *)((uintptr_t)imp-setter);   /* ownedFBSDispatch: SETTER is the offset in the image that has IMP */
    const struct fl_cached_image *cached=fl_cached_image_at(image);
    if (!(cached ? fl_cached_code_same(image,CVOwnedOrientationSetterOffset,(const void *)imp) :
          dh_code_same((const void *)imp,CVOwnedOrientationSetterCode,sizeof(CVOwnedOrientationSetterCode))))   /* lab 2 t176 */
        return fail(EPROTO,@"Live orientation setter code bytes differ from the pinned FBS image.");
    id<CVPinnedOwnedPortraitSettings> typed=settings;
    long launchOrientation=[self launchOrientation];
    [typed setInterfaceOrientation:launchOrientation];
    if (!ownedFBSDispatch(settings,@selector(interfaceOrientation),"q16@0:8",0x213f8,&getter) ||
        !ownedFBSDispatch(settings,@selector(frame),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8",0x21208,&framed) ||
        !ownedFBSDispatch(settings,@selector(bounds),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8",0x21990,&bounded))
        return fail(EPROTO,@"Orientation/frame/bounds getters do not resolve into the FBS image.");
    long long orientation=[typed interfaceOrientation]; CGRect frame=[typed frame], bounds=[typed bounds];
    CGSize pixels=[_sceneDisplay bounds].size; CGRect want=CGRectMake(0,0,pixels.width,pixels.height);   /* lab 3 v126: points */
    CGRect wantRotated=CGRectMake(0,0,pixels.height,pixels.width);   /* C90: landscape bounds may read back rotated */
    if (orientation!=launchOrientation || !CGRectEqualToRect(frame,want) ||
        !(CGRectEqualToRect(bounds,want) || (launchOrientation>=3 && CGRectEqualToRect(bounds,wantRotated))))
        return fail(ENOTSUP,@"Readback after the owned orientation set is not the launch orientation with full-display frame and bounds.");
    fprintf(stderr,"frostline-scene-orientation set %ld readback %lld frame %gx%g bounds %gx%g\n",launchOrientation,orientation,
        frame.size.width,frame.size.height,bounds.size.width,bounds.size.height);
    _orientationProof=@{@"selector":@"setInterfaceOrientation:",@"types":@"v24@0:8q16",
        @"resolved_class":NSStringFromClass(object_getClass(settings)),
        @"setter_image_offset":[NSString stringWithFormat:@"0x%lx",(unsigned long)setter],@"setter_code32_matched":@YES,
        @"getter_image_offsets":@{@"interfaceOrientation":[NSString stringWithFormat:@"0x%lx",(unsigned long)getter],
            @"frame":[NSString stringWithFormat:@"0x%lx",(unsigned long)framed],@"bounds":[NSString stringWithFormat:@"0x%lx",(unsigned long)bounded]},
        cached ? @"library_cache_build" : @"image_sha256":cached ? @(cached->build) : CVOwnedFBSImage,@"readback_orientation":@(orientation),
        @"readback_frame":ownedRectArray(frame),@"readback_bounds":ownedRectArray(bounds),@"application_state_written":@NO};
    return nil;
}
#endif
- (BOOL)bindMinimalLegacySceneWithHostIdentifier:(NSString *)identifier error:(NSError **)error {
    @synchronized(self) {
        if (_connection || _identity) {
            if(error)*error=fail(EBUSY,@"One host-assigned scene identifier may be bound before connection configuration.");return NO;
        }
        if (![identifier isKindOfClass:[NSString class]]) {
            if(error)*error=fail(EINVAL,@"A host-assigned NSString scene identifier is required.");return NO;
        }
        if (!identifier.length || identifier.length>256) {
            if(error)*error=fail(EINVAL,@"A bounded host-assigned scene identifier is required.");return NO;
        }
        if (![self resources:error]) return NO;
        Class identities=NSClassFromString(@"FBSSceneIdentity");
        Class specifications=NSClassFromString(@"UIApplicationSceneSpecification");
        Class parameters=NSClassFromString(@"FBSMutableSceneParameters");
        if (!signature(identities,@selector(identityForIdentifier:workspaceIdentifier:),"@32@0:8@16@24") ||
            !signature(specifications,@selector(specification),"@16@0:8") ||
            !signature(parameters,@selector(parametersForSpecification:),"@24@0:8@16")) {
            if(error)*error=fail(EPROTO,@"Genuine identity/specification/parameter factory ABI unavailable.");return NO;
        }
        @try {
            /* Genuine FrontBoard names every scene identity's workspace: FBSceneWorkspace calls
             * identityForIdentifier:workspaceIdentifier: with its identifier, and legacy app scenes
             * belong to FBLegacySceneWorkspaceIdentifier = @"FBSceneManager" (23F77 FrontBoard
             * __DATA_CONST 0xb9c58). Without it the app's FBSWorkspaceScenesClientIdentifier
             * tokenWithIdentity: passes a nil workspace and FBSSceneIdentityToken asserts
             * (app-h84-N-DNS-20261101T023236Z-4dbc26, FrontBoardServices +0x7331c). */
            id identity=[identities identityForIdentifier:identifier workspaceIdentifier:@"FBSceneManager"];
            id spec=[specifications specification];
            id params=[parameters parametersForSpecification:spec];
            if (!signature(params,@selector(settings),"@16@0:8") ||
                !signature(params,@selector(setSettings:),"v24@0:8@16")) {
                if(error)*error=fail(EPROTO,@"Genuine mutable parameters did not supply the pinned settings ABI.");return NO;
            }
            id settings=[[params settings] mutableCopy];
            if (![settings isKindOfClass:NSClassFromString(@"UIMutableApplicationSceneSettings")] ||
                !signature(settings,@selector(setDisplayConfiguration:),"v24@0:8@16") ||
                !signature(settings,@selector(setFrame:),"v48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16") ||
                !signature(settings,@selector(setForeground:),"v20@0:8B16") ||
                !signature(settings,@selector(setOccluded:),"v20@0:8B16")) {
                if(error)*error=fail(EPROTO,@"Genuine mutable legacy settings forwarding ABI unavailable.");return NO;
            }
            /* These values are host state granted against the REAL retained
             * resource lease above. They are not UIApplication state writes.
             * No optional child-process object or launch action is fabricated. */
            [settings setDisplayConfiguration:_sceneDisplay];
            [settings setFrame:[_sceneDisplay bounds]];
            [settings setForeground:YES]; [settings setOccluded:NO];
            /* The name SpringBoard gives an app's scene to keep it by: the folder of what the app stored in it (@SceneStorage, a scene's
             * restoration activity) under Library/Saved Application State. Without one UIKit takes the scene's identifier, which is new at
             * every start here, and never writes its list of the scenes it knows (-[FBSScene(UIApp) isPersistable]). One name for
             * good, for the app under a UI test too; the initialization context says that this scene still stands (initialization.m). */
            if (signature(settings,@selector(setPersistenceIdentifier:),"v24@0:8@16"))
                ((void (*)(id,SEL,id))objc_msgSend)(settings,@selector(setPersistenceIdentifier:),@KEPT_SCENE);
            else fprintf(stderr,"frostline-scene-persistence abi-differs\n");
            /* lab 3 v55 L3-0306: launch foreground-inactive (FL_REASON_START). */
            {   const char *la=getenv("FROSTLINE_SCENE_LAUNCH_ACTIVE");
                if (la && !strcmp(la,"1")) fprintf(stderr,"frostline-scene-launch active-at-create (FROSTLINE_SCENE_LAUNCH_ACTIVE=1)\n");
                else if (!signature(settings,@selector(setDeactivationReasons:),"v24@0:8Q16") ||
                         !signature(settings,@selector(deactivationReasons),"Q16@0:8") ||
                         !signature(NSClassFromString(@"FBSSceneSettingsDiff"),@selector(diffFromSettings:toSettings:),"@32@0:8@16@24"))
                    fprintf(stderr,"frostline-scene-launch abi-differs: active-at-create\n");
                else {
                    [settings setDeactivationReasons:fl_reasons_at_start(questionStands())];
                    _launchDeactivation=[settings deactivationReasons] & FL_REASON_START;
                    fprintf(stderr,"frostline-scene-launch inactive-at-create reasons=0x%llx\n",_launchDeactivation);
                }
            }
            /* lab 2 C98: SpringBoard grants every app scene an interface-orientation mode (UIApplicationSceneSettings
             * interfaceOrientationMode, UIApplicationSceneInterfaceOrientationMode 0/1/2/100); UIKit only drives a rotation
             * request (requestGeometryUpdate, setNeedsUpdateOfSupportedInterfaceOrientations) through its client settings
             * in mode 1 (-[UIScene _canDynamicallySpecifySupportedInterfaceOrientations] is mode == 1, MEASURED by disassembly of
             * 23F77 UIKitCore). Default 1; FROSTLINE_SCENE_ORIENTATION_MODE=<n> overrides; 0 = none (as before C98). */
            {   const char *m=getenv("FROSTLINE_SCENE_ORIENTATION_MODE"); long mode=(m && *m) ? strtol(m,NULL,10) : CV_DEFAULT_ORIENTATION_MODE;
                if (mode && CVRuntimeRotationEnabled() && signature(settings,@selector(setInterfaceOrientationMode:),"v24@0:8q16")) {
                    ((void (*)(id,SEL,long))objc_msgSend)(settings,@selector(setInterfaceOrientationMode:),mode);
                    fprintf(stderr,"frostline-scene-orientation-mode set %ld\n",mode);
                }
            }
            /* canon4.2 fallback (FROSTLINE_SCENE_SAFE_AREA="top,bottom[,landscape_bottom]", runner --scene-safe-area): on a device
             * SpringBoard grants the scene its safe area; here this host is the scene host. The third field is the device
             * profile's safe_area_landscape.bottom (lab 3 v168; default 20 when the portrait bottom is not 0). */
            {   const char *sa=getenv("FROSTLINE_SCENE_SAFE_AREA");
                if (sa && *sa) {
                    double top=-1,bottom=-1,lbottom=-1; SEL set=@selector(setSafeAreaInsetsPortrait:);
                    if (!CVParseSceneSafeArea(sa,&top,&bottom,&lbottom) || top>FL_SCREEN_PT_H/4 || bottom>FL_SCREEN_PT_H/4 ||
                        lbottom>FL_SCREEN_PT_W/4) {
                        if(error)*error=fail(EINVAL,@"FROSTLINE_SCENE_SAFE_AREA must be top,bottom[,landscape_bottom] points.");return NO;
                    }
                    if (!signature(settings,set,"v48@0:8{UIEdgeInsets=dddd}16")) {
                        Method m=class_getInstanceMethod(object_getClass(settings),set);
                        fprintf(stderr,"frostline-scene-safe-area abi-differs encoding=%s\n",m?method_getTypeEncoding(m):"(none)");
                        if(error)*error=fail(EPROTO,@"Scene safe-area settings ABI differs.");return NO;
                    }
                    typedef struct { double top,left,bottom,right; } CVSceneInsets;
                    ((void (*)(id,SEL,CVSceneInsets))objc_msgSend)(settings,set,(CVSceneInsets){top,0,bottom,0});
                    fprintf(stderr,"frostline-scene-safe-area set top=%g bottom=%g\n",top,bottom);
                    CVApplyHomeAffordanceAllowance(settings,lbottom,"create");
                    /* C90: a landscape launch also needs the landscape insets SpringBoard grants: the sensor housing's
                     * inset on both long sides and the home indicator's (iOS 26.5: 20 pt on every Face ID iPhone, Mac). UIKit
                     * reads its bottom from the allowance above (lab 3 v168), the sides from the rotated portrait insets. */
                    if ([self launchOrientation]>=3) {
                        SEL sides[2]={@selector(setSafeAreaInsetsLandscapeLeft:),@selector(setSafeAreaInsetsLandscapeRight:)};
                        for (int k=0;k<2;k++) {
                            if (!signature(settings,sides[k],"v48@0:8{UIEdgeInsets=dddd}16")) {
                                fprintf(stderr,"frostline-scene-safe-area landscape abi-differs %s\n",sel_getName(sides[k]));continue;
                            }
                            ((void (*)(id,SEL,CVSceneInsets))objc_msgSend)(settings,sides[k],FL_SIDE_INSETS(CVSceneInsets,top,lbottom));
                        }
                        fprintf(stderr,"frostline-scene-safe-area landscape left=right=%g bottom=%g\n",top,lbottom);
                    }
                }
            }
            /* lab 3 v47 L3-0270 (FROSTLINE_SCENE_STATUS_BAR_HEIGHT=<pt>, runner --scene-safe-area): SpringBoard also grants every app
             * scene its status bar height (UIMutableApplicationSceneSettings setStatusBarHeight: and
             * setDefaultStatusBarHeight:forOrientation:). Without it -[UIStatusBarManager statusBarFrame] is CGRectZero and
             * every app that lays out under the status bar from it (or from UIApplication statusBarFrame) gets 0
             * (CompatProbe uikit.safe-area-statusbar; Mac iPhone 17 iOS 26.5: 54 pt). A differing ABI is logged, not fatal. */
            {   const char *sbh=getenv("FROSTLINE_SCENE_STATUS_BAR_HEIGHT");
                double height=-1;
                if (sbh && *sbh && sscanf(sbh,"%lf",&height)==1 && height>=0 && height<=FL_SCREEN_PT_H/4) {
                    SEL setH=@selector(setStatusBarHeight:), setD=@selector(setDefaultStatusBarHeight:forOrientation:);
                    BOOL okH=signature(settings,setH,"v24@0:8d16"), okD=signature(settings,setD,"v32@0:8d16q24");
                    if (okH) ((void (*)(id,SEL,double))objc_msgSend)(settings,setH,height);
                    /* UIInterfaceOrientationPortrait 1, PortraitUpsideDown 2 (this host is portrait-only) */
                    if (okD) for (long o=1;o<=(fl_screen_is_pad()?4:2);o++) ((void (*)(id,SEL,double,long))objc_msgSend)(settings,setD,height,o);
                    double back=[settings respondsToSelector:@selector(statusBarHeight)]?((double (*)(id,SEL))objc_msgSend)(settings,@selector(statusBarHeight)):-1;
                    fprintf(stderr,"frostline-scene-status-bar set %g height=%d default=%d readback %g\n",height,okH,okD,back);
                } else if (sbh && *sbh) fprintf(stderr,"frostline-scene-status-bar ignored '%s'\n",sbh);
            }
            /* canon4.3 (FROSTLINE_SCENE_CORNER_RADIUS=<pt>, runner --scene-corner-radius): on a device SpringBoard grants
             * the scene its display corner radius (BaseBoard BSCornerRadiusConfiguration); Liquid Glass bars and
             * platters are laid out concentric with it. iPhone 17: DeviceCornerRadius 62 (capabilities.plist). */
            {   const char *cr=getenv("FROSTLINE_SCENE_CORNER_RADIUS");
                if (cr && *cr) {
                    double radius=-1; SEL set=@selector(setCornerRadiusConfiguration:); Class conf=NSClassFromString(@"BSCornerRadiusConfiguration");
                    if (sscanf(cr,"%lf",&radius)!=1 || radius<0 || radius>FL_SCREEN_PT_W/2) {
                        if(error)*error=fail(EINVAL,@"FROSTLINE_SCENE_CORNER_RADIUS must be points.");return NO;
                    }
                    Method init=conf?class_getInstanceMethod(conf,@selector(initWithCornerRadius:)):NULL;
                    if (!signature(settings,set,"v24@0:8@16") || !init || strcmp(method_getTypeEncoding(init),"@24@0:8d16")) {
                        fprintf(stderr,"frostline-scene-corner-radius abi-differs init=%s\n",init?method_getTypeEncoding(init):"(none)");
                        if(error)*error=fail(EPROTO,@"Scene corner-radius settings ABI differs.");return NO;
                    }
                    id value=((id (*)(id,SEL,double))objc_msgSend)([conf alloc],@selector(initWithCornerRadius:),radius);
                    ((void (*)(id,SEL,id))objc_msgSend)(settings,set,value);
                    fprintf(stderr,"frostline-scene-corner-radius set %g\n",radius);
                }
            }
            /* lab 3 v189 posture P3 (FROSTLINE_SCENE_REGIONS="kind:x,y,w,h[;kind:x,y,w,h]", runner --scene-regions / --posture half).
             * Checked here, sent as the first settings UPDATE once the scene is up (applyPendingSceneRegions): UIKit's region client
             * reads regions only from a settings diff (MEASURED 27.2 probe: regions in the initial settings reach the app's
             * UIApplicationSceneSettings, 2 of 2, but -[UIView _sceneRegionsWithTypes:] returns 0). */
            {   const char *rg=getenv("FROSTLINE_SCENE_REGIONS");
                /* lab 3 v190: the scene declares the region extension (as a device's scene host does for a 27.1+ app), so the
                 * client FBSScene installs _UISceneRegionClientComponent; without it -[UIView _sceneRegionsWithTypes:] stays empty. */
                if ((rg && *rg) || fl_screens(NULL)) {   /* a phone with two screens may be half folded at any time */
                    int added=CVAddSceneExtension(settings,CVRegionExtension);
                    if (fl_screens(NULL)) CVAddSceneExtension(settings,CVHingeExtension);   /* the app can ask for the hinge (hingeAsked) */
                    id names=[settings respondsToSelector:NSSelectorFromString(@"_sceneExtensionNames")]?[settings valueForKey:@"_sceneExtensionNames"]:nil;
                    fprintf(stderr,"frostline-scene-regions extension %s (settings extensions: %s)\n",added==1?"added":added==0?"present":"abi-differs",
                            [[[names description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String]);
                }
                if (rg && *rg) {
                    NSError *regionError=nil;
                    if (CVSceneRegionsFromSpec(@(rg),&regionError)) _regionsPending=@(rg);
                    else if (regionError.code==EINVAL) { if(error)*error=regionError;return NO; }
                    else fprintf(stderr,"frostline-scene-regions abi-differs: %s\n",regionError.localizedDescription.UTF8String);
                }
            }
            if (fl_screens(NULL)) {   /* a phone with two screens: the grants above are the first screen's, this scene is on the lit one */
                CVGrantScreen(settings,_sceneScreen);
                CVStandOnScreen(settings,_sceneScreen,[self launchOrientation],NO,nil);
                _screenPending=YES; _regionsPending=nil;   /* the app reads regions from an update alone (above): those of the posture then */
            }
            /* lab 2 glass phase K (P80): FROSTLINE_SCENE_USER_INTERFACE_STYLE=light|dark (runner --user-interface-style). On a
             * device and in the simulator SpringBoard grants every app scene its appearance in the scene settings
             * (UIMutableApplicationSceneSettings setUserInterfaceStyle:, 1 light / 2 dark); `simctl ui appearance` and
             * Settings > Display change SpringBoard's value, which it forwards there. This host is the scene host. */
            {   const char *ui=getenv("FROSTLINE_SCENE_USER_INTERFACE_STYLE");
                if (ui && *ui) {
                    long style=!strcmp(ui,"light")?1:!strcmp(ui,"dark")?2:-1; SEL set=@selector(setUserInterfaceStyle:);
                    if (style<0) { if(error)*error=fail(EINVAL,@"FROSTLINE_SCENE_USER_INTERFACE_STYLE must be light or dark.");return NO; }
                    if (!signature(settings,set,"v24@0:8q16")) {
                        Method m=class_getInstanceMethod(object_getClass(settings),set);
                        fprintf(stderr,"frostline-scene-ui-style abi-differs encoding=%s\n",m?method_getTypeEncoding(m):"(none)");
                        if(error)*error=fail(EPROTO,@"Scene user-interface-style settings ABI differs.");return NO;
                    }
                    ((void (*)(id,SEL,long))objc_msgSend)(settings,set,style);
                    long back=[settings respondsToSelector:@selector(userInterfaceStyle)]?((long (*)(id,SEL))objc_msgSend)(settings,@selector(userInterfaceStyle)):-1;
                    fprintf(stderr,"frostline-scene-ui-style set %ld readback %ld\n",style,back);
                }
            }
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
            /* NEW owned policy only: orientation 1 on these NEW mutable host
             * settings before the immutable copy and scene freeze. No UIApplication
             * or lifecycle state is written. */
            if (_ownedPortrait) {
                NSError *orientationError=[self ownedPortraitOrientation:settings];
                if (orientationError) { if(error)*error=orientationError;return NO; }
            }
#endif
            [params setSettings:settings];
            return [self bindInitialIdentity:identity parameters:[params copy] error:error];
        } @catch(NSException *exception) {
            if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Genuine minimal scene factory raised %@.",exception.name]);return NO;
        }
    }
}
- (BOOL)bindInitialIdentity:(id)identity parameters:(id)parameters error:(NSError **)error {
    @synchronized(self) {
        if (_connection || _identity) {
            if (error) *error=fail(EBUSY,@"Bind exactly once before connection configuration.");return NO;
        }
        if (![self resources:error]) return NO;
        Class immutable=NSClassFromString(@"FBSSceneParameters");
        if (![identity isKindOfClass:NSClassFromString(@"FBSSceneIdentity")] ||
            !signature(identity,@selector(isValid),"B16@0:8") || ![identity isValid] ||
            object_getClass(parameters)!=immutable ||
            !signature(parameters,@selector(specification),"@16@0:8") ||
            !signature(parameters,@selector(settings),"@16@0:8") ||
            !signature(parameters,@selector(clientSettings),"@16@0:8")) {
            if(error)*error=fail(EPROTO,@"A valid genuine identity and immutable FBSSceneParameters required.");return NO;
        }
        id spec=[parameters specification], settings=[parameters settings];
        if (object_getClass(spec)!=NSClassFromString(@"UIApplicationSceneSpecification") ||
            ![settings isKindOfClass:NSClassFromString(@"UIApplicationSceneSettings")] ||
            ![parameters clientSettings] ||
            !signature(settings,@selector(displayConfiguration),"@16@0:8") ||
            !signature(settings,@selector(frame),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8") ||
            !signature(settings,@selector(isForeground),"B16@0:8") ||
            !signature(settings,@selector(isOccluded),"B16@0:8") ||
            ![[settings displayConfiguration] isEqual:_sceneDisplay] || ![settings isForeground] || [settings isOccluded] ||
            !CGRectEqualToRect([settings frame],[_sceneDisplay bounds])) {
            if(error)*error=fail(ENOTSUP,@"Legacy UIKit specification, real display, owned-geometry foreground nonoccluded settings required.");return NO;
        }
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
        if (_ownedPortrait) {
            CGSize pixels=[_sceneDisplay bounds].size; CGRect want=CGRectMake(0,0,pixels.width,pixels.height);   /* lab 3 v126: points */
            id<CVPinnedOwnedPortraitSettings> frozen=settings;
            if (!_orientationProof ||
                !ownedFBSDispatch(settings,@selector(interfaceOrientation),"q16@0:8",0x213f8,NULL) ||
                !ownedFBSDispatch(settings,@selector(bounds),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8",0x21990,NULL) ||
                [frozen interfaceOrientation]!=[self launchOrientation] ||
                !(CGRectEqualToRect([frozen bounds],want) ||
                  ([self launchOrientation]>=3 && CGRectEqualToRect([frozen bounds],CGRectMake(0,0,want.size.height,want.size.width))))) {
                if(error)*error=fail(ENOTSUP,@"Immutable owned settings must read back the launch orientation and full-display bounds.");return NO;
            }
        }
#endif
        /* Identity is copied to freeze mutable subclasses. Settings are owned
         * by an immutable parameters instance. No state is inferred in the app. */
        _identity=[identity copy]; _parameters=[parameters copy];
        _clientSettings=[[parameters clientSettings] copy]; _phase=@"initial-scene-bound"; [self screenAsked];
        _sceneSettings=settings;
        [self record:@{@"event":@"host-record-bound",@"scene_delivered":@NO}];
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
        if (_ownedPortrait) [self record:@{@"event":@"owned-portrait-orientation-bound",@"proof":_orientationProof,
            @"immutable_readback_orientation":@([self launchOrientation]),@"springboard_parity":@NO,@"attachment_supported":@NO}];
#endif
        /* lab 2 C184: a scene bound with its own launch orientation tells the touch injector at once (C98's rotations do the same) */
        if (fl_screens(NULL) || (_launchOrientationOverride>=1 && _launchOrientationOverride<=4)) {   /* or on a screen that lies on its side */
            atomic_store(&cv_live_scene_orientation,[self launchOrientation]);
            fprintf(stderr,"frostline-scene-orientation scene-override %ld\n",[self launchOrientation]);
        }
        return YES;
    }
}
- (BOOL)configureAcceptedConnection:(id)connection error:(NSError **)error {
    @synchronized(self) {
        if (![self resources:error]) return NO;
        if (_connection || !_identity ||
            ![connection isKindOfClass:NSClassFromString(@"BSServiceConnection")] ||
            ![peerAudit(connection) isEqual:_audit] ||
            !signature(connection,@selector(configureConnection:),"v24@0:8@?16")) {
            if(error)*error=fail(EACCES,@"One authenticated child and complete resource-bound scene required.");return NO;
        }
        Class spec=NSClassFromString(@"FBSWorkspaceServiceSpecification"), queue=NSClassFromString(@"BSServiceDispatchQueue");
        if (!signature(spec,@selector(interface),"@16@0:8") ||
            !signature(queue,@selector(queueWithName:),"@24@0:8@16")) {
            if(error)*error=fail(EPROTO,@"Host interface/queue ABI differs.");return NO;
        }
        id interface=[spec interface]; _queue=[queue queueWithName:@"linux-owned-frontboard-host-scene"];
        if (!interface || !_queue) {if(error)*error=fail(EPROTO,@"Genuine interface/queue unavailable.");return NO;}
        NSDictionary *incoming=incomingSchema(interface,error);
        if (!incoming) return NO;
        __block BOOL configured=NO;
        __weak CVFrontBoardHostScene *weakSelf=self;
        [connection configureConnection:^(id configuration) {
            if (!signature(configuration,@selector(setInterface:),"v24@0:8@16") ||
                !signature(configuration,@selector(setInterfaceTarget:),"v24@0:8@16") ||
                !signature(configuration,@selector(setQueue:),"v24@0:8@16") ||
                !signature(configuration,@selector(setInvalidationHandler:),"v24@0:8@?16") ||
                !signature(configuration,@selector(setInterruptionHandler:),"v24@0:8@?16") ||
                !signature(configuration,@selector(setMessageHandler:),"v24@0:8@?16") ||
                !pinnedRole(configuration,"_BSServiceConnectionConfiguration")) return;
            /* Interface and queue still define the peer protocol and remoteTarget.
             * The message handler replaces default incoming dispatch (BS 0x20b8c)
             * for every enumerated submessage; the interface target is unreached. */
            [configuration setInterface:interface]; [configuration setInterfaceTarget:self];
            [configuration setQueue:self->_queue];
            [configuration setMessageHandler:^(id invalidatable, id message){(void)invalidatable;[weakSelf receiveIncomingMessage:message];}];
            [configuration setInvalidationHandler:^(id c){(void)c;[weakSelf invalidate];}];
            [configuration setInterruptionHandler:^(id c){(void)c;[weakSelf invalidate];}];
            configured=YES;
        }];
        if (!configured) {if(error)*error=fail(EPROTO,@"Configuration block not synchronous or wrong ABI.");return NO;}
        _connection=connection; _incoming=incoming; _phase=@"connection-configured";
        [self record:@{@"event":@"connection-configured",@"activation_owned_by_caller":@YES,@"typed_message_adapter":@YES}];return YES;
    }
}
/* Under the host monitor. */
- (void)refillRequestBudget {
    uint64_t now=hostNowNS();
    if (!_callRefillNS) { _callRefillNS=now; _callTokens=CV_HOST_REQUEST_BURST; return; }
    double add=(double)(now-_callRefillNS)/((double)CV_HOST_REQUEST_REFILL_MS*1e6);
    _callRefillNS=now; _callTokens+=add; if (_callTokens>CV_HOST_REQUEST_BURST) _callTokens=CV_HOST_REQUEST_BURST;
    if (_callThrottled && _callTokens>=CV_HOST_REQUEST_RESUME) {
        _callThrottled=NO;
        fprintf(stderr,"frostline-host-request recovered calls=%lu over_budget=%lu episode=%lu samples_paced=%lu tokens=%.1f\n",
            (unsigned long)_calls,(unsigned long)_callsOverBudget,(unsigned long)_throttleEpisodes,(unsigned long)_samplesThrottled,_callTokens);
        [self record:@{@"event":@"host-request-recovered",@"calls":@(_calls),@"over_budget":@(_callsOverBudget),
            @"episode":@(_throttleEpisodes),@"samples_paced":@(_samplesThrottled),@"tokens":@((int)_callTokens)}];
    }
}
- (NSError *)callError {
    Class cls=NSClassFromString(@"BSServiceConnection");
    if (_closed || !_connection || !signature(cls,@selector(currentContext),"@16@0:8") ||
        ![peerAudit([cls currentContext]) isEqual:_audit]) return fail(EACCES,@"Current genuine BS caller is not the owned child.");
    ++_calls;
    /* Budget, not a bound: the audited request is still processed (so retained
     * settings stay exact); an empty bucket only applies back-pressure to the
     * hosted-frame clock until it refills. */
    [self refillRequestBudget];
    if (!(_calls%16)) fprintf(stderr,"frostline-host-request calls=%lu tokens=%.1f over_budget=%lu throttled=%d episodes=%lu samples_paced=%lu\n",
        (unsigned long)_calls,_callTokens,(unsigned long)_callsOverBudget,(int)_callThrottled,(unsigned long)_throttleEpisodes,(unsigned long)_samplesThrottled);
    if (_callTokens>=1.0) _callTokens-=1.0;
    else {
        _callsOverBudget++;
        if (!_callThrottled) {
            _callThrottled=YES; _throttleEpisodes++;
            fprintf(stderr,"frostline-host-request throttled calls=%lu over_budget=%lu episode=%lu\n",
                (unsigned long)_calls,(unsigned long)_callsOverBudget,(unsigned long)_throttleEpisodes);
            [self record:@{@"event":@"host-request-throttled",@"calls":@(_calls),@"over_budget":@(_callsOverBudget),
                @"episode":@(_throttleEpisodes),@"burst":@(CV_HOST_REQUEST_BURST),@"refill_ms":@(CV_HOST_REQUEST_REFILL_MS),
                @"resume_tokens":@(CV_HOST_REQUEST_RESUME)}];
        }
    }
    NSError *error=nil; if (![self resources:&error]) return error ?: fail(ENODEV,@"Owned display-resource reservation is no longer available.");
    return nil;
}
/* callError ran exactly once at message entry, in its own monitor section. If the
 * host closed before this section, report the same EACCES callError would. */
- (NSError *)liveCallError:(NSError *)callError {
    if (callError) return callError;
    return (_closed || !_connection) ? fail(EACCES,@"Current genuine BS caller is not the owned child.") : nil;
}
- (void)handshakeWithRemnants:(id)remnants callError:(NSError *)callError {
    id connection=nil,identity=nil,parameters=nil;
    @synchronized(self) {
        NSError *error=[self liveCallError:callError];
        if (!error && (_handshake || (remnants && (![remnants isKindOfClass:[NSSet class]] || [remnants count]))))
            error=fail(ENOTSUP,@"Fresh one-scene host accepts one empty/nil remnant handshake only.");
        if (error) { [self record:@{@"event":@"handshake-refused",@"error":error.localizedDescription}];[self invalidate];return; }
        _handshake=YES; _phase=@"workspace-handshake-received";
        [self record:@{@"event":@"handshake-received",@"remnants_empty":@YES,@"scene_delivered":@NO}];
        connection=_connection;identity=_identity;parameters=_parameters;
    }
    /* Genuine synchronous remote-target/oneway callouts can reenter. No host
     * or listener monitor spans these callouts. Current caller was validated
     * while still in the original BS invocation; resources recheck below. */
    if (!signature(connection,@selector(remoteTarget),"@16@0:8")) { [self invalidate];return; }
    id<CVPinnedSceneReceiver> remote=[connection remoteTarget];
    if (!remote) { [self record:@{@"event":@"create-refused",@"error":@"No genuine remote target."}];[self invalidate];return; }
    @synchronized(self) {
        NSError *error=nil;
        if (![self resources:&error]) { [self invalidate];return; }
        _createSent=YES; _phase=@"create-sent"; _createNS=hostNowNS();
        [self record:@{@"event":@"host-create-callout-begin",@"scene_delivered":@NO}];
    }
    __weak CVFrontBoardHostScene *weakSelf=self;
    [remote createSceneWithIdentity:identity parameters:parameters transitionContext:nil completion:^(NSError *clientError) {
        CVFrontBoardHostScene *owner=weakSelf; if (!owner) return;
        @synchronized(owner) {
            if (owner->_closed) return;
            NSError *resourceError=nil; BOOL live=[owner resources:&resourceError];
            owner->_phase=(clientError || !live)?@"create-failed":@"client-create-completed";
            if (!clientError && live) [owner armLaunchActivation:CV_LAUNCH_ACTIVATE_FALLBACK_S why:@"fallback-after-create"];
            [owner record:@{@"event":@"client-create-completion",@"client_error":clientError.localizedDescription ?: [NSNull null],
                @"resource_live":@(live),@"resource_error":resourceError.localizedDescription ?: [NSNull null]}];
        }
    }];
    [self record:@{@"event":@"host-create-callout-returned",@"scene_delivered":@NO,
        @"scope_note":@"One-way secure-coder send returned; actual app creation requires client evidence."}];
}
/* lab 3 v55 L3-0306: launch activation (FL_REASON_START). Under the monitor: schedule the clear on the
 * host's BS queue. The earlier schedule wins; a later one only runs if none has fired (launchActivate is idempotent). */
- (void)armLaunchActivation:(double)seconds why:(NSString *)why {
    if (!_launchDeactivation || _launchActivated || _closed || !_queue ||
        !signature(_queue,@selector(performAfter:withBlock:),"v32@0:8d16@?24")) return;
    if (seconds<CV_LAUNCH_ACTIVATE_FALLBACK_S) _launchActivationArmed=YES;
    __weak CVFrontBoardHostScene *weakSelf=self;
    [_queue performAfter:seconds withBlock:^{ [weakSelf launchActivate:why]; }];
}
/* After an accepted client settings diff: the first one whose client settings carry a layer is the app's first commit. */
- (void)launchActivationAfterDiff {
    @synchronized(self) {
        if (!_launchDeactivation || _launchActivated || _launchActivationArmed || _closed || !_clientSettings) return;
        NSError *e=nil; NSArray *layers=CVClientSettingsReadLayers(_clientSettings,&e);
        if (e || ![layers isKindOfClass:[NSArray class]] || !layers.count) return;
        [self armLaunchActivation:CV_LAUNCH_ACTIVATE_AFTER_COMMIT_S why:@"after-first-commit"];
    }
}
/* A question of the system waits until the app was told that it is active (arm-display/system_alert.m). */
- (BOOL)isStarting { @synchronized(self) { return _launchDeactivation && !_launchTold && !_closed; } }
- (void)launchTold {
    @synchronized(self) { _launchTold=YES; }
    void (*over)(void)=(void (*)(void))dlsym(RTLD_DEFAULT,"cv_system_alert_start_over");
    if (over) over();
}
- (void)launchActivate:(NSString *)why {
    id connection=nil,identity=nil,settings=nil; uint64_t createNS=0;
    @synchronized(self) {
        if (_closed || _launchActivated || !_launchDeactivation || !_createSent || !_connection || !_identity || !_sceneSettings) return;
        _launchActivated=YES; connection=_connection; identity=_identity; settings=_sceneSettings; createNS=_createNS;
        /* lab 2 t43: C98 keeps a rotated scene's settings in _parameters; diff from the scene's current settings. */
        if ([_parameters respondsToSelector:@selector(settings)] && [_parameters settings]) settings=[_parameters settings];
    }
    Class diffs=NSClassFromString(@"FBSSceneSettingsDiff"); id updated=nil, diff=nil; NSString *refused=nil;
    @try {
        id mutable=[settings mutableCopy];
        if (!signature(mutable,@selector(setDeactivationReasons:),"v24@0:8Q16")) refused=@"settings ABI differs";
        else {
            [mutable setDeactivationReasons:fl_reasons_when_started([settings deactivationReasons],questionStands())];
            updated=[mutable copy]; diff=[diffs diffFromSettings:settings toSettings:updated];
            if (!diff) refused=@"no diff";
        }
    } @catch(NSException *exception) { refused=exception.name ?: @"NSException"; }
    id remote=(!refused && signature(connection,@selector(remoteTarget),"@16@0:8")) ? [connection remoteTarget] : nil;
    if (!refused && (!remote || ![remote respondsToSelector:@selector(sceneID:updateWithSettingsDiff:transitionContext:completion:)])) refused=@"no remote updater";
    double ms=createNS ? (double)(hostNowNS()-createNS)/1e6 : -1;
    if (refused) {
        fprintf(stderr,"frostline-scene-launch activate-refused why=%s error=%s\n",why.UTF8String,refused.UTF8String);
        [self record:@{@"event":@"launch-activation-refused",@"why":why,@"error":refused}];[self launchTold];return;
    }
    @synchronized(self) {
        _sceneSettings=updated;
        id mp=[_parameters mutableCopy];   /* lab 2 t43: keep _parameters' settings in step (C98 rotates from them) */
        if ([mp respondsToSelector:@selector(setSettings:)]) { ((void (*)(id,SEL,id))objc_msgSend)(mp,@selector(setSettings:),updated); _parameters=[mp copy]; }
    }
    __weak CVFrontBoardHostScene *weakSelf=self;
    [(id<CVPinnedSceneSettingsUpdater>)remote sceneID:identity updateWithSettingsDiff:diff transitionContext:nil completion:^(NSError *error) {
        fprintf(stderr,"frostline-scene-launch activate-completion error=%s\n",error ? error.localizedDescription.UTF8String : "none");
        CVFrontBoardHostScene *owner=weakSelf;
        if (owner) [owner record:@{@"event":@"launch-activation-completion",@"error":error.localizedDescription ?: [NSNull null]}];
        [owner launchTold];   /* only now: a question that follows the update at once is one word to UIKit with it, and the app hears neither */
    }];
    fprintf(stderr,"frostline-scene-launch activate-sent why=%s ms_after_create=%.1f reasons=0x%llx->0x%llx\n",why.UTF8String,ms,
        [settings deactivationReasons],[updated deactivationReasons]);
    [self record:@{@"event":@"launch-activation-sent",@"why":why,@"ms_after_create":@(ms)}];
}
/* lab 2 C106: the host's Home / go-to-background action. SpringBoard backgrounds an application by updating its scene's
 * settings to foreground NO (UIKit then moves the scene, and a legacy app's UIApplication, to the background); bringing it
 * back is the reverse diff. Same workspace connection, identity and settings chain as the launch activation and C98. */
/* the settings this scene has now, for a sheet of the system above it (arm-display/system_sheet.h) */
- (id)currentSceneSettings {
    @synchronized(self) {
        if (_closed || !_createSent || !_sceneSettings) return nil;
        return ([_parameters respondsToSelector:@selector(settings)] && [_parameters settings]) ? [_parameters settings] : _sceneSettings;
    }
}
- (int)setSceneForeground:(BOOL)foreground why:(NSString *)why {
    id connection=nil,identity=nil,settings=nil;
    @synchronized(self) {
        if (_closed || !_createSent || !_connection || !_identity || !_sceneSettings) return EAGAIN;
        connection=_connection; identity=_identity; settings=_sceneSettings;
        if ([_parameters respondsToSelector:@selector(settings)] && [_parameters settings]) settings=[_parameters settings];
    }
    if (!signature(settings,@selector(isForeground),"B16@0:8")) return EPROTO;
    if ((BOOL)((BOOL (*)(id,SEL))objc_msgSend)(settings,@selector(isForeground))==foreground) {
        fprintf(stderr,"frostline-scene-home foreground=%d why=%s: no change\n",foreground,why.UTF8String);return 0;
    }
    Class diffs=NSClassFromString(@"FBSSceneSettingsDiff"); id updated=nil, diff=nil; NSString *refused=nil;
    @try {
        id mutable=[settings mutableCopy];
        if (!signature(mutable,@selector(setForeground:),"v20@0:8B16")) refused=@"settings ABI differs";
        else {
            [mutable setForeground:foreground];
            updated=[mutable copy]; diff=[diffs diffFromSettings:settings toSettings:updated];
            if (!diff) refused=@"no diff";
        }
    } @catch(NSException *exception) { refused=exception.name ?: @"NSException"; }
    id remote=(!refused && signature(connection,@selector(remoteTarget),"@16@0:8")) ? [connection remoteTarget] : nil;
    if (!refused && (!remote || ![remote respondsToSelector:@selector(sceneID:updateWithSettingsDiff:transitionContext:completion:)])) refused=@"no remote updater";
    if (refused) {
        fprintf(stderr,"frostline-scene-home refused foreground=%d why=%s error=%s\n",foreground,why.UTF8String,refused.UTF8String);
        return EPROTO;
    }
    @synchronized(self) {
        _sceneSettings=updated;
        id mp=[_parameters mutableCopy];
        if ([mp respondsToSelector:@selector(setSettings:)]) { ((void (*)(id,SEL,id))objc_msgSend)(mp,@selector(setSettings:),updated); _parameters=[mp copy]; }
    }
    __weak CVFrontBoardHostScene *weakSelf=self;
    [(id<CVPinnedSceneSettingsUpdater>)remote sceneID:identity updateWithSettingsDiff:diff transitionContext:nil completion:^(NSError *error) {
        fprintf(stderr,"frostline-scene-home completion foreground=%d error=%s\n",foreground,error ? error.localizedDescription.UTF8String : "none");
        CVFrontBoardHostScene *owner=weakSelf;
        if (owner) [owner record:@{@"event":@"scene-home-completion",@"foreground":@(foreground),@"error":error.localizedDescription ?: [NSNull null]}];
    }];
    fprintf(stderr,"frostline-scene-home sent foreground=%d why=%s\n",foreground,why.UTF8String);
    [self record:@{@"event":@"scene-home-sent",@"foreground":@(foreground),@"why":why ?: @""}];
    return 0;
}
/* lab 2 t120: SpringBoard deactivates the frontmost application's scene while it presents a system alert (a CFUserNotification,
 * tccd's permission prompt): the scene settings gain a deactivation reason (UIApplicationSceneDeactivationReason systemModalAlert,
 * 12, in 23F77's reason table) and lose it when the alert goes. The app sees foreground-inactive (willResignActive / sceneWill-
 * ResignActive) and UIKit suppresses its keyboard meanwhile (the reason is outside UIApplicationSceneDeactivationReasonMask-
 * LessKeyboardSuppression): on Apple's simulator XCTest reports the app's keyboard keys not hittable under such an alert while
 * the app's own buttons stay hittable (MEASURED, board v2 Ice Cubes 00-first). Same settings-diff path as C106. */
- (int)setDeactivationReasons:(unsigned long long)mask on:(BOOL)on why:(NSString *)why {
    id connection=nil,identity=nil,settings=nil;
    @synchronized(self) {
        if (_closed || !_createSent || !_connection || !_identity || !_sceneSettings) return EAGAIN;
        connection=_connection; identity=_identity; settings=_sceneSettings;
        if ([_parameters respondsToSelector:@selector(settings)] && [_parameters settings]) settings=[_parameters settings];
    }
    if (!signature(settings,@selector(deactivationReasons),"Q16@0:8")) return EPROTO;
    unsigned long long was=[settings deactivationReasons], want=on ? (was|mask) : (was&~mask);
    if (want==was) { fprintf(stderr,"frostline-scene-deactivation reasons=0x%llx why=%s: no change\n",was,why.UTF8String); return 0; }
    Class diffs=NSClassFromString(@"FBSSceneSettingsDiff"); id updated=nil, diff=nil; NSString *refused=nil;
    @try {
        id mutable=[settings mutableCopy];
        if (!signature(mutable,@selector(setDeactivationReasons:),"v24@0:8Q16")) refused=@"settings ABI differs";
        else {
            [mutable setDeactivationReasons:want];
            updated=[mutable copy]; diff=[diffs diffFromSettings:settings toSettings:updated];
            if (!diff) refused=@"no diff";
        }
    } @catch(NSException *exception) { refused=exception.name ?: @"NSException"; }
    id remote=(!refused && signature(connection,@selector(remoteTarget),"@16@0:8")) ? [connection remoteTarget] : nil;
    if (!refused && (!remote || ![remote respondsToSelector:@selector(sceneID:updateWithSettingsDiff:transitionContext:completion:)])) refused=@"no remote updater";
    if (refused) {
        fprintf(stderr,"frostline-scene-deactivation refused why=%s error=%s\n",why.UTF8String,refused.UTF8String);
        return EPROTO;
    }
    @synchronized(self) {
        _sceneSettings=updated;
        id mp=[_parameters mutableCopy];
        if ([mp respondsToSelector:@selector(setSettings:)]) { ((void (*)(id,SEL,id))objc_msgSend)(mp,@selector(setSettings:),updated); _parameters=[mp copy]; }
    }
    [(id<CVPinnedSceneSettingsUpdater>)remote sceneID:identity updateWithSettingsDiff:diff transitionContext:nil completion:^(NSError *error) {
        if (error) fprintf(stderr,"frostline-scene-deactivation completion error=%s\n",error.localizedDescription.UTF8String);
    }];
    fprintf(stderr,"frostline-scene-deactivation sent reasons=0x%llx->0x%llx why=%s\n",was,want,why.UTF8String);
    [self record:@{@"event":@"scene-deactivation-sent",@"reasons":@(want),@"why":why ?: @""}];
    return 0;
}
/* lab 2 C18: FrontBoard's open of a URL whose handler is the already-running application: SpringBoard sends the scene a
 * UIOpenURLAction (UIKit then calls scene:openURLContexts: / application:openURL:options:). Same workspace connection and
 * scene identity the host created; the action is the genuine class, built from the URL alone. */
- (int)deliverOpenURL:(NSURL *)url {
    id connection=nil,identity=nil;
    @synchronized(self) {
        if (_closed || !_createSent || !_connection || !_identity) return EAGAIN;
        connection=_connection; identity=_identity;
    }
    if (!url || !signature(connection,@selector(remoteTarget),"@16@0:8")) return EPROTO;
    id remote=[connection remoteTarget];
    if (!remote || ![remote respondsToSelector:@selector(sceneID:sendActions:toExtension:completion:)]) return EPROTO;
    id action=nil; NSString *kind=nil;
    Class uiAction=NSClassFromString(@"UIOpenURLAction"), uisAction=NSClassFromString(@"UISOpenURLAction");
    if (uiAction && [uiAction instancesRespondToSelector:@selector(initWithURL:openURLOptions:workspaceOriginatingProcess:responder:)]) {
        action=[(id<CVPinnedOpenURLAction>)[uiAction alloc] initWithURL:url openURLOptions:nil workspaceOriginatingProcess:nil responder:nil];
        kind=@"UIOpenURLAction";
    }
    if (!action && uisAction && [uisAction instancesRespondToSelector:@selector(initWithURL:)]) {
        action=[(id<CVPinnedOpenURLAction>)[uisAction alloc] initWithURL:url]; kind=@"UISOpenURLAction";
    }
    if (!action) return ENOSYS;
    __weak CVFrontBoardHostScene *weakSelf=self;
    [(id<CVPinnedSceneActionSender>)remote sceneID:identity sendActions:[NSSet setWithObject:action] toExtension:nil
        completion:^(NSError *error) {
            CVFrontBoardHostScene *owner=weakSelf;
            if (owner) [owner record:@{@"event":@"open-url-action-completion",@"error":error.localizedDescription ?: [NSNull null]}];
        }];
    [self record:@{@"event":@"open-url-action-sent",@"action_class":kind,@"scheme":url.scheme ?: [NSNull null]}];
    return 0;
}
/* lab 2 C51: SpringBoard sends user-notification actions to a running app's scene the same way (UNSApplicationLauncher:
 * UIWillPresentNotificationAction, UINotificationResponseAction). */
- (int)deliverActions:(NSSet *)actions {
    id connection=nil,identity=nil;
    @synchronized(self) {
        if (_closed || !_createSent || !_connection || !_identity) return EAGAIN;
        connection=_connection; identity=_identity;
    }
    if (!actions.count || !signature(connection,@selector(remoteTarget),"@16@0:8")) return EPROTO;
    id remote=[connection remoteTarget];
    if (!remote || ![remote respondsToSelector:@selector(sceneID:sendActions:toExtension:completion:)]) return EPROTO;
    NSMutableArray *kinds=[NSMutableArray array]; for (id a in actions) [kinds addObject:NSStringFromClass([a class]) ?: @"?"];
    __weak CVFrontBoardHostScene *weakSelf=self;
    [(id<CVPinnedSceneActionSender>)remote sceneID:identity sendActions:actions toExtension:nil completion:^(NSError *error) {
        CVFrontBoardHostScene *owner=weakSelf;
        if (owner) [owner record:@{@"event":@"scene-actions-completion",@"error":error.localizedDescription ?: [NSNull null]}];
    }];
    [self record:@{@"event":@"scene-actions-sent",@"classes":kinds}];
    return 0;
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* lab 2 C170 (from C98): C90's landscape insets on settings turned to a landscape orientation, if the launch did not grant them */
static void CVApplyLandscapeInsets(id next, long want) {
    if (want<3) return;
    const char *sa=getenv("FROSTLINE_SCENE_SAFE_AREA"); double top=-1,bottom=-1,lbottom=-1;
    if (CVScreenOf(next)) return;   /* a phone with two screens: the settings carry all four since the scene came to its screen */
    if (sa && CVParseSceneSafeArea(sa,&top,&bottom,&lbottom)) {
        typedef struct { double top,left,bottom,right; } CVSceneInsets;
        SEL sides[2]={@selector(setSafeAreaInsetsLandscapeLeft:),@selector(setSafeAreaInsetsLandscapeRight:)};
        for (int k=0;k<2;k++) if (signature(next,sides[k],"v48@0:8{UIEdgeInsets=dddd}16"))
            ((void (*)(id,SEL,CVSceneInsets))objc_msgSend)(next,sides[k],FL_SIDE_INSETS(CVSceneInsets,top,lbottom));
        CVApplyHomeAffordanceAllowance(next,lbottom,"rotation");
    }
}
/* lab 2 C170 (from C98): send changed scene settings as a settings diff on the scene's workspace connection, keep them as the
 * scene's (the compositor rotates from them) and, for an interface orientation, publish it to the touch injector. */
- (BOOL)sendSceneSettings:(id)next base:(id)settings parameters:(id)params connection:(id)connection identity:(id)identity
              orientation:(long)want tag:(const char *)tag {
    return [self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:want
                               tag:tag completion:nil];
}
/* lab 2 t137: the same, and `done` runs with the app's answer to the diff (nil error = the client applied it) */
- (BOOL)sendSceneSettings:(id)next base:(id)settings parameters:(id)params connection:(id)connection identity:(id)identity
              orientation:(long)want tag:(const char *)tag completion:(void (^_Nullable)(NSError *_Nullable error))done {
    id frozen=[next copy];
    Class diffClass=NSClassFromString(@"FBSSceneSettingsDiff");
    id diff=[diffClass respondsToSelector:@selector(diffFromSettings:toSettings:)] ?
        ((id (*)(id,SEL,id,id))objc_msgSend)(diffClass,@selector(diffFromSettings:toSettings:),settings,frozen) : nil;
    id mutableParams=[params mutableCopy];
    if (!diff || !frozen || ![mutableParams respondsToSelector:@selector(setSettings:)]) {
        fprintf(stderr,"frostline-scene-%s refused: no diff/parameters\n",tag);return NO;
    }
    ((void (*)(id,SEL,id))objc_msgSend)(mutableParams,@selector(setSettings:),frozen);
    id nextParams=[mutableParams copy];
    if (!signature(connection,@selector(remoteTarget),"@16@0:8")) return NO;
    id remote=[connection remoteTarget];
    SEL update=@selector(sceneID:updateWithSettingsDiff:transitionContext:completion:);
    if (!remote || ![remote respondsToSelector:update]) { fprintf(stderr,"frostline-scene-%s refused: no remote update\n",tag);return NO; }
    @synchronized(self) {
        if (_closed || _parameters!=params) return NO;   /* a concurrent change won; the next diff re-evaluates */
        [self ownedBeginUpdate];
        const fl_screen_row *on=CVScreenOf(frozen);
        if (on && _ownedAuthority) cv_owned_scene_screen(_ownedAuthority,(uint32_t)on->w,(uint32_t)on->h);
        _parameters=nextParams; _sceneSettings=frozen;   /* lab 2 t43: L3-0306's activation diffs from these */
    }
    if (want) atomic_store(&cv_live_scene_orientation,want);
    __weak CVFrontBoardHostScene *weakSelf=self;
    NSString *event=[NSString stringWithFormat:@"scene-%s-completion",tag];
    ((void (*)(id,SEL,id,id,id,id))objc_msgSend)(remote,update,identity,diff,nil,^(NSError *error) {
        CVFrontBoardHostScene *owner=weakSelf;
        const BOOL quiet=!error && !strcmp(tag,"hinge");   /* it moves 30 times a second */
        if (!quiet) fprintf(stderr,"frostline-scene-%s update-completion orientation=%ld error=%s\n",tag,want,
            error ? error.localizedDescription.UTF8String : "none");
        if (!error && want && cv_uis_orientation_changed) cv_uis_orientation_changed(want);   /* #2606 */
        if (owner && !quiet) [owner record:@{@"event":event,@"orientation":@(want),@"error":error.localizedDescription ?: [NSNull null]}];
        if (done) done(error);
    });
    return YES;
}
/* lab 2 C170: the interface follows the device orientation. On a device backboardd publishes the accelerometer's orientation
 * (com.apple.backboardd.rawOrientation) and SpringBoard updates the foreground app's scene: UIApplicationSceneSettings
 * .deviceOrientation (UIKit's UIDevice.orientation and UIDeviceOrientationDidChangeNotification come from it) and, when the app
 * supports it, interfaceOrientation (UIKit pairs them by value: device LandscapeLeft 3 = interface LandscapeRight 3, and 4 = 4;
 * screen_geometry.h fl_interface_for_device, #2612; PortraitUpsideDown only for an app that launched so, as C98: Face ID
 * iPhones never grant it; FaceUp/FaceDown keep the interface). Here the
 * publishers are C164's backboardd stand-in (XCUIDevice.orientation on the UI-test route) and the touch injector (`frostline
 * rotate`); both write FRAMES/device-orientation (UIDeviceOrientation 1..6; tmp + rename). DisplayHost cannot use the notify
 * name: it is not in the app's bootstrap namespace (MEASURED t62: notify_register_dispatch = 9, server not found), so this
 * host stats the file every 100 ms. The interface change reuses C98's path (DisplayHost rotates the composited scene, the
 * injector maps touches, FRAMES/scene-orientation feeds screenshots and the ui-tree). FROSTLINE_DEVICE_ORIENTATION=0 (or
 * FROSTLINE_RUNTIME_ROTATION=0): off. */
#define CV_DEVICE_ORIENTATION_FILE "/frames/device-orientation"
static NSHashTable *cv_device_scenes;   /* every scene this host made (weak): the app's, a UI-test target's, view services' */
static BOOL CVDeviceOrientationEnabled(void) {
    const char *e=getenv("FROSTLINE_DEVICE_ORIENTATION"); return CVRuntimeRotationEnabled() && !(e && e[0]=='0' && !e[1]);
}
/* lab 3 v172 (Track 6, idle floor part 3): the device-orientation and appearance followers below each polled their FRAMES file
 * with a stat() every 100 ms on a timer of their own queue. MEASURED (lab 3, kit quiet+D254, Settings still at 3x, bpftrace per
 * syscall and user stack): 130 Linux syscalls/s each (a Darwin stat is about 13 under Darling: vchroot lookup, getdents64, pid and
 * time calls) and 10 timer fires/s each, on DisplayHost's two busiest dispatch workers (0.004 and 0.0047 core). Now an inotify
 * watch of /frames kicks the follower of "device-orientation" or "appearance" when that file is renamed or written there, and the
 * follower runs its unchanged handler at once (stat, compare inode and mtime, apply). The timer stays as a safety net: 5 s while
 * the watch is live, 100 ms otherwise.
 * lab 3 v174 (review of #1098): the watch is the followers' own thread (frostline.scene-watch), not the touch injector's plan
 * watch, so a scene change is delivered while the injector runs a long gesture or a queue of plans (v172 drained it only between
 * plans). The thread blocks in read() on the inotify descriptor: no timed wakeups. A lost watch (IN_IGNORED, IN_DELETE_SELF,
 * IN_MOVE_SELF, IN_UNMOUNT, a read error) or a queue overflow (IN_Q_OVERFLOW) kicks the followers (a change may have been
 * dropped); a lost watch also drops the followers to the 100 ms poll until it is re-armed (100 ms, then backing off to 5 s while
 * it keeps failing). The followers' timer follows the watch state on every fire, in both directions.
 * Re-check of #1098: an overflow is treated as a possible loss too (MEASURED by the reviewer: a full queue followed by a move of
 * the watched directory delivered the overflow and no loss event), so it clears the live flag, kicks the followers and reopens
 * the watch, exactly as a loss does.
 * lab 3 v176: the followers' watch is DisplayHost's one /frames
 * watch thread (frostline.frames-watch, fl_dir_watch.h; it also carries the quiet tick's native-file wake), which replaces the
 * thread above and its overflow fix: an overflow or a lost watch reopens against the current path and kicks the followers, a
 * dead descriptor cannot spin, and the followers' timers read the watch's armed state (5 s armed, 100 ms otherwise).
 * FROSTLINE_SCENE_FILE_POLL=1 (DisplayHost's environment; run.py ROLLBACK_SWITCHES) = the old poll only: no watch, no kicks. */
/* The safety net beside an armed watch is 5 s, as long as the watch thread takes to see that the path has become another one
 * (CV_FRAMES_WATCH_RECHECK_MS), which kicks every follower. At 1 s the ten followers of today were ten wake-ups a second of a phone
 * at rest and a fifth of what DisplayHost asked of the processor there (MEASURED, twelve phones), for files that nobody had written. */
enum { CV_SCENE_FILE_POLL_MS = 100, CV_SCENE_FILE_RECHECK_MS = 5000 };
static _Atomic(void *) cvSceneKickOrientation, cvSceneKickAppearance, cvSceneKickForeground, cvSceneKickPush, cvSceneKickPrivacy, cvSceneKickLocation, cvSceneKickActivity, cvSceneKickMedia, cvSceneKickFace, cvSceneKickPosture;   /* unretained; the sources are kept in cvSceneFileKeep */
static NSMutableArray *cvSceneFileKeep;
/* A status answer the core reads. The guest can plant the temp name, so it is removed and made new: O_EXCL with
 * O_NOFOLLOW follows no link and opens only a file this call created (a FIFO planted in between is EEXIST, never a blocking open),
 * and the answer is renamed into place only when the whole line went in. A line snprintf cut short (n >= size) goes as cut: the
 * buffer's bytes only, never past it. */
static void CVWriteFramesStatus(const char *tmp, const char *path, const char *line, int n, size_t size) {
    if (n<=0 || !size) return;
    if ((size_t)n>=size) n=(int)(size-1);
    unlink(tmp);
    int fd=open(tmp,O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC,0644);
    if (fd<0) return;
    ssize_t w=write(fd,line,(size_t)n); close(fd);
    if (w==n) rename(tmp,path); else unlink(tmp);
}
static fl_dir_watch cvFramesWatch;      /* lab 3 v176: the one /frames watch (frostline.frames-watch, with the quiet tick below) */
static void CVFramesWatchStart(void);
static void CVSceneFileKick(_Atomic(void *) *slot) {
    void *k=atomic_load(slot);
    if (k) dispatch_source_merge_data((__bridge dispatch_source_t)k,1);
}
static void CVSceneFileFollow(dispatch_queue_t q,_Atomic(void *) *slot,const char *what,dispatch_block_t handler) {
    CVFramesWatchStart();   /* the switch and the watch thread, once, whichever user starts first */
    dispatch_source_t t=dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER,0,0,q);
    __block int period=CV_SCENE_FILE_POLL_MS;   /* touched on q only */
    dispatch_source_set_timer(t,dispatch_time(DISPATCH_TIME_NOW,CV_SCENE_FILE_POLL_MS*NSEC_PER_MSEC),CV_SCENE_FILE_POLL_MS*NSEC_PER_MSEC,
                              20*NSEC_PER_MSEC);
    /* lab 3 v177 (whole-stack review): the cadence follows the watch's armed state from the timer AND the kick. The watch thread
     * kicks on every RESCAN (a loss, an overflow, a re-arm), so a watch that goes down switches this timer to 100 ms at once
     * instead of after a whole period. */
    dispatch_block_t retime=^{
        int want=fl_dir_watch_armed(&cvFramesWatch) ? CV_SCENE_FILE_RECHECK_MS : CV_SCENE_FILE_POLL_MS;
        if (want!=period) {
            period=want;
            dispatch_source_set_timer(t,dispatch_time(DISPATCH_TIME_NOW,(int64_t)want*NSEC_PER_MSEC),(uint64_t)want*NSEC_PER_MSEC,
                                      (uint64_t)want*NSEC_PER_MSEC/5);
            static _Atomic unsigned lines;   /* shared by the followers, whose serial queues can run at once */
            if (atomic_fetch_add(&lines,1)<16) fprintf(stderr,"frostline-scene-file %s: %d ms re-check\n",what,want);
        }
    };
    dispatch_source_set_event_handler(t,^{ retime(); handler(); });
    dispatch_source_t k=nil;
    if (!cvFramesWatch.forced) {   /* forced poll: no kicks, the old behaviour exactly */
        k=dispatch_source_create(DISPATCH_SOURCE_TYPE_DATA_OR,0,0,q);
        dispatch_source_set_event_handler(k,^{ retime(); handler(); });
    }
    @synchronized([CVFrontBoardHostScene class]) {
        if (!cvSceneFileKeep) cvSceneFileKeep=[NSMutableArray array];
        [cvSceneFileKeep addObject:t]; if (k) [cvSceneFileKeep addObject:k];
    }
    if (k) { dispatch_resume(k); atomic_store(slot,(__bridge void *)k); }
    dispatch_resume(t);
}
static long CVReadDeviceOrientation(void) {
    int fd=open(CV_DEVICE_ORIENTATION_FILE,O_RDONLY|O_CLOEXEC); if (fd<0) return 0;
    char b[16]={0}; ssize_t n=read(fd,b,sizeof(b)-1); close(fd);
    long v=n>0 ? strtol(b,NULL,10) : 0; return v>=1 && v<=6 ? v : 0;
}
- (void)followDeviceOrientation {
    if (!CVDeviceOrientationEnabled()) { fprintf(stderr,"frostline-device-orientation off\n"); return; }
    @synchronized([CVFrontBoardHostScene class]) {
        if (!cv_device_scenes) cv_device_scenes=[NSHashTable weakObjectsHashTable];
        [cv_device_scenes addObject:self];
    }
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.device-orientation",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!stat(CV_DEVICE_ORIENTATION_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickOrientation,"device-orientation",^{   /* lab 3 v172: watch wakes, timer safety net */
            struct stat st; if (stat(CV_DEVICE_ORIENTATION_FILE,&st)) return;
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) return;
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            long v=CVReadDeviceOrientation();
            NSArray *scenes=nil; @synchronized([CVFrontBoardHostScene class]) { scenes=cv_device_scenes.allObjects; }
            fprintf(stderr,"frostline-device-orientation published=%ld scenes=%lu\n",v,(unsigned long)scenes.count);
            if (v) for (CVFrontBoardHostScene *scene in scenes) [scene applyDeviceOrientation:v];
        });
        fprintf(stderr,"frostline-device-orientation watching %s\n",CV_DEVICE_ORIENTATION_FILE);
    });
    /* a scene made after a rotation starts in the device's orientation (the app relaunched by a UI test) */
    long v=CVReadDeviceOrientation();
    if (v) @synchronized(self) { _devicePending=v; }
}
- (void)stand:(id)next on:(const fl_screen_row *)s orientation:(long)want {
    BOOL across=NO; NSString *spec=@""; @synchronized(self) { across=_clockAcross; }
    @synchronized([CVFrontBoardHostScene class]) { if (CVPostureNow()->screen) spec=@(CVPostureNow()->regions); }
    CVStandOnScreen(next,s,want,across,spec);
}
- (void)applyPendingDeviceOrientation {
    long pending=0;
    @synchronized(self) { pending=_devicePending; }
    if (pending) [self applyDeviceOrientation:pending];
}
- (void)applyDeviceOrientation:(long)device {
    if (device<1 || device>6 || !CVDeviceOrientationEnabled()) return;
    id client=nil, params=nil, connection=nil, identity=nil;
    @synchronized(self) {
        if (_closed) return;
        if (!_ownedPortrait || !_createSent || !_parameters || !_clientSettings || !_connection || !_identity) { _devicePending=device; return; }
        _devicePending=0;
        client=_clientSettings; params=_parameters; connection=_connection; identity=_identity;
    }
    id settings=[params settings];
    if (!ownedFBSDispatch(settings,@selector(interfaceOrientation),"q16@0:8",0x213f8,NULL)) return;
    long current=(long)[(id<CVPinnedOwnedPortraitSettings>)settings interfaceOrientation], launch=[self launchOrientation];
    unsigned long mask=[self orientationsOf:client];
    long want=fl_interface_for_device(device); const fl_screen_row *on=CVScreenOf(settings);
    if (on && !on->hole) want=fl_interface_on(on,want);   /* this screen of a phone with two turns with it, whatever the app supports */
    else if (want && (!mask || !(mask & (1UL<<want)) || (want==2 && !fl_upside_down(launch)))) want=0;   /* the app does not support it: keep */
    if (want==current) want=0;
    /* only a foreground scene turns (on the UI-test route the runner is backgrounded while the target runs); a background one
     * still learns the device orientation */
    BOOL foreground=!signature(settings,@selector(isForeground),"B16@0:8") || ((BOOL (*)(id,SEL))objc_msgSend)(settings,@selector(isForeground));
    if (!foreground) want=0;
    BOOL hasDevice=signature(settings,@selector(deviceOrientation),"q16@0:8");
    long sceneDevice=hasDevice ? ((long (*)(id,SEL))objc_msgSend)(settings,@selector(deviceOrientation)) : 0;
    /* UIDevice.orientation follows deviceOrientation alone (MEASURED t62 Table60: "device 3" after landscape-left) */
    BOOL deviceChange=hasDevice && sceneDevice!=device;
    if (!want && !deviceChange) {
        fprintf(stderr,"frostline-device-orientation device=%ld interface=%ld mask=0x%lx fg=%d: no change\n",device,current,mask,foreground);
        return;
    }
    id next=[settings mutableCopy];
    if (![next isKindOfClass:NSClassFromString(@"UIMutableApplicationSceneSettings")]) {
        fprintf(stderr,"frostline-device-orientation refused: settings class %s\n",object_getClassName(next));return;
    }
    if (deviceChange && signature(next,@selector(setDeviceOrientation:),"v24@0:8q16"))
        ((void (*)(id,SEL,long))objc_msgSend)(next,@selector(setDeviceOrientation:),device);
    if (want) {
        if (!ownedFBSDispatch(next,@selector(setInterfaceOrientation:),"v24@0:8q16",CVOwnedOrientationSetterOffset,NULL)) {
            fprintf(stderr,"frostline-device-orientation refused: settings setter ABI differs\n");return;
        }
        [(id<CVPinnedOwnedPortraitSettings>)next setInterfaceOrientation:want];
        CVApplyLandscapeInsets(next,want);
        if (on) [self stand:next on:on orientation:want];
    }
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    fprintf(stderr,"frostline-device-orientation device=%ld (scene %ld) interface %ld -> %ld mask=0x%lx fg=%d mono_ms=%lld\n",
        device,sceneDevice,current,want?want:current,mask,foreground,(long long)ts.tv_sec*1000+ts.tv_nsec/1000000);
    if ([self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:want
                            tag:"device"]) {
        @synchronized(self) { _deviceApplied=device; }
        [self record:@{@"event":@"scene-device-orientation-sent",@"device":@(device),@"from":@(current),@"to":@(want?want:current),
            @"mask":@(mask)}];
    } else @synchronized(self) { if (!_closed) _devicePending=device; }   /* retried after the next settings diff */
}
/* lab 2 t134 (DOGFOOD-1 5): `frostline appearance light|dark` on a running device. On a device and in the simulator SpringBoard
 * grants every app scene its appearance in the scene settings (UIMutableApplicationSceneSettings setUserInterfaceStyle:, 1 light /
 * 2 dark) and `simctl ui appearance` or Settings > Display change it there; UIKit then updates traitCollection and calls
 * traitCollectionDidChange: / registerForTraitChanges. Here the touch injector writes FRAMES/appearance (1 or 2; tmp + rename,
 * as C170's FRAMES/device-orientation) and this host sends every scene it made the settings diff. A scene made later (a view
 * service, a relaunched UI-test target) starts in the published appearance. FROSTLINE_LIVE_APPEARANCE=0: off. */
/* lab 3 v189 posture P3. Scene regions an iOS 27.1+ app reads with UIView reservedRegions(kind:) (-[UIView _sceneRegionsWithTypes:
 * (1 << kind)]; occlusion = _UISceneRegionType 1, division = 3, MEASURED 27.2 UIKitCore). On a device the scene host sets them;
 * here this host is the scene host. ABI (MEASURED 24B8117): +[_UISceneRegion regionWithIdentifier:referenceFrame:type:active:],
 * -[UIMutableApplicationSceneSettings setSceneRegions:]. Spec "kind:x,y,w,h[,top,left,bottom,right][:name][;...]" in points of the screen,
 * kind occlusion|surface|division|1-4; the four after the rectangle are the region's margins; the name is what SpringBoard calls it, and
 * "-name" is there but not active now (the fold of a phone that lies open); "" = no regions. Errors: EINVAL bad spec, EPROTO ABI differs
 * (an older runtime). */
static id CVSceneRegion(Class region, NSString *name, CGRect frame, unsigned long type, BOOL active, CVScreenInsets margins) {
    SEL whole=@selector(regionWithIdentifier:referenceFrame:type:active:margins:metadata:);
    Method m=class_getClassMethod(region,whole);
    if (m && !strcmp(method_getTypeEncoding(m),"@108@0:8@16{CGRect={CGPoint=dd}{CGSize=dd}}24Q56B64{UIEdgeInsets=dddd}68@100"))
        return ((id (*)(id,SEL,id,CGRect,unsigned long,BOOL,CVScreenInsets,id))objc_msgSend)(region,whole,name,frame,type,active,margins,nil);
    return ((id (*)(id,SEL,id,CGRect,unsigned long,BOOL))objc_msgSend)(region,@selector(regionWithIdentifier:referenceFrame:type:active:),name,frame,type,active);
}
static NSArray *CVSceneRegionsFromSpec(NSString *spec, NSError **error) {
    Class region=NSClassFromString(@"_UISceneRegion"); SEL make=@selector(regionWithIdentifier:referenceFrame:type:active:);
    Method m=region?class_getClassMethod(region,make):NULL;
    if (!m || strcmp(method_getTypeEncoding(m),"@68@0:8@16{CGRect={CGPoint=dd}{CGSize=dd}}24Q56B64") ||
        ![NSClassFromString(@"UIMutableApplicationSceneSettings") instancesRespondToSelector:@selector(setSceneRegions:)]) {
        if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Scene region ABI differs (factory %s).",m?method_getTypeEncoding(m):"(none)"]);
        return nil;
    }
    NSMutableArray *regions=[NSMutableArray array]; unsigned n=0;
    for (NSString *part in [spec componentsSeparatedByString:@";"]) {
        if (!part.length) continue;
        NSArray *kv=[part componentsSeparatedByString:@":"]; double x,y,w,h; CVScreenInsets margins={0}; unsigned long type=0; int numbers=0;
        NSString *name=kv.count==3 ? kv[2] : @""; BOOL active=![name hasPrefix:@"-"]; if (!active) name=[name substringFromIndex:1];
        if (kv.count==2 || kv.count==3) {
            NSString *kind=kv[0];
            if ([kind isEqualToString:@"occlusion"]) type=1; else if ([kind isEqualToString:@"surface"]) type=2; else if ([kind isEqualToString:@"division"]) type=3;
            else if (kind.integerValue>0 && kind.integerValue<=4) type=(unsigned long)kind.integerValue;
        }
        if (type) numbers=sscanf([kv[1] UTF8String],"%lf,%lf,%lf,%lf,%lf,%lf,%lf,%lf",&x,&y,&w,&h,&margins.top,&margins.left,&margins.bottom,&margins.right);
        if ((numbers!=4 && numbers!=8) || w<0 || h<0) {
            if(error)*error=fail(EINVAL,@"Scene regions must be kind:x,y,w,h[,top,left,bottom,right][:name][;...] with kind occlusion|surface|division|1-4.");return nil;
        }
        name=name.length ? [@"com.apple.springboard." stringByAppendingString:name] : [NSString stringWithFormat:@"frostline.%@.%u",kv[0],n++];
        id r=CVSceneRegion(region,name,CGRectMake(x,y,w,h),type,active,margins);
        if (!r) { if(error)*error=fail(EPROTO,@"Scene region factory returned nil.");return nil; }
        [regions addObject:r];
    }
    return regions;
}
/* lab 3 v190 posture P3. A client FBSScene makes a scene component only for the extensions its settings carry
 * (-[FBSScene _callOutQueue_updateExtensionsFromSettings:toSettings:withDiff:]); the spec's defaultExtensions are not enough.
 * MEASURED 27.2 probe: without this the client settings' _orderedExtensions is empty and _lock_components nil.
 * 1 added, 0 already present, -1 ABI differs (an older runtime: no region extension or no -_addSceneExtension:). */
static int CVAddSceneExtension(id settings, NSString *name) {
    Class ext=NSClassFromString(name); SEL add=NSSelectorFromString(@"_addSceneExtension:");
    SEL all=NSSelectorFromString(@"_allSceneExtensions");   /* the settings' own set (-conformsToExtension: also answers from the class) */
    if (!ext || !settings || !signature(settings,add,"v24@0:8#16") || !signature(settings,all,"@16@0:8")) return -1;
    if ([((id (*)(id,SEL))objc_msgSend)(settings,all) containsObject:ext]) return 0;
    ((void (*)(id,SEL,Class))objc_msgSend)(settings,add,ext);
    return [((id (*)(id,SEL))objc_msgSend)(settings,all) containsObject:ext] ? 1 : -1;
}
#define CV_APPEARANCE_FILE "/frames/appearance"
static NSHashTable *cv_appearance_scenes;
static long CVReadAppearance(void) {
    int fd=open(CV_APPEARANCE_FILE,O_RDONLY|O_CLOEXEC); if (fd<0) return 0;
    char b[16]={0}; ssize_t n=read(fd,b,sizeof(b)-1); close(fd);
    long v=n>0 ? strtol(b,NULL,10) : 0; return v==1 || v==2 ? v : 0;
}
- (void)followAppearance {
    const char *e=getenv("FROSTLINE_LIVE_APPEARANCE");
    if (e && e[0]=='0' && !e[1]) { fprintf(stderr,"frostline-appearance off\n"); return; }
    @synchronized([CVFrontBoardHostScene class]) {
        if (!cv_appearance_scenes) cv_appearance_scenes=[NSHashTable weakObjectsHashTable];
        [cv_appearance_scenes addObject:self];
    }
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.appearance",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!stat(CV_APPEARANCE_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickAppearance,"appearance",^{   /* lab 3 v172: watch wakes, timer safety net */
            struct stat st; if (stat(CV_APPEARANCE_FILE,&st)) return;
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) return;
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            long v=CVReadAppearance();
            NSArray *scenes=nil; @synchronized([CVFrontBoardHostScene class]) { scenes=cv_appearance_scenes.allObjects; }
            fprintf(stderr,"frostline-appearance published=%ld scenes=%lu\n",v,(unsigned long)scenes.count);
            int sent=0,same=0,pending=0,refused=0;
            /* lab 2 t137 (#744 defect 1): "sent" is not "applied". The readback now waits (2 s at most) for the app's answer to
             * each diff (FBSScene update completion), so the CLI's ok means the client took it, not that a diff left this host. */
            dispatch_group_t answered=dispatch_group_create();
            __block _Atomic int completed=0, failed=0;
            if (v) for (CVFrontBoardHostScene *scene in scenes) {
                dispatch_group_enter(answered);
                int r=[scene applyAppearance:v completion:^(NSError *error) {
                    if (error) atomic_fetch_add(&failed,1); else atomic_fetch_add(&completed,1);
                    dispatch_group_leave(answered);
                }];
                if (r!=1) dispatch_group_leave(answered);
                if (r==1) sent++; else if (r==0) same++; else if (r==2) pending++; else refused++;
            }
            long waited=dispatch_group_wait(answered,dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_SEC));
            /* lab 2 t135 (lab 4 review): the readback the CLI waits on, as C170's scene-orientation: what this host did with it */
            char line[200]; int n=snprintf(line,sizeof line,"style=%ld scenes=%lu sent=%d same=%d pending=%d refused=%d completed=%d failed=%d timeout=%d\n",
                                           v,(unsigned long)scenes.count,sent,same,pending,refused,atomic_load(&completed),atomic_load(&failed),waited!=0);
            CVWriteFramesStatus("/frames/.scene-appearance.tmp","/frames/scene-appearance",line,n,sizeof line);
        });
        fprintf(stderr,"frostline-appearance watching %s\n",CV_APPEARANCE_FILE);
    });
    long v=CVReadAppearance();
    if (v) @synchronized(self) { _appearancePending=v; }
}
/* device home / device foreground: the CLI's Home and its return. The core writes "<0|1> <seq>\n" (tmp then rename) to
 * CV_SCENE_FOREGROUND_FILE; this host runs C106's path for it (linux_display_host_home: the app scene's settings to foreground
 * NO or YES, and RunningBoard's visibility state) and answers "foreground=<0|1> seq=<seq> scene=<errno>\n" in
 * /frames/scene-foreground-status. A file already there when the watch starts is a previous session's: it is not applied. */
#define CV_SCENE_FOREGROUND_FILE "/frames/scene-foreground"
typedef int (*cv_host_home_fn)(int,const char *);
/* 0 or 1, -1 for a record that is not "<0|1> <seq>" */
static int CVReadSceneForeground(unsigned long long *seq) {
    int fd=open(CV_SCENE_FOREGROUND_FILE,O_RDONLY|O_CLOEXEC|O_NOFOLLOW); if (fd<0) return -1;
    char b[48]={0}; ssize_t n=read(fd,b,sizeof(b)-1); close(fd);
    if (n<3 || (b[0]!='0' && b[0]!='1') || b[1]!=' ') return -1;
    char *end=NULL; errno=0; unsigned long long v=strtoull(b+2,&end,10);
    if (errno || end==b+2 || (*end && *end!='\n')) return -1;
    *seq=v; return b[0]=='1';
}
- (void)followSceneForeground {
    const char *e=getenv("FROSTLINE_LIVE_SCENE_FOREGROUND");
    if (e && e[0]=='0' && !e[1]) { fprintf(stderr,"frostline-scene-foreground off\n"); return; }
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.scene-foreground",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!stat(CV_SCENE_FOREGROUND_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickForeground,"scene-foreground",^{
            struct stat st; if (stat(CV_SCENE_FOREGROUND_FILE,&st)) return;
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) return;
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            unsigned long long seq=0; int want=CVReadSceneForeground(&seq), rc=EINVAL;
            if (want>=0) {
                cv_host_home_fn home=(cv_host_home_fn)dlsym(RTLD_DEFAULT,"linux_display_host_home");
                rc=home ? home(want,want ? "device-foreground" : "device-home") : ENOSYS;
            }
            fprintf(stderr,"frostline-scene-foreground want=%d seq=%llu scene=%d\n",want,seq,rc);
            char line[96]; int n=snprintf(line,sizeof line,"foreground=%d seq=%llu scene=%d\n",want,seq,rc);
            CVWriteFramesStatus("/frames/.scene-foreground-status.tmp","/frames/scene-foreground-status",line,n,sizeof line);
        });
        fprintf(stderr,"frostline-scene-foreground watching %s\n",CV_SCENE_FOREGROUND_FILE);
    });
}
/* device push (DESIGN-device-tools 1.6): a simulated remote notification, as `xcrun simctl push` hands one to a simulator. The core
 * writes "<seq>\n<bundle id>\n<payload JSON>" (tmp then rename) to CV_PUSH_FILE; this host hands it to the notification engine
 * (notification_settings.m cv_notification_push: the genuine UNNotificationRequest push-payload builder, then the delivery local
 * notifications take) and answers "seq=<seq> outcome=<word> foreground=<0|1> id=<request id> fetch=<word>\n" in /frames/push-status.
 * Nothing here contacts APNs. A file already there when the watch starts is a previous session's: it is not delivered.
 * Background fetch: a payload with aps.content-available 1 also goes to the app's scene as UIKit's remote-notification action
 * (MEASURED lab 6, 4.38.39, objc reads only: UIHandleRemoteNotificationAction : UISHandleRemoteNotificationAction : BSAction,
 * -initWithRemoteNotificationPayload:withHandler:, -sendResponse:), and UIKit calls the app delegate's
 * application:didReceiveRemoteNotification:fetchCompletionHandler:, in front or in the background, after an outcome the core
 * reports as a push (offered, banner, not-authorized, silent). fetch= is sent, - (not content-available, or another outcome),
 * not-running (no app scene), unsupported (no such action) or failed. Once the app calls its completion
 * handler, or CV_FETCH_BOUND passes first, the host answers "seq=<seq> result=<word> ms=<n>\n" in /frames/fetch-status: answered
 * (the app called it: UIKit's UISFetchContentInBackgroundActionResponse came back), refused (a response with an error) or timeout.
 * Which UIBackgroundFetchResult the app passed is not carried: the response's -result was 0 for new-data, no-data and failed alike
 * (MEASURED lab 9, 4.38.39, the fixture app answering each), so the host does not report one. */
#define CV_PUSH_FILE "/frames/push-request"
#define CV_PUSH_MAX 8192
typedef int (*cv_notification_push_fn)(const char *,const char *,size_t,char *,size_t,int *,char *,size_t);
/* The record's fields, or 0 for a record that is not "<digits>\n<bundle id>\n{...}" within CV_PUSH_MAX bytes. */
/* reads the request from fd (the caller opened it once, O_NOFOLLOW|O_NONBLOCK, and checked it is a regular file) */
static int CVReadPush(int fd,unsigned long long *seq,char *bundle,size_t bundleSize,char *payload,size_t payloadSize,size_t *payloadLen) {
    static char b[CV_PUSH_MAX+1]; size_t n=0; ssize_t r;
    while (n<CV_PUSH_MAX && (r=read(fd,b+n,CV_PUSH_MAX-n))>0) n+=(size_t)r;
    char extra; int more=n==CV_PUSH_MAX && read(fd,&extra,1)>0;
    if (more || !n) return 0;
    b[n]=0;
    char *nl=memchr(b,'\n',n); if (!nl || nl==b) return 0;
    for (char *c=b; c<nl; c++) if (*c<'0' || *c>'9') return 0;
    errno=0; unsigned long long v=strtoull(b,NULL,10); if (errno) return 0;
    char *id=nl+1, *nl2=memchr(id,'\n',n-(size_t)(id-b)); if (!nl2 || nl2==id || (size_t)(nl2-id)>=bundleSize) return 0;
    for (char *c=id; c<nl2; c++) if (!((*c>='a'&&*c<='z')||(*c>='A'&&*c<='Z')||(*c>='0'&&*c<='9')||*c=='.'||*c=='-')) return 0;
    if (*id=='.' || *id=='-') return 0;   /* the core's rule: a letter or digit first */
    size_t len=n-(size_t)(nl2+1-b); if (!len || len>=payloadSize || nl2[1]!='{') return 0;
    memcpy(bundle,id,(size_t)(nl2-id)); bundle[nl2-id]=0;
    memcpy(payload,nl2+1,len); payload[len]=0; *payloadLen=len; *seq=v;
    return 1;
}
/* push fetch gate (begin): plain C, compiled on the host by canon/stack/runner/tests/test_push_fetch_gate.py */
/* 1 for an engine outcome the core reports as a push (devicepush.go: offered, banner, not-authorized, silent): only then does a
 * content-available payload wake the app. After any other the core reports a failure, the caller pushes again, and the app would
 * run its fetch twice. */
static int CVPushFetches(const char *outcome) {
    static const char *const pushed[]={"offered","banner","not-authorized","silent"};
    for (size_t i=0; i<sizeof pushed/sizeof *pushed; i++) if (!strcmp(outcome,pushed[i])) return 1;
    return 0;
}
/* push fetch gate (end) */
#define CV_FETCH_BOUND 30   /* s: iOS gives a background fetch about 30 s */
static dispatch_queue_t CVFetchQueue(void) {
    static dispatch_queue_t q; static dispatch_once_t once;
    dispatch_once(&once,^{ q=dispatch_queue_create("org.frostline.fetch",DISPATCH_QUEUE_SERIAL); });
    return q;
}
static void CVWriteFetchStatus(unsigned long long seq,const char *result,unsigned long long ms) {
    fprintf(stderr,"frostline-fetch seq=%llu result=%s ms=%llu\n",seq,result,ms);
    char line[64]; int n=snprintf(line,sizeof line,"seq=%llu result=%s ms=%llu\n",seq,result,ms);
    CVWriteFramesStatus("/frames/.fetch-status.tmp","/frames/fetch-status",line,n,sizeof line);
}
/* sends payload's background fetch for request seq to the app's scene and returns the fetch= word; the answer comes later */
static const char *CVSendFetch(NSDictionary *payload,unsigned long long seq) {
    id aps=payload[@"aps"], flag=[aps isKindOfClass:NSDictionary.class] ? aps[@"content-available"] : nil;
    /* APNs's contract is the integer 1: not true, not 1.5 (NSJSONSerialization makes true a CFBoolean and 1.5 a double) */
    if (![flag isKindOfClass:NSNumber.class] || CFGetTypeID((__bridge CFTypeRef)flag)==CFBooleanGetTypeID() ||
        !strchr("csilqCSILQ",[flag objCType][0]) || [flag longLongValue]!=1) return "-";
    Class A=NSClassFromString(@"UIHandleRemoteNotificationAction");
    SEL convenience=sel_registerName("initWithRemoteNotificationPayload:withHandler:");
    SEL full=sel_registerName("initWithInfo:timeout:forResponseOnQueue:withHandler:");
    int (*send)(void *)=(int (*)(void *))dlsym(RTLD_DEFAULT,"cv_display_send_scene_actions");
    if (!A || !send || ![A instancesRespondToSelector:convenience] || ![A instancesRespondToSelector:full]) {
        fprintf(stderr,"frostline-fetch unsupported class=%d send=%d\n",A!=nil,send!=NULL);
        return "unsupported";
    }
    dispatch_queue_t q=CVFetchQueue();
    uint64_t start=clock_gettime_nsec_np(CLOCK_MONOTONIC);
    __block BOOL answered=NO;   /* only on q: the response and the bound below both run there */
    void (^handler)(id)=^(id response) {
        if (answered) return;
        answered=YES;
        id error=[response respondsToSelector:@selector(error)] ? ((id (*)(id,SEL))objc_msgSend)(response,@selector(error)) : nil;
        fprintf(stderr,"frostline-fetch response=%s error=%s\n",response ? class_getName([response class]) : "-",error ? "yes" : "no");
        CVWriteFetchStatus(seq,error ? "refused" : "answered",(clock_gettime_nsec_np(CLOCK_MONOTONIC)-start)/1000000);
    };
    /* the convenience initializer answers on the main queue, which DisplayHost never drains (notification_settings.m's
       willPresent): the action is made again from that one's own info with a response queue of ours, by BSAction's own
       initializer (MEASURED lab 9, 4.38.39: the class's override of it refuses a call that is not its convenience initializer's,
       NSInternalInconsistencyException "Invalid parameter not satisfying: payload"). If that is refused too, the convenience
       action goes as made, and its answer may never come (fetch-status: timeout). */
    id made=((id (*)(id,SEL,id,id))objc_msgSend)([A alloc],convenience,payload,^(id response) { (void)response; });
    id info=[made respondsToSelector:@selector(info)] ? ((id (*)(id,SEL))objc_msgSend)(made,@selector(info)) : nil;
    Method base=class_getInstanceMethod(NSClassFromString(@"BSAction"),full);
    if (!info || !base) { fprintf(stderr,"frostline-fetch unsupported info=%d base=%d\n",info!=nil,base!=NULL); return "unsupported"; }
    id action=nil;
    @try {
        action=((id (*)(id,SEL,id,double,id,id))method_getImplementation(base))([A alloc],full,info,(double)(CV_FETCH_BOUND+5),q,handler);
    } @catch (NSException *refused) {
        fprintf(stderr,"frostline-fetch rebuild refused %s: the convenience action goes, answered on the main queue\n",refused.name.UTF8String);
        action=((id (*)(id,SEL,id,id))objc_msgSend)([A alloc],convenience,payload,handler);
    }
    if (!action) { fprintf(stderr,"frostline-fetch failed (no action was made)\n"); return "failed"; }
    fprintf(stderr,"frostline-fetch sending %s\n",class_getName([action class]));
    int sent=send((__bridge void *)[NSSet setWithObject:action]);
    if (sent) { fprintf(stderr,"frostline-fetch not sent errno=%d\n",sent); return sent==EAGAIN ? "not-running" : "failed"; }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,(int64_t)CV_FETCH_BOUND*NSEC_PER_SEC),q,^{
        if (answered) return;
        answered=YES;
        CVWriteFetchStatus(seq,"timeout",(clock_gettime_nsec_np(CLOCK_MONOTONIC)-start)/1000000);
    });
    return "sent";
}
- (void)followPush {
    const char *e=getenv("FROSTLINE_LIVE_PUSH");
    if (e && e[0]=='0' && !e[1]) { fprintf(stderr,"frostline-push off\n"); return; }
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.push",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!stat(CV_PUSH_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickPush,"push-request",^{
            /* one open, and the seen check on that same file: a request replaced between a stat and an open is not read twice;
               O_NONBLOCK + S_ISREG so a FIFO or device the guest put there cannot hang the follower */
            int fd=open(CV_PUSH_FILE,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK); if (fd<0) return;
            struct stat st; if (fstat(fd,&st) || !S_ISREG(st.st_mode)) { close(fd); return; }
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) { close(fd); return; }
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            static char bundle[256], payload[CV_PUSH_MAX];
            unsigned long long seq=0; size_t len=0; char outcome[32]="malformed", ident[64]="-"; int fg=0; const char *fetch="-";
            int got=CVReadPush(fd,&seq,bundle,sizeof bundle,payload,sizeof payload,&len); close(fd);
            if (got) {
                cv_notification_push_fn push=(cv_notification_push_fn)dlsym(RTLD_DEFAULT,"cv_notification_push");
                if (!push) snprintf(outcome,sizeof outcome,"no-engine");
                else push(bundle,payload,len,outcome,sizeof outcome,&fg,ident,sizeof ident);
                if (CVPushFetches(outcome)) @autoreleasepool {   /* a content-available payload also wakes the app */
                    @try {
                        id object=[NSJSONSerialization JSONObjectWithData:[NSData dataWithBytes:payload length:len] options:0 error:nil];
                        if ([object isKindOfClass:NSDictionary.class]) fetch=CVSendFetch(object,seq);
                    } @catch (id thrown) {
                        fetch="failed";
                        BOOL known=[thrown isKindOfClass:NSException.class];   /* the runtime's own words: never the payload */
                        fprintf(stderr,"frostline-fetch threw %s reason=%.200s\n",known ? [[thrown name] UTF8String] : "?",
                                known ? ([[thrown reason] UTF8String] ?: "-") : "-");
                    }
                }
            }
            fprintf(stderr,"frostline-push seq=%llu bundle=%s bytes=%zu outcome=%s foreground=%d id=%s fetch=%s\n",seq,len ? bundle : "-",len,outcome,fg,ident,fetch);
            char line[160]; int n=snprintf(line,sizeof line,"seq=%llu outcome=%s foreground=%d id=%s fetch=%s\n",seq,outcome,fg,ident,fetch);
            CVWriteFramesStatus("/frames/.push-status.tmp","/frames/push-status",line,n,sizeof line);
        });
        fprintf(stderr,"frostline-push watching %s\n",CV_PUSH_FILE);
    });
}
/* device privacy: one privacy permission of the app that is up, as `xcrun simctl privacy` sets one. The core writes
 * "<seq>\n<action> <bundle id> <service>\n" (tmp then rename) to CV_PRIVACY_FILE; this host sets each service where the device keeps
 * its answer and answers "seq=<seq> outcome=<word> service=<the first service not set, or ->\n" in /frames/privacy-status:
 *   - notifications: the notification settings' section (notification_settings.m cv_notification_privacy);
 *   - a TCC service: the display host's own TCC service when it runs (tccd_stub.c cv_tccd_stub_privacy), else the device's tccd
 *     through TCC.framework's settings calls (TCCAccessSetForBundleIdWithOptions with the "auth_value" option, as Settings sets
 *     one through tcc_server_message_set_authorization_value; TCCAccessResetForBundleId). tccd allows them only for the services
 *     this binary's own __TEXT,__entitlements names (cvDisplayHostEntitlements below). A failed call with no TCC service
 *     registered at all is "no-tcc". Without the option tccd keeps a version-1 answer, and Photos asks with version 2, which
 *     tccd does not upgrade for photos: a grant read as "not determined" even after a relaunch (MEASURED 4.38.36 lab 7).
 *   - location and location-always: locationd, through CoreLocation's +setAuthorizationStatusByType:forBundleIdentifier:, the call
 *     behind Settings and `simctl privacy` (4 while the app is used, 3 always, 2 denied, 0 not determined). locationd takes it from a
 *     caller whose entitlements name com.apple.locationd.authorizeapplications, tells the app at once and keeps it in the device
 *     home for the next start. The set gives no answer and +authorizationStatusForBundleIdentifier: read 0 here for every app, so
 *     "done" says that a running locationd was told (MEASURED: the app then has 4, 3, 2, 0, and at its next start). A device
 *     without locationd (run.py hosts it only for an app that declares its use of the place) is "no-locationd", and "all" leaves it
 *     out there. "all" is the app's own question, location: location-always stays a word of its own.
 * Any process in the device can write the request, so it is carried out only for an app this device runs (runningboard's
 * application peers); the core sends only the app that is up. A file already there when the watch starts is not carried out.
 * The request is not authenticated (DisplayHost and the apps share one uid and one set of write rights, so nothing could be): an
 * app can write its own, or change or answer the core's, so the status is the device's own report and a test asserts on what
 * the app then does. These grants are a test convenience, not a boundary: an app can change its own TCC answers anyway. */
#define CV_PRIVACY_FILE "/frames/privacy-request"
/* privacy-request parser (begin): plain C, compiled on the host by canon/stack/runner/tests/test_privacy_request.py */
#define CV_PRIVACY_MAX 512
static const struct { const char *name, *tcc; } cvPrivacyServices[] = {
    {"calendar","kTCCServiceCalendar"}, {"camera","kTCCServiceCamera"}, {"contacts","kTCCServiceAddressBook"},
    {"location",NULL}, {"location-always",NULL},
    {"media-library","kTCCServiceMediaLibrary"}, {"microphone","kTCCServiceMicrophone"}, {"motion","kTCCServiceMotion"},
    {"notifications",NULL}, {"photos","kTCCServicePhotos"}, {"photos-add","kTCCServicePhotosAdd"},
    {"reminders","kTCCServiceReminders"}, {"siri","kTCCServiceSiri"}, {"speech","kTCCServiceSpeechRecognition"},
    {"tracking","kTCCServiceUserTracking"},
};
/* The request's fields, or 0 for one that is not "<digits>\n<change> <bundle> <service>\n" with known words. *seq is set once the
 * first line is digits, so a request with bad words is still answered (malformed) under its own seq. */
static int CVReadPrivacy(int fd,unsigned long long *seq,int *value,char *bundle,size_t bundleSize,char *service,size_t serviceSize) {
    char b[CV_PRIVACY_MAX+1]; size_t n=0; ssize_t r;
    while (n<CV_PRIVACY_MAX && (r=read(fd,b+n,CV_PRIVACY_MAX-n))>0) n+=(size_t)r;
    char extra; if ((n==CV_PRIVACY_MAX && read(fd,&extra,1)>0) || n<2 || b[n-1]!='\n' || memchr(b,0,n)) return 0;
    b[n-1]=0;   /* the last newline; b is one C string of n-1 bytes now */
    char *nl=memchr(b,'\n',n-1); if (!nl || nl==b || strchr(nl+1,'\n')) return 0;
    *nl=0;
    for (char *c=b; *c; c++) if (*c<'0' || *c>'9') return 0;
    errno=0; unsigned long long v=strtoull(b,NULL,10); if (errno) return 0;
    *seq=v;
    char change[16], bid[256], svc[32];
    if (sscanf(nl+1,"%15s %255s %31s%c",change,bid,svc,&extra)!=3) return 0;
    char check[CV_PRIVACY_MAX]; snprintf(check,sizeof check,"%s %s %s",change,bid,svc);
    if (strcmp(check,nl+1)) return 0;   /* single spaces only */
    if (!strcmp(change,"grant")) *value=2; else if (!strcmp(change,"revoke")) *value=0; else if (!strcmp(change,"reset")) *value=-1; else return 0;
    if (bid[0]=='.' || bid[0]=='-' || strlen(bid)>=bundleSize) return 0;
    for (char *c=bid; *c; c++) if (!((*c>='a'&&*c<='z')||(*c>='A'&&*c<='Z')||(*c>='0'&&*c<='9')||*c=='.'||*c=='-')) return 0;
    int known=!strcmp(svc,"all");
    for (size_t i=0; i<sizeof cvPrivacyServices/sizeof cvPrivacyServices[0]; i++) if (!strcmp(svc,cvPrivacyServices[i].name)) known=1;
    if (!known || strlen(svc)>=serviceSize) return 0;
    snprintf(bundle,bundleSize,"%s",bid); snprintf(service,serviceSize,"%s",svc);
    return 1;
}
/* privacy-request parser (end) */
/* tccd lets a caller change only the TCC services its own __TEXT,__entitlements section names (MEASURED lab: DisplayHost without
 * one failed every TCC service; an app with tcc.manager.access.modify for the camera set its own camera answer; a reset needs
 * access.delete). DisplayHost's section is this array (no trailing NUL), so the link stays the recorded one: for both, exactly
 * the TCC names of cvPrivacyServices (test_privacy_request.py checks the lists agree). The one of locationd is Settings' own for
 * the same page: it sets an app's right to the place. */
#define CV_DH_ENTITLEMENTS "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" " \
    "\"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n<plist version=\"1.0\"><dict><key>com.apple.private.tcc.manager.access.delete</key><array>" \
    "<string>kTCCServiceAddressBook</string><string>kTCCServiceCalendar</string><string>kTCCServiceCamera</string>" \
    "<string>kTCCServiceMediaLibrary</string><string>kTCCServiceMicrophone</string><string>kTCCServiceMotion</string>" \
    "<string>kTCCServicePhotos</string><string>kTCCServicePhotosAdd</string><string>kTCCServiceReminders</string>" \
    "<string>kTCCServiceSiri</string><string>kTCCServiceSpeechRecognition</string><string>kTCCServiceUserTracking</string>" \
    "</array><key>com.apple.private.tcc.manager.access.modify</key><array>" \
    "<string>kTCCServiceAddressBook</string><string>kTCCServiceCalendar</string><string>kTCCServiceCamera</string>" \
    "<string>kTCCServiceMediaLibrary</string><string>kTCCServiceMicrophone</string><string>kTCCServiceMotion</string>" \
    "<string>kTCCServicePhotos</string><string>kTCCServicePhotosAdd</string><string>kTCCServiceReminders</string>" \
    "<string>kTCCServiceSiri</string><string>kTCCServiceSpeechRecognition</string><string>kTCCServiceUserTracking</string>" \
    "</array><key>com.apple.locationd.authorizeapplications</key><true/></dict></plist>\n"
__attribute__((used,aligned(1),section("__TEXT,__entitlements")))
static const char cvDisplayHostEntitlements[sizeof(CV_DH_ENTITLEMENTS)-1]=CV_DH_ENTITLEMENTS;
typedef NSArray *(*cv_app_bundles_fn)(void);
typedef int (*cv_notification_privacy_fn)(const char *,int);
typedef int (*cv_tccd_stub_privacy_fn)(const char *,const char *,int);
/* One TCC service through TCC.framework: "done", "unsupported" (no settings call), "failed", or "no-tcc" when it failed and no
 * TCC service name is registered (asked only then: a lookup from this host is not the app's, so it never vetoes a call that worked). */
static const char *CVPrivacyTCC(const char *bundle,const char *tcc,int value) {
    static void *framework; static Boolean (*setFor)(CFStringRef,CFStringRef,Boolean,CFDictionaryRef); static Boolean (*resetFor)(CFStringRef,CFStringRef);
    static dispatch_once_t once;
    dispatch_once(&once,^{
        framework=dlopen("/System/Library/PrivateFrameworks/TCC.framework/TCC",RTLD_NOW);
        setFor=framework ? (Boolean (*)(CFStringRef,CFStringRef,Boolean,CFDictionaryRef))dlsym(framework,"TCCAccessSetForBundleIdWithOptions") : NULL;
        resetFor=framework ? (Boolean (*)(CFStringRef,CFStringRef))dlsym(framework,"TCCAccessResetForBundleId") : NULL;
    });
    if (value<0 ? !resetFor : !setFor) return "unsupported";
    Boolean ok=false;
    @autoreleasepool {
        NSString *s=[NSString stringWithUTF8String:tcc], *b=[NSString stringWithUTF8String:bundle];
        NSDictionary *options=@{@"auth_value":@(value)};   /* 2 allowed, 0 denied: tccd's version-2 answer */
        ok=s && b && (value<0 ? resetFor((__bridge CFStringRef)s,(__bridge CFStringRef)b)
                              : setFor((__bridge CFStringRef)s,(__bridge CFStringRef)b,value==2,(__bridge CFDictionaryRef)options));
    }
    if (ok) return "done";
    mach_port_t port=MACH_PORT_NULL;
    if (bootstrap_look_up(bootstrap_port,"com.apple.tccd",&port)!=KERN_SUCCESS) return "no-tcc";
    mach_port_deallocate(mach_task_self(),port);
    return "failed";
}
/* The place, through locationd: "done" once it was told, else "no-locationd", "unsupported" (no such call) or "failed" (the call raised). */
static const char *CVPrivacyLocation(const char *bundle,int value,int always) {
    mach_port_t port=MACH_PORT_NULL;
    if (bootstrap_look_up(bootstrap_port,"com.apple.locationd.registration",&port)!=KERN_SUCCESS) return "no-locationd";
    mach_port_deallocate(mach_task_self(),port);
    dlopen("/System/Library/Frameworks/CoreLocation.framework/CoreLocation",RTLD_NOW);
    Class manager=NSClassFromString(@"CLLocationManager");
    SEL set=sel_registerName("setAuthorizationStatusByType:forBundleIdentifier:");
    if (![manager respondsToSelector:set]) return "unsupported";
    @try { @autoreleasepool {
        ((void (*)(Class,SEL,int,NSString *))objc_msgSend)(manager,set,value<0 ? 0 : value==0 ? 2 : always ? 3 : 4,[NSString stringWithUTF8String:bundle]);   /* CLAuthorizationStatus */
    } } @catch(NSException *exception) { fprintf(stderr,"frostline-privacy location %s\n",(exception.name ?: @"NSException").UTF8String); return "failed"; }
    return "done";
}
/* One service of bundle: "done" or why not. */
static const char *CVPrivacyOne(const char *bundle,const char *name,const char *tcc,int value) {
    if (!strncmp(name,"location",8)) return CVPrivacyLocation(bundle,value,name[8]!=0);
    if (!tcc) {
        cv_notification_privacy_fn set=(cv_notification_privacy_fn)dlsym(RTLD_DEFAULT,"cv_notification_privacy");
        int rc=set ? set(bundle,value) : ENOTSUP;
        return !rc ? "done" : rc==ENOTSUP ? "no-engine" : "failed";
    }
    cv_tccd_stub_privacy_fn stub=(cv_tccd_stub_privacy_fn)dlsym(RTLD_DEFAULT,"cv_tccd_stub_privacy");
    int rc=stub ? stub(bundle,tcc,value) : ENOTCONN;
    if (rc!=ENOTCONN) return rc ? "failed" : "done";
    return CVPrivacyTCC(bundle,tcc,value);
}
- (void)followPrivacy {
    const char *e=getenv("FROSTLINE_LIVE_PRIVACY");
    if (e && e[0]=='0' && !e[1]) { fprintf(stderr,"frostline-privacy off\n"); return; }
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.privacy",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!stat(CV_PRIVACY_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickPrivacy,"privacy-request",^{
            /* as the push follower: one open (no link followed, never blocking), the seen check on that same file */
            int fd=open(CV_PRIVACY_FILE,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK); if (fd<0) return;
            struct stat st; if (fstat(fd,&st) || !S_ISREG(st.st_mode)) { close(fd); return; }
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) { close(fd); return; }
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            char bundle[256]="-", service[32]="-"; unsigned long long seq=0; int value=0;
            int got=CVReadPrivacy(fd,&seq,&value,bundle,sizeof bundle,service,sizeof service); close(fd);
            const char *outcome="malformed", *failed="-";
            if (got) @autoreleasepool {
                cv_app_bundles_fn apps=(cv_app_bundles_fn)dlsym(RTLD_DEFAULT,"cv_runningboard_application_bundles");
                NSArray *running=apps ? apps() : nil;
                if (![running containsObject:[NSString stringWithUTF8String:bundle]]) outcome="not-running";
                else {
                    outcome="done";
                    for (size_t i=0; i<sizeof cvPrivacyServices/sizeof cvPrivacyServices[0]; i++) {
                        if (!strcmp(service,"all") ? !strcmp(cvPrivacyServices[i].name,"location-always") : strcmp(service,cvPrivacyServices[i].name)) continue;
                        const char *one=CVPrivacyOne(bundle,cvPrivacyServices[i].name,cvPrivacyServices[i].tcc,value);
                        fprintf(stderr,"frostline-privacy seq=%llu bundle=%s service=%s value=%d outcome=%s\n",seq,bundle,cvPrivacyServices[i].name,value,one);
                        /* "all" without a location service: run.py hosts one only for an app that declares its use of the place, and no other app can
                         * have that right. The rest is set, and "done" names the one that was left out. */
                        if (!strcmp(service,"all") && !strcmp(one,"no-locationd")) { if (!strcmp(outcome,"done")) failed=cvPrivacyServices[i].name; continue; }
                        if (strcmp(one,"done") && !strcmp(outcome,"done")) { outcome=one; failed=cvPrivacyServices[i].name; }   /* the first; the rest still go */
                    }
                }
            }
            fprintf(stderr,"frostline-privacy seq=%llu bundle=%s service=%s outcome=%s failed=%s\n",seq,bundle,service,outcome,failed);
            char line[128]; int n=snprintf(line,sizeof line,"seq=%llu outcome=%s service=%s\n",seq,outcome,failed);
            CVWriteFramesStatus("/frames/.privacy-status.tmp","/frames/privacy-status",line,n,sizeof line);
        });
        fprintf(stderr,"frostline-privacy watching %s\n",CV_PRIVACY_FILE);
    });
}
/* device face-id: who stands in front of the phone, as the Simulator's Features > Face ID menu says it. The core writes
 * "<seq>\n<status|unenroll|enroll|match|no-match>\n" (tmp then rename) to CV_FACE_FILE; the host does what that menu does on a Mac and
 * answers "seq=<seq> outcome=<word> enrolled=<0|1> asking=<0|1>\n" in /frames/face-status. An iOS for the simulator has no sensor: its own
 * BiometricKit reads whether a face is enrolled from the state of one notification and takes two others as what the sensor saw.
 * Everything after that is iOS's: the sheet, the tries, the codes. No answer of iOS's is written here. A face is heard only while iOS
 * looks for one, so without Face ID's sheet (system_sheet.h) the outcome is "not-asked" and nothing is posted. Any app can post these
 * names itself, on a Mac's simulator as here: they are a test's hand, no boundary.
 * Enrolled stays enrolled at the phone's next start (as a permission does): a file in the phone's home, looked at once at the start. */
#define CV_FACE_FILE "/frames/face-request"
/* face-request parser (begin): plain C, compiled on the host by canon/stack/runner/tests/test_face_request.py */
#define CV_FACE_MAX 64
enum { CV_FACE_UNENROLL, CV_FACE_ENROLL, CV_FACE_STATUS, CV_FACE_MATCH, CV_FACE_NO_MATCH };
static const char *const cvFaceWords[]={"unenroll","enroll","status","match","no-match"};
/* The request's word as its place in cvFaceWords, -1 for a request that is not "<digits>\n<word>\n". *seq is set once the first line is digits. */
static int CVReadFace(int fd,unsigned long long *seq) {
    char b[CV_FACE_MAX+1]; size_t n=0; ssize_t r;
    while (n<CV_FACE_MAX && (r=read(fd,b+n,CV_FACE_MAX-n))>0) n+=(size_t)r;
    if (n==CV_FACE_MAX || n<2 || b[n-1]!='\n' || memchr(b,0,n)) return -1;
    b[n-1]=0;
    char *nl=strchr(b,'\n'); if (!nl || nl==b) return -1;
    *nl=0;
    for (char *c=b; *c; c++) if (*c<'0' || *c>'9') return -1;
    errno=0; unsigned long long v=strtoull(b,NULL,10); if (errno) return -1;
    *seq=v;
    for (int i=0; i<(int)(sizeof cvFaceWords/sizeof cvFaceWords[0]); i++) if (!strcmp(nl+1,cvFaceWords[i])) return i;
    return -1;
}
/* face-request parser (end) */
extern void linux_display_notify_client(int on) __attribute__((weak_import));   /* launcher.c */
extern long cv_system_sheet_up_ms(const char *bundle) __attribute__((weak_import));   /* arm-display/system_sheet.h; -1 = not up */
extern void cv_system_overlay_fold(void) __attribute__((weak_import));   /* arm-display/system_alert.m: what it shows is laid out anew */
static long CVFaceAsked(void) { return cv_system_sheet_up_ms ? cv_system_sheet_up_ms("com.apple.LocalAuthenticationUIService") : -1; }
static int cvFaceToken=NOTIFY_TOKEN_INVALID;   /* kept: the state lives as long as somebody holds its name */
/* the notification whose state says "enrolled": held here from the first use on; 0 when there is no server to hold it */
static int CVFaceHeld(void) {
    if (cvFaceToken!=NOTIFY_TOKEN_INVALID) return 1;
    if (linux_display_notify_client) linux_display_notify_client(1);
    uint32_t why=notify_register_check("com.apple.BiometricKit.enrollmentChanged",&cvFaceToken);
    if (why!=NOTIFY_STATUS_OK) { cvFaceToken=NOTIFY_TOKEN_INVALID; fprintf(stderr,"frostline-face no notification server status=%u\n",why); }
    return why==NOTIFY_STATUS_OK;
}
static int CVFaceEnroll(int on) {
    return CVFaceHeld() && notify_set_state(cvFaceToken,(uint64_t)on)==NOTIFY_STATUS_OK && notify_post("com.apple.BiometricKit.enrollmentChanged")==NOTIFY_STATUS_OK;
}
/* what the sensor saw: a face on an iPhone, a finger on an iPad (every iPad profile has Touch ID in its top button: the record's touch-id) */
static const char *CVFaceName(int match) {
    if (fl_screen_is_pad()) return match ? "com.apple.BiometricKit_Sim.fingerTouch.match" : "com.apple.BiometricKit_Sim.fingerTouch.nomatch";
    return match ? "com.apple.BiometricKit_Sim.pearl.match" : "com.apple.BiometricKit_Sim.pearl.nomatch";
}
/* The face stays in front of the phone until iOS has had time to see it: the sheet is up before iOS looks for a face, by most of a second at a
 * phone's first question, and one shown before that is lost (MEASURED iOS 26.5: at once and at 0.6 s lost, at 1.1 s seen; seven wrong faces in
 * a row are the same "Face Not Recognized" as one). So a new sheet is shown the face from 0.6 s (`from`) to 2.1 s, an older one once.
 * Each wrong finger is a try of its own (MEASURED: six of them end the question, -1), so that one is shown once, when iOS surely looks: from 2.1 s.
 * Returns 1 = shown, 0 = no sheet, -1 = failed. */
static int CVFaceShow(const char *name,long from) {
    int shown=0;
    for (long last=-1, up; (up=CVFaceAsked())>=last && up>=0; last=up) {   /* another sheet than the first is another question */
        if (up<from) { usleep((useconds_t)(from-up)*1000); continue; }
        if (shown && up>2100) break;
        if (!CVFaceHeld() || notify_post(name)!=NOTIFY_STATUS_OK) return -1;
        shown=1;
        if (up>2100) break;
        usleep(300000);
    }
    return shown;
}
- (void)followFace {
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.face",DISPATCH_QUEUE_SERIAL);
        NSString *kept=[NSHomeDirectory() stringByAppendingPathComponent:@"Library/Frostline/face-enrolled"];
        if (!access(kept.fileSystemRepresentation,F_OK)) fprintf(stderr,"frostline-face kept enrolled=%d\n",CVFaceEnroll(1));
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!stat(CV_FACE_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickFace,"face-request",^{
            int fd=open(CV_FACE_FILE,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK); if (fd<0) return;
            struct stat st; if (fstat(fd,&st) || !S_ISREG(st.st_mode)) { close(fd); return; }
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) { close(fd); return; }
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            unsigned long long seq=0; int word=CVReadFace(fd,&seq); close(fd);
            const char *outcome="done"; uint64_t enrolled=0;
            if (word<0) outcome="malformed";
            else if (word==CV_FACE_ENROLL || word==CV_FACE_UNENROLL) {
                if (!CVFaceEnroll(word==CV_FACE_ENROLL)) outcome="failed";
                else if (word==CV_FACE_UNENROLL) unlink(kept.fileSystemRepresentation);
                else {
                    [NSFileManager.defaultManager createDirectoryAtPath:kept.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
                    /* the app can put a link there: none is followed */
                    unlink(kept.fileSystemRepresentation);
                    int mark=open(kept.fileSystemRepresentation,O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC,0644);
                    if (mark>=0) close(mark);
                    else fprintf(stderr,"frostline-face enrolled until the phone's end: its home takes no file\n");
                }
            } else if (word==CV_FACE_MATCH || word==CV_FACE_NO_MATCH) {
                int shown=CVFaceShow(CVFaceName(word==CV_FACE_MATCH),word==CV_FACE_NO_MATCH && fl_screen_is_pad() ? 2100 : 600);
                if (shown<=0) outcome=shown ? "failed" : "not-asked";
            }
            int asking=CVFaceAsked()>=0;
            if (word>=0 && CVFaceHeld()) (void)notify_get_state(cvFaceToken,&enrolled);   /* an app can have enrolled a face itself, before any word of ours */
            fprintf(stderr,"frostline-face seq=%llu word=%s outcome=%s enrolled=%d asking=%d\n",seq,word<0 ? "-" : cvFaceWords[word],outcome,enrolled!=0,asking);
            char line[96]; int n=snprintf(line,sizeof line,"seq=%llu outcome=%s enrolled=%d asking=%d\n",seq,outcome,enrolled!=0,asking);
            CVWriteFramesStatus("/frames/.face-status.tmp","/frames/face-status",line,n,sizeof line);
        });
    });
}
/* device location: the device's simulated location, as `xcrun simctl location` sets it. The core writes CV_LOCATION_FILE:
 *   "<seq>\nset\n<lat> <lon>\n"                    one fixed coordinate;
 *   "<seq>\nroute <ms>\n<lat> <lon>\n" x 2..2401   a route the core already spaced at one point per <ms>, played from the
 *                                                   first point; the last point stays when it ends;
 *   "<seq>\nclear\n"                                no simulated location.
 * This host feeds locationd's simulated provider through CoreLocation's CLSimulationManager (the client of locationd's
 * com.apple.locationd.simulation service; frostline-locationsim, `up --location`, does the same at launch) and answers
 * "seq=<seq> outcome=<done|no-locationd|exception|malformed> points=<n>\n" in /frames/location-status (exception: a CoreLocation
 * call raised; DisplayHost goes on). A request this host can carry out ends a route that is playing; a malformed one, or one
 * with no location service or no CLSimulationManager, leaves it. Any process in the device can write the request, and an app
 * can call CLSimulationManager itself: the status is the
 * device's own report, and a test asserts what the app then shows. A file already there when the watch starts is not carried out. */
#define CV_LOCATION_FILE "/frames/location-request"
/* location-request parser (begin): plain C, compiled on the host by canon/stack/runner/tests/test_location_request.py */
#define CV_LOCATION_MAX (64*1024)   /* the core's publish cap */
#define CV_LOCATION_POINTS 2401   /* 40 minutes at one point a second; 23 bytes a point at most */
typedef struct { double lat, lon; } cv_location_point;
/* One coordinate number: an optional '-', 1 to intDigits digits, then optionally '.' and 1 to 8 digits; *end past it. */
static int CVLocationNumber(const char *p,int intDigits,double *out,const char **end) {
    const char *c=p; double sign=1, v=0, scale=1; int n=0;
    if (*c=='-') { sign=-1; c++; }
    while (*c>='0' && *c<='9') { if (++n>intDigits) return 0; v=v*10+(*c-'0'); c++; }
    if (!n) return 0;
    if (*c=='.') {
        c++; n=0;
        while (*c>='0' && *c<='9') { if (++n>8) return 0; scale/=10; v+=(*c-'0')*scale; c++; }
        if (!n) return 0;
    }
    *out=sign*v; *end=c; return 1;
}
/* The request's fields, or 0 for one that is not the grammar above. *seq is set once the first line is digits, so a bad request
 * is still answered (malformed) under its own seq. kind: 0 set, 1 route, 2 clear. */
static int CVReadLocation(int fd,unsigned long long *seq,int *kind,unsigned *intervalMs,cv_location_point *points,size_t *count) {
    char *b=malloc(CV_LOCATION_MAX+1); if (!b) return 0;
    size_t n=0; ssize_t r; int ok=0;
    while (n<CV_LOCATION_MAX && (r=read(fd,b+n,CV_LOCATION_MAX-n))>0) n+=(size_t)r;
    char extra;
    if ((n==CV_LOCATION_MAX && read(fd,&extra,1)>0) || n<2 || b[n-1]!='\n' || memchr(b,0,n)) goto out;
    b[n]=0;
    char *line=b, *nl=strchr(line,'\n');
    if (nl==line) goto out;
    for (char *c=line; c<nl; c++) if (*c<'0' || *c>'9') goto out;
    *nl=0; errno=0; unsigned long long v=strtoull(line,NULL,10); if (errno) goto out;
    *seq=v;
    line=nl+1; nl=strchr(line,'\n'); if (!nl) goto out;   /* "<seq>\n" alone */
    *nl=0;
    if (!strcmp(line,"set")) *kind=0;
    else if (!strcmp(line,"clear")) *kind=2;
    else if (!strncmp(line,"route ",6)) {
        const char *c=line+6; unsigned ms=0; int d=0;
        while (*c>='0' && *c<='9') { if (++d>5) goto out; ms=ms*10+(unsigned)(*c-'0'); c++; }
        if (!d || *c || line[6]=='0' || ms<100 || ms>60000) goto out;
        *kind=1; *intervalMs=ms;
    } else goto out;
    size_t got=0;
    for (line=nl+1; *line; line=nl+1) {
        nl=strchr(line,'\n');   /* every line ends in one: b ends in '\n' */
        const char *c; double lat, lon;
        if (got==CV_LOCATION_POINTS || !CVLocationNumber(line,2,&lat,&c) || *c!=' ' || !CVLocationNumber(c+1,3,&lon,&c) || c!=nl) goto out;
        if (lat<-90 || lat>90 || lon<-180 || lon>180) goto out;
        points[got].lat=lat; points[got].lon=lon; got++;
    }
    if ((*kind==0 && got!=1) || (*kind==1 && got<2) || (*kind==2 && got)) goto out;
    *count=got; ok=1;
out:
    free(b);
    return ok;
}
/* location-request parser (end) */
static dispatch_source_t cvLocationRoute;   /* the route playing, on the location queue */
typedef struct { double latitude, longitude; } cv_location_coordinate;   /* CLLocationCoordinate2D: DisplayHost does not link CoreLocation */
/* The one CLSimulationManager this host keeps (CoreLocation loaded once: DisplayHost does not link it), so its connection to
 * locationd stays up across calls, as frostline-locationsim keeps its own; nil when CoreLocation has none. On the location queue. */
static Class cvLocationClass;
static id CVLocationManager(void) {
    static id manager;
    static dispatch_once_t once;
    dispatch_once(&once,^{
        if (!dlopen("/System/Library/Frameworks/CoreLocation.framework/CoreLocation",RTLD_NOW)) return;
        Class mc=NSClassFromString(@"CLSimulationManager"); cvLocationClass=NSClassFromString(@"CLLocation");
        if (!mc || !cvLocationClass) return;
        @try {
            id made=[mc new];
            ((void (*)(id,SEL,unsigned char))objc_msgSend)(made,sel_registerName("setLocationDeliveryBehavior:"),0);
            ((void (*)(id,SEL,unsigned char))objc_msgSend)(made,sel_registerName("setLocationRepeatBehavior:"),1);   /* the last fix repeats */
            manager=made;
        } @catch(NSException *exception) { fprintf(stderr,"frostline-location manager %s\n",(exception.name ?: @"NSException").UTF8String); }
    });
    return manager;
}
/* One fix to locationd's simulated provider; start once per request. 1 when fed, 0 when CoreLocation has no
 * CLSimulationManager, -1 when it raised (as the privacy gateway, an exception never ends DisplayHost: SEC-2656 N4). */
static int CVLocationFeed(cv_location_point p,double course,double speed,BOOL start) {
    id manager=CVLocationManager();
    if (!manager) return 0;
    @try { @autoreleasepool {
        id fix=((id (*)(id,SEL,cv_location_coordinate,double,double,double,double,double,NSDate *))objc_msgSend)([cvLocationClass alloc],
                 sel_registerName("initWithCoordinate:altitude:horizontalAccuracy:verticalAccuracy:course:speed:timestamp:"),
                 (cv_location_coordinate){p.lat,p.lon},0.0,5.0,5.0,course,speed,[NSDate date]);
        ((void (*)(id,SEL))objc_msgSend)(manager,sel_registerName("clearSimulatedLocations"));
        ((void (*)(id,SEL,id))objc_msgSend)(manager,sel_registerName("appendSimulatedLocation:"),fix);
        ((void (*)(id,SEL))objc_msgSend)(manager,sel_registerName("flush"));
        if (start) { ((void (*)(id,SEL))objc_msgSend)(manager,sel_registerName("startLocationSimulation")); ((void (*)(id,SEL))objc_msgSend)(manager,sel_registerName("flush")); }
    } } @catch(NSException *exception) { fprintf(stderr,"frostline-location feed %s\n",(exception.name ?: @"NSException").UTF8String); return -1; }
    return 1;
}
/* No simulated location: the route stops and locationd's simulation ends. As CVLocationFeed: 1, 0 or -1. */
static int CVLocationStop(void) {
    if (cvLocationRoute) { dispatch_source_cancel(cvLocationRoute); cvLocationRoute=nil; }
    id manager=CVLocationManager();
    if (!manager) return 0;
    @try {
        ((void (*)(id,SEL))objc_msgSend)(manager,sel_registerName("clearSimulatedLocations"));
        ((void (*)(id,SEL))objc_msgSend)(manager,sel_registerName("stopLocationSimulation"));
        ((void (*)(id,SEL))objc_msgSend)(manager,sel_registerName("flush"));
    } @catch(NSException *exception) { fprintf(stderr,"frostline-location stop %s\n",(exception.name ?: @"NSException").UTF8String); return -1; }
    return 1;
}
/* The bearing in degrees from a to b, for the fix's course. */
static double CVLocationCourse(cv_location_point a,cv_location_point b) {
    double f1=a.lat*M_PI/180, f2=b.lat*M_PI/180, dl=(b.lon-a.lon)*M_PI/180;
    double c=atan2(sin(dl)*cos(f2),cos(f1)*sin(f2)-sin(f1)*cos(f2)*cos(dl))*180/M_PI;
    return c<0 ? c+360 : c;
}
static double CVLocationMeters(cv_location_point a,cv_location_point b) {
    double f1=a.lat*M_PI/180, f2=b.lat*M_PI/180, df=f2-f1, dl=(b.lon-a.lon)*M_PI/180;
    double h=sin(df/2)*sin(df/2)+cos(f1)*cos(f2)*sin(dl/2)*sin(dl/2);
    h=h<0 ? 0 : h>1 ? 1 : h;   /* rounding near opposite points: never NaN */
    return 2*6371000.0*atan2(sqrt(h),sqrt(1-h));
}
- (void)followLocation {
    const char *e=getenv("FROSTLINE_LIVE_LOCATION");
    if (e && e[0]=='0' && !e[1]) { fprintf(stderr,"frostline-location off\n"); return; }
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.location",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!stat(CV_LOCATION_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickLocation,"location-request",^{
            /* as the push follower: one open (no link followed, never blocking), the seen check on that same file */
            int fd=open(CV_LOCATION_FILE,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK); if (fd<0) return;
            struct stat st; if (fstat(fd,&st) || !S_ISREG(st.st_mode)) { close(fd); return; }
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) { close(fd); return; }
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            cv_location_point *points=malloc(sizeof(cv_location_point)*CV_LOCATION_POINTS);
            unsigned long long seq=0; int kind=-1; unsigned ms=0; size_t count=0;
            int got=points && CVReadLocation(fd,&seq,&kind,&ms,points,&count); close(fd);
            const char *outcome="malformed";
            mach_port_t port=MACH_PORT_NULL;
            if (!got) outcome="malformed";
            else if (bootstrap_look_up(bootstrap_port,"com.apple.locationd.simulation",&port)!=KERN_SUCCESS) outcome="no-locationd";
            else if (mach_port_deallocate(mach_task_self(),port), !CVLocationManager()) outcome="no-locationd";   /* the route playing stays */
            else {
                if (cvLocationRoute) { dispatch_source_cancel(cvLocationRoute); cvLocationRoute=nil; }
                int fed=kind==2 ? CVLocationStop() : CVLocationFeed(points[0],count>1 ? CVLocationCourse(points[0],points[1]) : -1,
                                                                    count>1 ? CVLocationMeters(points[0],points[1])*1000.0/ms : -1,YES);
                if (fed<0) outcome="exception";
                else if (!fed) outcome="no-locationd";
                else if (kind==2) outcome="done";
                else {
                    outcome="done";
                    if (kind==1) {
                        __block size_t next=1; size_t total=count; unsigned every=ms;
                        cv_location_point *route=points; points=NULL;   /* the timer owns them now */
                        dispatch_source_t t=dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER,0,0,q);
                        dispatch_source_set_timer(t,dispatch_time(DISPATCH_TIME_NOW,(int64_t)every*NSEC_PER_MSEC),(uint64_t)every*NSEC_PER_MSEC,(uint64_t)every*NSEC_PER_MSEC/10);
                        dispatch_source_set_event_handler(t,^{
                            cv_location_point a=route[next], b=route[next+1<total ? next+1 : next];
                            double course=next+1<total ? CVLocationCourse(a,b) : CVLocationCourse(route[next-1],a);
                            double speed=next+1<total ? CVLocationMeters(a,b)*1000.0/every : 0;
                            if (CVLocationFeed(a,course,speed,NO)<0) next=total-1;   /* it raised: the route ends here */
                            if (++next==total) {
                                fprintf(stderr,"frostline-location route ended at %.6f %.6f\n",a.lat,a.lon);
                                /* only the live route's timer fires: a replaced one was cancelled on this queue */
                                if (cvLocationRoute) { dispatch_source_cancel(cvLocationRoute); cvLocationRoute=nil; }
                            }
                        });
                        dispatch_source_set_cancel_handler(t,^{ free(route); });
                        cvLocationRoute=t;
                        dispatch_resume(t);
                    }
                }
            }
            free(points);
            fprintf(stderr,"frostline-location seq=%llu kind=%d points=%zu every_ms=%u outcome=%s\n",seq,kind,count,ms,outcome);
            char line[128]; int n=snprintf(line,sizeof line,"seq=%llu outcome=%s points=%zu\n",seq,outcome,got ? count : 0);
            CVWriteFramesStatus("/frames/.location-status.tmp","/frames/location-status",line,n,sizeof line);
        });
        fprintf(stderr,"frostline-location watching %s\n",CV_LOCATION_FILE);
    });
}
/* device open-url, universal links (steal-land-1): an https link the app claims (applinks:) reaches it as a device hands one over
 * once the domain is verified: a browsing-web NSUserActivity in a UIActivityContinuationAction, sent to the app's scene like the
 * UIOpenURLAction above, and UIKit calls scene:continueUserActivity: / application:continueUserActivity:restorationHandler:. No
 * apple-app-site-association file is fetched (swcd is not hosted): the core matched the link against the app's own entitlement.
 * The core writes "<seq>\n<bundle id>\n<https link>\n" (tmp then rename) to CV_ACTIVITY_FILE; this host answers
 * "seq=<seq> outcome=<word>\n" in /frames/activity-status: sent, not-running (no app scene), unsupported (the runtime has no
 * activity-continuation action), failed or malformed. The action is built as UIKit builds it (MEASURED lab 9, 4.38.38:
 * +[UISActivityContinuationAction buildWithUserActivity:completion:], whose completion ran at once in the app, settings 5 = the
 * activity type, 6 = the update time, 7 = userActivityData); if the completion does not run within a second, the same three
 * settings are set on the action by hand from -[NSUserActivity _createUserActivityDataWithSaving:options:error:]. Any process in
 * the device can write the request (DisplayHost and the apps share one uid), so the link goes only to the app scene the display
 * shows, and the status is the device's own report. A file already there when the watch starts is not carried out. */
#define CV_ACTIVITY_FILE "/frames/activity-request"
#define CV_ACTIVITY_MAX 4400
/* "<digits>\n<bundle id>\n<https URL>\n" within CV_ACTIVITY_MAX bytes, or 0; the URL has no whitespace or control byte */
static int CVReadActivity(int fd,unsigned long long *seq,char *bundle,size_t bundleSize,char *link,size_t linkSize) {
    static char b[CV_ACTIVITY_MAX+1]; size_t n=0; ssize_t r;
    while (n<CV_ACTIVITY_MAX && (r=read(fd,b+n,CV_ACTIVITY_MAX-n))>0) n+=(size_t)r;
    char extra; int more=n==CV_ACTIVITY_MAX && read(fd,&extra,1)>0;
    if (more || !n || b[n-1]!='\n') return 0;
    b[n-1]=0;
    char *nl=strchr(b,'\n'); if (!nl || nl==b) return 0;
    for (char *c=b; c<nl; c++) if (*c<'0' || *c>'9') return 0;
    errno=0; unsigned long long v=strtoull(b,NULL,10); if (errno) return 0;
    char *id=nl+1, *nl2=strchr(id,'\n'); if (!nl2 || nl2==id || (size_t)(nl2-id)>=bundleSize) return 0;
    for (char *c=id; c<nl2; c++) if (!((*c>='a'&&*c<='z')||(*c>='A'&&*c<='Z')||(*c>='0'&&*c<='9')||*c=='.'||*c=='-')) return 0;
    if (*id=='.' || *id=='-') return 0;
    char *u=nl2+1; size_t len=strlen(u);
    if (!len || len>=linkSize || strncmp(u,"https://",8)) return 0;
    for (char *c=u; *c; c++) if ((unsigned char)*c<=' ' || *c==0x7f) return 0;
    memcpy(bundle,id,(size_t)(nl2-id)); bundle[nl2-id]=0;
    memcpy(link,u,len+1); *seq=v;
    return 1;
}
/* the continuation action for a browsing-web activity with url, or nil (and *why the reason) */
static id CVActivityAction(NSURL *url,const char **why) {
    Class A=NSClassFromString(@"UIActivityContinuationAction"), M=NSClassFromString(@"BSMutableSettings");
    if (!A) { *why="unsupported"; return nil; }
    NSUserActivity *activity=[[NSUserActivity alloc] initWithActivityType:NSUserActivityTypeBrowsingWeb];
    activity.webpageURL=url;
    __block id built=nil;
    SEL build=sel_registerName("buildWithUserActivity:completion:");
    if ([A respondsToSelector:build]) {
        dispatch_semaphore_t done=dispatch_semaphore_create(0);
        void (^completion)(id)=^(id action) { @synchronized(done) { built=action; } dispatch_semaphore_signal(done); };
        ((void (*)(id,SEL,id,id))objc_msgSend)((id)A,build,activity,completion);
        if (dispatch_semaphore_wait(done,dispatch_time(DISPATCH_TIME_NOW,NSEC_PER_SEC))) fprintf(stderr,"frostline-activity build did not complete\n");
        @synchronized(done) { if (built) return built; }
    }
    SEL makeData=sel_registerName("_createUserActivityDataWithSaving:options:error:"), init=sel_registerName("initWithInfo:responder:");
    if (!M || ![activity respondsToSelector:makeData] || ![A instancesRespondToSelector:init]) { *why="unsupported"; return nil; }
    NSError *error=nil;
    NSData *data=((id (*)(id,SEL,BOOL,id,NSError **))objc_msgSend)(activity,makeData,NO,nil,&error);
    if (![data isKindOfClass:NSData.class]) { *why="failed"; fprintf(stderr,"frostline-activity no data error=%s\n",error.description.UTF8String ?: "-"); return nil; }
    id info=[M new];
    ((void (*)(id,SEL,id,NSUInteger))objc_msgSend)(info,sel_registerName("setObject:forSetting:"),NSUserActivityTypeBrowsingWeb,5);
    ((void (*)(id,SEL,id,NSUInteger))objc_msgSend)(info,sel_registerName("setObject:forSetting:"),[NSDate date],6);
    ((void (*)(id,SEL,id,NSUInteger))objc_msgSend)(info,sel_registerName("setObject:forSetting:"),data,7);
    return ((id (*)(id,SEL,id,id))objc_msgSend)([A alloc],init,info,nil);
}
- (void)followActivity {
    const char *e=getenv("FROSTLINE_LIVE_ACTIVITY");
    if (e && e[0]=='0' && !e[1]) { fprintf(stderr,"frostline-activity off\n"); return; }
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.activity",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!stat(CV_ACTIVITY_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickActivity,"activity-request",^{
            /* one open and the seen check on that same file; O_NONBLOCK + S_ISREG: a FIFO or device cannot hang the follower */
            int fd=open(CV_ACTIVITY_FILE,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK); if (fd<0) return;
            struct stat st; if (fstat(fd,&st) || !S_ISREG(st.st_mode)) { close(fd); return; }
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) { close(fd); return; }
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            static char bundle[256], link[CV_ACTIVITY_MAX];
            unsigned long long seq=0; const char *outcome="malformed";
            int got=CVReadActivity(fd,&seq,bundle,sizeof bundle,link,sizeof link); close(fd);
            if (got) @autoreleasepool {
                @try {
                    NSURL *url=[NSURL URLWithString:@(link)];
                    /* the app scene the display shows now (display.c: the provider's open-url target), as notifications reach it */
                    int (*send)(void *)=(int (*)(void *))dlsym(RTLD_DEFAULT,"cv_display_send_scene_actions");
                    if (!url || ![url.scheme.lowercaseString isEqualToString:@"https"] || !url.host.length) outcome="malformed";
                    else if (!send) outcome="unsupported";
                    else {
                        const char *why="failed";
                        id action=CVActivityAction(url,&why);
                        if (!action) outcome=why;
                        else {
                            int sent=send((__bridge void *)[NSSet setWithObject:action]);
                            outcome=!sent ? "sent" : sent==EAGAIN ? "not-running" : "failed";
                        }
                    }
                } @catch (id thrown) { outcome="failed"; }
            }
            fprintf(stderr,"frostline-activity seq=%llu bundle=%s outcome=%s\n",seq,got ? bundle : "-",outcome);   /* never the link */
            char line[64]; int n=snprintf(line,sizeof line,"seq=%llu outcome=%s\n",seq,outcome);
            CVWriteFramesStatus("/frames/.activity-status.tmp","/frames/activity-status",line,n,sizeof line);
        });
        fprintf(stderr,"frostline-activity watching %s\n",CV_ACTIVITY_FILE);
    });
}
/* device media add (simctl addmedia): the core writes the inbox /frames/media-in and then CV_MEDIA_FILE; this host only starts the
 * import helper (frostline-mediaimport, runtime/linux-media-import: the demand-armed job with no names that launcher.c
 * cv_media_import_start starts), which reads the request, imports and answers in /frames/media-status. Any process in the device
 * can write the request, and the helper's Photos and AddressBook grants then import its files: as for privacy-request, a test
 * convenience, not a boundary. A file already there when the watch starts is not carried out. */
#define CV_MEDIA_FILE "/frames/media-request"
typedef int (*cv_media_import_start_fn)(void);
typedef int (*cv_flag_fn)(void);
- (void)followMedia {
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.media",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0;
        { struct stat st; if (!lstat(CV_MEDIA_FILE,&st)) { seenTime=st.st_mtimespec; seenIno=st.st_ino; } }
        CVSceneFileFollow(q,&cvSceneKickMedia,"media-request",^{
            struct stat st; if (lstat(CV_MEDIA_FILE,&st) || !S_ISREG(st.st_mode)) return;
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) return;
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            /* Photos and Contacts let the helper in only through a TCC service: the genuine tccd job or this host's stub (both
             * honour its entitlement). With neither nothing is imported, and the answer says why. */
            cv_flag_fn stubOn=(cv_flag_fn)dlsym(RTLD_DEFAULT,"cv_tccd_stub_running"), jobOn=(cv_flag_fn)dlsym(RTLD_DEFAULT,"cv_tccd_job_hosted");
            if (!(stubOn && stubOn()==1) && !(jobOn && jobOn()==1)) {
                fprintf(stderr,"frostline-media request started=no-privacy-service\n");
                CVWriteFramesStatus("/frames/.media-status.tmp","/frames/media-status","outcome=no-privacy-service\n",27,40);
                return;
            }
            cv_media_import_start_fn start=(cv_media_import_start_fn)dlsym(RTLD_DEFAULT,"cv_media_import_start");
            int rc=start ? start() : -1;
            fprintf(stderr,"frostline-media request started=%d\n",rc);
            if (rc<0) CVWriteFramesStatus("/frames/.media-status.tmp","/frames/media-status","outcome=no-helper\n",19,32);
        });
        fprintf(stderr,"frostline-media watching %s\n",CV_MEDIA_FILE);
    });
}
/* The hinge (iOS 27.2 for the iPhone Duo; the ordinary 27.2 has none of these classes, and its UIHinge says nothing). It reaches an app as
 * a scene setting, sceneHingeState, and only while the app listens: the first UIHingeInteraction or onHingeChange of a scene sets the
 * client setting wantsSceneHingeState, the scene's host then says the state and each change of it, and takes it back when the last one has
 * gone (READ: -[_UISceneHingeStateHostComponent scene:didUpdateClientSettings:], _flushHingeStateToClientIfNeeded). This host has no such
 * component, so it does the same by hand. */
static id CVHingeAt(const fl_posture *at) {   /* NULL: as the phone is folded now */
    fl_posture now; if (at) now=*at; else @synchronized([CVFrontBoardHostScene class]) { now=*CVPostureNow(); }
    Class state=NSClassFromString(@"_UISceneHingeState"); SEL make=@selector(hingeStateFromBuilder:);
    Method m=state?class_getClassMethod(state,make):NULL;
    if (!now.screen || !m || strcmp(method_getTypeEncoding(m),"@24@0:8@?16")) return nil;
    static uint64_t names[FL_SCREENS_MAX]; static dispatch_once_t once;   /* a hinge has a name of its own on each screen */
    dispatch_once(&once,^{ for (int k=0;k<FL_SCREENS_MAX;k++) do arc4random_buf(&names[k],sizeof names[k]); while (!names[k]); });
    const fl_screen_row *rows; fl_screens(&rows); const uint64_t name=names[now.screen-rows];
    __block BOOL whole=YES;
    id made=((id (*)(id,SEL,id))objc_msgSend)(state,make,^(id c) {
        SEL whole64[3]={@selector(setStatus:),@selector(setNextStatus:),@selector(setMagicPose:)}; long values[3]={now.status,0,0};   /* the next status: not known, as SpringBoard says it at rest */
        for (int k=0;k<3;k++) {
            if (!signature(c,whole64[k],"v24@0:8q16")) { whole=NO; continue; }
            ((void (*)(id,SEL,long))objc_msgSend)(c,whole64[k],values[k]);
        }
        if (signature(c,@selector(setAngleDegrees:),"v24@0:8d16")) ((void (*)(id,SEL,double))objc_msgSend)(c,@selector(setAngleDegrees:),now.angle*180/M_PI); else whole=NO;
        if (signature(c,@selector(setIdentifier:),"v24@0:8Q16")) ((void (*)(id,SEL,uint64_t))objc_msgSend)(c,@selector(setIdentifier:),name); else whole=NO;
    });
    return whole ? made : nil;
}
static BOOL CVSetHinge(id next, id state) {
    if (!signature(next,@selector(setSceneHingeState:),"v24@0:8@16")) return NO;
    ((void (*)(id,SEL,id))objc_msgSend)(next,@selector(setSceneHingeState:),state); return YES;
}
/* after each of the app's client settings, with the monitor held: what it asks of a phone with two screens */
- (void)screenAsked {
    if (!fl_screens(NULL)) return;
    [self hingeAsked]; [self clockAsked];
}
/* Its status bar across the top instead of in the column? Then the corner that the clock takes is another. */
- (void)clockAsked {
    if (!signature(_clientSettings,@selector(statusBarAxis),"q16@0:8")) return;
    long axis=((long (*)(id,SEL))objc_msgSend)(_clientSettings,@selector(statusBarAxis)); BOOL across=axis==0;
    if (across==_clockAcross) return;
    _clockAcross=across; fprintf(stderr,"frostline-posture the app's status bar lies %s (axis %ld)\n",across ? "across" : "in a column",axis);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{ [self standAgain]; });
}
- (void)standAgain {
    for (int tries=0;tries<5;tries++) {   /* as goToScreen: another change of the scene may come between */
        id params=nil, connection=nil, identity=nil;
        @synchronized(self) {
            if (_closed || !_createSent || !_parameters || !_connection || !_identity || _screenPending) return;   /* its first screen update says it */
            params=_parameters; connection=_connection; identity=_identity;
        }
        id settings=[params settings], next=[settings mutableCopy]; const fl_screen_row *on=CVScreenOf(settings);
        if (!on || !ownedFBSDispatch(settings,@selector(interfaceOrientation),"q16@0:8",0x213f8,NULL)) return;
        [self stand:next on:on orientation:(long)[(id<CVPinnedOwnedPortraitSettings>)settings interfaceOrientation]];
        if ([next isEqual:settings]) return;
        if ([self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:0 tag:"clock" completion:nil]) return;
    }
}
/* Did it begin or cease to listen? */
- (void)hingeAsked {
    BOOL wants=signature(_clientSettings,@selector(wantsSceneHingeState),"B16@0:8") &&
        ((BOOL (*)(id,SEL))objc_msgSend)(_clientSettings,@selector(wantsSceneHingeState));
    if (wants==_hingeWanted) return;
    _hingeWanted=wants;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{ [self sayHinge:NULL completion:nil]; });
}
- (BOOL)listensToHinge { @synchronized(self) { return _hingeWanted; } }
/* how the app stands on the lit screen (UIInterfaceOrientation) by what it was sent last: /frames/scene-orientation says it of a picture only */
- (long)stands {
    id settings=nil; @synchronized(self) { settings=[_parameters settings]; }
    if (!ownedFBSDispatch(settings,@selector(interfaceOrientation),"q16@0:8",0x213f8,NULL)) return 0;
    const long o=(long)[(id<CVPinnedOwnedPortraitSettings>)settings interfaceOrientation]; return o>=1 && o<=4 ? o : 0;
}
- (BOOL)inFront {
    id settings=nil; @synchronized(self) { settings=[_parameters settings]; }
    return signature(settings,@selector(isForeground),"B16@0:8") && ((BOOL (*)(id,SEL))objc_msgSend)(settings,@selector(isForeground));
}
/* AT: how the phone is folded, NULL: as it is now. YES: DONE runs with the app's answer */
- (BOOL)sayHinge:(const fl_posture *)at completion:(void (^_Nullable)(NSError *_Nullable error))done {
    for (int tries=0;tries<5;tries++) {   /* as goToScreen: another change of the scene may come between */
        id params=nil, connection=nil, identity=nil; BOOL wants=NO;
        @synchronized(self) {
            if (_closed || !_createSent || !_parameters || !_connection || !_identity) return NO;
            params=_parameters; connection=_connection; identity=_identity; wants=_hingeWanted;
        }
        id settings=[params settings], next=[settings mutableCopy], state=wants ? CVHingeAt(at) : nil;
        if (!CVSetHinge(next,state) || (wants && !state)) { fprintf(stderr,"frostline-posture hinge: the runtime's classes differ, the app is told nothing\n"); return NO; }
        if ([self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:0
                                tag:"hinge" completion:done]) {
            if (!at) fprintf(stderr,"frostline-posture hinge %s: %s\n",wants ? "listened to" : "no longer listened to",[[state description] UTF8String] ?: "(none)");
            return YES;
        }
    }
    return NO;
}
/* `frostline device posture` on a phone with two screens. The core writes one line to /frames/posture (screen_geometry.h fl_posture)
 * and reads the answer in /frames/posture-status:
 *   seq=<n> scenes= sent= applied= failed= shown=<0|1> ms= stands=<UIInterfaceOrientation of the app, 0: no app> [error=<word>]
 * Every scene this host made goes to the screen in one settings update each; a scene that is not up yet goes when it is, and one
 * made later starts there. The answer is written when the apps have applied the update (at most CV_POSTURE_S) and the picture that
 * leaves this process is the new screen's; an app behind the home screen or the lock screen draws none, and nobody waits for it. The file that is there when the phone starts is how it starts (CVPostureNow).
 * An app that listens to the hinge hears it move (MEASURED on Apple's simulator, a fold of 0.6 s): about 30 angles a second. Opening, the
 * hinge is partly open from 18 degrees on, and with that word the app goes to the inner screen, the rest of the way still before it; closing,
 * shut is said at 64 degrees and the app goes to the outer one. Where no app listens the phone folds at once. */
enum { CV_POSTURE_S = 8, CV_FOLD_STEPS = 18, CV_FOLD_STEP_US = 33333, CV_FOLD_PAUSE_US = 20000 };   /* the pause: a frame, in which the app does what it heard */
static int CVHingeStatusAt(double radians, BOOL opening) { double d=radians*180/M_PI; return d>=175 ? 3 : d>(opening ? 18 : 64) ? 2 : 1; }
static NSHashTable *cv_posture_scenes;
- (void)followPosture {
    @synchronized([CVFrontBoardHostScene class]) {
        if (!cv_posture_scenes) cv_posture_scenes=[NSHashTable weakObjectsHashTable];
        [cv_posture_scenes addObject:self];
    }
    static dispatch_once_t once;
    dispatch_once(&once,^{
        dispatch_queue_t q=dispatch_queue_create("org.frostline.posture",DISPATCH_QUEUE_SERIAL);
        __block struct timespec seenTime={0}; __block ino_t seenIno=0; __block BOOL first=YES;
        CVSceneFileFollow(q,&cvSceneKickPosture,"posture",^{
            int fd=open(FL_POSTURE_FILE,FL_POSTURE_OPEN); if (fd<0) return;
            struct stat st; if (fstat(fd,&st) || !S_ISREG(st.st_mode)) { close(fd); return; }
            if (st.st_ino==seenIno && st.st_mtimespec.tv_sec==seenTime.tv_sec && st.st_mtimespec.tv_nsec==seenTime.tv_nsec) { close(fd); return; }
            seenIno=st.st_ino; seenTime=st.st_mtimespec;
            fl_posture asked; int good=fl_posture_read(fd,&asked);
            if (first) {   /* the line that CVPostureNow read for the first scene, or a newer one that came while that scene was made? Its number says it */
                BOOL same=NO; first=NO;
                @synchronized([CVFrontBoardHostScene class]) { same=good && CVPostureNow()->screen && CVPostureNow()->seq==asked.seq; }
                if (same) {   /* the phone started so, and no app had to move: whoever asked during the start is told */
                    char line[256]; int l=snprintf(line,sizeof line,"seq=%llu scenes=0 sent=0 applied=0 failed=0 shown=0 ms=0 stands=0\n",asked.seq);
                    CVWriteFramesStatus("/frames/.posture-status.tmp","/frames/posture-status",line,l,sizeof line); return;
                }
            }
            [CVFrontBoardHostScene takePosture:&asked good:good];
        });
        fprintf(stderr,"frostline-posture watching %s\n",FL_POSTURE_FILE);
    });
}
+ (void)takePosture:(const fl_posture *)asked good:(int)good {
    const fl_screen_row *rows=NULL; char line[256]; struct timespec a, b; clock_gettime(CLOCK_MONOTONIC,&a);
    NSString *regions=good ? @(asked->regions) : nil;
    if (!regions || !CVSceneRegionsFromSpec(regions,NULL)) {
        int l=snprintf(line,sizeof line,"seq=%llu scenes=0 sent=0 applied=0 failed=0 shown=0 ms=0 stands=0 error=%s\n",asked->seq,good ? "regions" : "malformed");
        CVWriteFramesStatus("/frames/.posture-status.tmp","/frames/posture-status",line,l,sizeof line); return;
    }
    fl_screens(&rows); const int k=(int)(asked->screen-rows);
    NSArray *scenes=nil; fl_posture at;
    @synchronized([CVFrontBoardHostScene class]) {
        at=*CVPostureNow(); atomic_store(&cvScreenRow,k); *CVPostureNow()=*asked;
        scenes=cv_posture_scenes.allObjects;
    }
    /* what is seen meanwhile (genuine_ca_output.m, fold_motion.h) runs beside all this by its own clock: the apps hear what they hear without it */
    void (*foldBegin)(int)=(void (*)(int))dlsym(RTLD_MAIN_ONLY,"cv_gca_fold_begin"); int (*foldMoves)(void)=(int (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_gca_fold_moves");
    const int fold=asked->motion && at.screen && foldBegin && foldMoves ? at.screen!=asked->screen ? asked->angle>at.angle ? FM_OPENS : FM_CLOSES : asked->angle!=at.angle && !rows[k].hole ? FM_HALF : 0 : 0;
    if (fold) foldBegin(fold);
    if (cv_system_overlay_fold) cv_system_overlay_fold();
    dispatch_group_t all=dispatch_group_create(); __block _Atomic int applied=0, failed=0; __block int sent=0, front=0; __block long stands=0;
    void (^go)(const fl_posture *)=^(const fl_posture *hinge) {
        for (CVFrontBoardHostScene *scene in scenes) {
            dispatch_group_enter(all);
            int r=[scene goToScreen:&rows[k] regions:regions hinge:hinge completion:^(NSError *error) {
                atomic_fetch_add(error ? &failed : &applied,1); dispatch_group_leave(all); }];
            if (r!=1) dispatch_group_leave(all);
            if (r==1) { sent++; front+=[scene inFront]; if (!stands) stands=[scene stands]; } else if (r<0) atomic_fetch_add(&failed,1);
        }
    };
    NSArray *listen=at.screen ? [scenes filteredArrayUsingPredicate:[NSPredicate predicateWithBlock:^BOOL(id scene, NSDictionary *_) { (void)_; return [scene listensToHinge]; }]] : nil;
    const double from=at.angle, way=asked->angle-from; const int steps=listen.count ? (int)lround(fabs(way)/M_PI*CV_FOLD_STEPS) : 0;
    BOOL there=NO;
    for (int i=1;i<steps;i++) {
        at.angle=from+way*i/steps; at.status=CVHingeStatusAt(at.angle,way>0);
        for (CVFrontBoardHostScene *scene in listen) [scene sayHinge:&at completion:nil];
        if (!there && at.screen!=asked->screen && at.status==(way>0 ? 2 : 1)) { there=YES; at.screen=asked->screen; usleep(CV_FOLD_PAUSE_US); go(&at); }
        usleep(CV_FOLD_STEP_US);
    }
    if (!there) go(asked);
    else for (CVFrontBoardHostScene *scene in listen) {
        dispatch_group_enter(all);
        if (![scene sayHinge:asked completion:^(NSError *error) { (void)error; dispatch_group_leave(all); }]) dispatch_group_leave(all);
    }
    long late=dispatch_group_wait(all,dispatch_time(DISPATCH_TIME_NOW,(int64_t)CV_POSTURE_S*NSEC_PER_SEC));
    /* the picture: the compositor lights the new screen with the first frame of it (genuine_ca_output.m cv_gca_screen_shown) */
    int (*isShown)(int,int)=(int (*)(int,int))dlsym(RTLD_MAIN_ONLY,"cv_gca_screen_shown"); void (*wake)(void)=(void (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_input");
    int shown=sent && !front;
    if (sent) for (int i=0;i<500 && !shown;i++) {
        if (wake && !(i%50)) wake();
        shown=isShown && isShown(rows[k].w,rows[k].h);
        if (!shown) usleep(4000);
    }
    if (fold && !sent) foldBegin(FM_STILL);   /* no app on the phone: nothing comes to the other screen */
    if (fold) for (int i=0;i<250 && foldMoves();i++) { if (wake && !(i%50)) wake(); usleep(10000); }   /* who asked next looks at a phone that lies still */
    clock_gettime(CLOCK_MONOTONIC,&b);
    long ms=(long)((b.tv_sec-a.tv_sec)*1000+(b.tv_nsec-a.tv_nsec)/1000000);
    int l=snprintf(line,sizeof line,"seq=%llu scenes=%lu sent=%d applied=%d failed=%d shown=%d ms=%ld stands=%ld%s\n",asked->seq,(unsigned long)scenes.count,sent,
                   atomic_load(&applied),atomic_load(&failed),shown,ms,stands,late ? " error=no-answer" : "");
    fprintf(stderr,"frostline-posture screen=%d %dx%d hinge=%d,%.4f %s",rows[k].id,rows[k].w,rows[k].h,asked->status,asked->angle,line);
    CVWriteFramesStatus("/frames/.posture-status.tmp","/frames/posture-status",line,l,sizeof line);
}
/* 1 sent (DONE runs with the app's answer), 2 pending (the scene is not up yet: it goes with its first update), -1 refused */
- (int)goToScreen:(const fl_screen_row *)s regions:(NSString *)spec hinge:(const fl_posture *)at completion:(void (^_Nullable)(NSError *_Nullable error))done {
    BOOL ruled=NO;
    for (int tries=0;tries<6;tries++) {   /* another change of the same scene may come between: once more, from what it left */
        id params=nil, connection=nil, identity=nil;
        @synchronized(self) {
            if (_closed) return 2;
            id there=fl_display_of_screen(_display,s); if (there) { _sceneDisplay=there; _sceneScreen=s; }
            if (!_createSent || !_parameters || !_connection || !_identity) { _screenPending=YES; _regionsPending=spec; return 2; }
            _screenPending=NO; _regionsPending=nil; params=_parameters; connection=_connection; identity=_identity;
        }
        id settings=[params settings], next=[settings mutableCopy];
        CGSize size=[_sceneDisplay bounds].size;
        if (size.width!=s->w || size.height!=s->h || !signature(next,@selector(setDisplayConfiguration:),"v24@0:8@16") ||
            !signature(next,@selector(setFrame:),"v48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16") ||
            !ownedFBSDispatch(settings,@selector(interfaceOrientation),"q16@0:8",0x213f8,NULL) ||
            !ownedFBSDispatch(next,@selector(setInterfaceOrientation:),"v24@0:8q16",CVOwnedOrientationSetterOffset,NULL)) {
            fprintf(stderr,"frostline-posture refused: settings %s or display ABI differs\n",object_getClassName(next)); return -1;
        }
        const fl_screen_row *was=CVScreenOf(settings);
        const BOOL other=was!=s, resolved=CVGrantScreen(next,s);
        /* Opening: its rules first, on the old screen still, as SpringBoard says them (MEASURED: a layout by them at the old size). Closing, Apple's
         * phone says them before the screen or with it (MEASURED: four times and twice). Here they go with it: said before, the app's size
         * classes are the new ones when the screen comes, and UIKit does not call its willTransition(to: traits), which Apple's calls either way. */
        if (other && resolved && !ruled && !(was && was->w>s->w)) {
            ruled=YES;
            [self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:0 tag:"screen-rules" completion:nil];
            if (done) usleep(CV_FOLD_PAUSE_US);   /* a running app lays itself out by them */
            continue;
        }
        [next setDisplayConfiguration:_sceneDisplay];
        [next setFrame:CGRectMake(0,0,s->w,s->h)];
        BOOL hinge=NO, across=NO; id client=nil; @synchronized(self) { hinge=_hingeWanted; across=_clockAcross; client=_clientSettings; }
        const long current=(long)[(id<CVPinnedOwnedPortraitSettings>)settings interfaceOrientation]; long want=current;
        if (other) {   /* to the other screen: as the phone is held */
            want=CVOrientationOnScreen(s,CVReadDeviceOrientation(),[self orientationsOf:client]);
            [(id<CVPinnedOwnedPortraitSettings>)next setInterfaceOrientation:want];
        }
        CVStandOnScreen(next,s,want,across,spec);
        if (hinge) CVSetHinge(next,CVHingeAt(at));
        if ([next isEqual:settings]) { if (done) done(nil); return 1; }   /* it is there, folded so: a scene is not sent an update without a change */
        if ([self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:want!=current ? want : 0
                                tag:"posture" completion:done]) {
            [self record:@{@"event":@"scene-posture-sent",@"width":@(s->w),@"height":@(s->h),@"regions":spec}];
            return 1;
        }
    }
    @synchronized(self) { if (!_closed) { _screenPending=YES; _regionsPending=spec; } }
    return 2;
}
- (void)applyPendingSceneRegions {
    NSString *pending=nil; BOOL screen=NO;
    if (fl_screens(NULL)) [self followPosture];   /* first: a fold from here on finds this scene in its table */
    @synchronized(self) { pending=_regionsPending; screen=_screenPending; }
    if (!screen) { if (pending) [self applySceneRegions:pending]; return; }
    /* It goes where the phone is now, not where it was when the scene was made; and once more when a fold came meanwhile, whose own update may have gone out before this one. */
    fl_posture at; const fl_screen_row *on; BOOL again;
    do {
        @synchronized([CVFrontBoardHostScene class]) { at=*CVPostureNow(); on=CVScreenGranted(); }
        [self goToScreen:on regions:@(at.regions) hinge:NULL completion:nil];
        @synchronized([CVFrontBoardHostScene class]) { again=CVPostureNow()->seq!=at.seq; }
    } while (again);
}
/* 1 sent, 2 pending (scene not up yet), -1 refused */
- (int)applySceneRegions:(NSString *)spec {
    id params=nil, connection=nil, identity=nil;
    @synchronized(self) {
        if (_closed) return -1;
        if (!_createSent || !_parameters || !_connection || !_identity) { _regionsPending=spec; return 2; }
        _regionsPending=nil; params=_parameters; connection=_connection; identity=_identity;
    }
    NSError *regionError=nil; NSArray *regions=CVSceneRegionsFromSpec(spec,&regionError);
    if (!regions) { fprintf(stderr,"frostline-scene-regions refused: %s\n",regionError.localizedDescription.UTF8String); return -1; }
    id settings=[params settings], next=[settings mutableCopy];
    if (!signature(next,@selector(setSceneRegions:),"v24@0:8@16")) {
        fprintf(stderr,"frostline-scene-regions refused: settings %s has no setSceneRegions:\n",object_getClassName(next));return -1;
    }
    CVAddSceneExtension(next,CVRegionExtension);   /* lab 3 v190: idempotent; covers a scene made before the extension was asked for */
    ((void (*)(id,SEL,id))objc_msgSend)(next,@selector(setSceneRegions:),regions);
    if ([self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:0
                            tag:"scene-regions" completion:nil]) {
        fprintf(stderr,"frostline-scene-regions sent %lu spec=%s\n",(unsigned long)regions.count,spec.UTF8String);
        [self record:@{@"event":@"scene-regions-sent",@"count":@(regions.count),@"spec":spec}];
        return 1;
    }
    @synchronized(self) { if (!_closed) _regionsPending=spec; }
    return 2;
}
- (void)applyPendingAppearance {
    long pending=0;
    @synchronized(self) { pending=_appearancePending; }
    if (pending) [self applyAppearance:pending completion:nil];
}
/* 1 sent, 0 already in that style, 2 pending (the scene is not up yet; sent after its first settings diff), -1 refused */
- (int)applyAppearance:(long)style completion:(void (^_Nullable)(NSError *_Nullable error))done {
    if (style!=1 && style!=2) return -1;
    id params=nil, connection=nil, identity=nil;
    @synchronized(self) {
        if (_closed) return -1;
        if (!_createSent || !_parameters || !_connection || !_identity) { _appearancePending=style; return 2; }
        _appearancePending=0; params=_parameters; connection=_connection; identity=_identity;
    }
    id settings=[params settings];
    if (!signature(settings,@selector(userInterfaceStyle),"q16@0:8")) {
        fprintf(stderr,"frostline-appearance refused: settings class %s has no userInterfaceStyle\n",object_getClassName(settings));return -1;
    }
    long current=((long (*)(id,SEL))objc_msgSend)(settings,@selector(userInterfaceStyle));
    if (current==style) { fprintf(stderr,"frostline-appearance style=%ld: no change\n",style); return 0; }
    id next=[settings mutableCopy];
    if (!signature(next,@selector(setUserInterfaceStyle:),"v24@0:8q16")) {
        fprintf(stderr,"frostline-appearance refused: settings setter ABI differs (%s)\n",object_getClassName(next));return -1;
    }
    ((void (*)(id,SEL,long))objc_msgSend)(next,@selector(setUserInterfaceStyle:),style);
    fprintf(stderr,"frostline-appearance style %ld -> %ld\n",current,style);
    if ([self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:0
                            tag:"appearance" completion:done])
    {
        [self record:@{@"event":@"scene-appearance-sent",@"from":@(current),@"to":@(style)}];
        return 1;
    }
    @synchronized(self) { if (!_closed) _appearancePending=style; }   /* retried after the next settings diff */
    return 2;
}
/* lab 2 C98: runtime rotation. On a device the app asks for an interface orientation through its scene's client settings
 * (-[UIWindowScene _updateClientSettingsToInterfaceOrientation:withAnimationDuration:] writes UIApplicationSceneClientSettings
 * interfaceOrientation, after setNeedsUpdateOfSupportedInterfaceOrientations / requestGeometryUpdate / a presented
 * controller's supportedInterfaceOrientations, with supportedInterfaceOrientations the current mask) and SpringBoard, the
 * scene host, answers by updating the scene settings' interfaceOrientation. Here this host is the scene host, so after every
 * applied client-settings diff: if the requested orientation differs from the scene's and is allowed (in the app's mask, and
 * not PortraitUpsideDown unless the app launched so: Face ID iPhones never grant it), or the scene's orientation fell out of
 * the mask, the host sends sceneID:updateWithSettingsDiff: with the new orientation (and the landscape safe areas), keeps
 * the new settings as the scene's (DisplayHost's compositor rotates from them, C90) and publishes the orientation to the
 * touch injector. The ui-tree follows UIWindowScene.interfaceOrientation. FROSTLINE_RUNTIME_ROTATION=0: off. */
- (void)answerOrientationRequest:(id)transitionContext {
    if (!CVRuntimeRotationEnabled()) return;
    id client=nil, params=nil, connection=nil, identity=nil;
    @synchronized(self) {
        if (_closed || !_ownedPortrait || !_createSent || !_parameters || !_clientSettings || !_connection || !_identity) return;
        client=_clientSettings; params=_parameters; connection=_connection; identity=_identity;
    }
    if (!signature(client,@selector(interfaceOrientation),"q16@0:8") ||
        !signature(client,@selector(supportedInterfaceOrientations),"Q16@0:8")) {
        static int once; if (!once++) fprintf(stderr,"frostline-scene-rotation off: client settings %s lack the orientation ABI\n",
            object_getClassName(client));
        return;
    }
    long requested=((long (*)(id,SEL))objc_msgSend)(client,@selector(interfaceOrientation));
    unsigned long mask=((unsigned long (*)(id,SEL))objc_msgSend)(client,@selector(supportedInterfaceOrientations));
    id settings=[params settings];
    if (!ownedFBSDispatch(settings,@selector(interfaceOrientation),"q16@0:8",0x213f8,NULL)) return;
    long current=(long)[(id<CVPinnedOwnedPortraitSettings>)settings interfaceOrientation];
    long launch=[self launchOrientation];
    /* requestGeometryUpdate (mode 1): UIKit sends a _UIOrientationRequestAction (requestedInterfaceOrientationMask) in the
     * transition context of a client-settings update, after checking the mask against the client's supported orientations. */
    id requestAction=nil; unsigned long requestMask=0;
    {   static int logged, loggedActions; id acts0=(transitionContext && transitionContext!=(id)[NSNull null] &&
            [transitionContext respondsToSelector:@selector(actions)]) ? ((id (*)(id,SEL))objc_msgSend)(transitionContext,@selector(actions)) : nil;
        /* lab 2 C99: every context that carries actions is logged (up to 32), not only the first 8 contexts */
        if ((logged<8 || ([acts0 count] && loggedActions<32)) && transitionContext && transitionContext!=(id)[NSNull null]) { logged++;
            if ([acts0 count]) loggedActions++;
            id acts=acts0;
            NSMutableArray *names=[NSMutableArray array]; for (id a in acts) [names addObject:NSStringFromClass([a class])];
            fprintf(stderr,"frostline-scene-rotation context=%s actions=[%s]\n",object_getClassName(transitionContext),[names componentsJoinedByString:@","].UTF8String); } }
    if (transitionContext && transitionContext!=(id)[NSNull null] && [transitionContext respondsToSelector:@selector(actions)]) {
        id actions=((id (*)(id,SEL))objc_msgSend)(transitionContext,@selector(actions));
        if ([actions conformsToProtocol:@protocol(NSFastEnumeration)]) for (id a in (id<NSFastEnumeration>)actions)
            if ([a respondsToSelector:@selector(requestedInterfaceOrientationMask)]) {
                requestAction=a; requestMask=((unsigned long (*)(id,SEL))objc_msgSend)(a,@selector(requestedInterfaceOrientationMask));
            }
    }
    const fl_screen_row *on=CVScreenOf(settings); const BOOL own=on && !on->hole;   /* this screen turns with the phone alone (setInterfaceOrientationMode:, 2) */
    #define CV_ALLOWED(o) ((o)>=1 && (o)<=4 && (!mask || (mask & (1UL<<(o)))) && ((o)!=2 || fl_upside_down(launch)))
    long want=0;
    if (requestAction) {   /* the requested mask, within the app's: keep the current orientation if it is in it */
        unsigned long m=requestMask & (mask ? mask : ~0UL);
        if (!(m & (1UL<<current))) { const long order[]={1,3,4,2};
            for (int k=0;k<4 && !want;k++) if ((m & (1UL<<order[k])) && (order[k]!=2 || fl_upside_down(launch))) want=order[k]; }
        fprintf(stderr,"frostline-scene-rotation geometry-request mask=0x%lx app-mask=0x%lx current=%ld -> %ld\n",requestMask,mask,current,want?want:current);
    }
    /* lab 2 C99: act on a CHANGE of the client's requested orientation. The client settings keep the last request (UIKit
     * writes interfaceOrientation only when it asks), so after the host answered a geometry request (3 -> 4) the next diff
     * still said 3 and the host turned the scene back (MEASURED Panda Nap: 3 -> 4 -> 3 within 28 ms). */
    BOOL requestChanged=NO;
    @synchronized(self) { requestChanged=!_rotRequestSeen || requested!=_rotLastRequested; _rotRequestSeen=YES; _rotLastRequested=requested; }
    if (requestAction) {}
    else if (requestChanged && requested!=current && CV_ALLOWED(requested)) want=requested;
    else if (mask && !(mask & (1UL<<current))) {   /* the scene's orientation is no longer supported: SpringBoard's order */
        const long order[]={1,3,4,2};
        for (int k=0;k<4 && !want;k++) if (CV_ALLOWED(order[k])) want=order[k];
    }
    #undef CV_ALLOWED
    if (own) want=0;
    static long lastLogged[2]={-1,-1};
    void (^respond)(void)=^{
        if (requestAction && [requestAction respondsToSelector:@selector(canSendResponse)] &&
            ((BOOL (*)(id,SEL))objc_msgSend)(requestAction,@selector(canSendResponse))) {
            Class responseClass=NSClassFromString(@"BSActionResponse");
            id response=[responseClass respondsToSelector:@selector(response)] ? ((id (*)(id,SEL))objc_msgSend)(responseClass,@selector(response)) : nil;
            if (response) ((void (*)(id,SEL,id))objc_msgSend)(requestAction,@selector(sendResponse:),response);
        }
    };
    if (!want) {
        respond();
        if (requested!=lastLogged[0] || (long)mask!=lastLogged[1]) {
            lastLogged[0]=requested; lastLogged[1]=(long)mask;
            fprintf(stderr,"frostline-scene-rotation request=%ld mask=0x%lx current=%ld: no change\n",requested,mask,current);
        }
        return;
    }
    id next=[settings mutableCopy];
    if (![next isKindOfClass:NSClassFromString(@"UIMutableApplicationSceneSettings")] ||
        !ownedFBSDispatch(next,@selector(setInterfaceOrientation:),"v24@0:8q16",CVOwnedOrientationSetterOffset,NULL)) {
        fprintf(stderr,"frostline-scene-rotation refused: settings setter ABI differs\n");return;
    }
    [(id<CVPinnedOwnedPortraitSettings>)next setInterfaceOrientation:want];
    CVApplyLandscapeInsets(next,want);
    if (on) [self stand:next on:on orientation:want];
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    fprintf(stderr,"frostline-scene-rotation request=%ld mask=0x%lx current=%ld -> %ld mono_ms=%lld\n",requested,mask,current,want,
        (long long)ts.tv_sec*1000+ts.tv_nsec/1000000);
    if (![self sendSceneSettings:next base:settings parameters:params connection:connection identity:identity orientation:want
                             tag:"rotation"]) return;
    respond();
    [self record:@{@"event":@"scene-rotation-sent",@"from":@(current),@"to":@(want),@"requested":@(requested),@"mask":@(mask)}];
}
#endif
/* All remaining incoming methods are genuine client-interface selectors. Their
 * refusal travels only as an actual reply when the received message has one. */
#ifdef ARM_FB_TOLERANT_ACTIONS
- (void)tolerateActions:(id)actions extension:(id)extension {
    NSMutableArray *classes=[NSMutableArray array]; NSUInteger invalidated=0;
    if ([actions conformsToProtocol:@protocol(NSFastEnumeration)])
        for (id action in (id<NSFastEnumeration>)actions) {
            [classes addObject:NSStringFromClass([action class]) ?: @"?"];
            if ([action respondsToSelector:@selector(invalidate)]) {
                @try { [action performSelector:@selector(invalidate)]; invalidated++; }
                @catch(NSException *exception) { (void)exception; }
            }
        }
    [self record:@{@"event":@"client-actions-tolerated",@"count":@(classes.count),@"classes":classes,
        @"invalidated":@(invalidated),@"extension":extension ? [extension description] : [NSNull null],@"connection_kept":@YES}];
}
#endif
- (NSError *)unsupported:(SEL)selector callError:(NSError *)callError {
    NSError *error=[self liveCallError:callError] ?: fail(ENOTSUP,@"Operation unsupported by the finite legacy host.");
    [self record:@{@"event":@"operation-refused",@"selector":NSStringFromSelector(selector),@"error":error.localizedDescription}];return error;
}
/* lab 2 C42 (multi-layer scene composition; replaces the L2-SN-0001 STOPGAP base-window choice). A scene's client
 * settings carry one FBSSceneLayer per window (and per hosted remote context). FrontBoard/SpringBoard host each
 * CA-context layer with one CALayerHost, ordered by level; UIKit's hosted-keyboard placeholder (keyboard kind, no CA
 * context, context 0) is filled from the separate keyboard scene. Here: every non-keyboard CA-context layer, in the
 * received order (the renderer orders by level); the context-less keyboard placeholder is skipped (the owned clock
 * hosts the arbiter's keyboard context there); any other kind refuses the scene (ENOTSUP, nothing filtered).
 * Under the monitor. EPROTO = pinned ABI. */
- (NSError *)sceneRecords:(CVSceneLayerRecord *)records count:(NSUInteger *)count {
    *count=0;
    if (!methodOrigin("FBSSceneLayer",@selector(isCAContextLayer),NO,0x4ea98) ||
        !methodOrigin("FBSSceneLayer",@selector(isKeyboardLayer),NO,0x4eaa8) ||
        !signature(_clientSettings,@selector(layers),"@16@0:8")) return fail(EPROTO,@"Pinned scene-layer kind ABI differs.");
    id layers=[_clientSettings layers];
    if (![layers isKindOfClass:[NSOrderedSet class]] || ![layers count]) return fail(ENOTSUP,@"Scene carries no layer.");
    if ([layers count]>CV_FIRST_FRAME_MAX_LAYERS) {
        fl_limit_hit("scene-layers",(long)[layers count],CV_FIRST_FRAME_MAX_LAYERS,"refused",&cv_layer_cap_hits);
        return fail(ENOTSUP,@"Scene layer count exceeds the composition bound.");
    }
    fl_limit_level("scene-layers",(long)[layers count],CV_FIRST_FRAME_MAX_LAYERS,&cv_layer_cap_hw);
    CVSceneLayerRecord all[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger n=0; NSError *copyError=nil;
    if (!CVClientSettingsCopyLayerRecords(_clientSettings,all,CV_FIRST_FRAME_MAX_LAYERS,&n,&copyError) || n!=[layers count])
        return copyError ?: fail(EPROTO,@"Scene-layer records differ from the retained ordered set.");
    NSUInteger out=0;
    for (NSUInteger i=0;i<n;i++) {
        id layer=[layers objectAtIndex:i];
        if (![layer isKindOfClass:NSClassFromString(@"FBSSceneLayer")] ||
            !signature(layer,@selector(isCAContextLayer),"B16@0:8") || !signature(layer,@selector(isKeyboardLayer),"B16@0:8"))
            return fail(EPROTO,@"Scene layer is not a pinned FBSSceneLayer.");
        BOOL ca=[layer isCAContextLayer], keyboard=[layer isKeyboardLayer];
        if (keyboard && !ca && !all[i].context_id) continue;            /* hosted-keyboard placeholder */
        if (!ca || keyboard || !all[i].context_id || !isfinite(all[i].level))
            return fail(ENOTSUP,@"Scene layer kind outside CA-context composition.");
        records[out++]=all[i];
    }
    if (!out) return fail(ENOTSUP,@"Scene carries no CA-context layer.");
    /* The base window (level 0) is what the other windows sit on; a set without it (only an overlay or status-bar window so
     * far) is not composed yet: ENODATA = wait for a later diff, never an end. */
    BOOL base=NO; for (NSUInteger i=0;i<out;i++) if (records[i].level==0) base=YES;
    if (!base) return fail(ENODATA,@"No level-0 base window in the scene yet.");
    *count=out;
    return nil;
}
/* The single-layer legacy lanes (later/next/current snapshot APIs take one record): the whole set must be one layer. */
- (NSError *)singleSceneRecord:(CVSceneLayerRecord *)records count:(NSUInteger *)count {
    NSError *error=[self sceneRecords:records count:count];
    if (!error && *count!=1) { *count=0; error=fail(ENOTSUP,@"Single-layer lane: scene scope is exactly one CA-context layer."); }
    return error;
}
static BOOL sameLayerSet(const CVSceneLayerRecord *a, NSUInteger an, const CVSceneLayerRecord *b, NSUInteger bn) {
    if (an!=bn) return NO;
    for (NSUInteger i=0;i<an;i++)
        if (a[i].context_id!=b[i].context_id || a[i].render_id!=b[i].render_id || a[i].level!=b[i].level) return NO;
    return YES;
}
static BOOL sameLayerTuple(const CVSceneLayerRecord *a, const CVSceneLayerRecord *b) {
    /* Field comparison (struct padding is indeterminate). */
    return a->context_id==b->context_id && a->render_id==b->render_id && a->level==b->level;
}
/* lab 2 C42, under the monitor: the first frame's layer set. While it is pending nothing has been copied, so a changed
 * set (a window added or removed before the app's first nonblank commit) is adopted and the renderer rebinds its root;
 * the old rule ended the first frame instead. Recorded once per change. */
- (void)adoptFirstFrameSet:(const CVSceneLayerRecord *)records count:(NSUInteger)count {
    BOOL changed=_firstFrameAttempts && !sameLayerSet(records,count,_firstFrameSet,_firstFrameSetCount);
    if (!_firstFrameAttempts || changed) {
        NSMutableArray *rows=[NSMutableArray arrayWithCapacity:count];
        for (NSUInteger i=0;i<count;i++) [rows addObject:@{@"ordinal":@(i),@"context":@(records[i].context_id),@"level":@(records[i].level)}];
        [self record:@{@"event":@"scene-layer-set",@"first_frame_pending":@YES,@"changed_after_attempt":@(changed),
            @"count":@(count),@"layers":rows,@"composition":@"level-ordered CALayerHost per CA-context layer (lab 2 C42)"}];
    }
    for (NSUInteger i=0;i<count;i++) _firstFrameSet[i]=records[i];
    _firstFrameSetCount=count; _firstFrameTuple=records[0];
}
- (BOOL)setFirstFrameConsumer:(CVHostFirstFrameConsumer)consumer error:(NSError **)error {
    @synchronized(self) {
        if (!consumer || _closed || _connection || _firstFrameConsumer) {
            if(error)*error=fail(EBUSY,@"Install one first-frame consumer before connection configuration.");return NO;
        }
        _firstFrameConsumer=[consumer copy]; _firstFrameState=CVFirstFramePending;
        [self record:@{@"event":@"first-frame-consumer-installed",@"max_attempts":@(CV_FIRST_FRAME_MAX_ATTEMPTS),
            @"max_layers":@(CV_FIRST_FRAME_MAX_LAYERS),@"attachment_supported":@NO}];
        return YES;
    }
}
- (NSError *)settingsDiffForIdentity:(id)identity diff:(id)diff callError:(NSError *)callError {
    NSError *e=nil; CVHostFirstFrameConsumer consumer=nil; audit_token_t child={{0}};
    CVSceneLayerRecord records[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger count=0, attempt=0;
    @synchronized(self) {
        e=[self liveCallError:callError];
        if (!e && (!_createSent || ![identity isKindOfClass:NSClassFromString(@"FBSSceneIdentity")] || ![identity isEqual:_identity]))
            e=fail(EACCES,@"Settings identity differs from the one host-assigned scene.");
        /* Without a consumer (_firstFrameState Off) this is the unchanged one-diff bound. */
        BOOL retry=_firstFrameState==CVFirstFramePending && _firstFrameAttempts>0;
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
        /* A genuine initial diff may be empty before the first layer exists.
         * Keep admitting later authenticated diffs even before attempt one. */
        if (_ownedPortrait && _firstFrameState==CVFirstFramePending) retry=YES;
#endif
        /* Opt-in later sampling keeps applying authenticated genuine diffs after
         * the first copy, so a sample always reads the latest actual settings. */
        BOOL later=_laterFrameConsumer && _firstFrameState==CVFirstFrameCopied && !_laterEnded;
        /* lab 2 C99: FBSScene sends a client-settings update with NO diff when only its transition context matters
         * (FBSSceneSpecification _isSignificantTransitionContext: = the context is not empty for coding), e.g. UIKit's
         * requestGeometryUpdate: an empty update carrying a _UIOrientationRequestAction. There is nothing to apply. Before,
         * the consumer refused it ("No client settings diff supplied", EINVAL) and the failed apply retired the owned
         * snapshot authority: DisplayHost never rendered the scene again (MEASURED Panda Nap: the frame loop stopped at the
         * request). Now it is accepted unchanged; the caller still answers its transition context (C98). */
        if (!e && !diff) {
            _emptyDiffsAccepted++;
            if (_emptyDiffsAccepted<=8) fprintf(stderr,"frostline-scene-settings empty-diff accepted n=%lu (transition context only)\n",(unsigned long)_emptyDiffsAccepted);
            return nil;
        }
        if (!e && _diffObserved && !retry && !later)e=fail(ENOTSUP,@"First-diff diagnostic bound reached; attachment remains unsupported.");
        if (!e && later) {
            id updated=_clientSettings; NSError *applyError=nil;
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
            [self ownedBeginUpdate];
#endif
            if (CVClientSettingsApplyDiff(diff,&updated,&applyError)) {
                _clientSettings=updated; _laterDiffsApplied++; [self screenAsked];
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
                /* Owned mode: no private shape extraction outside the watchdog here;
                 * the full ordered set is measured at each clock under it. */
                if (_ownedPortrait) {}
                else
#endif
                if (_followScene) [self recordShapeIfChanged];
                else {
                    CVSceneLayerRecord latest[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger latestCount=0;
                    NSError *shape=[self laterTuple:latest count:&latestCount];
                    if (shape) [self endLaterSampling:@"later-diff-changed-scene-layer" error:shape];
                }
            } else {
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
                [self ownedApplyFailed];
#endif
                e=applyError ?: fail(EPROTO,@"Later genuine diff did not apply.");
                [self endLaterSampling:@"later-diff-apply-failed" error:e];
            }
        } else if (!e) {
            _diffObserved=YES;
            /* ARC's writeback slot is autoreleasing. Never pass &_clientSettings. */
            id updated=_clientSettings;
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
            [self ownedBeginUpdate];
            BOOL applied=CVClientSettingsApplyDiff(diff,&updated,&e);
            if (!applied) [self ownedApplyFailed];
            if (applied) {
#else
            if (CVClientSettingsApplyDiff(diff,&updated,&e)) {
#endif
                _clientSettings=updated; [self screenAsked];
                NSArray *layers=CVClientSettingsReadLayers(_clientSettings,&e);
                [self record:@{@"event":@"client-settings-diff-applied",@"settings_retained":@YES,
                    @"layers":layers ?: [NSNull null],@"layer_read_error":e.localizedDescription ?: [NSNull null],
                    @"attachment_supported":@NO,@"presentation_observed":@NO}];
                if (!e && _firstFrameState==CVFirstFramePending) {
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
                    if (_ownedPortrait && _firstFrameAttempts==0 && [layers isKindOfClass:[NSArray class]] && layers.count==0) {
                        /* No render attempt, tuple binding or timer starts for
                         * an empty actual scene. The existing request cap and
                         * lease checks still bound later diff admission. */
                        [self record:@{@"event":@"first-frame-waiting-for-layers",@"errno":@(ENODATA),
                            @"attempts":@(_firstFrameAttempts),@"state":firstFrameStateName(_firstFrameState),
                            @"layer_count":@0,@"copied":@NO,@"attachment_supported":@NO}];
                    } else {
#endif
                    /* Event-driven only: this call is admitted by THIS accepted diff.
                     * A retry must carry the same immutable tuple; any change ends it. */
                    NSError *copyError=[self sceneRecords:records count:&count];   /* lab 2 C42 */
                    if (copyError.code==ENODATA) {   /* lab 2 C42: no base window yet; stay pending for a later diff */
                        [self record:@{@"event":@"first-frame-waiting-for-base-window",@"errno":@(ENODATA),@"attempts":@(_firstFrameAttempts)}];
                    } else if (!copyError) {
                        [self adoptFirstFrameSet:records count:count];
                        consumer=_firstFrameConsumer; child=_child; attempt=++_firstFrameAttempts;
                        _firstFrameState=CVFirstFrameInFlight;
                    } else {
                        _firstFrameState=CVFirstFrameEnded;
                        [self record:@{@"event":@"first-frame-not-attempted",@"errno":@(copyError.code),
                            @"error":copyError.localizedDescription ?: [NSNull null]}];
                    }
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
                    }
#endif
                }
            }
        }
        if (!consumer) {
            if (!e)e=fail(ENOTSUP,@"Client settings retained; no real layer attachment/presentation consumer exists.");
            [self record:@{@"event":@"client-settings-resource-action-refused",@"errno":@(e.code),@"error":e.localizedDescription}];
            return e;
        }
    }
    /* Outside the monitor, like the handshake callouts: the consumer validates
     * the owner lease itself and copies at most once. Exceptions end attempts. */
    NSError *frameError=nil; BOOL copied=NO;
    @try { copied=consumer(records,count,child,&frameError); }
    @catch(NSException *exception) { copied=NO; frameError=fail(EPROTO,exception.name ?: @"NSException"); }
    @synchronized(self) {
        NSError *resourceError=nil;
        BOOL live=[self liveCallError:nil]==nil && [self resources:&resourceError];
        NSInteger code=copied ? 0 : (frameError.code ?: EPROTO);
        if (!live) _firstFrameState=CVFirstFrameEnded;
        else if (copied) { _firstFrameState=CVFirstFrameCopied; if (_laterFrameConsumer) [self scheduleLaterSamples]; }
        else if ((code==EAGAIN || code==ENODATA) && _firstFrameAttempts<CV_FIRST_FRAME_MAX_ATTEMPTS) _firstFrameState=CVFirstFramePending;
        else _firstFrameState=CVFirstFrameEnded;
#ifdef ARM_GENUINE_CA_FIRST_FRAME_RETRY
        if (_firstFrameState==CVFirstFramePending) [self scheduleFirstFrameRetry];
#endif
        NSMutableArray *rows=[NSMutableArray arrayWithCapacity:count];
        for (NSUInteger i=0;i<count;i++) [rows addObject:@{@"ordinal":@(i),@"context":@(records[i].context_id),
            @"render_id":[NSString stringWithFormat:@"%llu",(unsigned long long)records[i].render_id],@"level":@(records[i].level)}];
        [self record:@{@"event":@"first-frame-attempt",@"attempt":@(attempt),@"layers":rows,@"copied":@(copied),
            @"frame_errno":@(code),@"frame_error":copied ? [NSNull null] : (frameError.localizedDescription ?: [NSNull null]),
            @"resource_live_after":@(live),@"resource_error":resourceError.localizedDescription ?: [NSNull null],
            @"state":firstFrameStateName(_firstFrameState),@"render_id_is_seed":@NO,@"context_ownership_proven":@NO,
            @"attachment_supported":@NO,@"presentation_observed":@NO}];
        /* The transport refusal is unchanged in kind: ENOTSUP, never an attachment ACK. */
        e=fail(ENOTSUP,copied && live ?
            @"One genuine frame copied to the owned display; scene attachment/presentation remain unsupported." :
            @"Client settings retained; no real layer attachment/presentation consumer exists.");
        [self record:@{@"event":@"client-settings-resource-action-refused",@"errno":@(e.code),@"error":e.localizedDescription}];
    }
    return e;
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* Under the monitor, BEFORE every authenticated genuine settings apply, even when
 * the new shape will be unsupported: the old snapshot can never stay eligible.
 * An already retired authority ends only the owned render lane; FBS settings
 * retention and the clocks stay independent of it. */
- (void)ownedBeginUpdate {
    if (!_ownedPortrait || !_ownedAuthority) return;
    uint64_t epoch=0; int e=cv_owned_scene_begin_update(_ownedAuthority,&epoch);
    CVHostAuthorityWake();   /* lab 3 v176: a new owned epoch (settings apply, later or first diff, keyboard fold) wakes the clock */
    if (e && !_followRenderEnded)
        [self endRenderLane:fail(e,@"Owned snapshot authority retired; live FBS settings retention continues.") site:"begin-update"];
}
/* Under the monitor: a failed genuine apply retires the snapshot authority. */
- (void)ownedApplyFailed {
    if (_ownedPortrait && _ownedAuthority) cv_owned_scene_retire(_ownedAuthority);
}
#endif
- (BOOL)setLaterFrameConsumer:(CVHostFirstFrameConsumer)consumer error:(NSError **)error {
    @synchronized(self) {
        if (!consumer || _closed || _connection || !_firstFrameConsumer || _laterFrameConsumer) {
            if(error)*error=fail(EBUSY,@"Install one later-frame consumer after the first-frame consumer, before connection configuration.");return NO;
        }
        _laterFrameConsumer=[consumer copy];
        [self record:@{@"event":@"later-frame-consumer-installed",@"offsets_after_first_copy_s":CV_LATER_FRAME_OFFSETS_JSON,
            @"max_samples":@(CV_LATER_FRAME_SAMPLES),@"attachment_supported":@NO}];
        return YES;
    }
}
/* Under the monitor. Latest retained genuine settings must still carry exactly
 * one CA-context layer with the first copy's full tuple. */
- (NSError *)laterTuple:(CVSceneLayerRecord *)records count:(NSUInteger *)count {
    NSError *error=[self singleSceneRecord:records count:count];   /* lab 2 C42: legacy single-layer lane */
    if (!error && !sameLayerTuple(&records[0],&_firstFrameTuple))
        error=fail(ESTALE,@"Scene-layer tuple changed since the first copy; later sampling ends.");
    return error;
}
- (void)endLaterSampling:(NSString *)reason error:(NSError *)error {
    if (_laterEnded) return;
    _laterEnded=YES; _laterEpoch++;
    [self recordReserved:@{@"event":@"later-frame-sampling-ended",@"reason":reason,
        @"errno":error ? @(error.code) : [NSNull null],@"error":error.localizedDescription ?: [NSNull null],
        @"samples_done":@(_laterSamples),@"later_diffs_applied":@(_laterDiffsApplied)}];
}
- (BOOL)enableFollowScene:(NSError **)error {
    @synchronized(self) {
        if (_closed || _connection || !_laterFrameConsumer || _followScene) {
            if(error)*error=fail(EBUSY,@"Enable follow-scene once, after the later consumer, before connection configuration.");return NO;
        }
        _followScene=YES;
        [self record:@{@"event":@"follow-scene-enabled",@"offsets_after_first_copy_s":CV_LATER_FRAME_OFFSETS_JSON,
            @"shape_records_max":@(CV_FOLLOW_SHAPE_RECORDS),@"attachment_supported":@NO}];
        return YES;
    }
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
- (BOOL)setOwnedSnapshotConsumer:(CVHostOwnedSnapshotConsumer)consumer error:(NSError **)error {
    @synchronized(self) {
        if (!consumer || _closed || _connection || !_followScene || !_ownedPortrait || _ownedConsumer) {
            if(error)*error=fail(EBUSY,@"Install one owned snapshot consumer after follow-scene and the owned policy, before connection configuration.");return NO;
        }
        _ownedConsumer=[consumer copy];
        [self record:@{@"event":@"owned-portrait-consumer-installed",@"offsets_after_first_copy_s":CV_LATER_FRAME_OFFSETS_JSON,
            @"policy":@"owned_portrait_identity_v1",@"credit":@"host copied AND same_target_after only",@"attachment_supported":@NO}];
        return YES;
    }
}
#endif
/* One pinned plain getter of FBSSceneLayer (FrontBoardServices a24a988d) on this
 * actual element: base-class origin + identical resolved IMP + exact types. */
static BOOL layerGetter(id layer, SEL selector, const char *types, uintptr_t offset) {
    Class base=NSClassFromString(@"FBSSceneLayer");Method method=base ? class_getInstanceMethod(base,selector) : NULL;
    return method && [layer isKindOfClass:base] && signature(layer,selector,types) &&
        methodOrigin("FBSSceneLayer",selector,NO,offset) &&
        class_getMethodImplementation(object_getClass(layer),selector)==method_getImplementation(method);
}
/* Under the monitor: every retained layer in genuine order with its actual
 * class, raw type and raw alignment (NOT interpreted), kind flags and full IDs. */
- (NSArray *)layerMetadata:(NSError **)error {
    _followLayerCountKnown=NO; _followLayerCount=0;
    if (!signature(_clientSettings,@selector(layers),"@16@0:8")) { if(error)*error=fail(EPROTO,@"Client settings layers ABI differs.");return nil; }
    id layers=[_clientSettings layers];
    if (!layers) { _followLayerCountKnown=YES;return @[]; }
    if (![layers isKindOfClass:[NSOrderedSet class]]) { if(error)*error=fail(EPROTO,@"layers is not an ordered set.");return nil; }
    _followLayerCount=[layers count]; _followLayerCountKnown=YES;
    NSMutableArray *out=[NSMutableArray array];NSUInteger ordinal=0;
    for (id layer in layers) {
        if (!layerGetter(layer,@selector(type),"q16@0:8",0x4ea64) || !layerGetter(layer,@selector(alignment),"q16@0:8",0x4ea6c) ||
            !layerGetter(layer,@selector(isCAContextLayer),"B16@0:8",0x4ea98) || !layerGetter(layer,@selector(isKeyboardLayer),"B16@0:8",0x4eaa8) ||
            !layerGetter(layer,@selector(contextID),"I16@0:8",0x4ea54) || !layerGetter(layer,@selector(renderID),"Q16@0:8",0x4ea5c) ||
            !layerGetter(layer,@selector(level),"d16@0:8",0x4eaf0)) {
            if(error)*error=fail(EPROTO,@"Pinned FBSSceneLayer getter ABI differs.");return nil;
        }
        id<CVPinnedSceneLayerMetadata> typed=layer; double level=[typed level];
        [out addObject:@{@"ordinal":@(ordinal++),@"class":NSStringFromClass([layer class]),@"type_raw":@([typed type]),
            @"alignment_raw":@([typed alignment]),@"is_ca_context":@([typed isCAContextLayer]),@"is_keyboard":@([typed isKeyboardLayer]),
            @"context":@([typed contextID]),@"render_id":[NSString stringWithFormat:@"%llu",[typed renderID]],
            @"level":isfinite(level) ? @(level) : @"non-finite"}];
    }
    NSError *encodingError=nil;
    NSData *encoded=[NSJSONSerialization dataWithJSONObject:out options:NSJSONWritingSortedKeys error:&encodingError];
    if (!encoded || encoded.length>CV_FOLLOW_METADATA_BYTES) {
        if(error)*error=encodingError ?: fail(ENOSPC,@"Complete scene metadata exceeds the finite follow evidence bound; no shortened array recorded.");
        return nil;
    }
    return out;
}
/* p-landscape-keys: the render lane's end on stderr, with where and why. The evidence rows that record it are capped per host,
 * so a lane that ended late in a run (the display then keeps its last frame) left no trace. Under the monitor. */
- (void)endRenderLane:(NSError *)why site:(const char *)site {
    if (_followRenderEnded) return;   /* the first reason is the cause; later ones follow from it */
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    fprintf(stderr,"frostline-render-lane ended site=%s errno=%ld error=%s mono_ms=%lld\n",site,(long)why.code,
        why.localizedDescription.UTF8String ?: "(none)",(long long)ts.tv_sec*1000+ts.tv_nsec/1000000);
    _followRenderEnded=YES; _followRenderError=why;
}
/* Under the monitor, after an applied follow-mode diff: record the actual layer
 * set when it differs from the last recorded one. EPROTO (pinned ABI) ends. */
- (void)recordShapeIfChanged {
    NSError *error=nil; NSArray *meta=[self layerMetadata:&error];
    if (!meta) {
        if(error.code==EPROTO) [self endLaterSampling:@"follow-layer-metadata-abi" error:error];
        else [self endRenderLane:error site:"shape-metadata"];
        [self recordShape:@{@"event":@"follow-scene-shape",@"count":_followLayerCountKnown ? @(_followLayerCount) : [NSNull null],@"layers":[NSNull null],
            @"metadata_complete":@NO,@"errno":@(error.code),@"error":error.localizedDescription ?: [NSNull null]}];
        return;
    }
    NSData *json=[NSJSONSerialization dataWithJSONObject:meta options:NSJSONWritingSortedKeys error:nil];
    NSString *shape=json ? [[NSString alloc] initWithData:json encoding:NSUTF8StringEncoding] : @"?";
    if ([shape isEqualToString:_lastShape]) return;
    _lastShape=shape;
    [self recordShape:@{@"event":@"follow-scene-shape",@"later_diffs_applied":@(_laterDiffsApplied),
        @"count":@(_followLayerCount),@"layers":meta,@"metadata_complete":@YES,@"alignment_interpreted":@NO}];
}
/* Under the monitor: the latest genuine target. 0 layers -> ENODATA, any shape
 * other than one non-keyboard level-0 CA-context layer -> ENOTSUP (nothing filtered). */
- (NSError *)followTarget:(CVSceneLayerRecord *)records count:(NSUInteger *)count metadata:(NSArray **)meta {
    NSError *error=nil; *count=0; *meta=[self layerMetadata:&error];
    if (!*meta) return error;
    if (!(*meta).count) return fail(ENODATA,@"no-current-layer: latest genuine settings carry no scene layer.");
    error=[self singleSceneRecord:records count:count];   /* lab 2 C42: legacy single-layer lane */
    if (error) return error.code==EPROTO ? error : fail(ENOTSUP,@"Latest genuine scene shape is not one non-keyboard CA-context layer; no copy.");
    /* Level 0 exactly, as the ctl41 genuine target; type_raw is recorded, never interpreted. */
    if (records[0].level!=0.0) { *count=0;return fail(ENOTSUP,@"Latest genuine CA-context layer is not at level 0; no copy."); }
    return nil;
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* FBSSceneLayer type of a keyboard (placeholder) layer: "type: keyboard" in its description; CA-context layers are 1 */
enum { CVSceneLayerTypeKeyboard=2 };
/* canon4.10 P98: the keyboard window context the DisplayHost keyboard arbiter received (keyboard_arbiter.m), or 0.
 * FROSTLINE_KEYBOARD_HOSTING=0 keeps the old behaviour (placeholder dropped, no keyboard drawn). */
static uint32_t cvKeyboardContext(void) {
    /* canon4.11: default on (FROSTLINE_KEYBOARD_HOSTING=0 = off). canon4.10 P107 (250 ms age gate) and P109 (opt-in) are
     * removed: the stall they worked around was the owned snapshot authority failing closed for good when this context
     * changed at an unchanged scene epoch (owned_scene_snapshot.c: "settings changed without the required epoch"). The
     * context is now a scene input folded into its own epoch (captureOwnedSnapshot). */
    static _Atomic uint32_t *slot; static int off=-1;
    if (off<0) { const char *v=getenv("FROSTLINE_KEYBOARD_HOSTING"); off=v && v[0]=='0';
        slot=(_Atomic uint32_t *)dlsym(RTLD_DEFAULT,"frostline_keyboard_context_id");
        fprintf(stderr,"frostline-keyboard hosting %s slot=%d\n",off ? "off" : "on",slot!=NULL); }
    if (off || !slot) return 0;
    return atomic_load(slot);
}
static CVGCAOwnedPortraitLayer cvKeyboardLayer(uint32_t context,double level,NSUInteger ordinal) {
    static uint32_t logged;
    if (logged!=context) { logged=context; fprintf(stderr,"frostline-keyboard host context=%u level=%g ordinal=%lu\n",context,level,(unsigned long)ordinal); }
    return (CVGCAOwnedPortraitLayer){.context_id=context,.render_id=0,.level=level,.ordinal=(uint32_t)ordinal,
        .type_raw=1,.alignment_raw=0,.is_ca_context=1,.is_keyboard=0,.flags=0,.transform={1,0,0,1,0,0}};
}
/* A phone with two screens has a keyboard window for each, and one placeholder in the scene. Folded while the keyboard is up, the app shows
 * the window of the new screen, then puts the other away, and the placeholder goes with that one: the arbiter alone still says that a
 * keyboard of PID is up (MEASURED: the second time on the outer screen, where the window is the old one). Asked when the context changes and
 * kept with it: a layer that came or went by this between two epochs ends the drawing for good (owned_scene_snapshot.c). */
static BOOL cvKeyboardOfFoldingApp(pid_t pid) {
    static _Atomic int *of; static dispatch_once_t once;
    dispatch_once(&once,^{ if (fl_screens(NULL)) of=(_Atomic int *)dlsym(RTLD_DEFAULT,"frostline_keyboard_context_pid"); });
    return of && atomic_load(of)==pid;
}
/* canon4.11 (with L4-0027 damage pacing): a scene change the renderer has not bound yet: an epoch published since the last
 * before-capture (settings apply), or an arbiter keyboard context not yet folded (P114). The damage hash only covers the
 * contexts of the bound layer set, so without this a new set waited for the 1 s heartbeat. */
- (BOOL)ownedChangePending {
    @synchronized(self) {
        if (_closed || !_ownedPortrait || !_ownedAuthority) return NO;
        uint64_t e=0;
        if (cv_owned_scene_epoch(_ownedAuthority,&e)) return NO;
        return e!=_ownedSampledEpoch || cvKeyboardContext()!=_ownedKeyboardContext;
    }
}
- (int)captureOwnedSnapshot:(CVOwnedSceneSnapshot *)out after:(BOOL)after authority:(CVOwnedSceneAuthority **)authority
                 layerCount:(NSUInteger *)layerCount error:(NSError **)error {
    if (!out || !authority || !layerCount) { if(error)*error=fail(EINVAL,@"Snapshot, authority and count outputs required.");return EINVAL; }
    memset(out,0,sizeof(*out)); *authority=NULL; *layerCount=0;
    @synchronized(self) {
        int e=0; NSError *why=nil; uint64_t epoch=0;
        CVOwnedSceneSnapshot snap; memset(&snap,0,sizeof(snap));
        if (_closed || !_ownedPortrait || !_ownedAuthority || !_parameters || !_display) { e=ECANCELED; why=fail(e,@"No live owned portrait host scene."); }
        /* canon4.11 (keyboard stall root cause): the keyboard window context comes from the arbiter, not from the client
         * settings, so a change of it is a scene change of its own: it advances the epoch here, before this sample reads
         * the epoch, exactly as an accepted settings apply does (ownedBeginUpdate). The after-capture of the same sample
         * reuses the folded value, so before/after compare equal unless a genuine settings apply intervened. */
        uint32_t kc=after ? _ownedKeyboardContext : cvKeyboardContext();
        if (!e && !after && kc!=_ownedKeyboardContext) {
            fprintf(stderr,"frostline-keyboard context %u -> %u: new scene epoch\n",_ownedKeyboardContext,kc);
            _ownedKeyboardContext=kc; _ownedKeyboardOurs=cvKeyboardOfFoldingApp((pid_t)_child.val[5]); [self ownedBeginUpdate];
        }
        if (!e && (e=cv_owned_scene_epoch(_ownedAuthority,&epoch))) why=fail(e,@"Owned snapshot authority retired.");
        if (!e && !after) _ownedSampledEpoch=epoch;
        if (!e) {
            /* Actual retained immutable server settings of the ONE bound scene;
             * no display-size substitution. Identity transforms are the declared
             * NEW policy, not observed UIKit defaults. */
            id settings=[_parameters settings];
            if (!ownedFBSDispatch(settings,@selector(frame),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8",0x21208,NULL) ||
                !ownedFBSDispatch(settings,@selector(bounds),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8",0x21990,NULL) ||
                !ownedFBSDispatch(settings,@selector(interfaceOrientation),"q16@0:8",0x213f8,NULL) ||
                !signature(_display,@selector(scale),"d16@0:8")) { e=EPROTO; why=fail(e,@"Retained scene geometry getter ABI differs."); }
            else {
                id<CVPinnedOwnedPortraitSettings> typed=settings; CGRect f=[typed frame], b=[typed bounds];
                snap.epoch=epoch;
                snap.geometry=(CVGCAOwnedPortraitGeometry){.policy=CVGCAOwnedPortraitIdentityV1,.flags=0,.settings_epoch=epoch,
                    .scene_frame={f.origin.x,f.origin.y,f.size.width,f.size.height},
                    .scene_bounds={b.origin.x,b.origin.y,b.size.width,b.size.height},
                    .interface_orientation=[typed interfaceOrientation],
                    /* lab 3 v126: the composite's scale (the 1x owned framebuffer); the apps' scale N is checked at bind */
                    .scale=[(id<CVPinnedDisplayScale>)_display scale]/(CGFloat)fl_screen_app_scale(),
                    .scene_to_display={1,0,0,1,0,0}};
            }
        }
        if (!e) {
            /* EVERY actual ordered layer of the latest genuine client settings. */
            id client=_clientSettings, layers=nil;
            if (client && !ownedFBSDispatch(client,@selector(layers),"@16@0:8",0x578f8,NULL)) { e=EPROTO; why=fail(e,@"Client settings layers ABI differs."); }
            else layers=client ? [client layers] : nil;
            if (!e && layers && ![layers isKindOfClass:[NSOrderedSet class]]) { e=EPROTO; why=fail(e,@"layers is not an ordered set."); }
            NSUInteger count=(!e && layers) ? [layers count] : 0; *layerCount=count;
            if (!e && count>CVGCAOwnedPortraitMaxLayers) {
                fl_limit_hit("scene-layers",(long)count,CVGCAOwnedPortraitMaxLayers,"refused",&cv_layer_cap_hits);
                e=ENOTSUP; why=fail(e,[NSString stringWithFormat:@"Actual %lu scene layers exceed the owned v1 bound of %d; no partial render.",
                    (unsigned long)count,(int)CVGCAOwnedPortraitMaxLayers]);
            }
            NSUInteger i=0; BOOL placed=NO;
            if (!e) for (id layer in layers) {
                if (!layerGetter(layer,@selector(type),"q16@0:8",0x4ea64) || !layerGetter(layer,@selector(alignment),"q16@0:8",0x4ea6c) ||
                    !layerGetter(layer,@selector(isCAContextLayer),"B16@0:8",0x4ea98) || !layerGetter(layer,@selector(isKeyboardLayer),"B16@0:8",0x4eaa8) ||
                    !layerGetter(layer,@selector(contextID),"I16@0:8",0x4ea54) || !layerGetter(layer,@selector(renderID),"Q16@0:8",0x4ea5c) ||
                    !layerGetter(layer,@selector(level),"d16@0:8",0x4eaf0)) { e=EPROTO; why=fail(e,@"Pinned FBSSceneLayer getter ABI differs."); break; }
                id<CVPinnedSceneLayerMetadata> t=layer;
                /* UIKit publishes the hosted keyboard as a placeholder scene layer (type 2, keyboard,
                 * no CA context, ctx 0, level 1e7) that SpringBoard fills from the separate keyboard scene.
                 * There is nothing for this provider to composite there; drop it instead of refusing the whole
                 * scene (lab 3 flow49: tuple count=3 e=45 froze the display on every text-field focus). */
                /* lab 2 C70: a host's scene also carries the keyboard placeholder of a scene it hosts (a view service such as
                 * SafariViewService whose text field has focus): FrontBoard captures the hosted scene's layer into the host's
                 * set as an _FBSCapturedSceneLayer ("type: keyboard", owner = the hosted scene). It reports isKeyboardLayer NO,
                 * only its type is the keyboard type (2), so it is matched by type as well. Without this the whole layer set
                 * failed owned v1 (ENOTSUP) at every sample and DisplayHost stopped rendering while the hosted keyboard was up
                 * (MEASURED lab 2 t26: renders=0 from the first tap in the OAuth sheet's e-mail field). */
                if (([t isKeyboardLayer] || [t type]==CVSceneLayerTypeKeyboard) && ![t isCAContextLayer] && ![t contextID]) {
                    /* canon4.10 P98: host the keyboard window's own context here (as SpringBoard does) when the arbiter has one;
                     * it is an ordinary CA-context layer for the owned compositor, at the placeholder's place and level. */
                    if (!kc) continue;   /* canon4.11: the context folded into this epoch (above) */
                    snap.layers[i]=cvKeyboardLayer(kc,[t level],i); i++; placed=YES;
                    continue;
                }
                snap.layers[i]=(CVGCAOwnedPortraitLayer){.context_id=[t contextID],.render_id=[t renderID],.level=[t level],
                    .ordinal=(uint32_t)i,.type_raw=[t type],.alignment_raw=[t alignment],
                    .is_ca_context=(uint8_t)([t isCAContextLayer] ? 1 : 0),.is_keyboard=(uint8_t)([t isKeyboardLayer] ? 1 : 0),
                    .flags=0,.transform={1,0,0,1,0,0}};
                i++;
            }
            if (!e && kc && i && !placed && _ownedKeyboardOurs && i<CVGCAOwnedPortraitMaxLayers) { snap.layers[i]=cvKeyboardLayer(kc,1e7,i); i++; }
            snap.count=e ? 0 : i; /* after dropping keyboard placeholder layers */
        }
        if (!e && !after && (e=cv_owned_scene_publish(_ownedAuthority,&snap)))
            why=fail(e,e==ENODATA ? @"Owned scene carries no current layer at this epoch; no render." :
                e==ENOTSUP ? @"Actual geometry or ordered layer set is outside owned v1; no render." :
                @"Owned snapshot authority retired or changed without a new epoch.");
        if (e && e!=ECANCELED && !after) {   /* lab 2 C70: a refused layer set stops the display silently; log the first ones (capped) */
            static unsigned refusedLogs;
            if (refusedLogs++<12) {
                id client=_clientSettings; NSUInteger k=0;
                fprintf(stderr,"frostline-owned-refused e=%d epoch=%llu kept=%lu\n",e,(unsigned long long)snap.epoch,(unsigned long)snap.count);
                for (id layer in client ? [client layers] : nil) { id<CVPinnedSceneLayerMetadata> t=layer;
                    fprintf(stderr,"frostline-owned-refused i=%lu ctx=%u type=%ld align=%ld ca=%d kb=%d level=%g\n",(unsigned long)k++,
                        [t contextID],(long)[t type],(long)[t alignment],[t isCAContextLayer],[t isKeyboardLayer],[t level]);
                    if ([t type]!=1) fprintf(stderr,"frostline-owned-refused desc %s %s\n",object_getClassName(layer),[[[layer description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String]); }
            }
        }
        if (!e || e==ENOTSUP || e==ENODATA) *out=snap;
        *authority=_ownedAuthority;
        if (e && error) *error=why ?: fail(e,@"Owned snapshot capture refused.");
        return e;
    }
}
#endif
/* Under the monitor, once, at first success. The genuine BS queue owns
 * both accepted diff application and the entire later sample callout. Pinned
 * performAfter enqueues on that SAME serial queue; no independent render queue
 * can race a newly accepted scene change. The monitor is released for rendering. */
#ifdef ARM_GENUINE_CA_FIRST_FRAME_RETRY
/* lab 3 0182. Under the monitor from the diff path; the retry block runs on the same serial queue. */
- (void)scheduleFirstFrameRetry {
    if (_firstFrameRetryArmed || ![_queue isKindOfClass:NSClassFromString(@"BSServiceDispatchQueue")] ||
        !signature(_queue,@selector(performAfter:withBlock:),"v32@0:8d16@?24")) return;
    _firstFrameRetryArmed=YES;
    __weak CVFrontBoardHostScene *weakSelf=self;
    [_queue performAfter:CV_FIRST_FRAME_RETRY_S withBlock:^{ [weakSelf firstFrameRetry]; }];
}
- (void)firstFrameRetry {
    CVHostFirstFrameConsumer consumer=nil; audit_token_t child={{0}};
    CVSceneLayerRecord records[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger count=0, attempt=0;
    @synchronized(self) {
        _firstFrameRetryArmed=NO;
        if (_closed || !_connection || _firstFrameState!=CVFirstFramePending || !_firstFrameAttempts || !_firstFrameConsumer) return;
        NSError *copyError=[self sceneRecords:records count:&count];   /* lab 2 C42 */
        if (copyError.code==ENODATA) return;   /* lab 2 C42: no base window yet; a later diff retries */
        if (!copyError) [self adoptFirstFrameSet:records count:count];
        if (copyError) {
            _firstFrameState=CVFirstFrameEnded;
            [self record:@{@"event":@"first-frame-retry-not-attempted",@"errno":@(copyError.code),
                @"error":copyError.localizedDescription ?: [NSNull null]}];
            return;
        }
        consumer=_firstFrameConsumer; child=_child; attempt=++_firstFrameAttempts; _firstFrameState=CVFirstFrameInFlight;
    }
    NSError *frameError=nil; BOOL copied=NO;
    @try { copied=consumer(records,count,child,&frameError); }
    @catch(NSException *exception) { copied=NO; frameError=fail(EPROTO,exception.name ?: @"NSException"); }
    @synchronized(self) {
        NSError *resourceError=nil;
        BOOL live=[self liveCallError:nil]==nil && [self resources:&resourceError];
        NSInteger code=copied ? 0 : (frameError.code ?: EPROTO);
        if (!live) _firstFrameState=CVFirstFrameEnded;
        else if (copied) { _firstFrameState=CVFirstFrameCopied; if (_laterFrameConsumer) [self scheduleLaterSamples]; }
        else if ((code==EAGAIN || code==ENODATA) && _firstFrameAttempts<CV_FIRST_FRAME_MAX_ATTEMPTS) _firstFrameState=CVFirstFramePending;
        else _firstFrameState=CVFirstFrameEnded;
        if (_firstFrameState==CVFirstFramePending) [self scheduleFirstFrameRetry];
        if (copied || attempt<=8 || !(attempt&15) || _firstFrameState==CVFirstFrameEnded)
            [self record:@{@"event":@"first-frame-retry-attempt",@"attempt":@(attempt),@"copied":@(copied),@"frame_errno":@(code),
                @"resource_live_after":@(live),@"state":firstFrameStateName(_firstFrameState),@"timer_s":@(CV_FIRST_FRAME_RETRY_S)}];
    }
}
#endif
- (void)scheduleLaterSamples {
    if (![_queue isKindOfClass:NSClassFromString(@"BSServiceDispatchQueue")] ||
        !signature(_queue,@selector(performAfter:withBlock:),"v32@0:8d16@?24") ||
        !methodOrigin(class_getName(object_getClass(_queue)),@selector(performAfter:withBlock:),NO,0x2ab6c)) {
        [self endLaterSampling:@"same-BS-queue-timer-ABI-differs" error:fail(EPROTO,@"Need genuine serial BS performAfter.")];return;
    }
    _firstCopyNS=hostNowNS();
    [self recordSamplingBudget:'S'];
    NSUInteger epoch=_laterEpoch; id queue=_queue;
    /* Chain the samples. Queuing every offset up front gives sample T a dispatch_after leeway of ~T/10, so
     * the timers coalesced into batches 8-24 s apart (lab 3 flow50/51: display refreshed every 8-24 s). Each
     * link is due at its own offset from the first copy, scheduled from the previous one (<=~2 s ahead). */
    [self chainLaterSample:0 epoch:epoch queue:queue];
}
/* lab 3 v176 (review of #1095, design section 3): DisplayHost's /frames watch thread (frostline.frames-watch, fl_dir_watch.h). It
 * wakes the genuine CA clock (cv_gca_pacing_wake, which also clears its 100 ms probe caches) when a native shot request or the
 * native record switch appears, independently of the touch injector's progress, and on every RESCAN (an overflow or a lost watch:
 * a file may have been missed). The same thread looks whether the clock goes at all (CVClockLook). A host reader wakes it too: one of pixels with each write of display.demand, one of the scene
 * with each new request in scene.demand (CVSceneAsked). The clock sleeps only while this watch is armed (cv_gca_pacing_set_armed). Armed, it blocks in
 * poll() for up to CV_FRAMES_WATCH_RECHECK_MS, then re-checks the path's identity (fl_dw_same: an ancestor moved or a mount
 * covering /frames changes the inode at the path with no self event on the watched one; review of the idle stack, 11-22) and
 * rescans on a mismatch; a quiet timeout kicks nobody. Unarmed it re-arms on the header's backoff. FROSTLINE_SCENE_FILE_POLL=1 opens nothing: no thread,
 * never armed, so the clock keeps the every-period tick and its 100 ms probes. Started once, with the first paced chain. */
enum { CV_FRAMES_WATCH_FAST_MS = 100, CV_FRAMES_WATCH_RECHECK_MS = 5000 };
static void (*cvFramesFileWake)(void);
/* scene-asked-begin (test_scene_followers.py compiles this region) */
/* 1 when a write of the scene tap's demand page is worth a tick: its request counter (the second word, scene_tap.h) moved. A
 * reader writes the page four times a second, and those writes ask for nothing: a still screen's clock sleeps on through them.
 * The two writes after a request count too: the tap looks for a new page only every ST_RECHECK_NS (250 ms, one beat), so the
 * tick for the request itself may come too early. The words are only compared here, the tap checks them. A tick that comes for
 * nothing is all that a wrong page can cause. */
enum { CV_SCENE_ASKED_WRITES = 3 };
static int CVSceneAsked(const char *path, uint64_t *want, int *left) {
    uint64_t w[2]; int fd = open(path,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK|O_NOCTTY);
    if (fd < 0) return 0;
    ssize_t n = pread(fd,w,sizeof w,0); close(fd);
    if (n != (ssize_t)sizeof w) return 0;
    if (w[1] != *want) { *want = w[1]; *left = CV_SCENE_ASKED_WRITES; }
    if (*left <= 0) return 0;
    --*left; return 1;
}
/* scene-asked-end */
/* For the test on a phone alone (FROSTLINE_CLOCK_TEST=1 in DisplayHost's environment), a word in /frames/clock-test: "awake" throws the next tick of a clock that goes away
 * once it is hung up, "asleep" one of a clock that sleeps, "any N" the next N whatever they are, "stuck" makes one sample take 14 s, "lane"
 * ends the render lane as an error of the renderer does. */
enum { CV_CLOCK_AWAKE = 1, CV_CLOCK_ASLEEP, CV_CLOCK_ANY, CV_CLOCK_STUCK, CV_CLOCK_LANE };
static _Atomic int cvClockTest, cvClockTestCount;
static int CVClockTestOn(void) { static int on=-1; if (on<0) { const char *e=getenv("FROSTLINE_CLOCK_TEST"); on=e && !strcmp(e,"1"); } return on; }
static void CVClockTestRead(void) {
    char word[12]={0}; int fd=open("/frames/clock-test",O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK); if (fd<0) return;
    ssize_t n=read(fd,word,sizeof word-1); close(fd); if (n<=0) return;
    atomic_store(&cvClockTestCount,!strncmp(word,"any ",4) ? atoi(word+4) : 1);
    atomic_store(&cvClockTest,!strncmp(word,"awake",5) ? CV_CLOCK_AWAKE : !strncmp(word,"asleep",6) ? CV_CLOCK_ASLEEP : !strncmp(word,"any ",4) ? CV_CLOCK_ANY : !strncmp(word,"stuck",5) ? CV_CLOCK_STUCK : !strncmp(word,"lane",4) ? CV_CLOCK_LANE : 0);
}
static BOOL CVClockThrowsAway(const _Atomic int *quiet) {
    int want=atomic_load(&cvClockTest), asleep=want && atomic_load((_Atomic int *)quiet);
    if (!want || want>=CV_CLOCK_STUCK || want==(asleep ? CV_CLOCK_AWAKE : CV_CLOCK_ASLEEP)) return NO;
    if (atomic_fetch_sub(&cvClockTestCount,1)<=1) atomic_store(&cvClockTest,0);
    fprintf(stderr,"frostline-clock test: a tick was thrown away, %s\n",asleep ? "asleep" : "awake"); return YES;
}
static BOOL CVClockTestIs(int what) { if (atomic_load(&cvClockTest)!=what) return NO; atomic_store(&cvClockTest,0); return YES; }
static uint64_t cvClockAskedNS;   /* the watch thread's: when somebody asked for a picture, noted before the wake so that a link which runs at once is the answer */
static int CVFramesWatchMatch(const char *name, void *unused) {
    static uint64_t sceneWant; static int sceneLeft;   /* this thread's alone */
    (void)unused;
    if ((!strcmp(name,"frostline-native-shot.req") || !strcmp(name,"frostline-native-record") || !strcmp(name,"display.demand")) && cvFramesFileWake) {
        cvClockAskedNS=hostNowNS(); cvFramesFileWake(); return 1; }   /* somebody wants a picture: the thread looks whether the clock goes (CVClockLook) */
    else if (!strcmp(name,"scene.demand")) {   /* a reader of the scene is there and writes four times a second: the thread looks at each write, and a request is an ask */
        if (CVSceneAsked("/frames/scene.demand",&sceneWant,&sceneLeft) && cvFramesFileWake) { cvClockAskedNS=hostNowNS(); cvFramesFileWake(); }
        return 1; }
    else if (!strcmp(name,"device-orientation")) CVSceneFileKick(&cvSceneKickOrientation);   /* lab 3 v172/v176: scene followers */
    else if (!strcmp(name,"appearance")) CVSceneFileKick(&cvSceneKickAppearance);
    else if (!strcmp(name,"scene-foreground")) CVSceneFileKick(&cvSceneKickForeground);
    else if (!strcmp(name,"push-request")) CVSceneFileKick(&cvSceneKickPush);
    else if (!strcmp(name,"privacy-request")) CVSceneFileKick(&cvSceneKickPrivacy);
    else if (!strcmp(name,"location-request")) CVSceneFileKick(&cvSceneKickLocation);
    else if (!strcmp(name,"activity-request")) CVSceneFileKick(&cvSceneKickActivity);
    else if (!strcmp(name,"media-request")) CVSceneFileKick(&cvSceneKickMedia);
    else if (!strcmp(name,"face-request")) CVSceneFileKick(&cvSceneKickFace);
    else if (!strcmp(name,"clock-test") && CVClockTestOn()) CVClockTestRead();
    else if (!strcmp(name,"posture")) CVSceneFileKick(&cvSceneKickPosture);
    return 0;   /* keep waiting: the thread only dispatches */
}
static NSHashTable *CVHostKickScenes;   /* the paced scenes (below, with the quiet tick) */
static pthread_mutex_t CVHostKickLock=PTHREAD_MUTEX_INITIALIZER;
/* The one file about the display that a host reader looks at (`status`): it is there while nothing new can be seen, because the clock is held or the render lane has
 * ended, and says since when. */
#define CV_CLOCK_FILE "/frames/display-held"
/* One look after every paced scene's chain (clock-guard above); the time until the next one in ms. This thread's alone. */
static int CVClockLook(void) {
    static int off=-1; static BOOL said; BOOL held=NO; int next=CV_FRAMES_WATCH_RECHECK_MS;
    if (off<0) { const char *e=getenv("FROSTLINE_CLOCK_GUARD"); off=e && !strcmp(e,"0"); }   /* the way back: nobody looks after the clock */
    if (off) { cvClockAskedNS=0; return next; }
    @autoreleasepool {
        NSArray *scenes;
        pthread_mutex_lock(&CVHostKickLock); scenes=CVHostKickScenes.allObjects; pthread_mutex_unlock(&CVHostKickLock);
        uint64_t now=hostNowNS();
        for (CVFrontBoardHostScene *scene in scenes) {
            BOOL stands=NO;
            if ([scene clockLook:now asked:cvClockAskedNS stands:&stands]) next=CG_AGAIN_MS;
            held|=stands || [scene drawsNoMore];
        }
        cvClockAskedNS=0;
        if (held!=said) {
            said=held; char line[64]; int n=snprintf(line,sizeof line,"held at_ms=%llu\n",(unsigned long long)(now/1000000ull));
            if (held) CVWriteFramesStatus("/frames/.display-held.tmp",CV_CLOCK_FILE,line,n,sizeof line); else unlink(CV_CLOCK_FILE);
        }
    }
    return next;
}
static void *CVFramesWatchRun(void *unused) {
    (void)unused; pthread_setname_np("frostline.frames-watch");
    int next=CV_FRAMES_WATCH_RECHECK_MS; uint64_t checked=hostNowNS();
    for (;;) {
        int woken=fl_dir_watch_wait(&cvFramesWatch,CV_FRAMES_WATCH_FAST_MS,cg_wait(next,CV_FRAMES_WATCH_RECHECK_MS,checked,hostNowNS()),CVFramesWatchMatch,NULL);
        if (woken!=FL_DW_MATCH) checked=hostNowNS();
        next=CVClockLook();
        if (woken==FL_DW_RESCAN) {
            /* an overflow, a lost watch or a re-arm: a change may have been missed, every user re-checks */
            CVSceneFileKick(&cvSceneKickOrientation); CVSceneFileKick(&cvSceneKickAppearance);
            CVSceneFileKick(&cvSceneKickForeground); CVSceneFileKick(&cvSceneKickPush);
            CVSceneFileKick(&cvSceneKickPrivacy); CVSceneFileKick(&cvSceneKickLocation); CVSceneFileKick(&cvSceneKickActivity); CVSceneFileKick(&cvSceneKickMedia); CVSceneFileKick(&cvSceneKickFace); CVSceneFileKick(&cvSceneKickPosture);
            if (cvFramesFileWake) cvFramesFileWake();
        }
    }
    return NULL;
}
/* lab 3 v177 (whole-stack review of #1104): the glass hint watch (frostline.glass-watch). glass_ca.c reads the app's and the view
 * services' hint files in /Users/runner/tmp inside a render, so a hint renamed in, replaced or unlinked there with no commit
 * of its own had no wake while the clock rests. This watch calls cv_gca_pacing_rest_break(1) for those names (and on every
 * RESCAN). Started with the frames watch, only when glass is compiled in (cv_glass_hint_services) and the frames watch is not
 * forced off (FROSTLINE_SCENE_FILE_POLL=1: no glass watch either, so the rest beat stays at 1 s while glass is in). */
/* Review of the idle stack (11-22): two watches, the app tmp and the writer's /private/tmp fallback (glass_hint.m writes there when
 * /Users/runner/tmp fails; glass_ca.c reads both), each with a 5 s path-identity re-check; the rest beat needs both armed. */
enum { CV_GLASS_WATCH_RECHECK_MS = 5000 };
static fl_dir_watch cvGlassWatch, cvGlassTmpWatch;
static void (*cvGlassRestBreak)(int);
static int CVGlassWatchMatch(const char *name, void *unused) {
    (void)unused;
    if (!strncmp(name,"frostline-glass-hints",21) && cvGlassRestBreak) cvGlassRestBreak(1);
    return 0;
}
static void *CVGlassWatchRun(void *arg) {
    fl_dir_watch *w=arg; pthread_setname_np(w==&cvGlassWatch?"frostline.glass-watch":"frostline.glass-watch-tmp");
    for (;;)
        if (fl_dir_watch_wait(w,1000,CV_GLASS_WATCH_RECHECK_MS,CVGlassWatchMatch,NULL)==FL_DW_RESCAN && cvGlassRestBreak)   /* unarmed: nothing to poll, 1 s sleeps */
            cvGlassRestBreak(1);
    return NULL;
}
static void CVGlassWatchOne(fl_dir_watch *w,const char *dir,const char *tag,void (*setArmed)(const _Atomic int *)) {
    fl_dir_watch_init(w,dir,FL_IN_CLOSE_WRITE|FL_IN_MOVED_TO|FL_IN_MOVED_FROM|FL_IN_DELETE,tag,NULL);
    pthread_t th; int created=pthread_create(&th,NULL,CVGlassWatchRun,w);
    if (!created) pthread_detach(th);
    else { fl_dir_watch_close(w); fprintf(stderr,"frostline-dir-watch %s off: no thread (%d)\n",tag,created); }
    setArmed(&w->armed);
}
static void CVGlassWatchStart(void) {
    void *services=dlsym(RTLD_MAIN_ONLY,"cv_glass_hint_services");
    void (*setArmed)(const _Atomic int *)=(void (*)(const _Atomic int *))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_set_glass_armed");
    cvGlassRestBreak=(void (*)(int))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_rest_break");
    if (!services || !setArmed || !cvGlassRestBreak || cvFramesWatch.forced) return;
    CVGlassWatchOne(&cvGlassWatch,"/Users/runner/tmp","glass",setArmed);
    CVGlassWatchOne(&cvGlassTmpWatch,"/private/tmp","glass-tmp",setArmed);
}
static void CVFramesWatchStart(void) {
    static dispatch_once_t once;
    dispatch_once(&once,^{
        cvFramesFileWake=(void (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_wake");
        void (*setArmed)(const _Atomic int *)=(void (*)(const _Atomic int *))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_set_armed");
        unlink(CV_CLOCK_FILE);   /* said by the display host before this one */
        fl_dir_watch_init(&cvFramesWatch,"/frames",FL_IN_CLOSE_WRITE|FL_IN_MOVED_TO|FL_IN_CREATE,"frames",getenv("FROSTLINE_SCENE_FILE_POLL"));
        /* lab 3 v177 (whole-stack review): no thread = no watcher. A failed create closes the watch (armed stays 0), so the
         * clock keeps the every-period tick and its 100 ms probes instead of sleeping on a watch nobody drains. */
        pthread_t th; int created=cvFramesWatch.forced ? -1 : pthread_create(&th,NULL,CVFramesWatchRun,NULL);
        if (!created) pthread_detach(th);
        else if (!cvFramesWatch.forced) { fl_dir_watch_close(&cvFramesWatch); fprintf(stderr,"frostline-dir-watch frames off: no thread (%d)\n",created); }
        if (setArmed) setArmed(&cvFramesWatch.armed);
        CVGlassWatchStart();
    });
}
static void CVHostAuthorityWake(void) {   /* lab 3 v176: an authority change with no commit of its own */
    static void (*wake)(void); static dispatch_once_t once;
    dispatch_once(&once,^{ wake=(void (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_authority_wake"); });
    if (wake) wake();
}
static int (*cvQuietClear)(_Atomic int *);
/* lab 3 v171 quiet tick: the genuine CA clock (genuine_ca_output.m, cvQuietWake) calls CVHostPacingKick from whichever thread
 * saw the event (QuartzCore's committing thread, the injector) while the chain sleeps on a long quiet delay. The kick takes no
 * lock the render path holds: it only queues -pacingKick on each paced scene's own serial queue, where the pending link is
 * retired (its generation no longer matches) and the same sample index is chained again with a fresh delay. */
static void CVHostPacingKick(void) {
    @autoreleasepool {
        NSArray *scenes;
        pthread_mutex_lock(&CVHostKickLock); scenes=CVHostKickScenes.allObjects; pthread_mutex_unlock(&CVHostKickLock);
        for (CVFrontBoardHostScene *scene in scenes) [scene pacingKickSoon];
    }
}
/* lab 3 v177 (whole-stack review): a chain that ends (closed, ended, a new epoch, samples exhausted) or a scene that goes away
 * while its chain sleeps gives its sleeping count back; otherwise cvQuietChains kept counting it and every later commit fanned
 * out kicks for nothing. */
- (void)pacingQuietRetire {
    if (cvQuietClear) cvQuietClear(&_pacingQuiet);
    cg_rests(&_clock);
}
- (void)pacingKickSoon {
    id queue=_chainKickQueue; __weak CVFrontBoardHostScene *weakSelf=self;   /* never _queue: teardown clears it on another thread */
    if (queue) [queue performAfter:0 withBlock:^{ [weakSelf pacingKick]; }];
}
- (void)pacingKick {
    NSUInteger next, epoch;
    if (!cvQuietClear || !cvQuietClear(&_pacingQuiet)) return;   /* lab 3 v176: only a chain that sleeps re-chains */
    @synchronized(self) {
        if (!_chainLinked || _closed || _laterEnded || _chainEpoch!=_laterEpoch) return;
        _chainGen++; _chainLinked=NO; next=_chainNext; epoch=_chainEpoch;
    }
    [self chainLaterSample:next epoch:epoch queue:_chainKickQueue];
}
/* One look of the /frames watch's thread at this chain (clock-guard above); YES: look again soon. It takes no lock that the scene's queue may hold. */
- (BOOL)clockLook:(uint64_t)now asked:(uint64_t)asked stands:(BOOL *)stands {
    cg_watch *w=&_clockWatch;
    if (asked) cg_ask(w,asked);
    int found=cg_look(&_clock,w,now); unsigned long long ms=(unsigned long long)((now-w->since)/1000000ull);
    if (found==CG_TIMER) dispatch_after(dispatch_time(DISPATCH_TIME_NOW,NSEC_PER_MSEC),dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE,0),^{});
    else if (found==CG_LINK) [self chainAgainSoon];
    else if (found==CG_HELD) fprintf(stderr,"frostline-clock held for_ms=%llu by=%s\n",ms,atomic_load(&_clock.began) ? "a sample that does not end" : "a tick that does not come");
    else if (found==CG_BACK) {
        static unsigned n;   /* this thread's */
        if (w->step>=CG_TIMER_SET && atomic_load(&_clock.ran)!=w->seen && (++n<=4096 || !(n&(n-1))))
            fprintf(stderr,"frostline-clock stood n=%u for_ms=%llu went on after=%s\n",n,ms,w->step==CG_TIMER_SET ? "a new timer" : w->step==CG_LINK_HUNG ? "a new link" : "being held");
        w->step=CG_GOES;
    }
    *stands=w->step==CG_STANDS;
    return found==CG_SOON || found==CG_TIMER || found==CG_LINK;
}
/* The render lane or the sampling has ended by an error (endRenderLane, in the log) while the app lives: the clock may go on, and no tick draws. Only a new display host
 * helps. An app that has ended took its lane with it, which is no fault of the display. */
- (BOOL)drawsNoMore { return !_closed && (_followRenderEnded || _laterEnded) && !kill((pid_t)_child.val[5],0); }
/* The link of a clock that stands is hung up anew and runs at once: no timer is asked for it. The old one, should it ever come, finds another generation. */
- (void)chainAgainSoon {
    id queue=_chainKickQueue; __weak CVFrontBoardHostScene *weakSelf=self; uint64_t ran=atomic_load(&_clock.ran);
    if (queue) [queue performAfter:0 withBlock:^{ [weakSelf chainAgainAfter:ran]; }];
}
- (void)chainAgainAfter:(uint64_t)ran {
    NSUInteger next, epoch;
    @synchronized(self) {
        if (!_chainLinked || _closed || _laterEnded || _chainEpoch!=_laterEpoch || atomic_load(&_clock.ran)!=ran) return;   /* it came meanwhile */
        _chainGen++; _chainLinked=NO; next=_chainNext; epoch=_chainEpoch;
    }
    [self chainLaterSample:next epoch:epoch queue:_chainKickQueue atOnce:YES];
}
- (void)chainLaterSample:(NSUInteger)i epoch:(NSUInteger)epoch queue:(id)queue {
    [self chainLaterSample:i epoch:epoch queue:queue atOnce:NO];
}
- (void)chainLaterSample:(NSUInteger)i epoch:(NSUInteger)epoch queue:(id)queue atOnce:(BOOL)atOnce {
    BOOL throttled; NSUInteger gen;
    @synchronized(self) {
        _chainLinked=NO;
        if (_closed || _laterEnded || epoch!=_laterEpoch || CV_LATER_SAMPLES_EXHAUSTED(i)) {
            [self setSamplingThrottled:NO];
            [self pacingQuietRetire];
            return;
        }
        [self refillRequestBudget];
        throttled=_callThrottled;
        [self setSamplingThrottled:throttled && !_followRenderEnded];
    }
    double due=CV_LATER_OFFSET_S(i)-(double)(hostNowNS()-_firstCopyNS)/1e9;
    /* L4-0027: with damage pacing the genuine CA output's phase-locked clock picks the delay (looked up in this image) */
    static double (*pacedDelay)(_Atomic int *); static int pacedLooked;
    if (!pacedLooked) { pacedLooked=1; if (CVFramePacingOn())
        pacedDelay=(double (*)(_Atomic int *))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_next_delay_q");
        cvQuietClear=pacedDelay ? (int (*)(_Atomic int *))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_quiet_clear") : NULL;
        void (*setKick)(void (*)(void))=cvQuietClear ? (void (*)(void (*)(void)))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_set_kick") : NULL;
        if (setKick) { CVFramesWatchStart(); setKick(CVHostPacingKick); } }
    if (pacedDelay && !_chainKickable && queue==_queue) {   /* lab 3 v171: this scene's chain can be woken */
        _chainKickable=YES; _chainKickQueue=queue;
        pthread_mutex_lock(&CVHostKickLock);
        if (!CVHostKickScenes) CVHostKickScenes=[NSHashTable weakObjectsHashTable];
        [CVHostKickScenes addObject:self];
        pthread_mutex_unlock(&CVHostKickLock);
    }
    /* lab 4 L4-0059: the first paced sample too. Sample 0 used to wait for the canon table's 2 s first offset, so after
     * the first hosted frame the display stood still for 2 s and no scene-context frame row (input and relaunch
     * readiness need its context id) existed until then; with damage pacing the clock is the display refresh. */
    if (pacedDelay) { double d=pacedDelay(_chainKickable && queue==_chainKickQueue ? &_pacingQuiet : NULL); if (d>=0) due=d;
#ifdef ARM_GENUINE_CA_EARLY_CLOCKS
        else if (i==0) due=CVLaterFramePeriodS();   /* the clock starts with the first paced render: one refresh period */
#endif
    }
    /* Keep presenting the accepted scene under P34 backpressure. Use a fresh
     * delay on each link so an overdue damage grid cannot spin the BS queue. */
    if (throttled) due=CV_HOST_THROTTLED_SAMPLE_S;
    if (atOnce) due=0;
    @synchronized(self) { gen=++_chainGen; _chainNext=i; _chainEpoch=epoch; _chainLinked=YES; }
    __weak CVFrontBoardHostScene *weakSelf=self;
    void (^link)(void)=^{
        CVFrontBoardHostScene *strong=weakSelf; if (!strong) return;
        @synchronized(strong) {   /* lab 3 v171: a kick already re-chained this sample */
            if (gen!=strong->_chainGen) return;
            strong->_chainLinked=NO;
        }
        cg_runs(&strong->_clock,hostNowNS());
        if (CVClockTestIs(CV_CLOCK_STUCK)) { fprintf(stderr,"frostline-clock test: a sample that takes 14 s\n"); sleep(14); }
        if (CVClockTestIs(CV_CLOCK_LANE)) @synchronized(strong) { [strong endRenderLane:fail(ECANCELED,@"A test ended it.") site:"test"]; }
        if (throttled) @synchronized(strong) {
            if (strong->_closed || strong->_laterEnded || epoch!=strong->_laterEpoch) { [strong pacingQuietRetire]; return; }
            if (strong->_samplingThrottled) {
                strong->_samplesThrottled++;
                [strong recordSamplingBudget:'P'];
            }
        }
        [strong laterSample:i epoch:epoch];
        /* canon4.2 (lab 3 verdict16): missed presentation slots are dropped. Catch-up renders on this serial
         * scene queue would compete with pending input and settings changes. */
        NSUInteger next=i+1;
#ifdef ARM_GENUINE_CA_EARLY_CLOCKS
        double elapsed=(double)(hostNowNS()-strong->_firstCopyNS)/1e9;
        if (!pacedDelay && elapsed>CV_LATER_OFFSET_S(next))
            /* Keep only the latest overdue slot. Queue one immediate
             * sample behind already-pending scene work; never replay a backlog.
             * Rounding up here added another idle period after a render that
             * missed the next slot by even a fraction of a millisecond. */
            next=(NSUInteger)((elapsed-(double)CVLaterFrameOffsets[0])/CVLaterFramePeriodS());
        /* L4-0027: paced, the same rule: missed slots are dropped and one late frame runs at once (no backlog); measured on
         * Wikipedia, waiting for the next grid slot instead locked a 17 ms frame to 30 fps */
#endif
        [strong chainLaterSample:next epoch:epoch queue:queue];
    };
    /* lab 3 v180 frame step (genuine_ca_output.m): while a take runs, the next link is parked there instead of waiting on the
     * held device clock, and runs at once on the runner's request; the step is acknowledged after the link, whatever it did.
     * Without FROSTLINE_FRAME_STEP, or between takes, park returns 0 and the link is scheduled exactly as before. */
    static int (*stepPark)(void (^)(void)); static void (*stepDone)(void); static int stepLooked;
    if (!stepLooked) { stepLooked=1; stepPark=(int (*)(void (^)(void)))dlsym(RTLD_MAIN_ONLY,"cv_gca_frame_step_park");
        stepDone=(void (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_gca_frame_step_done"); }
    cg_rests(&_clock);
    if (stepPark && stepDone && stepPark(^{ [queue performAfter:0 withBlock:^{ link(); stepDone(); }]; })) return;
    cg_hung(&_clock,hostNowNS()+(uint64_t)((due>0 ? due : 0)*1e9));
    if (CVClockThrowsAway(&_pacingQuiet)) return;
    [queue performAfter:(due>0 ? due : 0) withBlock:link];
}
/* Owned clock sample of the latest previously accepted genuine settings. Not an
 * incoming message: callError/currentContext are not consulted or forged; the
 * host's own resource lease check and the bridge's lease/audit checks apply. */
- (void)laterSample:(NSUInteger)index epoch:(NSUInteger)epoch {
    if (_followScene) { [self followSample:index epoch:epoch];return; }
    CVHostFirstFrameConsumer consumer=nil; audit_token_t child={{0}};
    CVSceneLayerRecord records[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger count=0, sample=0;
    uint64_t fired=hostNowNS(), firstCopy=0;
    const char *queueLabel=dispatch_queue_get_label(DISPATCH_CURRENT_QUEUE_LABEL);
    @synchronized(self) {
        if (_closed || _laterEnded || epoch!=_laterEpoch || !_laterFrameConsumer || _laterInFlight ||
            CV_LATER_SAMPLES_EXHAUSTED(_laterSamples)) return;
        /* Host-local lifetime/immutable metadata only here. Genuine CADisplay,
         * UIS and live independent child/resource validation are performed by
         * the bridge BEFORE/AFTER rendering, inside its ONE kernel watchdog. */
        if (!_connection || _firstFrameState!=CVFirstFrameCopied) {
            [self endLaterSampling:@"host-authority-retired" error:fail(ECANCELED,@"Host sampling authority retired.")];return;
        }
        NSError *error=[self laterTuple:records count:&count];
        if (error) { [self endLaterSampling:@"latest-settings-changed-scene-layer" error:error];return; }
        consumer=_laterFrameConsumer; child=_child; sample=++_laterSamples; _laterInFlight=YES; firstCopy=_firstCopyNS;
    }
    NSError *frameError=nil; BOOL copied=NO;
    @try { copied=consumer(records,count,child,&frameError); }
    @catch(NSException *exception) { copied=NO; frameError=fail(EPROTO,exception.name ?: @"NSException"); }
    @synchronized(self) {
        _laterInFlight=NO;
        NSError *resourceError=nil;
        BOOL live=!_closed && _connection && !_laterEnded && epoch==_laterEpoch;
        CVSceneLayerRecord latest[CV_FIRST_FRAME_MAX_LAYERS];NSUInteger latestCount=0;
        if(live) {
            resourceError=[self laterTuple:latest count:&latestCount];
            live=!resourceError && latestCount==count && sameLayerTuple(&latest[0],&records[0]);
        }
        if(!live && !resourceError)resourceError=fail(ESTALE,@"Host epoch/scene changed during sample; no frame credit.");
        BOOL credited=copied && live;
        NSInteger code=!live ? resourceError.code : (copied ? 0 : (frameError.code ?: EPROTO));
        BOOL ends=!live || (!copied && code!=EAGAIN && code!=ENODATA);
        if (ends) { _laterEnded=YES; _laterEpoch++; }
        [self recordReserved:@{@"event":@"later-frame-sample",@"sample":@(sample),
            @"queue":queueLabel ? @(queueLabel) : [NSNull null],
            @"scheduled_offset_s":@(CV_LATER_OFFSET_S(index)),@"fired_offset_ms":@((fired-firstCopy)/1000000ull),
            @"layers":@[@{@"ordinal":@0,@"context":@(records[0].context_id),
                @"render_id":[NSString stringWithFormat:@"%llu",(unsigned long long)records[0].render_id],@"level":@(records[0].level)}],
            @"copied":@(credited),@"copy_completed_before_host_recheck":@(copied),@"frame_errno":@(code),
            @"frame_error":credited ? [NSNull null] : (resourceError.localizedDescription ?: frameError.localizedDescription ?: [NSNull null]),
            @"resource_live_after":@(live),@"resource_error":resourceError.localizedDescription ?: [NSNull null],
            @"sampling_ended":@(ends),@"later_diffs_applied":@(_laterDiffsApplied),
            @"render_id_is_seed":@NO,@"context_ownership_proven":@NO,@"attachment_supported":@NO}];
    }
}
/* Follow-scene clock: same queue/epoch/guards as laterSample, but it reads the
 * LATEST actual records each time. Every clock consumes one of the three
 * samples whether or not it renders; there are no retries. */
- (void)followSample:(NSUInteger)index epoch:(NSUInteger)epoch {
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
    if (_ownedPortrait) { [self ownedSample:index epoch:epoch];return; }
#endif
    CVHostFirstFrameConsumer consumer=nil; audit_token_t child={{0}};
    CVSceneLayerRecord records[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger count=0; __block NSUInteger sample=0;
    uint64_t fired=hostNowNS(); __block uint64_t firstCopy=0; NSArray *meta=nil;
    const char *queueLabel=dispatch_queue_get_label(DISPATCH_CURRENT_QUEUE_LABEL);
    NSDictionary *(^row)(NSArray *)=^NSDictionary *(NSArray *layers){
        return @{@"event":@"later-frame-sample",@"mode":@"follow-scene",@"sample":@(sample),
            @"queue":queueLabel ? @(queueLabel) : [NSNull null],@"scheduled_offset_s":@(CV_LATER_OFFSET_S(index)),
            @"fired_offset_ms":@((fired-firstCopy)/1000000ull),@"layers":layers ?: [NSNull null],
            @"count":layers ? @(layers.count) : (self->_followLayerCountKnown ? @(self->_followLayerCount) : [NSNull null]),@"metadata_complete":@(layers!=nil),
            @"render_lane_retired":@(self->_followRenderEnded),
            @"later_diffs_applied":@(self->_laterDiffsApplied),@"alignment_interpreted":@NO,
            @"render_id_is_seed":@NO,@"context_ownership_proven":@NO,@"attachment_supported":@NO};
    };
    @synchronized(self) {
        if (_closed || _laterEnded || epoch!=_laterEpoch || !_laterFrameConsumer || _laterInFlight ||
            CV_LATER_SAMPLES_EXHAUSTED(_laterSamples)) return;
        if (!_connection || _firstFrameState!=CVFirstFrameCopied) {
            [self endLaterSampling:@"host-authority-retired" error:fail(ECANCELED,@"Host sampling authority retired.")];return;
        }
        sample=++_laterSamples; firstCopy=_firstCopyNS;
        NSError *shape=[self followTarget:records count:&count metadata:&meta];
        if (shape || _followRenderEnded) {
            BOOL ends=shape.code==EPROTO;
            if (ends) { _laterEnded=YES; _laterEpoch++; }
            if (shape && !meta && !ends) [self endRenderLane:shape site:"follow-shape"];
            NSError *reason=shape ?: _followRenderError ?: fail(ESTALE,@"Current-scene render lane already retired; live FBS retention continues.");
            NSMutableDictionary *r=[row(meta) mutableCopy];
            [r addEntriesFromDictionary:@{@"consumer_called":@NO,@"copied":@NO,@"frame_errno":@(reason.code),
                @"frame_error":reason.localizedDescription ?: [NSNull null],@"sampling_ended":@(ends)}];
            [self recordReserved:r];return;
        }
        consumer=_laterFrameConsumer; child=_child; _laterInFlight=YES;
    }
    NSError *frameError=nil; BOOL copied=NO;
    @try { copied=consumer(records,count,child,&frameError); }
    @catch(NSException *exception) { copied=NO; frameError=fail(EPROTO,exception.name ?: @"NSException"); }
    @synchronized(self) {
        _laterInFlight=NO;
        BOOL authority=!_closed && _connection && !_laterEnded && epoch==_laterEpoch;
        CVSceneLayerRecord latest[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger latestCount=0; NSArray *latestMeta=nil;
        NSError *after=authority ? [self followTarget:latest count:&latestCount metadata:&latestMeta] : nil;
        BOOL sameTarget=authority && !after && latestCount==1 && sameLayerTuple(&latest[0],&records[0]);
        BOOL credited=copied && sameTarget;
        NSInteger code=credited ? 0 : (!authority ? ECANCELED : (copied ? ESTALE : (frameError.code ?: EPROTO)));
        /* Only the module's explicit disposition permits another render call:
         * an ENODATA/EAGAIN from the copy lease can be fatal. Render retirement
         * never retires the independently live FBS settings authority or clocks. */
        BOOL retryable=!copied && [frameError.userInfo[@"current_scene_snapshot_retryable"] isEqual:@YES] &&
            [frameError.userInfo[@"current_scene_snapshot_lane_retired"] isEqual:@NO];
        if (!copied && !retryable) [self endRenderLane:frameError ?: fail(EPROTO,@"Current-scene renderer failed without disposition.") site:"follow-render"];
        BOOL ends=!authority || after.code==EPROTO;
        if (ends) { _laterEnded=YES; _laterEpoch++; }
        NSMutableDictionary *r=[row(meta) mutableCopy];
        [r addEntriesFromDictionary:@{@"consumer_called":@YES,@"copied":@(credited),@"copy_completed_before_host_recheck":@(copied),
            @"frame_errno":@(code),@"frame_error":credited ? [NSNull null] :
                ((!sameTarget && copied) ? @"Latest target changed during the sample; no credit." : (frameError.localizedDescription ?: [NSNull null])),
            @"host_authority_after":@(authority),@"same_target_after":@(sameTarget),@"sampling_ended":@(ends)}];
        [self recordReserved:r];
    }
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* Owned clock: same queue/epoch/sample guards and the same three clocks as
 * followSample, no retries. The consumer captures the complete snapshot under
 * its armed watchdog; this host credits a copy only when the before/after
 * snapshots match and the authority epoch is unchanged. Render retirement never
 * retires the live FBS settings authority or the remaining clocks. */
- (void)ownedSample:(NSUInteger)index epoch:(NSUInteger)epoch {
    CVHostOwnedSnapshotConsumer consumer=nil; NSUInteger sample=0;
    uint64_t fired=hostNowNS(), firstCopy=0;
    const char *queueLabel=dispatch_queue_get_label(DISPATCH_CURRENT_QUEUE_LABEL);
    NSMutableDictionary *base=[@{@"event":@"later-frame-sample",@"mode":@"owned-portrait-scene",
        @"policy":@"owned_portrait_identity_v1",@"queue":queueLabel ? @(queueLabel) : [NSNull null],
        @"scheduled_offset_s":@(CV_LATER_OFFSET_S(index)),@"alignment_interpreted":@NO,
        @"render_id_is_seed":@NO,@"context_ownership_proven":@NO,@"attachment_supported":@NO} mutableCopy];
    @synchronized(self) {
        if (_closed || _laterEnded || epoch!=_laterEpoch || !_laterFrameConsumer || _laterInFlight ||
            CV_LATER_SAMPLES_EXHAUSTED(_laterSamples)) return;
        if (!_connection || _firstFrameState!=CVFirstFrameCopied) {
            [self endLaterSampling:@"host-authority-retired" error:fail(ECANCELED,@"Host sampling authority retired.")];return;
        }
        sample=++_laterSamples; firstCopy=_firstCopyNS;
        base[@"sample"]=@(sample); base[@"fired_offset_ms"]=@((fired-firstCopy)/1000000ull);
        base[@"later_diffs_applied"]=@(_laterDiffsApplied);
        if (_followRenderEnded || !_ownedConsumer) {
            NSError *reason=_followRenderError ?: fail(ESTALE,@"Owned render lane already retired; live FBS retention continues.");
            [base addEntriesFromDictionary:@{@"consumer_called":@NO,@"copied":@NO,@"frame_errno":@(reason.code),
                @"frame_error":reason.localizedDescription ?: [NSNull null],@"render_lane_retired":@YES,@"sampling_ended":@NO}];
            [self recordReserved:base];return;
        }
        consumer=_ownedConsumer; _laterInFlight=YES;
    }
    NSDictionary *bridgeRow=nil; NSError *frameError=nil; BOOL copied=NO;
    @try { copied=consumer(self,sample,&bridgeRow,&frameError); }
    @catch(NSException *exception) { copied=NO; frameError=fail(EPROTO,exception.name ?: @"NSException"); }
    /* L4-0027: a paced tick without damage is not a sample outcome; no row, no lane decision */
    if (!copied && [frameError.userInfo[@"frostline_pacing_skip"] isEqual:@YES]) {
        @synchronized(self) { _laterInFlight=NO; _laterSamples--; }
        return;
    }
    @synchronized(self) {
        _laterInFlight=NO;
        BOOL authority=!_closed && _connection && !_laterEnded && epoch==_laterEpoch;
        uint64_t epochNow=0; int epochError=_ownedAuthority ? cv_owned_scene_epoch(_ownedAuthority,&epochNow) : ESTALE;
        BOOL retryable=!copied && [frameError.userInfo[@"owned_portrait_snapshot_retryable"] isEqual:@YES] &&
            [frameError.userInfo[@"owned_portrait_snapshot_lane_retired"] isEqual:@NO];
        /* owned_scene_snapshot.h cv_owned_frame_outcome: a frame the scene outran (a rotation's settings apply during the render)
         * is dropped and the next tick renders the new epoch; only a lease change or an unexplained change ends the lane */
        NSNumber *frameEpoch=[bridgeRow[@"snapshot_epoch"] isKindOfClass:NSNumber.class] ? bridgeRow[@"snapshot_epoch"] : nil;
        int outcome=cv_owned_frame_outcome(authority,copied,retryable,[bridgeRow[@"same_target_after"] isEqual:@YES],
            [bridgeRow[@"lease_valid_after"] isEqual:@YES],frameEpoch.unsignedLongLongValue,epochError ?: (frameEpoch ? 0 : EPROTO),epochNow);
        BOOL sameTarget=outcome==CV_OWNED_FRAME_CREDITED;
        BOOL credited=copied && sameTarget;
        NSInteger code=credited ? 0 : (!authority ? ECANCELED : (copied ? ESTALE : (frameError.code ?: EPROTO)));
        /* a scene that keeps outrunning its frames draws nothing: say so at 1, 2, 4, ... superseded frames since the last drawn
         * one (the rows are capped) */
        if (outcome==CV_OWNED_FRAME_DROPPED && (copied || [frameError.userInfo[@"owned_portrait_snapshot_superseded"] isEqual:@YES])) {
            NSUInteger run=++_ownedSupersededRun;
            if (!(run & (run-1))) fprintf(stderr,"frostline-render-lane frame superseded run=%lu copied=%d epoch=%llu now=%llu\n",
                (unsigned long)run,(int)copied,frameEpoch.unsignedLongLongValue,(unsigned long long)epochNow);
        } else if (outcome==CV_OWNED_FRAME_CREDITED) _ownedSupersededRun=0;
        if (outcome==CV_OWNED_FRAME_RETIRE)
            [self endRenderLane:copied ? fail(ESTALE,@"Owned target or lease changed during the copy, with no newer scene epoch to explain it.") :
                (frameError ?: fail(EPROTO,@"Owned renderer failed without disposition.")) site:copied ? "owned-copy" : "owned-render"];
        BOOL ends=!authority;
        if (ends) { _laterEnded=YES; _laterEpoch++; }
        [base addEntriesFromDictionary:@{@"consumer_called":@YES,@"copied":@(credited),@"copy_completed_before_host_recheck":@(copied),
            @"frame_errno":@(code),@"frame_error":credited ? [NSNull null] :
                ((copied && !sameTarget) ? @"Owned target changed during the sample; no credit." : (frameError.localizedDescription ?: [NSNull null])),
            @"retryable":@(retryable),@"host_authority_after":@(authority),@"same_target_after":@(sameTarget),
            @"authority_epoch_after":epochError ? [NSNull null] : [NSString stringWithFormat:@"%llu",(unsigned long long)epochNow],
            @"render_lane_retired":@(_followRenderEnded),@"sampling_ended":@(ends),@"bridge":bridgeRow ?: [NSNull null],
            @"outcome":outcome==CV_OWNED_FRAME_CREDITED ? @"credited" : outcome==CV_OWNED_FRAME_DROPPED ? @"dropped" : @"retire"}];
        [self recordReserved:base];
    }
}
#endif
- (void)closeIncoming:(NSString *)reason selector:(id)name error:(NSError *)error {
    [self record:@{@"event":@"incoming-message-closed",@"reason":reason,
        @"selector":[name isKindOfClass:[NSString class]] ? name : [NSNull null],
        @"errno":error ? @(error.code) : [NSNull null],@"error":error.localizedDescription ?: [NSNull null]}];
    [self invalidate];
}
/* BS message handler: synchronous on the configured BS queue inside BS's
 * callout context (BS 0x20784), once per enumerated submessage. BS performs
 * batch sentinel accounting after return; the incoming message is never retained,
 * invalidated or answered here except through its own createReply. */
- (void)receiveIncomingMessage:(id)object {
    @try { [self dispatchIncomingMessage:object]; }
    @catch(NSException *exception) { [self closeIncoming:@"exception" selector:nil error:fail(EPROTO,exception.name ?: @"NSException")]; }
}
- (void)dispatchIncomingMessage:(id)object {
    if (!pinnedRole(object,"BSXPCServiceConnectionMessage") || !pinnedRole(object,"BSXPCCoder")) {
        [self closeIncoming:@"message-abi" selector:nil error:nil];return;
    }
    id<CVPinnedIncomingMessage> message=object;
    BOOL replyBearing=[message expectsReply];
    NSError *callError; NSDictionary *schemas;
    @synchronized(self) { callError=[self callError]; schemas=_incoming; }
    id name=[message decodeStringForKey:@"bsxpc_SEL"];
    NSDictionary *schema=[name isKindOfClass:[NSString class]] ? schemas[name] : nil;
    if (!schema) { [self closeIncoming:@"unknown-selector" selector:name error:nil];return; }
    if ([message containsValueForKey:@"BSXPCReturnError"]) { [self closeIncoming:@"return-error-in-request" selector:name error:nil];return; }
    NSArray *arguments=nil;
    if (!callError) {
        NSError *decodeError=nil; arguments=decodeArguments(message,schema[@"arguments"],&decodeError);
        if (!arguments) { [self closeIncoming:@"malformed-arguments" selector:name error:decodeError];return; }
    }
    SEL selector=NSSelectorFromString(name); NSError *refusal=nil;
    switch ([schema[@"index"] intValue]) {
    case CVInHandshake: [self handshakeWithRemnants:argumentAt(arguments,0) callError:callError];break;
    case CVInSettingsDiff:
        refusal=[self settingsDiffForIdentity:argumentAt(arguments,0) diff:argumentAt(arguments,1) callError:callError];
        if (!callError) [self launchActivationAfterDiff];   /* lab 3 v55 L3-0306 */
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
        if (!callError) [self answerOrientationRequest:argumentAt(arguments,2)];   /* lab 2 C98: the transition context carries requests */
        if (!callError) [self applyPendingDeviceOrientation];   /* lab 2 C170 */
        if (!callError) [self applyPendingAppearance];   /* lab 2 t134 */
        if (!callError) [self applyPendingSceneRegions];   /* lab 3 v189 posture P3 */
#endif
        break;
    case CVInReceiveActions:
#ifdef ARM_FB_TOLERANT_ACTIONS
        /* lab 3 0191: FrontBoard keeps the scene for client actions it does not handle (UIKit sends
         * sceneID:didReceiveActions:forExtension: for e.g. scene-session or status actions); unhandled actions are
         * invalidated, so a responder's handler gets BSActionErrorDomain "invalidated", and the workspace connection
         * stays. Invalidating the host connection here made FBSWorkspaceScenesClient _queue_invalidate every scene:
         * UISceneDidDisconnect, app background (TapLedger l3-402/l3-403). */
        if (!callError) { @synchronized(self){[self tolerateActions:argumentAt(arguments,1) extension:argumentAt(arguments,2)];} break; }
#endif
        /* fall through */
    case CVInInvalidate:
        @synchronized(self){[self unsupported:selector callError:callError];[self invalidate];}break;
    default: @synchronized(self){refusal=[self unsupported:selector callError:callError];}break;
    }
    id errorKey=schema[@"error_key"];
    const char *queue=dispatch_queue_get_label(DISPATCH_CURRENT_QUEUE_LABEL);
    NSMutableDictionary *transport=[@{@"event":@"incoming-refusal-transport",@"selector":name,
        @"reply_bearing":@(replyBearing),@"has_completion":@(errorKey!=[NSNull null]),
        @"errno":refusal ? @(refusal.code) : [NSNull null],@"domain":refusal.domain ?: [NSNull null],
        @"reply_created":@NO,@"reply_sent":@NO,@"transport_completion_called":@NO,
        @"attachment_supported":@NO,@"presentation_observed":@NO,
        @"queue":@(queue ?: ""),@"main_thread":@([NSThread isMainThread])} mutableCopy];
    if (errorKey==[NSNull null]) {
        /* No completion in the schema: never invent a reply. Record only an anomaly. */
        if (replyBearing) [self record:transport];
        return;
    }
    if (!replyBearing) { [self record:transport];return; }
    id reply=[message createReply];
    if (!pinnedRole(reply,"BSXPCServiceConnectionMessage") || !pinnedRole(reply,"BSXPCCoder")) {
        [self record:transport];[self closeIncoming:@"reply-unavailable" selector:name error:refusal];return;
    }
    id<CVPinnedIncomingMessage> response=reply;
    /* Exact completion schema: void(^)(NSError*) -> key "1"; (id,NSError*) -> nil
     * object omitted, error at key "2". */
    [response encodeObject:refusal forKey:errorKey];
    (void)[response _finishCoding];
    BOOL sent=[response send];
    [response invalidate];
    transport[@"reply_created"]=@YES; transport[@"reply_sent"]=@(sent);
    [self record:transport];
}
/* Default interface-target dispatch is replaced by the message handler above.
 * If it is ever reached, refuse closed: no completion, no reply, no fallback. */
- (void)defaultDispatchReached:(SEL)selector {
    [self record:@{@"event":@"default-dispatch-refused",@"selector":NSStringFromSelector(selector)}];[self invalidate];
}
- (void)handshakeWithRemnants:(id)remnants { (void)remnants;[self defaultDispatchReached:_cmd]; }
- (void)workspaceID:(id)workspace sendActions:(id)actions completion:(void (^)(NSError *))completion {
    (void)workspace;(void)actions;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)createSceneWithOptions:(id)options completion:(void (^)(NSError *))completion {
    (void)options;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)requestSceneWithOptions:(id)options completion:(void (^)(id,NSError *))completion {
    (void)options;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity didUpdateClientSettingsWithDiff:(id)diff transitionContext:(id)context completion:(void (^)(NSError *))completion {
    (void)identity;(void)diff;(void)context;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity didReceiveActions:(id)actions forExtension:(id)extension {
    (void)identity;(void)actions;(void)extension;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity handleInvocation:(id)invocation completion:(void (^)(id,NSError *))completion {
    (void)identity;(void)invocation;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity sendMessage:(id)message withResponse:(void (^)(id,NSError *))completion {
    (void)identity;(void)message;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity invalidateWithContext:(id)context clientError:(id)clientError {
    (void)identity;(void)context;(void)clientError;[self defaultDispatchReached:_cmd];
}
- (NSDictionary *)copyHIDBindingForChild:(audit_token_t)child workspaceEndpoint:(id)endpoint error:(NSError **)error {
    id identity, display;
    @synchronized(self) {
        if (![self resources:error]) return nil;
        if (memcmp(&child,&_child,sizeof(child))) {
            if(error)*error=fail(EACCES,@"HID binding requested for a different child.");return nil;
        }
        if (!_identity || !_display || !_createSent) {
            if(error)*error=fail(EAGAIN,@"No host-created scene exists for this child yet.");return nil;
        }
        identity=_identity; display=_display;
    }
    /* Exact genuine plain-ivar getters (FrontBoardServices a24a988d). */
    if (!methodOrigin("FBSSceneIdentity",@selector(identifier),NO,0x46ffc) ||
        !methodOrigin("FBSSceneIdentity",@selector(internalWorkspaceIdentifier),NO,0x46be8) ||
        !methodOrigin("FBSDisplayConfiguration",@selector(hardwareIdentifier),NO,0x2ac28) ||
        !signature(identity,@selector(identifier),"@16@0:8") ||
        !signature(identity,@selector(internalWorkspaceIdentifier),"@16@0:8") ||
        !signature(display,@selector(hardwareIdentifier),"@16@0:8")) {
        if(error)*error=fail(EPROTO,@"Genuine identity/display getter ABI or origin differs.");return nil;
    }
    id identifier=[identity identifier], workspace=[identity internalWorkspaceIdentifier], hardware=[display hardwareIdentifier];
    if (![identifier isKindOfClass:[NSString class]] || ![workspace isKindOfClass:[NSString class]] ||
        (hardware && ![hardware isKindOfClass:[NSString class]])) {
        if(error)*error=fail(EPROTO,@"Genuine identity/display getters returned unexpected types.");return nil;
    }
    NSMutableDictionary *out=[@{@"scene_identifier":[identifier copy],
        @"internal_workspace_identifier":[workspace copy]} mutableCopy];
    if (hardware) out[@"display_hardware_identifier"]=[hardware copy];
    /* Same factory and arguments the genuine client uses (FBSWorkspaceScenesClientIdentifier
     * tokenWithIdentity: 0x7a244..0x7a278): endpoint, internalWorkspaceIdentifier, identifier. */
    Class tokens=NSClassFromString(@"FBSSceneIdentityToken"); int tokenErrno=0; NSString *token=nil;
    SEL factory=@selector(tokenWithHostEndpoint:workspace:identifier:);
    if (!endpoint) tokenErrno=EAGAIN;
    else if (!methodOrigin("FBSSceneIdentityToken",factory,YES,0x261d0) ||
             !methodOrigin("FBSSceneIdentityToken",@selector(stringRepresentation),NO,0x26890) ||
             !signature(tokens,factory,"@40@0:8@16@24@32")) tokenErrno=EPROTO;
    else @try {
        id value=[tokens tokenWithHostEndpoint:endpoint workspace:workspace identifier:identifier];
        if (![value isKindOfClass:tokens] || !signature(value,@selector(stringRepresentation),"@16@0:8")) tokenErrno=EPROTO;
        else { id text=[value stringRepresentation];
            if ([text isKindOfClass:[NSString class]] && [text length]) token=[text copy]; else tokenErrno=EPROTO; }
    } @catch(NSException *exception) { (void)exception; tokenErrno=EPROTO; }
    if (token) out[@"canonical_scene_token"]=token; else out[@"canonical_scene_token_errno"]=@(tokenErrno);
    @synchronized(self) {
        if (![self resources:error]) return nil;
        if (_identity!=identity || _display!=display || memcmp(&child,&_child,sizeof(child))) {
            if(error)*error=fail(ESTALE,@"Host identity/display changed during HID binding copy.");return nil;
        }
    }
    return [out copy];
}
- (void)dealloc {
    [self setSamplingThrottled:NO];
    [self pacingQuietRetire];
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
    if (_ownedAuthority) {
        cv_owned_scene_retire(_ownedAuthority);
        /* Quiescent: no consumer can still hold this host. A refusal leaks
         * rather than freeing a possibly referenced authority. */
        if (!cv_owned_scene_destroy_quiescent(_ownedAuthority)) free(_ownedAuthority);
        _ownedAuthority=NULL;
    }
#endif
}
- (NSDictionary *)snapshot {
    @synchronized(self) {return @{@"phase":_phase ?: @"new",@"handshake_received":@(_handshake),
        @"create_sent":@(_createSent),@"foreground_observed":@NO,@"presentation_observed":@NO,
        @"first_client_settings_diff_observed":@(_diffObserved),@"attachment_supported":@NO,@"closed":@(_closed)};}
}
- (void)invalidate {
    @synchronized(self) {
        if (_closed) return; _closed=YES; _phase=@"invalidated";
        [self setSamplingThrottled:NO];
        [self pacingQuietRetire];
        /* The app had its scene and went before it was told that it is active: a crash at launch. iOS deletes what the app
         * kept then, else one that cannot stand its own state crashes at every start. (Put down in that moment it is the same.) */
        if (_createSent && _launchDeactivation && !_launchTold) {
            const char *bundle=_ownBundle ? _ownBundle.UTF8String : getenv("LINUX_DISPLAY_APP_BUNDLE_ID");
            int e=forgetKeptScene(NSHomeDirectory().fileSystemRepresentation,bundle);
            fprintf(stderr,"frostline-scene-kept forgotten error=%d bundle=%s\n",e,bundle ?: "-");
        }
        id connection=_connection; _connection=nil;
        if (signature(connection,@selector(invalidate),"v16@0:8")) [connection invalidate];
        [self record:@{@"event":@"host-invalidated"}];
        _laterEpoch++;_laterFrameConsumer=nil;
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
        /* Retire now; the memory is destroyed only in dealloc, after every
         * synchronous consumer/gate holding this host has returned. */
        if (_ownedAuthority) cv_owned_scene_retire(_ownedAuthority);
        _ownedConsumer=nil;
#endif
        _incoming=nil;_firstFrameConsumer=nil;_clientSettings=nil;_sceneSettings=nil;_parameters=nil;_identity=nil;_display=nil;_caDisplay=nil;_uisDisplay=nil;_queue=nil;_lease=nil;_check=nil;
    }
}
@end
