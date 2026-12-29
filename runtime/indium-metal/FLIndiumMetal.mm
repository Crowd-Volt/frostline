// FLIndiumMetal: an app-scoped Metal device for Frostline over upstream Indium (0BSD) and Mesa lavapipe (MIT).
// lab 3 v41 (patch 0244), successor of the 0235 CPU prototype (FLSoftMetal.m), whose activation, selector reporter
// and CAMetalLayer presentation it keeps.
//
// * MTLCreateSystemDefaultDevice() / MTLCopyAllDevices() return this device in app images (not /System, /usr/lib)
//   and in the system frameworks that render an app's own content with Metal only (VectorKit, MKMapView's renderer;
//   CoreRE, RealityKit's engine; FROSTLINE_INDIUM_METAL_IMAGES, lab 3 v71/v76)
//   when the simulator's own driver yields none. Apple's Metal.framework stays loaded and keeps serving the runtime.
// * In WebKit's GPU helper (FROSTLINE_INDIUM_WEBGL=gpu-helper, set by the WebKit bridge for WebGL) it answers WebCore and ANGLE
//   only, through their own GOT slots, and does nothing else (fl_webgl_init, fl_webgl.h).
// * The ObjC objects are thin: they read Apple's own descriptor objects through public properties and forward to
//   Indium's C++ runtime, whose API mirrors Metal (enum values are Metal's own, so they cast directly).
// * Presentation: CAMetalLayer -nextDrawable is swizzled only for this device; a presented drawable is read back
//   once its last writer completed, copied into a pooled IOSurface and shown as that surface on a private sublayer.
//   FlutterMetalLayer (IOSurface front buffers) is turned off for this device so Flutter takes the CAMetalLayer path.
// * Every protocol selector that is not implemented answers 0/nil and is logged once (missing-API log);
//   FROSTLINE_INDIUM_TRACE=1 also logs the first call of every implemented selector (the coverage trace).
// Own code; no third-party or Apple source. FROSTLINE_INDIUM_METAL=0 disables everything.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <IOSurface/IOSurfaceRef.h>
#import <QuartzCore/QuartzCore.h>
#import <CoreGraphics/CoreGraphics.h>
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <libkern/OSCacheControl.h>
#include <CommonCrypto/CommonDigest.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach-o/nlist.h>
#include <sys/mman.h>
#include "fl_webgl.h"
#include "fl_constant_list.h"
#include "fl_alpha_format.h"
#include <atomic>
#include <string.h>
#include <stdio.h>
#include <unistd.h>
#include <fcntl.h>
#include <stdarg.h>
#include <thread>
#include <mutex>
#include <unordered_map>
#include <map>
#include <set>
#include <vector>
#include <string>
#include <algorithm>
#include <indium/indium.hpp>
#include <iridium/iridium.hpp>

struct fl_elf_head { void* (*dlopen)(const char*); int (*dlclose)(void*); void* (*dlsym)(void*, const char*); char* (*dlerror)(void); };
extern "C" fl_elf_head *fl_elfcalls_head __asm__("_fl_elfcalls");
extern "C" const void *_dyld_get_shared_cache_range(size_t *length);
#define FLLOG(...) do { fprintf(stderr, "FLIndiumMetal: " __VA_ARGS__); fputc('\n', stderr); } while (0)
// lab 3 v137 (census of fixed limits, "make them loud"): one line per cap hit, in the app's stderr (the run record), at the
// 1st hit and then at powers of two (`n` is the running total). Never subject to the syslog copy's 400-line cap.
//   frostline-limit-hit name=<id> lane=lab3 pid=<n> proc=<name> value=<n> limit=<n> real=<n|unbounded> action=<...> n=<count> t_us=<mono>
static void fl_limit_hit(std::atomic<unsigned long long> &hits, const char *name, unsigned long long value, unsigned long long limit,
                         const char *real, const char *action) {
    unsigned long long n = ++hits;
    if (n & (n - 1)) return;
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    fprintf(stderr, "frostline-limit-hit name=%s lane=lab3 pid=%d proc=%s value=%llu limit=%llu real=%s action=%s n=%llu t_us=%llu\n",
            name, (int)getpid(), getprogname() ?: "?", value, limit, real, action, n,
            (unsigned long long)ts.tv_sec * 1000000ULL + (unsigned long long)ts.tv_nsec / 1000ULL);
}

static int fl_scope_all = 0, fl_trace = 0, fl_syslog_copy = 0, fl_layer_on = 0;
static int fl_webgl_mode = 0;   // 1: WebKit's GPU helper, WebGL (fl_webgl_init)
static void fl_webgl_refuse(const char *what, const char *detail);
// lab 3 v77 (L3-0392, diagnostic): FROSTLINE_INDIUM_PASSLOG=<host file in the app's run folder> waits until that file exists,
// then logs the next FROSTLINE_INDIUM_PASSLOG_N (default 400) lines: every command buffer, render pass (targets, actions,
// clear colours, pipelines with their blend state, fragment textures, draw counts), blit and new texture. Off when unset.
static const char *fl_plog_path; static std::atomic<long> fl_plog_left{400}; static std::atomic<int> fl_plog_state{0};
// lab 3 v136: a pass's draw sequence stops at FROSTLINE_INDIUM_PASSLOG_SEQ characters (default 5000). MapLibre draws its
// labels last, so every main-map pass was cut before them; raise it (e.g. 200000) to see a whole map pass.
static NSUInteger fl_plog_seq = 5000;
static bool fl_plog(void) {
    if (!fl_plog_path) return false;
    int st = fl_plog_state.load();
    if (st == 2) return false;
    // the trigger is a host path: checked with the host libc's access() (Darwin's would see the prefix)
    static int (*hacc)(const char *, int) = nullptr; static dispatch_once_t once;
    dispatch_once(&once, ^{ fl_elf_head *ec = fl_elfcalls_head; void *c = ec ? ec->dlopen("libc.so.6") : nullptr; if (c) hacc = (int (*)(const char *, int))ec->dlsym(c, "access"); });
    if (st == 0) { if (!hacc || hacc(fl_plog_path, 0) != 0) return false; int z = 0; if (fl_plog_state.compare_exchange_strong(z, 1)) fprintf(stderr, "FLIndiumMetal: passlog: start\n"); }
    return fl_plog_state.load() == 1;
}
static void fl_plog_line(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void fl_plog_line(const char *fmt, ...) {
    if (fl_plog_state.load() != 1) return;
    if (--fl_plog_left < 0) { int one = 1; if (fl_plog_state.compare_exchange_strong(one, 2)) fprintf(stderr, "FLIndiumMetal: passlog: end\n"); return; }
    // sized to the line (a pass seq can be raised past 6 KB with FROSTLINE_INDIUM_PASSLOG_SEQ)
    char sb[6144], *b = sb; va_list ap, aq; va_start(ap, fmt); va_copy(aq, ap); int n = vsnprintf(sb, sizeof sb, fmt, ap); va_end(ap);
    if (n >= (int)sizeof sb && (b = (char *)malloc((size_t)n + 1))) vsnprintf(b, (size_t)n + 1, fmt, aq); else if (!b) b = sb;
    va_end(aq);
    fprintf(stderr, "FLIndiumMetal: plog %s\n", b);
    if (b != sb) free(b);
}
// lab 3 v43 (L3-0252): drawables are linear shared textures that CoreGraphics reads in place (no blit, no copy);
// FROSTLINE_INDIUM_PRESENT=readback keeps v41's private drawable + per-frame readback. FROSTLINE_INDIUM_FRAMESTATS=1
// logs present-interval percentiles and per-stage times every 128 frames (=N: every N frames).
static int fl_present_readback = 0, fl_framestats = 0;
static std::atomic<long> fl_draws{0}, fl_frames{0}, fl_cb_n{0};
static std::atomic<double> fl_cb_ms{0};
static double fl_now_ms(void) { return CACurrentMediaTime() * 1000.0; }
#include "fl_dag.h"
// np1 wait-still: first-frame Metal work this process has started and not shown yet (fl_render_pending.h). Published for the host
// in the display's frames folder, next to the compositor's animation-pending: `frostline wait --still` does not call a screen
// still while it is 1 or while its episode count moves. Written only when the record changes (episodes, not frames).
#include "fl_render_pending.h"
static std::mutex fl_rp_m;
static struct fl_rp fl_rp_state = { 0, 0, 0, -1e300 };
static void fl_rp_publish_locked(void) {
    char buf[48], tmp[64]; int n = fl_rp_format(&fl_rp_state, buf, sizeof buf);
    snprintf(tmp, sizeof tmp, "/frames/render-pending.%d.tmp", (int)getpid());
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0) return;   // no frames folder (not a device display): nobody reads the record
    ssize_t w = write(fd, buf, (size_t)n); close(fd);
    if (w != n || rename(tmp, "/frames/render-pending") != 0) unlink(tmp);
}
static void fl_rp_begin_work(void) { std::lock_guard<std::mutex> g(fl_rp_m); if (fl_rp_begin(&fl_rp_state, fl_now_ms())) fl_rp_publish_locked(); }
static void fl_rp_end_work(void) { std::lock_guard<std::mutex> g(fl_rp_m); if (fl_rp_end(&fl_rp_state)) fl_rp_publish_locked(); }
static void fl_rp_frame_shown(void) { std::lock_guard<std::mutex> g(fl_rp_m); if (fl_rp_shown(&fl_rp_state, fl_now_ms())) fl_rp_publish_locked(); }
struct FLRenderWork { FLRenderWork() { fl_rp_begin_work(); } ~FLRenderWork() { fl_rp_end_work(); } };   // a compile or a pipeline build
static int fl_cache_last;   // lab 3 v51: the newLibrary log's translation-cache state (0 off, 1 hit, 2 stored, 3 not stored); set under Iridium's translation lock (L3-0348)

// ---------------------------------------------------------------------------------------------------------------
// Selector reporter (0235) plus the implemented-selector trace.
static NSMutableSet *fl_logged;
static void fl_note(const char *kind, Class c, SEL s) {
    NSString *key = [NSString stringWithFormat:@"%s -[%@ %@]", kind, NSStringFromClass(c), NSStringFromSelector(s)];
    @synchronized ([NSObject class]) {
        if (!fl_logged) fl_logged = [NSMutableSet set];
        if ([fl_logged containsObject:key]) return;
        [fl_logged addObject:key];
    }
    FLLOG("%s", key.UTF8String);
}
#define FLHIT() do { if (fl_trace) fl_note("called", [self class], _cmd); } while (0)

static struct objc_method_description fl_find_desc(Protocol *p, SEL s, int depth) {
    struct objc_method_description d = {0};
    if (!p || depth > 8) return d;
    for (int req = 1; req >= 0; req--)
        for (int inst = 1; inst >= 0; inst--) { d = protocol_getMethodDescription(p, s, req, inst); if (d.name) return d; }
    unsigned n = 0; Protocol * __unsafe_unretained *ps = protocol_copyProtocolList(p, &n);
    for (unsigned i = 0; i < n && !d.name; i++) d = fl_find_desc(ps[i], s, depth + 1);
    free(ps);
    return d;
}

@interface FLIObject : NSObject
@property (copy) NSString *label;
@end
@implementation FLIObject
+ (Protocol *)fl_protocol { return nil; }
// lab 3 v61 L3-0333: a REQUIRED method of the object's protocol that is not implemented now exists (class_addMethod with
// _objc_msgForward, so it still answers 0/nil through forwardInvocation: and the missing-API log). Callers that check a
// method's presence before sending it (objc2's debug message check in Rust: wgpu stopped with "invalid message send to
// -[FLIDevice supportsVertexAmplificationCount:]: method not found") reach the 0 answer instead of panicking. Optional
// methods are not added: respondsToSelector: on them keeps its meaning for the apps that choose a path by it.
+ (BOOL)resolveInstanceMethod:(SEL)s {
    Protocol *p = [self fl_protocol];
    if (p && !getenv("FROSTLINE_INDIUM_NO_RESOLVE")) {
        struct objc_method_description d = protocol_getMethodDescription(p, s, YES, YES);
        if (!d.name) {
            unsigned n = 0; Protocol * __unsafe_unretained *ps = protocol_copyProtocolList(p, &n);
            for (unsigned i = 0; i < n && !d.name; i++) d = protocol_getMethodDescription(ps[i], s, YES, YES);
            free(ps);
        }
        if (d.name && d.types && class_addMethod(self, s, _objc_msgForward, d.types)) return YES;
    }
    return [super resolveInstanceMethod:s];
}
- (NSMethodSignature *)methodSignatureForSelector:(SEL)s {
    NSMethodSignature *m = [super methodSignatureForSelector:s];
    if (m) return m;
    struct objc_method_description d = fl_find_desc([[self class] fl_protocol], s, 0);
    if (!d.types) d = fl_find_desc(@protocol(MTLResource), s, 0);
    if (!d.types) d = fl_find_desc(objc_getProtocol("MTLDeviceSPI"), s, 0);
    if (!d.types) return [NSMethodSignature signatureWithObjCTypes:"@@:"];
    return [NSMethodSignature signatureWithObjCTypes:d.types];
}
- (void)forwardInvocation:(NSInvocation *)inv {
    fl_note("unimplemented->0", [self class], inv.selector);
    NSUInteger n = inv.methodSignature.methodReturnLength;
    if (n) { void *z = calloc(1, n); [inv setReturnValue:z]; free(z); }
}
@end

// ---------------------------------------------------------------------------------------------------------------
@class FLIDevice, FLICommandBuffer;
static std::shared_ptr<Indium::Device> fl_idev;
// Indium is driven from several app threads (Impeller compiles pipelines on workers while the raster thread submits);
// object creation and submission are serialised here (a lavapipe fault without it, lab 3 v41 ls10). lab 3 v63 (L3-0348):
// the lock is Indium's, which takes it itself around the modules it makes; translations take Iridium's own lock, never this
// one, so a worker translating a large library (MPS, 1800+ kernels) no longer holds up the raster thread's submits.
static std::recursive_mutex &fl_gpu_lock = Indium::objectLock();
#define FLLOCK std::lock_guard<std::recursive_mutex> fl_guard(fl_gpu_lock)
static FLIDevice *fl_shared;
static const void *kFLPoolKey = &kFLPoolKey, *kFLTexKey = &kFLTexKey, *kFLIdKey = &kFLIdKey;

template <typename T, typename M> static T fl_cast(M v) { return static_cast<T>(static_cast<size_t>(v)); }
static bool fl_own_memory;    // newBufferWithBytesNoCopy: stands on the caller's memory (iOS 27, fl_metal_entry_install); iOS 26.5 copies once, as it did
static bool fl_alpha_views;   // a view that reads a texture as alpha, or an alpha texture as another format, has channels of its own
// the format that Indium stores F as, and the channels that it is read with for an app that chose SW
static size_t fl_stored(MTLPixelFormat f, MTLTextureSwizzleChannels sw, Indium::TextureSwizzleChannels &channels) {
    unsigned char ch[4] = { (unsigned char)sw.red, (unsigned char)sw.green, (unsigned char)sw.blue, (unsigned char)sw.alpha };
    size_t stored = fl_stored_format((size_t)f, ch);
    channels = { static_cast<Indium::TextureSwizzle>(ch[0]), static_cast<Indium::TextureSwizzle>(ch[1]), static_cast<Indium::TextureSwizzle>(ch[2]), static_cast<Indium::TextureSwizzle>(ch[3]) };
    return stored;
}

static Indium::ResourceOptions fl_res_options(MTLResourceOptions o) {
    size_t storage = (o & MTLResourceStorageModeMask) >> MTLResourceStorageModeShift;
    if (storage == 1 /* managed */) storage = MTLStorageModeShared;
    if (storage == MTLStorageModeMemoryless) storage = MTLStorageModePrivate;
    return static_cast<Indium::ResourceOptions>((o & MTLResourceCPUCacheModeMask) | (storage << 4));
}

static NSError *fl_err(NSInteger code, NSString *what) {
    return [NSError errorWithDomain:MTLLibraryErrorDomain code:code userInfo:@{NSLocalizedDescriptionKey: what}];
}

// lab 3 v76 (L3-0388): heaps (FLIHeap, below the device). A heap resource is its own Indium allocation (Indium's memory
// pool); the heap only accounts for its bytes, so resources never alias: makeAliasable returns the bytes to the heap's
// accounting and the memory stays the resource's until it is released (Metal leaves aliased contents undefined, so this
// is one valid outcome). FROSTLINE_INDIUM_HEAPS=0: newHeapWithDescriptor: answers nil again (v75 behaviour).
static void fl_heap_return(id heap, NSUInteger bytes);
@class FLIBuffer;
static id<MTLTexture> fl_buffer_texture(FLIBuffer *b, MTLTextureDescriptor *d, NSUInteger offset, NSUInteger bytesPerRow);

// Buffers ---------------------------------------------------------------------------------------------------------
@interface FLIBuffer : FLIObject <MTLBuffer>
@end
@implementation FLIBuffer {
    @public std::shared_ptr<Indium::Buffer> _b; NSUInteger _length; MTLResourceOptions _options; void *_noCopy; void (^_dealloc)(void *, NSUInteger);
    @public id _heap; NSUInteger _heapOffset, _heapBytes; std::atomic<bool> _aliasable;
}
+ (Protocol *)fl_protocol { return @protocol(MTLBuffer); }
- (void)dealloc { if (_dealloc) _dealloc(_noCopy, _length); if (_heap && !_aliasable.exchange(true)) fl_heap_return(_heap, _heapBytes); }
- (void *)contents { FLHIT(); return _b->contents(); }
- (NSUInteger)length { return _length; }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (MTLResourceOptions)resourceOptions { return _options; }
- (MTLStorageMode)storageMode { return (MTLStorageMode)((_options & MTLResourceStorageModeMask) >> MTLResourceStorageModeShift); }
- (MTLCPUCacheMode)cpuCacheMode { return (MTLCPUCacheMode)(_options & MTLResourceCPUCacheModeMask); }
- (MTLHazardTrackingMode)hazardTrackingMode { return MTLHazardTrackingModeTracked; }
- (NSUInteger)allocatedSize { return _length; }
- (uint64_t)gpuAddress { return _b->gpuAddress(); }
- (void)didModifyRange:(NSRange)r { FLHIT(); _b->didModifyRange({r.location, r.length}); }
- (MTLPurgeableState)setPurgeableState:(MTLPurgeableState)state { return MTLPurgeableStateNonVolatile; }
- (BOOL)isAliasable { return _aliasable; }
- (id<MTLHeap>)heap { return _heap; }
- (NSUInteger)heapOffset { return _heapOffset; }
- (void)makeAliasable { if (_heap && !_aliasable.exchange(true)) fl_heap_return(_heap, _heapBytes); }
// A texture whose texels are the buffer's own bytes (Indium 0111): what one writes the other reads, nothing is copied. Without it the answer was nil, and
// MetalPerformanceShaders' box, tent and small Gaussian filters asked for temporary heaps without end (over 20 GB, until the phone was killed).
- (id<MTLTexture>)newTextureWithDescriptor:(MTLTextureDescriptor *)d offset:(NSUInteger)offset bytesPerRow:(NSUInteger)bytesPerRow {
    FLHIT(); return fl_buffer_texture(self, d, offset, bytesPerRow);
}
- (void)addDebugMarker:(NSString *)marker range:(NSRange)range {}
- (void)removeAllDebugMarkers {}
@end

// Textures --------------------------------------------------------------------------------------------------------
static NSUInteger fl_bpp(MTLPixelFormat f) {
    switch (f) {
        case MTLPixelFormatA8Unorm: case MTLPixelFormatR8Unorm: case MTLPixelFormatR8Unorm_sRGB: case MTLPixelFormatR8Snorm:
        case MTLPixelFormatR8Uint: case MTLPixelFormatR8Sint: case MTLPixelFormatStencil8: return 1;
        case MTLPixelFormatR16Unorm: case MTLPixelFormatR16Snorm: case MTLPixelFormatR16Uint: case MTLPixelFormatR16Sint:
        case MTLPixelFormatR16Float: case MTLPixelFormatRG8Unorm: case MTLPixelFormatRG8Unorm_sRGB: case MTLPixelFormatRG8Snorm:
        case MTLPixelFormatRG8Uint: case MTLPixelFormatRG8Sint: case MTLPixelFormatDepth16Unorm: return 2;
        case MTLPixelFormatRGBA16Float: case MTLPixelFormatRGBA16Unorm: case MTLPixelFormatRG32Float: case MTLPixelFormatDepth32Float_Stencil8: return 8;
        case MTLPixelFormatRGBA32Float: return 16;
        default: return 4;
    }
}

@interface FLITexture : FLIObject <MTLTexture>
@end
@implementation FLITexture {
    @public std::shared_ptr<Indium::Texture> _t; MTLTextureType _type; MTLPixelFormat _fmt; NSUInteger _w, _h, _d, _mips, _array, _samples;
    MTLTextureUsage _usage; MTLStorageMode _storage; BOOL _framebufferOnly; FLITexture *_parent; IOSurfaceRef _surface; NSUInteger _plane;
    // lab 3 v86 (L3-0418): weak. It was a strong ivar written with a plain ARC store from every thread that encodes into the
    // texture (render-pass attachments, blit/compute writes). objc_storeStrong is load-old / retain-new / store / release-old,
    // not atomic: two threads encoding passes on one texture at once (Bevy/wgpu record command buffers in parallel tasks)
    // both released the same old command buffer, which wgpu later dropped as freed memory (Release Bevy with in-process
    // psynch: SIGSEGV in objc_msgSend from Queue::submit -> triage_submissions -> drop(CommandBuffer), 4/4 in v85).
    // objc_storeWeak / objc_loadWeakRetained are atomic. A committed command buffer stays alive until it completes (the
    // Indium completion handler holds it), so a nil weak writer means there is nothing left to wait for.
    __weak FLICommandBuffer *_lastWriter;
    @public id _heap; NSUInteger _heapOffset, _heapBytes; std::atomic<bool> _aliasable;   // L3-0388
    @public MTLTextureSwizzleChannels _swz; BOOL _hasSwz;   // lab 3 v151: the descriptor's swizzle (identity when unset)
    @public std::atomic<uint32_t> _seed;   // metal-batch 12-07: the IOSurface seed this texture's contents were last synced at
    @public std::atomic<int> _painting;   // committed command buffers whose kernels write this texture and whose copy into the surface is not made yet
    @public FLIBuffer *_buffer; NSUInteger _bufferOffset, _bufferBytesPerRow;   // the buffer whose bytes the texels are
}
+ (Protocol *)fl_protocol { return @protocol(MTLTexture); }
// lab 3 v139 (Iridium 0063): bindless textures: the slot a shader reads from a buffer (texture2d<T> stored in device memory)
- (MTLResourceID)gpuResourceID { return (MTLResourceID){ Indium::textureResourceID(_t) }; }
- (void)dealloc { if (_surface) CFRelease(_surface); if (_heap && !_aliasable.exchange(true)) fl_heap_return(_heap, _heapBytes); }
- (id<MTLHeap>)heap { return _parent ? [_parent heap] : _heap; }
- (NSUInteger)heapOffset { return _parent ? [_parent heapOffset] : _heapOffset; }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (NSUInteger)width { return _w; }
- (NSUInteger)height { return _h; }
- (NSUInteger)depth { return _d; }
- (NSUInteger)arrayLength { return _array; }
- (NSUInteger)mipmapLevelCount { return _mips; }
- (NSUInteger)sampleCount { return _samples; }
- (MTLPixelFormat)pixelFormat { return _fmt; }
- (MTLTextureType)textureType { return _type; }
- (MTLTextureUsage)usage { return _usage; }
- (MTLStorageMode)storageMode { return _storage; }
- (MTLCPUCacheMode)cpuCacheMode { return MTLCPUCacheModeDefaultCache; }
- (MTLHazardTrackingMode)hazardTrackingMode { return MTLHazardTrackingModeTracked; }
- (MTLResourceOptions)resourceOptions { return (MTLResourceOptions)(_storage << MTLResourceStorageModeShift); }
- (NSUInteger)allocatedSize { return _w * _h * _d * _array * fl_bpp(_fmt); }
- (BOOL)isFramebufferOnly { return _framebufferOnly; }
- (BOOL)allowGPUOptimizedContents { return YES; }
- (BOOL)isShareable { return NO; }
- (BOOL)isSparse { return NO; }
- (BOOL)isAliasable { return _parent ? [_parent isAliasable] : (BOOL)_aliasable; }
- (id<MTLTexture>)parentTexture { return _parent; }
- (id<MTLTexture>)rootResource { return _parent; }
- (id<MTLBuffer>)buffer { return _parent ? [_parent buffer] : _buffer; }
- (NSUInteger)bufferOffset { return _parent ? [_parent bufferOffset] : _bufferOffset; }
- (NSUInteger)bufferBytesPerRow { return _parent ? [_parent bufferBytesPerRow] : _bufferBytesPerRow; }
- (IOSurfaceRef)iosurface { return _parent ? _parent.iosurface : _surface; }
- (NSUInteger)iosurfacePlane { return _parent ? _parent.iosurfacePlane : _plane; }
- (MTLTextureSwizzleChannels)swizzle { return _hasSwz ? _swz : MTLTextureSwizzleChannelsMake(MTLTextureSwizzleRed, MTLTextureSwizzleGreen, MTLTextureSwizzleBlue, MTLTextureSwizzleAlpha); }
- (MTLPurgeableState)setPurgeableState:(MTLPurgeableState)state { return MTLPurgeableStateNonVolatile; }
- (void)makeAliasable { if (!_parent && _heap && !_aliasable.exchange(true)) fl_heap_return(_heap, _heapBytes); }
- (void)replaceRegion:(MTLRegion)r mipmapLevel:(NSUInteger)level slice:(NSUInteger)slice withBytes:(const void *)src
          bytesPerRow:(NSUInteger)bpr bytesPerImage:(NSUInteger)bpi {
    FLHIT();
    if (fl_plog_state.load() == 1 && self.pixelFormat == MTLPixelFormatRGBA32Float && r.size.height == 1) {   // lab 3 v147 diagnostic: matrix rows
        const float *f = (const float *)src; NSMutableString *m = [NSMutableString string];
        for (NSUInteger k = 0; k < r.size.width * 4 && k < 48; k++) [m appendFormat:@"%.4g,", f[k]];
        fl_plog_line("replaceRegion tex=%p f125 %lux%lu x=%lu w=%lu bpr=%lu: %s", (__bridge void *)self, (unsigned long)self.width, (unsigned long)self.height, (unsigned long)r.origin.x, (unsigned long)r.size.width, (unsigned long)bpr, m.UTF8String);
    }
    Indium::Region ir { { r.origin.x, r.origin.y, r.origin.z }, { r.size.width, r.size.height, r.size.depth } };
    if (_storage == MTLStorageModeShared && !_parent) {
        try { _t->replaceRegion(ir, level, slice, src, bpr, bpi ? bpi : bpr * r.size.height); return; }
        catch (const std::exception& e) { FLLOG("replaceRegion: %s; uploading through a blit", e.what()); }
    }
    // private storage: stage through a shared buffer and a blit (synchronous, like Metal's replaceRegion)
    FLLOCK;
    size_t image = bpi ? bpi : bpr * r.size.height, total = image * r.size.depth;
    auto staging = fl_idev->newBuffer(src, total, Indium::ResourceOptions::StorageModeShared);
    static std::shared_ptr<Indium::CommandQueue> q = fl_idev->newCommandQueue();
    auto cb = q->commandBuffer(); auto bl = cb->blitCommandEncoder();
    bl->copy(staging, 0, bpr, image, Indium::Size { r.size.width, r.size.height, r.size.depth }, _t, slice, level, ir.origin);
    bl->endEncoding(); cb->commit(); cb->waitUntilExecuted();   // not completed: the thread that reports that may stand in an app's handler that wants our lock
}
- (void)replaceRegion:(MTLRegion)r mipmapLevel:(NSUInteger)level withBytes:(const void *)src bytesPerRow:(NSUInteger)bpr {
    [self replaceRegion:r mipmapLevel:level slice:0 withBytes:src bytesPerRow:bpr bytesPerImage:bpr * r.size.height];
}
- (void)getBytes:(void *)dst bytesPerRow:(NSUInteger)bpr bytesPerImage:(NSUInteger)bpi fromRegion:(MTLRegion)r
     mipmapLevel:(NSUInteger)level slice:(NSUInteger)slice {
    FLHIT();
    Indium::Region ir { { r.origin.x, r.origin.y, r.origin.z }, { r.size.width, r.size.height, r.size.depth } };
    try { _t->getBytes(ir, level, slice, dst, bpr, bpi ? bpi : bpr * r.size.height); }
    catch (const std::exception& e) { FLLOG("getBytes: %s", e.what()); }
}
- (void)getBytes:(void *)dst bytesPerRow:(NSUInteger)bpr fromRegion:(MTLRegion)r mipmapLevel:(NSUInteger)level {
    [self getBytes:dst bytesPerRow:bpr bytesPerImage:bpr * r.size.height fromRegion:r mipmapLevel:level slice:0];
}
// A view of A8, or one of another format over A8: stored and read by fl_alpha_format.h's rule. The icon service of iOS 27 draws a shadow into an
// R8 texture and reads it through an A8 view: with alpha 1 everywhere the shadow lay over the whole icon. Only where Metal has no file (iOS 27,
// fl_metal_entry_install): iOS 26.5's icons change with it too, by 5 to 13 of 255 towards the system's own colours (MEASURED), and stay as they were.
- (FLITexture *)fl_viewA8:(MTLPixelFormat)f type:(MTLTextureType)type levels:(NSRange)levels slices:(NSRange)slices {
    Indium::TextureSwizzleChannels channels;
    size_t stored = fl_stored(f, self.swizzle, channels);
    return [self fl_view:_t->newTextureView(fl_cast<Indium::PixelFormat>(stored), fl_cast<Indium::TextureType>(type), { levels.location, levels.length }, { slices.location, slices.length }, channels) format:f type:type];
}
- (FLITexture *)fl_view:(std::shared_ptr<Indium::Texture>)v format:(MTLPixelFormat)f type:(MTLTextureType)type {
    FLITexture *t = [FLITexture new];
    t->_t = v; t->_type = type; t->_fmt = f; t->_w = _w; t->_h = _h; t->_d = _d; t->_mips = _mips; t->_array = _array;
    t->_samples = _samples; t->_usage = _usage; t->_storage = _storage; t->_parent = self;
    return t;
}
- (id<MTLTexture>)newTextureViewWithPixelFormat:(MTLPixelFormat)f {
    FLHIT();
    try {
        if (fl_alpha_views && fl_view_has_channels(f, _fmt)) return [self fl_viewA8:f type:_type levels:NSMakeRange(0, _mips) slices:NSMakeRange(0, _t->arrayLength())];
        return [self fl_view:_t->newTextureView(fl_cast<Indium::PixelFormat>(f)) format:f type:_type];
    }
    catch (const std::exception& e) { FLLOG("texture view: %s", e.what()); return nil; }
}
- (id<MTLTexture>)newTextureViewWithPixelFormat:(MTLPixelFormat)f textureType:(MTLTextureType)type levels:(NSRange)levels slices:(NSRange)slices {
    FLHIT();
    try {
        if (fl_alpha_views && fl_view_has_channels(f, _fmt)) return [self fl_viewA8:f type:type levels:levels slices:slices];
        return [self fl_view:_t->newTextureView(fl_cast<Indium::PixelFormat>(f), fl_cast<Indium::TextureType>(type), { levels.location, levels.length }, { slices.location, slices.length }) format:f type:type];
    }
    catch (const std::exception& e) { FLLOG("texture view: %s", e.what()); return nil; }
}
@end
// the texture over an IOSurface that t is, or is a view of (or a view of a view); nil for any other
static FLITexture *fl_over_surface(FLITexture *t) { while (t && !t->_surface) t = t->_parent; return t; }

// OVER: the texels are the bytes of this buffer, the first row OFFSET bytes into it, the next one BYTESPERROW further on
static FLITexture *fl_new_texture(MTLTextureDescriptor *d, bool linear = false, FLIBuffer *over = nil, NSUInteger offset = 0, NSUInteger bytesPerRow = 0) {
    Indium::TextureDescriptor td {};
    td.textureType = fl_cast<Indium::TextureType>(d.textureType);
    // A8 is stored as R8 (fl_alpha_format.h; same 1-byte texel, so uploads and blits are unchanged). Impeller's glyph atlas is A8.
    // lab 3 v151: the descriptor's own swizzle (MTLTextureDescriptor.swizzle, iOS 13) was dropped, so a texture made with
    // one read as identity. PPSSPP's Metal backend makes its text atlas R8Unorm with swizzle (One, One, One, Red): read
    // as (r, 0, 0, 1), every label drew on an opaque red box (board B 4.37.8: G8-PPSSPP, 6 steps). Indium's
    // TextureSwizzle numbers its channels as Metal does (Zero 0 .. Alpha 5).
    MTLTextureSwizzleChannels sw = d.swizzle;
    // A8 reads (0, 0, 0, r); the descriptor's swizzle then picks from those channels
    Indium::TextureSwizzleChannels channels;
    td.pixelFormat = fl_cast<Indium::PixelFormat>(fl_stored(d.pixelFormat, sw, channels));
    bool identity = sw.red == MTLTextureSwizzleRed && sw.green == MTLTextureSwizzleGreen && sw.blue == MTLTextureSwizzleBlue && sw.alpha == MTLTextureSwizzleAlpha;
    if (!identity || d.pixelFormat == MTLPixelFormatA8Unorm)   // every other texture keeps the old path (no view swizzle set)
        td.swizzle = channels;
    td.width = d.width; td.height = MAX(d.height, 1); td.depth = MAX(d.depth, 1);
    td.mipmapLevelCount = MAX(d.mipmapLevelCount, 1); td.sampleCount = MAX(d.sampleCount, 1); td.arrayLength = MAX(d.arrayLength, 1);
    MTLStorageMode sm = d.storageMode;
    // Indium: multisample textures must be private; memoryless is private storage here
    if (sm == MTLStorageModeMemoryless || td.sampleCount > 1) sm = MTLStorageModePrivate;
    if ((NSUInteger)sm == 1 /* managed */) sm = MTLStorageModeShared;
    td.resourceOptions = static_cast<Indium::ResourceOptions>((size_t)sm << 4);
    if (linear) td.allowGPUOptimizedContents = false;   // linear rows in host-coherent memory (Texture::hostMapping)
    MTLTextureUsage u = d.usage;
    if (u == MTLTextureUsageUnknown) u = MTLTextureUsageShaderRead | (over ? MTLTextureUsageShaderWrite : MTLTextureUsageRenderTarget);   // over a buffer a render target needs rows of whole blocks
    td.usage = static_cast<Indium::TextureUsage>(u & (MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsageRenderTarget | MTLTextureUsagePixelFormatView));
    FLITexture *t = [FLITexture new];
    try { FLLOCK; t->_t = over ? fl_idev->newTextureWithBuffer(td, over->_b, offset, bytesPerRow) : fl_idev->newTexture(td); }
    catch (const std::exception& e) {
        FLLOG("newTexture fmt=%lu %lux%lu samples=%lu usage=%lu storage=%lu: %s", (unsigned long)d.pixelFormat, (unsigned long)d.width,
              (unsigned long)d.height, (unsigned long)td.sampleCount, (unsigned long)u, (unsigned long)sm, e.what());
        return nil;
    }
    if (!t->_t) return nil;
    t->_type = d.textureType; t->_fmt = d.pixelFormat; t->_w = td.width; t->_h = td.height; t->_d = td.depth; t->_mips = td.mipmapLevelCount;
    t->_array = td.arrayLength; t->_samples = td.sampleCount; t->_usage = d.usage; t->_storage = over ? over.storageMode : d.storageMode;
    t->_buffer = over; t->_bufferOffset = offset; t->_bufferBytesPerRow = bytesPerRow;
    t->_swz = sw; t->_hasSwz = YES;
    if (fl_plog_state.load() == 1) fl_plog_line("newTexture %p fmt=%lu %lux%lu samples=%lu usage=%lu storage=%lu mips=%lu", (__bridge void *)t, (unsigned long)d.pixelFormat, (unsigned long)d.width,
        (unsigned long)d.height, (unsigned long)td.sampleCount, (unsigned long)d.usage, (unsigned long)d.storageMode, (unsigned long)td.mipmapLevelCount);
    return t;
}

static id<MTLTexture> fl_buffer_texture(FLIBuffer *b, MTLTextureDescriptor *d, NSUInteger offset, NSUInteger bytesPerRow) { return d ? fl_new_texture(d, false, b, offset, bytesPerRow) : nil; }

