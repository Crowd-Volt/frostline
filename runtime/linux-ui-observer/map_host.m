// lab 2 (P111): host-rendered map fallback for MapLibre iOS (app-agnostic).
//
// LABEL: "host-rendered map fallback". This is NOT native MapLibre Metal rendering.
//
// When an app's MapLibre has no Metal device (MTLCreateSystemDefaultDevice() == nil, as under Frostline), MLNMapView
// keeps everything except drawing: gestures, the mbgl camera/transform, annotations, the style objects and the
// delegate callbacks. This module, linked into the app-only LinuxUIObserver.dylib (run.py --map-host-render), keys only
// on MapLibre's own classes (MLNMapView, MLNStyle, MLNStyleLayer, MLNSource and their subclasses; never an app id):
//   - renders nothing through Metal: -[MLNMapView renderSync] is replaced (the selector and B16@0:8 encoding are
//     checked, not an image offset; lab 3's pinned nil-Metal guard is superseded if it was installed first). The
//     replacement keeps the genuine non-drawing work: needsDisplayRefresh, updateViewsWithCurrentUpdateParameters
//     (annotation views, user puck, callouts), processPendingBlocks, then pumps -triggerRepaint while the camera moves
//     (mbgl advances animated transitions only on frame completion, which never happens without a renderer);
//   - gives the map's rendering slot (the render view's layer, below the annotation container) a plain CALayer whose
//     contents are the host-rendered image;
//   - sends the live style (MLNStyle.styleJSON, or styleURL) and later runtime mutations (sources/layers added or
//     removed, layer properties set, shape data changed), serialized through MapLibre's public ObjC API, plus the
//     camera (geometric-centre coordinate, zoom, bearing, pitch, viewport, pixel ratio) to the host daemon over a
//     localhost UDP socket; frames come back as BGRA files in /frames;
//   - reprojects the last image (translate/scale/rotate) for the camera that has moved since it was rendered.
// Opt-out: frostline up --map-fallback off. No fake Metal device is created.
#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <arpa/inet.h>
#include <dlfcn.h>
#include <math.h>
#include <netinet/in.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

typedef struct { double latitude, longitude; } MHCoord;   // CLLocationCoordinate2D layout

static int mh_sock = -1;
static struct sockaddr_in mh_daemon;
static atomic_int mh_logs;
static NSMutableDictionary<NSString *, NSValue *> *mh_views;   // map id -> nonretained MLNMapView (main thread)
static unsigned long long mh_style_dirty;                        // bumped by every mirrored style mutation (main thread)
static NSMutableSet<NSString *> *mh_dirty_layers, *mh_dirty_sources;
static NSString *mh_version = @"?";
static BOOL mh_events = YES;

#define MHLOG(...) do { if (atomic_fetch_add(&mh_logs, 1) < 600) { fprintf(stderr, "frostline-map-host " __VA_ARGS__); fputc('\n', stderr); } } while (0)

static double mh_wall_ms(void) { struct timeval tv; gettimeofday(&tv, NULL); return tv.tv_sec * 1000.0 + tv.tv_usec / 1000.0; }

static void mh_send(NSDictionary *o) {
    if (mh_sock < 0) return;
    NSData *d = [NSJSONSerialization dataWithJSONObject:o options:0 error:NULL];
    if (d && d.length < 60000) sendto(mh_sock, d.bytes, d.length, 0, (struct sockaddr *)&mh_daemon, sizeof mh_daemon);
}

// ---------------------------------------------------------------------------------------------------------------
// per-map state
@interface FrostlineMapHostState : NSObject
@property (nonatomic, copy) NSString *mapId;
@property (nonatomic, strong) CALayer *layer;
@property (nonatomic, assign) void *style;                 // identity of the MLNStyle last sent
@property (nonatomic, assign) unsigned styleGen;
@property (nonatomic, strong) NSSet<NSString *> *baseLayers, *baseSources;
@property (nonatomic, assign) unsigned long long dirtySeen;
@property (nonatomic, assign) int seq, unchanged, framesShown;
@property (nonatomic, assign) double lon, lat, zoom, bearing, pitch, w, h, ratio;          // last camera sent
@property (nonatomic, assign) double rLon, rLat, rZoom, rBearing, rPitch;                   // camera of the image shown
@property (nonatomic, assign) BOOL hasImage, loadedSent, idleSent, pumpQueued, tickQueued, inTransition;
@property (nonatomic, assign) double transitionStart;   // wall ms of the last cameraWillChange
@property (nonatomic, strong) NSMutableDictionary<NSNumber *, NSNumber *> *sentAt;         // seq -> wall ms
@property (nonatomic, assign) double lastMoveWall;
@end
@implementation FrostlineMapHostState
@end

static FrostlineMapHostState *mh_state(UIView *v) {
    static char key;
    FrostlineMapHostState *st = objc_getAssociatedObject(v, &key);
    if (!st) {
        st = [FrostlineMapHostState new];
        st.mapId = [NSString stringWithFormat:@"m%lx", (unsigned long)(((uintptr_t)(__bridge void *)v) & 0xffffffffffUL)];
        st.sentAt = [NSMutableDictionary dictionary];
        st.seq = 0; st.zoom = NAN;
        objc_setAssociatedObject(v, &key, st, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        mh_views[st.mapId] = [NSValue valueWithNonretainedObject:v];
        MHLOG("map %s attached class=%s", st.mapId.UTF8String, class_getName(object_getClass(v)));
    }
    return st;
}

// ---------------------------------------------------------------------------------------------------------------
// style serialization (MapLibre public ObjC API -> style spec JSON)
static NSString *mh_layer_type(id layer) {
    static NSDictionary *t;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        t = @{@"MLNFillStyleLayer": @"fill", @"MLNLineStyleLayer": @"line", @"MLNSymbolStyleLayer": @"symbol",
              @"MLNCircleStyleLayer": @"circle", @"MLNHeatmapStyleLayer": @"heatmap", @"MLNFillExtrusionStyleLayer": @"fill-extrusion",
              @"MLNRasterStyleLayer": @"raster", @"MLNHillshadeStyleLayer": @"hillshade", @"MLNColorReliefStyleLayer": @"color-relief",
              @"MLNBackgroundStyleLayer": @"background"};
    });
    for (Class c = object_getClass(layer); c; c = class_getSuperclass(c)) {
        NSString *n = t[@(class_getName(c))];
        if (n) return n;
    }
    return nil;
}

static id mh_enum_json(id v, const char *enums) {
    if ([v isKindOfClass:[NSArray class]]) {
        NSMutableArray *a = [NSMutableArray array];
        for (id x in (NSArray *)v) { id j = mh_enum_json(x, enums); if (!j) return nil; [a addObject:j]; }
        return a;
    }
    if ([v isKindOfClass:[NSString class]]) return v;
    if ([v isKindOfClass:[NSValue class]] && ![v isKindOfClass:[NSNumber class]]) {
        NSUInteger size = 0; NSGetSizeAndAlignment([v objCType], &size, NULL);
        if (size == 0 || size > 8) return nil;
        unsigned long long raw = 0; [(NSValue *)v getValue:&raw size:size];
        NSArray *names = [@(enums) componentsSeparatedByString:@"|"];
        return raw < names.count ? names[raw] : nil;
    }
    if ([v isKindOfClass:[NSNumber class]]) {
        NSArray *names = [@(enums) componentsSeparatedByString:@"|"];
        unsigned long long raw = [v unsignedLongLongValue];
        return raw < names.count ? names[raw] : nil;
    }
    return nil;
}

