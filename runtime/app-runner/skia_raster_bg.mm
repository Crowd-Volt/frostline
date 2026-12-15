#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <CoreGraphics/CoreGraphics.h>
#import <dispatch/dispatch.h>
#import <dlfcn.h>
#import <objc/message.h>
#import <objc/runtime.h>
#import <time.h>
#import <string.h>
#import <fcntl.h>
#import <errno.h>
#import <unistd.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <condition_variable>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>

#include "cpp/skia/include/core/SkCanvas.h"
#include "cpp/skia/include/core/SkImageInfo.h"
#include "cpp/skia/include/core/SkPicture.h"
#include "cpp/skia/include/core/SkPixmap.h"
#include "cpp/skia/include/core/SkSurface.h"

/*
 * Frostline CPU canvas for the exact RN Skia 2.4.18 app build.
 *
 * The normal SkiaUIView factory creates RNSkAppleView<RNSkPictureView> and an
 * RNSkMetalCanvasProvider. We let that factory run, preserving the app's exact
 * RNSkPictureView and renderer, then replace only RNSkView::_canvasProvider at
 * its compiled offset. The app's own renderer continues to replay SkPicture
 * objects and coalesce requestRedraw calls. This provider supplies a raster
 * SkCanvas and publishes its BGRA pixels as CGImage-backed CALayer contents.
 *
 * The static Skia archive hid SkSurface::getCanvas/peekPixels while exporting
 * SkSurfaces::Raster. The two hidden functions are addressed relative to that
 * exported anchor only after the anchor resolves inside DemoApp's pinned
 * debug dylib. Their VMAs are independently verified in the build evidence.
 *
 * Reliability item 2 (2026-11-04): throttled off-main variant of the port below. Redraws whose
 * SkPicture object and size are unchanged are skipped; requests are coalesced to the newest
 * and capped at FROSTLINE_SKIA_FPS (default 10); playback, pixel copy and CGImage creation
 * run on one dedicated render pthread (not a dispatch queue); only the contents swap runs on the
 * main queue. The
 * port's direct-playback diagnostic and surface dumps are not carried over.
 *
 * Port into the canonical lab 2 recipe (2026-11-04), from lab2-skia/skia_raster.mm
 * 7f85ca16. Two changes only: (1) the TEMPORARY 30 Hz Reanimated clock fallback
 * is installed only when FROSTLINE_SKIA_CLOCK_FALLBACK=1 (CADisplayLink ticks
 * natively in the canonical recipe); (2) PIXELS statistics are also logged on
 * every 30th frame, so post-reveal alpha is visible; (3) staged surface dump:
 * the raw BGRA surface of frames 30 and 150 is written once each to
 * $HOME/Library/Caches/frostline-skia-surface-<n>.bgra (POSIX I/O, logged).
 */

namespace RNSkia {
class RNSkPlatformContext;
class RNSkView;

class RNSkCanvasProvider {
public:
  explicit RNSkCanvasProvider(std::function<void()> requestRedraw)
      : _requestRedraw(std::move(requestRedraw)) {}
  virtual int getWidth() = 0;
  virtual int getHeight() = 0;
  virtual bool renderToCanvas(const std::function<void(SkCanvas *)> &) = 0;

protected:
  std::function<void()> _requestRedraw;
};

class RNSkRenderer {
public:
  virtual void renderImmediate(
      std::shared_ptr<RNSkCanvasProvider> canvasProvider) = 0;
};
} // namespace RNSkia

class RNSkBaseAppleView {
public:
  virtual CALayer *getLayer() = 0;
  virtual void setSize(int width, int height) = 0;
  virtual void setUseP3ColorSpace(bool useP3ColorSpace) = 0;
  virtual std::shared_ptr<RNSkia::RNSkView> getDrawView() = 0;
};

typedef id (*MetalDeviceFactory)(void);
typedef void (*ViewMoveImplementation)(id, SEL, UIView *);
typedef void (*VoidViewImplementation)(id, SEL);

static constexpr ptrdiff_t kCanvasProviderOffset = 40;
static constexpr ptrdiff_t kRendererOffset = 56;
static constexpr ptrdiff_t kRendererPictureOffset = 80;
static constexpr uintptr_t kRasterVMA = 0x3fd31ec;
static constexpr uintptr_t kGetCanvasVMA = 0x436c0c4;
static constexpr uintptr_t kPeekPixelsVMA = 0x436c334;
/* verdict20: hidden SkCanvas members of the same pinned debug dylib (llvm-nm local symbols),
 * addressed from the exported Raster anchor exactly like getCanvas/peekPixels. */
static constexpr uintptr_t kCanvasSaveVMA = 0x429f414;      // SkCanvas::save()
static constexpr uintptr_t kCanvasRestoreVMA = 0x429f438;   // SkCanvas::restore()
static constexpr uintptr_t kCanvasScaleVMA = 0x42a3384;     // SkCanvas::scale(float, float)
static constexpr uintptr_t kCanvasClipRectVMA = 0x42a3990;  // SkCanvas::clipRect(const SkRect&, SkClipOp, bool)
static const void *kRasterAssociation = &kRasterAssociation;

using RasterFactory = sk_sp<SkSurface> (*)(const SkImageInfo &,
                                            const SkSurfaceProps *);
using GetCanvasFunction = SkCanvas *(*)(SkSurface *);
using PeekPixelsFunction = bool (*)(SkSurface *, SkPixmap *);

