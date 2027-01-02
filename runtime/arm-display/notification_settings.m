/* lab 2 C51: SpringBoard's notification settings service (com.apple.usernotifications.usernotificationsettingsservice) hosted
 * by DisplayHost.
 *
 * On a simulator usernotificationsd keeps notification requests and asks the user for authorization itself (CFUserNotification,
 * drawn here by system_alert.m, C47), but the per-app notification settings ("notification sources": authorization status,
 * alert style, sounds, badges...) live in SpringBoard, behind this NSXPC service (UNUserNotificationSettingsServerProtocol).
 * Without it usernotificationsd logs "Getting all notification sources (sync) failed ... 4099" and every
 * requestAuthorization answers granted=false without a prompt (MEASURED lab 2 t13 nt13b).
 *
 * SpringBoard's own server is in the runtime's UserNotificationsServer.framework (MEASURED, 23F77):
 *   UNSUserNotificationServerSettingsConnectionListener  NSXPC listener delegate: builds the genuine interfaces and turns each
 *                                                       request into a UNSNotificationSettingsService call
 *   UNSNotificationSettingsService                     maps sources/settings/authorization to BulletinBoard section infos
 *                                                       (BBSectionInfo, -uns_notificationSource) through a settings gateway
 *   UNSSettingsGateway                                 SpringBoard's BBServer client (BBSettingsGateway + BBObserver)
 * The first two are used here unchanged. BBServer does not run under Frostline, so the gateway is replaced by
 * FrostlineSectionGateway below, which answers the same calls from a store of BBSectionInfo:
 *   - a section for every installed user application, made the way SpringBoard's default data provider makes it
 *     (-[UNSDefaultDataProvider defaultSectionInfo] for the app's UNCNotificationSourceDescription), authorization not
 *     determined until the user answers;
 *   - changes (authorization, settings) are kept and persisted in the device home (Library/BulletinBoard/
 *     FrostlineSectionInfo.plist, NSKeyedArchiver of BBSectionInfo) so a relaunch keeps the user's answer, and observers
 *     get settingsGateway:didUpdateSectionInfoForSectionIDs: (an NSSet of section IDs, as UNSSettingsGateway sends it).
 * Frameworks are loaded on the first connection only (no cost for apps that never use notifications).
 * stderr: "frostline-notification-settings ...". */
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#import <CoreFoundation/CoreFoundation.h>
#include <xpc/xpc.h>
#include <mach/mach.h>
#include <dlfcn.h>
#include <stdio.h>

#include "springboard_services_server.h"   /* Settings > Apps: com.apple.springboard.backgroundappservices */

#define NSET_LOG(...) fprintf(stderr, "frostline-notification-settings " __VA_ARGS__)

static id ns_send0(id o, const char *s) { return o && [o respondsToSelector:sel_registerName(s)] ? ((id (*)(id, SEL))objc_msgSend)(o, sel_registerName(s)) : nil; }
static id ns_send1(id o, const char *s, id a) { return o && [o respondsToSelector:sel_registerName(s)] ? ((id (*)(id, SEL, id))objc_msgSend)(o, sel_registerName(s), a) : nil; }

@interface FrostlineSectionGateway : NSObject
- (id)sectionForID:(NSString *)sectionID create:(BOOL)create;
- (void)setSectionInfo:(id)info forSectionID:(NSString *)sectionID;
- (void)reloadFromStore;   /* lab 3 v194 */
- (id)defaultSectionForID:(NSString *)sectionID;
@end

@implementation FrostlineSectionGateway {
    NSMutableDictionary<NSString *, id> *_sections;     /* sectionID -> BBSectionInfo */
    NSMutableDictionary<NSString *, NSNumber *> *_globals;
    NSMutableArray *_observers;
    NSString *_path;
    BOOL _enumerated;
    dispatch_queue_t _notify;
}

- (instancetype)init {
    if (!(self = [super init])) return nil;
    _sections = [NSMutableDictionary dictionary]; _globals = [NSMutableDictionary dictionary]; _observers = [NSMutableArray array];
    _notify = dispatch_queue_create("com.frostline.notification-settings.notify", DISPATCH_QUEUE_SERIAL);
    _path = [NSHomeDirectory() stringByAppendingPathComponent:@"Library/BulletinBoard/FrostlineSectionInfo.plist"];
    NSData *d = [NSData dataWithContentsOfFile:_path];
    if (d) {
        NSError *e = nil;
        NSSet *classes = [NSSet setWithObjects:NSDictionary.class, NSString.class, NSNumber.class, objc_getClass("BBSectionInfo"), nil];
        NSDictionary *saved = [NSKeyedUnarchiver unarchivedObjectOfClasses:classes fromData:d error:&e];
        if ([saved isKindOfClass:NSDictionary.class]) {
            [_sections addEntriesFromDictionary:saved[@"sections"] ?: @{}];
            [_globals addEntriesFromDictionary:saved[@"globals"] ?: @{}];
        }
        NSET_LOG("restore path=%s sections=%lu error=%s\n", _path.UTF8String, (unsigned long)_sections.count, e ? e.description.UTF8String : "-");
    }
    return self;
}

/* lab 3 v194 (Wave 2C r2): a warm-pool standby generation made this gateway before the claim restored the app's saved home;
 * the bind reads the store again, so the app's recorded answers (authorization) are the ones in effect, as in a plain launch. */
- (void)reloadFromStore {
    NSData *d = [NSData dataWithContentsOfFile:_path];
    NSDictionary *saved = nil; NSError *e = nil;
    if (d) {
        NSSet *classes = [NSSet setWithObjects:NSDictionary.class, NSString.class, NSNumber.class, objc_getClass("BBSectionInfo"), nil];
        saved = [NSKeyedUnarchiver unarchivedObjectOfClasses:classes fromData:d error:&e];
    }
    @synchronized (self) {
        [_sections removeAllObjects]; [_globals removeAllObjects]; _enumerated = NO;
        if ([saved isKindOfClass:NSDictionary.class]) {
            [_sections addEntriesFromDictionary:saved[@"sections"] ?: @{}];
            [_globals addEntriesFromDictionary:saved[@"globals"] ?: @{}];
        }
        NSET_LOG("reload path=%s sections=%lu error=%s\n", _path.UTF8String, (unsigned long)_sections.count,
                 e ? e.description.UTF8String : "-");
    }
}

