#ifndef FROSTLINE_SYSTEM_SHEET_H
#define FROSTLINE_SYSTEM_SHEET_H
/* The place of iOS's own sheets above the running app (included by system_alert.m, which owns the overlay they are drawn in).
 *
 * On a simulator some screens belong to the system and not to the app: Face ID's sheet is drawn by the runtime's
 * LocalAuthenticationUIService. That program asks SpringBoard for a place ("remote alert", service
 * com.apple.springboard.remote-alert-service of the default shell), SpringBoard gives it a scene above the app, and says when it is up.
 * A phone here has no SpringBoard, so coreauthd's question ended after five seconds with "UI activation timed out" (MEASURED iOS 26.5).
 *
 * This is SpringBoard's half of that conversation and nothing else:
 *   client  -> createRemoteAlertHandleContextWithDefinition:configurationContext:   a handle (an id) for a sheet that is not up yet
 *           -> activateRemoteAlertHandleWithID:activationContext:                   its scene, made by iOS's own classes
 *           -> invalidateRemoteAlertHandleWithID:                                   the scene is destroyed
 *   service -> remoteAlertHandleWithIDDidActivate: / DidDeactivate: / didInvalidateWithError:
 * and of the sheet's workspace connection: it creates the scene, takes its layers, and ends it when the sheet asks for that.
 *
 * Who may ask is Apple's rule (SBRemoteAlertHandleServer _shouldAllowAuditToken:forDefinition:, READ 26.5): the asker's own entitlement
 * com.apple.springboard.remote-alert, never for CarPlay. On top of it the name is served only to the runtime's own sheets, the jobs of
 * run.py --system-sheet, and to the one daemon that asks for a sheet it does not draw (LINUX_DISPLAY_SHEET_ASKERS: on iOS 27 tccd, for the
 * second page of the question for the contacts); the app under test and its extensions get another endpoint, which does not have this
 * service. Such a daemon gets the alert's handle and no place of its own.
 * What the sheet decides (a face that matched or not) goes between it and coreauthd and is never seen or answered here.
 *
 * Only alerts whose definition names the program of a scene are served. The older form (a view controller of a view service, serviceName and
 * viewControllerClassName) is refused with its names in the log.
 *
 * SpringBoardUIServices is loaded with the first alert, so a phone whose app asks for none pays for one listener and no more.
 * State for `frostline look`: /frames/frostline-system-sheet.json. stderr: "frostline-system-sheet ...". */
#import "../arm-frontboard-provider/cv_client_settings_consumer.h"

#define SH_LOG(...) fprintf(stderr, "frostline-system-sheet " __VA_ARGS__)
#define SH_ENTITLEMENT @"com.apple.springboard.remote-alert"
#define SH_REASON 10   /* UIKit's fullscreenTransientOverlay: the app is inactive while a sheet of the system is above it */
#define SH_LAYERS_MAX 16
#define SH_HANDLES_MAX 16

/* the layer functions of the app's own scene host (cv_client_settings_consumer.h); absent in a build without it */
#pragma weak CVClientSettingsApplyDiff
#pragma weak CVClientSettingsCopyLayerRecords
/* display.c: a copy (+1) of the scene settings of the app in front; the process a key press goes to */
extern void *linux_display_scene_settings_copy(void) __attribute__((weak));
extern void linux_display_keyboard_focus(long pid, uint32_t context) __attribute__((weak));
extern int linux_display_job_is_sheet(long pid) __attribute__((weak));   /* launcher.c */
extern int linux_display_job_asks_for_sheets(long pid) __attribute__((weak));
extern long linux_display_job_open_view_service(const char *bundle_id, int wait_ms) __attribute__((weak));
static void sa_overlay_show(void), sa_scene_deactivation_for(int reason, int on);   /* system_alert.m */
static CALayer *sa_sheet_root;

/* FrontBoard's settings answer to a scene extension's properties by signature only (they have no method for them) */
static BOOL sh_can(id o, SEL q) { return o && ([o respondsToSelector:q] || [o methodSignatureForSelector:q]); }
static id sh_send0(id o, NSString *s) { SEL q = NSSelectorFromString(s); return sh_can(o, q) ? ((id (*)(id, SEL))objc_msgSend)(o, q) : nil; }
static BOOL sh_flag(id o, NSString *s) { SEL q = NSSelectorFromString(s); return sh_can(o, q) && ((BOOL (*)(id, SEL))objc_msgSend)(o, q); }
static BOOL sh_set(id o, NSString *s, id v) {
    SEL q = NSSelectorFromString(s);
    if (!sh_can(o, q)) { SH_LOG("no-setter %s of %s\n", s.UTF8String, object_getClassName(o)); return NO; }
    ((void (*)(id, SEL, id))objc_msgSend)(o, q, v); return YES;
}
static long sh_pid(id connection) {
    id process = sh_send0(connection, @"remoteProcess"); SEL q = NSSelectorFromString(@"pid");
    return [process respondsToSelector:q] ? (long)((int (*)(id, SEL))objc_msgSend)(process, q) : 0;
}