static id mh_expr_json(NSExpression *e, const char *enums) {
    if (![e isKindOfClass:[NSExpression class]]) return nil;
    @try {
        if (e.expressionType == NSConstantValueExpressionType) {
            id v = e.constantValue;
            if (!v || v == [NSNull null]) return nil;
            if (enums && *enums) return mh_enum_json(v, enums);
        }
        id j = [e valueForKey:@"mgl_jsonExpressionObject"];
        if (j && [NSJSONSerialization isValidJSONObject:@[j]]) return j;
    } @catch (NSException *x) {
    }
    return nil;
}

#include "map_host_props.h"

static NSDictionary *mh_layer_json(id layer) {
    NSString *type = mh_layer_type(layer);
    NSString *ident = [layer valueForKey:@"identifier"];
    if (!type || !ident) return nil;
    NSMutableDictionary *o = [@{@"id": ident, @"type": type} mutableCopy];
    NSMutableDictionary *paint = [NSMutableDictionary dictionary], *layout = [NSMutableDictionary dictionary];
    @try {
        if ([layer respondsToSelector:NSSelectorFromString(@"sourceIdentifier")]) {
            id s = [layer valueForKey:@"sourceIdentifier"]; if (s) o[@"source"] = s;
        }
        if ([layer respondsToSelector:NSSelectorFromString(@"sourceLayerIdentifier")]) {
            id s = [layer valueForKey:@"sourceLayerIdentifier"]; if (s) o[@"source-layer"] = s;
        }
        if ([layer respondsToSelector:NSSelectorFromString(@"predicate")]) {
            NSPredicate *p = [layer valueForKey:@"predicate"];
            id j = p ? [p valueForKey:@"mgl_jsonExpressionObject"] : nil;
            if (j && [NSJSONSerialization isValidJSONObject:@[j]]) o[@"filter"] = j;
        }
        float mn = [[layer valueForKey:@"minimumZoomLevel"] floatValue], mx = [[layer valueForKey:@"maximumZoomLevel"] floatValue];
        if (isfinite(mn) && mn > 0 && mn <= 24) o[@"minzoom"] = @(mn);
        if (isfinite(mx) && mx >= 0 && mx < 24) o[@"maxzoom"] = @(mx);
        if (![[layer valueForKey:@"visible"] boolValue]) layout[@"visibility"] = @"none";
    } @catch (NSException *x) {
        MHLOG("layer %s base keys: %s", ident.UTF8String, x.reason.UTF8String);
    }
    for (size_t i = 0; i < sizeof mh_props / sizeof mh_props[0]; i++) {
        const mh_prop *p = &mh_props[i];
        if (strcmp(p->type, type.UTF8String)) continue;
        id e = nil;
        @try { e = [layer valueForKey:@(p->key)]; } @catch (NSException *x) { continue; }
        id j = e ? mh_expr_json(e, p->enums) : nil;
        if (j) (strcmp(p->kind, "paint") ? layout : paint)[@(p->spec)] = j;
    }
    if (paint.count) o[@"paint"] = paint;
    if (layout.count) o[@"layout"] = layout;
    return o;
}

static NSString *mh_const(const char *sym) {
    NSString *__unsafe_unretained *p = (NSString *__unsafe_unretained *)dlsym(RTLD_DEFAULT, sym);
    return p ? *p : nil;
}
// Captures keyed by source identifier: -[MLNStyle sources] can return fresh wrappers without the ivars of the object the app made.
static NSMutableDictionary<NSString *, id> *mh_shapes;            // identifier -> MLNShape last given
static NSMutableDictionary<NSString *, NSDictionary *> *mh_caps;  // identifier -> {url | tiles, tileSize, options}
static void mh_cap_set(int shapes, id src, id v) {
    NSString *i = nil; @try { i = [src valueForKey:@"identifier"]; } @catch (NSException *x) {}
    if (!i) return;
    if (!mh_shapes) { mh_shapes = [NSMutableDictionary dictionary]; mh_caps = [NSMutableDictionary dictionary]; }
    NSMutableDictionary *d = shapes ? mh_shapes : mh_caps;
    if (v) d[i] = v; else [d removeObjectForKey:i];
}

static void mh_apply_options(NSMutableDictionary *o, NSDictionary *opts, BOOL shape) {
    if (![opts isKindOfClass:[NSDictionary class]]) return;
    NSDictionary *names = shape ? @{@"MLNShapeSourceOptionClustered": @"cluster", @"MLNShapeSourceOptionClusterRadius": @"clusterRadius",
        @"MLNShapeSourceOptionMaximumZoomLevelForClustering": @"clusterMaxZoom", @"MLNShapeSourceOptionMaximumZoomLevel": @"maxzoom",
        @"MLNShapeSourceOptionBuffer": @"buffer", @"MLNShapeSourceOptionSimplificationTolerance": @"tolerance",
        @"MLNShapeSourceOptionLineDistanceMetrics": @"lineMetrics", @"MLNShapeSourceOptionMinimumPointsToCluster": @"clusterMinPoints"}
      : @{@"MLNTileSourceOptionMinimumZoomLevel": @"minzoom", @"MLNTileSourceOptionMaximumZoomLevel": @"maxzoom",
        @"MLNTileSourceOptionTileSize": @"tileSize", @"MLNTileSourceOptionTileCoordinateSystem": @"scheme",
        @"MLNTileSourceOptionDEMEncoding": @"encoding"};
    for (NSString *sym in names) {
        NSString *k = mh_const(sym.UTF8String);
        id v = k ? opts[k] : nil;
        if (!v || ![v isKindOfClass:[NSNumber class]]) continue;
        NSString *spec = names[sym];
        if ([spec isEqual:@"scheme"]) o[spec] = [v intValue] == 1 ? @"tms" : @"xyz";
        else if ([spec isEqual:@"encoding"]) o[spec] = [v intValue] == 1 ? @"terrarium" : @"mapbox";
        else o[spec] = v;
    }
}