- (void)persist {
    NSError *e = nil;
    NSData *d = [NSKeyedArchiver archivedDataWithRootObject:@{@"sections": [_sections copy], @"globals": [_globals copy]} requiringSecureCoding:NO error:&e];
    [[NSFileManager defaultManager] createDirectoryAtPath:_path.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
    if (!d || ![d writeToFile:_path atomically:YES]) NSET_LOG("persist-failed path=%s error=%s\n", _path.UTF8String, e.description.UTF8String ?: "-");
}

/* A default section for an installed application, as SpringBoard's UNSDefaultDataProviderFactory makes one. */
- (id)defaultSectionForID:(NSString *)sectionID {
    Class descClass = objc_getClass("UNCNotificationSourceDescription");
    id desc = ns_send1((id)descClass, "applicationSourceDescriptionWithBundleIdentifier:", sectionID);
    if (!desc) return nil;
    id info = nil;
    Class dpClass = objc_getClass("UNSDefaultDataProvider");
    SEL init = sel_registerName("initWithNotificationSourceDescription:applicationLauncher:daemonLauncher:categoryRepository:notificationRepository:topicRepository:attachmentsService:localizationService:summaryService:queue:");
    /* iOS 27 (24B8117, 24C64): one argument more */
    SEL init27 = sel_registerName("initWithNotificationSourceDescription:applicationLauncher:daemonLauncher:categoryRepository:notificationRepository:topicRepository:attachmentsService:localizationService:summaryService:pipelineAdapter:queue:");
    @try {
        if ([dpClass instancesRespondToSelector:init]) {
            dispatch_queue_t q = dispatch_queue_create("com.frostline.notification-settings.provider", DISPATCH_QUEUE_SERIAL);
            id dp = ((id (*)(id, SEL, id, id, id, id, id, id, id, id, id, id))objc_msgSend)([dpClass alloc], init, desc, nil, nil, nil, nil, nil, nil, nil, nil, q);
            info = ns_send0(dp, "defaultSectionInfo");
        } else if ([dpClass instancesRespondToSelector:init27]) {
            dispatch_queue_t q = dispatch_queue_create("com.frostline.notification-settings.provider", DISPATCH_QUEUE_SERIAL);
            id dp = ((id (*)(id, SEL, id, id, id, id, id, id, id, id, id, id, id))objc_msgSend)([dpClass alloc], init27, desc, nil, nil, nil, nil, nil, nil, nil, nil, nil, q);
            info = ns_send0(dp, "defaultSectionInfo");
        }
    } @catch (NSException *x) { NSET_LOG("default-provider-exception id=%s %s\n", sectionID.UTF8String, x.reason.UTF8String); }
    if (!info) {   /* BulletinBoard's own default says "authorized" (2), which nobody has answered: an app that never asked is not determined */
        info = ((id (*)(id, SEL, long))objc_msgSend)((id)objc_getClass("BBSectionInfo"), sel_registerName("defaultSectionInfoForType:"), 0);
        if ([info respondsToSelector:sel_registerName("setAuthorizationStatus:")]) ((void (*)(id, SEL, long))objc_msgSend)(info, sel_registerName("setAuthorizationStatus:"), 0);
        NSET_LOG("default-provider-missing id=%s\n", sectionID.UTF8String);
    }
    if (!info) return nil;
    if (!ns_send0(info, "sectionID")) ns_send1(info, "setSectionID:", sectionID);
    if (!ns_send0(info, "displayName")) ns_send1(info, "setDisplayName:", ns_send0(desc, "displayName"));
    return info;
}

- (id)sectionForID:(NSString *)sectionID create:(BOOL)create {
    if (![sectionID isKindOfClass:NSString.class]) return nil;
    @synchronized (self) {
        id s = _sections[sectionID];
        if (!s && create) {
            s = [self defaultSectionForID:sectionID];
            if (s) { _sections[sectionID] = s; NSET_LOG("section-default id=%s auth=%ld\n", sectionID.UTF8String,
                     (long)((NSInteger (*)(id, SEL))objc_msgSend)(s, sel_registerName("authorizationStatus"))); }
        }
        return s;
    }
}

/* Every installed user application has a section (SpringBoard keeps one per notification source). */
- (void)enumerateApplications {
    @synchronized (self) { if (_enumerated) return; _enumerated = YES; }
    id ws = ns_send0((id)objc_getClass("LSApplicationWorkspace"), "defaultWorkspace");
    NSArray *apps = ns_send0(ws, "allInstalledApplications");
    unsigned n = 0;
    for (id app in apps) {
        if (![ns_send0(app, "applicationType") isEqual:@"User"]) continue;
        NSString *bid = ns_send0(app, "bundleIdentifier");
        if (bid && [self sectionForID:bid create:YES]) n++;
    }
    NSET_LOG("applications user=%u total=%lu\n", n, (unsigned long)apps.count);
}

- (void)addObserver:(id)o { @synchronized (self) { if (o && ![_observers containsObject:o]) [_observers addObject:o]; } NSET_LOG("gateway-observer %s\n", class_getName([o class])); }
- (void)removeObserver:(id)o { @synchronized (self) { [_observers removeObject:o]; } }

- (void)setSectionInfo:(id)info forSectionID:(NSString *)sectionID {
    if (!sectionID) return;
    NSArray *obs;
    @synchronized (self) {
        if (info) _sections[sectionID] = info; else [_sections removeObjectForKey:sectionID];
        [self persist];
        obs = [_observers copy];
    }
    NSET_LOG("set-section id=%s auth=%ld\n", sectionID.UTF8String,
             info ? (long)((NSInteger (*)(id, SEL))objc_msgSend)(info, sel_registerName("authorizationStatus")) : -1L);
    NSSet *ids = [NSSet setWithObject:sectionID];
    dispatch_async(_notify, ^{
        for (id o in obs) if ([o respondsToSelector:@selector(settingsGateway:didUpdateSectionInfoForSectionIDs:)]) {
            ((void (*)(id, SEL, id, id))objc_msgSend)(o, @selector(settingsGateway:didUpdateSectionInfoForSectionIDs:), self, ids);
            NSET_LOG("gateway-notify observer=%s ids=%lu\n", class_getName([o class]), (unsigned long)ids.count);
        }
    });
}
- (void)settingsGateway:(id)g didUpdateSectionInfoForSectionIDs:(id)ids { (void)g; (void)ids; }   /* selector only */

- (id)sectionInfoForSectionID:(NSString *)sectionID { return [self sectionForID:sectionID create:YES]; }
- (id)effectiveSectionInfoForSectionID:(NSString *)sectionID { return [self sectionForID:sectionID create:YES]; }
- (NSArray *)sectionInfoForSectionIDs:(id)ids {
    NSMutableArray *out = [NSMutableArray array];
    for (NSString *i in ids) { id s = [self sectionForID:i create:YES]; if (s) [out addObject:s]; }
    return out;
}
- (NSArray *)effectiveSectionInfoForSectionIDs:(id)ids { return [self sectionInfoForSectionIDs:ids]; }
- (void)getSectionInfoForSectionIDs:(id)ids withCompletion:(void (^)(id))completion { if (completion) completion([self sectionInfoForSectionIDs:ids]); }
- (NSArray *)allSectionInfo { [self enumerateApplications]; @synchronized (self) { return _sections.allValues; } }
- (NSArray *)allEffectiveSectionInfo { return [self allSectionInfo]; }

/* Global settings (content previews, announce, scheduled delivery, summaries ...): integers kept as set; unset = 0, the
 * BulletinBoard default for each. Getters and setters are matched by name so new ones need no code here. */
- (NSMethodSignature *)methodSignatureForSelector:(SEL)sel {
    NSMethodSignature *s = [super methodSignatureForSelector:sel];
    if (s) return s;
    const char *n = sel_getName(sel);
    if (!strncmp(n, "set", 3) && strchr(n, ':') && !strchr(strchr(n, ':') + 1, ':')) return [NSMethodSignature signatureWithObjCTypes:"v@:q"];
    if (!strchr(n, ':')) return [NSMethodSignature signatureWithObjCTypes:"q@:"];
    return [NSMethodSignature signatureWithObjCTypes:"@@:@"];
}
- (void)forwardInvocation:(NSInvocation *)inv {
    NSString *n = NSStringFromSelector(inv.selector);
    NSMethodSignature *sig = inv.methodSignature;
    if ([n hasPrefix:@"set"] && sig.numberOfArguments == 3) {
        long long v = 0; [inv getArgument:&v atIndex:2];
        NSString *key = [n substringWithRange:NSMakeRange(3, n.length - 4)];
        key = [[[key substringToIndex:1] lowercaseString] stringByAppendingString:[key substringFromIndex:1]];
        @synchronized (self) { _globals[key] = @(v); [self persist]; }
        NSET_LOG("global-set %s=%lld\n", key.UTF8String, v);
        return;
    }
    if (sig.numberOfArguments == 2 && sig.methodReturnType[0] == 'q') {
        NSString *key = [n hasPrefix:@"effective"] ? [n substringFromIndex:9] : n;
        key = [[[key substringToIndex:1] lowercaseString] stringByAppendingString:[key substringFromIndex:1]];
        long long v; @synchronized (self) { v = [_globals[key] longLongValue]; }
        [inv setReturnValue:&v];
        return;
    }
    NSET_LOG("gateway-unhandled %s\n", n.UTF8String);
    id nilv = nil; if (sig.methodReturnLength) [inv setReturnValue:&nilv];
}
@end

@interface FrostlineNotificationSettingsHost : NSObject <NSXPCListenerDelegate>
- (BOOL)load;
- (FrostlineSectionGateway *)gateway;
- (void)reloadGateway;
- (id)service;
@end

@implementation FrostlineNotificationSettingsHost {
    id _genuine;   /* UNSUserNotificationServerSettingsConnectionListener */
    id _service;   /* UNSNotificationSettingsService */
    FrostlineSectionGateway *_gateway;
}

- (BOOL)load {
    static dispatch_once_t once; static BOOL ok;
    dispatch_once(&once, ^{
        const char *fw[] = {"/System/Library/PrivateFrameworks/BulletinBoard.framework/BulletinBoard",
                            "/System/Library/PrivateFrameworks/UserNotificationsCore.framework/UserNotificationsCore",
                            "/System/Library/PrivateFrameworks/UserNotificationsServer.framework/UserNotificationsServer",
                            "/System/Library/Frameworks/CoreServices.framework/CoreServices"};
        for (unsigned i = 0; i < sizeof fw / sizeof fw[0]; i++)
            if (!dlopen(fw[i], RTLD_NOW | RTLD_GLOBAL)) NSET_LOG("dlopen-failed %s\n", dlerror());
        Class L = objc_getClass("UNSUserNotificationServerSettingsConnectionListener"), S = objc_getClass("UNSNotificationSettingsService");
        if (!L || !S || !objc_getClass("BBSectionInfo")) { NSET_LOG("classes-missing listener=%d service=%d\n", L != nil, S != nil); return; }
        @synchronized (self) { self->_gateway = [FrostlineSectionGateway new]; }
        self->_service = ((id (*)(id, SEL, id))objc_msgSend)([S alloc], sel_registerName("initWithSettingsGateway:"), self->_gateway);
        self->_genuine = ((id (*)(id, SEL, id))objc_msgSend)([L alloc], sel_registerName("initWithNotificationSettingsService:"), self->_service);
        ok = self->_service && self->_genuine;
        NSET_LOG("loaded ok=%d\n", ok);
    });
    return ok;
}

- (FrostlineSectionGateway *)gateway { @synchronized (self) { return _gateway; } }
- (void)reloadGateway { @synchronized (self) { [_gateway reloadFromStore]; } }
- (id)service { return _service; }

- (BOOL)listener:(NSXPCListener *)listener shouldAcceptNewConnection:(NSXPCConnection *)connection {
    if (![self load]) return NO;
    BOOL r = NO;
    @try { r = [(id<NSXPCListenerDelegate>)_genuine listener:listener shouldAcceptNewConnection:connection]; }
    @catch (NSException *x) { NSET_LOG("accept-exception %s\n", x.reason.UTF8String); }
    NSET_LOG("accept pid=%d ok=%d\n", connection.processIdentifier, r);
    return r;
}
@end


/* ---- lab 2 C51 part 2: com.apple.usernotifications.usernotificationservice (SpringBoard's UNUserNotificationServerProtocol) ----
 * usernotificationsd connects to it at start (MEASURED nt14b: lookup right after its own listener check-in). The interfaces are
 * the genuine +[UNUserNotificationService serverInterface]/clientInterface (as UNSUserNotificationServerConnectionListener sets
 * them). Authorization is answered here as SpringBoard's UNSNotificationAuthorizationService does on a simulator: an already
 * determined source answers at once; otherwise the user is asked with SpringBoard's own alert (UNSShowNotificationAuthorizationAlert:
 * header USER_NOTIFICATION_PERMISSION_ALERT_TITLE with the app's name, message USER_NOTIFICATION_PERMISSION_ALERT_BODY, Other
 * "Allow", Alternate "Don't Allow", strings from UserNotificationsServer.framework) through CFUserNotification (drawn by C47), and
 * the answer is recorded by the genuine settings service (-authorizationWithOptions:forNotificationSourceIdentifier: on allow,
 * -revokeAuthorization... on deny). The genuine alert controller is not used: it waits for the response on the main run loop,
 * which DisplayHost's main thread (a Mach receive loop) does not run; CFUserNotificationReceiveResponse is used on a worker queue.
 * Every other request is logged by name and answered with an empty reply. */
static NSMethodSignature *ns_block_signature(id block) {
    struct layout { void *isa; int flags; int reserved; void *invoke; struct { unsigned long r, size; void *rest[]; } *desc; };
    struct layout *b = (__bridge void *)block;
    if (!b || !(b->flags & (1 << 30))) return nil;
    int i = (b->flags & (1 << 25)) ? 2 : 0;
    const char *sig = b->desc->rest[i];
    return sig ? [NSMethodSignature signatureWithObjCTypes:sig] : nil;
}
static void ns_call_block_empty(id block) {
    NSMethodSignature *sig = ns_block_signature(block);
    if (!sig) return;
    NSInvocation *inv = [NSInvocation invocationWithMethodSignature:sig];
    inv.target = block;
    unsigned char zero[64] = {0};
    for (NSUInteger i = 1; i < sig.numberOfArguments; i++) {
        NSUInteger size = 0; NSGetSizeAndAlignment([sig getArgumentTypeAtIndex:i], &size, NULL);
        if (size <= sizeof zero) [inv setArgument:zero atIndex:i];
    }
    [inv invoke];
}

@interface FrostlineUserNotificationService : NSObject <NSXPCListenerDelegate>
@property (nonatomic, strong) FrostlineNotificationSettingsHost *settings;
@end

@implementation FrostlineUserNotificationService {
    dispatch_queue_t _prompts;
    NSMutableDictionary<NSString *, NSMutableArray *> *_waiting;   /* bundle id -> completions while its prompt is up */
    dispatch_queue_t _q;                                            /* engine state */
    NSMutableDictionary<NSString *, NSMutableArray *> *_pending;   /* bundle id -> UNNotificationRequest */
    NSMutableDictionary<NSString *, NSMutableArray *> *_delivered; /* bundle id -> UNNotification */
    NSMutableDictionary<NSString *, id> *_categories;              /* bundle id -> NSSet of UNNotificationCategory */
}

- (instancetype)init {
    if ((self = [super init])) {
        _prompts = dispatch_queue_create("com.frostline.notification-authorization", DISPATCH_QUEUE_SERIAL); _waiting = [NSMutableDictionary dictionary];
        _q = dispatch_queue_create("com.frostline.notification-engine", DISPATCH_QUEUE_SERIAL);
        _pending = [NSMutableDictionary dictionary]; _delivered = [NSMutableDictionary dictionary]; _categories = [NSMutableDictionary dictionary];
    }
    return self;
}

- (BOOL)listener:(NSXPCListener *)listener shouldAcceptNewConnection:(NSXPCConnection *)connection {
    if (![self.settings load]) return NO;
    Class S = objc_getClass("UNUserNotificationService");
    id server = ns_send0((id)S, "serverInterface"), client = ns_send0((id)S, "clientInterface");
    if (!server) { NSET_LOG("service-interface-missing\n"); return NO; }
    connection.exportedInterface = server; if (client) connection.remoteObjectInterface = client;
    connection.exportedObject = self;
    [connection resume];
    NSET_LOG("service-accept pid=%d\n", connection.processIdentifier);
    return YES;
}

/* The framework's own tables for the device's language, the best first. Apple names them by its old names (zh_CN for zh-Hans, pt_BR, en_GB, es_419, no for nb), so
 * the language is not the folder's name: Foundation picks among the folders that are there, as for an app. Looked up by the language itself, a phone in
 * Chinese or in Brazil's Portuguese asked in English. */
static NSArray<NSString *> *ns_tables(NSString *base, NSString *lang) {
    NSMutableArray *there = [NSMutableArray array];
    for (NSString *f in [[NSFileManager defaultManager] contentsOfDirectoryAtPath:base error:NULL])
        if ([f.pathExtension isEqualToString:@"lproj"]) [there addObject:f.stringByDeletingPathExtension];
    NSArray *best = there.count ? [NSBundle preferredLocalizationsFromArray:there forPreferences:@[lang]] : @[];
    return [best arrayByAddingObjectsFromArray:@[lang, [lang componentsSeparatedByString:@"-"].firstObject ?: @"en", @"en", @"Base"]];
}
static NSString *ns_uns_string(NSString *key) {
    static NSBundle *b; static dispatch_once_t once;
    dispatch_once(&once, ^{ b = [NSBundle bundleWithPath:@"/System/Library/PrivateFrameworks/UserNotificationsServer.framework"]; });
    NSString *v = [b localizedStringForKey:key value:nil table:nil];
    if (v && ![v isEqualToString:key]) return v;
    /* DisplayHost has no preferred localization of its own: use the device language's table, else en */
    static NSDictionary *table; static dispatch_once_t t;
    dispatch_once(&t, ^{
        /* file paths are not re-rooted in a simulator process (only dyld is): find the framework through its loaded image */
        Dl_info di = {0}; Class anchor = objc_getClass("UNSNotificationSettingsService");
        NSString *dir = anchor && dladdr((__bridge const void *)anchor, &di) && di.dli_fname ? @(di.dli_fname).stringByDeletingLastPathComponent : b.bundlePath;
        NSString *lang = [[NSLocale preferredLanguages] firstObject] ?: @"en";
        const char *root = getenv("SIMULATOR_ROOT") ?: getenv("IPHONE_SIMULATOR_ROOT");
        NSMutableArray *dirs = [NSMutableArray array];
        if (dir) { [dirs addObject:dir]; [dirs addObject:[@"/Volumes/SystemRoot" stringByAppendingString:dir]]; }
        if (root) [dirs addObject:[@(root) stringByAppendingPathComponent:@"System/Library/PrivateFrameworks/UserNotificationsServer.framework"]];
        for (NSString *base in dirs) {
            for (NSString *l in ns_tables(base, lang)) {
                table = [NSDictionary dictionaryWithContentsOfFile:[NSString stringWithFormat:@"%@/%@.lproj/Localizable.strings", base, l]];
                if (table) { NSET_LOG("strings dir=%s lang=%s keys=%lu\n", base.UTF8String, l.UTF8String, (unsigned long)table.count); break; }
            }
            if (table) break;
        }
        if (!table) NSET_LOG("strings-missing dirs=%s\n", [[dirs componentsJoinedByString:@","] UTF8String]);
    });
    return table[key] ?: key;
}

/* Whether BID is a program of iOS that asks nobody: its bundle in System/Library/UserNotifications/Bundles says so, and SpringBoard's own service then
 * writes the right down without a question (READ in 26.5: UNSNotificationAuthorizationService, suppressUserAuthorizationPrompt). MEASURED on iOS 26.5:
 * passd asks in the name of Wallet's pay sheet some seconds after an app's first look at the passes; as a question to the person it stood in front of an
 * app that had asked for nothing. This process' file paths are not those of the runtime, so the file is looked for where ns_uns_string looks too. */
static BOOL ns_asks_nobody(NSString *bid) {
    if (!bid.length || [bid containsString:@"/"]) return NO;
    id desc = ns_send1((id)objc_getClass("UNCNotificationSourceDescription"), "sourceDescriptionWithBundleIdentifier:", bid);
    SEL quiet = sel_registerName("suppressUserAuthorizationPrompt");
    if ([desc respondsToSelector:quiet] && ((BOOL (*)(id, SEL))objc_msgSend)(desc, quiet)) return YES;
    const char *root = getenv("SIMULATOR_ROOT") ?: getenv("IPHONE_SIMULATOR_ROOT");
    NSString *file = [NSString stringWithFormat:@"/System/Library/UserNotifications/Bundles/%@.bundle/Info.plist", bid];
    for (NSString *base in @[@"/Volumes/SystemRoot", root ? @(root) : @""]) {
        NSDictionary *says = [NSDictionary dictionaryWithContentsOfFile:[base stringByAppendingString:file]][@"UNUserNotificationCenter"];
        if ([says isKindOfClass:NSDictionary.class]) return [says[@"UNSuppressUserAuthorizationPrompt"] isEqual:@YES];
    }
    return NO;
}

- (id)sectionFor:(NSString *)bid { return [[self.settings gateway] sectionForID:bid create:YES]; }

- (void)requestAuthorizationWithOptions:(NSUInteger)options forBundleIdentifier:(NSString *)bid completionHandler:(void (^)(BOOL, NSError *))completion {
    id section = [self sectionFor:bid];
    long status = section ? (long)((NSInteger (*)(id, SEL))objc_msgSend)(section, sel_registerName("authorizationStatus")) : -1;
    NSET_LOG("authorization-request bundle=%s options=0x%lx status=%ld\n", bid.UTF8String, (unsigned long)options, status);
    if (!section) { if (completion) completion(NO, nil); return; }
    if (status != 0 || (options & (1 << 6))) {   /* determined, or provisional (granted quietly, as iOS does) */
        if (status == 0) [self record:YES options:options bundle:bid then:completion];
        else if (completion) completion(status >= 2, nil);
        return;
    }
    if (ns_asks_nobody(bid)) { NSET_LOG("authorization-unasked bundle=%s\n", bid.UTF8String); [self record:YES options:options bundle:bid then:completion]; return; }
    @synchronized (_waiting) {
        NSMutableArray *w = _waiting[bid];
        if (w) { [w addObject:completion ?: ^(BOOL g, NSError *e) {}]; return; }   /* one prompt per app at a time */
        _waiting[bid] = [NSMutableArray arrayWithObject:completion ?: ^(BOOL g, NSError *e) {}];
    }
    dispatch_async(_prompts, ^{
        id desc = ns_send1((id)objc_getClass("UNCNotificationSourceDescription"), "applicationSourceDescriptionWithBundleIdentifier:", bid);
        NSString *name = ns_send0(desc, "displayName") ?: ns_send0(section, "displayName") ?: bid;
        NSDictionary *d = @{ @"AlertHeader": [NSString stringWithFormat:ns_uns_string(@"USER_NOTIFICATION_PERMISSION_ALERT_TITLE"), name],
                             @"AlertMessage": ns_uns_string(@"USER_NOTIFICATION_PERMISSION_ALERT_BODY"),
                             @"OtherButtonTitle": ns_uns_string(@"PERMISSION_ALERT_ALLOW"),
                             @"AlternateButtonTitle": ns_uns_string(@"PERMISSION_ALERT_DENY") };
        /* CFUserNotification is marked unavailable in the iOS SDK headers but exported by the simulator's CoreFoundation
         * (UNSShowAuthorizationAlert imports it); keys are CF's literal key strings. */
        typedef void *(*create_fn)(CFAllocatorRef, CFTimeInterval, CFOptionFlags, SInt32 *, CFDictionaryRef);
        typedef SInt32 (*receive_fn)(void *, CFTimeInterval, CFOptionFlags *);
        create_fn create = (create_fn)dlsym(RTLD_DEFAULT, "CFUserNotificationCreate");
        receive_fn receive = (receive_fn)dlsym(RTLD_DEFAULT, "CFUserNotificationReceiveResponse");
        SInt32 err = 0; CFOptionFlags resp = 3;
        void *n = create ? create(NULL, 0, 0x23, &err, (__bridge CFDictionaryRef)d) : NULL;
        if (n && receive) { receive(n, 0, &resp); CFRelease(n); }
        BOOL allowed = (resp & 3) == 2;   /* Other = Allow (UNSShowAuthorizationAlert: response 2 -> 1, 1 -> 0, else -1) */
        NSET_LOG("authorization-answer bundle=%s create_error=%d response=%lu allowed=%d\n", bid.UTF8String, (int)err, (unsigned long)resp, allowed);
        NSArray *w; @synchronized (self->_waiting) { w = self->_waiting[bid]; [self->_waiting removeObjectForKey:bid]; }
        if ((resp & 3) == 3) { for (void (^c)(BOOL, NSError *) in w) c(NO, nil); return; }   /* cancelled: stays not determined */
        [self record:allowed options:options bundle:bid then:^(BOOL g, NSError *e) { for (void (^c)(BOOL, NSError *) in w) c(g, e); }];
    });
}

- (void)record:(BOOL)allowed options:(NSUInteger)options bundle:(NSString *)bid then:(void (^)(BOOL, NSError *))completion {
    /* As -[UNSNotificationSettingsService authorizationWithOptions:forNotificationSourceIdentifier:...] records an answer
     * (MEASURED 23F77 disassembly: section info + -uns_setPropertiesFromAuthorizationOptions:supportsProvisionalAlerts: +
     * -setSectionInfo:forSectionID:), but on the app's existing section and without that method itself: in DisplayHost it never
     * returns (MEASURED nt14g; INFERRED: it waits on the main queue, which DisplayHost's Mach receive loop does not run). */
    id section = [[self sectionFor:bid] copy];
    if (!section) { if (completion) completion(NO, nil); return; }
    id desc = ns_send1((id)objc_getClass("UNCNotificationSourceDescription"), "sourceDescriptionWithBundleIdentifier:", bid);
    BOOL provisional = desc && [desc respondsToSelector:sel_registerName("supportsProvisionalAlerts")] &&
                       ((BOOL (*)(id, SEL))objc_msgSend)(desc, sel_registerName("supportsProvisionalAlerts"));
    SEL props = sel_registerName("uns_setPropertiesFromAuthorizationOptions:supportsProvisionalAlerts:");
    if (allowed && [section respondsToSelector:props])
        ((void (*)(id, SEL, NSUInteger, BOOL))objc_msgSend)(section, props, options, provisional);
    long want = allowed ? ((options & (1 << 6)) ? 3 : 2) : 1;   /* authorized / provisional / denied */
    ((void (*)(id, SEL, long))objc_msgSend)(section, sel_registerName("setAuthorizationStatus:"), want);
    [[self.settings gateway] setSectionInfo:section forSectionID:bid];
    long status = (long)((NSInteger (*)(id, SEL))objc_msgSend)(section, sel_registerName("authorizationStatus"));
    NSET_LOG("authorization-recorded bundle=%s allowed=%d status=%ld\n", bid.UTF8String, allowed, status);
    if (completion) completion(allowed && status >= 2, nil);
}


/* Reply blocks whose shape is not pinned here are answered through their own block signature with empty values (MEASURED
 * c14A: calling removePending's reply as ^(NSError *) crashed DisplayHost in the reply encoder). */
/* ---- local notifications (SpringBoard's UNSUserNotificationServer role for requests the app adds through usernotificationsd) ----
 * Requests are kept per app; a time-interval or calendar trigger fires at its nextTriggerDate (repeating triggers re-arm), a
 * request without a trigger is delivered at once; push/location triggers stay pending. Delivery needs the source to be
 * authorized (status 2/3/4). Presentation follows UNSApplicationLauncher: for a foreground application the app's scene gets a
 * genuine UIWillPresentNotificationAction (deliverable, 10 s timeout) and the banner is shown only when the app's delegate asks
 * for banner/alert presentation (an app without a delegate shows none, as on iOS); for an app that is not running in front the
 * banner is shown. A tap on the banner sends the scene a genuine UINotificationResponseAction with the default-action
 * UNNotificationResponse (the app's delegate gets didReceiveNotificationResponse). Delivered notifications are listed. */
/* Weak fallbacks: DisplayHost links display.c (scene actions), runningboard_stub.m (application list) and system_alert.m (banner)
 * only in some launch routes (MEASURED: the baseline lab route has no RunningBoard stub); the real definitions override these. */
__attribute__((weak)) int cv_display_send_scene_actions(void *actions) { (void)actions; return ENOSYS; }
__attribute__((weak)) NSArray *cv_runningboard_application_bundles(void) { return nil; }   /* nil: unknown, treated as foreground */
__attribute__((weak)) void cv_system_banner_show(NSDictionary *info, double seconds, void (^tap)(void)) { (void)info; (void)seconds; (void)tap; }

static NSString *ns_icon_path(NSString *bid) {
    id proxy = ns_send1((id)objc_getClass("LSApplicationProxy"), "applicationProxyForIdentifier:", bid);
    NSURL *url = ns_send0(proxy, "bundleURL");
    if (!url.path) return nil;
    NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[url.path stringByAppendingPathComponent:@"Info.plist"]];
    NSArray *files = nil;
    for (NSString *k in @[@"CFBundleIcons~iphone", @"CFBundleIcons"]) {
        id f = info[k][@"CFBundlePrimaryIcon"][@"CFBundleIconFiles"];
        if ([f isKindOfClass:NSArray.class] && [f count]) { files = f; break; }
    }
    for (NSString *name in files.reverseObjectEnumerator)
        for (NSString *sfx in @[@"@3x.png", @"@2x.png", @".png", @"@3x~iphone.png", @"@2x~iphone.png"]) {
            NSString *p = [url.path stringByAppendingPathComponent:[name stringByAppendingString:sfx]];
            if ([[NSFileManager defaultManager] fileExistsAtPath:p]) return p;
        }
    return nil;
}

