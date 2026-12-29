// lab 2 share sheet (L2-SS-0003): an extension registry for apps under Frostline.
//
// MEASURED (23F77): Foundation's NSExtension discovery (+extensionsWithMatchingAttributes:error:, -…:completion:,
// +beginMatchingExtensionsWithAttributes:completion:) is EXConcreteExtension in ExtensionFoundation, which asks the ExtensionKit
// discovery service (com.apple.extensionkitservice) and PlugInKit's pkd; both read the LaunchServices database (lsd). Frostline runs
// none of the three: the bootstrap lookups fail (error 124) and the first discovery aborts the app ("Could not cast value of type
// '_NSXPCDistantObject' to '_EXDiscoveryServiceProtocol'", CompatProbe uikit.share-sheet run cp2). ShareSheet's activity discovery
// is the most common caller (every UIActivityViewController).
//
// This registry is what lsd/pkd would hold, derived only from bundle contents: every *.appex in the app's PlugIns/ and Extensions/
// directories and in the runtime's system locations (/Applications/*/PlugIns, /System/Library/{Frameworks,PrivateFrameworks}/*/PlugIns,
// /System/Library/ExtensionKit/Extensions), each with its Info.plist NSExtension (point identifier, attributes, activation rule,
// principal class / storyboard) or EXAppExtensionAttributes. It is built once, on the first query, and written to
// $TMPDIR/frostline-extension-registry.json.
//
// The NSExtension matching calls above are answered from it: the attributes' NSExtensionPointName / NSExtensionPointIdentifier
// select the point (a string or an array), any other key must equal (or be contained in) the extension's NSExtensionAttributes
// value. Each answer is logged with its matches.
//
// STOPGAP (returned objects): the matching extensions are logged, but the calls return an empty array. A genuine NSExtension is
// EXConcreteExtension -_initWithPKPlugin: around a PlugInKit PKPlugInCore built from pkd's form dictionary
// (-initWithForm:externalProviders: -> -updateFromForm:, MEASURED selectors), whose keys are not decoded yet. Removal plan: build
// the forms from these registry entries (or serve them from a provider pkd endpoint) and return the genuine objects; then drop the
// empty answer. Until then an app sees "no extensions" instead of aborting, which is what the Mac sim shows for a point with none.
#import <Foundation/Foundation.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <dispatch/dispatch.h>
#include <dirent.h>
#include <mach-o/dyld.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fl_image_name.h"

static NSArray<NSDictionary *> *frostline_ext_registry;
static int frostline_ext_logs;

static NSDictionary *frostline_ext_entry(NSURL *appex, NSString *scope) {
    NSDictionary *info = [NSDictionary dictionaryWithContentsOfURL:[appex URLByAppendingPathComponent:@"Info.plist"]];
    if (![info isKindOfClass:[NSDictionary class]]) return nil;
    NSDictionary *ext = [info[@"NSExtension"] isKindOfClass:[NSDictionary class]] ? info[@"NSExtension"] : nil;
    NSDictionary *exa = [info[@"EXAppExtensionAttributes"] isKindOfClass:[NSDictionary class]] ? info[@"EXAppExtensionAttributes"] : nil;
    NSString *point = ext[@"NSExtensionPointIdentifier"] ?: exa[@"EXExtensionPointIdentifier"];
    if (![point isKindOfClass:[NSString class]]) return nil;
    NSMutableDictionary *e = [NSMutableDictionary dictionary];
    e[@"path"] = appex.path; e[@"scope"] = scope; e[@"point"] = point;
    if ([info[@"CFBundleIdentifier"] isKindOfClass:[NSString class]]) e[@"identifier"] = info[@"CFBundleIdentifier"];
    NSString *name = info[@"CFBundleDisplayName"] ?: info[@"CFBundleName"];
    if ([name isKindOfClass:[NSString class]]) e[@"name"] = name;
    if ([ext[@"NSExtensionAttributes"] isKindOfClass:[NSDictionary class]]) e[@"attributes"] = ext[@"NSExtensionAttributes"];
    else if (exa) e[@"attributes"] = exa;
    for (NSString *k in @[@"NSExtensionPrincipalClass", @"NSExtensionMainStoryboard"])
        if ([ext[k] isKindOfClass:[NSString class]]) e[k] = ext[k];
    id rule = ext[@"NSExtensionAttributes"][@"NSExtensionActivationRule"];
    if (rule) e[@"activation_rule"] = [rule isKindOfClass:[NSString class]] ? rule : @"dictionary";
    e[@"kind"] = ext ? @"NSExtension" : @"ExtensionKit";
    return e;
}