static RasterFactory gRaster = nullptr;
static GetCanvasFunction gGetCanvas = nullptr;
static PeekPixelsFunction gPeekPixels = nullptr;
using CanvasSaveFunction = int (*)(SkCanvas *);
using CanvasVoidFunction = void (*)(SkCanvas *);
using CanvasScaleFunction = void (*)(SkCanvas *, float, float);
using CanvasClipRectFunction = void (*)(SkCanvas *, const SkRect &, SkClipOp, bool);
static CanvasSaveFunction gCanvasSave = nullptr;
static CanvasVoidFunction gCanvasRestore = nullptr;
static CanvasScaleFunction gCanvasScale = nullptr;
static CanvasClipRectFunction gCanvasClipRect = nullptr;
static VoidViewImplementation gOriginalDidMoveToWindow = nullptr;
/* verdict20 knobs. FROSTLINE_SKIA_SCALE: raster resolution relative to the view's pixel bounds
 * (the layer upscales the immutable CGImage with its normal contents filter); default below is
 * the parity-qualified value. FROSTLINE_SKIA_VISIBLE=0 disables visible-rect clip and the
 * off-window skip. */
#ifndef FROSTLINE_SKIA_DEFAULT_SCALE
#define FROSTLINE_SKIA_DEFAULT_SCALE 0.5
#endif
static double gRasterScale = FROSTLINE_SKIA_DEFAULT_SCALE;
static bool gVisibleClip = true;
static ViewMoveImplementation gOriginalWillMove = nullptr;
static VoidViewImplementation gSuperLayout = nullptr;
static VoidViewImplementation gOriginalAnimationStart = nullptr;
static ptrdiff_t gImplOffset = -1;
static std::atomic_bool gInstalled = false;
static __weak id gAnimationManager = nil;
static Ivar gAnimationCallbacksIvar = nullptr;
static dispatch_source_t gAnimationTimer = nullptr;

@interface FrostlineDisplayLink : NSObject
@property(nonatomic) CFTimeInterval timestamp;
@property(nonatomic) CFTimeInterval targetTimestamp;
@property(nonatomic) CFTimeInterval duration;
@end

@implementation FrostlineDisplayLink
@end

static FrostlineDisplayLink *gSyntheticDisplayLink = nil;
static uint64_t gAnimationTicks = 0;

static uint64_t monotonic_ns(void) {
  struct timespec value = {};
  clock_gettime(CLOCK_MONOTONIC, &value);
  return (uint64_t)value.tv_sec * 1000000000ULL + (uint64_t)value.tv_nsec;
}

static void write_line(NSString *line) {
  NSData *data = [[line stringByAppendingString:@"\n"]
      dataUsingEncoding:NSUTF8StringEncoding];
  if (data != nil) {
    (void)write(STDERR_FILENO, data.bytes, data.length);
  }
}

static void animation_start(id self, SEL selector) {
  gOriginalAnimationStart(self, selector);
  gAnimationManager = self;
  if (gAnimationTimer != nullptr) return;
  gSyntheticDisplayLink = [FrostlineDisplayLink new];
  gSyntheticDisplayLink.duration = 1.0 / 30.0;
  gAnimationTimer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0,
                                            dispatch_get_main_queue());
  dispatch_source_set_timer(gAnimationTimer, DISPATCH_TIME_NOW,
                            NSEC_PER_SEC / 30, NSEC_PER_MSEC);
  dispatch_source_set_event_handler(gAnimationTimer, ^{
    id manager = gAnimationManager;
    if (manager == nil || gAnimationCallbacksIvar == nullptr) return;
    NSArray *callbacks = object_getIvar(manager, gAnimationCallbacksIvar);
    if (callbacks.count == 0) return;
    CFTimeInterval now = CACurrentMediaTime();
    gSyntheticDisplayLink.timestamp = now - gSyntheticDisplayLink.duration;
    gSyntheticDisplayLink.targetTimestamp = now;
    using AnimationFrameMessage = void (*)(id, SEL, id);
    reinterpret_cast<AnimationFrameMessage>(objc_msgSend)(
        manager, sel_registerName("onAnimationFrame:"), gSyntheticDisplayLink);
    ++gAnimationTicks;
    if (gAnimationTicks <= 4 || (gAnimationTicks % 30) == 0) {
      write_line([NSString stringWithFormat:
          @"frostline-skia-raster: CLOCK tick=%llu callbacks=%lu hz=30",
          (unsigned long long)gAnimationTicks,
          (unsigned long)callbacks.count]);
    }
  });
  dispatch_resume(gAnimationTimer);
  write_line(@"frostline-skia-raster: CLOCK installed seam=-[REANodesManager startUpdatingOnAnimationFrame] hz=30");
}

static BOOL image_is_demoapp(const char *path) {
  if (path == nullptr) {
    return NO;
  }
  NSString *image = [NSString stringWithUTF8String:path];
  // canon4.16: by the debug dylib's own name; the bundle directory may be renamed (frostline add --name). kRasterVMA still
  // pins the exact build.
  return [image hasSuffix:@"/DemoAppDev.debug.dylib"];
}

struct RasterImageInfoABI {
  void *colorSpace;
  SkColorType colorType;
  SkAlphaType alphaType;
  int32_t width;
  int32_t height;
};
static_assert(sizeof(RasterImageInfoABI) == sizeof(SkImageInfo),
              "SkImageInfo ABI size changed");
static_assert(offsetof(RasterImageInfoABI, width) == 16,
              "SkImageInfo dimensions offset changed");

struct RasterPixmapABI {
  const void *pixels;
  size_t rowBytes;
  RasterImageInfoABI info;
};
static_assert(sizeof(RasterPixmapABI) == sizeof(SkPixmap),
              "SkPixmap ABI size changed");
static_assert(offsetof(RasterPixmapABI, info) == 16,
              "SkPixmap image-info offset changed");

/*
 * Throttled, off-main raster state (reliability item 2). Owned by a shared_ptr so queued blocks keep
 * it alive after the provider is destroyed. Main-thread fields: wantW/H, pendingCb, pendingPicture,
 * lastPicture, inFlight, timerArmed, lastStartNs and the counters. Render-queue fields: surface and
 * surfaceW/H.
 */