/* SpringBoard's kind of scene for an alert, SBSUIRemoteAlertSceneSpecification (SpringBoardUIServices): an app's scene plus one extension,
 * which carries the asker's contexts to the sheet and "I want to leave" back. The extension is used as it is. The specification itself is
 * a subclass of UIKit's, and in this process that is the UIKitCore of the library cache, which is not the one loaded here (UIKitCore comes
 * from the runtime's own path), so a first message to it ends the process: "no class for metaclass" (MEASURED iOS 26.5). So the same
 * specification is made on the UIKitCore that is here. The sheet is told the name alone, which is SpringBoard's (-class). */
static Class sh_extension;
static id sh_specification(void) {
    static Class made; static dispatch_once_t once;
    dispatch_once(&once, ^{
        if (!dlopen("/System/Library/PrivateFrameworks/SpringBoardUIServices.framework/SpringBoardUIServices", RTLD_NOW)) SH_LOG("%s\n", dlerror());
        Class named = objc_getClass("SBSUIRemoteAlertSceneSpecification"), extension = objc_getClass("SBSUIRemoteAlertSceneExtension"),
              base = objc_getClass("UIApplicationSceneSpecification");
        if (!named || !extension || !base || !(made = objc_allocateClassPair(base, "FrostlineRemoteAlertSceneSpecification", 0))) return;
        class_addMethod(made, @selector(class), imp_implementationWithBlock(^Class(id me) { (void)me; return named; }), "#@:");
        class_addMethod(made, NSSelectorFromString(@"defaultExtensions"), imp_implementationWithBlock(^id(id me) { (void)me; return @[extension]; }), "@@:");
        sh_extension = extension; objc_registerClassPair(made); });
    return sh_send0((id)made, @"specification");
}

@class FrostlineSheetHost;
/* one alert, from its handle to its end */
@interface FrostlineSheet : NSObject
@property (nonatomic, copy) NSString *handle, *bundle, *configuration;
@property (nonatomic, strong) id client, configurationContext, activationContext;   /* client: the asker's connection */
@property (nonatomic) long pid;              /* the program that draws it */
@property (nonatomic, strong) id identity, settings, clientSettings;                /* its scene, once made */
@property (nonatomic) BOOL wanted, created, active, gone;
@property (nonatomic) uint32_t baseContext;
@property (nonatomic) CFTimeInterval since;   /* when it came up */
@property (nonatomic, strong) CALayer *layer;
@end
@implementation FrostlineSheet
@end

/* the workspace connection of one sheet program (the side SpringBoard's FrontBoard has) */
@interface FrostlineSheetWorkspace : NSObject
@property (nonatomic, strong) id connection;
@property (nonatomic) long pid;
@property (nonatomic) BOOL ready;
@property (nonatomic, weak) FrostlineSheetHost *host;
@end

@interface FrostlineSheetHost : NSObject
@property (nonatomic, strong) id queue;   /* one serial BSServiceDispatchQueue for both kinds of connections */
@property (nonatomic, strong) NSMutableArray<FrostlineSheet *> *sheets;
@property (nonatomic, strong) NSMutableDictionary<NSNumber *, FrostlineSheetWorkspace *> *workspaces;
- (void)workspaceReady:(FrostlineSheetWorkspace *)w;
- (void)workspaceGone:(FrostlineSheetWorkspace *)w;
- (void)workspace:(FrostlineSheetWorkspace *)w scene:(id)identity diff:(id)diff transition:(id)transition;
- (void)workspace:(FrostlineSheetWorkspace *)w sceneEnded:(id)identity;
@end

static FrostlineSheetHost *sh_host;
static _Atomic long sh_up_pid; static _Atomic uint32_t sh_up_context;

/* display.c vs_hid_route: a sheet is above the app and modal, as SpringBoard's is: a touch belongs to it, wherever it lands */
__attribute__((visibility("default"))) int cv_system_sheet_target(long *pid, uint32_t *context) {
    long p = atomic_load(&sh_up_pid); uint32_t c = atomic_load(&sh_up_context);
    if (p <= 0 || !c) return 0;
    *pid = p; *context = c; return 1;
}