// POSIX readdir, not NSFileManager: Foundation's directory enumeration (getattrlistbulk) listed none of the app's
// PlugIns/*.appex under Darling (MEASURED: NetNewsWire, Simplenote runs nnw1/sn1 registry app=0 with the bundles present).
static NSArray<NSString *> *frostline_ext_list(NSString *dir) {
    NSMutableArray *names = [NSMutableArray array];
    DIR *d = opendir(dir.fileSystemRepresentation);
    if (!d) return names;
    struct dirent *e;
    while ((e = readdir(d))) if (e->d_name[0] != '.') [names addObject:@(e->d_name)];
    closedir(d);
    return names;
}
static void frostline_ext_scan_dir(NSURL *dir, NSString *scope, NSMutableArray *out) {
    for (NSString *name in frostline_ext_list(dir.path)) {
        if (![name.pathExtension isEqualToString:@"appex"]) continue;
        NSDictionary *e = frostline_ext_entry([dir URLByAppendingPathComponent:name isDirectory:YES], scope);
        if (e) [out addObject:e];
    }
}

static NSArray *frostline_ext_build(void) {
    double t0 = CFAbsoluteTimeGetCurrent();
    NSMutableArray *out = [NSMutableArray array];
    NSBundle *main = [NSBundle mainBundle];
    if (main.builtInPlugInsURL) frostline_ext_scan_dir(main.builtInPlugInsURL, @"app", out);
    fprintf(stderr, "frostline-ext-registry app plugins=%s entries=%lu\n", main.builtInPlugInsURL.path.UTF8String,
            (unsigned long)frostline_ext_list(main.builtInPlugInsURL.path ?: @"/nonexistent").count);
    frostline_ext_scan_dir([main.bundleURL URLByAppendingPathComponent:@"Extensions"], @"app", out);
    NSFileManager *fm = [NSFileManager defaultManager];
    // the runtime root as the simulator runtime itself finds it (dyld_sim, ExtensionFoundation: SIMULATOR_ROOT)
    const char *rootc = getenv("SIMULATOR_ROOT") ?: getenv("IPHONE_SIMULATOR_ROOT");
    NSString *root = rootc && rootc[0] == '/' ? @(rootc) : @"/";
    frostline_ext_scan_dir([NSURL fileURLWithPath:[root stringByAppendingPathComponent:@"System/Library/ExtensionKit/Extensions"]], @"system", out);
    for (NSString *rel in @[@"Applications", @"System/Library/Frameworks", @"System/Library/PrivateFrameworks"]) {
        NSString *parent = [root stringByAppendingPathComponent:rel];
        for (NSString *b in frostline_ext_list(parent)) {
            NSString *pl = [[parent stringByAppendingPathComponent:b] stringByAppendingPathComponent:@"PlugIns"];
            BOOL dir = NO;
            if ([fm fileExistsAtPath:pl isDirectory:&dir] && dir) frostline_ext_scan_dir([NSURL fileURLWithPath:pl], @"system", out);
        }
    }
    NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:@"frostline-extension-registry.json"];
    NSData *json = [NSJSONSerialization dataWithJSONObject:@{@"extensions": out} options:NSJSONWritingPrettyPrinted error:nil];
    if (json) [json writeToFile:path atomically:YES];
    NSMutableDictionary<NSString *, NSNumber *> *byPoint = [NSMutableDictionary dictionary];
    unsigned app = 0;
    for (NSDictionary *e in out) { byPoint[e[@"point"]] = @(byPoint[e[@"point"]].intValue + 1); if ([e[@"scope"] isEqual:@"app"]) app++; }
    fprintf(stderr, "frostline-ext-registry built extensions=%lu app=%u points=%lu ms=%.0f root=%s file=%s share-services=%d ui-services=%d\n",
            (unsigned long)out.count, app, (unsigned long)byPoint.count, (CFAbsoluteTimeGetCurrent() - t0) * 1000, root.UTF8String, path.UTF8String,
            byPoint[@"com.apple.share-services"].intValue, byPoint[@"com.apple.ui-services"].intValue);
    for (NSDictionary *e in out)
        if ([e[@"scope"] isEqual:@"app"]) fprintf(stderr, "frostline-ext-registry app-extension id=%s point=%s\n", [e[@"identifier"] UTF8String], [e[@"point"] UTF8String]);
    return out;
}