static NSDictionary *mh_source_json(id src) {
    NSString *sid = [src valueForKey:@"identifier"];
    NSDictionary *cap = sid ? mh_caps[sid] : nil;
    @try {
        if ([src isKindOfClass:NSClassFromString(@"MLNShapeSource")]) {
            NSMutableDictionary *o = [@{@"type": @"geojson"} mutableCopy];
            NSURL *u = [src valueForKey:@"URL"];
            if (u) o[@"data"] = u.absoluteString;
            else {
                id shape = sid ? mh_shapes[sid] : nil;
                if (!shape) { Ivar iv = class_getInstanceVariable(object_getClass(src), "_shape"); if (iv) shape = object_getIvar(src, iv); }
                if (!shape) shape = [src valueForKey:@"shape"];
                NSData *d = shape ? ((NSData * (*)(id, SEL, NSStringEncoding))objc_msgSend)(shape, NSSelectorFromString(@"geoJSONDataUsingEncoding:"), NSUTF8StringEncoding) : nil;
                id j = d ? [NSJSONSerialization JSONObjectWithData:d options:0 error:NULL] : nil;
                if (!j) MHLOG("source %s: no GeoJSON (shape %s, %lu bytes)", [[src valueForKey:@"identifier"] UTF8String],
                              shape ? class_getName(object_getClass(shape)) : "nil", (unsigned long)d.length);
                o[@"data"] = j ?: @{@"type": @"FeatureCollection", @"features": @[]};
            }
            mh_apply_options(o, cap[@"options"], YES);
            return o;
        }
        NSString *type = [src isKindOfClass:NSClassFromString(@"MLNRasterDEMSource")] ? @"raster-dem"
                       : [src isKindOfClass:NSClassFromString(@"MLNRasterTileSource")] ? @"raster"
                       : [src isKindOfClass:NSClassFromString(@"MLNVectorTileSource")] ? @"vector" : nil;
        if (!type || !cap) return nil;
        NSMutableDictionary *o = [@{@"type": type} mutableCopy];
        if (cap[@"url"]) o[@"url"] = cap[@"url"];
        if (cap[@"tiles"]) o[@"tiles"] = cap[@"tiles"];
        if (cap[@"tileSize"]) o[@"tileSize"] = cap[@"tileSize"];
        mh_apply_options(o, cap[@"options"], NO);
        return o;
    } @catch (NSException *x) {
        MHLOG("source serialize: %s", x.reason.UTF8String);
    }
    return nil;
}

// ---------------------------------------------------------------------------------------------------------------
// style mutation hooks (MLNStyle, MLNStyleLayer and MLNSource subclasses)
typedef struct { Class cls; SEL sel; IMP imp; } mh_orig;
static mh_orig mh_origs[2048];
static int mh_norig;
static IMP mh_find(id self, SEL sel) {
    for (Class c = object_getClass(self); c; c = class_getSuperclass(c))
        for (int i = 0; i < mh_norig; i++) if (mh_origs[i].cls == c && mh_origs[i].sel == sel) return mh_origs[i].imp;
    return NULL;
}
static void mh_mark(id self, SEL sel) {
    mh_style_dirty++;
    @try {
        if ([self isKindOfClass:NSClassFromString(@"MLNStyleLayer")]) { NSString *i = [self valueForKey:@"identifier"]; if (i) [mh_dirty_layers addObject:i]; }
        else if ([self isKindOfClass:NSClassFromString(@"MLNSource")]) { NSString *i = [self valueForKey:@"identifier"]; if (i) [mh_dirty_sources addObject:i]; }
    } @catch (NSException *x) {
    }
}
static void mh_set_obj(id self, SEL sel, id a) {
    ((void (*)(id, SEL, id))mh_find(self, sel))(self, sel, a);
    if (sel == @selector(setShape:)) {
        mh_cap_set(1, self, a);
        static int n; if (n++ < 8) MHLOG("setShape: captured on %s (%s)", class_getName(object_getClass(self)), a ? class_getName(object_getClass(a)) : "nil");
    }
    mh_mark(self, sel);
}
static void mh_set_bool(id self, SEL sel, BOOL a) { ((void (*)(id, SEL, BOOL))mh_find(self, sel))(self, sel, a); mh_mark(self, sel); }
static void mh_set_float(id self, SEL sel, float a) { ((void (*)(id, SEL, float))mh_find(self, sel))(self, sel, a); mh_mark(self, sel); }
static void mh_set_double(id self, SEL sel, double a) { ((void (*)(id, SEL, double))mh_find(self, sel))(self, sel, a); mh_mark(self, sel); }
static void mh_style_obj(id self, SEL sel, id a) { ((void (*)(id, SEL, id))mh_find(self, sel))(self, sel, a); mh_mark(self, sel); }
static void mh_style_obj2(id self, SEL sel, id a, id b) { ((void (*)(id, SEL, id, id))mh_find(self, sel))(self, sel, a, b); mh_mark(self, sel); }
static void mh_style_obj_idx(id self, SEL sel, id a, NSUInteger i) { ((void (*)(id, SEL, id, NSUInteger))mh_find(self, sel))(self, sel, a, i); mh_mark(self, sel); }
static BOOL mh_style_obj_err(id self, SEL sel, id a, NSError **e) { BOOL r = ((BOOL (*)(id, SEL, id, NSError **))mh_find(self, sel))(self, sel, a, e); mh_mark(self, sel); return r; }

static BOOL mh_hook(Class c, SEL sel, IMP imp, const char *enc) {
    Method m = class_getInstanceMethod(c, sel);
    if (!m || mh_norig >= 2048) return NO;
    if (enc && strcmp(method_getTypeEncoding(m), enc)) return NO;
    // only hook where the method is defined on c itself
    unsigned n = 0; Method *ms = class_copyMethodList(c, &n); BOOL own = NO;
    for (unsigned i = 0; i < n; i++) if (ms[i] == m) own = YES;
    free(ms);
    if (!own) return NO;
    mh_origs[mh_norig++] = (mh_orig){c, sel, method_setImplementation(m, imp)};
    return YES;
}

// source init captures
static id mh_init_url(id self, SEL sel, NSString *ident, NSURL *url) {
    id r = ((id (*)(id, SEL, id, id))mh_find(self, sel))(self, sel, ident, url);
    if (r && url) mh_cap_set(0, r, @{@"url": url.absoluteString});
    return r;
}
static id mh_init_url_size(id self, SEL sel, NSString *ident, NSURL *url, CGFloat size) {
    id r = ((id (*)(id, SEL, id, id, CGFloat))mh_find(self, sel))(self, sel, ident, url, size);
    if (r && url) mh_cap_set(0, r, @{@"url": url.absoluteString, @"tileSize": @(size)});
    return r;
}
static id mh_init_tiles(id self, SEL sel, NSString *ident, NSArray *tiles, NSDictionary *opts) {
    id r = ((id (*)(id, SEL, id, id, id))mh_find(self, sel))(self, sel, ident, tiles, opts);
    if (r) mh_cap_set(0, r, @{@"tiles": tiles ?: @[], @"options": opts ?: @{}});
    return r;
}
static id mh_init_shape(id self, SEL sel, NSString *ident, id shape, NSDictionary *opts) {
    id r = ((id (*)(id, SEL, id, id, id))mh_find(self, sel))(self, sel, ident, shape, opts);
    if (r && opts) mh_cap_set(0, r, @{@"options": opts});
    static int n; if (n++ < 8) MHLOG("%s on %s shape=%s", sel_getName(sel), class_getName(object_getClass(self)), shape ? class_getName(object_getClass(shape)) : "nil");
    if (r && shape && sel == NSSelectorFromString(@"initWithIdentifier:shape:options:"))
        mh_cap_set(1, r, shape);
    return r;
}