// Samplers, depth/stencil, functions, pipelines -----------------------------------------------------------------
@interface FLISampler : FLIObject <MTLSamplerState>
@end
@implementation FLISampler { @public std::shared_ptr<Indium::SamplerState> _s; }
+ (Protocol *)fl_protocol { return @protocol(MTLSamplerState); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
@end

@interface FLIDepthStencil : FLIObject <MTLDepthStencilState>
@end
@implementation FLIDepthStencil { @public std::shared_ptr<Indium::DepthStencilState> _s; }
+ (Protocol *)fl_protocol { return @protocol(MTLDepthStencilState); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
@end

@interface FLIFunction : FLIObject <MTLFunction>
@end
static NSArray *fl_vertex_attributes(id fn);   // lab 3 v64 (L3-0354), below
@implementation FLIFunction { @public std::shared_ptr<Indium::Function> _f; NSString *_name; MTLFunctionType _type; NSString *_libKey;
    __weak id _lib; NSArray *_consts;   // lab 3 v119 (L3-0428): to re-specialise a kernel with its compute stage-in layout
    // Indium 0098: the name a pipeline links it by (MTLFunctionDescriptor.specializedName), a stitched function's graph, and a
    // stage function whose `extern [[visible]]` calls a pipeline links (translated when the pipeline is made)
    NSString *_linkName; std::shared_ptr<Indium::LinkedFunction> _stitched; BOOL _pending;
    id _keep; }   // its library, for a function that a pipeline has yet to link: _lib is weak, and the app may let the library go. Never on one that the library holds
- (FLIFunction *)fl_copy {
    FLIFunction *c = [FLIFunction new]; c->_f = _f; c->_name = _name; c->_type = _type; c->_libKey = _libKey; c->_lib = _lib; c->_consts = _consts;
    c->_linkName = _linkName; c->_stitched = _stitched; c->_pending = _pending; c->_keep = _keep; return c;
}
+ (Protocol *)fl_protocol { return @protocol(MTLFunction); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (NSString *)name { return _linkName ?: _name; }
- (MTLFunctionType)functionType { return _type; }
- (MTLFunctionOptions)options { return MTLFunctionOptionNone; }
- (NSDictionary *)functionConstantsDictionary { return @{}; }
- (NSArray *)vertexAttributes { return _type == MTLFunctionTypeVertex ? fl_vertex_attributes(self) : nil; }
- (NSArray *)stageInputAttributes { return _type == MTLFunctionTypeVertex ? fl_vertex_attributes(self) : nil; }
- (NSInteger)patchControlPointCount { return 0; }
- (MTLPatchType)patchType { return MTLPatchTypeNone; }
@end

// MTLFunctionConstantValues has no public getters: record what the app sets (calls Apple's implementation too).
static const void *kFLConstKey = &kFLConstKey;
// a scalar's size times the number of its elements: Metal numbers a scalar and its vectors one after another. Eight-byte constants were cut to four.
// STEP: from one value to the next where several are set at once; a vector of three takes the room of four there
static NSUInteger fl_data_type_size(MTLDataType t, NSUInteger *step = nullptr) {
    static const struct { MTLDataType one; NSUInteger size; } scalars[] = {
        {MTLDataTypeFloat, 4}, {MTLDataTypeInt, 4}, {MTLDataTypeUInt, 4}, {MTLDataTypeHalf, 2}, {MTLDataTypeBFloat, 2}, {MTLDataTypeShort, 2}, {MTLDataTypeUShort, 2},
        {MTLDataTypeBool, 1}, {MTLDataTypeChar, 1}, {MTLDataTypeUChar, 1}, {MTLDataTypeLong, 8}, {MTLDataTypeULong, 8},
    };
    for (auto& s : scalars) if (t >= s.one && t < s.one + 4) { NSUInteger n = t - s.one + 1; if (step) *step = s.size * (n == 3 ? 4 : n); return s.size * n; }
    if (step) *step = 4;
    return 4;
}
@interface FLIConstants : NSObject { @public fl_constant_list list; } @end
@implementation FLIConstants @end
// the list of VALUES; the caller holds VALUES' lock
static fl_constant_list &fl_consts(id values) {
    FLIConstants *c = objc_getAssociatedObject(values, kFLConstKey);
    if (!c) { c = [FLIConstants new]; objc_setAssociatedObject(values, kFLConstKey, c, OBJC_ASSOCIATION_RETAIN); }
    return c->list;
}
// what is set on VALUES now: {index or NSNotFound, name or "", bytes} each
static NSArray *fl_consts_set(id values) {
    NSMutableArray *a = [NSMutableArray array]; if (!values) return a;
    @synchronized (values) {
        for (auto &c : fl_consts(values).all) [a addObject:@[@(c.index == SIZE_MAX ? NSNotFound : (NSInteger)c.index), [NSString stringWithUTF8String:c.name.c_str()] ?: @"", [NSData dataWithBytes:c.bytes.data() length:c.bytes.size()]]];
    }
    return a;
}
static void (*fl_fcv_index)(id, SEL, const void *, MTLDataType, NSUInteger);
static void (*fl_fcv_name)(id, SEL, const void *, MTLDataType, NSString *);
static void (*fl_fcv_range)(id, SEL, const void *, MTLDataType, NSRange);
static void fl_fcv_set_index(id self, SEL _cmd, const void *v, MTLDataType t, NSUInteger i) {
    @synchronized (self) { fl_consts(self).set(i, "", v, fl_data_type_size(t)); }
    fl_fcv_index(self, _cmd, v, t, i);
}
static void fl_fcv_set_name(id self, SEL _cmd, const void *v, MTLDataType t, NSString *n) {
    @synchronized (self) { fl_consts(self).set(SIZE_MAX, n.UTF8String, v, fl_data_type_size(t)); }
    fl_fcv_name(self, _cmd, v, t, n);
}
static void fl_fcv_set_range(id self, SEL _cmd, const void *v, MTLDataType t, NSRange r) {
    NSUInteger step, sz = fl_data_type_size(t, &step);
    @synchronized (self) { for (NSUInteger k = 0; k < r.length; k++) fl_consts(self).set(r.location + k, "", (const uint8_t *)v + k * step, sz); }
    fl_fcv_range(self, _cmd, v, t, r);
}
// lab 3 v147: a copy of the values carries the recorded constants. MTLFunctionDescriptor.constantValues is a copy property, so
// constants set before the descriptor took them were lost and every function constant read false: VectorKit's label glyphs took
// the raw-position vertex path (label-space coordinates as clip space: screen-sized triangles at alpha ~0, no visible text).
static id (*fl_fcv_copy)(id, SEL, NSZone *);
static id fl_fcv_copy_with_zone(id self, SEL _cmd, NSZone *z) {
    id c = fl_fcv_copy(self, _cmd, z);
    if (c && c != self) { fl_constant_list a; @synchronized (self) { a = fl_consts(self); } @synchronized (c) { fl_consts(c) = a; } }
    return c;
}
static void (*fl_fcv_reset)(id, SEL);
static void fl_fcv_reset_all(id self, SEL _cmd) { @synchronized (self) { fl_consts(self).reset(); } fl_fcv_reset(self, _cmd); }
static void fl_record_constants(void) {
    Class c = [[MTLFunctionConstantValues new] class];   // the concrete class of the cluster
    FLLOG("recording function constants on %s", class_getName(c));
    Method a = class_getInstanceMethod(c, @selector(setConstantValue:type:atIndex:)); if (a) fl_fcv_index = (void (*)(id, SEL, const void *, MTLDataType, NSUInteger))method_setImplementation(a, (IMP)fl_fcv_set_index);
    Method b = class_getInstanceMethod(c, @selector(setConstantValue:type:withName:)); if (b) fl_fcv_name = (void (*)(id, SEL, const void *, MTLDataType, NSString *))method_setImplementation(b, (IMP)fl_fcv_set_name);
    Method d = class_getInstanceMethod(c, @selector(setConstantValues:type:withRange:)); if (d) fl_fcv_range = (void (*)(id, SEL, const void *, MTLDataType, NSRange))method_setImplementation(d, (IMP)fl_fcv_set_range);
    Method k = class_getInstanceMethod(c, @selector(copyWithZone:)); if (k) fl_fcv_copy = (id (*)(id, SEL, NSZone *))method_setImplementation(k, (IMP)fl_fcv_copy_with_zone);
    else FLLOG("function constants: %s has no copyWithZone:", class_getName(c));
    Method e = class_getInstanceMethod(c, @selector(reset)); if (e) fl_fcv_reset = (void (*)(id, SEL))method_setImplementation(e, (IMP)fl_fcv_reset_all);
}

@interface FLILibrary : FLIObject <MTLLibrary>
@end
@implementation FLILibrary { @public NSString *_key; std::shared_ptr<Indium::Library> _l; NSArray<NSString *> *_names; NSMutableDictionary *_specialised; NSDictionary<NSString *, NSNumber *> *_types;
    NSMutableDictionary<NSString *, NSArray *> *_linkRefs; }   // Indium 0098: the `extern [[visible]]` names each function calls
// Indium 0098: pipeline linked functions and function stitching. A stage function that calls `extern [[visible]]` functions its
// library does not define is answered as a pending function, as Metal answers it (it links them when a pipeline is made); the
// pipeline translates it with its linked functions (MTLLinkedFunctions): library functions, by MTLFunctionDescriptor's
// specializedName, and stitched functions (newLibraryWithStitchedDescriptor:). RenderBox draws iOS 26's layered app icons
// this way: custom_effect_fragment calls a stitched custom_fn over IconRendering's [[stitchable]] functions. MEASURED before:
// iconservicesagent's 102 specialisations of those fragments answered nil and every icon stayed blank.
static std::vector<Indium::FunctionConstantValue> fl_constant_values(NSArray *consts) {
    std::vector<Indium::FunctionConstantValue> values;
    for (NSArray *c in consts) {
        Indium::FunctionConstantValue cv; NSUInteger i = [c[0] unsignedIntegerValue]; NSData *d = c[2];
        cv.index = i == NSNotFound ? SIZE_MAX : i; cv.name = [c[1] UTF8String]; cv.bytes.assign((const uint8_t *)d.bytes, (const uint8_t *)d.bytes + d.length);
        values.push_back(cv);
    }
    return values;
}
// the constants in the key of a specialised function, every byte: NSData's own description leaves out the middle of more than 24 (a long4)
static NSString *fl_consts_key(NSArray *consts) {
    NSMutableString *t = [NSMutableString string];
    for (NSArray *c in consts) [t appendFormat:@"|%lu:%@:%@", (unsigned long)[c[0] unsignedIntegerValue], c[1], [c[2] base64EncodedStringWithOptions:0]];
    return t;
}
// what a pipeline links for `f`: a stitched function's graph, or a library function's bitcode under its link name
static bool fl_linked_function(id<MTLFunction> f, Indium::LinkedFunction& out) {
    if (![(id)f isKindOfClass:[FLIFunction class]]) return false;
    FLIFunction *fn = (FLIFunction *)f;
    if (fn->_stitched) { out = *fn->_stitched; if (fn->_linkName) out.name = fn->_linkName.UTF8String; return true; }
    FLILibrary *lib = fn->_lib;
    if (!lib || !lib->_l) return false;
    out.name = (fn->_linkName ?: fn->_name).UTF8String; out.symbol = fn->_name.UTF8String;
    out.constants = fl_constant_values(fn->_consts);   // Indium 0107
    try { out.bitcode = lib->_l->functionBitcode(out.symbol); } catch (const std::exception& ex) { FLLOG("linked function %s: %s", out.symbol.c_str(), ex.what()); }
    return !out.bitcode.empty();
}
static uint64_t fl_link_hash(const Indium::LinkedFunction& l, uint64_t h = 0xcbf29ce484222325ull) {
    auto mix = [&](const void *p, size_t n) { for (size_t i = 0; i < n; ++i) { h ^= ((const uint8_t *)p)[i]; h *= 0x100000001b3ull; } };
    auto str = [&](const std::string& t) { uint64_t n = t.size(); mix(&n, 8); mix(t.data(), t.size()); };
    str(l.name); str(l.symbol); uint64_t n = l.bitcode.size(); mix(&n, 8); mix(l.bitcode.data(), l.bitcode.size());
    for (auto& node: l.nodes) { str(node.function); for (auto a: node.arguments) mix(&a, 8); mix("|", 1); for (auto d: node.controlDependencies) mix(&d, 8); mix(";", 1); }
    mix(&l.output, 8);
    for (auto& c: l.constants) { mix(&c.index, sizeof c.index); str(c.name); uint64_t m = c.bytes.size(); mix(&m, 8); mix(c.bytes.data(), c.bytes.size()); }
    for (auto& g: l.functions) h = fl_link_hash(g, h);
    return h;
}
// whether a pipeline links a function that was made with constants. Its caller is then translated again with it, also when it calls it only
// through a table: translated alone, it knows the library's body, in which those constants are 0 (Indium 0107)
static BOOL fl_links_constants(MTLLinkedFunctions *links) {
    for (NSArray *a in @[links.functions ?: @[], links.privateFunctions ?: @[]])
        for (id f in a) if ([f isKindOfClass:[FLIFunction class]] && ((FLIFunction *)f)->_consts.count) return YES;
    return NO;
}
// whether a pipeline links a function that the caller's library does not have under that name: one of another library, or one with a name
// that the app chose. Translated alone, a caller that finds it in a table gets 0 from it, without a word
static BOOL fl_links_others(FLIFunction *caller, MTLLinkedFunctions *links) {
    id own = caller->_lib;
    for (NSArray *a in @[links.functions ?: @[], links.privateFunctions ?: @[]])
        for (id f in a) if ([f isKindOfClass:[FLIFunction class]] && !((FLIFunction *)f)->_stitched && (((FLIFunction *)f)->_linkName || ((FLIFunction *)f)->_lib != own)) return YES;
    return NO;
}
// the stage function `f` as a pipeline with these links needs it. nil: it must be linked and cannot be. One that only might need it stays as it
// is when it cannot be linked: the pipeline was made before, and the log says what is missing
static FLIFunction *fl_linked_stage(FLIFunction *f, MTLLinkedFunctions *links);
// a vertex, fragment or kernel function whose `extern [[visible]]` calls only a pipeline can bind: a pending function, else nil
- (FLIFunction *)fl_pending:(NSString *)name consts:(NSArray *)consts {
    NSNumber *ty = _types[name];
    if (!_l || !ty || ty.intValue > 2) return nil;
    NSArray *refs = nil;
    @synchronized (self) { refs = _linkRefs[name]; }
    if (!refs) {
        std::vector<std::string> r;
        try { r = _l->linkedFunctionReferences(name.UTF8String); } catch (const std::exception& ex) { FLLOG("references of %s: %s", name.UTF8String, ex.what()); }
        NSMutableArray *a = [NSMutableArray array]; for (auto& t: r) [a addObject:@(t.c_str())];
        refs = a;
        @synchronized (self) { if (!_linkRefs) _linkRefs = [NSMutableDictionary dictionary]; _linkRefs[name] = refs; }
        if (refs.count) FLLOG("%s calls extern [[visible]] %s: translated when a pipeline links it", name.UTF8String, [refs componentsJoinedByString:@", "].UTF8String);
    }
    if (!refs.count) return nil;
    FLIFunction *fn = [FLIFunction new]; fn->_name = [name copy]; fn->_libKey = _key; fn->_lib = self; fn->_consts = consts; fn->_pending = YES;
    fn->_type = ty.intValue == 0 ? MTLFunctionTypeVertex : ty.intValue == 1 ? MTLFunctionTypeFragment : MTLFunctionTypeKernel;
    return fn;
}
// the pending function `fn` translated with a pipeline's linked functions (one translation per function, constants and links)
- (FLIFunction *)fl_link:(FLIFunction *)fn with:(MTLLinkedFunctions *)links {
    std::vector<Indium::LinkedFunction> linked;
    NSMutableArray *all = [NSMutableArray array];
    if (links.functions) [all addObjectsFromArray:links.functions];
    if (links.privateFunctions) [all addObjectsFromArray:links.privateFunctions];
    for (id<MTLFunction> f in all) {
        Indium::LinkedFunction l;
        if (fl_linked_function(f, l)) linked.push_back(std::move(l));
        else FLLOG("link %s: %s is not a function this device can link", fn->_name.UTF8String, f.name.UTF8String);
    }
    NSMutableString *key = [NSMutableString stringWithFormat:@"%@|linked", fn->_name];
    [key appendString:fl_consts_key(fn->_consts)];
    for (auto& l: linked) [key appendFormat:@"|%s:%016llx", l.name.c_str(), (unsigned long long)fl_link_hash(l)];
    @synchronized (self) { if (!_specialised) _specialised = [NSMutableDictionary dictionary]; FLIFunction *f = _specialised[key]; if (f) return f; }
    std::shared_ptr<Indium::Function> lf; double t0 = fl_now_ms();
    try { lf = _l->newFunction(fn->_name.UTF8String, fl_constant_values(fn->_consts), linked); } catch (const std::exception& ex) { FLLOG("link %s: %s", fn->_name.UTF8String, ex.what()); }
    FLLOG("linked %s with %zu functions: %s (%.0f ms)", fn->_name.UTF8String, linked.size(), lf ? "translated" : "not translated", fl_now_ms() - t0);
    if (!lf) return nil;
    FLIFunction *out = [self fl_wrap:lf name:fn->_name]; out->_consts = fn->_consts;
    @synchronized (self) { _specialised[key] = out; }
    return out;
}
+ (Protocol *)fl_protocol { return @protocol(MTLLibrary); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (NSArray<NSString *> *)functionNames { FLHIT(); return _names; }
- (MTLLibraryType)type { return MTLLibraryTypeExecutable; }
- (NSString *)installName { return nil; }
// lab 3 v76 (L3-0389): a visible function (metallib TYPE other than vertex 0 / fragment 1 / kernel 2: [[visible]] or unqualified) is
// answered as Metal answers it, a function of type Visible, instead of nil. RealityKit's CoreRE collects its vertex-fetch functions into
// an NSArray and threw on the nil (NSInvalidArgumentException). It has no Indium function: a pipeline links it (linkedFunctions) or a
// stitched library calls it, from its library's bitcode (Indium 0098) and with the constants it was made with (Indium 0107).
// FROSTLINE_INDIUM_VISIBLE=0: nil as before.
- (FLIFunction *)fl_visible:(NSString *)name consts:(NSArray *)consts {
    NSNumber *ty = _types[name]; static int vis = -1; if (vis < 0) { const char *v = getenv("FROSTLINE_INDIUM_VISIBLE"); vis = !(v && !strcmp(v, "0")); }
    if (!vis || !ty || ty.intValue <= 2) return nil;
    static std::atomic<int> nv{0}; if (nv++ < 4 || fl_trace) FLLOG("%s: a visible function (type %d, %lu constants, no stage translation)", name.UTF8String, ty.intValue, (unsigned long)consts.count);
    FLIFunction *fn = [FLIFunction new]; fn->_name = [name copy]; fn->_type = MTLFunctionTypeVisible; fn->_lib = self; fn->_keep = self; fn->_libKey = _key; fn->_consts = consts; return fn;
}
- (id<MTLFunction>)newFunctionWithName:(NSString *)name {
    FLHIT();
    std::shared_ptr<Indium::Function> f; double t0 = fl_now_ms();
    try { f = _l->newFunction(name.UTF8String); } catch (const std::exception& e) { FLLOG("newFunction %s: %s", name.UTF8String, e.what()); }
    if (fl_now_ms() - t0 > 50) FLLOG("newFunctionWithName:%s %s in %.0f ms", name.UTF8String, f ? "translated" : "failed", fl_now_ms() - t0);
    if (!f) {
        if (FLIFunction *pending = [self fl_pending:name consts:nil]) { pending->_keep = self; return pending; }   // Indium 0098
        if (FLIFunction *visible = [self fl_visible:name consts:nil]) return visible;
        if (fl_trace) FLLOG("newFunctionWithName:%s -> nil (absent or not translated)", name.UTF8String); return nil;
    }
    FLIFunction *fn = [FLIFunction new]; fn->_f = f; fn->_name = [name copy]; fn->_libKey = _key; fn->_lib = self;
    switch (f->functionType()) {
        case Indium::FunctionType::Vertex: fn->_type = MTLFunctionTypeVertex; break;
        case Indium::FunctionType::Fragment: fn->_type = MTLFunctionTypeFragment; break;
        default: fn->_type = MTLFunctionTypeKernel; break;
    }
    return fn;
}
// lab 3 v119 (L3-0428): the kernel `name` with the app's constants plus the reserved constant "__frostline_stage_in" (the
// compute stage-input layout, see fl_stage_in_layout), which Iridium 0053 lowers [[stage_in]] parameters with.
- (id<MTLFunction>)fl_function:(NSString *)name constants:(NSArray *)consts stageIn:(NSString *)layout {
    std::vector<Indium::FunctionConstantValue> values;
    NSMutableString *key = [NSMutableString stringWithFormat:@"%@|stagein=%@", name, layout];
    values = fl_constant_values(consts);
    [key appendString:fl_consts_key(consts)];
    Indium::FunctionConstantValue sv; sv.name = "__frostline_stage_in"; const char *u = layout.UTF8String; sv.bytes.assign(u, u + strlen(u)); values.push_back(sv);
    @synchronized (self) { if (!_specialised) _specialised = [NSMutableDictionary dictionary]; id f = _specialised[key]; if (f) return f; }
    std::shared_ptr<Indium::Function> sf; double t0 = fl_now_ms();
    try { sf = _l->newFunction(name.UTF8String, values); } catch (const std::exception& ex) { FLLOG("stage-in specialise %s: %s", name.UTF8String, ex.what()); }
    FLLOG("compute stage-in %s [%s]: %s (%.0f ms)", name.UTF8String, u, sf ? "translated" : "not translated", fl_now_ms() - t0);
    if (!sf) return nil;
    FLIFunction *fn = [self fl_wrap:sf name:name]; fn->_consts = consts;
    @synchronized (self) { _specialised[key] = fn; }
    return fn;
}
- (FLIFunction *)fl_wrap:(std::shared_ptr<Indium::Function>)f name:(NSString *)name {
    FLIFunction *fn = [FLIFunction new]; fn->_f = f; fn->_name = [name copy]; fn->_libKey = _key; fn->_lib = self;
    switch (f->functionType()) {
        case Indium::FunctionType::Vertex: fn->_type = MTLFunctionTypeVertex; break;
        case Indium::FunctionType::Fragment: fn->_type = MTLFunctionTypeFragment; break;
        default: fn->_type = MTLFunctionTypeKernel; break;
    }
    return fn;
}
- (id<MTLFunction>)newFunctionWithName:(NSString *)name constantValues:(MTLFunctionConstantValues *)v error:(NSError **)e {
    FLHIT();
    NSArray *consts = fl_consts_set(v);
    id<MTLFunction> f = consts.count ? [self fl_visible:name consts:consts] : nil;
    if (f) return f;
    if (consts.count) {
        std::vector<Indium::FunctionConstantValue> values = fl_constant_values(consts);
        NSString *key = [name stringByAppendingString:fl_consts_key(consts)];
        @synchronized (self) { if (!_specialised) _specialised = [NSMutableDictionary dictionary]; f = _specialised[key]; }
        if (!f) {
            std::shared_ptr<Indium::Function> sf; double t0 = fl_now_ms();
            try { sf = _l->newFunction(name.UTF8String, values); } catch (const std::exception& ex) { FLLOG("specialise %s: %s", name.UTF8String, ex.what()); }
            if (sf) { f = [self fl_wrap:sf name:name]; ((FLIFunction *)f)->_consts = consts; @synchronized (self) { _specialised[key] = f; } }
            else if ((f = [self fl_pending:name consts:consts])) { @synchronized (self) { _specialised[key] = f; } }   // Indium 0098
            if (fl_plog_path) FLLOG("specialised %s: %s", sf ? "ok" : "nil", key.UTF8String);   // lab 3 v147 diagnostic
            if (fl_trace) FLLOG("specialised %s with %lu constants: %s (%.0f ms)", name.UTF8String, (unsigned long)consts.count, sf ? "ok" : f ? "pending links" : "nil", fl_now_ms() - t0);
        }
    } else {
        if (v && fl_trace) FLLOG("newFunction %s: constant values with nothing recorded", name.UTF8String);
        f = [self newFunctionWithName:name];
    }
    if (consts.count && f && ((FLIFunction *)f)->_pending) { FLIFunction *c = [(FLIFunction *)f fl_copy]; c->_keep = self; f = c; }
    if (!f && e) *e = fl_err(MTLLibraryErrorFunctionNotFound, [NSString stringWithFormat:@"function %@ was not translated", name]);
    return f;
}
- (void)newFunctionWithName:(NSString *)name constantValues:(MTLFunctionConstantValues *)v completionHandler:(void (^)(id<MTLFunction>, NSError *))h {
    NSError *e = nil; id<MTLFunction> f = [self newFunctionWithName:name constantValues:v error:&e]; h(f, e);
}
- (id<MTLFunction>)newFunctionWithDescriptor:(MTLFunctionDescriptor *)d error:(NSError **)e {
    FLHIT();
    id<MTLFunction> f = [self newFunctionWithName:d.name constantValues:d.constantValues error:e];
    // Indium 0098: specializedName is the name a pipeline links the function by (an `extern [[visible]]` declaration's name)
    NSString *as = d.specializedName;
    if (f && as.length && ![as isEqualToString:d.name] && [(id)f isKindOfClass:[FLIFunction class]]) {
        FLIFunction *c = [(FLIFunction *)f fl_copy]; c->_linkName = [as copy]; f = c;
        if (fl_trace) FLLOG("newFunctionWithDescriptor %s as %s", d.name.UTF8String, as.UTF8String);
    }
    return f;
}
- (void)newFunctionWithDescriptor:(MTLFunctionDescriptor *)d completionHandler:(void (^)(id<MTLFunction>, NSError *))h {
    NSError *e = nil; id<MTLFunction> f = [self newFunctionWithDescriptor:d error:&e]; h(f, e);
}
@end

static FLIFunction *fl_linked_stage(FLIFunction *f, MTLLinkedFunctions *links) {
    BOOL must = f->_pending || fl_links_constants(links);
    if (!must && !fl_links_others(f, links)) return f;
    id lib = f->_lib; FLIFunction *g = [lib fl_link:f with:links];
    if (g && !must && g->_f->standIn()) g = nil;   // refused: it would draw nothing at all
    if (!g && !must) FLLOG("%s: a table entry of another library, or under a name of its own, answers 0", f->_name.UTF8String);
    return g ?: must ? nil : f;
}

// Indium 0098: a stitched library (newLibraryWithStitchedDescriptor:). Each function is an MTLFunctionStitchingGraph kept as its
// nodes and the functions they call; it is a visible function that a pipeline links, and Iridium builds its body then.
@interface FLIStitchedLibrary : FLILibrary
@end
@implementation FLIStitchedLibrary { @public std::unordered_map<std::string, std::shared_ptr<Indium::LinkedFunction>> _graphs; }
- (id<MTLFunction>)newFunctionWithName:(NSString *)name {
    FLHIT();
    auto it = _graphs.find(name.UTF8String ?: "");
    if (it == _graphs.end()) return nil;
    FLIFunction *fn = [FLIFunction new]; fn->_name = [name copy]; fn->_type = MTLFunctionTypeVisible; fn->_stitched = it->second; fn->_libKey = _key;
    return fn;
}
- (id<MTLFunction>)newFunctionWithName:(NSString *)name constantValues:(MTLFunctionConstantValues *)v error:(NSError **)e {
    id<MTLFunction> f = [self newFunctionWithName:name];
    if (!f && e) *e = fl_err(MTLLibraryErrorFunctionNotFound, [NSString stringWithFormat:@"no stitched function %@", name]);
    return f;
}
@end

// lab 3 v79 (L3-0396): visible function tables. Iridium (indium 0036) lowers a call through a table to a dispatch on the
// 64-bit id each table entry holds (Iridium::visibleFunctionID of the function's name), over the visible functions of the
// calling function's own library. A table is a shared buffer of those ids, bound like a buffer at its argument index; a
// function handle is the function's name. RealityKit's vertex fetch (CoreRE) is the measured user. FROSTLINE_INDIUM_VFT=0:
// the pipeline answers nil for both, as before (the methods were missing: 0 through the forwarding path).
static bool fl_vft_enabled() {
    static int on = -1; if (on < 0) { const char *v = getenv("FROSTLINE_INDIUM_VFT"); on = !(v && !strcmp(v, "0")); }
    return on != 0;
}
static uint64_t fl_vft_id(NSString *name) { const char *n = name.UTF8String ?: ""; return Iridium::visibleFunctionID(n, strlen(n)); }

@interface FLIFunctionHandle : FLIObject <MTLFunctionHandle>
@end
@implementation FLIFunctionHandle { @public NSString *_name; MTLFunctionType _type; }
+ (Protocol *)fl_protocol { return @protocol(MTLFunctionHandle); }
- (MTLFunctionType)functionType { return _type; }
- (NSString *)name { return _name; }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (MTLResourceID)gpuResourceID { return (MTLResourceID){ fl_vft_id(_name) }; }
@end

@interface FLIVisibleFunctionTable : FLIObject <MTLVisibleFunctionTable>
@end
@implementation FLIVisibleFunctionTable { @public id<MTLBuffer> _buf; NSUInteger _n; }
+ (Protocol *)fl_protocol { return @protocol(MTLVisibleFunctionTable); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (void)setFunction:(id<MTLFunctionHandle>)f atIndex:(NSUInteger)i {
    if (i < _n) ((uint64_t *)_buf.contents)[i] = f ? fl_vft_id(f.name) : 0;
}
- (void)setFunctions:(const id<MTLFunctionHandle> __unsafe_unretained *)fs withRange:(NSRange)r {
    for (NSUInteger k = 0; k < r.length; k++) [self setFunction:fs[k] atIndex:r.location + k];
}
- (MTLResourceID)gpuResourceID { return (MTLResourceID){ _buf.gpuAddress }; }
- (uint64_t)gpuAddress { return _buf.gpuAddress; }
- (NSUInteger)allocatedSize { return _buf.length; }
- (MTLStorageMode)storageMode { return MTLStorageModeShared; }
@end

static id<MTLFunctionHandle> fl_function_handle(id<MTLFunction> f) {
    if (!fl_vft_enabled() || !f) return nil;
    FLIFunctionHandle *h = [FLIFunctionHandle new]; h->_name = [f.name copy]; h->_type = f.functionType; return h;
}
static id<MTLVisibleFunctionTable> fl_new_vft(MTLVisibleFunctionTableDescriptor *d) {
    if (!fl_vft_enabled()) return nil;
    NSUInteger n = d.functionCount; id<MTLBuffer> b = [(id<MTLDevice>)fl_shared newBufferWithLength:MAX(n, (NSUInteger)1) * 8 options:MTLResourceStorageModeShared];
    if (!b) return nil;
    memset(b.contents, 0, b.length);
    FLIVisibleFunctionTable *t = [FLIVisibleFunctionTable new]; t->_buf = b; t->_n = n;
    static std::atomic<int> nl{0}; if (nl++ < 4 || fl_trace) FLLOG("visible function table: %lu entries", (unsigned long)n);
    return t;
}
static id<MTLBuffer> fl_vft_buffer(id<MTLVisibleFunctionTable> t) {
    return [(id)t isKindOfClass:[FLIVisibleFunctionTable class]] ? ((FLIVisibleFunctionTable *)t)->_buf : nil;
}

@interface FLIRenderPipeline : FLIObject <MTLRenderPipelineState>
@end
@implementation FLIRenderPipeline { @public std::shared_ptr<Indium::RenderPipelineState> _p; NSString *_names, *_blend; NSUInteger _stride1; }
+ (Protocol *)fl_protocol { return @protocol(MTLRenderPipelineState); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (MTLResourceID)gpuResourceID { return (MTLResourceID){ (uint64_t)(uintptr_t)_p.get() }; }
- (BOOL)supportIndirectCommandBuffers { return NO; }
- (NSUInteger)maxTotalThreadsPerThreadgroup { return 256; }
- (id<MTLFunctionHandle>)functionHandleWithFunction:(id<MTLFunction>)f stage:(MTLRenderStages)st { FLHIT(); return fl_function_handle(f); }   // L3-0396
- (id<MTLVisibleFunctionTable>)newVisibleFunctionTableWithDescriptor:(MTLVisibleFunctionTableDescriptor *)d stage:(MTLRenderStages)st { FLHIT(); return fl_new_vft(d); }
@end

@interface FLIComputePipeline : FLIObject <MTLComputePipelineState>
@end
@implementation FLIComputePipeline { @public std::shared_ptr<Indium::ComputePipelineState> _p; }
+ (Protocol *)fl_protocol { return @protocol(MTLComputePipelineState); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (NSUInteger)maxTotalThreadsPerThreadgroup { return 256; }
- (NSUInteger)threadExecutionWidth { return 32; }
- (NSUInteger)staticThreadgroupMemoryLength { return _p ? _p->staticThreadgroupMemoryLength() : 0; }   // lab 3 v69 (L3-0369): the static threadgroup arrays' bytes
- (id<MTLFunctionHandle>)functionHandleWithFunction:(id<MTLFunction>)f { FLHIT(); return fl_function_handle(f); }   // L3-0396
- (id<MTLVisibleFunctionTable>)newVisibleFunctionTableWithDescriptor:(MTLVisibleFunctionTableDescriptor *)d { FLHIT(); return fl_new_vft(d); }
@end

// Command buffers and encoders ---------------------------------------------------------------------------------
@interface FLICommandBuffer : FLIObject <MTLCommandBuffer>
- (void)fl_wait;
- (void)fl_retain:(id)o;
- (void)fl_paints:(FLITexture *)t;   // a kernel of this buffer writes t, a texture over an IOSurface
- (void)fl_snap:(id<MTLBuffer>)b offset:(NSUInteger)o length:(NSUInteger)n;
- (void)fl_submit;         // hands the committed buffer to Indium: its queue, in Metal's execution order; runs no app code
- (void)fl_afterSubmit;    // the completion that was due before fl_submit returned
- (void)fl_runScheduled;   // the scheduled handlers, which may commit and wait
@end
// A place in a queue's execution order. It holds its buffer only once that is committed: an enqueued buffer the app
// drops without committing is deallocated, and its place is given up. Both fields are guarded by the queue.
@interface FLIOrderPlace : NSObject { @public FLICommandBuffer *_buffer; BOOL _abandoned; } @end
@implementation FLIOrderPlace @end
// Metal runs a queue's command buffers in the order they were enqueued (commit enqueues one that was not), whatever
// order they are committed in. Before, a buffer ran when it was committed: a reader committed first read what its
// enqueued-earlier writer had not written yet.
@interface FLICommandQueue : FLIObject <MTLCommandQueue>
- (void)fl_enqueue:(FLICommandBuffer *)c;
- (void)fl_commit:(FLICommandBuffer *)c;
- (void)fl_drain;
@end
// Metal command buffers retain the resources their commands reference until they complete (Impeller frees
// textures and buffers right after commit). Encoders record what they touch into their command buffer.
#define REF(o) do { id fl_o = (o); if (fl_o) [_cb fl_retain:fl_o]; } while (0)
// lab 3 v54 L3-0305: a texture an encoder writes records its command buffer, so the IOSurface behind it (if any) is
// written back when that command buffer completes (see -[FLICommandBuffer fl_finish])
#define FLWROTE(o) do { id fl_w = (o); if ([fl_w isKindOfClass:[FLITexture class]]) ((FLITexture *)fl_w)->_lastWriter = _cb; } while (0)

static std::shared_ptr<Indium::Texture> T(id<MTLTexture> t) { return t ? ((FLITexture *)t)->_t : nullptr; }
static std::shared_ptr<Indium::Buffer> B(id<MTLBuffer> b) { return b ? ((FLIBuffer *)b)->_b : nullptr; }
static std::shared_ptr<Indium::SamplerState> S(id<MTLSamplerState> s) { return s ? ((FLISampler *)s)->_s : nullptr; }

@interface FLIRenderEncoder : FLIObject <MTLRenderCommandEncoder>
@end
@implementation FLIRenderEncoder { @public std::shared_ptr<Indium::RenderCommandEncoder> _e; FLICommandBuffer *_cb; NSMutableOrderedSet *_used; NSString *_desc, *_vp; long _nd; bool _plog; NSMutableString *_seq; long _pn; __unsafe_unretained id<MTLBuffer> _vb1, _vb0; NSUInteger _vb1o, _stride1, _vb0o; __unsafe_unretained id<MTLBuffer> _fb[32]; }
+ (Protocol *)fl_protocol { return @protocol(MTLRenderCommandEncoder); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (void)endEncoding {
    FLHIT();
    static std::atomic<long> n{0};
    // lab 3 v62: with the trace, the pass's targets, load/store actions, clear values, first viewport and draw count
    if (fl_trace && ++n <= 40) FLLOG("render pass #%ld pipelines=[%s] draws=%ld %s vp=%s", n.load(), [[_used.array componentsJoinedByString:@","] UTF8String] ?: "",
                                     _nd, _desc.UTF8String ?: "", _vp.UTF8String ?: "-");
    if (_plog) fl_plog_line("pass %ld %s vp=%s draws=%ld seq:%s", _pn, _desc.UTF8String ?: "", _vp.UTF8String ?: "-", _nd, _seq.UTF8String ?: "");
    _e->endEncoding();
    if (fl_trace && getenv("FROSTLINE_INDIUM_SYNC")) fflush(stderr);
}
- (void)pushDebugGroup:(NSString *)s {}
- (void)popDebugGroup {}
- (void)insertDebugSignpost:(NSString *)s {}
// L3-0392 diagnostic: the first vertices of buffer 1 as x,y + the 4 bytes after them (Skia: position float2 + colour uchar4)
- (NSString *)fl_verts:(NSUInteger)s count:(NSUInteger)c {
    if (!_vb1 || _stride1 < 12 || c > 6) return @"";
    const uint8_t *b = (const uint8_t *)((FLIBuffer *)_vb1)->_b->contents(); if (!b) return @"";
    [_cb fl_snap:_vb1 offset:_vb1o + s * _stride1 length:c * _stride1];
    NSMutableString *m = [NSMutableString stringWithString:@"{"];
    for (NSUInteger k = 0; k < c; k++) { size_t off = _vb1o + (s + k) * _stride1; if (off + 12 > ((FLIBuffer *)_vb1)->_length) break;
        float xy[2]; memcpy(xy, b + off, 8); [m appendFormat:@"%.0f,%.0f:%02x%02x%02x%02x ", xy[0], xy[1], b[off + 8], b[off + 9], b[off + 10], b[off + 11]]; }
    [m appendString:@"}"]; return m;
}
- (void)fl_u0:(NSString *)tag {   // L3-0392 diagnostic: the first float4 at vertex buffer 0 (Skia: sk_RTAdjust)
    if (!_vb0 || _seq.length >= fl_plog_seq) return; const uint8_t *b = (const uint8_t *)((FLIBuffer *)_vb0)->_b->contents();
    if (!b || _vb0o + 16 > ((FLIBuffer *)_vb0)->_length) { [_seq appendFormat:@" %@@%lu(?)", tag, (unsigned long)_vb0o]; return; }
    float f[4]; memcpy(f, b + _vb0o, 16); [_seq appendFormat:@" %@@%lu(%.4g,%.4g,%.4g,%.4g)", tag, (unsigned long)_vb0o, f[0], f[1], f[2], f[3]];
    if (_vb0o + 80 <= ((FLIBuffer *)_vb0)->_length) { [_seq appendString:@"["]; for (int k = 0; k < 80; k++) [_seq appendFormat:@"%02x", b[_vb0o + k]]; [_seq appendString:@"]"]; }
}
- (void)setRenderPipelineState:(id<MTLRenderPipelineState>)s {
    // L3-0404: nil (MoltenVK binds its pipeline even when that pipeline failed to compile) clears the pipeline; the encoder's
    // draws then skip as with no pipeline set. Before, the nil object's ivar was read and Indium faulted (RetroArch, 4.34 3/3).
    if (!s) { FLHIT(); _e->setRenderPipelineState(std::shared_ptr<Indium::RenderPipelineState>()); return; }
    FLHIT(); if (fl_trace) { if (!_used) _used = [NSMutableOrderedSet orderedSet]; [_used addObject:((FLIRenderPipeline *)s)->_names ?: @"?"]; }
    if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" | %@[%@]", ((FLIRenderPipeline *)s)->_names ?: @"?", ((FLIRenderPipeline *)s)->_blend ?: @""];
    if (_plog) _stride1 = ((FLIRenderPipeline *)s)->_stride1;
    REF(s); _e->setRenderPipelineState(((FLIRenderPipeline *)s)->_p);
}
- (void)setVertexBuffer:(id<MTLBuffer>)b offset:(NSUInteger)o atIndex:(NSUInteger)i { FLHIT(); REF(b); if (_plog && i == 1) { _vb1 = b; _vb1o = o; }
    if (_plog && i == 0) { _vb0 = b; _vb0o = o; [self fl_u0:@"vb0"]; }
    if (_plog && i >= 2 && _seq.length < fl_plog_seq) [self fl_fb:@"vX" buffer:b offset:o index:i];
    _e->setVertexBuffer(B(b), o, i); }
- (void)fl_fb:(NSString *)tag buffer:(id<MTLBuffer>)b offset:(NSUInteger)o index:(NSUInteger)i {   // lab 3 v147 diagnostic: first 16 bytes of a fragment buffer
    if (!b) { [_seq appendFormat:@" %@%lu=nil", tag, (unsigned long)i]; return; }
    const uint8_t *c = (const uint8_t *)((FLIBuffer *)b)->_b->contents(); NSUInteger n = ((FLIBuffer *)b)->_length;
    NSMutableString *m = [NSMutableString stringWithFormat:@" %@%lu=%p@%lu(", tag, (unsigned long)i, (__bridge void *)b, (unsigned long)o];
    for (NSUInteger k = 0; c && k < 16 && o + k < n; k++) [m appendFormat:@"%02x", c[o + k]]; [m appendString:@")"]; [_seq appendString:m];
}
- (void)setFragmentBuffer:(id<MTLBuffer>)b offset:(NSUInteger)o atIndex:(NSUInteger)i { FLHIT(); REF(b); if (_plog && _seq.length < fl_plog_seq) { _fb[i & 31] = b; [self fl_fb:@"fB" buffer:b offset:o index:i]; } _e->setFragmentBuffer(B(b), o, i); }
// L3-0396: a visible function table binds as its id buffer
- (void)setVertexVisibleFunctionTable:(id<MTLVisibleFunctionTable>)t atBufferIndex:(NSUInteger)i { FLHIT(); if (id<MTLBuffer> b = fl_vft_buffer(t)) [self setVertexBuffer:b offset:0 atIndex:i]; }
- (void)setFragmentVisibleFunctionTable:(id<MTLVisibleFunctionTable>)t atBufferIndex:(NSUInteger)i { FLHIT(); if (id<MTLBuffer> b = fl_vft_buffer(t)) [self setFragmentBuffer:b offset:0 atIndex:i]; }
- (void)setVertexVisibleFunctionTables:(const id<MTLVisibleFunctionTable> __unsafe_unretained *)ts withBufferRange:(NSRange)r { for (NSUInteger k = 0; k < r.length; k++) [self setVertexVisibleFunctionTable:ts[k] atBufferIndex:r.location + k]; }
- (void)setFragmentVisibleFunctionTables:(const id<MTLVisibleFunctionTable> __unsafe_unretained *)ts withBufferRange:(NSRange)r { for (NSUInteger k = 0; k < r.length; k++) [self setFragmentVisibleFunctionTable:ts[k] atBufferIndex:r.location + k]; }
- (void)setVertexBufferOffset:(NSUInteger)o atIndex:(NSUInteger)i { FLHIT(); if (_plog && i == 1) _vb1o = o; if (_plog && i == 0) { _vb0o = o; [self fl_u0:@"vo0"]; } _e->setVertexBufferOffset(o, i); }
- (void)setFragmentBufferOffset:(NSUInteger)o atIndex:(NSUInteger)i { FLHIT(); if (_plog && _seq.length < fl_plog_seq) [self fl_fb:@"fO" buffer:_fb[i & 31] offset:o index:i]; _e->setFragmentBufferOffset(o, i); }
- (void)setVertexBytes:(const void *)b length:(NSUInteger)l atIndex:(NSUInteger)i { FLHIT();
    if (_plog && _seq.length < fl_plog_seq) { const float *f = (const float *)b; if (l >= 16) [_seq appendFormat:@" vB%lu(%.4g,%.4g,%.4g,%.4g)", (unsigned long)i, f[0], f[1], f[2], f[3]]; else { NSMutableString *m = [NSMutableString stringWithFormat:@" vB%lu[%lu](", (unsigned long)i, (unsigned long)l]; for (NSUInteger k = 0; k < l; k++) [m appendFormat:@"%02x", ((const uint8_t *)b)[k]]; [m appendString:@")"]; [_seq appendString:m]; } } _e->setVertexBytes(b, l, i); }
- (void)setFragmentBytes:(const void *)b length:(NSUInteger)l atIndex:(NSUInteger)i { FLHIT();
    if (_plog && _seq.length < fl_plog_seq) { NSMutableString *m = [NSMutableString stringWithFormat:@" fb%lu[%lu](", (unsigned long)i, (unsigned long)l]; for (NSUInteger k = 0; k < l && k < 24; k++) [m appendFormat:@"%02x", ((const uint8_t *)b)[k]]; [m appendString:@")"]; [_seq appendString:m]; }
    _e->setFragmentBytes(b, l, i); }
- (void)setVertexTexture:(id<MTLTexture>)t atIndex:(NSUInteger)i { FLHIT(); REF(t);
    if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" vt%lu=%p:f%lu:%lux%lu", (unsigned long)i, (__bridge void *)t, (unsigned long)t.pixelFormat, (unsigned long)t.width, (unsigned long)t.height];
    _e->setVertexTexture(T(t), i); }
- (void)setFragmentTexture:(id<MTLTexture>)t atIndex:(NSUInteger)i { FLHIT(); REF(t);
    if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" t%lu=%p:f%lu:%lux%lu:s%lu", (unsigned long)i, (__bridge void *)t, (unsigned long)t.pixelFormat, (unsigned long)t.width, (unsigned long)t.height, (unsigned long)t.sampleCount]; _e->setFragmentTexture(T(t), i); }
- (void)setVertexSamplerState:(id<MTLSamplerState>)s atIndex:(NSUInteger)i { FLHIT(); REF(s); _e->setVertexSamplerState(S(s), i); }
- (void)setFragmentSamplerState:(id<MTLSamplerState>)s atIndex:(NSUInteger)i { FLHIT(); REF(s); _e->setFragmentSamplerState(S(s), i); }
- (void)setFragmentSamplerState:(id<MTLSamplerState>)s lodMinClamp:(float)a lodMaxClamp:(float)b atIndex:(NSUInteger)i { FLHIT(); REF(s); _e->setFragmentSamplerState(S(s), a, b, i); }
- (void)setViewport:(MTLViewport)v { FLHIT(); if ((fl_trace || _plog) && !_vp) _vp = [NSString stringWithFormat:@"%.0f,%.0f %.0fx%.0f z%.2f-%.2f", v.originX, v.originY, v.width, v.height, v.znear, v.zfar]; _e->setViewport({ v.originX, v.originY, v.width, v.height, v.znear, v.zfar }); }
- (void)setScissorRect:(MTLScissorRect)r { FLHIT(); if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" sc%lu,%lu,%lux%lu", (unsigned long)r.x, (unsigned long)r.y, (unsigned long)r.width, (unsigned long)r.height]; Indium::ScissorRect s {}; s.x = r.x; s.y = r.y; s.width = r.width; s.height = r.height; _e->setScissorRect(s); }
// lab 3 v71 (L3-0374): the ranged / plural setters (VectorKit binds its buffers with them; they answered nothing before, so
// its draws ran with nothing bound and lavapipe's shader faulted). Each forwards to the single-index path; a viewport or
// scissor array uses its first entry (the device has one viewport).
- (void)setVertexBuffers:(id<MTLBuffer> const *)b offsets:(const NSUInteger *)o withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setVertexBuffer:b[k] offset:o ? o[k] : 0 atIndex:r.location + k]; }
- (void)setFragmentBuffers:(id<MTLBuffer> const *)b offsets:(const NSUInteger *)o withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setFragmentBuffer:b[k] offset:o ? o[k] : 0 atIndex:r.location + k]; }
- (void)setVertexTextures:(id<MTLTexture> const *)t withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setVertexTexture:t[k] atIndex:r.location + k]; }
- (void)setFragmentTextures:(id<MTLTexture> const *)t withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setFragmentTexture:t[k] atIndex:r.location + k]; }
- (void)setVertexSamplerStates:(id<MTLSamplerState> const *)s withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setVertexSamplerState:s[k] atIndex:r.location + k]; }
- (void)setFragmentSamplerStates:(id<MTLSamplerState> const *)s withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setFragmentSamplerState:s[k] atIndex:r.location + k]; }
- (void)setVertexSamplerState:(id<MTLSamplerState>)s lodMinClamp:(float)a lodMaxClamp:(float)b atIndex:(NSUInteger)i { FLHIT(); REF(s); _e->setVertexSamplerState(S(s), a, b, i); }
- (void)setVertexSamplerStates:(id<MTLSamplerState> const *)s lodMinClamps:(const float *)a lodMaxClamps:(const float *)b withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setVertexSamplerState:s[k] lodMinClamp:a[k] lodMaxClamp:b[k] atIndex:r.location + k]; }
- (void)setFragmentSamplerStates:(id<MTLSamplerState> const *)s lodMinClamps:(const float *)a lodMaxClamps:(const float *)b withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setFragmentSamplerState:s[k] lodMinClamp:a[k] lodMaxClamp:b[k] atIndex:r.location + k]; }
- (void)setViewports:(const MTLViewport *)v count:(NSUInteger)n { FLHIT(); if (n) [self setViewport:v[0]]; }
- (void)setScissorRects:(const MTLScissorRect *)r count:(NSUInteger)n { FLHIT(); if (n) [self setScissorRect:r[0]]; }
// Indium 0074: occlusion queries. Before, the selector answered nothing and the result buffer stayed zero, which an app
// reads as "nothing visible" and culls its geometry.
- (void)setVisibilityResultMode:(MTLVisibilityResultMode)m offset:(NSUInteger)o { FLHIT(); _e->setVisibilityResultMode(fl_cast<Indium::VisibilityResultMode>(m), o); }
- (void)setCullMode:(MTLCullMode)m { FLHIT(); _e->setCullMode(fl_cast<Indium::CullMode>(m)); }
- (void)setFrontFacingWinding:(MTLWinding)w { FLHIT(); _e->setFrontFacingWinding(fl_cast<Indium::Winding>(w)); }
- (void)setTriangleFillMode:(MTLTriangleFillMode)m { FLHIT(); _e->setTriangleFillMode(fl_cast<Indium::TriangleFillMode>(m)); }
- (void)setDepthClipMode:(MTLDepthClipMode)m { FLHIT(); _e->setDepthClipMode(fl_cast<Indium::DepthClipMode>(m)); }
- (void)setDepthBias:(float)b slopeScale:(float)s clamp:(float)c { FLHIT(); _e->setDepthBias(b, s, c); }
- (void)setDepthStencilState:(id<MTLDepthStencilState>)s { FLHIT(); REF(s); _e->setDepthStencilState(s ? ((FLIDepthStencil *)s)->_s : nullptr); }
- (void)setStencilReferenceValue:(uint32_t)v { FLHIT(); _e->setStencilReferenceValue(v); }
- (void)setStencilFrontReferenceValue:(uint32_t)f backReferenceValue:(uint32_t)b { FLHIT(); _e->setStencilReferenceValue(f, b); }
- (void)setBlendColorRed:(float)r green:(float)g blue:(float)b alpha:(float)a { FLHIT(); _e->setBlendColor(r, g, b, a); }
// metal-batch 12-07: a resource reached through an argument buffer is used by this command buffer too (an IOSurface texture
// there is refreshed at commit like a bound one). Indium's allocations are always resident; nothing else to do.
- (void)useResource:(id<MTLResource>)r usage:(MTLResourceUsage)u { REF(r); }
- (void)useResource:(id<MTLResource>)r usage:(MTLResourceUsage)u stages:(MTLRenderStages)s { REF(r); }
- (void)useResources:(const id<MTLResource> *)r count:(NSUInteger)n usage:(MTLResourceUsage)u stages:(MTLRenderStages)s { for (NSUInteger k = 0; k < n; k++) REF(r[k]); }
- (void)useHeap:(id<MTLHeap>)h {}   // lab 3 v76 (L3-0388): residency; Indium's allocations are always resident
- (void)useHeap:(id<MTLHeap>)h stages:(MTLRenderStages)s {}
- (void)useHeaps:(const id<MTLHeap> *)h count:(NSUInteger)n {}
- (void)useHeaps:(const id<MTLHeap> *)h count:(NSUInteger)n stages:(MTLRenderStages)s {}
- (void)drawPrimitives:(MTLPrimitiveType)t vertexStart:(NSUInteger)s vertexCount:(NSUInteger)c {
    FLHIT(); fl_draws++; _nd++; if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" d%lu%@", (unsigned long)c, [self fl_verts:s count:c]]; _e->drawPrimitives(fl_cast<Indium::PrimitiveType>(t), s, c);
}
- (void)drawPrimitives:(MTLPrimitiveType)t vertexStart:(NSUInteger)s vertexCount:(NSUInteger)c instanceCount:(NSUInteger)n {
    FLHIT(); fl_draws++; _nd++; if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" d%lu", (unsigned long)c]; _e->drawPrimitives(fl_cast<Indium::PrimitiveType>(t), s, c, n);
}
- (void)drawPrimitives:(MTLPrimitiveType)t vertexStart:(NSUInteger)s vertexCount:(NSUInteger)c instanceCount:(NSUInteger)n baseInstance:(NSUInteger)bi {
    FLHIT(); fl_draws++; _nd++; if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" d%lu", (unsigned long)c]; _e->drawPrimitives(fl_cast<Indium::PrimitiveType>(t), s, c, n, bi);
}
- (void)drawIndexedPrimitives:(MTLPrimitiveType)t indexCount:(NSUInteger)c indexType:(MTLIndexType)it indexBuffer:(id<MTLBuffer>)b indexBufferOffset:(NSUInteger)o {
    FLHIT(); REF(b); fl_draws++; _nd++; if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" i%lu", (unsigned long)c]; _e->drawIndexedPrimitives(fl_cast<Indium::PrimitiveType>(t), c, fl_cast<Indium::IndexType>(it), B(b), o);
}
- (void)drawIndexedPrimitives:(MTLPrimitiveType)t indexCount:(NSUInteger)c indexType:(MTLIndexType)it indexBuffer:(id<MTLBuffer>)b indexBufferOffset:(NSUInteger)o instanceCount:(NSUInteger)n {
    FLHIT(); REF(b); fl_draws++; _nd++; if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" i%lu", (unsigned long)c]; _e->drawIndexedPrimitives(fl_cast<Indium::PrimitiveType>(t), c, fl_cast<Indium::IndexType>(it), B(b), o, n);
}
- (void)drawIndexedPrimitives:(MTLPrimitiveType)t indexCount:(NSUInteger)c indexType:(MTLIndexType)it indexBuffer:(id<MTLBuffer>)b indexBufferOffset:(NSUInteger)o
                instanceCount:(NSUInteger)n baseVertex:(NSInteger)bv baseInstance:(NSUInteger)bi {
    FLHIT(); REF(b); fl_draws++; _nd++; if (_plog && _seq.length < fl_plog_seq) [_seq appendFormat:@" i%lu", (unsigned long)c]; _e->drawIndexedPrimitives(fl_cast<Indium::PrimitiveType>(t), c, fl_cast<Indium::IndexType>(it), B(b), o, n, bv, bi);
}
// Indium 0073: the GPU reads the draw's arguments from the buffer. Before, both selectors answered nothing and the draw was
// silently missing (GPU-driven engines).
- (void)drawPrimitives:(MTLPrimitiveType)t indirectBuffer:(id<MTLBuffer>)ib indirectBufferOffset:(NSUInteger)io {
    FLHIT(); REF(ib); fl_draws++; _nd++; if (_plog && _seq.length < fl_plog_seq) [_seq appendString:@" d(indirect)"]; _e->drawPrimitives(fl_cast<Indium::PrimitiveType>(t), B(ib), io);
}
- (void)drawIndexedPrimitives:(MTLPrimitiveType)t indexType:(MTLIndexType)it indexBuffer:(id<MTLBuffer>)b indexBufferOffset:(NSUInteger)o
               indirectBuffer:(id<MTLBuffer>)ib indirectBufferOffset:(NSUInteger)io {
    FLHIT(); REF(b); REF(ib); fl_draws++; _nd++; if (_plog && _seq.length < fl_plog_seq) [_seq appendString:@" i(indirect)"]; _e->drawIndexedPrimitives(fl_cast<Indium::PrimitiveType>(t), fl_cast<Indium::IndexType>(it), B(b), o, B(ib), io);
}
@end