- (void)schedule:(id)req bundle:(NSString *)bid {
    id trigger = ns_send0(req, "trigger");
    NSDate *fire = trigger ? ([trigger respondsToSelector:@selector(nextTriggerDate)] ? ns_send0(trigger, "nextTriggerDate") : nil) : [NSDate date];
    NSString *ident = ns_send0(req, "identifier");
    NSET_LOG("schedule bundle=%s id=%s trigger=%s in=%.1fs\n", bid.UTF8String, ident.UTF8String, class_getName([trigger class]),
             fire ? fire.timeIntervalSinceNow : -1.0);
    if (!fire) return;
    double delay = MAX(0, fire.timeIntervalSinceNow);
    /* On time: dispatch_after lets a timer come late by a tenth of its wait, up to a minute. MEASURED on iOS 26.5: "in 60 s", added three
     * times five seconds apart, came 63.5 s after the last add, three times of three. */
    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, DISPATCH_TIMER_STRICT, _q);
    dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(delay * NSEC_PER_SEC)), DISPATCH_TIME_FOREVER, 50 * NSEC_PER_MSEC);
    dispatch_source_set_event_handler(timer, ^{
        dispatch_source_cancel(timer);   /* once; the block holds the timer until here */
        NSMutableArray *list = self->_pending[bid];
        /* Removed or replaced meanwhile. By identity: an equal request added later has a timer of its own (an app adds its daily
         * reminder at every start), and by value the older timers would deliver it too, a repeating one once per add. */
        if ([list indexOfObjectIdenticalTo:req] == NSNotFound) return;
        BOOL repeats = trigger && [trigger respondsToSelector:@selector(repeats)] && ((BOOL (*)(id, SEL))objc_msgSend)(trigger, @selector(repeats));
        if (!repeats) [list removeObjectIdenticalTo:req];
        (void)[self deliver:req bundle:bid foreground:NULL];
        if (repeats) [self schedule:req bundle:bid];
    });
    dispatch_resume(timer);
}