static int mh_install_style_hooks(void) {
    int n = 0;
    Class style = NSClassFromString(@"MLNStyle");
    if (style) {
        for (NSString *s in @[@"addSource:", @"removeSource:", @"addLayer:", @"removeLayer:", @"setImage:forName:", @"removeImageForName:"])
            n += s.length && [s componentsSeparatedByString:@":"].count == 3
                 ? mh_hook(style, NSSelectorFromString(s), (IMP)mh_style_obj2, "v32@0:8@16@24")
                 : mh_hook(style, NSSelectorFromString(s), (IMP)mh_style_obj, "v24@0:8@16");
        n += mh_hook(style, @selector(insertLayer:belowLayer:), (IMP)mh_style_obj2, "v32@0:8@16@24");
        n += mh_hook(style, @selector(insertLayer:aboveLayer:), (IMP)mh_style_obj2, "v32@0:8@16@24");
        n += mh_hook(style, @selector(insertLayer:atIndex:), (IMP)mh_style_obj_idx, "v32@0:8@16Q24");
        n += mh_hook(style, @selector(removeSource:error:), (IMP)mh_style_obj_err, "B32@0:8@16^@24");
    }
    // every setter of every MLNStyleLayer / MLNSource class MapLibre defines
    Class layerBase = NSClassFromString(@"MLNStyleLayer"), srcBase = NSClassFromString(@"MLNSource");
    Dl_info di = {0};
    if (!layerBase || !dladdr((__bridge void *)layerBase, &di)) return n;
    unsigned count = 0;
    const char **names = objc_copyClassNamesForImage(di.dli_fname, &count);
    for (unsigned i = 0; names && i < count; i++) {
        Class c = objc_getClass(names[i]);
        BOOL isLayer = NO, isSrc = NO;
        for (Class s = c; s; s = class_getSuperclass(s)) { if (s == layerBase) isLayer = YES; if (s == srcBase) isSrc = YES; }
        if (!isLayer && !isSrc) continue;
        unsigned mc = 0; Method *ms = class_copyMethodList(c, &mc);
        for (unsigned k = 0; k < mc; k++) {
            const char *sn = sel_getName(method_getName(ms[k])), *enc = method_getTypeEncoding(ms[k]);
            if (strncmp(sn, "set", 3) || sn[3] < 'A' || sn[3] > 'Z' || strchr(sn, ':') != sn + strlen(sn) - 1) continue;
            IMP imp = !strcmp(enc, "v24@0:8@16") ? (IMP)mh_set_obj : !strcmp(enc, "v20@0:8B16") ? (IMP)mh_set_bool
                    : !strcmp(enc, "v20@0:8f16") ? (IMP)mh_set_float : !strcmp(enc, "v24@0:8d16") ? (IMP)mh_set_double : NULL;
            if (imp && mh_norig < 2048) { mh_origs[mh_norig++] = (mh_orig){c, method_getName(ms[k]), method_setImplementation(ms[k], imp)}; n++; }
        }
        free(ms);
        if (isSrc) {
            n += mh_hook(c, NSSelectorFromString(@"initWithIdentifier:configurationURL:"), (IMP)mh_init_url, "@32@0:8@16@24");
            n += mh_hook(c, NSSelectorFromString(@"initWithIdentifier:configurationURL:tileSize:"), (IMP)mh_init_url_size, "@40@0:8@16@24d32");
            n += mh_hook(c, NSSelectorFromString(@"initWithIdentifier:tileURLTemplates:options:"), (IMP)mh_init_tiles, "@40@0:8@16@24@32");
            n += mh_hook(c, NSSelectorFromString(@"initWithIdentifier:shape:options:"), (IMP)mh_init_shape, "@40@0:8@16@24@32");
            n += mh_hook(c, NSSelectorFromString(@"initWithIdentifier:URL:options:"), (IMP)mh_init_shape, "@40@0:8@16@24@32");
        }
    }
    free(names);
    return n;
}

// ---------------------------------------------------------------------------------------------------------------
// style sync
static NSString *mh_write_frames(NSString *name, NSData *d) {
    NSString *p = [@"/frames" stringByAppendingPathComponent:name];
    return [d writeToFile:p atomically:YES] ? name : nil;
}

static void mh_sync_style(UIView *view, FrostlineMapHostState *st) {
    id style = [view valueForKey:@"style"];
    if (!style) return;
    if ((__bridge void *)style != st.style) {
        NSString *json = nil;
        @try { json = [style valueForKey:@"styleJSON"]; } @catch (NSException *x) {}
        st.styleGen++;
        NSMutableDictionary *msg = [@{@"t": @"style", @"map": st.mapId, @"gen": @(st.styleGen), @"ratio": @(st.ratio > 0 ? st.ratio : 1)} mutableCopy];
        NSSet *layers = [NSSet set], *sources = [NSSet set];
        NSData *d = json.length ? [json dataUsingEncoding:NSUTF8StringEncoding] : nil;
        NSDictionary *doc = d ? [NSJSONSerialization JSONObjectWithData:d options:0 error:NULL] : nil;
        if ([doc isKindOfClass:[NSDictionary class]]) {
            NSString *name = [NSString stringWithFormat:@"frostline-maphost-style-%@-%u.json", st.mapId, st.styleGen];
            if (!mh_write_frames(name, d)) { MHLOG("style write failed"); return; }
            msg[@"file"] = name;
            NSMutableSet *ls = [NSMutableSet set];
            for (NSDictionary *l in doc[@"layers"]) if ([l isKindOfClass:[NSDictionary class]] && l[@"id"]) [ls addObject:l[@"id"]];
            layers = ls; sources = [NSSet setWithArray:[doc[@"sources"] allKeys] ?: @[]];
        } else {
            NSURL *u = [view valueForKey:@"styleURL"];
            if (!u) return;
            msg[@"url"] = u.absoluteString;
        }
        st.style = (__bridge void *)style;
        st.baseLayers = layers; st.baseSources = sources;
        [mh_dirty_layers removeAllObjects]; [mh_dirty_sources removeAllObjects];
        st.dirtySeen = mh_style_dirty - 1;   // always send the first patch (runtime layers added before this point)
        st.loadedSent = NO; st.idleSent = NO;
        mh_send(msg);
        MHLOG("map %s style gen=%u %s bytes=%lu layers=%lu sources=%lu", st.mapId.UTF8String, st.styleGen,
              msg[@"file"] ? "json" : "url", (unsigned long)json.length, (unsigned long)layers.count, (unsigned long)sources.count);
    }
    if (st.dirtySeen == mh_style_dirty) return;
    st.dirtySeen = mh_style_dirty;
    NSMutableArray *order = [NSMutableArray array];
    NSMutableDictionary *lj = [NSMutableDictionary dictionary], *sj = [NSMutableDictionary dictionary];
    NSArray *layers = nil; NSSet *sources = nil;
    @try { layers = [style valueForKey:@"layers"]; sources = [style valueForKey:@"sources"]; } @catch (NSException *x) { return; }
    for (id l in layers) {
        NSString *i = [l valueForKey:@"identifier"];
        if (!i) continue;
        [order addObject:i];
        if ([i hasPrefix:@"org.maplibre.annotations"]) continue;   // MapLibre's internal annotation layers (not mirrored)
        if (![st.baseLayers containsObject:i] || [mh_dirty_layers containsObject:i]) {
            NSDictionary *j = mh_layer_json(l);
            if (j) lj[i] = j; else MHLOG("layer %s (%s) not serializable", i.UTF8String, class_getName(object_getClass(l)));
        }
    }
    NSMutableSet *present = [NSMutableSet set];
    for (id s in sources) {
        NSString *i = [s valueForKey:@"identifier"];
        if (!i) continue;
        [present addObject:i];
        if (![st.baseSources containsObject:i] || [mh_dirty_sources containsObject:i]) {
            NSDictionary *j = mh_source_json(s);
            if (j) sj[i] = j;
            else if (![i isEqual:@"org.maplibre.annotations"]) MHLOG("source %s (%s) not serializable", i.UTF8String, class_getName(object_getClass(s)));
        }
    }
    NSMutableArray *removed = [NSMutableArray array];
    for (NSString *i in st.baseSources) if (![present containsObject:i]) [removed addObject:i];
    NSDictionary *patch = @{@"order": order, @"layers": lj, @"sources": sj, @"removedSources": removed};
    NSData *d = [NSJSONSerialization dataWithJSONObject:patch options:0 error:NULL];
    NSString *name = [NSString stringWithFormat:@"frostline-maphost-patch-%@-%u.json", st.mapId, st.styleGen];
    if (d && mh_write_frames(name, d)) {
        mh_send(@{@"t": @"patch", @"map": st.mapId, @"gen": @(st.styleGen), @"file": name});
        MHLOG("map %s patch layers=%lu serialized=%lu sources_serialized=%lu removed_sources=%lu bytes=%lu", st.mapId.UTF8String,
              (unsigned long)order.count, (unsigned long)lj.count, (unsigned long)sj.count, (unsigned long)removed.count, (unsigned long)d.length);
    }
}