static NSArray *frostline_ext_all(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{ frostline_ext_registry = frostline_ext_build(); });
    return frostline_ext_registry;
}

static BOOL frostline_ext_value_matches(id want, id have) {
    if (!have) return NO;
    if ([want isKindOfClass:[NSArray class]]) { for (id w in want) if (frostline_ext_value_matches(w, have)) return YES; return NO; }
    if ([have isKindOfClass:[NSArray class]]) return [have containsObject:want];
    return [want isEqual:have];
}

static NSArray *frostline_ext_match(NSDictionary *attrs) {
    NSMutableArray *m = [NSMutableArray array];
    if (![attrs isKindOfClass:[NSDictionary class]]) return m;
    id points = attrs[@"NSExtensionPointName"] ?: attrs[@"NSExtensionPointIdentifier"];
    for (NSDictionary *e in frostline_ext_all()) {
        if (points && !frostline_ext_value_matches(points, e[@"point"])) continue;
        BOOL ok = YES;
        for (NSString *k in attrs) {
            if ([k isEqual:@"NSExtensionPointName"] || [k isEqual:@"NSExtensionPointIdentifier"]) continue;
            if ([k isEqual:@"NSExtensionIdentifier"] || [k isEqual:@"CFBundleIdentifier"]) { if (!frostline_ext_value_matches(attrs[k], e[@"identifier"])) ok = NO; continue; }
            id have = e[@"attributes"][k];
            if (have && !frostline_ext_value_matches(attrs[k], have)) ok = NO;
        }
        if (ok) [m addObject:e];
    }
    return m;
}

static void frostline_ext_log(const char *call, NSDictionary *attrs, NSArray *matches) {
    if (frostline_ext_logs >= 48) return;
    frostline_ext_logs++;
    NSMutableArray *ids = [NSMutableArray array];
    for (NSDictionary *e in matches) [ids addObject:e[@"identifier"] ?: [e[@"path"] lastPathComponent]];
    NSString *a = [[attrs description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "];
    fprintf(stderr, "frostline-ext-registry %s attributes=%.300s matches=%lu [%.600s] returned=0 (STOPGAP: genuine NSExtension objects need pkd forms)\n",
            call, a.UTF8String, (unsigned long)matches.count, [[ids componentsJoinedByString:@","] UTF8String]);
}

static id frostline_ext_sync(id self, SEL _cmd, NSDictionary *attrs, NSError **error) {
    (void)self; (void)_cmd;
    frostline_ext_log("extensionsWithMatchingAttributes:error:", attrs, frostline_ext_match(attrs));
    if (error) *error = nil;
    return @[];
}
static void frostline_ext_async(id self, SEL _cmd, NSDictionary *attrs, void (^completion)(NSArray *, NSError *)) {
    (void)self; (void)_cmd;
    frostline_ext_log("extensionsWithMatchingAttributes:completion:", attrs, frostline_ext_match(attrs));
    if (completion) dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ completion(@[], nil); });
}
static id frostline_ext_begin(id self, SEL _cmd, NSDictionary *attrs, void (^completion)(NSArray *, NSError *)) {
    (void)self; (void)_cmd;
    frostline_ext_log("beginMatchingExtensionsWithAttributes:completion:", attrs, frostline_ext_match(attrs));
    if (completion) dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ completion(@[], nil); });
    return [NSUUID UUID];
}
static void frostline_ext_end(id self, SEL _cmd, id token) { (void)self; (void)_cmd; (void)token; }
static id frostline_ext_by_id(id self, SEL _cmd, NSString *ident, NSError **error) {
    (void)self; (void)_cmd;
    NSArray *m = frostline_ext_match(@{@"NSExtensionIdentifier": ident ?: @""});
    frostline_ext_log("extensionWithIdentifier:error:", @{@"NSExtensionIdentifier": ident ?: @""}, m);
    if (error) *error = [NSError errorWithDomain:NSCocoaErrorDomain code:NSFileNoSuchFileError userInfo:nil];
    return nil;
}