/* The outcome is one word: "not-authorized" (dropped, as iOS drops it), "failed", "banner" (an app not in front: the banner is
 * shown) or "offered" (the app in front: its delegate's willPresent decides the banner). Runs on _q. */
- (NSString *)deliver:(id)req bundle:(NSString *)bid foreground:(BOOL *)foregroundOut {
    id section = [self sectionFor:bid];
    long status = section ? (long)((NSInteger (*)(id, SEL))objc_msgSend)(section, sel_registerName("authorizationStatus")) : -1;
    id content = ns_send0(req, "content");
    if (status < 2) { NSET_LOG("deliver-dropped bundle=%s status=%ld (not authorized)\n", bid.UTF8String, status); return @"not-authorized"; }
    id note = ((id (*)(id, SEL, id, id))objc_msgSend)((id)objc_getClass("UNNotification"), sel_registerName("notificationWithRequest:date:"), req, [NSDate date]);
    if (!note) { NSET_LOG("deliver-failed bundle=%s (UNNotification)\n", bid.UTF8String); return @"failed"; }
    NSMutableArray *d = _delivered[bid] ?: (_delivered[bid] = [NSMutableArray array]);
    /* a notification takes the place of the delivered one with its identifier, as iOS documents it */
    id ident = ns_send0(req, "identifier");
    for (id n in [d copy]) if ([ns_send0(ns_send0(n, "request"), "identifier") isEqual:ident]) [d removeObjectIdenticalTo:n];
    [d addObject:note];
    id desc = ns_send1((id)objc_getClass("UNCNotificationSourceDescription"), "applicationSourceDescriptionWithBundleIdentifier:", bid);
    NSDictionary *banner = @{ @"app": ns_send0(desc, "displayName") ?: bid, @"bundle": bid,
                              @"title": ns_send0(content, "title") ?: @"", @"subtitle": ns_send0(content, "subtitle") ?: @"",
                              @"body": ns_send0(content, "body") ?: @"", @"identifier": ns_send0(req, "identifier") ?: @"",
                              @"icon": ns_icon_path(bid) ?: @"" };
    void (^present)(void) = ^{
        cv_system_banner_show(banner, 6, ^{ [self respond:note bundle:bid]; });
    };
    NSArray *front = cv_runningboard_application_bundles();
    BOOL foreground = !front || [front containsObject:bid];
    NSET_LOG("deliver bundle=%s id=%s foreground=%d\n", bid.UTF8String, [banner[@"identifier"] UTF8String], foreground);
    if (foregroundOut) *foregroundOut = foreground;
    if (!foreground) { present(); return @"banner"; }
    /* -[UIWillPresentNotificationAction initWithNotification:deliverable:timeout:withHandler:] answers on the main queue
     * (MEASURED 23F77 UIKitCore: BSAction initWithInfo:timeout:forResponseOnQueue:_dispatch_main_q withHandler:), which
     * DisplayHost's main thread never drains, so the app's answer never ran the handler (MEASURED nt14h). The same action is
     * built here as that initializer builds it (setting 1 = the archived UNNotification, setting 2 = the deliverable flag)
     * with a private response queue. */
    Class A = objc_getClass("UIWillPresentNotificationAction"), M = objc_getClass("BSMutableSettings");
    SEL init = sel_registerName("initWithInfo:timeout:forResponseOnQueue:withHandler:");
    long (*flag)(BOOL) = (long (*)(BOOL))dlsym(RTLD_DEFAULT, "BSSettingFlagForBool");
    NSData *archived = [NSKeyedArchiver archivedDataWithRootObject:note requiringSecureCoding:YES error:nil];
    if (!A || !M || !flag || !archived || ![A instancesRespondToSelector:init]) { NSET_LOG("will-present-unavailable\n"); return @"failed"; }
    id info = [M new];
    ((void (*)(id, SEL, id, NSUInteger))objc_msgSend)(info, sel_registerName("setObject:forSetting:"), archived, 1);
    ((void (*)(id, SEL, long, NSUInteger))objc_msgSend)(info, sel_registerName("setFlag:forSetting:"), flag(YES), 2);
    id action = ((id (*)(id, SEL, id, double, id, id))objc_msgSend)([A alloc], init, info, 10.0, _q, ^(id response) {
        NSUInteger opts = 0; BOOL found = NO;
        for (NSString *k in @[@"options", @"presentationOptions"])
            if ([response respondsToSelector:NSSelectorFromString(k)]) { opts = ((NSUInteger (*)(id, SEL))objc_msgSend)(response, NSSelectorFromString(k)); found = YES; break; }
        if (!found) {   /* a plain BSActionResponse: the options travel in its info (setting 1) */
            id ri = ns_send0(response, "info");
            id v = ri ? ((id (*)(id, SEL, NSUInteger))objc_msgSend)(ri, sel_registerName("objectForSetting:"), 1) : nil;
            if ([v respondsToSelector:@selector(unsignedIntegerValue)]) { opts = [v unsignedIntegerValue]; found = YES; }
        }
        NSET_LOG("will-present-response bundle=%s response=%s options=0x%lx found=%d error=%s\n", bid.UTF8String, class_getName([response class]),
                 (unsigned long)opts, found, [[ns_send0(response, "error") description] UTF8String] ?: "-");
        if (opts & ((1 << 4) | (1 << 2))) present();   /* UNNotificationPresentationOptionBanner / Alert */
    });
    int e = cv_display_send_scene_actions((__bridge void *)[NSSet setWithObject:action]);
    NSET_LOG("will-present-sent bundle=%s errno=%d\n", bid.UTF8String, e);
    return e ? @"failed" : @"offered";
}