// ---------------------------------------------------------------------------------------------------------------
// render slot + camera
static UIView *mh_render_view(UIView *map) {
    Class mtk = NSClassFromString(@"MTKView");
    for (UIView *v in map.subviews) if (mtk && [v isKindOfClass:mtk]) return v;
    return nil;
}

static void mh_ensure_layer(UIView *view, FrostlineMapHostState *st) {
    UIView *slot = mh_render_view(view) ?: view;
    if (!st.layer) {
        st.layer = [CALayer layer];
        st.layer.name = @"frostline.host-rendered-map-fallback";
        st.layer.contentsGravity = kCAGravityResize;
        st.layer.anchorPoint = CGPointMake(0.5, 0.5);
        st.layer.actions = @{@"contents": [NSNull null], @"position": [NSNull null], @"bounds": [NSNull null], @"transform": [NSNull null]};
        MHLOG("map %s render slot %s (layer at index 0, below the annotation container)", st.mapId.UTF8String, class_getName(object_getClass(slot)));
    }
    if (st.layer.superlayer != slot.layer) [slot.layer insertSublayer:st.layer atIndex:0];
    else if (slot.layer.sublayers.firstObject != st.layer) { [st.layer removeFromSuperlayer]; [slot.layer insertSublayer:st.layer atIndex:0]; }
}

static void mh_reproject(UIView *view, FrostlineMapHostState *st) {
    if (!st.hasImage) return;
    CGSize sz = view.bounds.size;
    MHCoord c = {st.rLat, st.rLon};
    CGPoint p = ((CGPoint (*)(id, SEL, MHCoord, id))objc_msgSend)(view, NSSelectorFromString(@"convertCoordinate:toPointToView:"), c, view);
    double s = pow(2.0, st.zoom - st.rZoom), a = (st.rBearing - st.bearing) * M_PI / 180.0;
    if (!isfinite(p.x) || !isfinite(p.y) || !isfinite(s)) return;
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    st.layer.bounds = CGRectMake(0, 0, sz.width, sz.height);
    st.layer.position = p;
    st.layer.transform = CATransform3DRotate(CATransform3DMakeScale(s, s, 1), a, 0, 0, 1);
    [CATransaction commit];
}

static void mh_tick(UIView *view);
static void mh_queue_tick(UIView *view) {
    FrostlineMapHostState *st = mh_state(view);
    if (st.tickQueued) return;
    st.tickQueued = YES;
    __unsafe_unretained UIView *v = view;
    NSString *ident = st.mapId;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (![mh_views[ident] nonretainedObjectValue]) return;
        mh_state(v).tickQueued = NO;
        mh_tick(v);
    });
}

static void mh_tick(UIView *view) {
    if (!view.window) return;
    FrostlineMapHostState *st = mh_state(view);
    mh_ensure_layer(view, st);
    CGSize sz = view.bounds.size;
    if (sz.width < 1 || sz.height < 1) return;
    st.ratio = view.window.screen.scale ?: 1;
    mh_sync_style(view, st);
    CGPoint mid = CGPointMake(sz.width / 2, sz.height / 2);
    MHCoord c = ((MHCoord (*)(id, SEL, CGPoint, id))objc_msgSend)(view, NSSelectorFromString(@"convertPoint:toCoordinateFromView:"), mid, view);
    double zoom = ((double (*)(id, SEL))objc_msgSend)(view, NSSelectorFromString(@"zoomLevel"));
    double bearing = ((double (*)(id, SEL))objc_msgSend)(view, NSSelectorFromString(@"direction"));
    id cam = [view valueForKey:@"camera"];
    double pitch = cam ? ((CGFloat (*)(id, SEL))objc_msgSend)(cam, NSSelectorFromString(@"pitch")) : 0;
    if (!isfinite(c.latitude) || !isfinite(c.longitude) || !isfinite(zoom)) return;
    BOOL moved = fabs(c.longitude - st.lon) > 1e-9 || fabs(c.latitude - st.lat) > 1e-9 || fabs(zoom - st.zoom) > 1e-6 ||
                 fabs(bearing - st.bearing) > 1e-4 || fabs(pitch - st.pitch) > 1e-4 || sz.width != st.w || sz.height != st.h || isnan(st.zoom);
    if (moved) {
        st.lon = c.longitude; st.lat = c.latitude; st.zoom = zoom; st.bearing = bearing; st.pitch = pitch; st.w = sz.width; st.h = sz.height;
        st.seq++; st.unchanged = 0; st.idleSent = NO;
        double now = mh_wall_ms();
        st.lastMoveWall = now;
        st.sentAt[@(st.seq)] = @(now);
        if (st.sentAt.count > 64) [st.sentAt removeObjectForKey:@(st.seq - 64)];
        mh_send(@{@"t": @"cam", @"map": st.mapId, @"seq": @(st.seq), @"lon": @(c.longitude), @"lat": @(c.latitude), @"zoom": @(zoom),
                  @"bearing": @(bearing), @"pitch": @(pitch), @"w": @(sz.width), @"h": @(sz.height), @"ratio": @(st.ratio), @"t0": @(now)});
        if (st.seq <= 3 || st.seq % 50 == 0) {
            UIEdgeInsets in = [[view valueForKey:@"contentInset"] UIEdgeInsetsValue];
            MHLOG("map %s cam seq=%d lon=%.5f lat=%.5f zoom=%.3f bearing=%.1f pitch=%.1f view=%.0fx%.0f@%.0f inset=%.0f,%.0f,%.0f,%.0f",
                  st.mapId.UTF8String, st.seq, c.longitude, c.latitude, zoom, bearing, pitch, sz.width, sz.height, st.ratio, in.top, in.left, in.bottom, in.right);
        }
        mh_reproject(view, st);
    }
    // transition pump: mbgl steps animated transitions in onUpdate, which normally follows every finished frame.
    // between cameraWillChangeAnimated: and cameraDidChangeAnimated: an mbgl transition is running; its first frames may not move
    // the camera (t = 0), so keep pumping while it is open (bounded at 15 s without a did-change).
    BOOL transition = st.inTransition && mh_wall_ms() - st.transitionStart < 15000;
    if ((moved || transition || ++st.unchanged < 3) && !st.pumpQueued) {
        st.pumpQueued = YES;
        __unsafe_unretained UIView *v = view;
        NSString *ident = st.mapId;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 16 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            if (![mh_views[ident] nonretainedObjectValue]) return;
            mh_state(v).pumpQueued = NO;
            ((void (*)(id, SEL))objc_msgSend)(v, NSSelectorFromString(@"triggerRepaint"));
        });
    }
}