@interface FLIBlitEncoder : FLIObject <MTLBlitCommandEncoder>
@end
#define FLBLIT(...) do { static std::atomic<long> bn{0}; if (fl_plog_state.load() == 1) fl_plog_line(__VA_ARGS__); else if (fl_trace && getenv("FROSTLINE_INDIUM_SYNC") && ++bn <= 12) { FLLOG(__VA_ARGS__); fflush(stderr); } } while (0)
@implementation FLIBlitEncoder { @public std::shared_ptr<Indium::BlitCommandEncoder> _e; FLICommandBuffer *_cb; }
+ (Protocol *)fl_protocol { return @protocol(MTLBlitCommandEncoder); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (void)endEncoding { FLHIT(); _e->endEncoding(); }
- (void)pushDebugGroup:(NSString *)s {}
- (void)popDebugGroup {}
- (void)insertDebugSignpost:(NSString *)s {}
- (void)synchronizeResource:(id<MTLResource>)r {}
- (void)synchronizeTexture:(id<MTLTexture>)t slice:(NSUInteger)s level:(NSUInteger)l {}
- (void)optimizeContentsForGPUAccess:(id<MTLTexture>)t {}
- (void)optimizeContentsForGPUAccess:(id<MTLTexture>)t slice:(NSUInteger)s level:(NSUInteger)l {}
- (void)generateMipmapsForTexture:(id<MTLTexture>)t { FLBLIT("blit %s", sel_getName(_cmd)); FLHIT(); REF(t); _e->generateMipmapsForTexture(T(t)); }
- (void)fillBuffer:(id<MTLBuffer>)b range:(NSRange)r value:(uint8_t)v { FLBLIT("blit %s", sel_getName(_cmd)); FLHIT(); REF(b); _e->fillBuffer(B(b), { r.location, r.length }, v); }
- (void)copyFromBuffer:(id<MTLBuffer>)s sourceOffset:(NSUInteger)so toBuffer:(id<MTLBuffer>)d destinationOffset:(NSUInteger)dof size:(NSUInteger)n {
    FLHIT(); REF(s); REF(d); _e->copy(B(s), so, B(d), dof, n);
}
- (void)copyFromBuffer:(id<MTLBuffer>)s sourceOffset:(NSUInteger)so sourceBytesPerRow:(NSUInteger)bpr sourceBytesPerImage:(NSUInteger)bpi
            sourceSize:(MTLSize)sz toTexture:(id<MTLTexture>)d destinationSlice:(NSUInteger)ds destinationLevel:(NSUInteger)dl destinationOrigin:(MTLOrigin)o {
    FLBLIT("blit buf(len=%lu off=%lu bpr=%lu bpi=%lu) -> tex fmt=%lu %lux%lu storage=%lu region %lu,%lu %lux%lu", (unsigned long)s.length, (unsigned long)so, (unsigned long)bpr, (unsigned long)bpi,
           (unsigned long)d.pixelFormat, (unsigned long)d.width, (unsigned long)d.height, (unsigned long)d.storageMode, (unsigned long)o.x, (unsigned long)o.y, (unsigned long)sz.width, (unsigned long)sz.height);
    if (fl_plog_state.load() == 1) { const uint8_t *c = (const uint8_t *)((FLIBuffer *)s)->_b->contents(); size_t nz = 0, tot = 0, mx = 0;
        size_t rowb = sz.width * (d.pixelFormat == MTLPixelFormatRG8Unorm ? 2 : d.pixelFormat == MTLPixelFormatR8Unorm || d.pixelFormat == MTLPixelFormatA8Unorm ? 1 : 4);
        for (size_t y = 0; c && y < sz.height; y++) for (size_t x = 0; x < rowb && x < bpr; x++) { size_t at = so + y * bpr + x; if (at >= ((FLIBuffer *)s)->_length) break; tot++; if (c[at]) { nz++; if (c[at] > mx) mx = c[at]; } }
        fl_plog_line("blit src nonzero %zu/%zu max=%zu", nz, tot, mx); }
    FLHIT(); REF(s); REF(d); FLWROTE(d); _e->copy(B(s), so, bpr, bpi ? bpi : bpr * sz.height, { sz.width, sz.height, sz.depth }, T(d), ds, dl, { o.x, o.y, o.z });
}
- (void)copyFromBuffer:(id<MTLBuffer>)s sourceOffset:(NSUInteger)so sourceBytesPerRow:(NSUInteger)bpr sourceBytesPerImage:(NSUInteger)bpi
            sourceSize:(MTLSize)sz toTexture:(id<MTLTexture>)d destinationSlice:(NSUInteger)ds destinationLevel:(NSUInteger)dl destinationOrigin:(MTLOrigin)o options:(MTLBlitOption)opt {
    FLHIT(); REF(s); REF(d); FLWROTE(d); _e->copy(B(s), so, bpr, bpi ? bpi : bpr * sz.height, { sz.width, sz.height, sz.depth }, T(d), ds, dl, { o.x, o.y, o.z }, fl_cast<Indium::BlitOption>(opt));
}
- (void)copyFromTexture:(id<MTLTexture>)s sourceSlice:(NSUInteger)ss sourceLevel:(NSUInteger)sl sourceOrigin:(MTLOrigin)so
             sourceSize:(MTLSize)sz toBuffer:(id<MTLBuffer>)d destinationOffset:(NSUInteger)dof destinationBytesPerRow:(NSUInteger)bpr destinationBytesPerImage:(NSUInteger)bpi {
    FLHIT(); REF(s); REF(d); FLBLIT("blit tex fmt=%lu -> buffer bpr=%lu", (unsigned long)s.pixelFormat, (unsigned long)bpr); _e->copy(T(s), ss, sl, { so.x, so.y, so.z }, { sz.width, sz.height, sz.depth }, B(d), dof, bpr, bpi ? bpi : bpr * sz.height);
}
- (void)copyFromTexture:(id<MTLTexture>)s sourceSlice:(NSUInteger)ss sourceLevel:(NSUInteger)sl sourceOrigin:(MTLOrigin)so
             sourceSize:(MTLSize)sz toTexture:(id<MTLTexture>)d destinationSlice:(NSUInteger)ds destinationLevel:(NSUInteger)dl destinationOrigin:(MTLOrigin)dorg {
    FLHIT(); REF(s); REF(d); FLWROTE(d); FLBLIT("blit tex fmt=%lu -> tex fmt=%lu %lux%lu", (unsigned long)s.pixelFormat, (unsigned long)d.pixelFormat, (unsigned long)sz.width, (unsigned long)sz.height); _e->copy(T(s), ss, sl, { so.x, so.y, so.z }, { sz.width, sz.height, sz.depth }, T(d), ds, dl, { dorg.x, dorg.y, dorg.z });
}
- (void)copyFromTexture:(id<MTLTexture>)s toTexture:(id<MTLTexture>)d { FLBLIT("blit %s", sel_getName(_cmd)); FLHIT(); REF(s); REF(d); FLWROTE(d); _e->copy(T(s), T(d)); }
@end

@interface FLIComputeEncoder : FLIObject <MTLComputeCommandEncoder>
@end
@implementation FLIComputeEncoder {
    @public std::shared_ptr<Indium::ComputeCommandEncoder> _e; FLICommandBuffer *_cb;
    FLIComputePipeline *_pipeline; std::map<NSUInteger, FLITexture *> _surfaces;   // the bound textures over an IOSurface, a view as its parent
}
// Before each dispatch: what the kernel writes into a texture over an IOSurface is copied into the surface when the command buffer completes, as a
// render target is. Only what it writes: the app may change a surface that a kernel reads.
- (void)fl_paint {
    if (_surfaces.empty() || !_pipeline) return;
    for (size_t i : _pipeline->_p->writtenTextureIndices()) { auto t = _surfaces.find(i); if (t != _surfaces.end()) [_cb fl_paints:t->second]; }
}
// lab 3 v119 (L3-0428): the stage-in region; Iridium 0053 fetches element thread_position_in_grid, i.e. an origin of 0
- (void)setStageInRegion:(MTLRegion)r {
    if (r.origin.x || r.origin.y || r.origin.z) { static std::atomic<int> n{0}; if (n++ < 4) FLLOG("setStageInRegion origin (%lu,%lu,%lu) is read as 0", (unsigned long)r.origin.x, (unsigned long)r.origin.y, (unsigned long)r.origin.z); }
}
+ (Protocol *)fl_protocol { return @protocol(MTLComputeCommandEncoder); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (void)endEncoding { FLHIT(); _e->endEncoding(); }
- (void)pushDebugGroup:(NSString *)s {}
- (void)popDebugGroup {}
- (void)insertDebugSignpost:(NSString *)s {}
- (MTLDispatchType)dispatchType { return (MTLDispatchType)_e->dispatchType(); }
- (void)setComputePipelineState:(id<MTLComputePipelineState>)s { FLHIT(); REF(s); _pipeline = (FLIComputePipeline *)s; _e->setComputePipelineState(s ? ((FLIComputePipeline *)s)->_p : std::shared_ptr<Indium::ComputePipelineState>()); }   // L3-0404: nil clears
- (void)setBuffer:(id<MTLBuffer>)b offset:(NSUInteger)o atIndex:(NSUInteger)i { FLHIT(); REF(b); _e->setBuffer(B(b), o, i); }
- (void)setVisibleFunctionTable:(id<MTLVisibleFunctionTable>)t atBufferIndex:(NSUInteger)i { FLHIT(); if (id<MTLBuffer> b = fl_vft_buffer(t)) [self setBuffer:b offset:0 atIndex:i]; }   // L3-0396
- (void)setVisibleFunctionTables:(const id<MTLVisibleFunctionTable> __unsafe_unretained *)ts withBufferRange:(NSRange)r { for (NSUInteger k = 0; k < r.length; k++) [self setVisibleFunctionTable:ts[k] atBufferIndex:r.location + k]; }
- (void)setBufferOffset:(NSUInteger)o atIndex:(NSUInteger)i { FLHIT(); _e->setBufferOffset(o, i); }
- (void)setBytes:(const void *)b length:(NSUInteger)l atIndex:(NSUInteger)i { FLHIT(); _e->setBytes(b, l, i); }
- (void)setTexture:(id<MTLTexture>)t atIndex:(NSUInteger)i {
    FLHIT(); REF(t); _e->setTexture(T(t), i);
    if (FLITexture *root = fl_over_surface((FLITexture *)t)) _surfaces[i] = root; else _surfaces.erase(i);
}
- (void)setSamplerState:(id<MTLSamplerState>)s atIndex:(NSUInteger)i { FLHIT(); REF(s); _e->setSamplerState(S(s), i); }
- (void)setThreadgroupMemoryLength:(NSUInteger)l atIndex:(NSUInteger)i { FLHIT(); _e->setThreadgroupMemoryLength(l, i); }
- (void)setBuffers:(id<MTLBuffer> const *)b offsets:(const NSUInteger *)o withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setBuffer:b[k] offset:o ? o[k] : 0 atIndex:r.location + k]; }
- (void)setTextures:(id<MTLTexture> const *)t withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setTexture:t[k] atIndex:r.location + k]; }
- (void)setSamplerStates:(id<MTLSamplerState> const *)s withRange:(NSRange)r { FLHIT(); for (NSUInteger k = 0; k < r.length; k++) [self setSamplerState:s[k] atIndex:r.location + k]; }
- (void)dispatchThreadgroups:(MTLSize)g threadsPerThreadgroup:(MTLSize)t { FLHIT(); [self fl_paint]; _e->dispatchThreadgroups({ g.width, g.height, g.depth }, { t.width, t.height, t.depth }); }
- (void)dispatchThreads:(MTLSize)g threadsPerThreadgroup:(MTLSize)t { FLHIT(); [self fl_paint]; _e->dispatchThreads({ g.width, g.height, g.depth }, { t.width, t.height, t.depth }); }
- (void)dispatchThreadgroupsWithIndirectBuffer:(id<MTLBuffer>)ib indirectBufferOffset:(NSUInteger)io threadsPerThreadgroup:(MTLSize)t {   // Indium 0073
    FLHIT(); REF(ib); [self fl_paint]; _e->dispatchThreadgroups(B(ib), io, { t.width, t.height, t.depth });
}
- (void)memoryBarrierWithScope:(MTLBarrierScope)s {}
- (void)useResource:(id<MTLResource>)r usage:(MTLResourceUsage)u { REF(r); }
- (void)useResources:(const id<MTLResource> *)r count:(NSUInteger)n usage:(MTLResourceUsage)u { for (NSUInteger k = 0; k < n; k++) REF(r[k]); }
- (void)useHeap:(id<MTLHeap>)h {}   // lab 3 v76 (L3-0388)
- (void)useHeaps:(const id<MTLHeap> *)h count:(NSUInteger)n {}
@end

// Drawables -----------------------------------------------------------------------------------------------------
@interface FLIDrawable : FLIObject <CAMetalDrawable>
- (void)fl_presentNow;
@end

static dispatch_queue_t fl_present_queue(void) {
    static dispatch_queue_t q; static dispatch_once_t once;
    dispatch_once(&once, ^{ q = dispatch_queue_create("frostline.indium.present", DISPATCH_QUEUE_SERIAL); });
    return q;
}

// lab 3 v54 L3-0305: copy a texture's level 0 into its IOSurface (row by row: the surface's rows may be padded)
static dispatch_queue_t fl_present_queue(void);
static void fl_surface_refresh(FLITexture *t);
static size_t fl_surface_bpe(MTLPixelFormat f);
static void fl_surface_writeback(FLITexture *t) {
    FLITexture *root = fl_over_surface(t);
    IOSurfaceRef s = root->_surface;
    if (root->_plane) {   // metal-batch 12-06: the copy below writes the surface's base (plane 0); a plane's texture is never written back
        static std::atomic<long> pl{0}; if (++pl <= 3) FLLOG("iosurface writeback skipped: texture of plane %lu", (unsigned long)root->_plane);
        return;
    }
    size_t bpe = fl_surface_bpe(root->_fmt), sw = IOSurfaceGetWidth(s), sh = IOSurfaceGetHeight(s), sbpr = IOSurfaceGetBytesPerRow(s);
    size_t w = MIN(root->_w, sw), h = MIN(root->_h, sh), rb = w * bpe, n = rb * h;
    if (!bpe || !w || !h || IOSurfaceGetBytesPerElement(s) != bpe || rb > sbpr) {
        static std::atomic<long> bad{0}; if (++bad <= 3) FLLOG("iosurface writeback skipped: texture %lux%lu fmt=%lu, surface %zux%zu bpe=%zu bpr=%zu",
            (unsigned long)root->_w, (unsigned long)root->_h, (unsigned long)root->_fmt, sw, sh, (size_t)IOSurfaceGetBytesPerElement(s), sbpr);
        return;
    }
    static std::shared_ptr<Indium::CommandQueue> q = fl_idev->newCommandQueue();
    static std::shared_ptr<Indium::Buffer> staging; static size_t stagingSize;
    std::unique_lock<std::recursive_mutex> guard(fl_gpu_lock);
    if (stagingSize < n) { staging = fl_idev->newBuffer(n, Indium::ResourceOptions::StorageModeShared); stagingSize = n; }
    auto cb = q->commandBuffer(); auto bl = cb->blitCommandEncoder();
    bl->copy(root->_t, 0, 0, { 0, 0, 0 }, { w, h, 1 }, staging, 0, rb, n); bl->endEncoding(); cb->commit();
    // on the GPU itself: this thread holds the lock, and the thread that reports completion may stand in an app's handler that wants it, or be this one
    cb->waitUntilExecuted();
    IOSurfaceLock(s, 0, NULL);
    uint8_t *dst = (uint8_t *)IOSurfaceGetBaseAddress(s); const uint8_t *src = (const uint8_t *)staging->contents();
    if (dst) for (size_t y = 0; y < h; y++) memcpy(dst + y * sbpr, src + y * rb, rb);
    uint32_t seed = 0; IOSurfaceUnlock(s, 0, &seed); root->_seed = seed;   // texture and surface agree again: no upload back
    guard.unlock();
    static std::atomic<long> wn{0}; long k = ++wn;
    if (k <= 3 || (fl_trace && (k & (k - 1)) == 0)) FLLOG("iosurface writeback #%ld %zux%zu fmt=%lu surface bpr=%zu%s", k, w, h, (unsigned long)root->_fmt, sbpr, dst ? "" : " (no base address)");
}