/* host_scene.m, device face-id: how long this program's sheet has been up, in milliseconds; -1 when the one that is up is not its */
__attribute__((visibility("default"))) long cv_system_sheet_up_ms(const char *bundle) {
    FrostlineSheetHost *h = sh_host; long p = atomic_load(&sh_up_pid); if (!h || p <= 0 || !bundle) return -1;
    @synchronized(h) { for (FrostlineSheet *s in h.sheets) if (s.active && s.pid == p && !strcmp(s.bundle.UTF8String ?: "", bundle))
        return (long)((CACurrentMediaTime() - s.since) * 1000); }
    return -1;
}

/* sheet record (begin): plain C, compiled on the host by canon/stack/runner/tests/test_system_sheets.py. The app can put any name into the
 * frames folder, so the file is made new and no link is followed, as host_scene.m's CVWriteFramesStatus does it */
static int sh_write(const char *tmp, const char *path, const void *bytes, size_t n) {
    unlink(tmp);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0) return errno;
    ssize_t w = write(fd, bytes, n); close(fd);
    if (w == (ssize_t)n && !rename(tmp, path)) return 0;
    unlink(tmp); return EIO;
}
/* sheet record (end) */
static void sh_state(FrostlineSheet *s) {
    NSDictionary *d = s ? @{@"up": @YES, @"service": s.bundle ?: @"", @"configuration": s.configuration ?: @"", @"pid": @(s.pid),
                            @"touch": fl_screen_is_pad() ? @YES : @NO} : @{@"up": @NO};
    NSData *j = [NSJSONSerialization dataWithJSONObject:d options:NSJSONWritingSortedKeys error:nil];
    int e = sh_write("/frames/.frostline-system-sheet.tmp", "/frames/frostline-system-sheet.json", j.bytes, j.length);
    if (e) SH_LOG("record not written errno=%d\n", e);
}

@implementation FrostlineSheetWorkspace
- (void)handshakeWithRemnants:(id)remnants {
    (void)remnants; self.ready = YES; SH_LOG("workspace-ready pid=%ld\n", self.pid); [self.host workspaceReady:self];
}
- (void)workspaceID:(id)w sendActions:(id)a completion:(void (^)(NSError *))done { (void)w; (void)a; if (done) done(nil); }
- (void)createSceneWithOptions:(id)options completion:(void (^)(NSError *))done {
    (void)options; if (done) done([NSError errorWithDomain:NSPOSIXErrorDomain code:ENOTSUP userInfo:nil]);
}
- (void)requestSceneWithOptions:(id)options completion:(void (^)(id, NSError *))done {
    (void)options; if (done) done(nil, [NSError errorWithDomain:NSPOSIXErrorDomain code:ENOTSUP userInfo:nil]);
}
- (void)sceneID:(id)i didUpdateClientSettingsWithDiff:(id)d transitionContext:(id)t completion:(void (^)(NSError *))done {
    [self.host workspace:self scene:i diff:d transition:t]; if (done) done(nil);
}
- (void)sceneID:(id)i didReceiveActions:(id)a forExtension:(id)e { (void)i; (void)a; (void)e; }
- (void)sceneID:(id)i handleInvocation:(id)v completion:(void (^)(id, NSError *))done {
    (void)i; (void)v; if (done) done(nil, [NSError errorWithDomain:NSPOSIXErrorDomain code:ENOTSUP userInfo:nil]);
}
- (void)sceneID:(id)i sendMessage:(id)m withResponse:(void (^)(id, NSError *))done {
    (void)i; (void)m; if (done) done(nil, [NSError errorWithDomain:NSPOSIXErrorDomain code:ENOTSUP userInfo:nil]);
}
- (void)sceneID:(id)i invalidateWithContext:(id)c clientError:(id)e {
    (void)c; SH_LOG("scene-invalidated-by-client pid=%ld error=%s\n", self.pid, [e localizedDescription].UTF8String ?: "none");
    [self.host workspace:self sceneEnded:i];
}
@end

@implementation FrostlineSheetHost
- (instancetype)init {
    if ((self = [super init])) { _sheets = [NSMutableArray array]; _workspaces = [NSMutableDictionary dictionary]; }
    return self;
}
- (FrostlineSheet *)sheetOf:(NSString *)handle {
    for (FrostlineSheet *s in self.sheets) if ([s.handle isEqual:handle]) return s;
    return nil;
}