// ---------------------------------------------------------------------------------------------------------------
// MLNMapView hooks
static IMP mh_orig_cam_is, mh_orig_cam_did, mh_orig_cam_will, mh_orig_layout, mh_orig_render;
static BOOL mh_render_sync(UIView *self, SEL _cmd) {
    static int once;
    if (!once++) MHLOG("renderSync replaced: no Metal renderer is called (host-rendered map fallback)");
    BOOL pending = [[self valueForKey:@"pendingCompletionBlocks"] count] > 0;
    BOOL needs = ((BOOL (*)(id, SEL))objc_msgSend)(self, NSSelectorFromString(@"needsDisplayRefresh"));
    if (!needs && !pending) return NO;
    ((void (*)(id, SEL, BOOL))objc_msgSend)(self, NSSelectorFromString(@"setNeedsDisplayRefresh:"), NO);
    BOOL dormant = ((BOOL (*)(id, SEL))objc_msgSend)(self, NSSelectorFromString(@"isDormant"));
    if (!dormant && needs) {
        ((void (*)(id, SEL))objc_msgSend)(self, NSSelectorFromString(@"updateViewsWithCurrentUpdateParameters"));
        mh_tick(self);
    }
    if (pending) ((void (*)(id, SEL))objc_msgSend)(self, NSSelectorFromString(@"processPendingBlocks"));
    return YES;
}
static void mh_cam_is(UIView *self, SEL _cmd) { ((void (*)(id, SEL))mh_orig_cam_is)(self, _cmd); mh_queue_tick(self); }
static void mh_cam_did(UIView *self, SEL _cmd, BOOL animated) {
    ((void (*)(id, SEL, BOOL))mh_orig_cam_did)(self, _cmd, animated);
    mh_state(self).inTransition = NO;
    mh_queue_tick(self);
}
static void mh_cam_will(UIView *self, SEL _cmd, BOOL animated) {
    ((void (*)(id, SEL, BOOL))mh_orig_cam_will)(self, _cmd, animated);
    FrostlineMapHostState *st = mh_state(self);
    st.inTransition = YES; st.transitionStart = mh_wall_ms(); st.unchanged = 0;
    mh_queue_tick(self);
}
static void mh_layout(UIView *self, SEL _cmd) {
    ((void (*)(id, SEL))mh_orig_layout)(self, _cmd);
    FrostlineMapHostState *st = mh_state(self);
    if (st.layer && !st.hasImage) st.layer.frame = self.bounds;
    mh_queue_tick(self);
}

// -[MLNMapView visibleAnnotationsInRect:] asks the renderer (queryPointAnnotations), which never rendered here, so annotation
// views would never be created. Equivalent without a renderer: annotations whose coordinate projects into the rect.
static IMP mh_orig_visible;
static NSArray *mh_visible(UIView *self, SEL _cmd, CGRect rect) {
    NSArray *all = [self valueForKey:@"annotations"];
    if (!all.count) return nil;
    NSMutableArray *out = [NSMutableArray array];
    Class multi = NSClassFromString(@"MLNMultiPoint");
    SEL conv = NSSelectorFromString(@"convertCoordinate:toPointToView:");
    for (id a in all) {
        if (multi && [a isKindOfClass:multi]) continue;
        if (![a respondsToSelector:NSSelectorFromString(@"coordinate")]) continue;
        MHCoord c = ((MHCoord (*)(id, SEL))objc_msgSend)(a, NSSelectorFromString(@"coordinate"));
        CGPoint p = ((CGPoint (*)(id, SEL, MHCoord, id))objc_msgSend)(self, conv, c, self);
        if (CGRectContainsPoint(rect, p)) [out addObject:a];
    }
    return out;
}

// Phase O: query the renderer that produced the fallback image, not iOS's absent Metal renderer.
// Dedicated connected socket: the frame receiver cannot consume this reply. No rendering pass is added.
static NSArray *mh_query(UIView *view, id geometry, NSSet *layers, NSPredicate *predicate) {
    FrostlineMapHostState *st = mh_state(view);
    if (!st.hasImage || mh_sock < 0) return @[];
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) return @[];
    struct timeval limit = {0, 150000};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
    if (connect(fd, (struct sockaddr *)&mh_daemon, sizeof mh_daemon)) { close(fd); return @[]; }
    NSString *qid = [[NSUUID UUID].UUIDString stringByReplacingOccurrencesOfString:@"-" withString:@""];
    NSMutableDictionary *options = [NSMutableDictionary dictionary];
    if (layers) options[@"layers"] = layers.allObjects;
    if (predicate) {
        @try { id f = [predicate valueForKey:@"mgl_jsonExpressionObject"]; if (!f) { close(fd); MHLOG("query predicate conversion returned nil"); return @[]; } options[@"filter"] = f; }
        @catch (NSException *x) { close(fd); MHLOG("query predicate conversion failed %s", x.reason.UTF8String); return @[]; }
    }
    NSDictionary *message = @{@"t":@"query", @"map":st.mapId, @"qid":qid, @"geometry":geometry, @"options":options};
    NSData *data = [NSJSONSerialization dataWithJSONObject:message options:0 error:NULL];
    if (!data || data.length >= 60000) { close(fd); return @[]; }
    double start = mh_wall_ms();
    send(fd, data.bytes, data.length, 0);
    char reply[4096]; ssize_t n = recv(fd, reply, sizeof reply, 0); close(fd);
    if (n <= 0) { MHLOG("query timed out (150 ms) map=%s", st.mapId.UTF8String); return @[]; }
    NSDictionary *r = [NSJSONSerialization JSONObjectWithData:[NSData dataWithBytes:reply length:n] options:0 error:NULL];
    if (![r isKindOfClass:NSDictionary.class]) return @[];
    NSString *file = r[@"file"];
    if (![r[@"qid"] isEqual:qid] || ![file isKindOfClass:NSString.class] || [file containsString:@"/"] || ![file hasPrefix:@"frostline-mapquery-"]) {
        MHLOG("query error %s", [[r description] UTF8String]); return @[];
    }
    NSString *path = [@"/frames" stringByAppendingPathComponent:file];
    NSDictionary *attrs = [[NSFileManager defaultManager] attributesOfItemAtPath:path error:NULL];
    NSData *features = [attrs[NSFileSize] unsignedLongLongValue] <= 8388608 ? [NSData dataWithContentsOfFile:path] : nil;
    unlink(path.fileSystemRepresentation);
    Class shape = NSClassFromString(@"MLNShape"); SEL parse = NSSelectorFromString(@"shapeWithData:encoding:error:");
    id collection = features && [shape respondsToSelector:parse] ? ((id (*)(id,SEL,id,NSStringEncoding,NSError **))objc_msgSend)(shape,parse,features,NSUTF8StringEncoding,NULL) : nil;
    NSArray *hits = [collection respondsToSelector:NSSelectorFromString(@"shapes")] ? [collection valueForKey:@"shapes"] : (collection ? @[collection] : @[]);
    MHLOG("query map=%s features=%lu ms=%.2f",st.mapId.UTF8String,(unsigned long)hits.count,mh_wall_ms()-start);
    return hits;
}
static NSArray *mh_query_point(UIView *v, SEL sel, CGPoint p, NSSet *layers, NSPredicate *predicate) {
    (void)sel; return mh_query(v,@[@(p.x),@(p.y)],layers,predicate);
}
static NSArray *mh_query_rect(UIView *v, SEL sel, CGRect r, NSSet *layers, NSPredicate *predicate) {
    (void)sel; return mh_query(v,@[@[@(CGRectGetMinX(r)),@(CGRectGetMinY(r))],@[@(CGRectGetMaxX(r)),@(CGRectGetMaxY(r))]],layers,predicate);
}