/* device push: a simulated remote notification for bid. The request is the genuine one usernotificationsd makes from an APNs
 * payload (+[UNNotificationRequest requestWithIdentifier:pushPayload:bundleIdentifier:]: content from aps.alert/sound/badge/
 * category/thread-id/..., userInfo = the whole payload, a UNPushNotificationTrigger), delivered as a local notification is. A
 * payload that would show nothing (no title, subtitle or body: a content-available push) is "silent" and is not delivered: the
 * application:didReceiveRemoteNotification:fetchCompletionHandler: path is not hosted yet. Runs on _q. */
- (NSString *)push:(NSDictionary *)payload bundle:(NSString *)bid identifier:(NSString *)ident foreground:(BOOL *)foreground {
    if (![self.settings load]) return @"no-engine";
    Class R = objc_getClass("UNNotificationRequest");
    SEL make = sel_registerName("requestWithIdentifier:pushPayload:bundleIdentifier:");
    if (!R || ![R respondsToSelector:make]) { NSET_LOG("push-unsupported (no push-payload builder)\n"); return @"unsupported"; }
    /* the payload is the caller's: an aps member of an odd type may throw in the builder or the engine, and DisplayHost must live */
    @try {
        id req = ((id (*)(id, SEL, id, id, id))objc_msgSend)((id)R, make, ident, payload, bid);
        if (!req) { NSET_LOG("push-rejected bundle=%s (the builder made no request)\n", bid.UTF8String); return @"rejected"; }
        id content = ns_send0(req, "content");
        BOOL visible = NO;
        for (NSString *k in @[@"title", @"subtitle", @"body"]) { id v = ns_send0(content, k.UTF8String); if ([v isKindOfClass:NSString.class] && [v length]) visible = YES; }
        NSET_LOG("push bundle=%s id=%s members=%lu visible=%d\n", bid.UTF8String, ident.UTF8String, (unsigned long)payload.count, visible);   /* never the payload */
        if (!visible) return @"silent";
        return [self deliver:req bundle:bid foreground:foreground];
    } @catch (id thrown) {
        NSET_LOG("push-rejected bundle=%s (the builder or the engine threw)\n", bid.UTF8String);
        return @"rejected";
    }
}
- (NSString *)pushNow:(NSDictionary *)payload bundle:(NSString *)bid identifier:(NSString *)ident foreground:(BOOL *)foreground {
    /* bounded: a stalled engine queue answers engine-busy (under the core's 8 s wait) instead of holding every later push */
    __block NSString *word = nil; __block BOOL front = NO;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    dispatch_async(_q, ^{ NSString *w = [self push:payload bundle:bid identifier:ident foreground:&front]; @synchronized(done) { word = w; } dispatch_semaphore_signal(done); });
    if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC))) return @"engine-busy";
    @synchronized(done) { if (foreground) *foreground = front; return word; }
}