/* --- the asker's side: SBSRemoteAlertHandleServiceServerInterface --- */
- (id)contextOf:(FrostlineSheet *)s {
    id c = [NSClassFromString(@"SBSRemoteAlertHandleContext") alloc];
    c = ((id (*)(id, SEL, id))objc_msgSend)(c, NSSelectorFromString(@"initWithHandleID:"), s.handle);
    ((void (*)(id, SEL, BOOL))objc_msgSend)(c, NSSelectorFromString(@"setActive:"), s.active);
    return c;
}
- (id)asker {
    id c = ((id (*)(id, SEL))objc_msgSend)(NSClassFromString(@"BSServiceConnection"), NSSelectorFromString(@"currentContext"));
    id token = sh_send0(sh_send0(c, @"remoteProcess"), @"auditToken"); SEL has = NSSelectorFromString(@"hasEntitlement:");
    BOOL ok = [token respondsToSelector:has] && ((BOOL (*)(id, SEL, id))objc_msgSend)(token, has, SH_ENTITLEMENT);
    if (!ok) SH_LOG("refused: pid %ld has not the entitlement %s\n", sh_pid(c), SH_ENTITLEMENT.UTF8String);
    return ok ? c : nil;
}
/* the definition's program: its bundle id, or the label of its launchd job, whichever the process identity carries */
static NSString *sh_program(id definition) {
    id p = sh_send0(definition, @"sceneProvidingProcess");
    for (NSString *k in @[@"embeddedApplicationIdentifier", @"angelJobLabel", @"daemonJobLabel", @"consistentLaunchdJobLabel"]) {
        id v = sh_send0(p, k); if ([v isKindOfClass:[NSString class]] && [v length]) return v; }
    return nil;
}
- (FrostlineSheet *)makeFor:(id)definition configuration:(id)context asker:(id)asker {
    NSString *program = sh_program(definition), *name = sh_send0(definition, @"configurationIdentifier");
    if (![name isKindOfClass:[NSString class]]) name = nil;   /* tccd names the program alone: UIKit takes the scene its Info.plist has for alerts */
    if (!program.length) {
        SH_LOG("refused: no scene in the definition (service %s, view controller %s)\n",
               [sh_send0(definition, @"serviceName") description].UTF8String ?: "none",
               [sh_send0(definition, @"viewControllerClassName") description].UTF8String ?: "none");
        return nil; }
    if (sh_flag(definition, @"isForCarPlay") || self.sheets.count >= SH_HANDLES_MAX) { SH_LOG("refused: CarPlay, or too many alerts\n"); return nil; }
    FrostlineSheet *s = [FrostlineSheet new];
    s.handle = [NSUUID UUID].UUIDString; s.bundle = program; s.configuration = name; s.configurationContext = context; s.client = asker;
    [self.sheets addObject:s];
    SH_LOG("handle %s program=%s scene=%s asker=%ld\n", s.handle.UTF8String, program.UTF8String, name.UTF8String ?: "its own", sh_pid(asker));
    return s;
}
- (id)createRemoteAlertHandleContextWithDefinition:(id)definition configurationContext:(id)context {
    @synchronized(self) {
        id asker = [self asker]; FrostlineSheet *s = asker ? [self makeFor:definition configuration:context asker:asker] : nil;
        return s ? [self contextOf:s] : nil;
    }
}
- (id)remoteAlertHandleContextsForDefinition:(id)definition allowsCreationValue:(id)allowed configurationContext:(id)context {
    @synchronized(self) {
        id asker = [self asker]; if (!asker) return @[];
        NSMutableArray *out = [NSMutableArray array]; NSString *program = sh_program(definition), *name = sh_send0(definition, @"configurationIdentifier");
        for (FrostlineSheet *s in self.sheets) if ([s.bundle isEqual:program] && (s.configuration == name || [s.configuration isEqual:name])) [out addObject:[self contextOf:s]];
        if (!out.count && [allowed respondsToSelector:@selector(boolValue)] && [allowed boolValue]) {
            FrostlineSheet *s = [self makeFor:definition configuration:context asker:asker]; if (s) [out addObject:[self contextOf:s]]; }
        return out;
    }
}
- (void)activateRemoteAlertHandleWithID:(NSString *)handle activationContext:(id)context {
    long asker; FrostlineSheet *s;
    @synchronized(self) {
        s = [self sheetOf:handle]; if (!s || s.gone) { SH_LOG("activate: no such handle\n"); return; }
        s.activationContext = context; s.wanted = YES; asker = sh_pid(s.client);
        /* the sheet's own program asks for itself (Face ID); else the program the definition names is started */
        if (linux_display_job_is_sheet && linux_display_job_is_sheet(asker)) s.pid = asker;
    }
    if (!s.pid && linux_display_job_open_view_service) {
        long p = linux_display_job_open_view_service(s.bundle.UTF8String, 5000);
        SH_LOG("start %s pid=%ld\n", s.bundle.UTF8String, p);
        if (p <= 0) { [self end:s why:@"its program did not start" tell:YES]; return; }
        s.pid = p; }
    @synchronized(self) { [self presentWhenReady:s]; }
}
- (void)invalidateRemoteAlertHandleWithID:(NSString *)handle {
    FrostlineSheet *s; @synchronized(self) { s = [self sheetOf:handle]; }
    if (s) [self end:s why:@"the asker ended it" tell:NO];
}