// lab 3 v61 L3-0333: MTLSharedEvent as a CPU-signalled counter (wgpu builds its fences on shared events). A command buffer's
// encodeSignalEvent:value: sets the value when that command buffer completes (Indium executes a command buffer in order);
// listeners run on their dispatch queue once the value is reached. Cross-process handles are not provided (nil).
@interface FLISharedEvent : FLIObject <MTLSharedEvent>
- (void)fl_signal:(uint64_t)v;
@end
@implementation FLISharedEvent { std::atomic<uint64_t> _value; NSMutableArray *_pending; }
+ (Protocol *)fl_protocol { return @protocol(MTLSharedEvent); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (uint64_t)signaledValue { return _value.load(); }
- (void)setSignaledValue:(uint64_t)v { [self fl_signal:v]; }
- (void)fl_signal:(uint64_t)v {
    NSArray *due = nil;
    @synchronized (self) {
        _value.store(v);
        if (_pending.count) {
            NSMutableArray *keep = [NSMutableArray array], *fire = [NSMutableArray array];
            for (NSArray *e in _pending) [([e[0] unsignedLongLongValue] <= v ? fire : keep) addObject:e];
            _pending = keep; due = fire;
        }
    }
    for (NSArray *e in due) {
        MTLSharedEventListener *l = e[1]; MTLSharedEventNotificationBlock b = e[2]; uint64_t at = [e[0] unsignedLongLongValue];
        dispatch_async(l.dispatchQueue ?: dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{ b((id<MTLSharedEvent>)self, at); });
    }
}
- (void)notifyListener:(MTLSharedEventListener *)l atValue:(uint64_t)v block:(MTLSharedEventNotificationBlock)b {
    BOOL now;
    @synchronized (self) { now = _value.load() >= v; if (!now) { if (!_pending) _pending = [NSMutableArray array]; [_pending addObject:@[@(v), l ?: [MTLSharedEventListener new], [b copy]]]; } }
    if (now) dispatch_async(l.dispatchQueue ?: dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{ b((id<MTLSharedEvent>)self, v); });
}
- (MTLSharedEventHandle *)newSharedEventHandle { return nil; }
- (BOOL)waitUntilSignaledValue:(uint64_t)v timeoutMS:(uint64_t)ms {
    double end = fl_now_ms() + (double)ms;
    while (_value.load() < v) { if (fl_now_ms() >= end) return NO; usleep(200); }
    return YES;
}
@end

// L3-0418 kill switch: FROSTLINE_INDIUM_CB_ORDER=0 reports completion as soon as Indium does (pre-v86), even before the
// scheduled handlers ran. Default 1. (The weak _lastWriter and the monotonic status have no switch: the old forms are the bug.)
static bool fl_cb_order(void) {
    static const bool enabled = [] {
        const char *e = getenv("FROSTLINE_INDIUM_CB_ORDER");
        return !(e && e[0] == '0');
    }();
    return enabled;
}
@implementation FLICommandBuffer {
    @public std::shared_ptr<Indium::CommandBuffer> _cb; id<MTLCommandQueue> _queue; NSMutableArray *_completed, *_scheduled, *_present;
    std::atomic<NSUInteger> _status; BOOL _committed; dispatch_group_t _done; double _commitMs; NSMutableSet *_refs, *_painted;
    @public FLIOrderPlace *_place;   // guarded by the queue
    dispatch_group_t _scheduling;   // entered by commit, left once the scheduled handlers have run
    dispatch_group_t _submitted;   // entered by commit, left when Indium has the buffer or has refused it, before any handler runs
    std::once_flag _surfacesOnce;
    NSThread *_handlerThread;   // the thread running them, whose waitUntilScheduled does not wait for itself
    // L3-0418: completion waits for the scheduled handlers (Metal's order). _finishing: fl_finish is claimed, by whoever
    // saw both done. _failed: Indium refused the commit
    BOOL _schedDone, _gpuDone, _failed, _finishing;
    NSMutableArray *_signals;   // lab 3 v61 L3-0333: (shared event, value) pairs set at completion
    NSMutableDictionary *_userDictionary;
    @public NSMutableArray *_vsnap;   // L3-0392 diagnostic: [buffer, offset, bytes at encode] of small draws (pass log)
}
- (void)fl_retain:(id)o { @synchronized (self) { if (!_refs) _refs = [NSMutableSet set]; [_refs addObject:o]; } }
- (void)fl_paints:(FLITexture *)t { @synchronized (self) { if (!_painted) _painted = [NSMutableSet set]; [_painted addObject:t]; } }
- (void)fl_snap:(id<MTLBuffer>)b offset:(NSUInteger)o length:(NSUInteger)n {
    const uint8_t *c = (const uint8_t *)((FLIBuffer *)b)->_b->contents(); if (!c || o + n > ((FLIBuffer *)b)->_length) return;
    @synchronized (self) { if (!_vsnap) _vsnap = [NSMutableArray array]; [_vsnap addObject:@[b, @(o), [NSData dataWithBytes:c + o length:n]]]; }
}
// lab 3 v63 (L3-0349): Metal's command buffers carry a mutable userDictionary (MTLToolsCommandBuffer, MTLIOAccelCommandBuffer).
// MPS keeps its per-buffer state in it: it stores a new array there, releases its own reference and goes on using the
// array, so a nil dictionary freed it at once (Flutter's image resize through MPSImageBilinearScale: SIGSEGV in objc_msgSend).
- (NSMutableDictionary *)userDictionary { @synchronized (self) { if (!_userDictionary) _userDictionary = [NSMutableDictionary dictionary]; return _userDictionary; } }
+ (Protocol *)fl_protocol { return @protocol(MTLCommandBuffer); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (id<MTLCommandQueue>)commandQueue { return _queue; }
- (BOOL)retainedReferences { return YES; }
- (MTLCommandBufferErrorOption)errorOptions { return MTLCommandBufferErrorOptionNone; }
- (MTLCommandBufferStatus)status { return (MTLCommandBufferStatus)_status.load(); }
// L3-0418: status only moves forward. commit used to store Scheduled after Indium had already reported completion on its
// event thread (or inside commit), leaving a finished command buffer Scheduled for good.
- (void)fl_advance:(MTLCommandBufferStatus)s { NSUInteger c = _status.load(); while (c < (NSUInteger)s && !_status.compare_exchange_weak(c, (NSUInteger)s)) {} }
- (NSError *)error { return nil; }
- (id<MTLLogContainer>)logs { return nil; }
- (CFTimeInterval)kernelStartTime { return 0; }
- (CFTimeInterval)kernelEndTime { return 0; }
- (CFTimeInterval)GPUStartTime { return 0; }
- (CFTimeInterval)GPUEndTime { return 0; }
- (void)pushDebugGroup:(NSString *)s {}
- (void)popDebugGroup {}
- (void)enqueue { [(FLICommandQueue *)_queue fl_enqueue:self]; [self fl_advance:MTLCommandBufferStatusEnqueued]; }
- (void)addScheduledHandler:(MTLCommandBufferHandler)h { FLHIT(); @synchronized (self) { [_scheduled addObject:[h copy]]; } }
- (void)addCompletedHandler:(MTLCommandBufferHandler)h { FLHIT(); @synchronized (self) { [_completed addObject:[h copy]]; } }
- (void)presentDrawable:(id<MTLDrawable>)d { FLHIT(); [_present addObject:d]; }
- (void)presentDrawable:(id<MTLDrawable>)d atTime:(CFTimeInterval)t { [self presentDrawable:d]; }
- (void)presentDrawable:(id<MTLDrawable>)d afterMinimumDuration:(CFTimeInterval)t { [self presentDrawable:d]; }
- (void)encodeWaitForEvent:(id<MTLEvent>)e value:(uint64_t)v {}
- (void)encodeSignalEvent:(id<MTLEvent>)e value:(uint64_t)v {
    if (![(id)e isKindOfClass:[FLISharedEvent class]]) return;
    @synchronized (self) { if (!_signals) _signals = [NSMutableArray array]; [_signals addObject:@[e, @(v)]]; }
}
- (id<MTLRenderCommandEncoder>)renderCommandEncoderWithDescriptor:(MTLRenderPassDescriptor *)p {
    FLHIT();
    Indium::RenderPassDescriptor rp {};
    int last = -1;
    for (int i = 0; i < 8; i++) if (p.colorAttachments[i].texture) last = i;
    for (int i = 0; i <= last; i++) {
        MTLRenderPassColorAttachmentDescriptor *a = p.colorAttachments[i];
        Indium::RenderPassColorAttachmentDescriptor c {};
        c.texture = T(a.texture); c.level = a.level; c.slice = a.slice; c.depthPlane = a.depthPlane;
        c.resolveTexture = T(a.resolveTexture); c.resolveLevel = a.resolveLevel; c.resolveSlice = a.resolveSlice; c.resolveDepthPlane = a.resolveDepthPlane;
        c.loadAction = fl_cast<Indium::LoadAction>(a.loadAction); c.storeAction = fl_cast<Indium::StoreAction>(a.storeAction);
        c.clearColor = Indium::ClearColor(a.clearColor.red, a.clearColor.green, a.clearColor.blue, a.clearColor.alpha);
        rp.colorAttachments.push_back(c);
        if (a.texture) ((FLITexture *)a.texture)->_lastWriter = self;
        if (a.resolveTexture) ((FLITexture *)a.resolveTexture)->_lastWriter = self;
    }
    if (p.depthAttachment.texture) {
        MTLRenderPassDepthAttachmentDescriptor *a = p.depthAttachment; Indium::RenderPassDepthAttachmentDescriptor d {};
        d.texture = T(a.texture); d.level = a.level; d.slice = a.slice; d.resolveTexture = T(a.resolveTexture);
        d.loadAction = fl_cast<Indium::LoadAction>(a.loadAction); d.storeAction = fl_cast<Indium::StoreAction>(a.storeAction); d.clearDepth = a.clearDepth;
        rp.depthAttachment = d;
    }
    if (p.stencilAttachment.texture) {
        MTLRenderPassStencilAttachmentDescriptor *a = p.stencilAttachment; Indium::RenderPassStencilAttachmentDescriptor s {};
        s.texture = T(a.texture); s.level = a.level; s.slice = a.slice; s.resolveTexture = T(a.resolveTexture);
        s.loadAction = fl_cast<Indium::LoadAction>(a.loadAction); s.storeAction = fl_cast<Indium::StoreAction>(a.storeAction); s.clearStencil = a.clearStencil;
        rp.stencilAttachment = s;
    }
    rp.renderTargetWidth = p.renderTargetWidth; rp.renderTargetHeight = p.renderTargetHeight; rp.renderTargetArrayLength = p.renderTargetArrayLength;
    rp.defaultRasterSampleCount = p.defaultRasterSampleCount;
    if (p.visibilityResultBuffer) { rp.visibilityResultBuffer = B(p.visibilityResultBuffer); [self fl_retain:p.visibilityResultBuffer]; }
    FLIRenderEncoder *e = [FLIRenderEncoder new]; e->_cb = self;
    if (fl_plog()) { static std::atomic<long> pn{0}; e->_plog = true; e->_pn = ++pn; e->_seq = [NSMutableString string]; }
    if (fl_trace || e->_plog) {
        NSMutableString *ds = [NSMutableString string];
        for (int i = 0; i <= last; i++) { MTLRenderPassColorAttachmentDescriptor *a = p.colorAttachments[i];
            [ds appendFormat:@"c%d=%p %lux%lu f%lu L%lu S%lu clear(%.2f,%.2f,%.2f,%.2f) ", i, (__bridge void *)a.texture, (unsigned long)a.texture.width, (unsigned long)a.texture.height,
                (unsigned long)a.texture.pixelFormat, (unsigned long)a.loadAction, (unsigned long)a.storeAction, a.clearColor.red, a.clearColor.green, a.clearColor.blue, a.clearColor.alpha];
            if (e->_plog) [ds appendFormat:@"[s%lu st%lu u%lu lv%lu sl%lu r=%p] ", (unsigned long)a.texture.sampleCount, (unsigned long)a.texture.storageMode, (unsigned long)a.texture.usage, (unsigned long)a.level, (unsigned long)a.slice, (__bridge void *)a.resolveTexture]; }
        if (e->_plog && p.stencilAttachment.texture) [ds appendFormat:@"st=%p f%lu L%lu S%lu clear=%u ", (__bridge void *)p.stencilAttachment.texture, (unsigned long)p.stencilAttachment.texture.pixelFormat,
            (unsigned long)p.stencilAttachment.loadAction, (unsigned long)p.stencilAttachment.storeAction, p.stencilAttachment.clearStencil];
        if (p.depthAttachment.texture) [ds appendFormat:@"d=%p f%lu L%lu S%lu clear=%.2f", (__bridge void *)p.depthAttachment.texture, (unsigned long)p.depthAttachment.texture.pixelFormat,
            (unsigned long)p.depthAttachment.loadAction, (unsigned long)p.depthAttachment.storeAction, p.depthAttachment.clearDepth];
        e->_desc = ds;
    }
    for (int i = 0; i <= last; i++) { if (p.colorAttachments[i].texture) [self fl_retain:p.colorAttachments[i].texture]; if (p.colorAttachments[i].resolveTexture) [self fl_retain:p.colorAttachments[i].resolveTexture]; }
    if (p.depthAttachment.texture) [self fl_retain:p.depthAttachment.texture];
    if (p.stencilAttachment.texture) [self fl_retain:p.stencilAttachment.texture];
    try { e->_e = _cb->renderCommandEncoder(rp); }
    catch (const std::exception& ex) { FLLOG("renderCommandEncoder: %s", ex.what()); return nil; }
    return e;
}
- (id<MTLBlitCommandEncoder>)blitCommandEncoder { FLHIT(); FLIBlitEncoder *e = [FLIBlitEncoder new]; e->_cb = self; e->_e = _cb->blitCommandEncoder(); return e; }
- (id<MTLBlitCommandEncoder>)blitCommandEncoderWithDescriptor:(MTLBlitPassDescriptor *)d { return [self blitCommandEncoder]; }
- (id<MTLComputeCommandEncoder>)computeCommandEncoder { FLHIT(); FLIComputeEncoder *e = [FLIComputeEncoder new]; e->_cb = self; e->_e = _cb->computeCommandEncoder(); return e; }
- (id<MTLComputeCommandEncoder>)computeCommandEncoderWithDispatchType:(MTLDispatchType)t {
    FLHIT(); FLIComputeEncoder *e = [FLIComputeEncoder new]; e->_cb = self; e->_e = _cb->computeCommandEncoder(fl_cast<Indium::DispatchType>(t)); return e;
}
- (id<MTLComputeCommandEncoder>)computeCommandEncoderWithDescriptor:(MTLComputePassDescriptor *)d { return [self computeCommandEncoderWithDispatchType:d.dispatchType]; }
// the textures over an IOSurface that this buffer drew into, nil for none
- (NSArray *)fl_surfacesIn:(NSSet *)refs painted:(NSSet *)painted {
    NSMutableArray *surfaces = nil;
    for (id r in refs) {
        if (![r isKindOfClass:[FLITexture class]]) continue;
        FLITexture *t = (FLITexture *)r;
        if (t->_lastWriter == self && fl_over_surface(t)) { if (!surfaces) surfaces = [NSMutableArray array]; [surfaces addObject:t]; }
    }
    for (FLITexture *t in painted) if (![surfaces containsObject:t]) { if (!surfaces) surfaces = [NSMutableArray array]; [surfaces addObject:t]; }
    return surfaces;
}
// Once for each buffer: the app may have handed the surface on, and a second copy would overwrite what is drawn there now. Who comes second waits for the first.
- (void)fl_writeSurfaces:(NSArray *)surfaces painted:(NSSet *)painted {
    std::call_once(_surfacesOnce, [&] { for (FLITexture *t in surfaces) fl_surface_writeback(t); for (FLITexture *t in painted) t->_painting--; });
}
- (void)fl_finish {
    static std::atomic<long> done{0}; long dn = ++done;
    NSArray *vs = nil; if (fl_plog_path) { @synchronized (self) { vs = _vsnap; _vsnap = nil; } }
    for (NSArray *e in vs) {   // L3-0392 diagnostic: did a draw's vertices change between encoding and completion?
        FLIBuffer *b = e[0]; NSUInteger o = [e[1] unsignedLongValue]; NSData *d = e[2]; const uint8_t *c = (const uint8_t *)b->_b->contents();
        if (c && memcmp(c + o, d.bytes, d.length)) fl_plog_line("vertex bytes changed before completion: buffer %p offset %lu (%lu bytes)", (__bridge void *)b, (unsigned long)o, (unsigned long)d.length);
    }
    { double d = fl_now_ms() - _commitMs; double cur = fl_cb_ms.load(); while (!fl_cb_ms.compare_exchange_weak(cur, cur + d)) {} fl_cb_n++; }
    if (dn <= 2 || (fl_trace && (dn & (dn - 1)) == 0)) FLLOG("command buffer completed #%ld (%.1f ms after commit)", dn, fl_now_ms() - _commitMs);
    [self fl_advance:MTLCommandBufferStatusCompleted];
    NSArray *present, *hs;
    @synchronized (self) { present = [_present copy]; hs = [_completed copy]; [_completed removeAllObjects]; }
    NSSet *refs, *painted; @synchronized (self) { refs = _refs; _refs = nil; painted = _painted; _painted = nil; }
    // lab 3 v54 L3-0305: a texture made with newTextureWithDescriptor:iosurface:plane: is GPU memory of its own, so what
    // this command buffer drew into it is copied into the IOSurface before anyone is told the work completed. Apps that
    // present IOSurfaces themselves (Compose Multiplatform's CMPMetalLayer sets the surface as layer contents from a
    // completed handler) otherwise show an untouched surface: Twine stayed white (MEASURED lab 3 v54). The copy needs a
    // GPU round trip, so it runs on the present queue, never on the thread that reports completion.
    NSArray *surfaces = [self fl_surfacesIn:refs painted:painted];
    if (surfaces) {
        dispatch_async(fl_present_queue(), ^{
            [self fl_writeSurfaces:surfaces painted:painted];
            [self fl_finishHandlers:present handlers:hs];
            (void)refs;
        });
        return;
    }
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ (void)refs; });   // released after completion
    [self fl_finishHandlers:present handlers:hs];
}
- (void)fl_finishHandlers:(NSArray *)present handlers:(NSArray *)hs {
    NSArray *signals; @synchronized (self) { signals = _signals; _signals = nil; }
    for (NSArray *sv in signals) [(FLISharedEvent *)sv[0] fl_signal:[sv[1] unsignedLongLongValue]];
    for (id d in present) {
        if ([d isKindOfClass:[FLIDrawable class]]) dispatch_async(fl_present_queue(), ^{ [(FLIDrawable *)d fl_presentNow]; });
        else [d present];
    }
    for (MTLCommandBufferHandler h in hs) h(self);
    fl_rp_end_work();
    dispatch_group_leave(_done);
}
- (void)commit {
    FLHIT();
    @synchronized (self) {
        if (_committed) return;
        dispatch_group_enter(_done); if (!_scheduling) _scheduling = dispatch_group_create(); dispatch_group_enter(_scheduling);
        _submitted = dispatch_group_create(); dispatch_group_enter(_submitted);
        _committed = YES;
    }
    fl_rp_begin_work();   // ended once, in fl_finish
    NSArray *used; NSSet *painted; @synchronized (self) { used = _refs.allObjects; painted = _painted; }
    for (id r in used) if ([r isKindOfClass:[FLITexture class]]) fl_surface_refresh((FLITexture *)r);   // metal-batch 12-07
    // after the refresh: a kernel may write a part of the surface or read what it writes, and the whole of it is copied back
    for (FLITexture *t in painted) t->_painting++;
    [self fl_advance:MTLCommandBufferStatusCommitted]; _commitMs = fl_now_ms();
    if (fl_plog_state.load() == 1) { static std::atomic<long> cn{0}; fl_plog_line("commit cb#%ld present=%lu", ++cn, (unsigned long)_present.count); }
    [(FLICommandQueue *)_queue fl_commit:self];
}
- (void)dealloc {
    FLIOrderPlace *place = _place;
    if (place && !_committed) {   // enqueued and dropped: what was committed behind it must still run
        FLICommandQueue *queue = (FLICommandQueue *)_queue;
        @synchronized (queue) { place->_abandoned = YES; }
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ [queue fl_drain]; });
    }
}
- (void)fl_submit {
    FLICommandBuffer *me = self;   // retained until completion
    _cb->addCompletedHandler([me](std::shared_ptr<Indium::CommandBuffer>) { [me fl_gpuCompleted]; });
    try { FLLOCK; _cb->commit(); }
    catch (const std::exception& e) { FLLOG("commit: %s", e.what()); _failed = YES; dispatch_group_leave(_submitted); return; }
    [self fl_advance:MTLCommandBufferStatusScheduled];
    dispatch_group_leave(_submitted);
    // one command buffer at a time on the GPU: a wait for Indium's completion, which needs no app code to run
    if (fl_trace && getenv("FROSTLINE_INDIUM_SYNC")) { static std::atomic<long> n{0}; long k = ++n; _cb->waitUntilCompleted(); if (k <= 40) FLLOG("command buffer #%ld done (sync)", k); }
    BOOL none; @synchronized (self) { none = !_scheduled.count; if (none) _schedDone = YES; }
    if (none) dispatch_group_leave(_scheduling);
}
// The GPU can finish inside fl_submit: L3-0418 holds that completion back until the queue has left its drain.
- (void)fl_afterSubmit {
    BOOL fin;
    @synchronized (self) {
        if (_failed) { _schedDone = YES; fin = !_finishing; } else fin = _schedDone && _gpuDone && fl_cb_order() && !_finishing;
        if (fin) _finishing = YES;
    }
    if (_failed) dispatch_group_leave(_scheduling);
    if (fin) [self fl_finish];
}
- (void)fl_runScheduled {
    NSArray *sched; @synchronized (self) { if (_schedDone) return; sched = [_scheduled copy]; _handlerThread = NSThread.currentThread; }
    for (MTLCommandBufferHandler h in sched) h(self);
    // L3-0418: if the GPU finished while the scheduled handlers ran (or before), completion is reported now, after them
    BOOL fin; @synchronized (self) { _handlerThread = nil; _schedDone = YES; fin = _gpuDone && fl_cb_order() && !_finishing; if (fin) _finishing = YES; }
    dispatch_group_leave(_scheduling);
    if (fin) [self fl_finish];
}
- (void)fl_gpuCompleted {
    BOOL now; @synchronized (self) { _gpuDone = YES; now = (_schedDone || !fl_cb_order()) && !_finishing; if (now) _finishing = YES; }
    if (now) [self fl_finish];   // else the queue or the scheduled handlers report it
}
- (void)fl_wait { if (_committed) dispatch_group_wait(_done, DISPATCH_TIME_FOREVER); }
- (void)waitUntilScheduled {
    FLHIT();
    @synchronized (self) { if (!_committed || _handlerThread == NSThread.currentThread) return; }
    dispatch_group_wait(_scheduling, DISPATCH_TIME_FOREVER);
}
- (void)waitUntilCompleted { FLHIT(); [self fl_wait]; }
// SPI (RenderBox, which draws SwiftUI's shader effects): commit, and return once the GPU has the work. The caller may then hand an IOSurface that the
// buffer draws into to another process: a GPU's own fence makes that reader wait. Ours has none, and the surface gets its pixels by a copy, so with
// such a surface this returns when the copy is made. It waits for no handler: an app may call it inside a completed handler.
- (void)commitAndWaitUntilSubmitted {
    FLHIT();
    NSSet *refs, *painted; @synchronized (self) { refs = [_refs copy]; painted = _painted; }   // before the commit: completion lets go of them
    NSArray *surfaces = [self fl_surfacesIn:refs painted:painted];
    [self commit];
    dispatch_group_wait(_submitted, DISPATCH_TIME_FOREVER);
    if (!surfaces || _failed) return;
    try { _cb->waitUntilExecuted(); }
    catch (const std::exception& e) { FLLOG("commitAndWaitUntilSubmitted: %s", e.what()); return; }
    [self fl_writeSurfaces:surfaces painted:painted];
}
@end

@implementation FLICommandQueue { @public std::shared_ptr<Indium::CommandQueue> _q; NSMutableArray *_order; BOOL _draining; }
- (void)fl_place:(FLICommandBuffer *)c {   // under @synchronized (self)
    if (c->_place) return;
    if (!_order) _order = [NSMutableArray array];
    c->_place = [FLIOrderPlace new]; [_order addObject:c->_place];
}
- (void)fl_enqueue:(FLICommandBuffer *)c { @synchronized (self) { [self fl_place:c]; } }
- (void)fl_commit:(FLICommandBuffer *)c {
    @synchronized (self) { [self fl_place:c]; c->_place->_buffer = c; }
    [self fl_drain];
}
// One thread at a time submits, from the head while it is committed; a commit made meanwhile is picked up by that loop.
// No app code runs until the drain is over: a handler may commit another buffer of this queue and wait for it.
- (void)fl_drain {
    @synchronized (self) { if (_draining) return; _draining = YES; }
    NSMutableArray *submitted = [NSMutableArray array];
    for (;;) {
        FLICommandBuffer *head = nil;
        @synchronized (self) {
            FLIOrderPlace *p;
            while ((p = _order.firstObject) && p->_abandoned) [_order removeObjectAtIndex:0];
            if (!p || !p->_buffer) { _draining = NO; break; }
            head = p->_buffer; p->_buffer = nil;
            [_order removeObjectAtIndex:0];
        }
        [head fl_submit];
        [submitted addObject:head];
    }
    // first the completions already due, which wait for nothing; then the scheduled handlers, which may
    for (FLICommandBuffer *c in submitted) [c fl_afterSubmit];
    for (FLICommandBuffer *c in submitted) [c fl_runScheduled];
}
+ (Protocol *)fl_protocol { return @protocol(MTLCommandQueue); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (id<MTLCommandBuffer>)commandBuffer {
    FLHIT();
    FLICommandBuffer *c = [FLICommandBuffer new];
    c->_cb = _q->commandBuffer(); c->_queue = self; c->_completed = [NSMutableArray array]; c->_scheduled = [NSMutableArray array];
    c->_present = [NSMutableArray array]; c->_done = dispatch_group_create(); c->_status = MTLCommandBufferStatusNotEnqueued;
    return c;
}
- (id<MTLCommandBuffer>)commandBufferWithUnretainedReferences { return [self commandBuffer]; }
- (id<MTLCommandBuffer>)commandBufferWithDescriptor:(MTLCommandBufferDescriptor *)d { FLHIT(); return [self commandBuffer]; }
- (void)insertDebugCaptureBoundary {}
- (void)addResidencySet:(id<MTLResidencySet>)r {}
- (void)removeResidencySet:(id<MTLResidencySet>)r {}
@end

// Frame statistics (FROSTLINE_INDIUM_FRAMESTATS=1): present-to-present interval, the wait for the last writer, the
// readback or wrap time, and the main-queue delay and CATransaction time of the contents swap.
struct fl_stats_t { std::mutex m; double last = 0; std::vector<double> iv, wait, prep, mq, ca; long reused = 0, created = 0, fallback = 0, coolForced = 0, reuseInUse = 0, dropped = 0, trimmed = 0; };
static fl_stats_t fl_stats;
static double fl_pct(std::vector<double> v, double p) { if (v.empty()) return 0; std::sort(v.begin(), v.end()); return v[std::min(v.size() - 1, (size_t)(p * (v.size() - 1) + 0.5))]; }
static double fl_mean(const std::vector<double>& v) { double t = 0; for (double x : v) t += x; return v.empty() ? 0 : t / v.size(); }
static void fl_stats_frame(double now, double wait, double prep) {
    if (!fl_framestats) return;
    std::lock_guard<std::mutex> g(fl_stats.m);
    if (fl_stats.last > 0) fl_stats.iv.push_back(now - fl_stats.last);
    fl_stats.last = now; fl_stats.wait.push_back(wait); fl_stats.prep.push_back(prep);
}
static void fl_stats_main(double mq, double ca) {
    if (!fl_framestats) return;
    std::lock_guard<std::mutex> g(fl_stats.m);
    fl_stats.mq.push_back(mq); fl_stats.ca.push_back(ca);
    if (fl_stats.ca.size() < (size_t)fl_framestats) return;
    size_t n = fl_stats.iv.size(); double sum = 0; for (double x : fl_stats.iv) sum += x;
    FLLOG("framestats mode=%s frames=%zu interval_ms p50=%.1f p90=%.1f mean=%.1f fps=%.1f wait_ms p50=%.1f p90=%.1f prep_ms p50=%.2f p90=%.2f "
          "mainq_ms p50=%.1f p90=%.1f ca_ms p50=%.2f p90=%.2f mean=%.2f surfaces created=%ld reused=%ld (in use %ld) failed=%ld cool_forced=%ld frames_replaced=%ld trimmed=%ld",
          fl_present_readback ? "readback" : "linear", n, fl_pct(fl_stats.iv, .5), fl_pct(fl_stats.iv, .9), n ? sum / n : 0, sum > 0 ? 1000.0 * n / sum : 0,
          fl_pct(fl_stats.wait, .5), fl_pct(fl_stats.wait, .9), fl_pct(fl_stats.prep, .5), fl_pct(fl_stats.prep, .9),
          fl_pct(fl_stats.mq, .5), fl_pct(fl_stats.mq, .9), fl_pct(fl_stats.ca, .5), fl_pct(fl_stats.ca, .9), fl_mean(fl_stats.ca),
          fl_stats.created, fl_stats.reused, fl_stats.reuseInUse, fl_stats.fallback, fl_stats.coolForced, fl_stats.dropped, fl_stats.trimmed);
    fl_stats.iv.clear(); fl_stats.wait.clear(); fl_stats.prep.clear(); fl_stats.mq.clear(); fl_stats.ca.clear(); fl_stats.last = 0;
}

// Linear drawable textures, per layer. A presented frame is copied out of its texture into an IOSurface (below), so the
// texture is free again once that copy is done: nothing outside this file reads it. A texture of another size or format
// is dropped.
@interface FLIDrawablePool : NSObject { @public NSMutableArray<FLITexture *> *_free; std::mutex _m; }
@end
@implementation FLIDrawablePool
@end
static const void *kFLLinearPoolKey = &kFLLinearPoolKey;
static void fl_linear_return(FLIDrawablePool *pool, FLITexture *t) {
    if (!pool || !t) return;
    std::lock_guard<std::mutex> g(pool->_m);
    if (pool->_free.count < 6) [pool->_free addObject:t];
}

// metal-batch-5: a presented frame reaches DisplayHost as an IOSurface set
// as layer contents. IOSurface memory is DisplayHost's own (runtime/arm-display/iosurface_remote.c), mapped by the app and
// by the render server alike, so CoreAnimation's commit carries a reference to the surface. A CGImage's bitmap was sent
// instead as an out-of-line Mach message that darlingserver copied on its one worker thread: 12.7 MB per frame at 3x,
// which queued every other Mach message on the device behind the frames (Swifty360's video decoder starved; MEASURED, 419
// copies of 12,669,496 bytes in 8 s; an IOSurface-contents app 0 copies over 1 MB). The frame is copied into a surface of
// the layer's pool under IOSurfaceLock; the unlock moves the surface's seed.
// lab 3 v56 L3-0310 holds for surfaces: the display can still compose from contents that were just replaced, so a replaced
// surface cools before it is drawn into again: FROSTLINE_INDIUM_POOL_COOL_FRAMES (default 2) later frames were presented
// and FROSTLINE_INDIUM_POOL_COOL_MS (default 100) passed; FROSTLINE_INDIUM_POOL_COOL=0 reuses at once. Until then another
// surface is made (at most 6 per layer, then the oldest replaced one is taken).
@interface FLIPresentSurface : NSObject { @public IOSurfaceRef _s; size_t _w, _h; long _relFrame; double _relMs; }
@end
@implementation FLIPresentSurface
- (void)dealloc { if (_s) CFRelease(_s); }
@end
@interface FLISurfacePool : NSObject {
    @public NSMutableArray<FLIPresentSurface *> *_free; FLIPresentSurface *_shown, *_pending; NSMutableArray *_waiting; bool _posted; long _frames; std::mutex _m;
    double _lastTakeMs, _sizeMs; size_t _curW, _curH, _prevW, _prevH;
}
@end
@implementation FLISurfacePool
@end
static const void *kFLSurfacePoolKey = &kFLSurfacePoolKey;
static long fl_cool_frames = 2; static double fl_cool_ms = 100;
// FROSTLINE_INDIUM_FRAMESTAMP=1 (diagnostic): the frame's number as 16 blocks of 24x24 px (white = 1, MSB first)
// at the left of the middle row, then a white and a black reference block, so a capture shows which frame it composed.
static int fl_framestamp = 0;
static void fl_stamp(uint8_t *dst, size_t bpr, size_t w, size_t h, unsigned n) {
    if (w < 18 * 24 || h < 48) return;
    for (int i = 0; i < 18; i++) {
        uint32_t v = i < 16 ? (((n >> (15 - i)) & 1) ? 0xffffffffu : 0xff000000u) : (i == 16 ? 0xffffffffu : 0xff000000u);
        for (size_t y = h / 2; y < h / 2 + 24; y++) { uint32_t *r = (uint32_t *)(dst + y * bpr) + i * 24; for (int x = 0; x < 24; x++) r[x] = v; }
    }
}
// Review 7 (REVIEW-indium-iosurface-present): free surfaces are trimmed to one when a layer has not presented for
// FROSTLINE_INDIUM_POOL_IDLE_MS (default 1000; 0 = never) and on a memory warning or entering the background, so a
// static or hidden scene does not keep ~6 x w x h x 4 bytes (76 MB at 3x) of surfaces it is not using.
// The timer also drops the previous size's free surfaces FL_SURFACE_PREV_MS after a size change: a change back within
// that time reuses them (rotation, review 6), and they hold no memory after it.
static NSHashTable *fl_pools; static std::mutex fl_pools_m;
static const double FL_SURFACE_PREV_MS = 10000;
// idleMs: trim a pool that has not taken a surface for that long (0 = now: memory warning, background;
// INFINITY = never, only the previous size's expiry runs).
static size_t fl_surface_trim(double idleMs, NSUInteger keep) {
    NSArray *pools; { std::lock_guard<std::mutex> g(fl_pools_m); pools = fl_pools.allObjects; }
    double now = fl_now_ms(); size_t n = 0; NSMutableArray *drop = [NSMutableArray array];
    for (FLISurfacePool *pool in pools) {
        std::lock_guard<std::mutex> g(pool->_m);
        bool trim = idleMs <= 0 || now - pool->_lastTakeMs >= idleMs;   // 0: every pool, even one that took a surface after now
        if (trim || now - pool->_sizeMs >= FL_SURFACE_PREV_MS)   // other sizes go first, so a trim keeps a current-size one
            for (NSUInteger i = 0; i < pool->_free.count;) {
                FLIPresentSurface *c = pool->_free[i];
                if (c->_w != pool->_curW || c->_h != pool->_curH) { [drop addObject:c]; [pool->_free removeObjectAtIndex:i]; n++; } else i++;
            }
        if (!trim) continue;
        // the newest go: the oldest (front) has cooled, so the next present reuses it instead of creating one
        while (pool->_free.count > keep) { [drop addObject:pool->_free.lastObject]; [pool->_free removeLastObject]; n++; }
    }
    [drop removeAllObjects];   // the surfaces are released here, outside the pools' locks
    if (n) { std::lock_guard<std::mutex> g(fl_stats.m); fl_stats.trimmed += n; }
    return n;
}
static void fl_surface_trim_start(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        fl_pools = [NSHashTable weakObjectsHashTable];
        for (NSString *name in @[ @"UIApplicationDidReceiveMemoryWarningNotification", @"UIApplicationDidEnterBackgroundNotification" ])
            [[NSNotificationCenter defaultCenter] addObserverForName:name object:nil queue:nil usingBlock:^(NSNotification *note) {
                size_t n = fl_surface_trim(0, 1);
                FLLOG("present surfaces: %s trimmed %zu free surface(s)", note.name.UTF8String, n);
            }];
        const char *v = getenv("FROSTLINE_INDIUM_POOL_IDLE_MS"); double idle = v ? atof(v) : 1000;
        if (idle <= 0) idle = INFINITY;
        // at least once a second, so the previous size's expiry runs with idle trimming off or a long idle time
        double period = fmin(idle, 1000);
        // a static strong reference: under ARC a local source is released at the end of this block and never fires
        // (MEASURED metal-batch-7: a map idle for 10 s trimmed nothing)
        static dispatch_source_t t; t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_global_queue(QOS_CLASS_UTILITY, 0));
        dispatch_source_set_timer(t, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(period * NSEC_PER_MSEC)), (uint64_t)(period * NSEC_PER_MSEC), (uint64_t)(period * NSEC_PER_MSEC / 4));
        dispatch_source_set_event_handler(t, ^{ fl_surface_trim(idle, 1); });
        dispatch_resume(t);
    });
}
static FLISurfacePool *fl_surface_pool(CAMetalLayer *layer) {
    @synchronized (layer) {
        FLISurfacePool *pool = objc_getAssociatedObject(layer, kFLSurfacePoolKey);
        if (!pool) { pool = [FLISurfacePool new]; pool->_free = [NSMutableArray array]; pool->_waiting = [NSMutableArray array];
                     pool->_lastTakeMs = fl_now_ms();
                     objc_setAssociatedObject(layer, kFLSurfacePoolKey, pool, OBJC_ASSOCIATION_RETAIN);
                     fl_surface_trim_start();
                     std::lock_guard<std::mutex> g(fl_pools_m); [fl_pools addObject:pool]; }
        return pool;
    }
}
static FLIPresentSurface *fl_surface_take(CAMetalLayer *layer, size_t w, size_t h) {
    FLISurfacePool *pool = fl_surface_pool(layer);
    FLIPresentSurface *ps = nil; bool forced = false;
    {   std::lock_guard<std::mutex> g(pool->_m);
        double now = fl_now_ms(); long frames = pool->_frames; pool->_lastTakeMs = now;
        if (pool->_curW != w || pool->_curH != h) { pool->_prevW = pool->_curW; pool->_prevH = pool->_curH; pool->_curW = w; pool->_curH = h; pool->_sizeMs = now; }
        for (NSUInteger i = 0; i < pool->_free.count && !ps;) {   // oldest first
            FLIPresentSurface *c = pool->_free[i];
            if (c->_w != w || c->_h != h) { i++; continue; }   // another size stays for one change back (rotation), review 6
            if (frames - c->_relFrame >= fl_cool_frames && now - c->_relMs >= fl_cool_ms) { ps = c; [pool->_free removeObjectAtIndex:i]; break; }
            i++;
        }
        if (!ps) {   // no cooled surface of this size: drop surfaces of sizes other than this one and the last other one
            for (NSUInteger i = 0; i < pool->_free.count;) {
                FLIPresentSurface *c = pool->_free[i];
                bool here = c->_w == w && c->_h == h, prev = c->_w == pool->_prevW && c->_h == pool->_prevH;
                if (!here && !prev) [pool->_free removeObjectAtIndex:i]; else i++;
            }
            NSUInteger same = 0; FLIPresentSurface *first = nil;
            for (FLIPresentSurface *c in pool->_free) if (c->_w == w && c->_h == h) { same++; if (!first) first = c; }
            if (same >= 5) { ps = first; [pool->_free removeObject:first]; forced = true; }
        }
    }
    if (ps) {
        bool inUse = fl_framestats && IOSurfaceIsInUse(ps->_s);   // measured only with frame statistics on (one XPC call)
        std::lock_guard<std::mutex> g(fl_stats.m); fl_stats.reused++; if (forced) fl_stats.coolForced++; if (inUse) fl_stats.reuseInUse++;
        return ps;
    }
    NSDictionary *props = @{ (id)kIOSurfaceWidth: @(w), (id)kIOSurfaceHeight: @(h), (id)kIOSurfaceBytesPerElement: @4,
                             (id)kIOSurfacePixelFormat: @((uint32_t)'BGRA') };
    IOSurfaceRef s = IOSurfaceCreate((__bridge CFDictionaryRef)props);
    if (!s || !IOSurfaceGetBaseAddress(s) || IOSurfaceGetBytesPerRow(s) < w * 4) {
        static std::atomic<unsigned long long> hits{0};
        fl_limit_hit(hits, "metal-present-surface", w * h * 4, 0, "n/a", "frame dropped");
        if (s) CFRelease(s);
        std::lock_guard<std::mutex> g(fl_stats.m); fl_stats.fallback++;
        return nil;
    }
    CGColorSpaceRef cs = layer.colorspace ? CGColorSpaceRetain(layer.colorspace) : CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CFPropertyListRef pl = cs ? CGColorSpaceCopyPropertyList(cs) : NULL;
    if (pl) { IOSurfaceSetValue(s, kIOSurfaceColorSpace, pl); CFRelease(pl); }
    CGColorSpaceRelease(cs);
    ps = [FLIPresentSurface new]; ps->_s = s; ps->_w = w; ps->_h = h; ps->_relFrame = 0; ps->_relMs = 0;
    std::lock_guard<std::mutex> g(fl_stats.m); fl_stats.created++;
    return ps;
}
// On the main queue, after ps became the layer's contents: the surface it replaced starts to cool (frames of this layer).
static void fl_surface_shown(FLISurfacePool *pool, FLIPresentSurface *ps) {
    std::lock_guard<std::mutex> g(pool->_m);
    pool->_frames++;
    FLIPresentSurface *old = pool->_shown; pool->_shown = ps;
    if (!old || old == ps) return;
    old->_relFrame = pool->_frames; old->_relMs = fl_now_ms();
    // the cap of 6 free surfaces is per size: the previous size's free surfaces stay for a change back (rotation, review 6)
    // until a third size, a trim, or FL_SURFACE_PREV_MS after the change (fl_surface_trim)
    // a surface of neither the current nor the previous size (a third size within one frame) is not kept
    if ((old->_w != pool->_curW || old->_h != pool->_curH) && (old->_w != pool->_prevW || old->_h != pool->_prevH)) return;
    NSUInteger same = 0;
    for (FLIPresentSurface *c in pool->_free) if (c->_w == old->_w && c->_h == old->_h) same++;
    if (same < 6) [pool->_free addObject:old];
    else { static std::atomic<unsigned long long> hits{0}; fl_limit_hit(hits, "metal-present-surface-pool", same + 1, 6, "n/a", "dropped"); }
}
// Rows of 4-byte pixels; swap exchanges bytes 0 and 2 (RGBA drawables into the BGRA surface).
static void fl_copy_rows(uint8_t *dst, size_t dbpr, const uint8_t *src, size_t sbpr, size_t w, size_t h, bool swap) {
    size_t rb = w * 4;
    if (!swap && dbpr == sbpr) { memcpy(dst, src, sbpr * (h - 1) + rb); return; }
    for (size_t y = 0; y < h; y++) {
        const uint8_t *s = src + y * sbpr; uint8_t *d = dst + y * dbpr;
        if (!swap) { memcpy(d, s, rb); continue; }
        const uint32_t *s32 = (const uint32_t *)s; uint32_t *d32 = (uint32_t *)d;
        for (size_t x = 0; x < w; x++) { uint32_t p = s32[x]; d32[x] = (p & 0xff00ff00u) | ((p & 0xffu) << 16) | ((p >> 16) & 0xffu); }
    }
}