// frame receiver (background thread)
static void mh_frame(NSDictionary *m) {
    NSString *file = m[@"file"], *ident = m[@"map"];
    if (![file isKindOfClass:[NSString class]] || [file containsString:@"/"]) return;
    NSData *d = [NSData dataWithContentsOfFile:[@"/frames" stringByAppendingPathComponent:file]];
    if (d.length < 64 || memcmp(d.bytes, "FMH1", 4)) return;
    const uint8_t *b = d.bytes;
    uint32_t seq, w, h; float ratio; double cam[5];
    memcpy(&seq, b + 4, 4); memcpy(&w, b + 8, 4); memcpy(&h, b + 12, 4); memcpy(&ratio, b + 16, 4); memcpy(cam, b + 24, 40);
    if ((NSUInteger)w * h * 4 + 64 != d.length) return;
    CGDataProviderRef prov = CGDataProviderCreateWithCFData((__bridge CFDataRef)[d subdataWithRange:NSMakeRange(64, d.length - 64)]);
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGImageRef img = CGImageCreate(w, h, 8, 32, w * 4, cs, kCGBitmapByteOrder32Little | kCGImageAlphaPremultipliedFirst, prov, NULL, false, kCGRenderingIntentDefault);
    CGColorSpaceRelease(cs); CGDataProviderRelease(prov);
    if (!img) return;
    double renderMs = [m[@"renderMs"] doubleValue], rx = mh_wall_ms();
    double c0 = cam[0], c1 = cam[1], c2 = cam[2], c3 = cam[3], c4 = cam[4];
    dispatch_async(dispatch_get_main_queue(), ^{
        UIView *view = [mh_views[ident] nonretainedObjectValue];
        if (!view) { CGImageRelease(img); return; }
        FrostlineMapHostState *st = mh_state(view);
        [CATransaction begin]; [CATransaction setDisableActions:YES];
        st.layer.contents = (__bridge id)img;
        st.layer.contentsScale = ratio;
        [CATransaction commit];
        CGImageRelease(img);
        st.rLon = c0; st.rLat = c1; st.rZoom = c2; st.rBearing = c3; st.rPitch = c4;
        st.hasImage = YES; st.framesShown++;
        mh_reproject(view, st);
        double now = mh_wall_ms(), sent = [st.sentAt[@(seq)] doubleValue];
        static int lat_logs;
        if (lat_logs++ < 4000)
            fprintf(stderr, "frostline-map-host frame map=%s seq=%u latest=%d cam_to_shown_ms=%.1f render_ms=%.1f main_wait_ms=%.1f wall=%.1f\n",
                    ident.UTF8String, seq, st.seq, sent > 0 ? now - sent : -1, renderMs, now - rx, now);
        if (mh_events && !st.loadedSent) {
            // mbgl order (Map::Impl::onDidFinishRenderingMap): didFinishRenderingMap(Full), then didFinishLoadingMap, once per style load.
            // The host frame is a still render (every tile and glyph loaded), i.e. a fully rendered map.
            st.loadedSent = YES;
            SEL full = NSSelectorFromString(@"mapViewDidFinishRenderingMapFullyRendered:"), loaded = NSSelectorFromString(@"mapViewDidFinishLoadingMap");
            Method fm = class_getInstanceMethod(object_getClass(view), full), lm = class_getInstanceMethod(object_getClass(view), loaded);
            if (fm && !strcmp(method_getTypeEncoding(fm), "v20@0:8B16")) ((void (*)(id, SEL, BOOL))objc_msgSend)(view, full, YES);
            if (lm && !strcmp(method_getTypeEncoding(lm), "v16@0:8")) ((void (*)(id, SEL))objc_msgSend)(view, loaded);
            MHLOG("map %s first host frame of style gen %u: forwarded%s%s", ident.UTF8String, st.styleGen,
                  fm ? " mapViewDidFinishRenderingMapFullyRendered:YES" : "", lm ? " mapViewDidFinishLoadingMap" : "");
        }
        if (mh_events && (int)seq == st.seq && !st.idleSent && [view respondsToSelector:NSSelectorFromString(@"mapViewDidBecomeIdle")]) {
            st.idleSent = YES;
            ((void (*)(id, SEL))objc_msgSend)(view, NSSelectorFromString(@"mapViewDidBecomeIdle"));
        }
    });
}

static void *mh_receiver(void *arg) {
    (void)arg;
    char buf[65536];
    for (;;) {
        ssize_t n = recv(mh_sock, buf, sizeof buf - 1, 0);
        if (n <= 0) { if (n < 0) usleep(100000); continue; }
        @autoreleasepool {
            NSDictionary *m = [NSJSONSerialization JSONObjectWithData:[NSData dataWithBytes:buf length:n] options:0 error:NULL];
            if (![m isKindOfClass:[NSDictionary class]]) continue;
            NSString *t = m[@"t"];
            if ([t isEqual:@"frame"]) mh_frame(m);
            else if ([t isEqual:@"hello"]) MHLOG("daemon hello ok=%d renderer=%s", [m[@"ok"] intValue], [[m[@"renderer"] description] UTF8String]);
            else if ([t isEqual:@"error"]) MHLOG("daemon error map=%s seq=%d %s", [m[@"map"] UTF8String], [m[@"seq"] intValue], [[m[@"msg"] description] UTF8String]);
        }
    }
    return NULL;
}