/* --- the scene --- */
/* what the app's own scene was granted (safe area, status bar, corners, light or dark, orientation) is what the sheet's gets */
static void sh_grant(id to, id from) {
    for (NSString *k in @[@"displayConfiguration", @"frame", @"safeAreaInsetsPortrait", @"safeAreaInsetsLandscapeLeft", @"safeAreaInsetsLandscapeRight",
                          @"homeAffordanceOverlayAllowance", @"statusBarHeight", @"cornerRadiusConfiguration", @"userInterfaceStyle",
                          @"interfaceOrientation", @"interfaceOrientationMode"]) {
        SEL get = NSSelectorFromString(k), set = NSSelectorFromString([NSString stringWithFormat:@"set%@%@:", [k substringToIndex:1].uppercaseString, [k substringFromIndex:1]]);
        NSMethodSignature *g = [from methodSignatureForSelector:get], *t = [to methodSignatureForSelector:set]; char value[64];
        if (!g || !t || t.numberOfArguments != 3 || strcmp(g.methodReturnType, [t getArgumentTypeAtIndex:2]) || g.methodReturnLength > sizeof value) {
            SH_LOG("setting %s not taken\n", k.UTF8String); continue; }
        NSInvocation *a = [NSInvocation invocationWithMethodSignature:g], *b = [NSInvocation invocationWithMethodSignature:t];
        a.selector = get; b.selector = set; [a invokeWithTarget:from]; [a getReturnValue:value]; [b setArgument:value atIndex:2]; [b invokeWithTarget:to];
    }
}
- (void)presentWhenReady:(FrostlineSheet *)s {
    FrostlineSheetWorkspace *w = self.workspaces[@(s.pid)];
    if (!s.wanted || s.gone || s.created || !w.ready) { SH_LOG("waiting for pid=%ld ready=%d\n", s.pid, w.ready); return; }
    @try {
        Class identities = NSClassFromString(@"FBSSceneIdentity");
        id specification = sh_specification();
        id parameters = specification ? ((id (*)(id, SEL, id))objc_msgSend)((id)NSClassFromString(@"FBSMutableSceneParameters"),
                                                                          NSSelectorFromString(@"parametersForSpecification:"), specification) : nil;
        id granted = linux_display_scene_settings_copy ? (__bridge_transfer id)linux_display_scene_settings_copy() : nil;
        id settings = [sh_send0(parameters, @"settings") mutableCopy], client = [sh_send0(parameters, @"clientSettings") mutableCopy];
        if (!settings || !client || !granted) {
            SH_LOG("no scene: specification=%d parameters=%d settings=%d client=%d app=%d\n", specification != nil, parameters != nil,
                   settings != nil, client != nil, granted != nil);
            [self end:s why:@"no scene could be made" tell:YES]; return; }
        /* the sheet's end makes the extension's part of the scene for each name in this list, which SpringBoard's FBScene writes */
        SEL add = NSSelectorFromString(@"_addSceneExtension:");
        if ([settings respondsToSelector:add]) ((void (*)(id, SEL, Class))objc_msgSend)(settings, add, sh_extension);
        sh_grant(settings, granted);
        /* on a phone iOS's own sheet is upright whatever the app below does (LACUserInterfaceSupportedOrientations, READ 26.5) */
        SEL facing = NSSelectorFromString(@"setInterfaceOrientation:");
        if (!fl_screen_is_pad() && sh_can(settings, facing)) ((void (*)(id, SEL, long))objc_msgSend)(settings, facing, 1);
        ((void (*)(id, SEL, BOOL))objc_msgSend)(settings, NSSelectorFromString(@"setForeground:"), YES);
        ((void (*)(id, SEL, BOOL))objc_msgSend)(settings, NSSelectorFromString(@"setOccluded:"), NO);
        if (s.configuration) sh_set(settings, @"setConfigurationIdentifier:", s.configuration);
        if (s.configurationContext) sh_set(client, @"setInitialRemoteAlertConfigurationContext:", s.configurationContext);
        if (s.activationContext) sh_set(client, @"setInitialRemoteAlertActivationContext:", s.activationContext);
        sh_set(parameters, @"setSettings:", settings); sh_set(parameters, @"setClientSettings:", client);
        s.identity = ((id (*)(id, SEL, id, id))objc_msgSend)((id)identities, NSSelectorFromString(@"identityForIdentifier:workspaceIdentifier:"),
                        [NSString stringWithFormat:@"%@:%@", s.bundle, s.handle], @"FBSceneManager");
        s.settings = [settings copy]; s.clientSettings = [client copy]; s.created = YES;
        id remote = sh_send0(w.connection, @"remoteTarget"); SEL create = NSSelectorFromString(@"createSceneWithIdentity:parameters:transitionContext:completion:");
        if (!s.identity || ![remote respondsToSelector:create]) { [self end:s why:@"its program takes no scene" tell:YES]; return; }
        NSString *handle = s.handle;
        ((void (*)(id, SEL, id, id, id, id))objc_msgSend)(remote, create, s.identity, [parameters copy], nil, ^(NSError *e) {
            SH_LOG("scene-created handle=%s error=%s\n", handle.UTF8String, e.localizedDescription.UTF8String ?: "none"); });
        SH_LOG("scene-sent handle=%s pid=%ld settings=%s\n", s.handle.UTF8String, s.pid, object_getClassName(settings));
    } @catch (NSException *e) {
        SH_LOG("exception %s: %s\n", e.name.UTF8String, e.reason.UTF8String); [self end:s why:@"no scene could be made" tell:YES]; }
}
/* its windows, in level order, above the app and below the system's own alerts */
- (void)show:(FrostlineSheet *)s records:(const CVSceneLayerRecord *)r count:(NSUInteger)n {
    NSMutableArray *layers = [NSMutableArray array]; uint32_t base = 0; double low = 0;
    NSArray *order = [({ NSMutableArray *a = [NSMutableArray array]; for (NSUInteger i = 0; i < n; i++) [a addObject:@(i)]; a; })
        sortedArrayWithOptions:NSSortStable usingComparator:^NSComparisonResult(NSNumber *a, NSNumber *b) {
            double x = r[a.unsignedIntegerValue].level, y = r[b.unsignedIntegerValue].level; return x < y ? NSOrderedAscending : x > y ? NSOrderedDescending : NSOrderedSame; }];
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    CGRect screen = CGRectMake(0, 0, FL_SCREEN_PT_W, FL_SCREEN_PT_H);
    if (!s.layer) { s.layer = [CALayer layer]; [sa_sheet_root addSublayer:s.layer]; }
    s.layer.frame = screen;   /* on a turned phone too: UIKit turns its windows inside their context, as the app's are */
    for (NSNumber *i in order) {
        CVSceneLayerRecord c = r[i.unsignedIntegerValue]; if (!c.context_id) continue;
        CALayer *host = nil;
        for (CALayer *old in s.layer.sublayers) if ([[old valueForKey:@"contextId"] unsignedIntValue] == c.context_id) host = old;
        if (!host) { host = [[NSClassFromString(@"CALayerHost") alloc] init]; [host setValue:@(c.context_id) forKey:@"contextId"];
            for (NSString *k in @[@"setInheritsTiming:", @"setInheritsSecurity:", @"setResizesHostedContext:"])
                if ([host respondsToSelector:NSSelectorFromString(k)]) ((void (*)(id, SEL, BOOL))objc_msgSend)(host, NSSelectorFromString(k), NO); }
        host.frame = s.layer.bounds; [layers addObject:host];
        if (!base || c.level < low) { base = c.context_id; low = c.level; }
    }
    s.layer.sublayers = layers;
    [CATransaction commit];
    BOOL first = !s.active && layers.count;
    s.baseContext = base;
    if (layers.count) { atomic_store(&sh_up_pid, s.pid); atomic_store(&sh_up_context, base);
        if (linux_display_keyboard_focus) linux_display_keyboard_focus(s.pid, base); }
    sa_overlay_show();
    if (!first) return;
    s.active = YES; s.since = CACurrentMediaTime(); sh_state(s); sa_scene_deactivation_for(SH_REASON, 1);
    SH_LOG("up handle=%s pid=%ld layers=%lu context=%u\n", s.handle.UTF8String, s.pid, (unsigned long)layers.count, base);
    [self tell:s selector:@"remoteAlertHandleWithIDDidActivate:" error:nil two:NO];
}
- (void)tell:(FrostlineSheet *)s selector:(NSString *)name error:(NSError *)e two:(BOOL)two {
    id remote = sh_send0(s.client, @"remoteTarget"); SEL q = NSSelectorFromString(name);
    if (![remote respondsToSelector:q]) { SH_LOG("the asker takes no %s\n", name.UTF8String); return; }
    if (two) ((void (*)(id, SEL, id, id))objc_msgSend)(remote, q, s.handle, e); else ((void (*)(id, SEL, id))objc_msgSend)(remote, q, s.handle);
}
/* the end of an alert, whoever wanted it: picture, focus and the app's own state first, then the scene, then the asker */
- (void)end:(FrostlineSheet *)s why:(NSString *)why tell:(BOOL)tell {
    id remote = nil, identity = nil; BOOL was;
    @synchronized(self) {
        if (s.gone) return;
        s.gone = YES; was = s.active; s.active = NO; [self.sheets removeObject:s];
        if (s.created) { remote = sh_send0(self.workspaces[@(s.pid)].connection, @"remoteTarget"); identity = s.identity; }
        [CATransaction begin]; [CATransaction setDisableActions:YES]; [s.layer removeFromSuperlayer]; [CATransaction commit];
        FrostlineSheet *next = nil; for (FrostlineSheet *o in self.sheets) if (o.active) next = o;
        atomic_store(&sh_up_pid, next ? next.pid : 0); atomic_store(&sh_up_context, next ? next.baseContext : 0);
        if (linux_display_keyboard_focus) linux_display_keyboard_focus(next ? next.pid : 0, next ? next.baseContext : 0);
        if (was) { sh_state(next); if (!next) sa_scene_deactivation_for(SH_REASON, 0); }
        sa_overlay_show();
    }
    SH_LOG("end handle=%s why=%s\n", s.handle.UTF8String, why.UTF8String);
    SEL destroy = NSSelectorFromString(@"sceneID:destroyWithTransitionContext:completion:");
    if (identity && [remote respondsToSelector:destroy])
        ((void (*)(id, SEL, id, id, id))objc_msgSend)(remote, destroy, identity, nil, ^(NSError *e) { (void)e; });
    if (was) [self tell:s selector:@"remoteAlertHandleWithIDDidDeactivate:" error:nil two:NO];
    if (tell) [self tell:s selector:@"remoteAlertHandleWithID:didInvalidateWithError:" error:nil two:YES];
}