@implementation FLIDrawable {
    @public FLITexture *_texture; __weak CAMetalLayer *_layer; NSUInteger _id; CFTimeInterval _presentedTime;
    NSMutableArray *_presentedHandlers; dispatch_semaphore_t _pool; BOOL _returned; FLIDrawablePool *_linear;
    std::atomic<bool> _rpOpen;   // counted in fl_rp_state until shown or freed
}
+ (Protocol *)fl_protocol { return @protocol(CAMetalDrawable); }
- (id<MTLTexture>)texture { return _texture; }
- (CAMetalLayer *)layer { return _layer; }
- (NSUInteger)drawableID { return _id; }
- (CFTimeInterval)presentedTime { return _presentedTime; }
- (void)addPresentedHandler:(MTLDrawablePresentedHandler)h { @synchronized (self) { [_presentedHandlers addObject:[h copy]]; } }
- (void)fl_return { @synchronized (self) { if (_returned) return; _returned = YES; } dispatch_semaphore_signal(_pool); }
- (void)fl_rpClose { if (_rpOpen.exchange(false)) fl_rp_end_work(); }
- (void)dealloc { if (!_returned) dispatch_semaphore_signal(_pool); [self fl_rpClose]; }
static void fl_dump_present(long frame, size_t w, size_t h, size_t rb, const uint8_t *bytes);
- (void)fl_presentNow {
    FLITexture *t = _texture; CAMetalLayer *layer = _layer;
    if (fl_plog_state.load() == 1) fl_plog_line("presentNow tex=%p layer=%p", (__bridge void *)t, (__bridge void *)layer);
    if (!t || !layer) { [self fl_return]; return; }
    double t0 = fl_now_ms();
    { FLICommandBuffer *lw = t->_lastWriter; [lw fl_wait]; }   // L3-0418: a retained load, never a message to a dying writer
    double tw = fl_now_ms();
    FLIPresentSurface *ps = fl_surface_take(layer, t->_w, t->_h);
    if (!ps) { fl_linear_return(_linear, t); [self fl_return]; return; }
    bool swap = !(t->_fmt == MTLPixelFormatBGRA8Unorm || t->_fmt == MTLPixelFormatBGRA8Unorm_sRGB);
    IOSurfaceLock(ps->_s, 0, NULL);
    uint8_t *dst = (uint8_t *)IOSurfaceGetBaseAddress(ps->_s); size_t dbpr = IOSurfaceGetBytesPerRow(ps->_s);
    Indium::TextureHostMapping hm;
    if (_linear && t->_t->hostMapping(0, 0, hm) && hm.bytesPerRow >= t->_w * 4) {
        // the render target is host memory: its rows go straight into the surface, and the texture back to its pool
        fl_copy_rows(dst, dbpr, (const uint8_t *)hm.contents, hm.bytesPerRow, t->_w, t->_h, swap);
        fl_linear_return(_linear, t);
    } else {
        // read back through a shared buffer (the drawable texture is private storage)
        size_t rb = t->_w * 4, n = rb * t->_h;
        static std::shared_ptr<Indium::CommandQueue> q = fl_idev->newCommandQueue();
        static std::shared_ptr<Indium::Buffer> staging; static size_t stagingSize;
        std::unique_lock<std::recursive_mutex> guard(fl_gpu_lock);
        if (stagingSize < n) { staging = fl_idev->newBuffer(n, Indium::ResourceOptions::StorageModeShared); stagingSize = n; }
        auto cb = q->commandBuffer(); auto bl = cb->blitCommandEncoder();
        bl->copy(t->_t, 0, 0, { 0, 0, 0 }, { t->_w, t->_h, 1 }, staging, 0, rb, n); bl->endEncoding(); cb->commit(); cb->waitUntilExecuted();   // as in replaceRegion
        fl_copy_rows(dst, dbpr, (const uint8_t *)staging->contents(), rb, t->_w, t->_h, swap);
    }
    [self fl_return];
    if (fl_plog_state.load() == 1 && t->_w > 8 && t->_h > 300) {   // L3-0392 diagnostic: three pixels down the middle column
        size_t x = t->_w / 2;
        auto at = [&](size_t y) { const uint8_t *p = dst + y * dbpr + x * 4; return [NSString stringWithFormat:@"%02x%02x%02x%02x", p[0], p[1], p[2], p[3]]; };
        fl_plog_line("present bgra opaque=%d px(%zu,100)=%s px(%zu,300)=%s px(%zu,%zu)=%s", (int)layer.opaque,
            x, at(100).UTF8String, x, at(300).UTF8String, x, t->_h - 40, at(t->_h - 40).UTF8String);
    }
    long frame = ++fl_frames;
    if (fl_framestamp && dst) fl_stamp(dst, dbpr, t->_w, t->_h, (unsigned)frame);
    fl_dump_present(frame, t->_w, t->_h, dbpr, dst);
    uint32_t seed = 0; IOSurfaceUnlock(ps->_s, 0, &seed);
    double readMs = fl_now_ms() - t0;
    fl_stats_frame(fl_now_ms(), tw - t0, fl_now_ms() - tw);
    double tq = fl_now_ms();
    if (frame <= 3 || (frame & (frame - 1)) == 0) {
        long n = fl_cb_n.exchange(0); double ms = fl_cb_ms.exchange(0);
        FLLOG("present frame=%ld %lux%lu t_ms=%.0f copy_ms=%.1f surface bpr=%zu draws_total=%ld cb_mean_ms=%.1f (n=%ld)", frame, (unsigned long)t->_w, (unsigned long)t->_h,
              fl_now_ms(), readMs, dbpr, fl_draws.load(), n ? ms / n : 0.0, n);
    }
    // One frame at most waits for the main queue per layer: a newer frame takes its place, and the surface it replaces goes
    // straight back to the pool (it was never shown). Without this a slow main thread let frames pile up, each holding a
    // surface, so every present made a new one (MEASURED, lab 3: main queue 32 s behind, 822 surfaces made in 60 s).
    FLISurfacePool *pool = fl_surface_pool(layer);
    bool post = false, dropped = false;
    {   std::lock_guard<std::mutex> g(pool->_m);
        FLIPresentSurface *old = pool->_pending; pool->_pending = ps;
        if (old) { old->_relFrame = LONG_MIN / 2; old->_relMs = -1e300; [pool->_free insertObject:old atIndex:0]; dropped = true; }
        [pool->_waiting addObject:self];
        if (!pool->_posted) { pool->_posted = true; post = true; }
    }
    if (dropped) { std::lock_guard<std::mutex> g(fl_stats.m); fl_stats.dropped++; }
    if (!post) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        double tm = fl_now_ms();
        FLIPresentSurface *show; NSArray<FLIDrawable *> *waiting;
        {   std::lock_guard<std::mutex> g(pool->_m);
            show = pool->_pending; pool->_pending = nil; pool->_posted = false;
            waiting = pool->_waiting; pool->_waiting = [NSMutableArray array];
        }
        if (!show) return;
        [CATransaction begin]; [CATransaction setDisableActions:YES];
        CALayer *sl = objc_getAssociatedObject(layer, kFLTexKey);
        if (!sl) { sl = [CALayer layer]; sl.name = @"FLIndiumPresent"; sl.contentsGravity = kCAGravityResize;
                   objc_setAssociatedObject(layer, kFLTexKey, sl, OBJC_ASSOCIATION_RETAIN); [layer addSublayer:sl]; }
        if (!CGRectEqualToRect(sl.frame, layer.bounds)) sl.frame = layer.bounds;
        sl.contentsScale = layer.contentsScale; sl.contents = (__bridge id)show->_s;
        [CATransaction commit];
        fl_surface_shown(pool, show);
        fl_rp_frame_shown();
        for (FLIDrawable *d in waiting) [d fl_rpClose];
        fl_stats_main(tm - tq, fl_now_ms() - tm);
        CFTimeInterval now = CACurrentMediaTime();
        for (FLIDrawable *d in waiting) {   // the last one is the frame shown; earlier ones were replaced (presentedTime 0)
            NSArray *hs; @synchronized (d) { hs = [d->_presentedHandlers copy]; [d->_presentedHandlers removeAllObjects]; }
            d->_presentedTime = d == waiting.lastObject ? now : 0;
            for (MTLDrawablePresentedHandler h in hs) h(d);
        }
    });
}
- (void)present { FLHIT(); FLIDrawable *me = self; dispatch_async(fl_present_queue(), ^{ [me fl_presentNow]; }); }
- (void)presentAtTime:(CFTimeInterval)t { [self present]; }
- (void)presentAfterMinimumDuration:(CFTimeInterval)d { [self present]; }
@end

// Device ----------------------------------------------------------------------------------------------------------
// ---------------------------------------------------------------------------------------------------------------
// lab 3 v62 (L3-0345): pipeline reflection. The reflection: forms returned nil, so a caller that binds uniforms by name
// (GPUImage3: "Tried to access value of missing uniform: threshold", MEASURED by the build stream) found nothing, for any
// library. The data is the AIR metadata Iridium already reads with the translation (Indium::Function::argumentInfo():
// !air.vertex/fragment/kernel parameter nodes: air.buffer/texture/sampler, air.location_index, air.arg_name,
// air.arg_type_name, air.arg_type_size, air.arg_type_align_size and a buffer's air.struct_type_info members). The objects are
// subclasses of Metal's own MTLArgument / MTLStructType / MTLStructMember / MTL*PipelineReflection classes (Swift reads
// reflection.fragmentArguments as [MTLArgument] and checks the element class), and each argument also conforms to
// MTLBinding / MTLBufferBinding / MTLTextureBinding for the iOS 16 *Bindings arrays. Not reported (Iridium keeps none of it):
// nested struct and array member types (a member's dataType is its own scalar/vector/matrix type, or Struct with no
// structType), pointer types, threadgroup arguments, access (ReadOnly). FROSTLINE_INDIUM_REFLECTION=0 restores nil.
static MTLDataType fl_scalar_type(const std::string& t0) {
    std::string t = t0;
    if (t.rfind("packed_", 0) == 0) t = t.substr(7);
    static const struct { const char *base; MTLDataType one; } bases[] = {
        {"float", MTLDataTypeFloat}, {"half", MTLDataTypeHalf}, {"int", MTLDataTypeInt}, {"uint", MTLDataTypeUInt},
        {"short", MTLDataTypeShort}, {"ushort", MTLDataTypeUShort}, {"char", MTLDataTypeChar}, {"uchar", MTLDataTypeUChar},
        {"bool", MTLDataTypeBool}, {"long", MTLDataTypeLong}, {"ulong", MTLDataTypeULong}, {"bfloat", MTLDataTypeBFloat},
    };
    for (auto& b : bases) {
        size_t n = strlen(b.base);
        if (t.compare(0, n, b.base) != 0) continue;
        std::string rest = t.substr(n);
        if (rest.empty()) return b.one;
        if (rest.size() == 1 && rest[0] >= '2' && rest[0] <= '4') return (MTLDataType)(b.one + (rest[0] - '1'));
        if (rest.size() == 3 && rest[1] == 'x' && b.one == MTLDataTypeFloat) {   // floatCxR: Float2x2 .. Float4x4 in column-major order
            int c = rest[0] - '0', r = rest[2] - '0';
            if (c >= 2 && c <= 4 && r >= 2 && r <= 4) return (MTLDataType)(MTLDataTypeFloat2x2 + (c - 2) * 3 + (r - 2));
        }
        if (rest.size() == 3 && rest[1] == 'x' && b.one == MTLDataTypeHalf) {
            int c = rest[0] - '0', r = rest[2] - '0';
            if (c >= 2 && c <= 4 && r >= 2 && r <= 4) return (MTLDataType)(MTLDataTypeHalf2x2 + (c - 2) * 3 + (r - 2));
        }
    }
    return MTLDataTypeNone;
}
static MTLDataType fl_member_type(const std::string& t) {
    MTLDataType d = fl_scalar_type(t);
    return d != MTLDataTypeNone ? d : (t.empty() ? MTLDataTypeNone : MTLDataTypeStruct);
}
static bool fl_reflection_on() { static int on = -1; if (on < 0) { const char *v = getenv("FROSTLINE_INDIUM_REFLECTION"); on = !(v && !strcmp(v, "0")); } return on; }

@interface FLIStructMember : MTLStructMember @end
@implementation FLIStructMember { @public NSString *_n; NSUInteger _o; MTLDataType _t; }
- (NSString *)name { return _n; }
- (NSUInteger)offset { return _o; }
- (MTLDataType)dataType { return _t; }
- (MTLStructType *)structType { return nil; }
- (MTLArrayType *)arrayType { return nil; }
- (MTLTextureReferenceType *)textureReferenceType { return nil; }
- (MTLPointerType *)pointerType { return nil; }
- (NSUInteger)argumentIndex { return 0; }
- (NSString *)description { return [NSString stringWithFormat:@"<FLIStructMember %@ offset=%lu type=%ld>", _n, (unsigned long)_o, (long)_t]; }
@end
@interface FLIStructType : MTLStructType @end
@implementation FLIStructType { @public NSArray<MTLStructMember *> *_m; }
- (NSArray<MTLStructMember *> *)members { return _m; }
- (MTLStructMember *)memberByName:(NSString *)name { for (MTLStructMember *m in _m) if ([m.name isEqualToString:name]) return m; return nil; }
- (MTLDataType)dataType { return MTLDataTypeStruct; }
@end
@interface FLIArgument : MTLArgument @end
@implementation FLIArgument {
    @public NSString *_n; MTLArgumentType _k; NSUInteger _i, _size, _align; MTLDataType _dt; FLIStructType *_st;
    MTLTextureType _tt; MTLDataType _tdt; BOOL _depth;
}
- (NSString *)name { return _n; }
- (MTLArgumentType)type { return _k; }
- (MTLBindingAccess)access { return MTLBindingAccessReadOnly; }
- (NSUInteger)index { return _i; }
- (BOOL)isActive { return YES; }
- (BOOL)isUsed { return YES; }
- (BOOL)isArgument { return NO; }
- (NSUInteger)bufferAlignment { return _align; }
- (NSUInteger)bufferDataSize { return _size; }
- (MTLDataType)bufferDataType { return _dt; }
- (MTLStructType *)bufferStructType { return _st; }
- (MTLPointerType *)bufferPointerType { return nil; }
- (NSUInteger)threadgroupMemoryAlignment { return 0; }
- (NSUInteger)threadgroupMemoryDataSize { return 0; }
- (MTLTextureType)textureType { return _tt; }
- (MTLDataType)textureDataType { return _tdt; }
- (BOOL)isDepthTexture { return _depth; }
- (NSUInteger)arrayLength { return 1; }
- (NSString *)description { return [NSString stringWithFormat:@"<FLIArgument %@ type=%ld index=%lu size=%lu members=%@>", _n, (long)_k, (unsigned long)_i, (unsigned long)_size, _st ? _st->_m : @"-"]; }
@end
// One class per kind: the *Bindings arrays hold id<MTLBinding>, and a caller tells a buffer from a texture with `as? MTLBufferBinding`.
// The protocols are added at load, not declared in @interface (MTLArgument's -type is MTLArgumentType, MTLBinding's MTLBindingType).
@interface FLIBufferArgument : FLIArgument @end
@implementation FLIBufferArgument
+ (void)load { class_addProtocol(self, @protocol(MTLBinding)); class_addProtocol(self, @protocol(MTLBufferBinding)); }
@end
@interface FLITextureArgument : FLIArgument @end
@implementation FLITextureArgument
+ (void)load { class_addProtocol(self, @protocol(MTLBinding)); class_addProtocol(self, @protocol(MTLTextureBinding)); }
@end
@interface FLISamplerArgument : FLIArgument @end
@implementation FLISamplerArgument
+ (void)load { class_addProtocol(self, @protocol(MTLBinding)); }
@end
@interface FLIRenderReflection : MTLRenderPipelineReflection @end
@implementation FLIRenderReflection { @public NSArray *_v, *_f; }
- (NSArray<MTLArgument *> *)vertexArguments { return _v; }
- (NSArray<MTLArgument *> *)fragmentArguments { return _f; }
- (NSArray<MTLArgument *> *)tileArguments { return @[]; }
- (NSArray<id<MTLBinding>> *)vertexBindings { return _v; }
- (NSArray<id<MTLBinding>> *)fragmentBindings { return _f; }
- (NSArray<id<MTLBinding>> *)tileBindings { return @[]; }
- (NSArray<id<MTLBinding>> *)objectBindings { return @[]; }
- (NSArray<id<MTLBinding>> *)meshBindings { return @[]; }
@end
@interface FLIComputeReflection : MTLComputePipelineReflection @end
@implementation FLIComputeReflection { @public NSArray *_a; }
- (NSArray<MTLArgument *> *)arguments { return _a; }
- (NSArray<id<MTLBinding>> *)bindings { return _a; }
@end

// lab 3 v64 (L3-0354): -[MTLFunction vertexAttributes] / stageInputAttributes from the AIR [[stage_in]] parameters
// (air.vertex_input: air.location_index, air.arg_name, air.arg_type_name; Iridium's argument info, indium 0030). They were
// empty, so an app that builds its MTLVertexDescriptor from the vertex function's attributes (Organic Maps' Drape, every
// pipeline) made pipelines with no vertex input: every stage-in attribute read zero, each draw collapsed to one point and put
// no fragment on screen (MEASURED lab 3 v64: the screen quad's buffer was right, its pipeline had no vertex descriptor).
@interface FLIVertexAttribute : MTLVertexAttribute @end
@implementation FLIVertexAttribute { @public NSString *_n; NSUInteger _i; MTLDataType _t; }
- (NSString *)name { return _n; }
- (NSUInteger)attributeIndex { return _i; }
- (MTLDataType)attributeType { return _t; }
- (BOOL)isActive { return YES; }
- (BOOL)isPatchData { return NO; }
- (BOOL)isPatchControlPointData { return NO; }
@end
static NSArray *fl_vertex_attributes(id fn) {
    if (!fn || ![fn isKindOfClass:[FLIFunction class]] || !((FLIFunction *)fn)->_f) return @[];
    std::vector<Indium::ArgumentInfo> infos;
    try { FLLOCK; infos = ((FLIFunction *)fn)->_f->argumentInfo(); } catch (const std::exception& ex) { FLLOG("vertex attributes %s: %s", ((FLIFunction *)fn).name.UTF8String, ex.what()); }
    NSMutableArray *out = [NSMutableArray array];
    for (auto& a : infos) {
        if (a.kind != Indium::ArgumentKind::VertexInput) continue;
        FLIVertexAttribute *v = [FLIVertexAttribute new];
        v->_n = [NSString stringWithUTF8String:a.name.c_str()]; v->_i = a.index; v->_t = fl_scalar_type(a.typeName);
        [out addObject:v];
    }
    [out sortUsingComparator:^NSComparisonResult(FLIVertexAttribute *x, FLIVertexAttribute *y) { return x->_i < y->_i ? NSOrderedAscending : x->_i > y->_i ? NSOrderedDescending : NSOrderedSame; }];
    return out;
}

static NSArray *fl_reflect(id<MTLFunction> fn) {
    if (!fn || ![(id)fn isKindOfClass:[FLIFunction class]] || !((FLIFunction *)fn)->_f) return @[];
    std::vector<Indium::ArgumentInfo> infos;
    try { FLLOCK; infos = ((FLIFunction *)fn)->_f->argumentInfo(); } catch (const std::exception& ex) { FLLOG("reflection %s: %s", fn.name.UTF8String, ex.what()); }
    NSMutableArray *out = [NSMutableArray array];
    for (auto& a : infos) {
        if (a.kind == Indium::ArgumentKind::VertexInput) continue;   // a stage input, not a bound argument (vertexAttributes)
        FLIArgument *g = a.kind == Indium::ArgumentKind::Buffer ? [FLIBufferArgument new]
                       : a.kind == Indium::ArgumentKind::Texture ? (FLIArgument *)[FLITextureArgument new] : (FLIArgument *)[FLISamplerArgument new];
        g->_n = [NSString stringWithUTF8String:a.name.c_str()]; g->_i = a.index; g->_size = a.size; g->_align = a.alignment;
        g->_tt = MTLTextureType2D; g->_tdt = MTLDataTypeNone;
        switch (a.kind) {
        case Indium::ArgumentKind::Buffer: {
            g->_k = MTLArgumentTypeBuffer;
            if (!a.members.empty()) {
                NSMutableArray *ms = [NSMutableArray array];
                for (auto& m : a.members) {
                    FLIStructMember *sm = [FLIStructMember new];
                    sm->_n = [NSString stringWithUTF8String:m.name.c_str()]; sm->_o = m.offset; sm->_t = fl_member_type(m.typeName);
                    [ms addObject:sm];
                }
                FLIStructType *st = [FLIStructType new]; st->_m = ms; g->_st = st; g->_dt = MTLDataTypeStruct;
            } else {
                g->_dt = fl_member_type(a.typeName);
            }
            break;
        }
        case Indium::ArgumentKind::Texture: {
            g->_k = MTLArgumentTypeTexture;
            const std::string& t = a.typeName;   // e.g. texture2d<float, sample>, depth2d<float, sample>, texture2d_array<half, read>
            g->_depth = t.rfind("depth", 0) == 0;
            size_t lt = t.find('<');
            std::string kind = t.substr(0, lt), elem = lt == std::string::npos ? "" : t.substr(lt + 1, t.find_first_of(",>", lt) - lt - 1);
            auto ends = [&](const char *s) { return kind.size() >= strlen(s) && kind.compare(kind.size() - strlen(s), strlen(s), s) == 0; };
            g->_tt = ends("1d") ? MTLTextureType1D : ends("1d_array") ? MTLTextureType1DArray : ends("2d_array") ? MTLTextureType2DArray
                   : ends("2d_ms") ? MTLTextureType2DMultisample : ends("2d_ms_array") ? MTLTextureType2DMultisampleArray
                   : ends("cube_array") ? MTLTextureTypeCubeArray : ends("cube") ? MTLTextureTypeCube : ends("3d") ? MTLTextureType3D
                   : ends("_buffer") ? MTLTextureTypeTextureBuffer : MTLTextureType2D;
            g->_tdt = elem.empty() ? MTLDataTypeFloat : fl_scalar_type(elem);
            break;
        }
        case Indium::ArgumentKind::Sampler: g->_k = MTLArgumentTypeSampler; break;
        }
        [out addObject:g];
    }
    return out;
}
static MTLRenderPipelineReflection *fl_render_reflection(MTLRenderPipelineDescriptor *d) {
    if (!fl_reflection_on()) return nil;
    FLIRenderReflection *r = [FLIRenderReflection new]; r->_v = fl_reflect(d.vertexFunction); r->_f = fl_reflect(d.fragmentFunction);
    if (fl_trace) FLLOG("reflection %s: vertex %@ fragment %@", d.vertexFunction.name.UTF8String, r->_v, r->_f);
    return r;
}
static MTLComputePipelineReflection *fl_compute_reflection(id<MTLFunction> f) {
    if (!fl_reflection_on()) return nil;
    FLIComputeReflection *r = [FLIComputeReflection new]; r->_a = fl_reflect(f);
    if (fl_trace) FLLOG("reflection %s: %@", f.name.UTF8String, r->_a);
    return r;
}

// lab 3 v76 (L3-0388): a texture's bytes for heap accounting: every mip level, slice, depth and sample, 256-byte aligned
static NSUInteger fl_texture_bytes(MTLTextureDescriptor *d) {
    NSUInteger w = MAX(d.width, 1), h = MAX(d.height, 1), z = MAX(d.depth, 1), total = 0, mips = MAX(d.mipmapLevelCount, 1);
    for (NSUInteger m = 0; m < mips; m++) { total += ((w * h * z * fl_bpp(d.pixelFormat)) + 255) & ~(NSUInteger)255; w = MAX(w / 2, 1); h = MAX(h / 2, 1); z = MAX(z / 2, 1); }
    NSUInteger slices = MAX(d.arrayLength, 1) * (d.textureType == MTLTextureTypeCube || d.textureType == MTLTextureTypeCubeArray ? 6 : 1);
    return total * slices * MAX(d.sampleCount, 1);
}
static id<MTLHeap> fl_new_heap(MTLHeapDescriptor *d);

// lab 3 v144: -[MTLDevice architecture] (iOS 17+) answered nil, and MLX builds a std::string from its name (S14-fullmoon:
// "basic_string(const char*) __s != nullptr"). The device answers an architecture named like an Apple GPU's
// (applegpu_g<gen><class>; MLX reads the generation from the last three characters). FROSTLINE_INDIUM_ARCH overrides it.
@interface FLIArchitecture : NSObject <NSCopying>
@property (readonly, nonnull) NSString *name;
@end
@implementation FLIArchitecture
- (instancetype)initWithName:(NSString *)n { if ((self = [super init])) _name = [n copy]; return self; }
- (id)copyWithZone:(NSZone *)z { return self; }
@end