struct RasterState {
  CALayer *layer = nil;
  int wantW = -1, wantH = -1;
  bool sizeDirty = true;
  std::function<void(SkCanvas *)> pendingCb;
  sk_sp<SkPicture> pendingPicture;  // refs held so a compared address cannot be reused
  sk_sp<SkPicture> lastPicture;
  uint64_t scheduled = 0;
  bool inFlight = false, timerArmed = false;
  uint64_t lastStartNs = 0, intervalNs = 100000000ULL;
  uint64_t requests = 0, skippedSame = 0, coalesced = 0, frames = 0, totalBgNs = 0, totalMainNs = 0;
  uint64_t skippedInvisible = 0, identicalPixels = 0, clipped = 0;
  CGRect clip = CGRectNull;           // main thread: visible rect in view points (CGRectNull = whole view)
  bool deferredInvisible = false;     // main thread: newest callback held while off-window
  std::vector<uint8_t> lastPixels;    // render thread: previous published pixels
  float pointW = 0, pointH = 0;       // main thread: view size in points
  __weak UIView *view = nil;          // main thread
  std::function<void(SkCanvas *)> lastCb;  // main thread: newest callback rastered clipped (or held)
  CGRect lastClip = CGRectNull;       // main thread: clip of the last scheduled raster
  bool recheckArmed = false;          // main thread
  sk_sp<SkSurface> surface;  // render queue only: full-resolution surface
  int surfaceW = -1, surfaceH = -1;  // render queue only
  sk_sp<SkSurface> smallSurface;     // render queue only: reduced-scale surface
  int smallW = -1, smallH = -1;      // render queue only
  // render queue only: parity gate for the reduced raster scale. 0 = undecided (full), 1 = reduced passes,
  // 2 = reduced fails (full). Re-checked on size change and every kScaleRecheck rasters.
  int scaleMode = 0, checkedW = -1, checkedH = -1;
  uint32_t sinceCheck = 0;
  uint64_t calibrations = 0, calibrationsPassed = 0;
};

static void raster_schedule(const std::shared_ptr<RasterState> &st);

// Main thread. False when no part of the view can be on screen (no window, hidden ancestor, or
// geometry fully outside the window / clipping ancestors); otherwise records the visible rect in
// view points (CGRectNull = whole view). View alpha is not used: an alpha change has no redraw
// trigger, so an alpha-0 view is still rastered.
static bool raster_visibility(const std::shared_ptr<RasterState> &st) {
  UIView *view = st->view;
  if (!gVisibleClip || view == nil) { st->clip = CGRectNull; return true; }
  UIWindow *window = view.window;
  if (window == nil) return false;
  for (UIView *v = view; v != nil; v = v.superview)
    if (v.hidden) return false;
  CGRect bounds = view.bounds;
  CGRect visible = CGRectIntersection([view convertRect:bounds toView:nil], window.bounds);
  for (UIView *v = view.superview; v != nil && !CGRectIsNull(visible) && !CGRectIsEmpty(visible); v = v.superview)
    if (v.clipsToBounds) visible = CGRectIntersection(visible, [v convertRect:v.bounds toView:nil]);
  if (CGRectIsNull(visible) || CGRectIsEmpty(visible)) return false;
  CGRect local = CGRectIntersection([view convertRect:visible fromView:nil], bounds);
  if (CGRectIsNull(local) || CGRectIsEmpty(local)) return false;
  bool whole = local.origin.x <= bounds.origin.x + 0.5 && local.origin.y <= bounds.origin.y + 0.5 &&
               CGRectGetMaxX(local) >= CGRectGetMaxX(bounds) - 0.5 &&
               CGRectGetMaxY(local) >= CGRectGetMaxY(bounds) - 0.5;
  st->clip = whole ? CGRectNull : CGRectOffset(local, -bounds.origin.x, -bounds.origin.y);
  return true;
}

// Main thread: a held (off-screen) or clipped frame is re-rastered once the view is visible again
// or its visible rect changed, even when the app sends no new redraw (static picture).
static void raster_recheck(const std::shared_ptr<RasterState> &st) {
  if (!st->lastCb && !(st->deferredInvisible && st->pendingCb)) return;
  if (!raster_visibility(st)) { return; }
  if (st->deferredInvisible && st->pendingCb) {
    st->deferredInvisible = false;
    raster_schedule(st);
    return;
  }
  if (st->lastCb && !CGRectEqualToRect(st->clip, st->lastClip) && !st->pendingCb) {
    st->pendingCb = st->lastCb;   // same picture, new visible rect
    st->sizeDirty = true;
    raster_schedule(st);
  }
}

static void raster_arm_recheck(const std::shared_ptr<RasterState> &st) {
  if (st->recheckArmed) return;
  st->recheckArmed = true;
  std::weak_ptr<RasterState> weak = st;
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 200 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
    auto keep = weak.lock();
    if (!keep) return;
    keep->recheckArmed = false;
    raster_recheck(keep);
    if ((keep->deferredInvisible && keep->pendingCb) || (keep->lastCb && !CGRectIsNull(keep->lastClip)))
      raster_arm_recheck(keep);
  });
}

// One dedicated render thread (std::thread = pthread) for all providers instead of a dispatch queue:
// rasterization runs outside libdispatch's workqueue/workloop machinery (lab 2 reliability r3/r4:
// extra workqueue traffic exposed Darling's "Invalid wlh state" workloop trap more often).
static std::mutex gRenderLock;
static std::condition_variable gRenderCv;
static std::deque<std::function<void()>> gRenderJobs;
static void render_submit(std::function<void()> job) {
  static std::once_flag started;
  std::call_once(started, [] {
    std::thread([] {
      pthread_setname_np("frostline.skia.raster");
      for (;;) {
        std::function<void()> next;
        {
          std::unique_lock<std::mutex> lock(gRenderLock);
          gRenderCv.wait(lock, [] { return !gRenderJobs.empty(); });
          next = std::move(gRenderJobs.front());
          gRenderJobs.pop_front();
        }
        @autoreleasepool { next(); }
      }
    }).detach();
  });
  {
    std::lock_guard<std::mutex> lock(gRenderLock);
    gRenderJobs.push_back(std::move(job));
  }
  gRenderCv.notify_one();
}