/* --- the workspace connections --- */
- (void)workspaceReady:(FrostlineSheetWorkspace *)w {
    @synchronized(self) { for (FrostlineSheet *s in [self.sheets copy]) if (s.pid == w.pid) [self presentWhenReady:s]; }
}
- (void)workspaceGone:(FrostlineSheetWorkspace *)w {
    NSArray *mine; @synchronized(self) {
        if (self.workspaces[@(w.pid)] == w) [self.workspaces removeObjectForKey:@(w.pid)];
        mine = [self.sheets filteredArrayUsingPredicate:[NSPredicate predicateWithBlock:^BOOL(FrostlineSheet *s, id b) { (void)b; return s.pid == w.pid; }]]; }
    for (FrostlineSheet *s in mine) [self end:s why:@"its program is gone" tell:YES];
}
- (FrostlineSheet *)sheetIn:(FrostlineSheetWorkspace *)w scene:(id)identity {
    for (FrostlineSheet *s in self.sheets) if (s.pid == w.pid && [s.identity isEqual:identity]) return s;
    return nil;
}
- (void)workspace:(FrostlineSheetWorkspace *)w scene:(id)identity diff:(id)diff transition:(id)transition {
    FrostlineSheet *s; BOOL leave, end;
    @synchronized(self) {
        s = [self sheetIn:w scene:identity]; if (!s) return;
        leave = sh_flag(transition, @"wantsDeactivation"); end = sh_flag(transition, @"wantsInvalidation");
        if (diff && CVClientSettingsApplyDiff && CVClientSettingsCopyLayerRecords) {
            NSError *e = nil; id next = s.clientSettings; CVSceneLayerRecord r[SH_LAYERS_MAX]; NSUInteger n = 0;
            if (!CVClientSettingsApplyDiff(diff, &next, &e)) SH_LOG("diff not applied: %s\n", e.localizedDescription.UTF8String ?: "?");
            else { s.clientSettings = next;
                if (!CVClientSettingsCopyLayerRecords(next, r, SH_LAYERS_MAX, &n, &e)) SH_LOG("layers not read: %s\n", e.localizedDescription.UTF8String ?: "?");
                else if (!leave && !end) [self show:s records:r count:n]; }
        }
    }
    if (leave || end) [self end:s why:end ? @"the sheet ended itself" : @"the sheet left" tell:YES];
}
- (void)workspace:(FrostlineSheetWorkspace *)w sceneEnded:(id)identity {
    FrostlineSheet *s; @synchronized(self) { s = [self sheetIn:w scene:identity]; }
    if (s) [self end:s why:@"the sheet closed its scene" tell:YES];
}
@end