- (void)respond:(id)note bundle:(NSString *)bid {
    id response = ((id (*)(id, SEL, id, id))objc_msgSend)((id)objc_getClass("UNNotificationResponse"), sel_registerName("responseWithNotification:actionIdentifier:"),
                                                          note, @"com.apple.UNNotificationDefaultActionIdentifier");
    Class A = objc_getClass("UINotificationResponseAction");
    SEL init = sel_registerName("initWithResponse:withHandler:");
    if (!response || !A || ![A instancesRespondToSelector:init]) { NSET_LOG("response-unavailable\n"); return; }
    id action = ((id (*)(id, SEL, id, id))objc_msgSend)([A alloc], init, response, ^(id r) {
        NSET_LOG("response-handled bundle=%s response=%s\n", bid.UTF8String, class_getName([r class]));
    });
    int e = cv_display_send_scene_actions((__bridge void *)[NSSet setWithObject:action]);
    NSET_LOG("response-sent bundle=%s action=default errno=%d\n", bid.UTF8String, e);
}

- (void)addNotificationRequest:(id)req forBundleIdentifier:(NSString *)bid withCompletionHandler:(void (^)(NSError *))completion {
    dispatch_async(_q, ^{
        NSMutableArray *list = self->_pending[bid] ?: (self->_pending[bid] = [NSMutableArray array]);
        NSString *ident = ns_send0(req, "identifier");
        for (id r in [list copy]) if ([ns_send0(r, "identifier") isEqual:ident]) [list removeObject:r];   /* same identifier replaces */
        [list addObject:req];
        [self schedule:req bundle:bid];
        if (completion) completion(nil);
    });
}
- (void)setNotificationRequests:(NSArray *)reqs forBundleIdentifier:(NSString *)bid {
    dispatch_async(_q, ^{ self->_pending[bid] = [NSMutableArray array]; for (id r in reqs) { [self->_pending[bid] addObject:r]; [self schedule:r bundle:bid]; } });
}
- (void)setNotificationRequests:(NSArray *)reqs forBundleIdentifier:(NSString *)bid completionHandler:(void (^)(NSError *))completion {
    [self setNotificationRequests:reqs forBundleIdentifier:bid]; dispatch_async(_q, ^{ if (completion) ns_call_block_empty(completion); });
}
- (void)getPendingNotificationRequestsForBundleIdentifier:(NSString *)bid withCompletionHandler:(void (^)(NSArray *))completion {
    dispatch_async(_q, ^{ if (completion) completion([self->_pending[bid] copy] ?: @[]); });
}
- (void)removePendingNotificationRequestsWithIdentifiers:(NSArray *)ids forBundleIdentifier:(NSString *)bid completionHandler:(void (^)(NSError *))completion {
    dispatch_async(_q, ^{
        NSMutableArray *list = self->_pending[bid];
        for (id r in [list copy]) if ([ids containsObject:ns_send0(r, "identifier")]) [list removeObject:r];
        if (completion) ns_call_block_empty(completion);
    });
}
- (void)removeAllPendingNotificationRequestsForBundleIdentifier:(NSString *)bid completionHandler:(void (^)(NSError *))completion {
    dispatch_async(_q, ^{ [self->_pending removeObjectForKey:bid]; if (completion) ns_call_block_empty(completion); });
}
- (void)getDeliveredNotificationsForBundleIdentifier:(NSString *)bid withCompletionHandler:(void (^)(NSArray *))completion {
    dispatch_async(_q, ^{ if (completion) completion([self->_delivered[bid] copy] ?: @[]); });
}
- (void)removeDeliveredNotificationsWithIdentifiers:(NSArray *)ids forBundleIdentifier:(NSString *)bid completionHandler:(void (^)(NSError *))completion {
    dispatch_async(_q, ^{
        NSMutableArray *list = self->_delivered[bid];
        for (id n in [list copy]) if ([ids containsObject:ns_send0(ns_send0(n, "request"), "identifier")]) [list removeObject:n];
        if (completion) ns_call_block_empty(completion);
    });
}
- (void)removeAllDeliveredNotificationsForBundleIdentifier:(NSString *)bid completionHandler:(void (^)(NSError *))completion {
    dispatch_async(_q, ^{ [self->_delivered removeObjectForKey:bid]; if (completion) ns_call_block_empty(completion); });
}
- (void)setNotificationCategories:(id)categories forBundleIdentifier:(NSString *)bid {
    dispatch_async(_q, ^{ if (categories) self->_categories[bid] = categories; else [self->_categories removeObjectForKey:bid]; });
}
- (void)getNotificationCategoriesForBundleIdentifier:(NSString *)bid withCompletionHandler:(void (^)(id))completion {
    dispatch_async(_q, ^{ if (completion) completion(self->_categories[bid] ?: [NSSet set]); });
}

- (void)getNotificationSettingsForBundleIdentifier:(NSString *)bid withCompletionHandler:(void (^)(id))completion {
    [self sectionFor:bid];
    id s = ns_send1([self.settings service], "notificationSettingsForBundleIdentifier:", bid);
    if (completion) completion(s);
}

- (NSMethodSignature *)methodSignatureForSelector:(SEL)sel {
    NSMethodSignature *s = [super methodSignatureForSelector:sel];
    if (s) return s;
    Protocol *p = objc_getProtocol("UNUserNotificationServerProtocol");
    for (int req = 1; p && req >= 0; req--) {
        struct objc_method_description m = protocol_getMethodDescription(p, sel, req, YES);
        if (m.types) return [NSMethodSignature signatureWithObjCTypes:m.types];
    }
    return nil;
}
- (void)forwardInvocation:(NSInvocation *)inv {
    NSMethodSignature *sig = inv.methodSignature;
    NSET_LOG("service-request %s (empty reply)\n", sel_getName(inv.selector));
    for (NSUInteger i = 2; i < sig.numberOfArguments; i++)
        if (!strcmp([sig getArgumentTypeAtIndex:i], "@?")) { __unsafe_unretained id b = nil; [inv getArgument:&b atIndex:i]; if (b) ns_call_block_empty(b); }
}
@end

static NSXPCListener *nsvc_listener;
static FrostlineUserNotificationService *nsvc_host;

static NSXPCListener *nset_listener;
static FrostlineNotificationSettingsHost *nset_host;

/* device push (host_scene.m's push follower): payload is the core's JSON object (at most 8 KiB, already checked there); the answer
 * is the outcome word, whether the app is in front and the request's identifier. */