// Render thread: draw the newest callback into the raster surface, copy the pixels into an immutable
// CGImage, then hand only the contents swap to the main queue.
// Render thread: draw cb into a cached w x h surface, scaled from the view's full pixel size and clipped to the
// visible rect (full pixels; CGRectNull = whole view). Returns the pixels through peekPixels.
static bool raster_draw(sk_sp<SkSurface> &surface, int &sw, int &sh, int w, int h, int fullW, int fullH,
                        CGRect clipFull, const std::function<void(SkCanvas *)> &cb, RasterPixmapABI &pixels) {
  if (surface == nullptr || sw != w || sh != h) {
    RasterImageInfoABI abi = {nullptr, kBGRA_8888_SkColorType, kPremul_SkAlphaType, w, h};
    surface = gRaster(reinterpret_cast<const SkImageInfo &>(abi), nullptr);
    sw = w; sh = h;
    write_line([NSString stringWithFormat:@"frostline-skia-raster: SURFACE px=%dx%d %s", w, h,
                surface ? "ok" : "FAILED"]);
  }
  if (surface == nullptr) return false;
  SkCanvas *canvas = gGetCanvas(surface.get());
  if (canvas == nullptr) return false;
  bool scaled = (w != fullW || h != fullH);
  bool clipping = !CGRectIsNull(clipFull);
  float sx = (float)w / (float)fullW, sy = (float)h / (float)fullH;
  if (scaled || clipping) gCanvasSave(canvas);
  if (clipping) {
    CGRect c = scaled ? CGRectIntegral(CGRectMake(clipFull.origin.x * sx, clipFull.origin.y * sy,
                                                  clipFull.size.width * sx, clipFull.size.height * sy))
                      : clipFull;
    SkRect r = SkRect::MakeXYWH((float)c.origin.x, (float)c.origin.y, (float)c.size.width, (float)c.size.height);
    gCanvasClipRect(canvas, r, SkClipOp::kIntersect, false);
  }
  if (scaled) gCanvasScale(canvas, sx, sy);
  cb(canvas);
  if (scaled || clipping) gCanvasRestore(canvas);
  pixels = {};
  return gPeekPixels(surface.get(), reinterpret_cast<SkPixmap *>(&pixels)) && pixels.pixels;
}

// Render thread: compare the reduced raster, bilinearly upsampled the way the layer magnifies it, against the
// full raster over the visible rect. Premultiplied BGRA, 0-255 channel scale.
struct ScaleParity { int maxDiff = 0; double mean = 0; uint64_t opaqueish = 0, pixels = 0; };
static ScaleParity raster_scale_parity(const RasterPixmapABI &full, int fw, int fh,
                                       const RasterPixmapABI &small, int w, int h, CGRect clipFull) {
  ScaleParity r;
  int x0 = 0, y0 = 0, x1 = fw, y1 = fh;
  if (!CGRectIsNull(clipFull)) {
    x0 = std::max(0, (int)clipFull.origin.x); y0 = std::max(0, (int)clipFull.origin.y);
    x1 = std::min(fw, (int)CGRectGetMaxX(clipFull)); y1 = std::min(fh, (int)CGRectGetMaxY(clipFull));
  }
  const uint8_t *F = static_cast<const uint8_t *>(full.pixels), *S = static_cast<const uint8_t *>(small.pixels);
  uint64_t sum = 0;
  float kx = (float)w / (float)fw, ky = (float)h / (float)fh;
  for (int y = y0; y < y1; ++y) {
    float syf = std::min(std::max((y + 0.5f) * ky - 0.5f, 0.0f), (float)(h - 1));
    int sy0 = (int)syf, sy1 = std::min(sy0 + 1, h - 1); float fy = syf - sy0;
    const uint8_t *r0 = S + small.rowBytes * (size_t)sy0, *r1 = S + small.rowBytes * (size_t)sy1;
    const uint8_t *fr = F + full.rowBytes * (size_t)y;
    for (int x = x0; x < x1; ++x) {
      float sxf = std::min(std::max((x + 0.5f) * kx - 0.5f, 0.0f), (float)(w - 1));
      int sx0 = (int)sxf, sx1 = std::min(sx0 + 1, w - 1); float fx = sxf - sx0;
      for (int c = 0; c < 4; ++c) {
        float v = (r0[4 * sx0 + c] * (1 - fx) + r0[4 * sx1 + c] * fx) * (1 - fy) +
                  (r1[4 * sx0 + c] * (1 - fx) + r1[4 * sx1 + c] * fx) * fy;
        int d = std::abs((int)std::lround(v) - (int)fr[4 * x + c]);
        r.maxDiff = std::max(r.maxDiff, d); sum += (uint64_t)d;
      }
      r.opaqueish += fr[4 * x + 3] >= 4;
      ++r.pixels;
    }
  }
  r.mean = r.pixels ? (double)sum / (double)(r.pixels * 4) : 0;
  return r;
}

static constexpr uint32_t kScaleRecheck = 64;   // rasters between parity re-checks
static constexpr int kScaleMaxDiff = 8;         // per channel, 0-255
static constexpr double kScaleMeanDiff = 0.5;   // per channel, 0-255