@interface FLIDevice : FLIObject <MTLDevice>
@end
@implementation FLIDevice
+ (Protocol *)fl_protocol { return @protocol(MTLDevice); }
// iOS 27's RealityKit takes the device `as! MTLDeviceSPI`, a protocol of Metal's own that no SDK declares, and ends the app when it is
// not one (MEASURED on 27.2: "Could not cast value of type 'FLIDevice' to 'MTLDeviceSPI'", every app that shows a RealityKit scene).
// What it then asks beyond MTLDevice is answered with 0, as every method that this device does not have. iOS 26 never asks: unchanged.
+ (void)load {
    if (![NSProcessInfo.processInfo isOperatingSystemAtLeastVersion:(NSOperatingSystemVersion){27, 0, 0}]) return;
    if (Protocol *own = objc_getProtocol("MTLDeviceSPI")) class_addProtocol(self, own);
}
- (NSString *)name { return [NSString stringWithFormat:@"Frostline Indium (%s)", fl_idev->name().c_str()]; }
- (uint64_t)registryID { return 0x46524f53544dULL; }
- (MTLArchitecture *)architecture {
    static FLIArchitecture *a; static dispatch_once_t once;
    dispatch_once(&once, ^{ const char *v = getenv("FROSTLINE_INDIUM_ARCH");
        a = [[FLIArchitecture alloc] initWithName:(v && *v) ? @(v) : @"applegpu_g13s"]; });
    return (MTLArchitecture *)a;
}
- (BOOL)isLowPower { return NO; }
- (BOOL)isHeadless { return NO; }
- (BOOL)isRemovable { return NO; }
- (BOOL)hasUnifiedMemory { return YES; }
- (uint64_t)recommendedMaxWorkingSetSize { return fl_idev->recommendedMaxWorkingSetSize(); }
- (NSUInteger)currentAllocatedSize { return 0; }
- (MTLSize)maxThreadsPerThreadgroup { return MTLSizeMake(256, 256, 64); }
- (NSUInteger)maxThreadgroupMemoryLength { return 32768; }
- (NSUInteger)maxBufferLength { return fl_idev->maxBufferLength(); }
- (NSUInteger)maxArgumentBufferSamplerCount { return 16; }
- (BOOL)areProgrammableSamplePositionsSupported { return NO; }
- (BOOL)areRasterOrderGroupsSupported { return NO; }
- (BOOL)isDepth24Stencil8PixelFormatSupported { return fl_idev->supportsDepth24Stencil8PixelFormat(); }
// No Apple GPU family's whole feature set is implemented, so families answer NO (Impeller then avoids framebuffer
// fetch, which needs Apple2, and compute subgroups). Flutter enables Metal on iOS on GPUFamily1_v3; the subset it
// needs (textures, render pipelines, blits) is what this device provides.
// lab 3 v45: FROSTLINE_INDIUM_APPLE_FAMILY=N also claims MTLGPUFamilyApple1..AppleN. Apple1 (every iOS GPU) means
// programmable blending: framebuffer fetch, which Indium now provides through input attachments in raster order
// (L3-0264). Rive chooses its framebuffer-fetch renderer on it instead of the atomic one. Default 0: Common1 only.
// Each family asked for is logged once.
- (BOOL)supportsFamily:(MTLGPUFamily)f {
    FLHIT();
    static int apple = -1; if (apple < 0) { const char *v = getenv("FROSTLINE_INDIUM_APPLE_FAMILY"); apple = fl_webgl_mode ? 3 : v ? atoi(v) : 0; }
    // lab 3 v145: Apple2 is the ASTC family. Indium decodes ASTC uploads (indium 0066: lavapipe has none), so Apple2 is
    // answered YES on its own: VectorKit picks its ASTC map textures on it, and without it asks for MTLPixelFormatInvalid
    // and aborts ("VectorKit received null texture from Metal"). FROSTLINE_INDIUM_ASTC=0: the old answer.
    static int astc = -1; if (astc < 0) { const char *v = getenv("FROSTLINE_INDIUM_ASTC"); astc = !(v && v[0] == '0'); }
    BOOL yes = f == MTLGPUFamilyCommon1 || (f >= MTLGPUFamilyApple1 && f < MTLGPUFamilyApple1 + apple) || (astc && f == MTLGPUFamilyApple2);
    static std::mutex m; static std::vector<long> asked;
    { std::lock_guard<std::mutex> g(m); if (std::find(asked.begin(), asked.end(), (long)f) == asked.end()) { asked.push_back((long)f); FLLOG("supportsFamily:%ld -> %s", (long)f, yes ? "YES" : "NO"); } }
    return yes;
}
- (BOOL)supportsFeatureSet:(MTLFeatureSet)fs { FLHIT(); return fs == MTLFeatureSet_iOS_GPUFamily1_v1 || fs == MTLFeatureSet_iOS_GPUFamily1_v2 || fs == MTLFeatureSet_iOS_GPUFamily1_v3; }
- (BOOL)supportsTextureSampleCount:(NSUInteger)n { return fl_idev->supportsTextureSampleCount((uint32_t)n); }
- (BOOL)supportsRaytracing { return NO; }
- (BOOL)supportsFunctionPointers { return NO; }
- (BOOL)supportsDynamicLibraries { return NO; }
- (BOOL)supports32BitFloatFiltering { return fl_idev->supports32BitFloatFiltering(); }   // Indium 0090: linear filtering of R32/RG32/RGBA32Float
- (BOOL)supports32BitMSAA { return NO; }
- (BOOL)supportsBCTextureCompression { return NO; }
- (BOOL)supportsPullModelInterpolation { return NO; }
- (BOOL)supportsShaderBarycentricCoordinates { return NO; }
- (BOOL)supportsQueryTextureLOD { return NO; }
- (BOOL)supportsCounterSampling:(MTLCounterSamplingPoint)p { return NO; }
- (MTLArgumentBuffersTier)argumentBuffersSupport { return MTLArgumentBuffersTier1; }
- (MTLReadWriteTextureTier)readWriteTextureSupport { return MTLReadWriteTextureTierNone; }
- (BOOL)supportsSeparateDepthStencil { return NO; }   // lab 3 v76: answered (was the missing-API 0); Indium has no separate depth/stencil
// rows of whole blocks of 4 texels, so that a texture over a buffer can also be drawn into (Indium 0111)
static size_t fl_surface_bpe(MTLPixelFormat f);
- (NSUInteger)minimumLinearTextureAlignmentForPixelFormat:(MTLPixelFormat)f { return MAX(16, 4 * fl_surface_bpe(f)); }
- (NSUInteger)minimumTextureBufferAlignmentForPixelFormat:(MTLPixelFormat)f { return 16; }
// lab 3 v131: texture size limits (newer MTLDevice properties) as Apple GPUs answer them, inside lavapipe's own
// (maxImageDimension2D 16384); unanswered they were 0 and DemoApp trapped sizing a texture from them.
- (NSUInteger)maxTextureWidth1D { return 16384; }
- (NSUInteger)maxTextureWidth2D { return 16384; }
- (NSUInteger)maxTextureHeight2D { return 16384; }
- (NSUInteger)maxTextureWidth3D { return 2048; }
- (NSUInteger)maxTextureHeight3D { return 2048; }
- (NSUInteger)maxTextureDepth3D { return 2048; }
- (NSUInteger)maxTextureDimensionCube { return 16384; }
- (NSUInteger)maxTextureArrayLayers { return 2048; }
// What Apple's frameworks ask of a device beside the public properties. The values are those of Apple's simulator device: its feature profile is the
// constant 1, and Metal's own -initFeatureQueries and -initLimits give the rest for that profile (read on iOS 26.5). Not answered they were 0:
// MetalPerformanceShaders took the maxTextureLayers for 0 and ended the app at an image of more than 4 channels, and MetalKit laid the vertex
// buffers of a mesh on top of each other for want of an alignment. A limit that nobody asks for has no method here.
- (NSUInteger)featureProfile { return 1; }
- (unsigned)maxTextureLayers { return 2048; }
- (unsigned)maxColorAttachments { return 8; }
- (unsigned)maxFragmentTextures { return 31; }
- (unsigned)maxFragmentSamplers { return 16; }
- (unsigned)maxComputeTextures { return 31; }
- (unsigned)maxComputeSamplers { return 16; }
- (unsigned)maxComputeThreadgroupMemory { return 16384; }
- (unsigned)maxViewportCount { return 1; }
- (unsigned)maxVertexAmplificationCount { return 1; }
- (float)maxLineWidth { return 16; }
- (float)maxPointSize { return 511; }
- (unsigned)minConstantBufferAlignmentBytes { return 256; }
- (unsigned)minBufferNoCopyAlignmentBytes { return 4096; }
- (unsigned)deviceLinearTextureAlignmentBytes { return 64; }
- (unsigned)iosurfaceTextureAlignmentBytes { return 16; }
- (unsigned)iosurfaceReadOnlyTextureAlignmentBytes { return 16; }
- (BOOL)supportsBaseVertexInstanceDrawing { return YES; }
- (BOOL)supportsMemorylessRenderTargets { return YES; }   // made as private ones
- (BOOL)supportsTextureSwizzle { return YES; }
- (BOOL)supportsTextureWriteRoundingMode:(NSUInteger)mode { return mode == 0; }   // the device's own way, the only one
- (NSString *)vendorName { return @"Apple"; }
- (NSString *)productName { return @"simulator"; }
- (NSString *)familyName { return @"iOS"; }
- (void)getDefaultSamplePositions:(MTLSamplePosition *)positions count:(NSUInteger)n {   // Metal's tables, and Vulkan's standard places
    static const MTLSamplePosition one[] = {{0.5f, 0.5f}}, two[] = {{0.75f, 0.75f}, {0.25f, 0.25f}}, four[] = {{0.375f, 0.125f}, {0.875f, 0.375f}, {0.125f, 0.625f}, {0.625f, 0.875f}},
        eight[] = {{0.5625f, 0.3125f}, {0.4375f, 0.6875f}, {0.8125f, 0.5625f}, {0.3125f, 0.1875f}, {0.1875f, 0.8125f}, {0.0625f, 0.4375f}, {0.6875f, 0.9375f}, {0.9375f, 0.0625f}};
    const MTLSamplePosition *from = n == 1 ? one : n == 2 ? two : n == 4 ? four : n == 8 ? eight : nullptr;
    if (from && positions) memcpy(positions, from, n * sizeof *from);
}
- (id<MTLCommandQueue>)newCommandQueue { FLHIT(); FLICommandQueue *q = [FLICommandQueue new]; q->_q = fl_idev->newCommandQueue(); return q; }
- (id<MTLCommandQueue>)newCommandQueueWithMaxCommandBufferCount:(NSUInteger)n { return [self newCommandQueue]; }
- (id<MTLCommandQueue>)newCommandQueueWithDescriptor:(MTLCommandQueueDescriptor *)d { return [self newCommandQueue]; }
- (FLIBuffer *)fl_buffer:(const void *)p length:(NSUInteger)len options:(MTLResourceOptions)o {
    FLIBuffer *b = [FLIBuffer new];
    try { FLLOCK; b->_b = p ? fl_idev->newBuffer(p, len ? len : 1, fl_res_options(o)) : fl_idev->newBuffer(len ? len : 1, fl_res_options(o)); }
    catch (const std::exception& e) { FLLOG("newBuffer %lu: %s", (unsigned long)len, e.what()); return nil; }
    if (!b->_b) return nil;
    b->_length = len; b->_options = o; return b;
}
- (id<MTLBuffer>)newBufferWithLength:(NSUInteger)len options:(MTLResourceOptions)o { FLHIT(); return [self fl_buffer:NULL length:len options:o]; }
- (id<MTLBuffer>)newBufferWithBytes:(const void *)p length:(NSUInteger)len options:(MTLResourceOptions)o { FLHIT(); return [self fl_buffer:p length:len options:o]; }
- (id<MTLBuffer>)newBufferWithBytesNoCopy:(void *)p length:(NSUInteger)len options:(MTLResourceOptions)o deallocator:(void (^)(void *, NSUInteger))d {
    // On iOS 27 the buffer is the caller's own memory (Indium 0123): what is written there later is drawn. The icon service of iOS 27 makes such
    // buffers. That it fills them only afterwards is a guess that nobody proved. iOS 26.5 keeps its copy until this was seen to be as good there.
    // The caller hears that it may free the memory when no command buffer uses it any more, not when this object goes.
    FLHIT(); void (^done)(void *, NSUInteger) = [d copy];
    std::shared_ptr<Indium::Buffer> own;
    if (fl_own_memory) try { FLLOCK; own = fl_idev->newBufferNoCopy(p, len, done ? std::function<void()>([done, p, len] { done(p, len); }) : std::function<void()>()); }
    catch (const std::exception& e) { FLLOG("newBufferNoCopy %lu: %s", (unsigned long)len, e.what()); }
    if (own) { FLIBuffer *b = [FLIBuffer new]; b->_b = own; b->_length = len; b->_options = o; return b; }
    // iOS 26.5, no whole pages, or a driver that takes no memory of others: copy once (later CPU writes to `p` are not seen; logged once)
    fl_note("copying", [self class], _cmd);
    FLIBuffer *b = [self fl_buffer:p length:len options:o]; if (b) { b->_noCopy = p; b->_dealloc = [d copy]; } return b;
}
- (id<MTLTexture>)newTextureWithDescriptor:(MTLTextureDescriptor *)d { FLHIT(); return fl_new_texture(d); }
// metal-batch 12-06: a texture made over an IOSurface starts with the surface's contents. Video frames reach Metal this way
// (CVMetalTextureCache: one texture per plane of a decoded YCbCr frame); without the upload they read as zeros and a
// SceneKit/SpriteKit video material drew solid green (G4-Swifty360, MEASURED lab 3). One copy of the plane at creation, clipped
// to the smaller of texture and plane (as the writeback clips). 12-07: CoreVideo keeps one texture per surface of the decoder's
// pool (Swifty360: 7 surfaces x 2 planes made in the first seconds, then none, MEASURED), so the copy is made again when a
// command buffer that uses the texture is committed and the surface's seed moved since the last copy (fl_surface_refresh);
// a copy only at creation froze the video. A texture the command buffer reaches only through an argument buffer is refreshed
// when the app declares it with useResource (Metal requires that); one read from a bindless slot without it is not. A format of unknown size, an element-size or row-pitch mismatch, or a texture that is not
// shared storage, uploads nothing and logs (the texture stays zero, as before): a private texture would wait on a blit, and
// from a completion handler that blit could never run. The texture is GPU memory of its own: CPU writes reach it at the next
// commit that uses it, and GPU writes reach the surface by fl_surface_writeback, which records the seed it leaves.
// The element size of the colour formats a texture over an IOSurface plane can have: CoreVideo's Metal-compatible ones, and the others of the
// same sizes, which an app may ask for over a surface of its own. 0 for any other: neither the copy in nor the copy back guesses a size, and
// both ask here, so what a kernel writes in part is never copied back over pixels that were not copied in.
static size_t fl_surface_bpe(MTLPixelFormat f) {
    switch (f) {
        case MTLPixelFormatA8Unorm: case MTLPixelFormatR8Unorm: case MTLPixelFormatR8Unorm_sRGB: case MTLPixelFormatR8Snorm: case MTLPixelFormatR8Uint:
        case MTLPixelFormatR8Sint: return 1;
        case MTLPixelFormatR16Unorm: case MTLPixelFormatR16Snorm: case MTLPixelFormatR16Float: case MTLPixelFormatR16Uint: case MTLPixelFormatR16Sint:
        case MTLPixelFormatRG8Unorm: case MTLPixelFormatRG8Unorm_sRGB: case MTLPixelFormatRG8Snorm: case MTLPixelFormatRG8Uint: case MTLPixelFormatRG8Sint: return 2;
        case MTLPixelFormatRGBA8Unorm: case MTLPixelFormatRGBA8Unorm_sRGB: case MTLPixelFormatRGBA8Snorm: case MTLPixelFormatRGBA8Uint: case MTLPixelFormatRGBA8Sint:
        case MTLPixelFormatBGRA8Unorm: case MTLPixelFormatBGRA8Unorm_sRGB: case MTLPixelFormatRGB10A2Unorm: case MTLPixelFormatBGR10A2Unorm: case MTLPixelFormatRGB10A2Uint:
        case MTLPixelFormatRG11B10Float: case MTLPixelFormatRGB9E5Float: case MTLPixelFormatBGR10_XR: case MTLPixelFormatBGR10_XR_sRGB:
        case MTLPixelFormatRG16Unorm: case MTLPixelFormatRG16Snorm: case MTLPixelFormatRG16Float: case MTLPixelFormatRG16Uint: case MTLPixelFormatRG16Sint:
        case MTLPixelFormatR32Float: case MTLPixelFormatR32Uint: case MTLPixelFormatR32Sint: return 4;
        case MTLPixelFormatRGBA16Float: case MTLPixelFormatRGBA16Unorm: case MTLPixelFormatRGBA16Snorm: case MTLPixelFormatRGBA16Uint: case MTLPixelFormatRGBA16Sint:
        case MTLPixelFormatRG32Float: case MTLPixelFormatRG32Uint: case MTLPixelFormatRG32Sint: return 8;
        case MTLPixelFormatRGBA32Float: case MTLPixelFormatRGBA32Uint: case MTLPixelFormatRGBA32Sint: return 16;
        default: return 0;
    }
}
static void fl_surface_upload(FLITexture *t, IOSurfaceRef s, NSUInteger plane) {
    size_t planes = IOSurfaceGetPlaneCount(s);
    if (plane && plane >= planes) { static std::atomic<long> bad{0}; if (++bad <= 3) FLLOG("iosurface upload skipped: plane %lu of %zu", (unsigned long)plane, planes); return; }
    size_t sw = planes ? IOSurfaceGetWidthOfPlane(s, plane) : IOSurfaceGetWidth(s), sh = planes ? IOSurfaceGetHeightOfPlane(s, plane) : IOSurfaceGetHeight(s);
    size_t sbpe = planes ? IOSurfaceGetBytesPerElementOfPlane(s, plane) : IOSurfaceGetBytesPerElement(s);
    size_t sbpr = planes ? IOSurfaceGetBytesPerRowOfPlane(s, plane) : IOSurfaceGetBytesPerRow(s);
    size_t bpe = fl_surface_bpe(t->_fmt), w = MIN(t->_w, sw), h = MIN(t->_h, sh);
    if (!bpe || !w || !h || sbpe != bpe || sbpr % bpe || w * bpe > sbpr || t->_storage != MTLStorageModeShared) {
        static std::atomic<long> bad{0}; if (++bad <= 3) FLLOG("iosurface upload skipped: texture %lux%lu fmt=%lu storage=%lu, plane %lu %zux%zu bpe=%zu bpr=%zu",
            (unsigned long)t->_w, (unsigned long)t->_h, (unsigned long)t->_fmt, (unsigned long)t->_storage, (unsigned long)plane, sw, sh, sbpe, sbpr);
        return;
    }
    // the seed is the one at lock time, stored once the copy is done: a commit on another thread that sees it skips only
    // after this copy (a decoder write during the copy moves the seed, so the next commit copies again)
    uint32_t seed = 0;
    if (IOSurfaceLock(s, kIOSurfaceLockReadOnly, &seed) != KERN_SUCCESS) {
        static std::atomic<long> bad{0}; if (++bad <= 3) FLLOG("iosurface upload skipped: the surface did not lock");
        return;
    }
    const void *src = planes ? IOSurfaceGetBaseAddressOfPlane(s, plane) : IOSurfaceGetBaseAddress(s);
    try { if (src) [t replaceRegion:MTLRegionMake2D(0, 0, w, h) mipmapLevel:0 withBytes:src bytesPerRow:sbpr]; t->_seed = seed; }
    catch (const std::exception& e) { static std::atomic<long> bad{0}; if (++bad <= 3) FLLOG("iosurface upload failed: %s", e.what()); }
    IOSurfaceUnlock(s, kIOSurfaceLockReadOnly, NULL);
}
// A texture over an IOSurface (or a view of one) copies the surface again when its seed moved since the last copy or
// writeback. Called for each texture a command buffer uses, at commit: what the GPU reads is the surface as it is when the
// work is submitted. A refused upload is not retried until the surface changes again. A texture the GPU writes is not
// refreshed while a command buffer that wrote it is alive: its output may not be written back yet, and the surface would
// overwrite it (the refresh waits for a later commit; the seed is left as it was).
static void fl_surface_refresh(FLITexture *t) {
    FLITexture *root = fl_over_surface(t);
    if (!root) return;
    { FLICommandBuffer *w = root->_lastWriter, *v = t->_lastWriter; if (w || v || root->_painting.load()) return; }
    uint32_t now = IOSurfaceGetSeed(root->_surface), was = root->_seed.load();
    if (now == was) return;
    fl_surface_upload(root, root->_surface, root->_plane);
    uint32_t z = was; root->_seed.compare_exchange_strong(z, now);
    if (fl_plog_state.load() == 1) fl_plog_line("iosurface refresh %p seed %u->%u", (__bridge void *)root, was, root->_seed.load());
}
- (id<MTLTexture>)newTextureWithDescriptor:(MTLTextureDescriptor *)d iosurface:(IOSurfaceRef)s plane:(NSUInteger)plane {
    FLHIT(); FLITexture *t = fl_new_texture(d);
    if (t && s) { t->_surface = (IOSurfaceRef)CFRetain(s); t->_plane = plane; fl_surface_upload(t, s, plane); }
    if (fl_plog_state.load() == 1) fl_plog_line("iosurface texture %p fmt=%lu %lux%lu surface=%p", (__bridge void *)t, (unsigned long)d.pixelFormat, (unsigned long)d.width, (unsigned long)d.height, (void *)s);
    return t;
}
- (MTLSizeAndAlign)heapTextureSizeAndAlignWithDescriptor:(MTLTextureDescriptor *)d { return (MTLSizeAndAlign){ fl_texture_bytes(d), 256 }; }
- (id<MTLHeap>)newHeapWithDescriptor:(MTLHeapDescriptor *)d { FLHIT(); return fl_new_heap(d); }
- (MTLSizeAndAlign)heapBufferSizeAndAlignWithLength:(NSUInteger)l options:(MTLResourceOptions)o { return (MTLSizeAndAlign){ (l + 255) & ~255UL, 256 }; }
- (id<MTLSamplerState>)newSamplerStateWithDescriptor:(MTLSamplerDescriptor *)d {
    FLHIT();
    Indium::SamplerDescriptor sd {};
    sd.minFilter = fl_cast<Indium::SamplerMinMagFilter>(d.minFilter); sd.magFilter = fl_cast<Indium::SamplerMinMagFilter>(d.magFilter);
    sd.mipFilter = fl_cast<Indium::SamplerMipFilter>(d.mipFilter); sd.maxAnisotropy = MAX(d.maxAnisotropy, 1);
    sd.sAddressMode = fl_cast<Indium::SamplerAddressMode>(d.sAddressMode); sd.tAddressMode = fl_cast<Indium::SamplerAddressMode>(d.tAddressMode);
    sd.rAddressMode = fl_cast<Indium::SamplerAddressMode>(d.rAddressMode); sd.borderColor = fl_cast<Indium::SamplerBorderColor>(d.borderColor);
    sd.normalizedCoordinates = d.normalizedCoordinates; sd.lodMinClamp = d.lodMinClamp; sd.lodMaxClamp = d.lodMaxClamp;
    sd.compareFunction = fl_cast<Indium::CompareFunction>(d.compareFunction);
    FLISampler *s = [FLISampler new];
    try { FLLOCK; s->_s = fl_idev->newSamplerState(sd); } catch (const std::exception& e) { FLLOG("sampler: %s", e.what()); return nil; }
    return s;
}
static Indium::StencilDescriptor fl_stencil(MTLStencilDescriptor *s) {
    Indium::StencilDescriptor d {};
    d.stencilCompareFunction = fl_cast<Indium::CompareFunction>(s.stencilCompareFunction);
    d.stencilFailureOperation = fl_cast<Indium::StencilOperation>(s.stencilFailureOperation);
    d.depthFailureOperation = fl_cast<Indium::StencilOperation>(s.depthFailureOperation);
    d.depthStencilPassOperation = fl_cast<Indium::StencilOperation>(s.depthStencilPassOperation);
    d.readMask = s.readMask; d.writeMask = s.writeMask;
    return d;
}
- (id<MTLDepthStencilState>)newDepthStencilStateWithDescriptor:(MTLDepthStencilDescriptor *)d {
    FLHIT();
    Indium::DepthStencilDescriptor dd {};
    dd.depthCompareFunction = fl_cast<Indium::CompareFunction>(d.depthCompareFunction); dd.depthWriteEnabled = d.depthWriteEnabled;
    if (fl_trace) FLLOG("depth-stencil state compare=%lu write=%d stencil=%d", (unsigned long)d.depthCompareFunction, d.depthWriteEnabled, d.frontFaceStencil != nil);
    if (d.frontFaceStencil) dd.frontFaceStencil = fl_stencil(d.frontFaceStencil);
    if (d.backFaceStencil) dd.backFaceStencil = fl_stencil(d.backFaceStencil);
    FLIDepthStencil *s = [FLIDepthStencil new];
    try { FLLOCK; s->_s = fl_idev->newDepthStencilState(dd); } catch (const std::exception& e) { FLLOG("depth/stencil: %s", e.what()); return nil; }
    return s;
}
- (id<MTLFence>)newFence { return (id<MTLFence>)[FLIObject new]; }
- (id<MTLEvent>)newEvent { return (id<MTLEvent>)[FLIObject new]; }
- (id<MTLSharedEvent>)newSharedEvent { return (id<MTLSharedEvent>)[FLISharedEvent new]; }   // lab 3 v61 L3-0333
- (BOOL)supportsVertexAmplificationCount:(NSUInteger)n { return n <= 1; }   // lab 3 v61 L3-0333: no multiview amplification
static void fl_dump_library(const void *bytes, size_t len);
- (id<MTLLibrary>)fl_library:(const void *)bytes length:(size_t)len error:(NSError **)e {
    double t0 = fl_now_ms();
    fl_dump_library(bytes, len);
    std::shared_ptr<Indium::Library> l;
    fl_cache_last = 0;
    try { l = fl_idev->newLibrary(bytes, len); } catch (const std::exception& ex) { FLLOG("newLibrary: %s", ex.what()); }
    if (!l) { if (e) *e = fl_err(MTLLibraryErrorCompileFailure, @"Frostline Indium: library could not be translated"); FLLOG("newLibrary %zu bytes -> nil", len); return nil; }
    FLILibrary *lib = [FLILibrary new]; lib->_l = l;
    // function names from the metallib's function list (MTLB header: list offset at 24)
    NSMutableArray *names = [NSMutableArray array]; NSMutableDictionary *types = [NSMutableDictionary dictionary];
    const uint8_t *d = (const uint8_t *)bytes;
    if (len > 88 && !memcmp(d, "MTLB", 4)) {
        uint64_t fl; memcpy(&fl, d + 24, 8); uint32_t n; memcpy(&n, d + fl, 4); const uint8_t *p = d + fl + 4;
        for (uint32_t i = 0; i < n && p < d + len; i++) {
            uint32_t gs; memcpy(&gs, p, 4); const uint8_t *q = p + 4, *end = p + gs; NSString *nm = nil; int ty = -1;
            while (q + 6 <= end && memcmp(q, "ENDT", 4)) { uint16_t ts; memcpy(&ts, q + 4, 2);
                if (!memcmp(q, "NAME", 4)) { nm = [NSString stringWithUTF8String:(const char *)q + 6]; [names addObject:nm]; }
                else if (!memcmp(q, "TYPE", 4) && ts >= 1 && q + 7 <= end) ty = q[6];   // L3-0389: the function's type
                q += 6 + ts; }
            if (nm && ty >= 0) types[nm] = @(ty);
            p = end;
        }
    }
    lib->_names = names; lib->_types = types;
    static const char *cs[] = { "", ", cache hit", ", translated and cached", ", translated (not cached)" };
    size_t dt = Indium::deferredLibraryThreshold(); bool deferred = dt > 0 && Indium::metallibFunctionCount(bytes, len) > dt;
    FLLOG("newLibrary %zu bytes, %lu functions, %.0f ms%s", len, (unsigned long)names.count, fl_now_ms() - t0,
          deferred ? ", deferred (each function is translated when first asked for)" : cs[fl_cache_last & 3]);
    return lib;
}
- (id<MTLLibrary>)newLibraryWithData:(dispatch_data_t)data error:(NSError **)e {
    FLHIT();
    const void *bytes = NULL; size_t len = 0;
    dispatch_data_t map = dispatch_data_create_map(data, &bytes, &len);
    id<MTLLibrary> l = [self fl_library:bytes length:len error:e];
    (void)map;
    return l;
}
// Indium 0098: function stitching. The graphs are kept; a pipeline that links one of their functions has Iridium build it.
- (id<MTLLibrary>)newLibraryWithStitchedDescriptor:(MTLStitchedLibraryDescriptor *)d error:(NSError **)e {
    FLHIT();
    std::vector<Indium::LinkedFunction> functions;
    for (id<MTLFunction> f in d.functions) {
        Indium::LinkedFunction l;
        if (fl_linked_function(f, l)) functions.push_back(std::move(l));
        else FLLOG("stitched library: %s is not a function this device can link", f.name.UTF8String);
    }
    FLIStitchedLibrary *lib = [FLIStitchedLibrary new]; NSMutableArray *names = [NSMutableArray array];
    lib->_key = [NSString stringWithFormat:@"stitched-%p", lib];
    for (MTLFunctionStitchingGraph *g in d.functionGraphs) {
        // every function node the graph reaches, in its own order first (an argument, dependency or output it does not list is added)
        NSMutableArray *nodes = [NSMutableArray arrayWithArray:g.nodes ?: @[]];
        if (g.outputNode && [nodes indexOfObjectIdenticalTo:g.outputNode] == NSNotFound) [nodes addObject:g.outputNode];
        for (NSUInteger i = 0; i < nodes.count; ++i) {
            MTLFunctionStitchingFunctionNode *n = nodes[i];
            for (id a in n.arguments) if ([a isKindOfClass:[MTLFunctionStitchingFunctionNode class]] && [nodes indexOfObjectIdenticalTo:a] == NSNotFound) [nodes addObject:a];
            for (id a in n.controlDependencies) if ([nodes indexOfObjectIdenticalTo:a] == NSNotFound) [nodes addObject:a];
        }
        auto lf = std::make_shared<Indium::LinkedFunction>();
        lf->name = g.functionName.UTF8String ?: ""; lf->functions = functions;
        bool ok = true;
        for (MTLFunctionStitchingFunctionNode *n in nodes) {
            Indium::StitchedNode sn; sn.function = n.name.UTF8String ?: "";
            for (id a in n.arguments) {
                if ([a isKindOfClass:[MTLFunctionStitchingInputNode class]]) sn.arguments.push_back(-1 - (int64_t)((MTLFunctionStitchingInputNode *)a).argumentIndex);
                else if ([a isKindOfClass:[MTLFunctionStitchingFunctionNode class]]) sn.arguments.push_back((int64_t)[nodes indexOfObjectIdenticalTo:a]);
                else { FLLOG("stitched %s: node %s has an argument of class %s", lf->name.c_str(), sn.function.c_str(), class_getName([a class])); ok = false; }
            }
            for (id a in n.controlDependencies) sn.controlDependencies.push_back([nodes indexOfObjectIdenticalTo:a]);
            lf->nodes.push_back(std::move(sn));
        }
        lf->output = g.outputNode ? (int64_t)[nodes indexOfObjectIdenticalTo:g.outputNode] : -1;
        if (!ok) continue;
        lib->_graphs[lf->name] = lf; [names addObject:g.functionName];
        if (fl_trace) FLLOG("stitched %s: %zu nodes over %zu functions", lf->name.c_str(), lf->nodes.size(), functions.size());
    }
    lib->_names = names;
    return lib;
}
// SPI: the same graphs as a text (fl_dag.h). MetalPerformanceShaders links its array kernels to them; without it an app that multiplies two
// MPSNDArrays ends with "Failed to stich function". Each graph takes the functions it calls, no others.
- (id<MTLLibrary>)newLibraryWithDAG:(NSString *)text functions:(NSArray<id<MTLFunction>> *)given error:(NSError **)e {
    FLHIT();
    std::vector<fl_dag_graph> graphs; std::string wrong = fl_dag_reader(text.UTF8String ?: "").read(graphs);
    std::map<std::string, Indium::LinkedFunction> functions;
    for (id<MTLFunction> f in given) { Indium::LinkedFunction l; if (fl_linked_function(f, l)) functions[l.name] = std::move(l); }
    FLIStitchedLibrary *lib = [FLIStitchedLibrary new]; NSMutableArray *names = [NSMutableArray array];
    lib->_key = [NSString stringWithFormat:@"stitched-%p", lib];
    for (auto& g: graphs) {
        auto lf = std::make_shared<Indium::LinkedFunction>(); std::set<std::string> calls;
        lf->name = g.name; lf->output = g.output;
        for (auto& n: g.nodes) {
            Indium::StitchedNode sn; sn.function = n.function; sn.arguments = n.arguments; lf->nodes.push_back(std::move(sn));
            auto f = functions.find(n.function);
            if (f == functions.end()) { if (wrong.empty()) wrong = g.name + ": " + n.function + " is not among the functions that were given"; }
            else if (calls.insert(n.function).second) lf->functions.push_back(f->second);
        }
        lib->_graphs[g.name] = lf; [names addObject:@(g.name.c_str())];
    }
    if (!wrong.empty()) {
        FLLOG("newLibraryWithDAG: %s", wrong.c_str());
        if (e) *e = fl_err(MTLLibraryErrorCompileFailure, [NSString stringWithFormat:@"Frostline Indium: function graphs: %s", wrong.c_str()]); return nil;
    }
    lib->_names = names;
    return lib;
}
- (void)newLibraryWithStitchedDescriptor:(MTLStitchedLibraryDescriptor *)d completionHandler:(MTLNewLibraryCompletionHandler)h {
    NSError *e = nil; id<MTLLibrary> l = [self newLibraryWithStitchedDescriptor:d error:&e]; h(l, e);
}
- (id<MTLLibrary>)newLibraryWithURL:(NSURL *)u error:(NSError **)e {
    FLHIT(); NSData *d = [NSData dataWithContentsOfURL:u];
    if (!d) { if (e) *e = fl_err(MTLLibraryErrorFileNotFound, u.path ?: @"?"); return nil; }
    return [self fl_library:d.bytes length:d.length error:e];
}
- (id<MTLLibrary>)newLibraryWithFile:(NSString *)path error:(NSError **)e { return [self newLibraryWithURL:[NSURL fileURLWithPath:path] error:e]; }
- (id<MTLLibrary>)newDefaultLibraryWithBundle:(NSBundle *)b error:(NSError **)e {
    FLHIT(); NSURL *u = [b URLForResource:@"default" withExtension:@"metallib"];
    if (!u) { if (e) *e = fl_err(MTLLibraryErrorFileNotFound, @"default.metallib"); return nil; }
    return [self newLibraryWithURL:u error:e];
}
- (id<MTLLibrary>)newDefaultLibrary { return [self newDefaultLibraryWithBundle:[NSBundle mainBundle] error:NULL]; }
// lab 3 v45: MSL source compilation through flmslc (upstream clang + our metal_stdlib prelude -> AIR-shaped bitcode ->
// metallib), a host service outside the app. The library is cached by the SHA-256 of (source, preprocessor macros), so
// a source compiles once per cache directory, ever. FROSTLINE_INDIUM_MSL_CACHE names the directory (a host path);
// flmslc.py serve watches <dir>/req. A miss writes <dir>/req/<key>.json and waits (FROSTLINE_INDIUM_MSL_WAIT_MS, default
// 20000) for <dir>/<key>.metallib or <dir>/<key>.err. The app sandbox refuses writes outside the container (EACCES, M), so
// these files are read and written with the host's libc through _elfcalls, as the Vulkan loader is loaded. Without the
// variable the call fails as before (v43).
struct fl_hostio {
    int (*open)(const char *, int); int (*creat)(const char *, unsigned); long (*read)(int, void *, unsigned long); long (*write)(int, const void *, unsigned long);
    int (*close)(int); int (*rename)(const char *, const char *); int (*access)(const char *, int); int *(*err)(void);
    int (*mkdir)(const char *, unsigned); int (*unlink)(const char *);
};
static fl_hostio *fl_host(void) {
    static fl_hostio h; static bool ok = false; static dispatch_once_t once;
    dispatch_once(&once, ^{
        fl_elf_head *ec = fl_elfcalls_head; void *c = ec ? ec->dlopen("libc.so.6") : nullptr; if (!c) return;
        h.open = (int (*)(const char *, int))ec->dlsym(c, "open"); h.creat = (int (*)(const char *, unsigned))ec->dlsym(c, "creat"); h.read = (long (*)(int, void *, unsigned long))ec->dlsym(c, "read");
        h.write = (long (*)(int, const void *, unsigned long))ec->dlsym(c, "write"); h.close = (int (*)(int))ec->dlsym(c, "close");
        h.rename = (int (*)(const char *, const char *))ec->dlsym(c, "rename"); h.access = (int (*)(const char *, int))ec->dlsym(c, "access");
        h.err = (int *(*)(void))ec->dlsym(c, "__errno_location");
        h.mkdir = (int (*)(const char *, unsigned))ec->dlsym(c, "mkdir"); h.unlink = (int (*)(const char *))ec->dlsym(c, "unlink");
        ok = h.open && h.creat && h.read && h.write && h.close && h.rename && h.access && h.err && h.mkdir && h.unlink;
    });
    return ok ? &h : nullptr;
}
enum { FL_LINUX_O_RDONLY = 0 };
static bool fl_host_exists(fl_hostio *h, NSString *p) { return h->access(p.fileSystemRepresentation, 0) == 0; }
static int fl_host_write(fl_hostio *h, NSString *path, NSData *d) {
    NSString *tmp = [path stringByAppendingFormat:@".%d.tmp", getpid()];
    // creat(), not open(): open is variadic, and the Darwin arm64 ABI passes variadic arguments on the stack where the host's
    // open() reads the mode from a register (the files came out mode ------S---, M)
    int fd = h->creat(tmp.fileSystemRepresentation, 0644);
    if (fd < 0) return *h->err();
    const char *b = (const char *)d.bytes; size_t left = d.length;
    while (left) { long w = h->write(fd, b, left); if (w <= 0) { int e = *h->err(); h->close(fd); h->unlink(tmp.fileSystemRepresentation); return e ? e : -1; } b += w; left -= w; }
    if (h->close(fd)) { int e = *h->err(); h->unlink(tmp.fileSystemRepresentation); return e ? e : -1; }
    if (h->rename(tmp.fileSystemRepresentation, path.fileSystemRepresentation)) { int e = *h->err(); h->unlink(tmp.fileSystemRepresentation); return e ? e : -1; }
    return 0;
}
static NSData *fl_host_read(fl_hostio *h, NSString *p) {
    int fd = h->open(p.fileSystemRepresentation, FL_LINUX_O_RDONLY); if (fd < 0) return nil;
    NSMutableData *d = [NSMutableData data]; char buf[65536]; long r;
    while ((r = h->read(fd, buf, sizeof buf)) > 0) [d appendBytes:buf length:r];
    h->close(fd); return r < 0 ? nil : d;
}
// ---------------------------------------------------------------------------------------------------------------
// lab 3 v51 (L3-0290): a persistent, content-addressed cache of Iridium's translations (the SPIR-V module and its
// reflection), so a library is translated once per state, not once per launch (Habo: 1.16 s for one library, M).
// FROSTLINE_INDIUM_CACHE names a host directory (launch.py: $FROSTLINE_STATE/tmp/flindium-cache; entries in its iridium/); unset, empty
// or 0 = off. An entry is named SHA-256(layer identity, request, input length, input): the identity is this image's
// LC_UUID (any rebuild of the layer, Indium or Iridium changes it) plus the entry format, so an entry is only reused
// for the same input by the same translator. Entries are written to <name>.<pid>.tmp and renamed into place (atomic
// on one filesystem): concurrent devices on one state never read a partial entry, and two writers of one entry write
// the same bytes. Iridium checks every entry it loads (format, sizes, checksum); a bad one is a miss and is replaced.
// The files are written with the host's libc (the app can only write its container, its run folder and the state's tmp/flindium-cache).
static NSString *fl_cache_dir;
static std::string fl_cache_ident;
static std::atomic<long> fl_cache_hits{0}, fl_cache_stores{0}, fl_cache_store_errors{0};
static std::string fl_layer_uuid(void) {
    Dl_info info;
    if (!dladdr((const void *)&fl_layer_uuid, &info) || !info.dli_fbase) return "";
    const struct mach_header_64 *mh = (const struct mach_header_64 *)info.dli_fbase;
    if (mh->magic != MH_MAGIC_64) return "";
    const uint8_t *q = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++) {
        const struct load_command *lc = (const struct load_command *)q;
        if (lc->cmd == LC_UUID) {
            const struct uuid_command *u = (const struct uuid_command *)lc; char x[33];
            for (int k = 0; k < 16; k++) snprintf(x + 2 * k, 3, "%02x", u->uuid[k]);
            return x;
        }
        q += lc->cmdsize;
    }
    return "";
}
static void fl_sha_update(CC_SHA256_CTX *c, const void *p, size_t n) {
    const uint8_t *b = (const uint8_t *)p;
    while (n) { CC_LONG k = n > 0x40000000 ? 0x40000000 : (CC_LONG)n; CC_SHA256_Update(c, b, k); b += k; n -= k; }
}
static NSString *fl_cache_path(const void *in, size_t n, const std::string &req) {
    CC_SHA256_CTX c; CC_SHA256_Init(&c);
    uint64_t l = fl_cache_ident.size(); fl_sha_update(&c, &l, 8); fl_sha_update(&c, fl_cache_ident.data(), fl_cache_ident.size());
    l = req.size(); fl_sha_update(&c, &l, 8); fl_sha_update(&c, req.data(), req.size());
    l = n; fl_sha_update(&c, &l, 8); fl_sha_update(&c, in, n);
    unsigned char d[CC_SHA256_DIGEST_LENGTH]; CC_SHA256_Final(d, &c);
    char x[2 * CC_SHA256_DIGEST_LENGTH + 1];
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) snprintf(x + 2 * i, 3, "%02x", d[i]);
    return [NSString stringWithFormat:@"%@/%s.irtc", fl_cache_dir, x];
}
static bool fl_cache_load(void *, const void *in, size_t n, const std::string &req, std::vector<uint8_t> &entry) {
    fl_hostio *h = fl_host(); NSData *d = h ? fl_host_read(h, fl_cache_path(in, n, req)) : nil;
    if (!d.length) { fl_cache_last = 3; return false; }
    entry.assign((const uint8_t *)d.bytes, (const uint8_t *)d.bytes + d.length);
    fl_cache_last = 1; fl_cache_hits++;
    return true;
}
static void fl_cache_store(void *, const void *in, size_t n, const std::string &req, const std::vector<uint8_t> &entry) {
    fl_hostio *h = fl_host(); if (!h) return;
    NSString *path = fl_cache_path(in, n, req);
    int e = fl_host_write(h, path, [NSData dataWithBytesNoCopy:(void *)entry.data() length:entry.size() freeWhenDone:NO]);
    if (e) { if (fl_cache_store_errors++ == 0) FLLOG("translation cache: cannot write %s (errno %d); translating every launch", path.UTF8String, e); fl_cache_last = 3; return; }
    fl_cache_last = 2; fl_cache_stores++;
}
// the caches' root (FROSTLINE_INDIUM_CACHE, a host path; a /Volumes/SystemRoot/ prefix is accepted), created if missing; nil = off
static NSString *fl_cache_root(void) {
    static NSString *root; static dispatch_once_t once;
    dispatch_once(&once, ^{
        const char *dir = getenv("FROSTLINE_INDIUM_CACHE");
        if (!dir || !*dir || !strcmp(dir, "0")) return;
        fl_hostio *h = fl_host(); if (!h) { FLLOG("shader caches off (no host libc)"); return; }
        NSString *r = @(dir);
        if ([r hasPrefix:@"/Volumes/SystemRoot/"]) r = [r substringFromIndex:19];
        // the root and its missing parents, then iridium/ (mkdir -p)
        NSMutableArray *dirs = [NSMutableArray array];
        for (NSString *d = r; d.length > 1 && h->access(d.fileSystemRepresentation, 0); d = d.stringByDeletingLastPathComponent) [dirs insertObject:d atIndex:0];
        [dirs addObject:[r stringByAppendingPathComponent:@"iridium"]];
        for (NSString *d in dirs)
            if (h->mkdir(d.fileSystemRepresentation, 0755) && *h->err() != 17 /* EEXIST */) {
                FLLOG("shader caches off: cannot create %s (errno %d)", d.UTF8String, *h->err()); return; }
        root = r;
    });
    return root;
}
static void fl_cache_install(void) {
    NSString *root = fl_cache_root(); if (!root) return;
    std::string uuid = fl_layer_uuid();
    if (uuid.empty()) { FLLOG("translation cache off (this image has no LC_UUID)"); return; }
    fl_cache_dir = [root stringByAppendingPathComponent:@"iridium"];
    fl_cache_ident = "FLIndiumMetal translation cache 1 layer " + uuid;
    Iridium::TranslationCache c; c.load = fl_cache_load; c.store = fl_cache_store;
    Iridium::setTranslationCache(c);
    FLLOG("translation cache %s (layer %s)", fl_cache_dir.UTF8String, uuid.c_str());
}
// lab 3 v45 (diagnostic): FROSTLINE_INDIUM_DUMP_DIR=<host dir in the app's run folder> writes the first
// FROSTLINE_INDIUM_DUMP_FRAMES (default 16) presented drawables as raw rows: present-<n>-<w>x<h>-<rowbytes>-<bgra|rgba>.raw
static void fl_dump_present(long frame, size_t w, size_t h, size_t rb, const uint8_t *bytes) {
    static const char *dir = getenv("FROSTLINE_INDIUM_DUMP_DIR");
    static long limit = getenv("FROSTLINE_INDIUM_DUMP_FRAMES") ? atol(getenv("FROSTLINE_INDIUM_DUMP_FRAMES")) : 16;
    fl_hostio *h2 = dir ? fl_host() : nullptr;
    if (fl_plog_path) {   // L3-0392: with the pass log, only frames inside its window (the first DUMP_FRAMES of them)
        static std::atomic<long> w{0}; if (fl_plog_state.load() != 1 || ++w > limit) return; frame = w.load() + 1000;
    } else if (frame > limit) return;
    if (!h2 || !bytes) return;
    NSData *d = [NSData dataWithBytes:bytes length:rb * (h - 1) + w * 4];
    NSString *path = [NSString stringWithFormat:@"%s/present-%03ld-%zux%zu-%zu-bgra.raw", dir, frame, w, h, rb];
    if (int e = fl_host_write(h2, path, d)) FLLOG("dump %s: errno %d", path.UTF8String, e);
}
static NSString *fl_msl_key(NSString *src, NSDictionary *macros) {
    NSMutableData *d = [[src dataUsingEncoding:NSUTF8StringEncoding] mutableCopy];
    for (NSString *k in [[macros allKeys] sortedArrayUsingSelector:@selector(compare:)]) {
        [d appendData:[[NSString stringWithFormat:@"\n%@=%@", k, macros[k]] dataUsingEncoding:NSUTF8StringEncoding]];
    }
    unsigned char h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256(d.bytes, (CC_LONG)d.length, h);
    NSMutableString *x = [NSMutableString string];
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) [x appendFormat:@"%02x", h[i]];
    return x;
}
- (id<MTLLibrary>)newLibraryWithSource:(NSString *)s options:(MTLCompileOptions *)o error:(NSError **)e {
    FLHIT();
    FLRenderWork work;
    static std::atomic<long> n{0}; long k = ++n;
    const char *dir = getenv("FROSTLINE_INDIUM_MSL_CACHE"); fl_hostio *h = fl_host();
    if (!dir || !*dir || !h) {
        if (k == 1 || (k & (k - 1)) == 0) FLLOG("newLibraryWithSource: MSL source compilation is not configured (call %ld, %lu bytes)", k, (unsigned long)s.length);
        if (e) *e = fl_err(MTLLibraryErrorUnsupported, @"Frostline Indium: MSL source compilation is not configured"); return nil;
    }
    double t0 = fl_now_ms();
    NSMutableDictionary *macros = [NSMutableDictionary dictionary];
    [o.preprocessorMacros enumerateKeysAndObjectsUsingBlock:^(NSString *mk, id mv, BOOL *stop) { macros[mk] = [mv description]; }];
    NSString *key = fl_msl_key(s, macros), *root = @(dir);
    if ([root hasPrefix:@"/Volumes/SystemRoot/"]) root = [root substringFromIndex:19];
    NSString *lib = [root stringByAppendingFormat:@"/%@.metallib", key], *err = [root stringByAppendingFormat:@"/%@.err", key];
    BOOL hit = fl_host_exists(h, lib);
    if (!hit && !fl_host_exists(h, err)) {
        NSData *j = [NSJSONSerialization dataWithJSONObject:@{ @"source": s, @"macros": macros } options:0 error:NULL];
        int we = fl_host_write(h, [root stringByAppendingFormat:@"/req/%@.json", key], j);
        if (we) FLLOG("newLibraryWithSource: cannot write the request in %s/req (errno %d)", root.UTF8String, we);
        const char *w = getenv("FROSTLINE_INDIUM_MSL_WAIT_MS"); double wait = w ? atof(w) : 20000;
        while (!we && fl_now_ms() - t0 < wait && !fl_host_exists(h, lib) && !fl_host_exists(h, err)) usleep(2000);
    }
    NSData *d = fl_host_read(h, lib);
    if (!d) {
        NSData *ed = fl_host_read(h, err);
        NSString *why = ed ? [[NSString alloc] initWithData:ed encoding:NSUTF8StringEncoding] : @"timed out";
        if (!ed) {
            static std::atomic<unsigned long long> hits{0};
            const char *w = getenv("FROSTLINE_INDIUM_MSL_WAIT_MS");
            fl_limit_hit(hits, "metal-msl-compile-wait", (unsigned long long)(fl_now_ms() - t0), (unsigned long long)(w ? atof(w) : 20000),
                         "unbounded", "refused");
        }
        FLLOG("newLibraryWithSource: %s (call %ld, %lu bytes, %lu macros) failed after %.0f ms: %.300s", key.UTF8String, k,
              (unsigned long)s.length, (unsigned long)macros.count, fl_now_ms() - t0, why.UTF8String);
        if (e) *e = fl_err(MTLLibraryErrorCompileFailure, why); return nil;
    }
    id<MTLLibrary> l = [self fl_library:d.bytes length:d.length error:e];
    if (l && fl_plog_path) {   // L3-0392 diagnostic: the source next to the trigger file, named by its key
        ((FLILibrary *)l)->_key = [key substringToIndex:16];
        NSString *sp = [NSString stringWithFormat:@"%s.src-%@.metal", fl_plog_path, [key substringToIndex:16]];
        if (!fl_host_exists(h, sp)) fl_host_write(h, sp, [s dataUsingEncoding:NSUTF8StringEncoding]);
    }
    FLLOG("newLibraryWithSource: %.16s %s in %.0f ms (call %ld, %lu bytes, %lu macros) -> %s", key.UTF8String, hit ? "cache hit" : "compiled",
          fl_now_ms() - t0, k, (unsigned long)s.length, (unsigned long)macros.count, l ? "library" : "nil");
    return l;
}
- (void)newLibraryWithSource:(NSString *)s options:(MTLCompileOptions *)o completionHandler:(MTLNewLibraryCompletionHandler)h {
    NSError *e = nil; id<MTLLibrary> l = [self newLibraryWithSource:s options:o error:&e]; h(l, e);
}
- (id<MTLRenderPipelineState>)newRenderPipelineStateWithDescriptor:(MTLRenderPipelineDescriptor *)d error:(NSError **)e {
    FLHIT();
    FLRenderWork work;
    Indium::RenderPipelineDescriptor pd {};
    if (![(id)d.vertexFunction isKindOfClass:[FLIFunction class]] || (d.fragmentFunction && ![(id)d.fragmentFunction isKindOfClass:[FLIFunction class]])) {
        if (e) *e = fl_err(MTLLibraryErrorUnsupported, @"pipeline functions are not from this device"); return nil;
    }
    FLIFunction *vf = (FLIFunction *)d.vertexFunction, *ff = (FLIFunction *)d.fragmentFunction;
    // Indium 0098: a stage function with `extern [[visible]]` calls is translated now, with the pipeline's linked functions
    vf = fl_linked_stage(vf, d.vertexLinkedFunctions); if (ff) ff = fl_linked_stage(ff, d.fragmentLinkedFunctions);
    if (!vf || (d.fragmentFunction && !ff)) {
        if (e) *e = fl_err(MTLLibraryErrorCompileFailure, @"Frostline Indium: a function did not translate with the pipeline's linked functions"); return nil;
    }
    if (!vf->_f || (ff && !ff->_f)) {   // L3-0389: a visible function
        if (e) *e = fl_err(MTLLibraryErrorUnsupported, @"a visible function is not a pipeline stage"); return nil;
    }
    pd.vertexFunction = vf->_f;
    if (ff) pd.fragmentFunction = ff->_f;
    if (MTLVertexDescriptor *vd = d.vertexDescriptor) {
        Indium::VertexDescriptor ivd; bool any = false;
        for (NSUInteger i = 0; i < 31; i++) {
            MTLVertexAttributeDescriptor *a = vd.attributes[i];
            if (a.format != MTLVertexFormatInvalid) { ivd.attributes[i] = { fl_cast<Indium::VertexFormat>(a.format), a.offset, a.bufferIndex }; any = true; }
            MTLVertexBufferLayoutDescriptor *l = vd.layouts[i];
            if (l.stride) ivd.layouts[i] = { l.stride, fl_cast<Indium::VertexStepFunction>(l.stepFunction), l.stepRate };
        }
        if (any) pd.vertexDescriptor = ivd;
    }
    int last = -1;
    for (int i = 0; i < 8; i++) if (d.colorAttachments[i].pixelFormat != MTLPixelFormatInvalid) last = i;
    for (int i = 0; i <= last; i++) {
        MTLRenderPipelineColorAttachmentDescriptor *a = d.colorAttachments[i]; Indium::RenderPipelineColorAttachmentDescriptor c {};
        c.pixelFormat = fl_cast<Indium::PixelFormat>(a.pixelFormat); c.writeMask = fl_cast<Indium::ColorWriteMask>(a.writeMask);
        c.blendingEnabled = a.blendingEnabled;
        // lab 3 v147 diagnostic: FROSTLINE_INDIUM_DIAG_NOBLEND=<substring of the fragment function name> writes that pipeline's colour unblended
        static const char *nb = getenv("FROSTLINE_INDIUM_DIAG_NOBLEND");
        if (nb && *nb && d.fragmentFunction && strstr(d.fragmentFunction.name.UTF8String ?: "", nb)) { c.blendingEnabled = false; FLLOG("diag: no blending for %s", d.fragmentFunction.name.UTF8String); }
        c.sourceRGBBlendFactor = fl_cast<Indium::BlendFactor>(a.sourceRGBBlendFactor); c.destinationRGBBlendFactor = fl_cast<Indium::BlendFactor>(a.destinationRGBBlendFactor);
        c.rgbBlendOperation = fl_cast<Indium::BlendOperation>(a.rgbBlendOperation);
        c.sourceAlphaBlendFactor = fl_cast<Indium::BlendFactor>(a.sourceAlphaBlendFactor); c.destinationAlphaBlendFactor = fl_cast<Indium::BlendFactor>(a.destinationAlphaBlendFactor);
        c.alphaBlendOperation = fl_cast<Indium::BlendOperation>(a.alphaBlendOperation);
        pd.colorAttachments.push_back(c);
    }
    pd.depthAttachmentPixelFormat = fl_cast<Indium::PixelFormat>(d.depthAttachmentPixelFormat);
    pd.stencilAttachmentPixelFormat = fl_cast<Indium::PixelFormat>(d.stencilAttachmentPixelFormat);
    pd.rasterSampleCount = MAX(d.rasterSampleCount, 1);
    pd.alphaToCoverageEnabled = d.alphaToCoverageEnabled; pd.alphaToOneEnabled = d.alphaToOneEnabled;
    pd.rasterizationEnabled = d.rasterizationEnabled;
    pd.inputPrimitiveTopology = fl_cast<Indium::PrimitiveTopologyClass>(d.inputPrimitiveTopology);
    std::shared_ptr<Indium::RenderPipelineState> p;
    double t0 = fl_now_ms();
    try { FLLOCK; p = fl_idev->newRenderPipelineState(pd); }
    catch (const std::exception& ex) { FLLOG("pipeline %s/%s: %s", d.vertexFunction.name.UTF8String, d.fragmentFunction.name.UTF8String, ex.what()); }
    if (!p) { fprintf(stderr, "frostline-metal-pipeline-failed\n"); if (e) *e = fl_err(MTLLibraryErrorCompileFailure, @"Frostline Indium: pipeline creation failed"); return nil; }
    if (fl_trace) FLLOG("pipeline %s + %s samples=%lu %.1f ms", d.vertexFunction.name.UTF8String, d.fragmentFunction.name.UTF8String, (unsigned long)pd.rasterSampleCount, fl_now_ms() - t0);
    FLIRenderPipeline *r = [FLIRenderPipeline new]; r->_p = p; r.label = d.label;
    if (fl_plog_path && (d.alphaToCoverageEnabled || d.alphaToOneEnabled)) FLLOG("pipeline %s: alphaToCoverage=%d alphaToOne=%d samples=%lu", d.fragmentFunction.name.UTF8String, (int)d.alphaToCoverageEnabled, (int)d.alphaToOneEnabled, (unsigned long)pd.rasterSampleCount);
    r->_names = [NSString stringWithFormat:@"%@+%@", [d.vertexFunction.name stringByReplacingOccurrencesOfString:@"_vertex_main" withString:@""], [d.fragmentFunction.name stringByReplacingOccurrencesOfString:@"_fragment_main" withString:@""]];
    if (fl_plog_path) {   // L3-0392 diagnostic: colour attachments as f<fmt> w<mask> then blend src/dst/op rgb ; alpha
        NSMutableString *b = [NSMutableString stringWithFormat:@"s%lu", (unsigned long)pd.rasterSampleCount];
        for (int i = 0; i <= last; i++) { MTLRenderPipelineColorAttachmentDescriptor *a = d.colorAttachments[i];
            [b appendFormat:@" c%d:f%lu w%lu", i, (unsigned long)a.pixelFormat, (unsigned long)a.writeMask];
            if (a.blendingEnabled) [b appendFormat:@" B%lu/%lu/%lu;%lu/%lu/%lu", (unsigned long)a.sourceRGBBlendFactor, (unsigned long)a.destinationRGBBlendFactor, (unsigned long)a.rgbBlendOperation,
                (unsigned long)a.sourceAlphaBlendFactor, (unsigned long)a.destinationAlphaBlendFactor, (unsigned long)a.alphaBlendOperation]; else [b appendString:@" noblend"]; }
        if (d.depthAttachmentPixelFormat || d.stencilAttachmentPixelFormat) [b appendFormat:@" ds%lu/%lu", (unsigned long)d.depthAttachmentPixelFormat, (unsigned long)d.stencilAttachmentPixelFormat];
        if (MTLVertexDescriptor *vd = d.vertexDescriptor) for (NSUInteger i = 0; i < 8; i++) { MTLVertexAttributeDescriptor *a = vd.attributes[i];
            if (a.format != MTLVertexFormatInvalid) [b appendFormat:@" a%lu:fmt%lu@%lu/b%lu", (unsigned long)i, (unsigned long)a.format, (unsigned long)a.offset, (unsigned long)a.bufferIndex]; }
        if (MTLVertexDescriptor *vd = d.vertexDescriptor) for (NSUInteger i = 0; i < 4; i++) if (vd.layouts[i].stride) [b appendFormat:@" L%lu:%lu/%lu", (unsigned long)i, (unsigned long)vd.layouts[i].stride, (unsigned long)vd.layouts[i].stepFunction];
        [b appendFormat:@" v=%@ f=%@", ((FLIFunction *)d.vertexFunction)->_libKey ?: @"?", (d.fragmentFunction ? ((FLIFunction *)d.fragmentFunction)->_libKey : @"none") ?: @"?"];   // L3-0402: no fragment function
        r->_blend = b; r->_stride1 = d.vertexDescriptor ? d.vertexDescriptor.layouts[1].stride : 0;
    }
    return r;
}
- (id<MTLRenderPipelineState>)newRenderPipelineStateWithDescriptor:(MTLRenderPipelineDescriptor *)d options:(MTLPipelineOption)o
                                                        reflection:(MTLAutoreleasedRenderPipelineReflection *)r error:(NSError **)e {
    id<MTLRenderPipelineState> p = [self newRenderPipelineStateWithDescriptor:d error:e];
    if (r) *r = p ? fl_render_reflection(d) : nil;   // lab 3 v62 (L3-0345)
    return p;
}
- (void)newRenderPipelineStateWithDescriptor:(MTLRenderPipelineDescriptor *)d completionHandler:(MTLNewRenderPipelineStateCompletionHandler)h {
    FLHIT(); MTLRenderPipelineDescriptor *c = [d copy];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ NSError *e = nil; id<MTLRenderPipelineState> p = [self newRenderPipelineStateWithDescriptor:c error:&e]; h(p, e); });
}
- (void)newRenderPipelineStateWithDescriptor:(MTLRenderPipelineDescriptor *)d options:(MTLPipelineOption)o completionHandler:(MTLNewRenderPipelineStateWithReflectionCompletionHandler)h {
    FLHIT(); MTLRenderPipelineDescriptor *c = [d copy];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ NSError *e = nil; id<MTLRenderPipelineState> p = [self newRenderPipelineStateWithDescriptor:c error:&e]; h(p, p ? fl_render_reflection(c) : nil, e); });
}
// lab 3 v119 (L3-0428): MTLComputePipelineDescriptor.stageInputDescriptor as Iridium 0053's layout text:
// "a<attribute>,<MTLAttributeFormat>,<offset>,<bufferIndex>;" per described attribute and
// "b<bufferIndex>,<stride>,<MTLStepFunction>,<stepRate>;" per buffer an attribute reads. nil when no attribute is described.
static NSString *fl_stage_in_layout(MTLStageInputOutputDescriptor *sd) {
    if (!sd) return nil;
    NSMutableString *t = [NSMutableString string]; NSMutableIndexSet *buffers = [NSMutableIndexSet indexSet];
    for (NSUInteger i = 0; i < 31; ++i) {
        MTLAttributeDescriptor *a = sd.attributes[i];
        if (a.format == MTLAttributeFormatInvalid) continue;
        [t appendFormat:@"a%lu,%lu,%lu,%lu;", (unsigned long)i, (unsigned long)a.format, (unsigned long)a.offset, (unsigned long)a.bufferIndex];
        [buffers addIndex:a.bufferIndex];
    }
    if (!t.length) return nil;
    [buffers enumerateIndexesUsingBlock:^(NSUInteger b, BOOL *stop) {
        MTLBufferLayoutDescriptor *l = sd.layouts[b];
        [t appendFormat:@"b%lu,%lu,%lu,%lu;", (unsigned long)b, (unsigned long)l.stride, (unsigned long)l.stepFunction, (unsigned long)l.stepRate];
    }];
    return t;
}
static id<MTLFunction> fl_compute_function(MTLComputePipelineDescriptor *d) {
    id<MTLFunction> f = d.computeFunction;
    if ([(id)f isKindOfClass:[FLIFunction class]]) {   // Indium 0098: with the pipeline's linked functions
        FLIFunction *fn = (FLIFunction *)f, *g = fl_linked_stage(fn, d.linkedFunctions);
        if (g != fn) return g ?: fn->_pending ? f : nil;
    }
    static int on = -1; if (on < 0) { const char *v = getenv("FROSTLINE_INDIUM_STAGE_IN"); on = !(v && !strcmp(v, "0")); }
    NSString *layout = on ? fl_stage_in_layout(d.stageInputDescriptor) : nil;
    if (!layout || ![(id)f isKindOfClass:[FLIFunction class]]) return f;
    FLIFunction *fn = (FLIFunction *)f; id lib = fn->_lib;
    id<MTLFunction> g = lib ? [lib fl_function:fn->_name constants:fn->_consts stageIn:layout] : nil;
    return g ?: f;
}
- (id<MTLComputePipelineState>)newComputePipelineStateWithFunction:(id<MTLFunction>)f error:(NSError **)e {
    FLHIT();
    FLRenderWork work;
    if (![(id)f isKindOfClass:[FLIFunction class]]) { if (e) *e = fl_err(MTLLibraryErrorUnsupported, @"function is not from this device"); return nil; }
    if (!((FLIFunction *)f)->_f) { if (e) *e = fl_err(MTLLibraryErrorUnsupported, @"a visible function is not a kernel"); return nil; }   // L3-0389
    std::shared_ptr<Indium::ComputePipelineState> p;
    try { FLLOCK; p = fl_idev->newComputePipelineState(((FLIFunction *)f)->_f); } catch (const std::exception& ex) { FLLOG("compute pipeline %s: %s", f.name.UTF8String, ex.what()); }
    if (!p) { fprintf(stderr, "frostline-metal-pipeline-failed\n"); if (e) *e = fl_err(MTLLibraryErrorCompileFailure, @"Frostline Indium: compute pipeline creation failed"); return nil; }
    FLIComputePipeline *c = [FLIComputePipeline new]; c->_p = p; return c;
}
- (id<MTLComputePipelineState>)newComputePipelineStateWithDescriptor:(MTLComputePipelineDescriptor *)d options:(MTLPipelineOption)o
                                                          reflection:(MTLAutoreleasedComputePipelineReflection *)r error:(NSError **)e {
    id<MTLComputePipelineState> p = [self newComputePipelineStateWithFunction:fl_compute_function(d) error:e];
    if (r) *r = p ? fl_compute_reflection(d.computeFunction) : nil;   // lab 3 v62 (L3-0345)
    return p;
}
- (id<MTLComputePipelineState>)newComputePipelineStateWithDescriptor:(MTLComputePipelineDescriptor *)d error:(NSError **)e {   // not public: MPSCore, QuartzCore
    return [self newComputePipelineStateWithFunction:fl_compute_function(d) error:e];
}
- (void)newComputePipelineStateWithDescriptor:(MTLComputePipelineDescriptor *)d options:(MTLPipelineOption)o completionHandler:(MTLNewComputePipelineStateWithReflectionCompletionHandler)h {
    FLHIT(); NSError *e = nil; id<MTLComputePipelineState> p = [self newComputePipelineStateWithFunction:fl_compute_function(d) error:&e]; h(p, p ? fl_compute_reflection(d.computeFunction) : nil, e);
}
- (void)newComputePipelineStateWithFunction:(id<MTLFunction>)f completionHandler:(MTLNewComputePipelineStateCompletionHandler)h {
    NSError *e = nil; id<MTLComputePipelineState> p = [self newComputePipelineStateWithFunction:f error:&e]; h(p, e);
}
- (id<MTLComputePipelineState>)newComputePipelineStateWithFunction:(id<MTLFunction>)f options:(MTLPipelineOption)o
                                                        reflection:(MTLAutoreleasedComputePipelineReflection *)r error:(NSError **)e {
    id<MTLComputePipelineState> p = [self newComputePipelineStateWithFunction:f error:e];   // lab 3 v62 (L3-0345): was not implemented
    if (r) *r = p ? fl_compute_reflection(f) : nil;
    return p;
}
- (void)newComputePipelineStateWithFunction:(id<MTLFunction>)f options:(MTLPipelineOption)o completionHandler:(MTLNewComputePipelineStateWithReflectionCompletionHandler)h {
    NSError *e = nil; id<MTLComputePipelineState> p = [self newComputePipelineStateWithFunction:f error:&e]; h(p, p ? fl_compute_reflection(f) : nil, e);
}
@end