// ExtensionKit queries (+/-[_EXQueryController executeQuery(ies):…], MEASURED callers: -[SHQuickNoteActivity init] in every
// in-process share sheet). The query's extensionPointIdentifier selects registry entries; its NSPredicate (over _EXExtensionIdentity)
// is logged, not evaluated. STOPGAP like the NSExtension answers: an empty identity list (no _EXExtensionIdentity is built yet).
static NSDictionary *frostline_ext_query_attrs(id q) {
    NSMutableDictionary *a = [NSMutableDictionary dictionary];
    @try {
        if ([q respondsToSelector:@selector(extensionPointIdentifier)]) { id p = [q valueForKey:@"extensionPointIdentifier"]; if (p) a[@"NSExtensionPointName"] = p; }
        if ([q respondsToSelector:@selector(predicate)]) { id p = [q valueForKey:@"predicate"]; if (p) a[@"predicate"] = [p description]; }
    } @catch (NSException *x) { a[@"exception"] = x.reason ?: @"?"; }
    return a;
}
static NSArray *frostline_ext_query_match(NSDictionary *a) {
    return a[@"NSExtensionPointName"] ? frostline_ext_match(@{@"NSExtensionPointName": a[@"NSExtensionPointName"]}) : @[];
}
static id frostline_exq_sync(id self, SEL _cmd, id query) {
    (void)self; (void)_cmd; NSDictionary *a = frostline_ext_query_attrs(query);
    frostline_ext_log("_EXQueryController executeQuery:", a, frostline_ext_query_match(a));
    return @[];
}
static id frostline_exq_sync_many(id self, SEL _cmd, NSArray *queries) {
    (void)self; (void)_cmd;
    for (id q in ([queries isKindOfClass:[NSArray class]] ? queries : @[])) { NSDictionary *a = frostline_ext_query_attrs(q); frostline_ext_log("_EXQueryController executeQueries:", a, frostline_ext_query_match(a)); }
    return @[];
}
static void frostline_exq_async(id self, SEL _cmd, id query, void (^completion)(id)) {
    (void)self; (void)_cmd; NSDictionary *a = frostline_ext_query_attrs(query);
    frostline_ext_log("_EXQueryController executeQuery:completionHandler:", a, frostline_ext_query_match(a));
    if (completion) dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ completion(@[]); });
}
static void frostline_exq_async_many(id self, SEL _cmd, NSArray *queries, void (^completion)(id)) {
    (void)self; (void)_cmd;
    for (id q in ([queries isKindOfClass:[NSArray class]] ? queries : @[])) { NSDictionary *a = frostline_ext_query_attrs(q); frostline_ext_log("_EXQueryController executeQueries:completionHandler:", a, frostline_ext_query_match(a)); }
    if (completion) dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ completion(@[]); });
}
static void frostline_exq_hook(void) {
    Class c = objc_getClass("_EXQueryController");
    if (!c) { fprintf(stderr, "frostline-ext-registry no _EXQueryController\n"); return; }
    struct { const char *sel; IMP imp; } t[] = {
        {"executeQuery:", (IMP)frostline_exq_sync}, {"executeQueries:", (IMP)frostline_exq_sync_many},
        {"executeQuery:completionHandler:", (IMP)frostline_exq_async}, {"executeQueries:completionHandler:", (IMP)frostline_exq_async_many},
    };
    int n = 0;
    for (unsigned i = 0; i < sizeof t / sizeof t[0]; i++) {
        SEL s = sel_registerName(t[i].sel);
        Method m = class_getClassMethod(c, s); if (m) { method_setImplementation(m, t[i].imp); n++; }
        m = class_getInstanceMethod(c, s); if (m) { method_setImplementation(m, t[i].imp); n++; }
    }
    fprintf(stderr, "frostline-ext-registry hooked _EXQueryController methods=%d\n", n);
}