// Render thread: draw the newest callback, copy the pixels into an immutable CGImage, then hand only the contents
// swap to the main queue. The reduced raster scale is used only after a parity check against a full raster of the
// same picture passed for this canvas (blank frames do not decide); sharp content keeps full resolution.
static void raster_render_on_queue(std::shared_ptr<RasterState> st,
                                   std::function<void(SkCanvas *)> cb, bool sampleAlpha,
                                   int fullW, int fullH, CGRect clipFull) {
  uint64_t t0 = monotonic_ns();
  int sw = std::max(1, (int)std::lround(fullW * gRasterScale));
  int shh = std::max(1, (int)std::lround(fullH * gRasterScale));
  bool reducible = sw < fullW || shh < fullH;
  if (reducible && (st->checkedW != fullW || st->checkedH != fullH)) {
    st->scaleMode = 0; st->checkedW = fullW; st->checkedH = fullH;
  }
  bool calibrate = reducible && (st->scaleMode == 0 || st->sinceCheck >= kScaleRecheck);
  bool useSmall = reducible && !calibrate && st->scaleMode == 1;
  int w = useSmall ? sw : fullW, h = useSmall ? shh : fullH;
  RasterPixmapABI pixels = {};
  bool ok = useSmall ? raster_draw(st->smallSurface, st->smallW, st->smallH, sw, shh, fullW, fullH, clipFull, cb, pixels)
                     : raster_draw(st->surface, st->surfaceW, st->surfaceH, fullW, fullH, fullW, fullH, clipFull, cb, pixels);
  if (reducible && !calibrate) ++st->sinceCheck;
  if (ok && calibrate) {
    uint64_t c0 = monotonic_ns();
    RasterPixmapABI small = {};
    if (raster_draw(st->smallSurface, st->smallW, st->smallH, sw, shh, fullW, fullH, clipFull, cb, small)) {
      ScaleParity p = raster_scale_parity(pixels, fullW, fullH, small, sw, shh, clipFull);
      bool content = p.pixels && p.opaqueish * 100 >= p.pixels;   // >= 1% visibly covered
      int before = st->scaleMode;
      if (content) {
        bool pass = p.maxDiff <= kScaleMaxDiff && p.mean <= kScaleMeanDiff;
        st->scaleMode = pass ? 1 : 2; st->sinceCheck = 0;
        ++st->calibrations; st->calibrationsPassed += pass;
      }
      if (content || st->calibrations == 0)
        write_line([NSString stringWithFormat:
            @"frostline-skia-raster: SCALECHECK full=%dx%d reduced=%dx%d max=%d mean=%.3f covered_permille=%llu "
             "decision=%s->%s check_us=%llu checks=%llu passed=%llu",
            fullW, fullH, sw, shh, p.maxDiff, p.mean,
            (unsigned long long)(p.pixels ? p.opaqueish * 1000 / p.pixels : 0),
            before == 1 ? "reduced" : before == 2 ? "full" : "undecided",
            st->scaleMode == 1 ? "reduced" : st->scaleMode == 2 ? "full" : "undecided(blank)",
            (unsigned long long)((monotonic_ns() - c0) / 1000),
            (unsigned long long)st->calibrations, (unsigned long long)st->calibrationsPassed]);
    }
  }
  CGImageRef image = nullptr;
  uint64_t alphaNonzero = 0;
  if (ok) {
        size_t byteCount = pixels.rowBytes * (size_t)h;
        bool same = st->lastPixels.size() == byteCount &&
                    memcmp(st->lastPixels.data(), pixels.pixels, byteCount) == 0;
        if (same) {
          ++st->identicalPixels;  // byte-identical raster: keep the presented contents, no CA commit
        } else {
        st->lastPixels.assign(static_cast<const uint8_t *>(pixels.pixels),
                              static_cast<const uint8_t *>(pixels.pixels) + byteCount);
        CFDataRef data = CFDataCreate(kCFAllocatorDefault, static_cast<const UInt8 *>(pixels.pixels), (CFIndex)byteCount);
        CGDataProviderRef provider = data ? CGDataProviderCreateWithCFData(data) : nullptr;
        CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        if (provider && cs)
          image = CGImageCreate((size_t)w, (size_t)h, 8, 32, pixels.rowBytes, cs,
                                kCGBitmapByteOrder32Little | kCGImageAlphaPremultipliedFirst, provider,
                                nullptr, false, kCGRenderingIntentDefault);
        if (cs) CFRelease(cs);
        if (provider) CFRelease(provider);
        if (data) CFRelease(data);
        }
        if (sampleAlpha) {
          const uint8_t *bytes = static_cast<const uint8_t *>(pixels.pixels);
          for (int y = 0; y < h; y += 2)
            for (int x = 0; x < w; x += 2) alphaNonzero += bytes[pixels.rowBytes * (size_t)y + 4 * (size_t)x + 3] != 0;
        }
  }
  uint64_t bgNs = monotonic_ns() - t0;
  dispatch_async(dispatch_get_main_queue(), ^{
    uint64_t m0 = monotonic_ns();
    if (image != nullptr) {
      [CATransaction begin];
      [CATransaction setDisableActions:YES];
      st->layer.contents = (__bridge id)image;
      [CATransaction commit];
      CGImageRelease(image);
    }
    st->inFlight = false;
    ++st->frames;
    st->totalBgNs += bgNs;
    st->totalMainNs += monotonic_ns() - m0;
    if (st->frames <= 8 || st->frames % 30 == 0) {
      write_line([NSString stringWithFormat:
          @"frostline-skia-raster: FRAME n=%llu px=%dx%d full=%dx%d bg_us=%llu avg_bg_us=%llu avg_main_us=%llu "
           "requests=%llu skipped_same=%llu coalesced=%llu skipped_invisible=%llu identical=%llu clipped=%llu "
           "alpha_nonzero_q=%llu scale_mode=%d",
          (unsigned long long)st->frames, w, h, fullW, fullH, (unsigned long long)(bgNs / 1000),
          (unsigned long long)(st->totalBgNs / st->frames / 1000),
          (unsigned long long)(st->totalMainNs / st->frames / 1000),
          (unsigned long long)st->requests, (unsigned long long)st->skippedSame,
          (unsigned long long)st->coalesced, (unsigned long long)st->skippedInvisible,
          (unsigned long long)st->identicalPixels, (unsigned long long)st->clipped,
          (unsigned long long)alphaNonzero, st->scaleMode]);
    }
    if (st->pendingCb) raster_schedule(st);
  });
}