// lab 3 v76 (L3-0388): MTLHeap. Resources come from Indium's allocator one by one (FLIBuffer / FLITexture as the device makes
// them); the heap keeps Metal's accounting (size, usedSize, maxAvailableSizeWithAlignment:, nil when full) so engines that
// sub-allocate (RealityKit's CoreRE, wgpu, MoltenVK-style allocators) size and recycle heaps as on a device. Placement heaps
// take the offset the app chooses (checked against the size). Hazard tracking, purgeability and residency (useHeap:) are
// the device's defaults. Aliasing never shares memory (see fl_heap_return).
@interface FLIHeap : FLIObject <MTLHeap>
@end
@implementation FLIHeap {
    @public NSUInteger _size, _used, _cursor; MTLHeapType _type; MTLStorageMode _storage; MTLCPUCacheMode _cpu; MTLHazardTrackingMode _hazard; std::mutex _m;
}
+ (Protocol *)fl_protocol { return @protocol(MTLHeap); }
- (id<MTLDevice>)device { return (id<MTLDevice>)fl_shared; }
- (NSUInteger)size { return _size; }
- (NSUInteger)usedSize { std::lock_guard<std::mutex> g(_m); return _used; }
- (NSUInteger)currentAllocatedSize { return _size; }
- (MTLHeapType)type { return _type; }
- (MTLStorageMode)storageMode { return _storage; }
- (MTLCPUCacheMode)cpuCacheMode { return _cpu; }
- (MTLHazardTrackingMode)hazardTrackingMode { return _hazard; }
- (MTLResourceOptions)resourceOptions { return (MTLResourceOptions)((_storage << MTLResourceStorageModeShift) | _cpu | (_hazard << MTLResourceHazardTrackingModeShift)); }
- (MTLPurgeableState)setPurgeableState:(MTLPurgeableState)state { return MTLPurgeableStateNonVolatile; }
- (NSUInteger)maxAvailableSizeWithAlignment:(NSUInteger)a {
    std::lock_guard<std::mutex> g(_m); NSUInteger free = _size > _used ? _size - _used : 0; if (a > 1) free &= ~(a - 1); return free;
}
// reserve `bytes` (automatic heaps) or check [offset, offset+bytes) (placement heaps); returns the offset or NSNotFound
- (NSUInteger)fl_reserve:(NSUInteger)bytes offset:(NSUInteger)off {
    std::lock_guard<std::mutex> g(_m);
    if (_type == MTLHeapTypePlacement) { if (off > _size || bytes > _size - off) return NSNotFound; _used += bytes; return off; }
    if (bytes > _size - MIN(_used, _size)) return NSNotFound;
    _used += bytes; NSUInteger o = _cursor; _cursor = (_cursor + bytes) % MAX(_size, (NSUInteger)1); return o;
}
- (void)fl_return:(NSUInteger)bytes { std::lock_guard<std::mutex> g(_m); _used = _used > bytes ? _used - bytes : 0; }
- (MTLResourceOptions)fl_options:(MTLResourceOptions)o {
    // the heap's storage and CPU cache modes win (Metal requires them equal); hazard tracking as asked
    return (o & ~(MTLResourceOptions)(MTLResourceStorageModeMask | MTLResourceCPUCacheModeMask)) | (_storage << MTLResourceStorageModeShift) | _cpu;
}
- (id<MTLBuffer>)fl_buffer:(NSUInteger)len options:(MTLResourceOptions)o offset:(NSUInteger)off {
    NSUInteger bytes = (MAX(len, (NSUInteger)1) + 255) & ~(NSUInteger)255;
    NSUInteger at = [self fl_reserve:bytes offset:off];
    if (at == NSNotFound) { FLLOG("heap %p (%lu bytes, %lu used): buffer of %lu bytes does not fit -> nil", self, (unsigned long)_size, (unsigned long)_used, (unsigned long)len); return nil; }
    FLIBuffer *b = (FLIBuffer *)[fl_shared newBufferWithLength:len options:[self fl_options:o]];
    if (!b) { [self fl_return:bytes]; return nil; }
    b->_heap = self; b->_heapOffset = at; b->_heapBytes = bytes; b->_aliasable = false;
    return b;
}
- (id<MTLTexture>)fl_texture:(MTLTextureDescriptor *)d0 offset:(NSUInteger)off {
    MTLTextureDescriptor *d = [d0 copy]; d.storageMode = _storage; d.cpuCacheMode = _cpu;
    NSUInteger bytes = fl_texture_bytes(d), at = [self fl_reserve:bytes offset:off];
    if (at == NSNotFound) { FLLOG("heap %p (%lu bytes, %lu used): texture %lux%lu fmt=%lu does not fit -> nil", self, (unsigned long)_size, (unsigned long)_used,
                                  (unsigned long)d.width, (unsigned long)d.height, (unsigned long)d.pixelFormat); return nil; }
    FLITexture *t = (FLITexture *)[fl_shared newTextureWithDescriptor:d];
    if (!t) { [self fl_return:bytes]; return nil; }
    t->_heap = self; t->_heapOffset = at; t->_heapBytes = bytes; t->_aliasable = false;
    return t;
}
- (id<MTLBuffer>)newBufferWithLength:(NSUInteger)len options:(MTLResourceOptions)o { FLHIT(); return [self fl_buffer:len options:o offset:0]; }
- (id<MTLBuffer>)newBufferWithLength:(NSUInteger)len options:(MTLResourceOptions)o offset:(NSUInteger)off { FLHIT(); return [self fl_buffer:len options:o offset:off]; }
- (id<MTLTexture>)newTextureWithDescriptor:(MTLTextureDescriptor *)d { FLHIT(); return [self fl_texture:d offset:0]; }
- (id<MTLTexture>)newTextureWithDescriptor:(MTLTextureDescriptor *)d offset:(NSUInteger)off { FLHIT(); return [self fl_texture:d offset:off]; }
@end
static void fl_heap_return(id heap, NSUInteger bytes) { [(FLIHeap *)heap fl_return:bytes]; }
static id<MTLHeap> fl_new_heap(MTLHeapDescriptor *d) {
    static int on = -1; if (on < 0) { const char *v = getenv("FROSTLINE_INDIUM_HEAPS"); on = !(v && !strcmp(v, "0")); }
    if (!on) return nil;
    FLIHeap *h = [FLIHeap new];
    h->_size = d.size; h->_type = d.type == MTLHeapTypeSparse ? MTLHeapTypeAutomatic : d.type;   // no sparse textures: an automatic heap
    MTLStorageMode sm = d.storageMode; if ((NSUInteger)sm == 1 /* managed */) sm = MTLStorageModeShared;
    h->_storage = sm; h->_cpu = d.cpuCacheMode; h->_hazard = d.hazardTrackingMode == MTLHazardTrackingModeDefault ? MTLHazardTrackingModeTracked : d.hazardTrackingMode;
    static std::atomic<int> logged{0};
    if (logged++ < 8) FLLOG("heap %p: %lu bytes type=%ld storage=%lu", h, (unsigned long)d.size, (long)d.type, (unsigned long)sm);
    return h;
}

// lab 3 v76 (diagnostic): FROSTLINE_INDIUM_LIB_DUMP=<host dir>: every library given to the device is written there (host libc, as the
// MSL cache), so a framework's embedded shaders can be examined with the host Iridium (irtg) and llvm-dis. Off by default.
static void fl_dump_library(const void *bytes, size_t len) {
    static const char *dir = getenv("FROSTLINE_INDIUM_LIB_DUMP"); static std::atomic<int> n{0};
    if (!dir || !len) return;
    fl_hostio *h = fl_host(); if (!h) return;
    int k = ++n; NSString *p = [NSString stringWithFormat:@"%s/%d-%zu.metallib", dir, k, len];
    int r = fl_host_write(h, p, [NSData dataWithBytesNoCopy:(void *)bytes length:len freeWhenDone:NO]);
    FLLOG("library dump %s: %s", p.UTF8String, r ? strerror(r) : "written");
}

// ---------------------------------------------------------------------------------------------------------------
// lab 3 v136: a frame cap for a device at rest (opt-in). FROSTLINE_INDIUM_REST_FPS=N (0 = off, the default): once no
// UIEvent has reached the app for FROSTLINE_INDIUM_REST_AFTER_MS (default 2000), nextDrawable on a layer of this device
// waits until 1/N s after that layer's previous drawable, as a display at a lower refresh rate would. The first event
// lifts the cap at the next frame. DemoApp's home (an animated react-native-skia shader) draws every frame at rest:
// lab 5 r11 measured 1.2 cores at 1x and 4.4-5 cores at 3x for a screen nobody touches.
static double fl_rest_fps = 0, fl_rest_after_ms = 2000;
static std::atomic<uint64_t> fl_last_input_ns{0};
static std::atomic<long> fl_rest_waits{0};
static uint64_t fl_now_ns(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000000ull + t.tv_nsec; }
static void (*fl_orig_sendEvent)(id, SEL, id);
static void fl_sendEvent(id self, SEL _cmd, id event) { fl_last_input_ns.store(fl_now_ns()); fl_orig_sendEvent(self, _cmd, event); }
static const void *kFLRestKey = &kFLRestKey;
static void fl_rest_wait(CAMetalLayer *layer) {
    if (fl_rest_fps <= 0) return;
    uint64_t now = fl_now_ns(), in = fl_last_input_ns.load();
    NSNumber *prev = objc_getAssociatedObject(layer, kFLRestKey);
    if (in && now - in < (uint64_t)(fl_rest_after_ms * 1e6)) { objc_setAssociatedObject(layer, kFLRestKey, @(now), OBJC_ASSOCIATION_RETAIN); return; }
    uint64_t gap = (uint64_t)(1e9 / fl_rest_fps), last = prev ? prev.unsignedLongLongValue : 0;
    if (last && now - last < gap) {
        // sleep in slices so an event during the wait lifts the cap at once
        uint64_t until = last + gap;
        while ((now = fl_now_ns()) < until) {
            uint64_t in2 = fl_last_input_ns.load(); if (in2 > in) break;
            uint64_t d = until - now; usleep((useconds_t)MIN(d / 1000, 20000));
        }
        long w = ++fl_rest_waits; if (w == 1 || !(w & (w - 1))) FLLOG("rest cap: %ld waits (%.0f fps after %.0f ms without input)", w, fl_rest_fps, fl_rest_after_ms);
    }
    objc_setAssociatedObject(layer, kFLRestKey, @(fl_now_ns()), OBJC_ASSOCIATION_RETAIN);
}

// CAMetalLayer: drawables for this device. Apple's -nextDrawable is kept for any other device.
static id (*fl_orig_nextDrawable)(id, SEL);
static std::atomic<long> fl_next_calls{0};
static id fl_nextDrawable(CAMetalLayer *self, SEL _cmd) {
    id<MTLDevice> dev = self.device;
    long nc = ++fl_next_calls;
    if (nc <= 3) FLLOG("nextDrawable #%ld layer=%s device=%s size=%.0fx%.0f", nc, object_getClassName(self), dev ? object_getClassName(dev) : "nil", self.drawableSize.width, self.drawableSize.height);
    // A CAMetalLayer's default device is the system default device. Apple's QuartzCore asks Apple's Metal (nil here),
    // so a layer without a device adopts this one, as it would the system device on a Mac or a phone.
    if (!dev && fl_shared) { dev = fl_shared; self.device = dev; if (nc <= 3) FLLOG("nextDrawable: layer had no device; using this device"); }
    if (![(id)dev isKindOfClass:[FLIDevice class]]) return fl_orig_nextDrawable ? fl_orig_nextDrawable(self, _cmd) : nil;
    fl_rest_wait(self);
    dispatch_semaphore_t pool;
    @synchronized (self) {
        pool = objc_getAssociatedObject(self, kFLPoolKey);
        if (!pool) { pool = dispatch_semaphore_create(MAX(self.maximumDrawableCount, 2)); objc_setAssociatedObject(self, kFLPoolKey, pool, OBJC_ASSOCIATION_RETAIN); }
    }
    if (dispatch_semaphore_wait(pool, self.allowsNextDrawableTimeout ? dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC) : DISPATCH_TIME_FOREVER)) {
        // Metal's own bound (maximumDrawableCount in flight, 1 s timeout), but a hit means presents are not coming back
        static std::atomic<unsigned long long> hits{0};
        fl_limit_hit(hits, "metal-drawables-in-flight", (unsigned long long)MAX(self.maximumDrawableCount, 2), (unsigned long long)MAX(self.maximumDrawableCount, 2),
                     "same", "blocked");
        return nil;
    }
    CGSize sz = self.drawableSize;
    if (sz.width < 1 || sz.height < 1) sz = CGSizeMake(self.bounds.size.width * self.contentsScale, self.bounds.size.height * self.contentsScale);
    if (sz.width < 1 || sz.height < 1) { dispatch_semaphore_signal(pool); return nil; }
    MTLPixelFormat pf = self.pixelFormat ? self.pixelFormat : MTLPixelFormatBGRA8Unorm;
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:pf width:(NSUInteger)sz.width height:(NSUInteger)sz.height mipmapped:NO];
    d.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead; d.storageMode = MTLStorageModePrivate;
    FLITexture *t = nil; FLIDrawablePool *lp = nil;
    if (!fl_present_readback && (pf == MTLPixelFormatBGRA8Unorm || pf == MTLPixelFormatBGRA8Unorm_sRGB || pf == MTLPixelFormatRGBA8Unorm || pf == MTLPixelFormatRGBA8Unorm_sRGB)) {
        @synchronized (self) {
            lp = objc_getAssociatedObject(self, kFLLinearPoolKey);
            if (!lp) { lp = [FLIDrawablePool new]; lp->_free = [NSMutableArray array]; objc_setAssociatedObject(self, kFLLinearPoolKey, lp, OBJC_ASSOCIATION_RETAIN); }
        }
        {   std::lock_guard<std::mutex> g(lp->_m);
            // a texture of another size or format is dropped
            while (lp->_free.count && !t) {
                FLITexture *c = lp->_free.firstObject; [lp->_free removeObjectAtIndex:0];
                if (c->_w == (NSUInteger)sz.width && c->_h == (NSUInteger)sz.height && c->_fmt == pf) t = c;
            }
        }
        if (!t) {
            d.storageMode = MTLStorageModeShared;
            t = fl_new_texture(d, /* linear */ true);
            Indium::TextureHostMapping hm;
            if (t && !t->_t->hostMapping(0, 0, hm)) t = nil;
            if (!t) lp = nil;
            d.storageMode = MTLStorageModePrivate;
        }
    }
    if (!t) t = fl_new_texture(d);
    if (!t) { dispatch_semaphore_signal(pool); return nil; }
    t->_framebufferOnly = self.framebufferOnly; t->_usage = self.framebufferOnly ? MTLTextureUsageRenderTarget : d.usage;
    if (fl_plog_state.load() == 1) fl_plog_line("nextDrawable layer=%p %s opaque=%d %.0fx%.0f fmt=%lu tex=%p", (__bridge void *)self, object_getClassName(self), (int)self.opaque, sz.width, sz.height, (unsigned long)pf, (__bridge void *)t);
    FLIDrawable *dr = [FLIDrawable new];
    dr->_texture = t; dr->_layer = self; dr->_pool = pool; dr->_presentedHandlers = [NSMutableArray array]; dr->_linear = lp;
    @synchronized (self) {
        NSNumber *n = objc_getAssociatedObject(self, kFLIdKey); dr->_id = n.unsignedIntegerValue + 1;
        objc_setAssociatedObject(self, kFLIdKey, @(dr->_id), OBJC_ASSOCIATION_RETAIN);
    }
    dr->_rpOpen = true; fl_rp_begin_work();   // closed when its frame is shown or the drawable is freed
    return dr;
}

static void (*fl_orig_setDevice)(id, SEL, id);
static void fl_setDevice(CAMetalLayer *self, SEL _cmd, id dev) {
    static std::atomic<long> n{0};
    if (++n <= 4) FLLOG("setDevice: layer=%s device=%s", object_getClassName(self), dev ? object_getClassName(dev) : "nil");
    fl_orig_setDevice(self, _cmd, dev);
}

static IMP fl_fml_next, fl_fml_surface, fl_fml_enabled_orig;
static id fl_fml_nextDrawable(id self, SEL _cmd) {
    id r = ((id (*)(id, SEL))fl_fml_next)(self, _cmd);
    static std::atomic<long> n{0}; if (++n <= 3) FLLOG("FlutterMetalLayer nextDrawable -> %s", r ? object_getClassName(r) : "nil");
    return r;
}
static id fl_fml_createIOSurface(id self, SEL _cmd) {
    id r = ((id (*)(id, SEL))fl_fml_surface)(self, _cmd);
    static std::atomic<long> n{0}; if (++n <= 3) FLLOG("FlutterMetalLayer createIOSurface -> %p", (__bridge void *)r);
    return r;
}

// trace: Flutter's surface lifecycle (FROSTLINE_INDIUM_TRACE=1)
static IMP fl_fvc_surface, fl_fvc_layout, fl_fvc_appear;
static void fl_fvc_surfaceUpdated(id self, SEL _cmd, BOOL appeared) {
    long st = (long)[[UIApplication sharedApplication] applicationState];
    UIView *v = [(UIViewController *)self viewIfLoaded];
    FLLOG("FlutterViewController surfaceUpdated:%d appState=%ld view=%s layer=%s bounds=%.0fx%.0f window=%p", appeared, st, v ? object_getClassName(v) : "nil",
          v ? object_getClassName(v.layer) : "nil", v.bounds.size.width, v.bounds.size.height, (__bridge void *)v.window);
    ((void (*)(id, SEL, BOOL))fl_fvc_surface)(self, _cmd, appeared);
}
static void fl_fvc_viewDidLayoutSubviews(id self, SEL _cmd) {
    static std::atomic<long> n{0};
    if (++n <= 3) { UIView *v = [(UIViewController *)self viewIfLoaded]; FLLOG("FlutterViewController viewDidLayoutSubviews #%ld appState=%ld bounds=%.0fx%.0f layer=%s", n.load(),
        (long)[[UIApplication sharedApplication] applicationState], v.bounds.size.width, v.bounds.size.height, v ? object_getClassName(v.layer) : "nil"); }
    ((void (*)(id, SEL))fl_fvc_layout)(self, _cmd);
}
static void fl_fvc_viewDidAppear(id self, SEL _cmd, BOOL a) {
    FLLOG("FlutterViewController viewDidAppear appState=%ld", (long)[[UIApplication sharedApplication] applicationState]);
    ((void (*)(id, SEL, BOOL))fl_fvc_appear)(self, _cmd, a);
}
static IMP fl_vsync_orig, fl_dl_orig;
static void fl_vsync(id self, SEL _cmd, double a, double b) {
    static std::atomic<long> n{0}; long k = ++n; if (k <= 2 || (k & (k - 1)) == 0) FLLOG("vsync #%ld", k);
    ((void (*)(id, SEL, double, double))fl_vsync_orig)(self, _cmd, a, b);
}
static id fl_dl(id self, SEL _cmd, id target, SEL sel) {
    FLLOG("CADisplayLink displayLinkWithTarget:%s selector:%s", object_getClassName(target), sel_getName(sel));
    return ((id (*)(id, SEL, id, SEL))fl_dl_orig)(self, _cmd, target, sel);
}
static void fl_trace_flutter(void) {
    if (Class t = objc_getClass("FlutterTracing")) { Method m = class_getClassMethod(t, sel_registerName("tracePlatformVsyncWithStartTime:targetTime:")); if (m) fl_vsync_orig = method_setImplementation(m, (IMP)fl_vsync); }
    { Method m = class_getClassMethod([CADisplayLink class], @selector(displayLinkWithTarget:selector:)); if (m) fl_dl_orig = method_setImplementation(m, (IMP)fl_dl); }
    Class c = objc_getClass("FlutterViewController"); if (!c) return;
    Method a = class_getInstanceMethod(c, sel_registerName("surfaceUpdated:")); if (a) fl_fvc_surface = method_setImplementation(a, (IMP)fl_fvc_surfaceUpdated);
    Method b = class_getInstanceMethod(c, sel_registerName("viewDidLayoutSubviews")); if (b) fl_fvc_layout = method_setImplementation(b, (IMP)fl_fvc_viewDidLayoutSubviews);
    Method d = class_getInstanceMethod(c, sel_registerName("viewDidAppear:")); if (d) fl_fvc_appear = method_setImplementation(d, (IMP)fl_fvc_viewDidAppear);
    FLLOG("tracing FlutterViewController (surfaceUpdated %d, layout %d, appear %d)", a != NULL, b != NULL, d != NULL);
}