__attribute__((visibility("default"))) int cv_notification_push(const char *bundle, const char *json, size_t len, char *outcome,
                                                                 size_t outcomeSize, int *foreground, char *ident, size_t identSize) {
    if (!bundle || !json || !outcome || !outcomeSize || !foreground || !ident || !identSize) return EINVAL;
    NSString *word = @"no-engine"; BOOL front = NO;
    NSString *identifier = [NSUUID UUID].UUIDString;
    @autoreleasepool {
        NSData *data = [NSData dataWithBytes:json length:len];
        id payload = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
        NSString *bid = [NSString stringWithUTF8String:bundle];
        /* SEC-2639 L3: any process in the device can write the request, so it goes only to an app this device runs (the core
         * sends only the app that is up); no runningboard host (nil) is no way to tell, and nothing is delivered */
        NSArray *apps = cv_runningboard_application_bundles();
        if (![payload isKindOfClass:NSDictionary.class] || ![payload[@"aps"] isKindOfClass:NSDictionary.class] || !bid.length) word = @"malformed";
        else if (![apps containsObject:bid]) word = @"not-running";
        else if (nsvc_host) {
            word = [nsvc_host pushNow:payload bundle:bid identifier:identifier foreground:&front];
        }
    }
    snprintf(outcome, outcomeSize, "%s", word.UTF8String);
    /* an identifier only for a request the engine took */
    snprintf(ident, identSize, "%s", ([word isEqualToString:@"offered"] || [word isEqualToString:@"banner"]) ? identifier.UTF8String : "-");
    *foreground = front;
    return 0;
}

/* device privacy (host_scene.m's privacy follower): the app's notification authorization, as the user's answer to the prompt records
 * it (-record:options:bundle:then: above): value 2 = authorized with alerts, badges and sounds, 0 = denied, < 0 = a reset to the
 * default section (not determined: the app's next request prompts). 0 when it is kept, ENOTSUP when the settings are not hosted. */
__attribute__((visibility("default"))) int cv_notification_privacy(const char *bundle, int value) {
    if (!bundle || !*bundle || (value != 2 && value != 0 && value >= 0)) return EINVAL;
    if (!nset_host || ![nset_host load]) return ENOTSUP;
    @autoreleasepool {
        NSString *bid = [NSString stringWithUTF8String:bundle];
        FrostlineSectionGateway *gateway = [nset_host gateway];
        if (!bid || !gateway) return ENOTSUP;
        id section = nil;
        @try {
            section = value < 0 ? [gateway defaultSectionForID:bid] : [[gateway sectionForID:bid create:YES] copy];
            if (!section) return ENOENT;
            SEL props = sel_registerName("uns_setPropertiesFromAuthorizationOptions:supportsProvisionalAlerts:");
            if (value == 2 && [section respondsToSelector:props])
                ((void (*)(id, SEL, NSUInteger, BOOL))objc_msgSend)(section, props, 7, NO);   /* badge | sound | alert */
            if (value >= 0)
                ((void (*)(id, SEL, long))objc_msgSend)(section, sel_registerName("setAuthorizationStatus:"), value == 2 ? 2L : 1L);
            [gateway setSectionInfo:section forSectionID:bid];
        } @catch (id thrown) {
            NSET_LOG("privacy-failed bundle=%s value=%d\n", bundle, value);
            return EIO;
        }
        NSET_LOG("privacy bundle=%s value=%d status=%ld\n", bundle, value,
                 (long)((NSInteger (*)(id, SEL))objc_msgSend)(section, sel_registerName("authorizationStatus")));
    }
    return 0;
}

/* Starts the anonymous listener and returns a send right to its listener port (display.c registers it at the exact name). */
__attribute__((visibility("default"))) int cv_notification_settings_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    @autoreleasepool {
        nset_host = [FrostlineNotificationSettingsHost new];
        nset_listener = [NSXPCListener anonymousListener];
        nset_listener.delegate = nset_host;
        [nset_listener resume];
        NSXPCListenerEndpoint *endpoint = nset_listener.endpoint;
        SEL getter = NSSelectorFromString(@"_endpoint");
        if (!endpoint || ![endpoint respondsToSelector:getter]) return ENOTSUP;
        xpc_endpoint_t xpc = ((xpc_endpoint_t (*)(id, SEL))objc_msgSend)(endpoint, getter);
        mach_port_t right = xpc ? copy_listener_port(xpc) : MACH_PORT_NULL;
        if (!MACH_PORT_VALID(right)) return EIO;
        *port = right;
        NSET_LOG("listening port=%u service=com.apple.usernotifications.usernotificationsettingsservice\n", right);
    }
    return 0;
}

/* lab 4 t94: SpringBoard has UserNotificationsServer loaded from boot; here -load (dlopen of BulletinBoard,
 * UserNotificationsCore, UserNotificationsServer) ran on the first app connection and held that app's requestAuthorization
 * 0.69-0.73 s before its alert (MEASURED, FluffyChat, kit 3f4fdd24a64e), so a launch-time alert raced the first snapshot.
 * So it is warmed in the background once the listeners run. Not before DisplayHost's runtime paths are in place: run at
 * once, the dlopen resolved UIKitCore through the derived runtime path, loaded a second copy and DisplayHost startup failed
 * (MEASURED, kit a45d873737c3). The guard is that condition itself: /System/.../UIKitCore must already name the loaded
 * image (RTLD_NOLOAD); until then it retries every 0.5 s for 60 s, then leaves the lazy load. An app that connects during the
 * warm-up waits in dispatch_once as before. Off: FROSTLINE_NOTIFICATION_PREWARM=0. stderr: "... prewarm ok=N ms=N tries=N". */
static void nset_prewarm_try(FrostlineNotificationSettingsHost *h, int tries) {
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 500 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        if (!dlopen("/System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore", RTLD_NOLOAD | RTLD_LAZY)) {
            if (tries < 120) nset_prewarm_try(h, tries + 1);
            else NSET_LOG("prewarm skipped: UIKitCore path not resolved after %d tries\n", tries);
            return;
        }
        CFAbsoluteTime t0 = CFAbsoluteTimeGetCurrent(); BOOL ok = [h load];
        NSET_LOG("prewarm ok=%d ms=%.0f tries=%d\n", ok, (CFAbsoluteTimeGetCurrent() - t0) * 1e3, tries);
    });
}

/* lab 3 v194: the standby bind (launcher.c standby_bind) after the claim restored the app's home. Not loaded yet: the first
 * load reads the store then. */
__attribute__((visibility("default"))) void cv_notification_settings_reload(void) {
    @autoreleasepool { [nset_host reloadGateway]; }
}

/* lab 2 C51 part 2: the same for com.apple.usernotifications.usernotificationservice (needs cv_notification_settings_start first). */
__attribute__((visibility("default"))) int cv_user_notification_service_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port || !nset_host) return EINVAL;
    @autoreleasepool {
        nsvc_host = [FrostlineUserNotificationService new]; nsvc_host.settings = nset_host;
        nsvc_listener = [NSXPCListener anonymousListener];
        nsvc_listener.delegate = nsvc_host;
        [nsvc_listener resume];
        NSXPCListenerEndpoint *endpoint = nsvc_listener.endpoint;
        SEL getter = NSSelectorFromString(@"_endpoint");
        if (!endpoint || ![endpoint respondsToSelector:getter]) return ENOTSUP;
        xpc_endpoint_t xpc = ((xpc_endpoint_t (*)(id, SEL))objc_msgSend)(endpoint, getter);
        mach_port_t right = xpc ? copy_listener_port(xpc) : MACH_PORT_NULL;
        if (!MACH_PORT_VALID(right)) return EIO;
        *port = right;
        NSET_LOG("listening port=%u service=com.apple.usernotifications.usernotificationservice\n", right);
    }
    const char *pw = getenv("FROSTLINE_NOTIFICATION_PREWARM");   /* lab 4 t94 */
    if (!(pw && !strcmp(pw, "0"))) nset_prewarm_try(nset_host, 1);
    return 0;
}


/* ---- lab 2 C83: com.apple.usernotifications.remotenotificationservice (SpringBoard's remote notification registration) ----
 * -[UIApplication registerForRemoteNotifications] goes through PushKit's PKUserNotificationsRemoteNotificationServiceConnection
 * to this SpringBoard service (PKUserNotificationServerRemoteNotificationXPCServer), not to apsd. Without it the app gets
 * didFailToRegisterForRemoteNotificationsWithError: NSCocoaErrorDomain 4099 (MEASURED lab 2 t33/t34 CompatProbe apns.register);
 * the Mac iOS 26.5 simulator answers with an 80-byte token in 443 ms (Mac baseline).
 * SpringBoard's own listener, UNSUserNotificationServerRemoteNotificationConnectionListener (UserNotificationsServer), is used
 * unchanged: it checks the connection's bundle (uns_clientBundleProxy, uns_isAllowedToRequestUserNotificationsForBundleIdentifier:),
 * reads the app's push environment (aps-environment, through its notification source description), keeps the client
 * connections per bundle and answers the app's completion. Without an environment it answers the app's own error, as on the
 * Mac. With one it calls -requestRemoteNotificationTokenWithEnvironment:forBundleIdentifier: on its remote notification
 * service, which on a device is usernotificationsd's UNCRemoteNotificationServer in front of apsd. apsd does not run under
 * Frostline (no APNs connection on a lab VM), so FrostlineRemoteNotificationService stands in for it: it answers with a token
 * of the simulator's length (80 bytes), stable per device, app and environment (SHA-256 over a random per-device key kept in
 * the device home, Library/Frostline/apns-device-key), and hands it to the listener's -didReceiveDeviceToken:forBundleIdentifier:,
 * which sends it to every connection of that app (-> application:didRegisterForRemoteNotificationsWithDeviceToken:). No push is
 * ever delivered with it. Other selectors the listener sends are logged and answered with zeros.
 * stderr: "frostline-notification-settings remote-...". */