/* display.c linux_display_host_home: the app went behind the home screen or the lock. A sheet does not stay without it: iOS tells the app
 * that the system took its question back (LAError.systemCancel, -4), and no face is shown to an app that nobody sees */
__attribute__((visibility("default"))) void cv_system_sheet_leave(void) {
    FrostlineSheetHost *h = sh_host; if (!h) return;
    NSArray *all; @synchronized(h) { all = [h.sheets copy]; }
    for (FrostlineSheet *s in all) [h end:s why:@"the app left the screen" tell:YES];
}
/* one accepted connection: Apple's own interface for it, our object behind it */
static int sh_configure(id connection, NSString *specification, id target, void (^gone)(void)) {
    id interface = [sh_send0((id)NSClassFromString(specification), @"interface") mutableCopy];
    /* the domain opens its sessions itself (ManualSession), so the client speaks after the handshake, as listener.m states it for the others */
    SEL first = NSSelectorFromString(@"setClientMessagingExpectation:");
    if ([interface respondsToSelector:first]) ((void (*)(id, SEL, NSInteger))objc_msgSend)(interface, first, 1); else interface = nil;
    if (!interface || ![connection respondsToSelector:NSSelectorFromString(@"configureConnection:")]) return EPROTO;
    __block BOOL done = NO;
    void (^configure)(id) = ^(id c) {
        done = sh_set(c, @"setInterface:", interface) && sh_set(c, @"setInterfaceTarget:", target) && sh_set(c, @"setQueue:", sh_host.queue) &&
               sh_set(c, @"setInvalidationHandler:", ^(id x) { (void)x; gone(); }) && sh_set(c, @"setInterruptionHandler:", ^(id x) { (void)x; gone(); });
    };
    ((void (*)(id, SEL, id))objc_msgSend)(connection, NSSelectorFromString(@"configureConnection:"), configure);
    return done ? 0 : EPROTO;
}
static BOOL sh_start(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        id q = ((id (*)(id, SEL, id))objc_msgSend)((id)NSClassFromString(@"BSServiceDispatchQueue"), NSSelectorFromString(@"queueWithName:"), @"linux-system-sheet");
        dlopen("/System/Library/PrivateFrameworks/SpringBoardServices.framework/SpringBoardServices", RTLD_NOW);
        if (!q) return;
        FrostlineSheetHost *h = [FrostlineSheetHost new]; h.queue = q; sh_host = h; });
    return sh_host != nil;
}
/* listener.m hands over the two kinds of connections it accepted for a running sheet program, and the first kind for a daemon that asks for
 * one; 0: configured, the caller activates it */