// FlutterMetalLayer presents IOSurfaces this device does not write; with this device, Flutter uses CAMetalLayer.
static BOOL fl_flutter_metal_layer_enabled(id self, SEL _cmd) { return NO; }
static void fl_patch_flutter(void) {
    static bool done = false; if (done) return;
    Class c = objc_getClass("FlutterMetalLayer"); if (!c) return;
    if (fl_trace) {
        fl_trace_flutter();
        Method a = class_getInstanceMethod(c, sel_registerName("nextDrawable")); if (a) fl_fml_next = method_setImplementation(a, (IMP)fl_fml_nextDrawable);
        Method b = class_getInstanceMethod(c, sel_registerName("createIOSurface")); if (b) fl_fml_surface = method_setImplementation(b, (IMP)fl_fml_createIOSurface);
    }
    if (getenv("FROSTLINE_INDIUM_KEEP_FML")) { done = true; FLLOG("FlutterMetalLayer kept"); return; }
    Method m = class_getClassMethod(c, sel_registerName("enabled")); if (!m) return;
    method_setImplementation(m, (IMP)fl_flutter_metal_layer_enabled); done = true;
    FLLOG("FlutterMetalLayer disabled for this device (CAMetalLayer path)");
}

// webgl mode: the Vulkan directory through pinned descriptors (flw_vulkan_dir), with raw Linux calls on the host path (Darling's
// own calls report euid 0 and take Darwin flags). Linux arm64 open flags.
static long fl_linux5(long n, long a, long b, long c, long d, long e) {
    register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c, x3 __asm__("x3") = d, x4 __asm__("x4") = e;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4) : "memory", "cc");
    return x0;
}
static long fl_l_open_at(long dirfd, const char *name, int dir) {
    enum { L_OPENAT = 56, NONBLOCK = 04000, DIRECTORY = 040000, NOFOLLOW = 0100000, CLOEXEC = 02000000, PATH = 010000000 };
    return fl_linux5(L_OPENAT, dirfd, (long)name, (dir ? PATH | DIRECTORY : NONBLOCK) | NOFOLLOW | CLOEXEC, 0, 0);
}
static long fl_l_stat_fd(long fd, struct flw_statx *st) { return fl_linux5(291 /* statx */, fd, (long)"", 0x1000 /* AT_EMPTY_PATH */, 0x7ff, (long)st); }
static void fl_l_close_fd(long fd) { fl_linux5(57 /* close */, fd, 0, 0, 0, 0); }
static long fl_webgl_vulkan_dir(const char *dir) {
    static const struct flw_sys sys = {fl_l_open_at, fl_l_stat_fd, fl_l_close_fd};
    return flw_vulkan_dir(&sys, dir, 0 /* root only */);
}

// ---------------------------------------------------------------------------------------------------------------
// lab 3 0249 (ship form): the kit provisions the Vulkan loader, lavapipe and a driver manifest in the runtime additions
// (/usr/lib/frostline-vulkan); run.py --indium-metal passes their host path as FROSTLINE_INDIUM_VULKAN_DIR. The host loader
// is pointed at that manifest (VK_DRIVER_FILES, in the host environment through _elfcalls) and that loader is loaded first,
// so Indium's dlopen("libvulkan.so.1") resolves to it by soname. Unset: the host's own libvulkan.so.1 and ICDs, as in v41.
static bool fl_vulkan_bind(void) {
    const char *dir = getenv("FROSTLINE_INDIUM_VULKAN_DIR");
    if (fl_webgl_mode && (!dir || dir[0] != '/')) { fl_webgl_refuse("no Vulkan directory from the WebKit bridge", dir); return false; }
    if (!dir || !*dir) return true;
    fl_elf_head *ec = fl_elfcalls_head;
    if (!ec) { FLLOG("vulkan: no _elfcalls; not providing Metal"); return false; }
    char icd[1024], loader[1024], pinned[64];
    if (fl_webgl_mode) {   // the kit's root-owned directory, pinned: the files loaded are the files checked (fl_webgl.h)
        long vfd = fl_webgl_vulkan_dir(dir);
        if (vfd < 0) { fl_webgl_refuse("the Vulkan directory is not the kit's root-owned tree", dir); return false; }
        snprintf(pinned, sizeof pinned, "/proc/self/fd/%ld", vfd);   // kept open for the life of the helper
        FLLOG("vulkan: %s pinned as %s", dir, pinned);
        dir = pinned;
    }
    if (snprintf(icd, sizeof icd, "%s/lvp_icd.json", dir) >= (int)sizeof icd ||
        snprintf(loader, sizeof loader, "%s/libvulkan.so.1", dir) >= (int)sizeof loader) { FLLOG("vulkan: path too long"); return false; }
    void *libc = ec->dlopen("libc.so.6");
    auto hsetenv = libc ? (int (*)(const char *, const char *, int))ec->dlsym(libc, "setenv") : nullptr;
    if (!hsetenv || hsetenv("VK_DRIVER_FILES", icd, 1) || hsetenv("VK_ICD_FILENAMES", icd, 1)) {
        FLLOG("vulkan: cannot set the host loader's driver manifest; not providing Metal"); return false; }
    // lab 3 v51 (L3-0290): Mesa's own shader disk cache, in the same root: llvmpipe keeps the code it compiles for each
    // pipeline variant (Habo's first frame: readback 770 -> 49 ms, M). Mesa's default (~/.cache) is outside what an app
    // may write, so without this every launch compiles every pipeline again. FROSTLINE_INDIUM_MESA_CACHE=0 = off.
    if (NSString *root = fl_cache_root()) {
        const char *mc = getenv("FROSTLINE_INDIUM_MESA_CACHE");
        NSString *m = [root stringByAppendingPathComponent:@"mesa"];
        if (mc && !strcmp(mc, "0")) FLLOG("vulkan: Mesa shader cache off");
        else if (hsetenv("MESA_SHADER_CACHE_DIR", m.fileSystemRepresentation, 1) || hsetenv("MESA_SHADER_CACHE_MAX_SIZE", "256M", 1))
            FLLOG("vulkan: cannot set Mesa's shader cache directory");
        else FLLOG("vulkan: Mesa shader cache %s", m.UTF8String);
    }
    if (!ec->dlopen(loader)) { const char *e = ec->dlerror ? ec->dlerror() : nullptr;
        FLLOG("vulkan: cannot load %s (%s); run `frostline setup` to check the host libraries lavapipe needs", loader, e ? e : "?"); return false; }
    FLLOG("vulkan: loader %s, driver manifest %s (runtime additions)", loader, icd);
    return true;
}

static id<MTLDevice> fl_device(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        double t0 = fl_now_ms();
        if (!fl_vulkan_bind()) return;
        try { Indium::init(nullptr, 0, false); fl_idev = Indium::createSystemDefaultDevice(); }
        catch (const std::exception& e) { FLLOG("Indium init failed: %s", e.what()); }
        if (!fl_idev) { FLLOG("no Vulkan device; not providing Metal"); return; }
        fl_cache_install();
        // lab 3 v43: the event thread's wait timeout, FROSTLINE_INDIUM_POLL_NS (default 50 ms, as since v41; 0 = no limit).
        // A/B: with 50 ms, lavapipe's timed semaphore wait was measured spinning in FUTEX_WAIT_BITSET (227k calls/s).
        const char *pn = getenv("FROSTLINE_INDIUM_POLL_NS"); uint64_t pollNs = pn ? strtoull(pn, NULL, 0) : 50000000ull;
        if (pollNs == 0) pollNs = UINT64_MAX;   // Vulkan's infinite wait; wakeupEventLoop() wakes it for new work
        // L3-0418: one autorelease pool per poll. Completion handlers (the app's and ours) run on this thread; without a pool
        // whatever they autoreleased stayed in the thread's implicit pool for the life of the process.
        std::thread([pollNs] { for (;;) { @autoreleasepool { fl_idev->pollEvents(pollNs); } } }).detach();
        fl_shared = [FLIDevice new];
        FLLOG("created device \"%s\" in %.0f ms", fl_shared.name.UTF8String, fl_now_ms() - t0);
    });
    return fl_shared;
}
#include "fl_qc_scope.h"   // np1 (re-land of #2242): which QuartzCore call gets this device
#include "fl_metal_entry.h"   // the same rule where Metal has no file (iOS 27)
#include "fl_core_image.h"   // and Core Image in a service there
#include "fl_cached_image.h"
static id<MTLDevice> fl_system_device(void) {
    static id<MTLDevice> sys; static dispatch_once_t once;
    dispatch_once(&once, ^{ sys = MTLCreateSystemDefaultDevice(); FLLOG("system default device: %s", sys ? [[sys description] UTF8String] : "nil"); });
    return sys;
}
static void *fl_MTLCreateSystemDefaultDevice(void) {
    id<MTLDevice> d = fl_system_device() ?: fl_device();
    if (d == fl_shared) fl_patch_flutter();
    return (__bridge_retained void *)d;
}
// np1 (re-land of #2242): QuartzCore asks for the default device in two places (23F77, MEASURED call sites): -[CAMetalLayer init],
// the layer's default device, which SCNView needs (without it SCNView never committed a frame), and CAMetalContextCreate, CA's
// own Metal render context, which CA's in-process renderers create (CG accelerated drawing, IOSurface-to-CGImage, the window
// server renderers). Given this device, that context builds CA::OGL::MetalContext, which needs QuartzCore's metallib and aborts
// without it (`metallib_url != nil`, ogl-metal.mm: PDFView, compatprobe pdfkit.document-view). On the iOS simulator both get the
// host GPU; here only the layer's call gets this device, and every other QuartzCore caller gets Metal's own answer (nil: CA
// keeps its CPU path, as before #2242). The call is matched by return address, pinned per QuartzCore LC_UUID with the call's
// instruction words; no row or other words: no QuartzCore call gets this device (one log line).
static uintptr_t fl_qc_layer_return, fl_qc_header;   // QuartzCore's address just after -[CAMetalLayer init]'s call (0 = none); its header
static void fl_qc_pin(const struct mach_header *mh) {
    fl_qc_header = (uintptr_t)mh;
    const char *why = NULL;
    fl_qc_layer_return = fl_qc_site(mh, &why);
    if (!fl_qc_layer_return) { FLLOG("QuartzCore: %s; no QuartzCore call gets this device (Metal's answer)", why); return; }
    FLLOG("QuartzCore: CAMetalLayer's default device call pinned at +0x%lx; CA's own contexts keep Metal's answer", (unsigned long)(fl_qc_layer_return - 4 - fl_qc_header));
}
static void *fl_qc_MTLCreateSystemDefaultDevice(void) {
    uintptr_t lr = (uintptr_t)__builtin_return_address(0);
    if (fl_qc_gives_device(lr, fl_qc_layer_return)) return fl_MTLCreateSystemDefaultDevice();
    static std::atomic<long> n{0}; if (++n <= 3) FLLOG("QuartzCore asked for a device outside CAMetalLayer init (return +0x%lx): Metal's answer",
        (unsigned long)(lr - fl_qc_header));
    return (__bridge_retained void *)fl_system_device();
}
static void *fl_MTLCopyAllDevices(void) {
    NSArray *a = fl_system_device() ? MTLCopyAllDevices() : (fl_device() ? @[fl_device()] : @[]);
    return (__bridge_retained void *)a;
}

// trace: the engine's FML_LOG and Dart print() go to syslog; copy them to stderr (capped)
static std::atomic<long> fl_syslog_n{0};
static void fl_syslog(int pri, const char *fmt, ...) {
    if (++fl_syslog_n > 400) return;
    va_list ap; va_start(ap, fmt); char buf[1024]; vsnprintf(buf, sizeof buf, fmt, ap); va_end(ap);
    fprintf(stderr, "FLIndiumMetal: syslog[%d] %s\n", pri, buf);
}
struct fl_rebind { const char *name; void *replacement; };
static const struct fl_rebind fl_rebinds[] = {
    {"_MTLCreateSystemDefaultDevice", (void *)fl_MTLCreateSystemDefaultDevice},
    {"_MTLCopyAllDevices", (void *)fl_MTLCopyAllDevices},
    {"_syslog", (void *)fl_syslog},
};
static void fl_rebind_section(intptr_t slide, const struct section_64 *sect, const struct nlist_64 *symtab, const char *strtab,
                              const uint32_t *indirect, const char *path) {
    const uint32_t *ind = indirect + sect->reserved1;
    const bool qc = !fl_scope_all && strstr(path, "/QuartzCore.framework/QuartzCore");   // np1: fl_qc_MTLCreateSystemDefaultDevice
    void **slots = (void **)((uintptr_t)slide + sect->addr);
    for (uint64_t i = 0; i < sect->size / sizeof(void *); i++) {
        uint32_t si = ind[i];
        if (si == INDIRECT_SYMBOL_ABS || si == INDIRECT_SYMBOL_LOCAL || si == (INDIRECT_SYMBOL_LOCAL | INDIRECT_SYMBOL_ABS)) continue;
        const char *nm = strtab + symtab[si].n_un.n_strx;
        for (size_t k = 0; k < sizeof fl_rebinds / sizeof fl_rebinds[0]; k++) {
            if (strcmp(nm, fl_rebinds[k].name)) continue;
            if (fl_rebinds[k].replacement == (void *)fl_syslog && !fl_trace && !fl_syslog_copy) continue;
            void *with = fl_rebinds[k].replacement;
            if (qc && with == (void *)fl_MTLCopyAllDevices) continue;   // QuartzCore: only the layer's call (fl_qc_MTLCreateSystemDefaultDevice)
            if (qc && with == (void *)fl_MTLCreateSystemDefaultDevice) with = (void *)fl_qc_MTLCreateSystemDefaultDevice;
            uintptr_t page = (uintptr_t)&slots[i] & ~(uintptr_t)(getpagesize() - 1);
            mprotect((void *)page, getpagesize() * 2, PROT_READ | PROT_WRITE);
            slots[i] = with;
            if (fl_rebinds[k].replacement != (void *)fl_syslog) FLLOG("rebound %s in %s", nm, strrchr(path, '/') ? strrchr(path, '/') + 1 : path);
        }
    }
}
// lab 3 v71 (L3-0374): system frameworks whose only renderer is Metal and that draw an app's own content get this device
// too: VectorKit (MKMapView's renderer: Apple's basemap and every MKOverlay / MKTileOverlay) and, lab 3 v76 (L3-0388),
// CoreRE (RealityKit's engine: RealityView / ARView content; it asserts "Unable to create default system Metal device"
// without one). metal-batch 12-06: SceneKit and SpriteKit, which render with Metal on iOS and otherwise fall back to the
// Apple software OpenGL ES renderer (a different picture: SceneKit's Metal shader modifiers fail there, shadows and floors
// go missing); SpriteKit too, because a SceneKit view's overlay SKScene needs SpriteKit on Metal once SceneKit is (lab 3 v115);
// Jet too, the library SpriteKit draws with: an SKView asks Jet whether there is Metal when it chooses its layer's class, and draws with the
// device that SpriteKit has. Without Jet here the layer was OpenGL's, and an SKView beside an SCNView ended the app (-[CAEAGLLayer setDevice:]);
// QuartzCore too: with SceneKit's device but none in QuartzCore (CAMetalLayer), SCNView never committed a frame (MEASURED
// lab 3: blank window, 0 tree nodes, main thread idle after -supportsFeatureSet:; with QuartzCore listed it draws).
// Matched by framework name;
// FROSTLINE_INDIUM_METAL_IMAGES=A,B replaces the list, =none turns it off (v69 behaviour: app images only).
// A pointer, not a std::vector object: fl_init (a constructor attribute) runs before this file's C++ dynamic
// initialisers, which would reset a vector filled there, so images loaded later (a dlopen) saw an empty list.
static std::vector<std::string> *fl_renderers;
static void fl_renderers_init(void) {
    fl_renderers = new std::vector<std::string>();
    const char *v = getenv("FROSTLINE_INDIUM_METAL_IMAGES"); std::string list = v ? v : "VectorKit,CoreRE,SceneKit,SpriteKit,Jet,QuartzCore";
    if (list == "none") return;
    size_t a = 0; while (a <= list.size()) { size_t b = list.find(',', a); if (b == std::string::npos) b = list.size();
        if (b > a) fl_renderers->push_back("/" + list.substr(a, b - a) + ".framework/"); a = b + 1; }
}
static bool fl_system_renderer(const char *path) {
    if (fl_renderers) for (auto &r : *fl_renderers) if (strstr(path, r.c_str())) return true;
    return false;
}
// WebGL (webgl lane): FROSTLINE_INDIUM_WEBGL=gpu-helper puts this layer in its WebGL mode, which only WebKit's GPU helper can
// enter (its executable, checked here; the WebKit bridge sets the key there from the runner's WebGL receipt, with this layer
// inserted, and drops every inherited FROSTLINE_INDIUM_ variable). In that mode the device goes to WebCore and ANGLE only:
// their own __DATA_CONST,__got slots for MTLCreateSystemDefaultDevice are rebound to fl_webgl_device (fl_webgl.h: the mechanism
// and its measurement). Nothing else changes: no CAMetalLayer swizzle, no GOT rebinding of any other image (no
// FROSTLINE_INDIUM_METAL_SCOPE / _IMAGES), no default Vulkan driver (the bridge's directory or no device), Apple GPU family 3
// (ANGLE's Metal display needs an Apple family). Every refusal leaves the runtime's own Metal, with one frostline-limit-hit line.
static uintptr_t fl_webgl_metal;           // Metal's own MTLCreateSystemDefaultDevice, verified (0: refused, nothing rebound)
static std::atomic<long> fl_webgl_answers{0};
static std::atomic<unsigned long long> fl_webgl_refusals{0};
static void fl_webgl_refuse(const char *what, const char *detail) {
    FLLOG("webgl: %s (%s): WebGL unavailable in this helper", what, detail ? detail : "");
    fl_limit_hit(fl_webgl_refusals, "webgl-indium-refused", 1, 0, "unbounded", "stock-metal");
}
// A failed protection restore (FLW_RESTORE) is not a plain refusal: the slot is Metal's entry again, but its page stayed writable.
static std::atomic<unsigned long long> fl_webgl_writable{0};
static void fl_webgl_page_writable(const char *image) {
    FLLOG("webgl: %s: page protection not restored; slot put back to Metal's entry, page left writable: WebGL unavailable through it", image);
    fl_limit_hit(fl_webgl_writable, "webgl-got-page-left-writable", 1, 0, "unbounded", "stock-metal-page-writable");
}
// Reached only through WebCore's and ANGLE's rebound slots: the runtime's own answer, asked on every call (never frozen), else
// this layer's device. Returned retained, as the API does.
static void *fl_webgl_device(void) {
    void *sys = ((void *(*)(void))fl_webgl_metal)();
    if (sys) return sys;
    id<MTLDevice> d = fl_device();
    if (fl_webgl_answers++ == 0) FLLOG("webgl: first device request from WebCore/ANGLE: %s", d ? "Indium" : "none");
    return (__bridge_retained void *)d;
}
// The protection of ADDR's page, from the host's /proc/self/maps (Darling's memory is the host process's). Raw Linux calls, as
// the WebKit bridge makes them: this runs in the constructor, before the host libc (_elfcalls) is usable (MEASURED round 4:
// fl_host() was not available there).
static long fl_linux(long n, long a, long b, long c) {
    register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2) : "memory", "cc");
    return x0;
}
static int fl_page_prot(uintptr_t addr) {
    enum { L_OPENAT = 56, L_CLOSE = 57, L_READ = 63, L_AT_FDCWD = -100 };
    long fd = fl_linux(L_OPENAT, L_AT_FDCWD, (long)"/proc/self/maps", 0 /* O_RDONLY */);
    if (fd < 0) { FLLOG("webgl: /proc/self/maps: error %ld", -fd); return -1; }
    size_t cap = 1 << 20, n = 0; char *buf = (char *)malloc(cap); long r = 0;
    while (buf && (r = fl_linux(L_READ, fd, (long)(buf + n), (long)(cap - n))) > 0) {
        n += (size_t)r;
        if (n == cap) { char *b2 = (char *)realloc(buf, cap * 2); if (!b2) { free(buf); buf = NULL; break; } buf = b2; cap *= 2; }
    }
    fl_linux(L_CLOSE, fd, 0, 0);
    int prot = buf && r == 0 ? flw_maps_prot(buf, n, addr) : -1;
    if (prot < 0) FLLOG("webgl: no mapping for %#lx in /proc/self/maps (%zu bytes, last read %ld)", (unsigned long)addr, n, r);
    free(buf);
    return prot;
}
static void fl_webgl_image_added(const struct mach_header *mh0, intptr_t slide) {
    size_t len = 0; uintptr_t lo = (uintptr_t)_dyld_get_shared_cache_range(&len);
    const struct flw_mh *mh = (const struct flw_mh *)mh0;
    int which = flw_webgl_image(mh, lo && (uintptr_t)mh >= lo && (uintptr_t)mh < lo + len);
    if (which < 0 || !fl_webgl_metal) return;
    uintptr_t *slots[4]; int n = flw_find_slots(mh, slide, fl_webgl_metal, slots, 4);
    if (n <= 0) { fl_webgl_refuse("no MTLCreateSystemDefaultDevice GOT slot", flw_images[which]); return; }
    for (int i = 0; i < n; i++) {
        uintptr_t a = (uintptr_t)slots[i]; int prot = fl_page_prot(a);
        int e = prot < 0 ? FLW_BAD : flw_swap_slot(slots[i], fl_webgl_metal, (uintptr_t)(void *)fl_webgl_device, prot, getpagesize());
        static const char *const why[] = {"rebound", "slot not Metal's entry", "mprotect refused",
                                          "page protection not restored (slot put back to Metal's entry; page left writable)", "page protection unknown"};
        FLLOG("webgl: %s GOT slot %#lx (page %c%c%c): %s", flw_images[which], (unsigned long)a, prot > 0 && (prot & PROT_READ) ? 'r' : '-',
              prot > 0 && (prot & PROT_WRITE) ? 'w' : '-', prot > 0 && (prot & PROT_EXEC) ? 'x' : '-', why[e]);
        if (e == FLW_RESTORE) fl_webgl_page_writable(flw_images[which]);
        else if (e != FLW_OK) fl_webgl_refuse(why[e], flw_images[which]);
    }
}
// Verify Metal's entry (the symbol this layer links resolves to Metal's own exported function in the shared cache, not another
// hook) and watch for WebCore and ANGLE. dyld runs image callbacks one at a time; both images are WebCore's load-time
// dependencies, so they are rebound from this constructor (one thread at that point in every WebKit helper, MEASURED mtlscan).
static void fl_webgl_init(void) {
    uintptr_t m = (uintptr_t)(void *)&MTLCreateSystemDefaultDevice;
    Dl_info d; size_t len = 0; uintptr_t lo = (uintptr_t)_dyld_get_shared_cache_range(&len);
    const char *name = dladdr((void *)m, &d) ? flw_install_name((const struct flw_mh *)d.dli_fbase) : NULL;
    if (!name || strcmp(name, FLW_METAL) || !d.dli_sname || strcmp(d.dli_sname, "MTLCreateSystemDefaultDevice") || (uintptr_t)d.dli_saddr != m ||
        !lo || m < lo || m >= lo + len) {
        fl_webgl_refuse("MTLCreateSystemDefaultDevice is not Metal's own entry", name ? name : (d.dli_fname ?: "?"));
        return;
    }
    fl_webgl_metal = m;
    _dyld_register_func_for_add_image(fl_webgl_image_added);
}

// lab 3 v115: whether this layer answers MTLCreateSystemDefaultDevice() for the image at PATH (an app image; every image with
// FROSTLINE_INDIUM_METAL_SCOPE=all; a listed system renderer). LinuxUIObserver's SpriteKit Metal switch (L3-0332) asks it:
// SpriteKit draws with Metal when this layer gives it the device, so SceneKit's Metal renderer gets a Metal SpriteKit
// overlay renderer (Bananas' HUD; with OpenGL SpriteKit the overlay pass drew nothing and the scene never reached the screen).
// It does not create the device (it is called from image initialisers).
extern "C" __attribute__((visibility("default"))) int FLIndiumMetalProvidesDevice(const char *path) {
    if (!fl_layer_on || fl_webgl_mode || !path) return 0;
    if (strstr(path, "/System/Library/") || strstr(path, "/usr/lib/")) return fl_scope_all || fl_system_renderer(path);
    return 1;
}
// iOS 27: Metal is in Apple's shared cache only, and so are the frameworks that ask it; no slot is theirs to rebind. Metal's own
// function is replaced, by the same rule (fl_metal_entry.h). Nothing happens where Metal is a file.
static void *fl_metal_entry(void) {
    uintptr_t lr = (uintptr_t)__builtin_return_address(0); Dl_info who = {};
    const char *path = dladdr((void *)lr, &who) ? who.dli_fname : NULL;
    const bool yes = fl_me_gives_device(path, lr, FLIndiumMetalProvidesDevice(path), fl_me_ours(path), fl_scope_all, fl_qc_layer_return);
    static std::atomic<long> n{0};
    if (++n <= 6) FLLOG("Metal's entry: %s +0x%lx: %s", path ? (strrchr(path, '/') ?: path) : "?", path ? (unsigned long)(lr - (uintptr_t)who.dli_fbase) : 0ul, yes ? "this device" : "nil");
    return yes ? fl_MTLCreateSystemDefaultDevice() : NULL;
}
// The services that draw with this layer (scope all) on such an iOS: Core Image works on the processor there (fl_core_image.h).
static bool fl_ci_wanted;
static void fl_core_image_cpu(void) {
    if (!fl_ci_wanted) return;
    int got = fl_ci_use_cpu();
    if (got) { fl_ci_wanted = false; FLLOG("Core Image: %s", got > 0 ? "its own processor renderer" : "-[CIContext initWithOptions:] has another form, left as it is"); }
}
static void fl_metal_entry_install(void) {
    void *entry = dlsym(RTLD_DEFAULT, "MTLCreateSystemDefaultDevice"); Dl_info m = {};
    if (!entry || !dladdr(entry, &m) || !m.dli_fname || m.dli_saddr != entry || !strstr(m.dli_fname, "/Metal.framework/Metal")) return;
    if (!fl_me_needed(((const struct mach_header_64 *)m.dli_fbase)->flags, access(m.dli_fname, F_OK) == 0)) return;
    fl_alpha_views = fl_own_memory = true;
    const fl_me_jump jump = fl_me_jump_to((uintptr_t)(void *)fl_metal_entry);
    const uintptr_t page = (uintptr_t)getpagesize(), lo = (uintptr_t)entry & ~(page - 1), hi = ((uintptr_t)entry + sizeof jump + page - 1) & ~(page - 1);
    if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE | PROT_EXEC)) { FLLOG("Metal's entry: not replaced (errno %d): system frameworks get no device", errno); return; }
    memcpy(entry, &jump, sizeof jump); sys_icache_invalidate(entry, sizeof jump);
    if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_EXEC)) FLLOG("Metal's entry: page protection not restored (errno %d)", errno);
    FLLOG("Metal's entry replaced (it is in the shared cache only)");
    fl_ci_wanted = fl_scope_all; fl_core_image_cpu();
}
static void fl_image_added(const struct mach_header *mh0, intptr_t slide) {
    const struct mach_header_64 *mh = (const struct mach_header_64 *)mh0;
    const char *path = fl_cached_image_path(mh);
    if (!path) { Dl_info info; if (!dladdr(mh, &info) || !(path = info.dli_fname)) return; }
    {   // FROSTLINE_INDIUM_IMAGE_TRACE=1: the images the hook sees (map frameworks and every 100th; lab 3 v71)
        static const bool itrace = getenv("FROSTLINE_INDIUM_IMAGE_TRACE") != NULL; static std::atomic<long> seen{0};
        long k = ++seen; if (itrace && (strstr(path, "Map") || strstr(path, "Vector") || k % 100 == 0)) FLLOG("image #%ld %s", k, path); }
    if (strstr(path, "libFrostlineIndiumMetal")) return;
    if (fl_ci_wanted && strstr(path, "/CoreImage.framework/CoreImage")) fl_core_image_cpu();
    if (!fl_scope_all && (strstr(path, "/System/Library/") || strstr(path, "/usr/lib/")) && !fl_system_renderer(path)) return;
    if (fl_trace && fl_system_renderer(path)) FLLOG("renderer image %s", path);
    if (!fl_scope_all && strstr(path, "/QuartzCore.framework/QuartzCore")) fl_qc_pin(mh0);
    const struct segment_command_64 *linkedit = NULL; const struct symtab_command *st = NULL; const struct dysymtab_command *dst = NULL;
    const uint8_t *p = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, p += ((const struct load_command *)p)->cmdsize) {
        const struct load_command *lc = (const struct load_command *)p;
        if (lc->cmd == LC_SEGMENT_64 && !strcmp(((const struct segment_command_64 *)lc)->segname, SEG_LINKEDIT)) linkedit = (const struct segment_command_64 *)lc;
        else if (lc->cmd == LC_SYMTAB) st = (const struct symtab_command *)lc;
        else if (lc->cmd == LC_DYSYMTAB) dst = (const struct dysymtab_command *)lc;
    }
    if (!linkedit || !st || !dst || !dst->nindirectsyms) { if (fl_trace && fl_system_renderer(path)) FLLOG("renderer image without indirect symbols: %s", path); return; }
    uintptr_t base = (uintptr_t)slide + linkedit->vmaddr - linkedit->fileoff;
    const struct nlist_64 *symtab = (const struct nlist_64 *)(base + st->symoff);
    const char *strtab = (const char *)(base + st->stroff);
    const uint32_t *indirect = (const uint32_t *)(base + dst->indirectsymoff);
    p = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, p += ((const struct load_command *)p)->cmdsize) {
        const struct segment_command_64 *seg = (const struct segment_command_64 *)p;
        if (seg->cmd != LC_SEGMENT_64) continue;
        if (strcmp(seg->segname, SEG_DATA) && strcmp(seg->segname, "__DATA_CONST") && strcmp(seg->segname, "__AUTH_CONST") && strcmp(seg->segname, "__AUTH")) continue;
        const struct section_64 *s = (const struct section_64 *)(seg + 1);
        for (uint32_t j = 0; j < seg->nsects; j++) {
            uint32_t type = s[j].flags & SECTION_TYPE;
            if (type == S_LAZY_SYMBOL_POINTERS || type == S_NON_LAZY_SYMBOL_POINTERS) fl_rebind_section(slide, &s[j], symtab, strtab, indirect, path);
        }
    }
}

__attribute__((constructor)) static void fl_init(void) {
    const char *on = getenv("FROSTLINE_INDIUM_METAL");
    if (on && !strcmp(on, "0")) { FLLOG("disabled (FROSTLINE_INDIUM_METAL=0)"); return; }
    if (const char *wg = getenv("FROSTLINE_INDIUM_WEBGL")) {   // webgl lane: WebKit's GPU helper only (fl_webgl_init)
        char exe[1024] = ""; uint32_t en = sizeof exe;
        if (strcmp(wg, "gpu-helper") || _NSGetExecutablePath(exe, &en) || !flw_gpu_helper_exe(exe, getenv("DYLD_ROOT_PATH"))) {
            fl_webgl_refuse("FROSTLINE_INDIUM_WEBGL outside WebKit's GPU helper", exe[0] ? exe : wg); return; }
        fl_webgl_mode = 1;
    }
    const char *scope = getenv("FROSTLINE_INDIUM_METAL_SCOPE"); fl_scope_all = !fl_webgl_mode && scope && !strcmp(scope, "all");
    fl_layer_on = 1;
    const char *tr = getenv("FROSTLINE_INDIUM_TRACE"); fl_trace = tr && !strcmp(tr, "1");
    fl_plog_path = getenv("FROSTLINE_INDIUM_PASSLOG"); if (fl_plog_path && !*fl_plog_path) fl_plog_path = NULL;
    if (fl_plog_path && getenv("FROSTLINE_INDIUM_PASSLOG_N")) fl_plog_left = atol(getenv("FROSTLINE_INDIUM_PASSLOG_N"));
    if (fl_plog_path && getenv("FROSTLINE_INDIUM_PASSLOG_SEQ")) { long q = atol(getenv("FROSTLINE_INDIUM_PASSLOG_SEQ")); if (q > 0) fl_plog_seq = (NSUInteger)q; }
    const char *sl = getenv("FROSTLINE_INDIUM_SYSLOG"); fl_syslog_copy = sl && !strcmp(sl, "1");
    const char *pm = getenv("FROSTLINE_INDIUM_PRESENT"); fl_present_readback = pm && !strcmp(pm, "readback");
    const char *fs = getenv("FROSTLINE_INDIUM_FRAMESTATS"); fl_framestats = fs ? atoi(fs) : 0;
    fl_framestamp = getenv("FROSTLINE_INDIUM_FRAMESTAMP") && !strcmp(getenv("FROSTLINE_INDIUM_FRAMESTAMP"), "1");
    {   // lab 3 v56 L3-0310: present surface cool-down (see fl_surface_take)
        const char *c = getenv("FROSTLINE_INDIUM_POOL_COOL"), *cf = getenv("FROSTLINE_INDIUM_POOL_COOL_FRAMES"), *cm = getenv("FROSTLINE_INDIUM_POOL_COOL_MS");
        if (c && !strcmp(c, "0")) { fl_cool_frames = 0; fl_cool_ms = 0; }
        else { if (cf) fl_cool_frames = atol(cf); if (cm) fl_cool_ms = atof(cm); }
    }
    if (fl_framestats == 1) fl_framestats = 128;   // 1: windows of 128 frames; N > 1: windows of N frames
    if (fl_webgl_mode) {   // the device for WebCore and ANGLE, and nothing else (no presentation swizzle, no other image rebound)
        fl_record_constants();
        fl_webgl_init();
        FLLOG("loaded (webgl: WebKit GPU helper; device for WebCore and ANGLE only%s)", fl_webgl_metal ? "" : ", refused");
        return;
    }
    {   // lab 3 v136: rest cap (see fl_rest_wait)
        const char *rf = getenv("FROSTLINE_INDIUM_REST_FPS"), *ra = getenv("FROSTLINE_INDIUM_REST_AFTER_MS");
        if (rf) fl_rest_fps = atof(rf); if (ra) fl_rest_after_ms = atof(ra);
        Class app = objc_getClass("UIApplication"); Method se = app ? class_getInstanceMethod(app, sel_registerName("sendEvent:")) : NULL;
        if (fl_rest_fps > 0 && se) fl_orig_sendEvent = (void (*)(id, SEL, id))method_setImplementation(se, (IMP)fl_sendEvent);
        if (fl_rest_fps > 0) fl_last_input_ns.store(fl_now_ns());   // launch counts as activity: the cap starts REST_AFTER_MS later
        if (fl_rest_fps > 0) FLLOG("rest cap %.1f fps after %.0f ms without input%s", fl_rest_fps, fl_rest_after_ms, se ? "" : " (no UIApplication: never lifts)");
    }
    Method m = class_getInstanceMethod([CAMetalLayer class], @selector(nextDrawable));
    if (m) fl_orig_nextDrawable = (id (*)(id, SEL))method_setImplementation(m, (IMP)fl_nextDrawable);
    if (fl_trace) { Method sd = class_getInstanceMethod([CAMetalLayer class], @selector(setDevice:));
        if (sd) fl_orig_setDevice = (void (*)(id, SEL, id))method_setImplementation(sd, (IMP)fl_setDevice); }
    fl_record_constants();
    fl_renderers_init();
    _dyld_register_func_for_add_image(fl_image_added);
    fl_metal_entry_install();
    std::string rl; for (auto &r : *fl_renderers) rl += (rl.empty() ? "" : ",") + r.substr(1, r.size() - 12);
    FLLOG("loaded (scope=%s%s%s trace=%d present=%s pool_cool=%ldf/%.0fms)", fl_scope_all ? "all" : "app", rl.empty() ? "" : "+", rl.c_str(), fl_trace, fl_present_readback ? "readback" : "linear", fl_cool_frames, fl_cool_ms);
}

extern "C" __attribute__((visibility("default"))) id<MTLDevice> FLIndiumMetalCreateDevice(void) { return fl_device(); }
extern "C" __attribute__((visibility("default"))) long FLIndiumMetalFrames(void) { return fl_frames.load(); }