static BOOL mh_check(Class c, const char *sel, const char *enc) {
    Method m = class_getInstanceMethod(c, sel_registerName(sel));
    if (!m) { MHLOG("refused: MLNMapView lacks %s", sel); return NO; }
    if (enc && strcmp(method_getTypeEncoding(m), enc)) { MHLOG("refused: %s encoding %s (want %s)", sel, method_getTypeEncoding(m), enc); return NO; }
    return YES;
}

static void mh_install(void) {
    Class cls = objc_getClass("MLNMapView");
    if (!cls) { MHLOG("no MapLibre (MLNMapView absent): inactive"); return; }
    NSBundle *b = [NSBundle bundleForClass:cls];
    mh_version = [b objectForInfoDictionaryKey:@"CFBundleShortVersionString"] ?: @"?";
    id (*device)(void) = dlsym(RTLD_DEFAULT, "MTLCreateSystemDefaultDevice");
    id dev = device ? device() : nil;
    if (dev) { MHLOG("MapLibre %s has a Metal device: inactive (native rendering)", mh_version.UTF8String); return; }
    const char *port = getenv("LINUX_UI_OBSERVER_MAP_HOST_PORT");
    mh_events = !getenv("LINUX_UI_OBSERVER_MAP_HOST_NO_EVENTS");
    // MapLibre iOS 6.x selectors this module relies on (MEASURED present in 6.25.0)
    if (!mh_check(cls, "renderSync", "B16@0:8") || !mh_check(cls, "needsDisplayRefresh", "B16@0:8") ||
        !mh_check(cls, "setNeedsDisplayRefresh:", "v20@0:8B16") || !mh_check(cls, "updateViewsWithCurrentUpdateParameters", "v16@0:8") ||
        !mh_check(cls, "processPendingBlocks", "v16@0:8") || !mh_check(cls, "pendingCompletionBlocks", NULL) || !mh_check(cls, "isDormant", "B16@0:8") ||
        !mh_check(cls, "triggerRepaint", "v16@0:8") || !mh_check(cls, "cameraIsChanging", "v16@0:8") ||
        !mh_check(cls, "cameraDidChangeAnimated:", "v20@0:8B16") || !mh_check(cls, "cameraWillChangeAnimated:", "v20@0:8B16") || !mh_check(cls, "zoomLevel", "d16@0:8") || !mh_check(cls, "direction", "d16@0:8") ||
        !mh_check(cls, "convertPoint:toCoordinateFromView:", NULL) || !mh_check(cls, "convertCoordinate:toPointToView:", NULL) ||
        !mh_check(cls, "style", "@16@0:8") || !mh_check(cls, "layoutSubviews", "v16@0:8")) {
        MHLOG("MapLibre %s: unsupported selector set; map stays blank", mh_version.UTF8String);
        return;
    }
    Method r = class_getInstanceMethod(cls, @selector(renderSync));
    Dl_info di = {0}, mi = {0};
    dladdr((void *)method_getImplementation(r), &di); dladdr((__bridge void *)cls, &mi);
    BOOL superseded = di.dli_fbase && mi.dli_fbase && di.dli_fbase != mi.dli_fbase;
    mh_orig_render = method_setImplementation(r, (IMP)mh_render_sync);
    mh_orig_cam_is = method_setImplementation(class_getInstanceMethod(cls, @selector(cameraIsChanging)), (IMP)mh_cam_is);
    mh_orig_cam_did = method_setImplementation(class_getInstanceMethod(cls, NSSelectorFromString(@"cameraDidChangeAnimated:")), (IMP)mh_cam_did);
    mh_orig_cam_will = method_setImplementation(class_getInstanceMethod(cls, NSSelectorFromString(@"cameraWillChangeAnimated:")), (IMP)mh_cam_will);
    Method lay = class_getInstanceMethod(cls, @selector(layoutSubviews));
    unsigned n = 0; Method *ms = class_copyMethodList(cls, &n); BOOL own = NO;
    for (unsigned i = 0; i < n; i++) if (ms[i] == lay) own = YES;
    free(ms);
    if (own) mh_orig_layout = method_setImplementation(lay, (IMP)mh_layout);
    else { mh_orig_layout = method_getImplementation(lay); class_addMethod(cls, @selector(layoutSubviews), (IMP)mh_layout, "v16@0:8"); }
    const char *qp = "visibleFeaturesAtPoint:inStyleLayersWithIdentifiers:predicate:";
    const char *qr = "visibleFeaturesInRect:inStyleLayersWithIdentifiers:predicate:";
    if (mh_check(cls, qp, "@48@0:8{CGPoint=dd}16@32@40"))
        method_setImplementation(class_getInstanceMethod(cls, sel_registerName(qp)), (IMP)mh_query_point);
    if (mh_check(cls, qr, "@64@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16@48@56"))
        method_setImplementation(class_getInstanceMethod(cls, sel_registerName(qr)), (IMP)mh_query_rect);
    Method vis = class_getInstanceMethod(cls, NSSelectorFromString(@"visibleAnnotationsInRect:"));
    if (vis && !strcmp(method_getTypeEncoding(vis), "@48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16")) mh_orig_visible = method_setImplementation(vis, (IMP)mh_visible);
    else MHLOG("visibleAnnotationsInRect: not replaced (%s): annotation views need the renderer", vis ? method_getTypeEncoding(vis) : "absent");
    mh_views = [NSMutableDictionary dictionary];
    mh_dirty_layers = [NSMutableSet set]; mh_dirty_sources = [NSMutableSet set];
    int hooks = mh_install_style_hooks();
    MHLOG("installed for MapLibre iOS %s (%s) renderSync %s; style mutation hooks=%d; label: host-rendered map fallback",
          mh_version.UTF8String, b.bundlePath.lastPathComponent.UTF8String, superseded ? "superseded the nil-Metal guard" : "replaced the genuine IMP", hooks);
    if (!port) { MHLOG("no LINUX_UI_OBSERVER_MAP_HOST_PORT: renderer gated, no host daemon"); return; }
    mh_sock = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in me = {0};
    me.sin_family = AF_INET; me.sin_addr.s_addr = htonl(INADDR_LOOPBACK); me.sin_port = 0;
    mh_daemon.sin_family = AF_INET; mh_daemon.sin_addr.s_addr = htonl(INADDR_LOOPBACK); mh_daemon.sin_port = htons((uint16_t)atoi(port));
    if (mh_sock < 0 || bind(mh_sock, (struct sockaddr *)&me, sizeof me)) { MHLOG("socket failed errno=%d", errno); mh_sock = -1; return; }
    pthread_t t; pthread_create(&t, NULL, mh_receiver, NULL); pthread_detach(t);
    mh_send(@{@"t": @"hello", @"version": mh_version, @"pid": @(getpid()), @"bundle": NSBundle.mainBundle.bundleIdentifier ?: @"?"});
}

__attribute__((constructor)) static void mh_start(void) {
    if (!getenv("LINUX_UI_OBSERVER_MAP_HOST")) return;
    // two main-queue hops: run after other inserted dylibs' main-queue installs (lab 3's nil-Metal guard)
    dispatch_async(dispatch_get_main_queue(), ^{ dispatch_async(dispatch_get_main_queue(), ^{ mh_install(); }); });
}