#include <CommonCrypto/CommonDigest.h>
#include <fcntl.h>
#include <unistd.h>

@interface FrostlineRemoteNotificationService : NSObject
@property (nonatomic, weak) id listener;   /* the genuine connection listener (UNCRemoteNotificationServerObserver) */
@property (nonatomic, weak) id observer;
@end

@implementation FrostlineRemoteNotificationService {
    dispatch_queue_t _q;
    NSData *_key;
}

- (instancetype)init { if ((self = [super init])) _q = dispatch_queue_create("com.frostline.remote-notification-service", DISPATCH_QUEUE_SERIAL); return self; }

- (NSData *)deviceKey {
    if (_key) return _key;
    NSString *path = [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Frostline/apns-device-key"];
    NSData *k = [NSData dataWithContentsOfFile:path];
    if (k.length != 32) {
        unsigned char b[32]; int fd = open("/dev/urandom", O_RDONLY), got = fd >= 0 ? (int)read(fd, b, sizeof b) : -1;
        if (fd >= 0) close(fd);
        if (got != (int)sizeof b) { for (unsigned i = 0; i < sizeof b; i++) b[i] = (unsigned char)arc4random(); }
        k = [NSData dataWithBytes:b length:sizeof b];
        [[NSFileManager defaultManager] createDirectoryAtPath:path.stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
        if (![k writeToFile:path atomically:YES]) NSET_LOG("remote-key-persist-failed path=%s\n", path.UTF8String);
    }
    return _key = k;
}

- (NSData *)tokenForBundleIdentifier:(NSString *)bid environment:(NSString *)env {
    NSMutableData *t = [NSMutableData dataWithCapacity:96];
    NSData *k = [self deviceKey];
    NSData *in = [[NSString stringWithFormat:@"frostline-apns\n%@\n%@", env ?: @"", bid ?: @""] dataUsingEncoding:NSUTF8StringEncoding];
    for (unsigned char block = 0; t.length < 80; block++) {
        CC_SHA256_CTX c; unsigned char d[CC_SHA256_DIGEST_LENGTH];
        CC_SHA256_Init(&c); CC_SHA256_Update(&c, k.bytes, (CC_LONG)k.length); CC_SHA256_Update(&c, &block, 1);
        CC_SHA256_Update(&c, in.bytes, (CC_LONG)in.length); CC_SHA256_Final(d, &c);
        [t appendBytes:d length:MIN(sizeof d, 80 - t.length)];
    }
    return t;
}

- (void)requestRemoteNotificationTokenWithEnvironment:(NSString *)env forBundleIdentifier:(NSString *)bid {
    NSET_LOG("remote-token-request bundle=%s environment=%s\n", bid.UTF8String ?: "-", env.UTF8String ?: "-");
    dispatch_async(_q, ^{
        NSData *token = [self tokenForBundleIdentifier:bid environment:env];
        id l = self.listener ?: self.observer;
        SEL s = sel_registerName("didReceiveDeviceToken:forBundleIdentifier:");
        if (l && [l respondsToSelector:s]) ((void (*)(id, SEL, id, id))objc_msgSend)(l, s, token, bid);
        NSET_LOG("remote-token bundle=%s bytes=%lu delivered=%d\n", bid.UTF8String ?: "-", (unsigned long)token.length, l != nil);
    });
}

- (void)invalidateTokenForRemoteNotificationsForBundleIdentifier:(NSString *)bid { NSET_LOG("remote-token-invalidate bundle=%s\n", bid.UTF8String ?: "-"); }
- (BOOL)allowsRemoteNotificationsForBundleIdentifier:(NSString *)bid { return YES; }

/* anything else the listener sends: find its types in a protocol that declares it, log it, answer zeros */
- (NSMethodSignature *)methodSignatureForSelector:(SEL)sel {
    NSMethodSignature *sig = [super methodSignatureForSelector:sel];
    if (sig) return sig;
    unsigned n = 0; Protocol * __unsafe_unretained *ps = objc_copyProtocolList(&n);
    const char *types = NULL;
    for (unsigned i = 0; i < n && !types; i++)
        for (int req = 1; req >= 0 && !types; req--) { struct objc_method_description d = protocol_getMethodDescription(ps[i], sel, req, YES); types = d.types; }
    free(ps);
    NSET_LOG("remote-unhandled %s types=%s\n", sel_getName(sel), types ?: "-");
    return [NSMethodSignature signatureWithObjCTypes:types ?: "v@:"];
}
- (void)forwardInvocation:(NSInvocation *)inv {
    unsigned char zero[64] = {0};
    if (inv.methodSignature.methodReturnLength && inv.methodSignature.methodReturnLength <= sizeof zero) [inv setReturnValue:zero];
}
@end

@interface FrostlineRemoteNotificationHost : NSObject <NSXPCListenerDelegate>
@property (nonatomic, strong) FrostlineNotificationSettingsHost *settings;
@end

@implementation FrostlineRemoteNotificationHost {
    id _genuine;   /* UNSUserNotificationServerRemoteNotificationConnectionListener */
    FrostlineRemoteNotificationService *_service;
}

- (BOOL)load {
    static dispatch_once_t once; static BOOL ok;
    dispatch_once(&once, ^{
        if (![self.settings load]) return;   /* dlopens UserNotificationsServer and its dependencies */
        Class L = objc_getClass("UNSUserNotificationServerRemoteNotificationConnectionListener");
        if (!L) { NSET_LOG("remote-classes-missing\n"); return; }
        self->_service = [FrostlineRemoteNotificationService new];
        self->_genuine = ((id (*)(id, SEL, id))objc_msgSend)([L alloc], sel_registerName("initWithRemoteNotificationService:"), self->_service);
        self->_service.listener = self->_genuine;
        ok = self->_genuine != nil;
        NSET_LOG("remote-loaded ok=%d\n", ok);
    });
    return ok;
}

- (BOOL)listener:(NSXPCListener *)listener shouldAcceptNewConnection:(NSXPCConnection *)connection {
    if (![self load]) return NO;
    BOOL r = NO;
    @try { r = [(id<NSXPCListenerDelegate>)_genuine listener:listener shouldAcceptNewConnection:connection]; }
    @catch (NSException *x) { NSET_LOG("remote-accept-exception %s\n", x.reason.UTF8String); }
    {   /* lab 2 t57: the identity UserNotificationsServer checks (BSBundleIDForPID over proc_pidpath), not values */
        extern int proc_pidpath(int, void *, uint32_t);
        char path[1024] = {0}; int pn = proc_pidpath(connection.processIdentifier, path, sizeof path);
        NSString *(*bid)(pid_t) = (NSString *(*)(pid_t))dlsym(RTLD_DEFAULT, "BSBundleIDForPID");
        NSString *b = bid ? bid(connection.processIdentifier) : nil;
        NSET_LOG("remote-accept pid=%d ok=%d pidpath-len=%d pidpath-guest=%d bundle=%s\n", connection.processIdentifier, r, pn,
                 !strncmp(path, "/Volumes/SystemRoot/", 20), b.UTF8String ?: "(nil)");
    }
    return r;
}
@end

static NSXPCListener *rnot_listener;
static FrostlineRemoteNotificationHost *rnot_host;

/* lab 2 C83: the same for com.apple.usernotifications.remotenotificationservice (needs cv_notification_settings_start first). */
__attribute__((visibility("default"))) int cv_remote_notification_service_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port || !nset_host) return EINVAL;
    @autoreleasepool {
        rnot_host = [FrostlineRemoteNotificationHost new]; rnot_host.settings = nset_host;
        rnot_listener = [NSXPCListener anonymousListener];
        rnot_listener.delegate = rnot_host;
        [rnot_listener resume];
        NSXPCListenerEndpoint *endpoint = rnot_listener.endpoint;
        SEL getter = NSSelectorFromString(@"_endpoint");
        if (!endpoint || ![endpoint respondsToSelector:getter]) return ENOTSUP;
        xpc_endpoint_t xpc = ((xpc_endpoint_t (*)(id, SEL))objc_msgSend)(endpoint, getter);
        mach_port_t right = xpc ? copy_listener_port(xpc) : MACH_PORT_NULL;
        if (!MACH_PORT_VALID(right)) return EIO;
        *port = right;
        NSET_LOG("listening port=%u service=com.apple.usernotifications.remotenotificationservice\n", right);
    }
    return 0;
}