static atomic_int frostline_ext_hooked;

static void frostline_ext_hook_class(Class c, const char *label) {
    Class meta = object_getClass(c);
    struct { const char *sel; IMP imp; } t[] = {
        {"extensionsWithMatchingAttributes:error:", (IMP)frostline_ext_sync},
        {"extensionsWithMatchingAttributes:completion:", (IMP)frostline_ext_async},
        {"beginMatchingExtensionsWithAttributes:completion:", (IMP)frostline_ext_begin},
        {"endMatchingExtensions:", (IMP)frostline_ext_end},
        {"extensionWithIdentifier:error:", (IMP)frostline_ext_by_id},
    };
    int n = 0;
    for (unsigned i = 0; i < sizeof t / sizeof t[0]; i++) {
        Method m = class_getClassMethod(c, sel_registerName(t[i].sel));
        if (!m) continue;
        // only methods this class itself implements (a subclass inherits the replacement through its superclass)
        unsigned cnt = 0; Method *ms = class_copyMethodList(meta, &cnt); BOOL own = NO;
        for (unsigned j = 0; j < cnt; j++) if (ms[j] == m) own = YES;
        free(ms);
        if (!own) continue;
        method_setImplementation(m, t[i].imp); n++;
    }
    fprintf(stderr, "frostline-ext-registry hooked %s methods=%d\n", label, n);
}

static void frostline_ext_try_hook(void) {
    if (atomic_load(&frostline_ext_hooked)) return;
    Class ex = objc_getClass("EXConcreteExtension"), ns = objc_getClass("NSExtension");
    if (!ex || !ns) return;
    int expected = 0;
    if (!atomic_compare_exchange_strong(&frostline_ext_hooked, &expected, 1)) return;
    frostline_ext_hook_class(ns, "NSExtension");
    frostline_ext_hook_class(ex, "EXConcreteExtension");
    frostline_exq_hook();
}

static void frostline_ext_image(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    if (atomic_load(&frostline_ext_hooked)) return;
    const char *name = fl_image_install_name(mh);
    if (!name || strcmp(name, "/System/Library/Frameworks/ExtensionFoundation.framework/ExtensionFoundation")) return;
    dispatch_async(dispatch_get_main_queue(), ^{ frostline_ext_try_hook(); });
}

__attribute__((constructor)) static void frostline_ext_ctor(void) {
    const char *v = getenv("LINUX_UI_OBSERVER_EXTENSION_REGISTRY");
    if (!v || strcmp(v, "1")) return;
    _dyld_register_func_for_add_image(frostline_ext_image);
    dispatch_async(dispatch_get_main_queue(), ^{ frostline_ext_try_hook(); });
    // build ahead of the first query, off the main thread (the scan is the cost; queries then only match)
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ (void)frostline_ext_all(); });
}