// Main queue: start the pending render now, or arm one trailing timer for the rest of the interval.
static void raster_schedule(const std::shared_ptr<RasterState> &st) {
  if (st->inFlight || !st->pendingCb || st->wantW <= 0 || st->wantH <= 0) return;
  uint64_t now = monotonic_ns();
  uint64_t elapsed = now - st->lastStartNs;
  if (st->lastStartNs != 0 && elapsed < st->intervalNs) {
    if (st->timerArmed) return;
    st->timerArmed = true;
    std::shared_ptr<RasterState> keep = st;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(st->intervalNs - elapsed)),
                   dispatch_get_main_queue(), ^{
      keep->timerArmed = false;
      raster_schedule(keep);
    });
    return;
  }
  std::function<void(SkCanvas *)> cb = std::move(st->pendingCb);
  st->pendingCb = nullptr;
  st->lastPicture = std::move(st->pendingPicture);
  st->pendingPicture = nullptr;
  uint64_t n = ++st->scheduled;
  bool sampleAlpha = n <= 8 || n % 30 == 0;
  st->sizeDirty = false;
  st->inFlight = true;
  st->lastStartNs = now;
  int fullW = st->wantW, fullH = st->wantH;
  CGRect clipPx = CGRectNull;
  if (!CGRectIsNull(st->clip) && st->pointW > 0 && st->pointH > 0) {
    // visible rect, view points -> full-resolution pixels, expanded outward to whole pixels
    CGFloat sx = (CGFloat)fullW / st->pointW, sy = (CGFloat)fullH / st->pointH;
    clipPx = CGRectIntegral(CGRectMake(st->clip.origin.x * sx, st->clip.origin.y * sy,
                                       st->clip.size.width * sx, st->clip.size.height * sy));
    ++st->clipped;
  }
  st->lastClip = st->clip;
  if (!CGRectIsNull(st->clip)) { st->lastCb = cb; raster_arm_recheck(st); }
  else st->lastCb = nullptr;
  std::shared_ptr<RasterState> keep = st;
  render_submit([keep, cb, sampleAlpha, fullW, fullH, clipPx] {
    raster_render_on_queue(keep, cb, sampleAlpha, fullW, fullH, clipPx);
  });
}

class RNSkRasterCanvasProvider final : public RNSkia::RNSkCanvasProvider {
public:
  RNSkRasterCanvasProvider()
      : RNSkCanvasProvider([] {}), _layer([CALayer layer]), _state(std::make_shared<RasterState>()) {
    _layer.contentsGravity = kCAGravityResize;
    _layer.masksToBounds = YES;
    _layer.opaque = NO;
    _state->layer = _layer;
    const char *fps = getenv("FROSTLINE_SKIA_FPS");
    double hz = fps ? atof(fps) : 10.0;
    if (hz > 0 && hz <= 120) _state->intervalNs = (uint64_t)(1e9 / hz);
  }

  int getWidth() override { return _state->wantW; }
  int getHeight() override { return _state->wantH; }

  // Main thread (RNSkView::requestRedraw / redraw). Never draws here: records the newest callback
  // and lets raster_schedule coalesce, cap and hand it to the render queue.
  bool renderToCanvas(const std::function<void(SkCanvas *)> &callback) override {
    if (![[NSThread currentThread] isMainThread] || _state->wantW <= 0) return false;
    ++_state->requests;
    SkPicture *picture = _renderer == nullptr ? nullptr
        : *reinterpret_cast<SkPicture *const *>(reinterpret_cast<uint8_t *>(_renderer) + kRendererPictureOffset);
    if (picture != nullptr && picture == _state->lastPicture.get() && !_state->sizeDirty && !_state->pendingCb) {
      ++_state->skippedSame;   // same SkPicture object, same size: the presented frame is current
      return true;
    }
    if (_state->pendingCb) ++_state->coalesced;
    _state->pendingCb = callback;   // copies the lambda, which holds its own sk_sp<SkPicture>
    _state->pendingPicture = picture ? sk_ref_sp(picture) : nullptr;
    if (!updateVisibility()) {
      // off-window / hidden / fully clipped: keep only the newest callback; didMoveToWindow or
      // the next visible request rasters it. Nothing on screen can show this frame.
      ++_state->skippedInvisible;
      _state->deferredInvisible = true;
      raster_arm_recheck(_state);
      return true;
    }
    _state->deferredInvisible = false;
    raster_schedule(_state);
    return true;
  }

  bool updateVisibility() { return raster_visibility(_state); }
  void windowChanged() { raster_recheck(_state); }
  void setView(UIView *view) { _state->view = view; }

  bool setSize(int width, int height, CGFloat density) {
    int pixelWidth = std::max(1, (int)std::lround(width * density));
    int pixelHeight = std::max(1, (int)std::lround(height * density));
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    _layer.frame = CGRectMake(0, 0, width, height);
    _layer.contentsScale = density;
    [CATransaction commit];
    if (pixelWidth == _state->wantW && pixelHeight == _state->wantH) return false;
    _state->wantW = pixelWidth;
    _state->wantH = pixelHeight;
    _state->pointW = (float)width;
    _state->pointH = (float)height;
    _state->sizeDirty = true;
    write_line([NSString stringWithFormat:
        @"frostline-skia-raster: SIZE points=%dx%d density=%.3f px=%dx%d fps_cap=%.1f offmain=1 "
         "raster_scale=%.3f visible_clip=%d",
        width, height, (double)density, pixelWidth, pixelHeight, 1e9 / (double)_state->intervalNs,
        gRasterScale, (int)gVisibleClip]);
    return true;
  }

  CALayer *layer() { return _layer; }
  void setRenderer(RNSkia::RNSkRenderer *renderer) { _renderer = renderer; }

private:
  /*
   * Keep the first derived fields ABI-compatible with RNSkMetalCanvasProvider:
   * context@40, WindowContext unique pointer@56, layer@64, useP3@72. This keeps
   * RNSkAppleView's non-virtual getLayer/setUseP3ColorSpace helpers safe after
   * the provider swap. Its Metal setSize path remains bypassed by raster_layout.
   */
  std::shared_ptr<void> _compatContext;
  [[maybe_unused]] void *_compatWindowContext = nullptr;
  CALayer *_layer;
  [[maybe_unused]] bool _compatUseP3 = false;
  std::shared_ptr<RasterState> _state;
  RNSkia::RNSkRenderer *_renderer = nullptr;
};