__attribute__((visibility("default"))) int cv_system_sheet_accept(void *opaque, long pid, int workspace) {
    BOOL asks = !workspace && linux_display_job_asks_for_sheets && linux_display_job_asks_for_sheets(pid);
    if (!asks && (!linux_display_job_is_sheet || !linux_display_job_is_sheet(pid))) return ENOTSUP;
    if (!sh_start()) return EPROTO;
    id connection = (__bridge id)opaque; FrostlineSheetHost *h = sh_host; int e;
    if (workspace) {
        FrostlineSheetWorkspace *w = [FrostlineSheetWorkspace new]; w.connection = connection; w.pid = pid; w.host = h;
        __weak FrostlineSheetWorkspace *weak = w;
        e = sh_configure(connection, @"FBSWorkspaceServiceSpecification", w, ^{ if (weak) [h workspaceGone:weak]; });
        if (!e) @synchronized(h) { h.workspaces[@(pid)] = w; }
    } else {
        __weak id weak = connection;
        e = sh_configure(connection, @"SBSRemoteAlertHandleServiceSpecification", h, ^{
            id c = weak; NSArray *mine; if (!c) return;
            @synchronized(h) { mine = [h.sheets filteredArrayUsingPredicate:[NSPredicate predicateWithBlock:^BOOL(FrostlineSheet *s, id b) { (void)b; return s.client == c; }]]; }
            for (FrostlineSheet *s in mine) [h end:s why:@"its asker is gone" tell:NO]; });
    }
    SH_LOG("connection pid=%ld kind=%s result=%d\n", pid, workspace ? "workspace" : "remote-alert", e);
    return e;
}
#endif