static std::shared_ptr<RNSkBaseAppleView> *impl_slot(id self) {
  if (gImplOffset < 0) return nullptr;
  return reinterpret_cast<std::shared_ptr<RNSkBaseAppleView> *>(
      reinterpret_cast<uint8_t *>((__bridge void *)self) + gImplOffset);
}

static std::shared_ptr<RNSkia::RNSkCanvasProvider> *canvas_slot(
    RNSkia::RNSkView *view) {
  return reinterpret_cast<std::shared_ptr<RNSkia::RNSkCanvasProvider> *>(
      reinterpret_cast<uint8_t *>(view) + kCanvasProviderOffset);
}

static std::shared_ptr<RNSkia::RNSkRenderer> *renderer_slot(
    RNSkia::RNSkView *view) {
  return reinterpret_cast<std::shared_ptr<RNSkia::RNSkRenderer> *>(
      reinterpret_cast<uint8_t *>(view) + kRendererOffset);
}

// canon4.5 P68: the SkiaUIView keeps a weak reference to its raster provider. The provider is owned by RN Skia's
// draw view (its canvas-provider slot); a JS reload releases the draw view while the SkiaUIView is still in the
// hierarchy, and the old raw pointer was then used by didMoveToWindow (SIGSEGV in raster_recheck, c4.5-a2).
@interface FrostlineRasterProviderBox : NSObject {
@public
  std::weak_ptr<RNSkRasterCanvasProvider> provider;
}
@end
@implementation FrostlineRasterProviderBox
@end

static std::shared_ptr<RNSkRasterCanvasProvider> associated_provider(id self) {
  FrostlineRasterProviderBox *box = objc_getAssociatedObject(self, kRasterAssociation);
  return box == nil ? nullptr : box->provider.lock();
}

static void raster_will_move(id self, SEL selector, UIView *newSuperview) {
  gOriginalWillMove(self, selector, newSuperview);
  if (newSuperview == nil || associated_provider(self) != nullptr) return;

  auto *impl = impl_slot(self);
  if (impl == nullptr || *impl == nullptr) {
    write_line(@"frostline-skia-raster: ERROR original factory returned no impl");
    return;
  }
  std::shared_ptr<RNSkia::RNSkView> drawView = (*impl)->getDrawView();
  if (drawView == nullptr) {
    write_line(@"frostline-skia-raster: ERROR impl returned no draw view");
    return;
  }

  CALayer *metalLayer = (*impl)->getLayer();
  [metalLayer removeFromSuperlayer];
  auto raster = std::make_shared<RNSkRasterCanvasProvider>();
  *canvas_slot(drawView.get()) = raster;
  [((UIView *)self).layer addSublayer:raster->layer()];
  raster->setView((UIView *)self);
  FrostlineRasterProviderBox *box = [FrostlineRasterProviderBox new];
  box->provider = raster;
  objc_setAssociatedObject(self, kRasterAssociation, box, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
  write_line([NSString stringWithFormat:
      @"frostline-skia-raster: ATTACHED view=%p drawView=%p "
       "canvasOffset=%td rendererOffset=%td",
      self, drawView.get(), kCanvasProviderOffset, kRendererOffset]);
}

static void raster_layout(id self, SEL selector) {
  gSuperLayout(self, selector);
  std::shared_ptr<RNSkRasterCanvasProvider> provider = associated_provider(self);
  if (provider == nullptr) return;
  CGRect bounds = ((UIView *)self).bounds;
  CGFloat density = UIScreen.mainScreen.scale;
  bool changed = provider->setSize((int)std::lround(bounds.size.width),
                                   (int)std::lround(bounds.size.height),
                                   density);
  if (!changed) return;

  auto *impl = impl_slot(self);
  if (impl == nullptr || *impl == nullptr) return;
  std::shared_ptr<RNSkia::RNSkView> drawView = (*impl)->getDrawView();
  if (drawView == nullptr) return;
  auto providerShared = *canvas_slot(drawView.get());
  auto renderer = *renderer_slot(drawView.get());
  if (renderer != nullptr) {
    provider->setRenderer(renderer.get());
    renderer->renderImmediate(providerShared);
  }
}

static void raster_did_move_to_window(id self, SEL selector) {
  if (gOriginalDidMoveToWindow) gOriginalDidMoveToWindow(self, selector);
  std::shared_ptr<RNSkRasterCanvasProvider> provider = associated_provider(self);
  if (provider != nullptr) provider->windowChanged();
}

static void install_or_retry(unsigned attemptsRemaining) {
  if (gInstalled.load()) return;
  MetalDeviceFactory makeDevice = reinterpret_cast<MetalDeviceFactory>(
      dlsym(RTLD_DEFAULT, "MTLCreateSystemDefaultDevice"));
  Class skiaClass = objc_getClass("SkiaUIView");
  if (makeDevice == nullptr || skiaClass == Nil) {
    if (attemptsRemaining != 0) {
      dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC),
                     dispatch_get_main_queue(), ^{
        install_or_retry(attemptsRemaining - 1);
      });
    }
    return;
  }
  if (makeDevice() != nil) {
    write_line(@"frostline-skia-raster: Metal available; hook not installed");
    return;
  }
  // canon4.24 goal 2: STOPGAP (kept). This CPU canvas engages only in the one DemoApp build whose Skia offsets it pins;
  // every other RN Skia app gets its Metal device from the app-scoped Indium layer (launch.py's Metal rule), so none aborts.
  // It is not retired yet: on the layer, RN Skia 2.4.18's Ganesh canvas presents but draws nothing (MEASURED canon4.24 r2,
  // DemoApp home: the header's Skia gradient is missing on the layer and drawn by this canvas; the rest is identical).
  // FROSTLINE_SKIA_RASTER=off (launch token noskiaraster): stand aside for the layer's device.
  const char *mode = getenv("FROSTLINE_SKIA_RASTER");
  if (mode && !strcmp(mode, "off")) {
    typedef id (*LayerDevice)(void);
    LayerDevice layer = reinterpret_cast<LayerDevice>(dlsym(RTLD_DEFAULT, "FLIndiumMetalCreateDevice"));
    if (layer != nullptr && layer() != nil) {
      write_line(@"frostline-skia-raster: FROSTLINE_SKIA_RASTER=off and the Indium Metal layer provides the device; hook not installed");
      return;
    }
  }

  gRaster = reinterpret_cast<RasterFactory>(dlsym(
      RTLD_DEFAULT,
      "_ZN10SkSurfaces6RasterERK11SkImageInfoPK14SkSurfaceProps"));
  Dl_info rasterImage = {};
  if (gRaster == nullptr ||
      dladdr(reinterpret_cast<const void *>(gRaster), &rasterImage) == 0 ||
      !image_is_demoapp(rasterImage.dli_fname)) {
    write_line(@"frostline-skia-raster: ERROR exported Raster anchor missing/wrong image");
    return;
  }
  intptr_t slide = reinterpret_cast<uintptr_t>(gRaster) - kRasterVMA;
  gGetCanvas = reinterpret_cast<GetCanvasFunction>(slide + kGetCanvasVMA);
  gPeekPixels = reinterpret_cast<PeekPixelsFunction>(slide + kPeekPixelsVMA);
  gCanvasSave = reinterpret_cast<CanvasSaveFunction>(slide + kCanvasSaveVMA);
  gCanvasRestore = reinterpret_cast<CanvasVoidFunction>(slide + kCanvasRestoreVMA);
  gCanvasScale = reinterpret_cast<CanvasScaleFunction>(slide + kCanvasScaleVMA);
  gCanvasClipRect = reinterpret_cast<CanvasClipRectFunction>(slide + kCanvasClipRectVMA);
  if (const char *scale = getenv("FROSTLINE_SKIA_SCALE")) {
    double v = atof(scale);
    if (v >= 0.125 && v <= 1.0) gRasterScale = v;
  }
  if (const char *vis = getenv("FROSTLINE_SKIA_VISIBLE")) gVisibleClip = strcmp(vis, "0") != 0;

  Method move = class_getInstanceMethod(skiaClass,
                                         @selector(willMoveToSuperview:));
  Method layout = class_getInstanceMethod(skiaClass, @selector(layoutSubviews));
  Class superClass = class_getSuperclass(skiaClass);
  Method superLayout = class_getInstanceMethod(superClass,
                                                @selector(layoutSubviews));
  Ivar implIvar = class_getInstanceVariable(skiaClass, "_impl");
  if (move == nullptr || layout == nullptr || superLayout == nullptr ||
      implIvar == nullptr || !image_is_demoapp(class_getImageName(skiaClass))) {
    write_line(@"frostline-skia-raster: ERROR class seam validation failed");
    return;
  }
  Dl_info moveImage = {};
  IMP originalMove = method_getImplementation(move);
  if (dladdr(reinterpret_cast<const void *>(originalMove), &moveImage) == 0 ||
      !image_is_demoapp(moveImage.dli_fname)) {
    write_line(@"frostline-skia-raster: ERROR lifecycle image validation failed");
    return;
  }

  gImplOffset = ivar_getOffset(implIvar);
  gOriginalWillMove = reinterpret_cast<ViewMoveImplementation>(originalMove);
  gSuperLayout = reinterpret_cast<VoidViewImplementation>(
      method_getImplementation(superLayout));

  Class animationClass = objc_getClass("REANodesManager");
  Method animationStart = animationClass == Nil ? nullptr
      : class_getInstanceMethod(animationClass,
                                sel_registerName("startUpdatingOnAnimationFrame"));
  gAnimationCallbacksIvar = animationClass == Nil ? nullptr
      : class_getInstanceVariable(animationClass, "_onAnimationCallbacks");
  const char *clockFallback = getenv("FROSTLINE_SKIA_CLOCK_FALLBACK");
  bool wantClock = clockFallback != nullptr && strcmp(clockFallback, "1") == 0;
  if (!wantClock) {
    write_line(@"frostline-skia-raster: CLOCK fallback not installed (native CADisplayLink)");
  } else if (animationStart != nullptr && gAnimationCallbacksIvar != nullptr) {
    gOriginalAnimationStart = reinterpret_cast<VoidViewImplementation>(
        method_getImplementation(animationStart));
    method_setImplementation(animationStart,
                             reinterpret_cast<IMP>(animation_start));
  } else {
    write_line(@"frostline-skia-raster: ERROR Reanimated clock seam missing");
  }
  method_setImplementation(move, reinterpret_cast<IMP>(raster_will_move));
  method_setImplementation(layout, reinterpret_cast<IMP>(raster_layout));
  {
    SEL dm = @selector(didMoveToWindow);
    Method m = class_getInstanceMethod(skiaClass, dm);
    IMP orig = m ? method_getImplementation(m) : nullptr;
    const char *types = m ? method_getTypeEncoding(m) : "v@:";
    if (class_addMethod(skiaClass, dm, reinterpret_cast<IMP>(raster_did_move_to_window), types))
      gOriginalDidMoveToWindow = reinterpret_cast<VoidViewImplementation>(orig);   // inherited IMP
    else
      gOriginalDidMoveToWindow = reinterpret_cast<VoidViewImplementation>(
          method_setImplementation(m, reinterpret_cast<IMP>(raster_did_move_to_window)));
  }
  gInstalled.store(true);
  write_line([NSString stringWithFormat:
      @"frostline-skia-raster: INSTALLED seam=RNSkView._canvasProvider "
       "implOffset=%td raster=%p getCanvas=%p peekPixels=%p "
       "presentation=CALayer.contents",
      gImplOffset, gRaster, gGetCanvas, gPeekPixels]);
}

__attribute__((constructor))
static void frostline_skia_raster_init(void) {
  dispatch_async(dispatch_get_main_queue(), ^{
    install_or_retry(30);
  });
}
