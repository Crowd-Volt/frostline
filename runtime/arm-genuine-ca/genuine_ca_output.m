#import "genuine_ca_output.h"
#include "genuine_ca_startup.h"
#include "../arm-display/screen_geometry.h"   /* lab 3 v126: fl_screen_app_scale */
#import "ca_fixture_api.h"
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <mach/mach_time.h>   /* lab 3 v181: the frame-step input gate reads device time */
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <math.h>
#include <poll.h>         /* lab 3 v134: AX hit server */
#include <pthread.h>
#include <sys/socket.h>
#include <sys/un.h>
#if defined(__aarch64__)
#include <arm_neon.h>
#endif
/* L4-0027: BGRA -> RGBA in 64-byte NEON blocks (this unit is built -O0, where the byte loop cost ~3 ms per 402x874
 * frame); the bytes are identical to the scalar loop, which still handles the tail */
static void cvSwizzleBGRA(unsigned char *q,const unsigned char *p,NSUInteger n) {
    NSUInteger i=0;
#if defined(__aarch64__)
    for(;i+64<=n;i+=64){uint8x16x4_t v=vld4q_u8(p+i);uint8x16_t t=v.val[0];v.val[0]=v.val[2];v.val[2]=t;vst4q_u8(q+i,v);}
#endif
    for(;i+4<=n;i+=4){q[i]=p[i+2];q[i+1]=p[i+1];q[i+2]=p[i];q[i+3]=p[i+3];}
}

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
@property(nonatomic) BOOL inheritsTiming;
@property(nonatomic) BOOL inheritsSecurity;
@property(nonatomic) BOOL resizesHostedContext;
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
#include "dh_image.h"   /* lab 2 t176: pinned offsets and islands with a cached QuartzCore */
#include "cached_images.h"   /* a QuartzCore that an iOS build has only in its library cache */
/* QuartzCore is the pinned one: IMAGE by the UUID of the mapped image, or the file at PATH by its bytes */
static BOOL quartzCorePinned(const struct fl_cached_image *image,NSString *path) {
    return image ? fl_cached_is(image,QCPin.UTF8String) : [sha([NSData dataWithContentsOfFile:path]) isEqual:QCPin];
}
#include "sw_fill18.h"
#include "sw_sdf_memo.h"     /* lab 4 L4-0071 */
#include "sw_raster_pool.h"   /* lab 4 L4-0071 */
#include "sw_hidden_skip.h"   /* lab 2 C93 */
#include "display_scale.h"
#include <fcntl.h>
#include <stdio.h>

/* lab 2 C119: the scene's current interface orientation (1 Portrait, 2 PortraitUpsideDown, 3 LandscapeRight, 4 LandscapeLeft) for the
 * host tools: /frames/scene-orientation, rewritten (temp + rename) when a scene tree is bound with another orientation (launch, C98
 * runtime rotation). frostline turns screenshots, ui-tree frames and touch coordinates into that orientation. Display unchanged. */
static void CVGCAPublishOrientation(long long o) {
    static long long last=-1;
    if(o==last)return;
    int fd=open("/frames/scene-orientation.tmp",O_WRONLY|O_CREAT|O_TRUNC,0644);
    if(fd<0)return;
    char b[16]; int n=snprintf(b,sizeof b,"%lld\n",o);
    ssize_t w=write(fd,b,(size_t)n); close(fd);
    if(w==n && rename("/frames/scene-orientation.tmp","/frames/scene-orientation")==0)last=o;
}
#include "sw_secure_display.h"   /* lab 2 C94 */
#include "fold_motion.h"
#include "sw_ignore_alpha.h"   /* lab 2 t146 */
#include "sw_surface_clear.h"  /* np1 r4: recycled SW surfaces start clear */
#include "sw_backdrop_luma.h"  /* glass 12-16: SWContext measures backdrop luma (uses sw_surface_clear.h's vtable anchor) */
#include "sw_minify.h"         /* sharp-1x: area filter for minified samples */
#include "sw_cut_shadow.h"     /* SW draws shadows that are cut out under their layer (sw_vibrant.h installs it) */
#include "sw_vibrant.h"        /* glass-2 12-16: SW draws backdrop-aware vibrancy (uses sw_minify.h's case table) */
#include "sw_opacity_pair.h"   /* SW draws a layer that fades as one of a pair (uses sw_minify.h's case table, the pins of the two above) */
/* The picture that leaves this process: the lit screen of a phone with two (at the framebuffer's origin), else the framebuffer. */
static uint32_t cvLitW(uint32_t w){return fl_screens(NULL)?(uint32_t)FL_SCREEN_PT_W:w;}
static uint32_t cvLitH(uint32_t h){return fl_screens(NULL)?(uint32_t)FL_SCREEN_PT_H:h;}
/* L4-0071: BGRA->RGBA in 64-byte-aligned chunks on the raster pool (inline when it is off) */
typedef struct { unsigned char *q; const unsigned char *p; NSUInteger n, chunk; } cvsw_swz_job;
static void cvsw_swz_chunk(void *c,size_t i){cvsw_swz_job *j=c;NSUInteger o=i*j->chunk,l=o+j->chunk>j->n?j->n-o:j->chunk;cvSwizzleBGRA(j->q+o,j->p+o,l);}
static void cvsw_swizzle(unsigned char *q,const unsigned char *p,NSUInteger n){
    cvsw_swz_job j={q,p,n,256*1024};size_t k=(n+j.chunk-1)/j.chunk;
    if(n<512*1024 || !cvsw_run(k,cvsw_swz_chunk,&j))cvSwizzleBGRA(q,p,n);
}
/* lab 4 L4-0081 (s15) damage history. QuartzCore's CA::Render::Update takes the seed of the update that last rendered the
 * consumer's target (CARenderer keeps one per destination buffer, -[CARenderer render] at 0x2a7548); the snapshot path
 * (render_display_layer_to_target) passes 0, so it has no history and forces a full union. DisplayHost builds, per
 * rendered frame and before the render, a damage-only update with our retained seed over the host context (hosted contexts
 * allowed): its bounds are what the frame renders, over the presented pixels. Pinned 23F77 exports; any mismatch leaves it
 * off (full renders). */
typedef struct { double x,y,w,h; } cvdmg_rect;
static struct {
    void *(*begin2)(void *,unsigned long,double,const void *,uint32_t,uint32_t,const cvdmg_rect *,uint32_t);
    void (*addContext)(void *,void *); cvdmg_rect (*bounds)(void *); uint32_t (*seed)(void *); void (*finish)(void *);
    void (*shapeBounds)(const void *,int32_t *);   /* CA::Shape::get_bounds(CA::Bounds&) const, +0x21835c */
    double (*nextTime)(void *);   /* CARenderUpdateGetNextTime: finite while a server-side animation is running */
    uint64_t animFull; int lastAnim,animTail;
    void (*allowHosted)(void *,bool); void (*lock)(void *),(*unlock)(void *);
    double (*mediaTime)(void);
    int mode; uint32_t prev; uint64_t frames;   /* mode 1: installed; 0: refused (full renders) */
    /* the snapshot update's forced full union (+0x239a5c) becomes our damage box */
    void (*unite)(void *,const void *); void (*invalidate)(void *,const int32_t *);
    _Atomic int force,hooked; int32_t box[4]; int pad,flip,fallback,prevMode; uint64_t skipped,clipped,full;
    /* L4-0085: QuartzCore keeps a per-context dirty shape (Context+0x258 shape / +0x260 bounds; moved layers' old rects from
     * Updater::update_handle, detached layers, image-queue/provider and LayerHost invalidations). Update::add_context unions it
     * into the update and clears it (+0xea5e0..+0xea660), so the FIRST update to add the context after a change owns that
     * damage. The snapshot render is an update too: what it consumes never reaches the next damage query.
     * The island therefore reads each snapshot update's own pre-union shape (pre) before replacing the full union; a clipped
     * render keeps the union of that shape and our box (keep). Damage consumed by a query whose result is not rendered
     * (a held no-op box) is carried into the next frame (carry). */
    int32_t keepReq[4],keep[4],carry[4],tw,th; int preValid,preAnim; uint64_t preWidened,carried,snapAnim;
    /* density-budget: damage of unobserved ticks (prepared, not rasterized) kept for the next drawn frame (undrawn), with the
     * snapshot update's own consumed shape of each (prePB, read in cvdmg_union); undrawnOff = FROSTLINE_DAMAGE_UNDRAWN=refresh */
    int32_t undrawn[4],prePB[4]; int undrawnOff; uint64_t undrawnTicks,undrawnRefresh,undrawnClipped;
    /* L4-0085 no-op box memo (replaces L4-0071's global hold in damage mode): a damage box whose clipped render reproduced the
     * presented pixels MEMO_STREAK times in a row is not rendered again for MEMO_PERIODS frame periods; its damage is carried,
     * any other damage renders at once, and a due carry makes the pacing clock render it */
    uint64_t memoRenderNS,memoSkips;
    /* L4-0089: the memo keeps CVDMG_MEMO boxes, each with its own streak (MEASURED, an RN app home at rest: about 31 renders/s,
     * 19/s reproducing the presented pixels, interleaved with a visible 12 fps animation in another box, so the single-box
     * streak never reached 4: 9-13 holds in 15 s). memoRenderNS above is the entry last held or rendered (the pacing clock). */
#define CVDMG_MEMO 4
    int32_t memoBoxes[CVDMG_MEMO][4]; unsigned memoCounts[CVDMG_MEMO]; uint64_t memoNS[CVDMG_MEMO];
    /* L4-0085 glass (the DisplayHost glass path, arm-display/glass L4-0086): recent glass/blur element rects and the easing flag */
    int (*glassRects)(int32_t *,int); int glassAnim; uint64_t glassGrown;
    /* L4-0094: this frame's glass sample areas, for the island (the update's own damage can widen the clip into one) */
    int32_t glassR[64*5]; int glassN; uint64_t glassGrownPre;
    /* L4-0089: each render's region is announced to the glass path, which drops elements a render covered without drawing */
    void (*glassBegin)(const int32_t *,int32_t,int32_t);
    /* L4-0089 animation shape (FROSTLINE_DAMAGE_ANIM=shape): see cvdmg_post */
    /* L4-0089 settle refresh (diagnostic, default off; see the frame code) */
    int settleMs,settleFull,clippedSinceFull; uint64_t lastChangeNS,settles;
    int boxTop,animShape,postWanted,postValid; int32_t post[4];
    uint64_t animClipped,postGrown; void (*dtor)(void *);
    /* The function these islands sit in also draws what an app asks for: snapshotView's copies, captures. ask = the target of our
     * own render while it is in flight, own = the update that render prepared, others = updates of somebody else (cvdmg_own) */
    _Atomic uint64_t ask; void *_Atomic own; _Atomic unsigned others,othersNew;
    int strip;   /* this picture keeps the rows of its request alone, not what its update changed besides (cvbl_strip) */
} cvdmg;
static void cvdmg_rect_union(int32_t a[4],const int32_t b[4]) {   /* a |= b (x,y,w,h; empty = w or h <= 0) */
    if(b[2]<=0 || b[3]<=0)return;
    if(a[2]<=0 || a[3]<=0){memcpy(a,b,16);return;}
    int64_t x0=a[0]<b[0]?a[0]:b[0],y0=a[1]<b[1]?a[1]:b[1],x1=(int64_t)a[0]+a[2]>(int64_t)b[0]+b[2]?(int64_t)a[0]+a[2]:(int64_t)b[0]+b[2],
            y1=(int64_t)a[1]+a[3]>(int64_t)b[1]+b[3]?(int64_t)a[1]+a[3]:(int64_t)b[1]+b[3];
    a[0]=(int32_t)x0;a[1]=(int32_t)y0;a[2]=(int32_t)(x1-x0);a[3]=(int32_t)(y1-y0);
}
static void cvdmg_rect_clamp(int32_t r[4],int32_t margin,int32_t w,int32_t h) {   /* grow by margin, clamp to the target */
    if(r[2]<=0 || r[3]<=0){r[0]=r[1]=r[2]=r[3]=0;return;}
    int64_t x0=(int64_t)r[0]-margin,y0=(int64_t)r[1]-margin,x1=(int64_t)r[0]+r[2]+margin,y1=(int64_t)r[1]+r[3]+margin;
    x0=x0<0?0:x0;y0=y0<0?0:y0;x1=x1>w?w:x1;y1=y1>h?h:y1;
    if(x1<=x0 || y1<=y0){r[0]=r[1]=r[2]=r[3]=0;return;}
    r[0]=(int32_t)x0;r[1]=(int32_t)y0;r[2]=(int32_t)(x1-x0);r[3]=(int32_t)(y1-y0);
}
static int cvdmg_contains(const int32_t o[4],const int32_t i[4]);
/* cvdmg-own-begin (compiled by canon/stack/runner/tests/test_view_copies.py) */
/* Is this update our render? Ours is in flight and has our target's size. Every other one keeps QuartzCore's own area: with our clip box a
 * copy of a view was filled for the 402 px of our 1x target and the rows our last frame had needed, the rest stayed empty (MEASURED: a
 * 600x390 px copy came out 402x114 after a change in rows 90 to 110, whole after a full render). */
static int cvdmg_own(void *upd,const void *fullShape) {
    uint64_t ask=atomic_load(&cvdmg.ask);int32_t b[4]={0};
    if(fullShape)cvdmg.shapeBounds(fullShape,b);
    if(ask && b[2]==(int32_t)(ask>>32) && b[3]==(int32_t)(uint32_t)ask){atomic_store(&cvdmg.own,upd);return 1;}
    atomic_store(&cvdmg.own,NULL);   /* updates live on the server's stack: the next one can have the address of our last */
    unsigned n=atomic_fetch_add(&cvdmg.others,1);atomic_store(&cvdmg.othersNew,1);
    if(n<8)fprintf(stderr,"frostline-damage-other n=%u target=%d,%d,%d,%d asked=%ux%u\n",n+1,b[0],b[1],b[2],b[3],(unsigned)(ask>>32),(unsigned)ask);
    return 0;
}
/* cvdmg-own-end */
static void cvdmg_union(void *slot,const void *fullShape) {
    if(!cvdmg_own((char *)slot-0x10,fullShape)){cvdmg.unite(slot,fullShape);return;}
    /* L4-0085: the snapshot update's own damage, before the forced full union (top-down display pixels, like the query) */
    int32_t pb[4]={0};const void *sh=*(const void *const *)slot;if(sh)cvdmg.shapeBounds(sh,pb);
    cvdmg_rect_clamp(pb,0,cvdmg.tw,cvdmg.th);cvdmg.preValid=1;
    /* a server-side animation this update runs (e.g. one a commit added after our query) changes pixels outside every shape:
     * the whole frame is this render's damage, and the frames after it are whole-frame too (the query's animation tail) */
    double nt=cvdmg.nextTime((char *)slot-0x10);cvdmg.preAnim=nt==nt && nt<1e300;
    memcpy(cvdmg.prePB,pb,16);   /* density-budget: an unobserved tick keeps it (undrawn) */
    if(cvdmg.preAnim)cvdmg.animTail=2;
    if(atomic_load(&cvdmg.force)){cvdmg.unite(slot,fullShape);return;}
    if(cvdmg.preAnim && cvdmg.animShape){cvdmg.snapAnim++;cvdmg.animClipped++;cvdmg.postWanted=1;}   /* kept: CA's final shape */
    else if(cvdmg.preAnim){cvdmg.snapAnim++;int32_t f[4]={0,0,cvdmg.tw,cvdmg.th};memcpy(cvdmg.keep,f,16);memcpy(cvdmg.box,f,16);
        cvdmg.unite(slot,fullShape);return;}
    /* clipped: keep = requested box | the update's own damage; render keep plus the 2 px edge margin */
    int32_t k[4];memcpy(k,cvdmg.keepReq,16);
    if(pb[2]>0 && !(k[2]>0 && pb[0]>=k[0] && pb[1]>=k[1] && pb[0]+pb[2]<=k[0]+k[2] && pb[1]+pb[3]<=k[1]+k[3]))cvdmg.preWidened++;
    if(!cvdmg.strip || cvdmg.preAnim)cvdmg_rect_union(k,pb);
    /* L4-0094: the update's own damage (pb: e.g. an animated layer QuartzCore prepares, the blinking caret) can widen the clip
     * into a glass element's sample area that the request did not touch. A clip that cuts a sample area shades the glass from
     * a truncated region (MEASURED, probe searchable with the animation clock: the search field's glass 1-2 levels off on 373
     * pixels whenever the caret's rows ended inside it). Grow to every sample area the widened clip touches, as the frame code
     * does for the request. */
    if(k[2]>0 && k[3]>0)for(int pass=0;pass<8;pass++){int grew=0;
        for(int i=0;i<cvdmg.glassN;i++){const int32_t *g=cvdmg.glassR+i*5;
            if(g[0]<k[0]+k[2] && g[0]+g[2]>k[0] && g[1]<k[1]+k[3] && g[1]+g[3]>k[1] && !cvdmg_contains(k,g)){cvdmg_rect_union(k,g);grew=1;cvdmg.glassGrownPre++;}}
        if(!grew)break;}
    /* the software rasterizer's gradient dither runs along each span from its first pixel (MEASURED: a clipped Bluesky gradient
     * differed from the full render by 1 level at scattered pixels): keep whole rows so every span starts where a full render's does */
    if(k[2]>0 && k[3]>0){k[0]=0;k[2]=cvdmg.tw;}
    /* L4-0089: and rows from the top of the target. CA::OGL::SW::draw_polygon scan-converts a primitive in 4-row groups from
     * its first visible row (row0 + 4i, see sw_raster_pool.h), and a resampled primitive (scaled image, gradient) steps its
     * texture coordinates within a group, so a clip that starts inside it shifts the group phase: up to 3 levels in the
     * rows below (MEASURED: probe tab bar and toolbar, clip rows 757..874, +-1 over the glass, whose blur spreads it;
     * aligning the clip top to 4 or 16 screen rows did not help, a top of 0 removed it: verifier noise 16/21 -> 0/0). With
     * the clip starting at row 0 every primitive starts at the row it starts at in a full render. Cost: damage near the
     * bottom renders the rows above it too. FROSTLINE_DAMAGE_TOP=box keeps the damage top (diagnostic, inexact). */
    if(k[2]>0 && k[3]>0 && !cvdmg.boxTop){k[3]+=k[1];k[1]=0;}
    memcpy(cvdmg.keep,k,16);
    int32_t rb[4];memcpy(rb,k,16);cvdmg_rect_clamp(rb,2,cvdmg.tw,cvdmg.th);memcpy(cvdmg.box,rb,16);
    if(cvdmg.box[2]>0 && cvdmg.box[3]>0)cvdmg.invalidate((char *)slot-0x10,cvdmg.box);
}
/* L4-0089 post-render: render_display_layer_to_target destroys its update at +0x239c08 (bl Update::~Update +0xe8e00, x0 =
 * the update on its stack) after the render. In animation-shape mode (default; FROSTLINE_DAMAGE_ANIM=full restores the
 * whole-frame rule) a clipped snapshot that runs an animation keeps QuartzCore's final shape of that update (Update+0x10 after
 * the render: the requested box plus whatever the update's own preparation added for animated layers) instead of forcing the
 * whole frame, and the damage query no longer turns a running animation into whole-frame damage. MEASURED (the former
 * full-render verifier, time locked): an RN app home 1,932 and detail page 1,877 clipped frames, 0 mismatches, 221 and 29 of them with a running
 * animation; the final shape widened the kept rows 15 times in each. */
/* lab 4 L4-0094 animation clock. The pacing clock rendered on commits, on two settle ticks after a changed frame and on a 1 s
 * fallback, so a server-side animation that runs without commits (the blinking text caret, UIActivityIndicatorView,
 * implicit fades whose commit has passed) was sampled at whatever phase those ticks hit: 1 Hz with damage on (MEASURED turn
 * 18: caret visible in 1 of 16 shots). QuartzCore computes, while preparing each update, the media time at which its
 * animations next change what renders (CARenderUpdateGetNextTime +0xeff58: +inf when nothing is animating, the render time
 * for a continuous animation, the next key time for a held or discrete segment). The post-render island reads it from the
 * snapshot update (before Update::~Update), and the pacing clock renders at the first tick at or after it, exactly as a
 * display link would. Damage history then gets a one-row request, and the snapshot update's own preparation adds the animated
 * layers' damage (L4-0089's animation shape). No app identity, no per-layer knowledge. FROSTLINE_ANIM_CLOCK=off restores
 * the old clock (A/B). */
static struct { int on,settle,due,miss; double next,media; uint64_t hits,lastHits,wakes,forced,lines,dropped; double (*nextTime)(void *); double (*mediaTime)(void); } cvclk;
/* Publish changes only; the consumer may use a pending update to defer quiet, never to prove it. */
static void cvPublishAnimationPending(void) {
    static int published=-1;
    int pending=cvclk.on && cvclk.next<1e300;
    if(published==pending)return;
    int fd=open("/frames/animation-pending.tmp",O_WRONLY|O_CREAT|O_TRUNC,0644);
    if(fd<0)return;
    ssize_t wrote=write(fd,pending?"1\n":"0\n",2);
    close(fd);
    if(wrote==2 && rename("/frames/animation-pending.tmp","/frames/animation-pending")==0)published=pending;
}
static void cvdmg_post(void *upd) {
    void *own=upd;   /* not our frame: its next time is not our clock's */
    if(atomic_load(&cvdmg.hooked) && !atomic_compare_exchange_strong(&cvdmg.own,&own,NULL)){cvdmg.dtor(upd);return;}
    if(cvdmg.postWanted){cvdmg.postWanted=0;int32_t b[4]={0};const void *sh=*(const void *const *)((char *)upd+0x10);
        if(sh)cvdmg.shapeBounds(sh,b);cvdmg_rect_clamp(b,0,cvdmg.tw,cvdmg.th);memcpy(cvdmg.post,b,16);cvdmg.postValid=1;}
    if(cvclk.on){double nt=cvclk.nextTime(upd);cvclk.next=nt==nt && nt<1e300?nt:HUGE_VAL;cvclk.media=*(const double *)((const char *)upd+0x50);cvclk.hits++;}
    cvdmg.dtor(upd);
}
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
/* cvdmg-places-begin (compiled by canon/stack/runner/tests/test_damage_places.py) */
/* Where the damage history, the animation clock and the demand mode find QuartzCore's functions, by build (the row's name, found by the
 * LC_UUID of the mapped image). READ, instruction by instruction: the functions do the same on 26.5 and 27.2; on 27.2 only fields inside of
 * them moved, and Server's vtable has four more entries in front of the raster. A build without a row draws every picture whole. */
struct cvdmg_places {const char *runtime;uint32_t begin2,addContext,bounds,seed,finish,allowHosted,lock,unlock,nextTime,
    shapeBounds,unite,invalidate,dtor,unionCall,dtorCall,rasterLoad,rasterCall,rasterSlot;};
static const struct cvdmg_places cvdmg_builds[]={
    {"ios-26.5-23F77",0xef228,0xef854,0xefee4,0xeff40,0xeffa8,0xef7a8,0xa7e98,0xa7ea0,0xeff58,
        0x21835c,0x219084,0xe98c0,0xe8e00,0x239a5c,0x239c08,0x239aa8,0x239ac0,0x1e0},
    {"ios-27.2-24B8117",0x1148d4,0x114d2c,0x1153e0,0x11542c,0x115494,0x114c80,0xc53ec,0xc53f4,0x115444,
        0x252aac,0x2537e0,0x10d0c8,0x10c378,0x27327c,0x273434,0x2732d4,0x2732ec,0x200},
    {"ios-27.2-duo-24B91016s",0x1148d4,0x114d2c,0x1153e0,0x11542c,0x115494,0x114c80,0xc53ec,0xc53f4,0x115444,
        0x252aac,0x2537e0,0x10d0c8,0x10c378,0x27327c,0x273434,0x2732d4,0x2732ec,0x200},
};
static const struct cvdmg_places *cvdmg_find(const char *runtime) {
    for(unsigned i=0;runtime && i<sizeof(cvdmg_builds)/sizeof(cvdmg_builds[0]);i++)if(!strcmp(cvdmg_builds[i].runtime,runtime))return &cvdmg_builds[i];
    return NULL;
}
/* the words that must stand at the places before anything is written: bl to, and ldr x9,[x9,#slot] */
static uint32_t cvdmg_bl(uint32_t site,uint32_t to) {return 0x94000000u|((uint32_t)((int32_t)(to-site)/4)&0x3ffffffu);}
static uint32_t cvdmg_ldr(uint32_t slot) {return 0xf9400129u|slot/8<<10;}
/* cvdmg-places-end */
static const struct cvdmg_places *cvdmg_at;   /* this build's row, set by cvdmg_install */
DH_CACHE_TEXT("damage.union-call", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x239a5c, 0x239a5c, 4);
DH_CACHE_TEXT("damage.update-dtor-call", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x239c08, 0x239c08, 4);
DH_CACHE_TEXT("damage.shape-get-bounds", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x21835c, 0x21835c, 12);
DH_CACHE_TEXT("damage.invalidate", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0xe98c0+0x38, 0xe98f8, 12);
DH_CACHE_ISLAND("damage.post-render", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x239c08, 16, 0x239c08);   /* cvdmg_island */
DH_CACHE_ISLAND("damage.union", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x239a5c, 16, 0x239a5c);   /* cvdmg_hook */
/* active-density r7: render on demand, the default. QuartzCore prepares and destroys
 * every update on the normal pacing path; only the software raster is skipped while nothing consumes pixels. The host asks
 * for pixels through the demand page, FRAMES/display.demand (4 KiB, created by the runner before this process starts, written
 * by host readers under flock, read here with pread on a descriptor opened O_NONBLOCK|O_NOFOLLOW and checked regular: the
 * directory is guest-writable, so the file is never mapped (a truncate would raise SIGBUS in the compositor) and a FIFO in
 * its place is refused, never waited on. The path is re-checked every FLDEMAND_RECHECK_NS (and by every pending check, which a
 * host poke wakes): a page unlinked, replaced or truncated by a guest is dropped and the host recreates it, and while none is
 * readable every tick renders and a pending check says "render", never "sleep until the rest beat"):
 *   u32 magic 'FLDM', u32 version 1, u64 want (one-shot requests: a reader adds 1), u64 beat (lease holders add 1 at least
 *   every 500 ms), u64 check (fldemand_check of the words before it: a torn or foreign record is ignored).
 * Render while want differs from the last one served, or while the beat moved within FLDEMAND_LEASE_NS of this process's
 * clock (a beat of 0 is a lease released: the clock is cleared, nothing is drawn for it). Without the page (an older runner) every tick renders, as before. State is private to the serial compositor lane;
 * the commit probe only peeks (fldemand_pending). Requests are answered in both modes: a launch that draws every tick
 * (animation clock off, non-damage pacing, a refused pin) reads the page too and marks each request served once the frame
 * that follows it is in the framebuffer, so a host reader always asks and believes only that answer (FRAMES is guest-writable:
 * no flag there may switch a request off). Pure C, no ObjC: the canon test compiles exactly this region. */
/* fldemand-page-begin */
#define FLDEMAND_MAGIC 0x4d444c46u   /* 'FLDM' */
#define FLDEMAND_LEASE_NS 2000000000ull
#define FLDEMAND_RECHECK_NS 250000000ull
struct fldemandpage {uint32_t magic,version;uint64_t want,beat,check;};
struct fldemandstate {uint64_t want,beat,beatNS,served,seen;int have;};
static uint64_t fldemand_check(uint64_t w0,uint64_t want,uint64_t beat) {
    uint64_t h=0xcbf29ce484222325ull,w[3]={w0,want,beat};
    for(int i=0;i<3;i++){h^=w[i];h*=0x9e3779b97f4a7c15ull;h^=h>>29;}
    return h;
}
/* the page's first 32 bytes through pread: *buf and buf, or NULL (no descriptor, a short read after a truncate, an error) */
static const struct fldemandpage *fldemand_load(int fd,struct fldemandpage *buf) {
    if(fd<0)return NULL;
    return pread(fd,buf,sizeof *buf,0)==(ssize_t)sizeof *buf ? buf : NULL;
}
/* the page's descriptor and what it was opened as: re-checked against the path at most once a second. A page that a guest
 * unlinked, replaced, truncated below one record, or swapped for a FIFO, a directory or a link is dropped (-1: every tick renders;
 * the host recreates the page) and never waited on or mapped. Returns the descriptor or -1. */
struct fldemandsrc {int fd; dev_t dev; ino_t ino; uint64_t nextCheckNS;};
static int fldemand_open(struct fldemandsrc *src,const char *path,uint64_t now) {
    if(now<src->nextCheckNS)return src->fd;
    src->nextCheckNS=now+FLDEMAND_RECHECK_NS;
    struct stat ls;int have=!lstat(path,&ls) && S_ISREG(ls.st_mode) && ls.st_size>=(off_t)sizeof(struct fldemandpage);
    if(src->fd>=0 && !(have && ls.st_dev==src->dev && ls.st_ino==src->ino)){
        close(src->fd);src->fd=-1;fprintf(stderr,"frostline-render-demand page dropped have=%d\n",have);}
    if(src->fd<0 && have){
        int fd=open(path,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK|O_NOCTTY);if(fd<0)return -1;
        struct stat st;if(fstat(fd,&st) || !S_ISREG(st.st_mode) || st.st_size<(off_t)sizeof(struct fldemandpage)){close(fd);return -1;}
        src->fd=fd;src->dev=st.st_dev;src->ino=st.st_ino;fprintf(stderr,"frostline-render-demand page opened\n");}
    return src->fd;
}
/* 1 and *out = one coherent record of the page, else 0 */
static int fldemand_snapshot(const struct fldemandpage *pg,struct fldemandpage *out) {
    uint64_t w[4];const uint64_t *p=(const uint64_t *)pg;
    for(int i=0;i<4;i++)w[i]=__atomic_load_n(p+i,__ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if((uint32_t)w[0]!=FLDEMAND_MAGIC || (uint32_t)(w[0]>>32)!=1 || w[3]!=fldemand_check(w[0],w[1],w[2]))return 0;
    out->magic=(uint32_t)w[0];out->version=1;out->want=w[1];out->beat=w[2];out->check=w[3];return 1;
}
/* the compositor lane, once per render: 1 = pixels wanted (render), 0 = nobody consumes pixels (skip the raster).
 * st->seen = the request this render serves (fldemand_served after the frame is in the framebuffer). */
static int fldemand_decide(struct fldemandstate *st,const struct fldemandpage *pg,uint64_t now) {
    struct fldemandpage s;
    if(!pg)return 1;
    if(fldemand_snapshot(pg,&s)){
        if(!st->have || s.beat!=st->beat){st->beat=s.beat;st->beatNS=s.beat?now:0;}   /* beat 0: the last holder let go, stop now */
        st->want=s.want;st->have=1;
    }
    if(!st->have)return 1;   /* nothing coherent read yet: render (never answer a reader with old pixels) */
    st->seen=st->want;
    if(st->want!=st->served)return 1;
    return st->beatNS && now-st->beatNS<FLDEMAND_LEASE_NS;
}
static void fldemand_served(struct fldemandstate *st) {st->served=st->seen;}
/* any thread: 1 when a render is owed (a request not yet served, or a beat this lane has not seen) */
static int fldemand_pending(const struct fldemandstate *st,const struct fldemandpage *pg) {
    struct fldemandpage s;
    if(!pg || !fldemand_snapshot(pg,&s))return 0;
    return s.want!=__atomic_load_n(&st->served,__ATOMIC_RELAXED) || s.beat!=__atomic_load_n(&st->beat,__ATOMIC_RELAXED);
}
/* the compositor lane, once per render: 1 = skip the raster. Always reads the request (st->seen), installed or not, so a
 * launch that draws every tick can still answer it */
static int fldemand_skip(int installed,struct fldemandstate *st,const struct fldemandpage *pg,uint64_t now) {
    int wanted=fldemand_decide(st,pg,now);
    return installed && !wanted;
}
/* any thread, after a poke or a commit: 1 when a render is owed. The page is looked for again first (a replaced or unlinked
 * page is a new descriptor or none), and nothing readable is a render: never sleep until the rest beat on a dropped page */
static int fldemand_owed(const struct fldemandstate *st,struct fldemandsrc *src,const char *path,uint64_t now) {
    struct fldemandpage buf;
    const struct fldemandpage *pg=fldemand_load(fldemand_open(src,path,now),&buf);
    return pg ? fldemand_pending(st,pg) : 1;
}
/* pacingWantsFrame's question in both modes. Demand mode: fldemand_owed (nothing readable is a render). A launch that draws every
 * tick (a refused pin, the animation clock off) answers requests too, so a request must wake it, but with no readable page there is
 * nothing to wake for (an older runner: never spin). */
static int fldemand_owed_mode(int installed,const struct fldemandstate *st,struct fldemandsrc *src,const char *path,uint64_t now) {
    if(installed)return fldemand_owed(st,src,path,now);
    struct fldemandpage buf;
    const struct fldemandpage *pg=fldemand_load(fldemand_open(src,path,now),&buf);
    return pg ? fldemand_pending(st,pg) : 0;
}
/* fldemand-page-end */
static uint64_t nowNS(void);
static struct {
    int installed, suppressed, armed, skipped, refresh;
    struct fldemandsrc src; struct fldemandpage buf; struct fldemandstate st;
} cvDemand={.src={.fd=-1}};
static int cvDemandPage(uint64_t now) {return fldemand_open(&cvDemand.src,"/frames/display.demand",now);}
/* the compositor lane: 1 = skip this tick's raster */
static int cvDemandSuppressed(void) {
    uint64_t now=nowNS();
    return fldemand_skip(cvDemand.installed,&cvDemand.st,fldemand_load(cvDemandPage(now),&cvDemand.buf),now);
}
static int cvDemandPending(void) {
    return fldemand_owed_mode(cvDemand.installed,&cvDemand.st,&cvDemand.src,"/frames/display.demand",nowNS());
}
/* cvunseen-begin (compiled by canon/stack/runner/tests/test_unseen_motion.py) */
/* A page that moves for good and that nobody looks at. Each tick asked QuartzCore for a whole update, with every layer of the page prepared and none
 * drawn (MEASURED: an app whose hidden page beats on, 60 ticks a second, 2.5 to 4.5 ms each). Two things need that update: the places the app wants to
 * hear of (cvbl_look_at), and an animation QuartzCore runs itself. The damage query answers the rest for about 0.5 ms: what changed, for
 * the record that every wait of the host reads, and whether an animation runs. So while nothing else asks for a picture, a tick only queries, and the
 * update is prepared once in CV_UNSEEN_PREPARE_NS. The app is not told and does not wait: its clock, its commits and their answers do not hang on this
 * one. What a skipped tick changed is kept (BOX here, cvdmg.undrawn for the next drawn picture). */
#define CV_UNSEEN_PREPARE_NS 250000000ull
struct cvunseen {uint64_t preparedNS;int owed;int32_t box[4];uint64_t skips;};
/* 1: query only. ALONE: nobody looks and nothing but a commit asks for this tick */
static int cvunseen_skip(const struct cvunseen *s,uint64_t now,int alone,int damage) {
    return alone && damage && s->preparedNS && now-s->preparedNS<CV_UNSEEN_PREPARE_NS;
}
static void cvunseen_skipped(struct cvunseen *s) {s->owed=1;s->skips++;}
/* a page that stopped: its last change is prepared too, no later than the others */
static int cvunseen_due(const struct cvunseen *s,uint64_t now) {return s->owed && now-s->preparedNS>=CV_UNSEEN_PREPARE_NS;}
static void cvunseen_prepared(struct cvunseen *s,uint64_t now) {s->preparedNS=now;s->owed=0;}
/* cvunseen-end */
static struct cvunseen cvUnseen;
static int cvDemandOwed(void) {return cvDemand.st.seen!=cvDemand.st.served;}   /* a request this render answers */

static int cvDemandRaster(void *server, void *update, void *surface, void *arg,
                          uint32_t flags, uint32_t options) {
    if(atomic_load(&cvdmg.own)==update)cvbl_listening(update);   /* who still asks for a brightness: before this picture answers */
    if(cvDemand.armed && (!atomic_load(&cvdmg.hooked) || atomic_load(&cvdmg.own)==update)) {   /* only our own frame may go undrawn */
        cvDemand.skipped=1;cvbl_look_at(update);   /* the places the app wants to hear of: does a change behind one go undrawn */
        cvbl_look_at_bar(update);
        return 1;  /* let QuartzCore finish and destroy its prepared update */
    }
    if(atomic_load(&cvdmg.own)==update)cvbl_look_at_bar(update);
    typedef int (*Raster)(void *,void *,void *,void *,uint32_t,uint32_t);
    Raster *vtable=*(Raster **)server;
    return vtable[cvdmg_at->rasterSlot/sizeof(Raster)](server,update,surface,arg,flags,options);
}

DH_CACHE_TEXT("demand.raster-slot", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x239aa8, 0x239aa8, 4);
DH_CACHE_TEXT("demand.raster-call", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x239ac0, 0x239ac0, 4);
DH_CACHE_ISLAND("demand.raster", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x239ac0, 16, 0x239ac0);
static int cvdmg_island(const void *base,uint32_t siteOff,uint32_t expected,void *fn) {   /* bl at site -> fn (via an island) */
    uint32_t *site=(void *)((uintptr_t)base+siteOff);
    if(*site!=expected)return EPROTO;
    size_t page=getpagesize();char why[120];
    uint32_t words[4]={0x58000050u,0xd61f0200u,0,0};memcpy(words+2,&fn,8);
    /* lab 2 t176: dh_island = the former mmap placement for an uncached QuartzCore, the cache slack for a cached one */
    void *island=dh_island(base,(uintptr_t)site,(uintptr_t)site,0x3ff0000u+page*4,16,words,16,why,sizeof(why));
    if(!island){fprintf(stderr,"frostline-damage island refused: %s\n",why);return ENOMEM;}
    uintptr_t sp=(uintptr_t)site&~(uintptr_t)(page-1);
    if(mprotect((void *)sp,page,PROT_READ|PROT_WRITE|PROT_EXEC))return errno;
    intptr_t delta=(intptr_t)island-(intptr_t)site;
    __atomic_store_n(site,0x94000000u|((uint32_t)(delta>>2)&0x3ffffffu),__ATOMIC_RELEASE);
    sys_icache_invalidate(site,4);
    return mprotect((void *)sp,page,PROT_READ|PROT_EXEC)?errno:0;
}
/* BackdropLayer::update's load of its state (cvbl_gate, sw_backdrop_luma.h): x0 is the object, x25 the answer, and the function goes on with everything
 * else as it was */
static __attribute__((naked)) void cvBarGate(void) {
    __asm__ volatile(
        "stp x29, x30, [sp, #-16]!\n mov x29, sp\n sub sp, sp, #0x210\n"
        "stp x0, x1, [sp]\n stp x2, x3, [sp, #0x10]\n stp x4, x5, [sp, #0x20]\n stp x6, x7, [sp, #0x30]\n stp x8, x9, [sp, #0x40]\n"
        "stp x10, x11, [sp, #0x50]\n stp x12, x13, [sp, #0x60]\n stp x14, x15, [sp, #0x70]\n stp x16, x17, [sp, #0x80]\n"
        "stp q0, q1, [sp, #0x90]\n stp q2, q3, [sp, #0xb0]\n stp q4, q5, [sp, #0xd0]\n stp q6, q7, [sp, #0xf0]\n"
        "stp q16, q17, [sp, #0x110]\n stp q18, q19, [sp, #0x130]\n stp q20, q21, [sp, #0x150]\n stp q22, q23, [sp, #0x170]\n"
        "stp q24, q25, [sp, #0x190]\n stp q26, q27, [sp, #0x1b0]\n stp q28, q29, [sp, #0x1d0]\n stp q30, q31, [sp, #0x1f0]\n"
        "bl _cvbl_gate\n mov x25, x0\n"
        "ldp q0, q1, [sp, #0x90]\n ldp q2, q3, [sp, #0xb0]\n ldp q4, q5, [sp, #0xd0]\n ldp q6, q7, [sp, #0xf0]\n"
        "ldp q16, q17, [sp, #0x110]\n ldp q18, q19, [sp, #0x130]\n ldp q20, q21, [sp, #0x150]\n ldp q22, q23, [sp, #0x170]\n"
        "ldp q24, q25, [sp, #0x190]\n ldp q26, q27, [sp, #0x1b0]\n ldp q28, q29, [sp, #0x1d0]\n ldp q30, q31, [sp, #0x1f0]\n"
        "ldp x0, x1, [sp]\n ldp x2, x3, [sp, #0x10]\n ldp x4, x5, [sp, #0x20]\n ldp x6, x7, [sp, #0x30]\n ldp x8, x9, [sp, #0x40]\n"
        "ldp x10, x11, [sp, #0x50]\n ldp x12, x13, [sp, #0x60]\n ldp x14, x15, [sp, #0x70]\n ldp x16, x17, [sp, #0x80]\n"
        "mov sp, x29\n ldp x29, x30, [sp], #16\n ret\n");
}
DH_CACHE_TEXT("sw-backdrop-luma.bar-gate", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x12c788, 0x12c788, 4);
DH_CACHE_ISLAND("sw-backdrop-luma.bar-gate", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x12c788, 16, 0x12c788);   /* cvdmg_island */
static void cvBarGateInstall(const void *base) {   /* the squares of the status bar, not in every picture (sw_backdrop_luma.h). Refused: in every one, as before */
    int error=cvbl_waits?cvdmg_island(base,0x12c788,0xf9404419u,(void *)cvBarGate):EPROTO;
    cvbl_sq.on=!error;fprintf(stderr,"frostline-bar-gate install=%d\n",error);
}
static void cvDemandInstall(const void *base) {
    const unsigned char *image=base;
    int error=cvdmg_at && *(const uint32_t *)(image+cvdmg_at->rasterLoad)==cvdmg_ldr(cvdmg_at->rasterSlot) ?
        cvdmg_island(base,cvdmg_at->rasterCall,0xd63f0120u,(void *)cvDemandRaster) : EPROTO;   /* blr x9 */
    cvDemand.installed=!error;   /* a refused hook renders every tick, as before */
    fprintf(stderr,"frostline-render-demand install=%d\n",error);
    if(cvDemand.installed)(void)cvDemandPage(nowNS());   /* the page is open before the first render, not at the second */
}

/* cvcard-begin (compiled by canon/stack/runner/tests/test_card_search.py) */
/* QuartzCore looks for a graphics card for every picture an app asks for: snapshotView, and the copy a navigation bar takes of itself at
 * each push and pop (CAMetalContextCreate calls MTLCreateSystemDefaultDevice). MEASURED (26.5): 3 of the 12 ms the app waits for such a
 * picture, about 9 ms more for the first one after a start. Metal remembers a card, not that there is none; this does, for the life of
 * this DisplayHost. A card is never remembered here: QuartzCore asks each time and gets Metal's own answer. */
static struct { void *(*ask)(void); _Atomic int none; } cvcard;
static void *cvcard_device(void) {
    if(atomic_load(&cvcard.none))return NULL;
    void *card=cvcard.ask();
    if(!card && !atomic_exchange(&cvcard.none,1))fprintf(stderr,"frostline-card none: not looked for again\n");
    return card;
}
/* cvcard-end */
DH_CACHE_TEXT("card.search-call", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x28cc4c, 0x28cc4c, 4);
DH_CACHE_ISLAND("card.search", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", 0x28cc4c, 16, 0x28cc4c);   /* cvdmg_island */
static void cvcard_install(const void *base) {
    *(void **)&cvcard.ask=(void *)((uintptr_t)base+0x2b2e0c);   /* where the pinned call goes: QuartzCore's stub for Metal's function */
    int error=cvdmg_island(base,0x28cc4c,0x94009870u,(void *)cvcard_device);
    if(error)fprintf(stderr,"frostline-card refused: %d (looked for at every picture)\n",error);
}

static int cvdmg_hook(const void *base) {
    uint32_t *site=(void *)((uintptr_t)base+cvdmg_at->unionCall);
    uint32_t expected=cvdmg_bl(cvdmg_at->unionCall,cvdmg_at->unite);
    if(*site!=expected)return EPROTO;
    cvdmg.unite=(void *)((uintptr_t)base+cvdmg_at->unite);cvdmg.invalidate=(void *)((uintptr_t)base+cvdmg_at->invalidate);
    size_t page=getpagesize();char why[120];
    uint32_t words[4]={0x58000050u,0xd61f0200u,0,0};void *fn=(void *)cvdmg_union;   /* ldr x16,#8; br x16; .quad fn */
    memcpy(words+2,&fn,8);
    void *island=dh_island(base,(uintptr_t)site,(uintptr_t)site,0x3ff0000u,16,words,16,why,sizeof(why));   /* lab 2 t176 */
    if(!island){fprintf(stderr,"frostline-damage island refused: %s\n",why);return ENOMEM;}
    atomic_store(&cvdmg.force,1);
    uintptr_t sp=(uintptr_t)site&~(uintptr_t)(page-1);
    if(mprotect((void *)sp,page,PROT_READ|PROT_WRITE|PROT_EXEC))return errno;
    intptr_t delta=(intptr_t)island-(intptr_t)site;
    __atomic_store_n(site,0x94000000u|((uint32_t)(delta>>2)&0x3ffffffu),__ATOMIC_RELEASE);
    sys_icache_invalidate(site,4);
    if(mprotect((void *)sp,page,PROT_READ|PROT_EXEC))return errno;
    atomic_store(&cvdmg.hooked,1);return 0;
}
static int cvclk_install(const void *base,void *image) {   /* L4-0094: after cvdmg_install */
    const char *e=getenv("FROSTLINE_ANIM_CLOCK"),*p=getenv("FROSTLINE_FRAME_PACING");
    cvclk.next=HUGE_VAL;
    if((e && !strcmp(e,"off")) || !p || strcmp(p,"damage"))return 0;   /* only the paced clock needs it */
    *(void **)&cvclk.nextTime=dlsym(image,"CARenderUpdateGetNextTime");
    if(!cvdmg_at || !cvclk.nextTime || (uintptr_t)cvclk.nextTime!=(uintptr_t)base+cvdmg_at->nextTime)return EPROTO;
    *(void **)&cvclk.mediaTime=dlsym(RTLD_DEFAULT,"CACurrentMediaTime");if(!cvclk.mediaTime)return EPROTO;
    if(!(cvdmg.mode && cvdmg.animShape)){   /* damage history did not install the post-render island: install it here */
        cvdmg.dtor=(void *)((uintptr_t)base+cvdmg_at->dtor);int h=cvdmg_island(base,cvdmg_at->dtorCall,cvdmg_bl(cvdmg_at->dtorCall,cvdmg_at->dtor),(void *)cvdmg_post);if(h)return h;}
    /* the two settle ticks after every changed frame existed only to catch commit-free animation steps; the clock now
     * schedules those exactly (MEASURED: a spinner stepping every 50 ms rendered 59 times/s with them, 20 without).
     * FROSTLINE_ANIM_CLOCK=settle keeps them as well (A/B) */
    cvclk.settle=e && !strcmp(e,"settle");
    cvclk.on=1;fprintf(stderr,"frostline-animclock installed damage=%d settle=%d\n",cvdmg.mode,cvclk.settle);return 0;
}
static int cvdmg_install(const void *base,void *image) {
    const fl_anchor_row *row=FL_ANCHOR(cvsc_vtable,base);
    if(!(cvdmg_at=cvdmg_find(row?row->runtime:NULL)))return EPROTO;
#define DSYM(f,s) do{*(void **)&cvdmg.f=dlsym(image,s);if(!cvdmg.f || (uintptr_t)cvdmg.f!=(uintptr_t)base+cvdmg_at->f)return EPROTO;}while(0)
    DSYM(begin2,"CARenderUpdateBegin2");DSYM(addContext,"CARenderUpdateAddContext");
    DSYM(bounds,"CARenderUpdateGetBounds");DSYM(seed,"CARenderUpdateGetSeed");
    DSYM(finish,"CARenderUpdateFinish");DSYM(allowHosted,"CARenderUpdateSetAllowsHostedContexts");
    DSYM(lock,"CARenderContextLock");DSYM(unlock,"CARenderContextUnlock");
    DSYM(nextTime,"CARenderUpdateGetNextTime");
#undef DSYM
    {const uint32_t *f=(const uint32_t *)((uintptr_t)base+cvdmg_at->shapeBounds);   /* first words: tbnz w0,#0; ldr w8,[x0,#4]; cmp w8,#0xc */
     if(f[0]!=0x37000100u || f[1]!=0xb9400408u || f[2]!=0x7100311fu)return EPROTO;cvdmg.shapeBounds=(void *)f;}
    {const uint32_t *f=(const uint32_t *)((uintptr_t)base+cvdmg_at->invalidate+0x38);   /* add x0,x19,#0x10 (the shape we read at Update+0x10); add x1,sp,#8; bl shape_union */
     if(f[0]!=0x91004260u || f[1]!=0x910023e1u || f[2]!=cvdmg_bl(cvdmg_at->invalidate+0x40,cvdmg_at->unite))return EPROTO;}
    *(void **)&cvdmg.mediaTime=dlsym(RTLD_DEFAULT,"CACurrentMediaTime");if(!cvdmg.mediaTime)return EPROTO;
    const char *e=getenv("FROSTLINE_DAMAGE_PAD");cvdmg.pad=e?(int)strtol(e,NULL,10):2;if(cvdmg.pad<0)cvdmg.pad=0;
    e=getenv("FROSTLINE_DAMAGE_FLIP");cvdmg.flip=e && *e=='1';
    /* which update the history is relative to: own (our query's seed), snap (the snapshot render's seed, allocated right
     * after ours), global (QuartzCore's latest seed at query time = the previous frame's last update) */
    e=getenv("FROSTLINE_DAMAGE_PREV");cvdmg.prevMode=!e?0:!strcmp(e,"snap")?1:!strcmp(e,"global")?2:0;
    e=getenv("FROSTLINE_DAMAGE_SETTLE_MS");cvdmg.settleMs=e?(int)strtol(e,NULL,10):0;if(cvdmg.settleMs<0)cvdmg.settleMs=0;
    e=getenv("FROSTLINE_DAMAGE_TOP");cvdmg.boxTop=e && !strcmp(e,"box");
    e=getenv("FROSTLINE_DAMAGE_ANIM");cvdmg.animShape=!(e && !strcmp(e,"full"));   /* L4-0089: shape by default */
    e=getenv("FROSTLINE_DAMAGE_UNDRAWN");if(!e)e=getenv("FROSTLINE_CHILD_ENV_FROSTLINE_DAMAGE_UNDRAWN");
    cvdmg.undrawnOff=e && !strcmp(e,"refresh");   /* density-budget: refresh = every drawn frame after unobserved ticks is full */
    int h=cvdmg_hook(base);if(h)return h;
    if(cvdmg.animShape){cvdmg.dtor=(void *)((uintptr_t)base+cvdmg_at->dtor);h=cvdmg_island(base,cvdmg_at->dtorCall,cvdmg_bl(cvdmg_at->dtorCall,cvdmg_at->dtor),(void *)cvdmg_post);if(h)cvdmg.animShape=0;}
    cvdmg.mode=1;fprintf(stderr,"frostline-damage installed pad=%d flip=%d prev=%d anim=%s\n",cvdmg.pad,cvdmg.flip,cvdmg.prevMode,
        cvdmg.animShape?"shape":"full");return 0;
}
/* damage since our previous rendered frame, in display pixels (scale 1); returns 0 when unavailable */
static int cvdmg_collect(void *ctx,uint32_t w,uint32_t h,int32_t box[4],uint32_t *seedOut) {
    if(!cvdmg.mode || !ctx)return 0;
    cvdmg_rect full={0,0,w,h};
    uint32_t prev=cvdmg.prevMode==2?0:cvdmg.prevMode==1?(cvdmg.prev?cvdmg.prev+1:0):cvdmg.prev;   /* 0 = Begin2 uses the latest seed */
    void *u=cvdmg.begin2(NULL,0,cvdmg.mediaTime(),NULL,0,prev,&full,0);if(!u)return 0;
    cvdmg.allowHosted(u,true);
    cvdmg.lock(ctx);cvdmg.addContext(u,ctx);cvdmg.unlock(ctx);
    /* the damage is the update's shape (Update+0x10, read by -[CARenderer updateBounds] and CARenderUpdateCopyRegion);
     * CARenderUpdateGetBounds is only the target rect. NULL = nothing added; tagged values are inline rects. */
    const void *shape=*(const void *const *)((const char *)u+0x10);int32_t b[4]={0};
    if(shape)cvdmg.shapeBounds(shape,b);
    /* server-side animations (implicit fades, spinners) change pixels without a commit and are not in the shape (MEASURED:
     * every real probe miss in Wikipedia); while one runs, the whole frame is damage */
    /* an animation's end is no commit either: the frames after the last running one are whole-frame damage too */
    double nt=cvdmg.nextTime(u);int anim=nt==nt && nt<1e300;
    if(anim)cvdmg.animTail=2;else if(cvdmg.animTail>0){cvdmg.animTail--;anim=1;}
    cvdmg.lastAnim=anim;
    if(anim && !cvdmg.animShape){b[0]=0;b[1]=0;b[2]=(int32_t)w;b[3]=(int32_t)h;cvdmg.animFull++;}
    else if(anim && (b[2]<=0 || b[3]<=0)){b[0]=0;b[1]=0;b[2]=(int32_t)w;b[3]=1;cvdmg.animFull++;}   /* L4-0089 shape: a render must run */
    *seedOut=cvdmg.seed(u);cvdmg.finish(u);
    if(b[2]<=0 || b[3]<=0){box[0]=box[1]=box[2]=box[3]=0;return 1;}
    int64_t x0=b[0]<0?0:b[0],y0=b[1]<0?0:b[1],x1=(int64_t)b[0]+b[2]>w?w:(int64_t)b[0]+b[2],y1=(int64_t)b[1]+b[3]>h?h:(int64_t)b[1]+b[3];
    box[0]=(int32_t)x0;box[1]=(int32_t)y0;box[2]=x1>x0?(int32_t)(x1-x0):0;box[3]=y1>y0?(int32_t)(y1-y0):0;return 1;
}
static int cvdmg_contains(const int32_t o[4],const int32_t i[4]) {
    return i[0]>=o[0] && i[1]>=o[1] && i[0]+i[2]<=o[0]+o[2] && i[1]+i[3]<=o[1]+o[3];
}

#include "pin_memo.h"   /* lab 4 L4-0070: positive-only memo of per-frame pin lookups */
#define dladdr cvMemoDladdr
static BOOL at(const void *function,const void *base,uintptr_t offset) {
    Dl_info i={0};return function && dladdr(function,&i) && i.dli_fbase==base && fl_cached_at(base,offset,function);
}
/* for a method the phone draws without: a wrong row leaves that part off, and the phone starts */
static BOOL atOptional(const void *function,const void *base,uintptr_t offset) {
    Dl_info i={0};return function && dladdr(function,&i) && i.dli_fbase==base && fl_cached_there(base,offset,function);
}
static BOOL method(Class c,const char *sel,const char *types,BOOL cls,
                   const void *base,uintptr_t offset) {
    Method m=cls?class_getClassMethod(c,sel_registerName(sel)):class_getInstanceMethod(c,sel_registerName(sel));
    return m && !strcmp(method_getTypeEncoding(m),types) && at((const void *)method_getImplementation(m),base,offset);
}
static int cvPacingMode(void);
/* A method that the pacing reads is not at its place (initializeImage: a wrong row in cached_images.h). Nothing says then which picture is
 * new, so no tick is left out and each picture is drawn whole. On the paced clock that is sixty a second for whoever looks at the screen,
 * and sixty prepared updates a second when nobody does. So the host's sample chain (host_scene.m CVFramePacingOn) asks here and keeps the
 * clock of a phone that was started without pacing.
 * MEASURED (iOS 27.2, Settings at rest, one row wrong on purpose, processor seconds a minute): 8.3 to 9.0 on the paced clock, 4.2 to 4.3
 * now, 12.7 to 13.0 without pacing; with a recording 64.5, 26.8 and 15.2.
 * The mode stays what was asked for: with it the display draws on demand, so a phone that nobody looks at draws nothing. With the mode off
 * as well it drew twenty whole pictures a second for nobody: 24.2. */
static _Atomic int cvPacingRefused;
__attribute__((visibility("default"))) int cv_gca_pacing_refused(void);
int cv_gca_pacing_refused(void) {return atomic_load(&cvPacingRefused);}
/* L4-0027 phase lock: the host's sample chain asks when to sample next (host_scene.m, by symbol). After a render: one
 * period after that render started (cap = the refresh rate). After a miss while frames are flowing (damage within 150 ms):
 * a quarter period, so the next render lands just after the app's next commit instead of beating against a fixed grid
 * (MEASURED lab 4: Wikipedia commits ~58 distinct frames/s; a fixed 60 Hz grid presented ~48). Idle: one period. */
static struct { volatile int active, lastTickRendered, grid, calm; volatile uint64_t periodNS, lastRenderStartNS, lastDamageNS, holdUntilNS, gridNS, calmGen, beatNS; } cvPace;
/* lab 3 v171 quiet tick. On a still screen the clock above ticked every period forever (60 wakes/s of the scene queue, its
 * timer and two workers: 0.010-0.016 core, MEASURED v170). Once a tick finds nothing to do and nothing could change without an
 * event (no damage for CV_QUIET_CALM_MS, no input window or boost, no glass easing, no carried box, no settle, no settle-full,
 * no native shot or record), the next delay is the 1 s render heartbeat or QuartzCore's next animation time, whichever is
 * sooner. Every event that can change the screen wakes the clock at once:
 *  - a commit: QuartzCore posts render notification 0 from CA::Render::Context::mark_changed (MEASURED 23F77 disassembly:
 *    +0xb0048 bumps the changed seed at +0x2c, the one the pacing gate reads, then post_notification(0, context, info, 0),
 *    which calls each observer synchronously on the committing thread as cb(object, observer context, info));
 *  - input: cv_gca_pacing_input / cv_gca_input_boost (the injector);
 *  - a native shot or record switch: cv_gca_pacing_wake from the injector's /frames watch.
 * A wake bumps cvWakeGen and, only if some chain is asleep, asks the host (cv_gca_pacing_set_kick) to run the ticks now. The
 * tick reads cvWakeGen before it collects seeds, and a chain re-checks it after it marks itself asleep, so a wake is never lost
 * between the two (seq_cst on both sides). FROSTLINE_PACING_QUIET=0 restores the every-period clock.
 * lab 3 v176 (review of #1095, design section 3):
 *  - each paced scene chain has its own sleeping flag (the host's ivar, passed to cv_gca_pacing_next_delay_q) and cvQuietChains
 *    counts the sleeping ones. A wake kicks while any chain sleeps; the host's kick fans out to every scene and each one whose
 *    own flag it clears re-chains. One scene's delay can no longer clear another scene's arm (the 950 ms case);
 *  - authority changes publish a wake too: the keyboard arbiter's context set and its connection loss (keyboard_arbiter.m), and
 *    every owned-update epoch change (host_scene.m ownedBeginUpdate);
 *  - a file wake (cv_gca_pacing_wake: a native shot request or record switch, from the host's /frames watch thread) clears the
 *    100 ms probe caches first, so the woken tick reads the request and switch files instead of a cached negative;
 *  - a recording that has just started is a want (pacingWantsFrame), so its first frame does not wait for the heartbeat;
 *  - a chain sleeps only while the host's /frames watch is armed (cv_gca_pacing_set_armed): without it (setup refused, lost,
 *    FROSTLINE_SCENE_FILE_POLL=1) nothing would wake the clock for a file, so it keeps the every-period clock and the 100 ms
 *    probes. */
enum { CV_QUIET_CALM_MS = 250 };
static _Atomic int cvQuietChains;static _Atomic uint64_t cvWakeGen;static void (*_Atomic cvQuietKick)(void);
static const _Atomic int *_Atomic cvFramesArmed;   /* the host's /frames watch: quiet only while it is armed */
static _Atomic uint64_t cvQuietEnters,cvQuietWakes[4];static int cvQuietOn=-1;static volatile int cvQuietReady;   /* the commit observer is in */
static int cvQuietEnabled(void) {
    if(cvQuietOn<0){const char *e=getenv("FROSTLINE_PACING_QUIET");cvQuietOn=!(e && !strcmp(e,"0"));}
    return cvQuietOn;
}
static void cvQuietWake(int why) {   /* why: 0 commit, 1 input, 2 /frames file, 3 authority change */
    atomic_fetch_add(&cvWakeGen,1);
    if(atomic_load(&cvQuietChains)>0){
        atomic_fetch_add(&cvQuietWakes[why],1);
        void (*k)(void)=atomic_load(&cvQuietKick);if(k)k();}
}
/* Clears one chain's sleeping flag; returns 1 when it was set (the caller re-chains that scene). */
__attribute__((visibility("default"))) int cv_gca_pacing_quiet_clear(_Atomic int *quiet);
int cv_gca_pacing_quiet_clear(_Atomic int *quiet) {
    if(!quiet || !atomic_exchange(quiet,0))return 0;
    atomic_fetch_sub(&cvQuietChains,1);return 1;
}
static void cvCommitObserved(void *object,void *context,void *info) {(void)object;(void)context;(void)info;cvQuietWake(0);}
__attribute__((visibility("default"))) void cv_gca_pacing_set_kick(void (*kick)(void));
void cv_gca_pacing_set_kick(void (*kick)(void)) {atomic_store(&cvQuietKick,kick);}
__attribute__((visibility("default"))) void cv_gca_pacing_set_armed(const _Atomic int *armed);
void cv_gca_pacing_set_armed(const _Atomic int *armed) {atomic_store(&cvFramesArmed,armed);}
static uint64_t cvNativeCheckNS,cvNRecCheckNS;   /* the 100 ms request and switch probes below */
__attribute__((visibility("default"))) void cv_gca_pacing_wake(void);
void cv_gca_pacing_wake(void) {   /* a /frames file: re-read the request and switch files at the woken tick */
    __atomic_store_n(&cvNativeCheckNS,0,__ATOMIC_SEQ_CST);__atomic_store_n(&cvNRecCheckNS,0,__ATOMIC_SEQ_CST);
    cvQuietWake(2);
}
__attribute__((visibility("default"))) void cv_gca_pacing_authority_wake(void);
void cv_gca_pacing_authority_wake(void) {cvQuietWake(3);}
/* lab 3 v177 (whole-stack review): a native take's first frame. The gate asked for one render when the take opened; a render
 * that then skipped (empty damage, the no-op box, an unchanged readback: a still screen) returned before recordNative, so the
 * take stayed at zero frames until real damage. The first frame is now pending until a frame line is written (recorded or
 * failed): the gate wants a render on every tick while it is pending, and a skipping render records the presented screen. */
/* lab 3 v177 (whole-stack review of #1104): rest breaks. Two inputs change what a frame shows without a commit, input or
 * authority signal: a lease generation move (display.c re-publishes or retires the framebuffer/CA rights) and a glass hint file
 * (renamed in, replaced or unlinked in /Users/runner/tmp by the app's or a view service's hinter; glass_ca.c reads it inside a
 * render). Each now calls cv_gca_pacing_rest_break: the clock wakes, the next gate tick wants a frame, and the rest beat ends
 * (the 1 s heartbeat holds until a heartbeat render proves the screen still again), which is the pre-#1104 behaviour for
 * them. The rest beat also requires the glass hint watch (host_scene.m) to be armed when glass is in, and no view-service hint
 * file merged (their liveness is not a file event). */
/* Review of the idle stack (11-22): a break is a bit per kind (CV_REST_BREAK_LEASE, CV_REST_BREAK_GLASS). A glass break is not
 * spent by wanting one frame: a hint-only change can leave QuartzCore's damage empty (the render then returns before the glass
 * hooks that load hints) and the hooks' 100 ms throttle can skip a fresh file. The gate re-reads the hints itself
 * (glass_ca.c cv_glass_hint_refresh: no throttle, no directory shortcut) and, when they changed, keeps a glass redraw pending:
 * a full render (cvdmg.settleFull) is asked for, re-asked once a second if a render fails before composing, and the rest beat
 * stays off until a full render has composed (cvGlassRedrawDone). The glass watches (host_scene.m) cover the app tmp and the
 * writer's /private/tmp fallback; each registers its armed flag here and the rest beat needs all of them armed. */
enum { CV_REST_BREAK_LEASE = 1, CV_REST_BREAK_GLASS = 2, CV_GLASS_WATCH_SLOTS = 2 };
static _Atomic int cvRestBreak;static _Atomic uint64_t cvRestBreaks[2];
__attribute__((visibility("default"))) void cv_gca_pacing_rest_break(int why);
void cv_gca_pacing_rest_break(int why) {   /* why: 0 lease generation (display.c), 1 glass hint file (host_scene.m) */
    atomic_fetch_or(&cvRestBreak,(why&1)?CV_REST_BREAK_GLASS:CV_REST_BREAK_LEASE);atomic_fetch_add(&cvRestBreaks[why&1],1);cvQuietWake(3);
}
static const _Atomic int *_Atomic cvGlassWatchArmed[CV_GLASS_WATCH_SLOTS];   /* NULL slots: no such glass hint watch */
static _Atomic int cvGlassWatchSlots;
__attribute__((visibility("default"))) void cv_gca_pacing_set_glass_armed(const _Atomic int *armed);
void cv_gca_pacing_set_glass_armed(const _Atomic int *armed) {   /* one call per glass watch; a NULL or a third one keeps 1 s */
    int i=atomic_fetch_add(&cvGlassWatchSlots,1);
    if(i<CV_GLASS_WATCH_SLOTS)atomic_store(&cvGlassWatchArmed[i],armed);
}
static inline int cvRestInputsQuiet(int glassIn,int services) {
    if(!glassIn)return 1;
    int n=atomic_load(&cvGlassWatchSlots);
    if(n<1 || n>CV_GLASS_WATCH_SLOTS || services!=0)return 0;
    for(int i=0;i<n;i++){const _Atomic int *a=atomic_load(&cvGlassWatchArmed[i]);if(!a || !atomic_load(a))return 0;}
    return 1;
}
static struct { int pending; uint64_t retryNS; uint64_t refreshes, redraws; } cvGlassRedraw;
/* Gate side, on the render thread. glassBroke: a glass break was taken this tick. refresh: cv_glass_hint_refresh (NULL: not
 * linked, treated as changed). Returns 1 when this tick must render. */
static inline int cvGlassRedrawGate(int glassBroke,int (*refresh)(void),uint64_t now,int *settleFull) {
    if(glassBroke){cvGlassRedraw.refreshes++;if(!refresh || refresh()){cvGlassRedraw.pending=1;cvGlassRedraw.retryNS=0;}}
    if(!cvGlassRedraw.pending)return 0;
    if(*settleFull)return 1;   /* already asked: this tick's render is the full one */
    if(now<cvGlassRedraw.retryNS)return 0;
    *settleFull=1;cvGlassRedraw.retryNS=now+1000000000ull;cvGlassRedraw.redraws++;
    return 1;
}
static inline void cvGlassRedrawDone(int fullRender) {if(fullRender)cvGlassRedraw.pending=0;}
/* The rest beat's own conditions apart from the render state (pure, for the host test). animClock: QuartzCore's animation clock
 * is installed (cvclk.on); without it a commit-free animation has no deadline, so the 1 s heartbeat stays its only probe. */
static inline int cvRestSignalsQuiet(int animClock,int animDue,int glassPending) {return animClock && !animDue && !glassPending;}
static inline int cvNRecFirstPending(int on,uint64_t frames,uint64_t failed) {return on && frames+failed==0;}
static inline int cvNRecGateWants(int wasOn,int on,uint64_t frames,uint64_t failed) {return on && (!wasOn || cvNRecFirstPending(on,frames,failed));}
/* L4-0094 tick grid. The next tick was "this tick's start + one period", and every tick fires a little after it was asked for
 * (timer and dispatch latency), so the real period was 17.0-17.1 ms instead of 16.67 (MEASURED, Wikipedia swipe: ticks 17.0-17.2
 * ms apart against app commits 16.6-16.7 ms apart). The two clocks beat: every ~40 frames a tick fell on the far side of a
 * commit and a frame was shown twice. Ticks are now scheduled on an absolute grid of one period; gridNS is the grid point nearest
 * the current tick (a quarter-period retry keeps its grid point), so lateness never accumulates. FROSTLINE_PACING_GRID=off
 * restores the relative schedule (A/B). canon4.12 r18: the L4-0071 no-op hold applies on the grid path as on the relative one. */
/* canon4.12: input-active window. The HID injector (same image) calls cv_gca_pacing_input() when it starts a plan and after
 * every published event; until the window ends every tick renders, as a device keeps its refresh up during interaction.
 * MEASURED (an RN app, damage pacing): with an idle display a `type` plan took 3.5-8.4 s and lost keys (field "abcd" for
 * "abcdef"), taps and edge swipes went unanswered (soak priced cycles 19/27 vs 32/33); every app and DisplayHost thread was
 * asleep mid-plan (stall snapshots), i.e. each event waited for some other wakeup, which the 60 Hz clock always provided
 * (nopace: type 0.77 s). INFERRED: a lost wakeup on Darling's IPC path; this window is the generic mitigation until that is
 * found, not a fix of it. FROSTLINE_INPUT_ACTIVE_MS=0 disables it. */
static volatile uint64_t cvInputUntilNS;
static uint64_t nowNS(void);
__attribute__((visibility("default"))) void cv_gca_pacing_input(void);
void cv_gca_pacing_input(void) {
    static long windowMS = -1;
    if (windowMS < 0) { const char *e = getenv("FROSTLINE_INPUT_ACTIVE_MS"); windowMS = e ? strtol(e, NULL, 10) : 1500; if (windowMS < 0) windowMS = 0; }
    if (windowMS) cvInputUntilNS = nowNS() + (uint64_t)windowMS * 1000000ull;
    cvQuietWake(1);   /* lab 3 v171: after the window is set, so the clock's re-check sees it */
}
__attribute__((visibility("default"))) double cv_gca_pacing_next_delay_s(void);
static uint64_t nowNS(void);
/* lab 4 L4-0152: the present record for `frostline record`. One 4 KiB MAP_SHARED page, /frames/display.present, next to the
 * framebuffer. Every frame the lease copies into display.rgba is bracketed by a sequence lock: seq goes odd before the copy
 * and even after it, with the frame's count, its present time (this process's CLOCK_MONOTONIC, the device clock: a future
 * --time-scale scales it with every other device clock) and the QuartzCore media time it was rendered for. A reader copies
 * the framebuffer between two even, equal seq reads: an untorn frame with its own timestamp, and a gap in count is a frame
 * it missed (counted, never hidden). Layout (little endian): u32 magic 'FLPR', u32 version 1, u64 seq, u64 count,
 * u64 present_ns, f64 render_media, f64 present_media, u32 width, u32 height, u32 scale (pixels per point), u32 reserved.
 * A phone with two screens (screen_geometry.h FROSTLINE_SCREENS): width and height are the lit screen's and may change with any
 * frame, inside the same sequence lock; its rows lie one after the other at the start of display.rgba, whose length stays.
 * FROSTLINE_PRESENT_RECORD=0 turns it off. */
struct cvpres {uint32_t magic,version;_Atomic uint64_t seq;uint64_t count,present_ns;double render_media,present_media;uint32_t width,height,scale,reserved;};
static struct cvpres *cvPres;static int cvPresTried;
static struct cvpres *cvpres_get(uint32_t w,uint32_t h) {
    if(cvPresTried)return cvPres;
    cvPresTried=1;const char *e=getenv("FROSTLINE_PRESENT_RECORD");if(e && !strcmp(e,"0"))return NULL;
    int fd=open("/frames/display.present",O_RDWR|O_CREAT|O_CLOEXEC,0644);if(fd<0)return NULL;
    if(ftruncate(fd,4096)){close(fd);return NULL;}
    void *m=mmap(NULL,4096,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);close(fd);if(m==MAP_FAILED)return NULL;
    struct cvpres *p=m;memset(p,0,4096);p->version=1;p->width=w;p->height=h;p->scale=1;   /* 1x: screen_geometry.h phase 1 */
    atomic_thread_fence(memory_order_release);p->magic=0x52504c46u;cvPres=p;return p;
}
/* 1 when the picture that left this process last is the lit screen's (always, on a phone with one screen). */
static int cvScreenShown(void) {return !fl_screens(NULL) || !cvPres || (cvPres->width==(uint32_t)FL_SCREEN_PT_W && cvPres->height==(uint32_t)FL_SCREEN_PT_H);}
/* the scene host asks after a fold (host_scene.m takePosture:): is the W x H screen lit and its picture out? */
__attribute__((visibility("default"))) int cv_gca_screen_shown(int w,int h);
int cv_gca_screen_shown(int w,int h) {return FL_SCREEN_PT_W==w && FL_SCREEN_PT_H==h && cvScreenShown();}
/* What is seen while a phone with two screens folds (fold_motion.h). SpringBoard draws it on Apple's, over an app that keeps its picture; here it
 * is made of the picture on its way out of this process, so no app and nothing in the render tree knows of it. The scene host starts it
 * (host_scene.m takePosture:, only for a fold that somebody is to see) and waits for its end; all the rest is the render lane's. At any other
 * time it is one test of an int a tick and no memory. PAINTED: the framebuffer holds such a picture, so a clean one is owed. */
static fm_play cvFold;static _Atomic int cvFoldOn;static int cvFoldPainted;static long long cvFoldStands;
enum { CV_FOLD_LATE_S = 8 };   /* an app that does not come with its picture: as long as takePosture: waits for the apps */
__attribute__((visibility("default"))) void cv_gca_fold_begin(int fold);
void cv_gca_fold_begin(int fold) {
    if(fold==FM_STILL)cvFold.fold=FM_STILL;   /* no app takes the other screen: what is being shown ends with the next picture */
    if(fold<=FM_STILL || fold>FM_HALF || !fl_screens(NULL) || atomic_load(&cvFoldOn))return;
    fm_end(&cvFold);cvFold.fold=(fm_fold)fold;cvFold.begun=nowNS()/1e9;atomic_store(&cvFoldOn,1);
    cv_gca_pacing_input();
}
__attribute__((visibility("default"))) int cv_gca_fold_moves(void);
int cv_gca_fold_moves(void) {return atomic_load(&cvFoldOn);}
static int cvFoldMoving(void) {return atomic_load(&cvFoldOn);}
static int cvFoldOwed(void) {return atomic_load(&cvFoldOn) || cvFoldPainted;}
/* PICTURE (BGRA, W x H) as it leaves this process now: itself, or what the fold makes of it, with its own size in W and H */
static const unsigned char *cvFoldShow(const unsigned char *picture,uint32_t *w,uint32_t *h) {
    if(!atomic_load(&cvFoldOn))return picture;
    const fl_screen_row *lit=fl_screen_of_size((int)*w,(int)*h);int over=1,pw=(int)*w,ph=(int)*h;
    const unsigned char *seen=lit?fm_show(&cvFold,nowNS()/1e9,CV_FOLD_LATE_S,picture,&pw,&ph,lit->hole,&over):picture;
    if(over){fm_end(&cvFold);atomic_store(&cvFoldOn,0);return picture;}
    *w=(uint32_t)pw;*h=(uint32_t)ph;return seen;
}
/* L4-0164: backward-compatible extension at byte 64 of display.present. Count every successful compose,
 * including images equal to the previous presentation. Independent seqlock: never lock framebuffer readers. */
struct cvcompose {uint32_t magic,version;_Atomic uint64_t seq;uint64_t count,ns;};
static void cvpres_composed(uint32_t w,uint32_t h,uint64_t ns) {
    struct cvpres *p=cvpres_get(w,h);if(!p)return;
    struct cvcompose *c=(void *)((char *)p+64);
    uint64_t seq=atomic_load_explicit(&c->seq,memory_order_relaxed);
    atomic_store_explicit(&c->seq,seq+1,memory_order_release);
    atomic_thread_fence(memory_order_seq_cst);   /* publish odd before any counter fields on ARM64 */
    c->version=1;c->count++;c->ns=ns;c->magic=0x4f434c46u;
    atomic_store_explicit(&c->seq,seq+2,memory_order_release);
}
/* E0c r2: the wake for the host's present wait. A store into the shared page above wakes no one (inotify sees write(2), not a
 * mapped store), so the resident worker used to read the activity count every 10 ms. After each bump of the count, one pwrite of
 * the count (8 bytes, little endian) to /frames/display.tick: IN_MODIFY wakes the worker's inotify watch, which then re-reads the
 * count under the page's seqlock. The write is only a hint: it carries nothing the host believes, a guest can write the file
 * with no effect beyond one extra read, and with no watcher it costs one syscall per bump. O_NOFOLLOW. With the present
 * record off (FROSTLINE_PRESENT_RECORD=0) nothing publishes, so nothing ticks. */
static int cvTickFd=-1,cvTickTried;
static void cvpres_tick(uint64_t count) {
    if(!cvTickTried){
        cvTickTried=1;cvTickFd=open("/frames/display.tick",O_WRONLY|O_CREAT|O_CLOEXEC|O_NOFOLLOW,0644);
    }
    if(cvTickFd>=0)(void)pwrite(cvTickFd,&count,sizeof count,0);
}
/* active-density r7: the activity record at display.present + 192, the host's "screen changed" signal, published whether or
 * not the tick rasterized (render on demand). Independent seqlock like + 64: u32 magic 'FLAC', u32 version 1, u64 seq,
 * u64 count (prepared CA updates whose damage was not empty; unknown damage counts as the whole screen), u64 ns (this
 * process's CLOCK_MONOTONIC of the last one), i32 box[4] (its damage, x y w h, display pixels), u64 served (the last pixel
 * request of the demand page answered: the framebuffer holds the current tree), u32 rasterized (1 = the last tick drew),
 * u32 flags (bit 0: this process runs demand mode; informational: FRAMES is guest-writable, so no host reader acts on it). Signal-only host waits (settle, tap-ready, expect, wait-stable, tree waits) read this, never display.rgba. */
struct cvact {uint32_t magic,version;_Atomic uint64_t seq;uint64_t count,ns;int32_t box[4];uint64_t served;uint32_t rasterized,reserved;};
static void cvact_publish(uint32_t w,uint32_t h,const int32_t *box,uint64_t ns,int rasterized,uint64_t served) {
    struct cvpres *p=cvpres_get(w,h);if(!p)return;
    struct cvact *a=(void *)((char *)p+192);
    uint64_t seq=atomic_load_explicit(&a->seq,memory_order_relaxed);
    atomic_store_explicit(&a->seq,seq+1,memory_order_release);
    atomic_thread_fence(memory_order_seq_cst);
    a->version=1;
    if(box){a->count++;a->ns=ns;memcpy(a->box,box,sizeof(a->box));}
    if(rasterized>=0)a->rasterized=(uint32_t)rasterized;
    a->served=served;a->reserved=cvDemand.installed?1u:0u;a->magic=0x43414c46u;   /* flags bit 0: demand mode (informational; no host reader acts on a guest-writable bit) */
    atomic_store_explicit(&a->seq,seq+2,memory_order_release);
    if(box)cvpres_tick(a->count);   /* after the even seq: a woken reader sees the new count */
}
/* r10: how each request was answered, at display.present + 256 (independent seqlock like + 192): u32 magic 'FLDS', u32 version 1,
 * u64 seq, u64 rendered (answered by a raster), u64 unchanged (answered without one: "served unchanged"), u64 requests. */
struct cvdstat {uint32_t magic,version;_Atomic uint64_t seq;uint64_t rendered,unchanged,requests;};
static uint64_t cvDStatRendered,cvDStatUnchanged,cvDStatRequests;
static void cvdemand_answered(uint32_t w,uint32_t h,int rendered) {
    if(!cvDemandOwed())return;
    cvDStatRequests++;if(rendered)cvDStatRendered++;else cvDStatUnchanged++;
    struct cvpres *p=cvpres_get(w,h);if(!p)return;
    struct cvdstat *a=(void *)((char *)p+256);
    uint64_t seq=atomic_load_explicit(&a->seq,memory_order_relaxed);
    atomic_store_explicit(&a->seq,seq+1,memory_order_release);
    atomic_thread_fence(memory_order_seq_cst);
    a->version=1;a->rendered=cvDStatRendered;a->unchanged=cvDStatUnchanged;a->requests=cvDStatRequests;a->magic=0x53444c46u;
    atomic_store_explicit(&a->seq,seq+2,memory_order_release);
}
/* r7 lab (MEASURED parity2, Bark home and sheet, render on demand): QuartzCore re-reports the same no-op damage box on every
 * 1 s heartbeat with no commit (lab 3 v175's "heartbeat re-renders the same no-op damage box"). A drawn heartbeat proves
 * it equal and the rest beat stretches to 5 s; an undrawn one proved nothing, so the box advanced the activity count once a
 * second and every signal-only wait saw a moving screen (wait-stable timed out on a still sheet). The pacing tick sets this
 * when only the heartbeat or a pixel request drove it (no seed damage, input window, boost, settle, glass, rest break,
 * animation clock, carried box, native shot or frame step); the render consumes it: such a tick's box is not activity unless
 * QuartzCore reports a running animation (whole frame). Same trade as the rest beat: a pixel change with none of those signals
 * is not reported, and a pixel reader still gets the current tree drawn on demand. */
static int cvActNoSignal;
/* lab 3 v180 frame step. With FROSTLINE_FRAME_STEP=/frames/display.step the
 * runner holds every device clock at B_k (D251 time page) and asks for one render per step; this process renders it at media
 * time B_k and acknowledges, and only then does the runner move the clocks to B_k+1. The paced-sample chain (host_scene.m)
 * parks its next link here instead of arming a device-time timer, so nothing in the pacing waits on the held clock. The step
 * thread waits with raw Linux futex/clock calls (svc #0): host time, never the device's.
 * Review of #1136: two pages, so no process maps a file a guest can truncate.
 *   CONTROL  $FROSTLINE_TIME_PAGE.step, written only by the runner (protected/, outside every guest write root), mapped here
 *            read-only with raw Linux openat/mmap as D251 maps the time page (little endian): u32 magic 'FLSC', u32 version 1,
 *            u32 req (request number, futex word), u32 take (1 while a take runs; links park only then), u32 sample bound ms
 *            (v185, 0 = none), u32 flags (bit 0: glass grid off, FROSTLINE_GLASS_HINT_GRID=0), u64 gate_ns, u32 gate_seq (futex).
 *   ACK      FRAMES/display.step, written only here with pwrite (never mapped; the runner reads it with bounded pread):
 *            u32 magic 'FLST', u32 version 2, u32 seq (seqlock: odd while a write is in progress), u32 ack (= req when done),
 *            u32 outcome, u32 parks, u32 gate_wait (1 while the injector waits), u32 sync_bounded (v186 count), u64 present
 *            count after the step, u64 compose count after the step, f64 media time at the request, u64 host ns spent,
 *            u32 sync_unavailable (1: the synchronize helper could not start, synchronize is unbounded).
 * Outcomes: 1 composed, 2 not composed because nothing was damaged since the presented frame (the frame is exactly the previous
 * one), 3 no chain parked within 5 s, 4 released: take 0, the parked link ran as a normal tick (or none was parked), 5 not
 * composed for any other reason: a missed step, 6 stalled (v185: the sample did not return within the bound).
 * A take ends with take = 0 and one more request, which hands the parked link back to the normal clock.
 * Unset: no pages, no thread; the entry points return after one load (live mode unchanged).
 * lab 3 v185: MEASURED Pocketdex Search: once keyboard bring-up
 * began, the parked link's sample never returned while the clock was held, and the step waited for it forever (a deadlock with
 * the held clock). With a bound, a step whose sample has not returned (or, while one is still out, whose chain has not parked)
 * within it is acknowledged with outcome 6 (the runner records the step as not frame-exact and moves the clock). Issue/done
 * counters (the scene queue is serial, so blocks finish in the order they were issued) keep a late sample from acknowledging a
 * later step. FROSTLINE_FRAME_STEP_SAMPLE_TIMEOUT=0 in this process's environment = no bound (as before). */
struct cvstepctl {uint32_t magic,version;_Atomic uint32_t req,take,sampleBound,flags;_Atomic uint64_t gateNS;_Atomic uint32_t gateSeq;};
struct cvack {uint32_t magic,version,seq,ack,outcome,parks,gateWait,syncBounded;uint64_t count,composed;double media;uint64_t hostNS;uint32_t syncUnavailable,reserved;};
_Static_assert(sizeof(struct cvack)==72,"ack layout (run.py FrameStep.ACK_FMT)");
_Static_assert(__builtin_offsetof(struct cvstepctl,gateSeq)==32,"control layout (run.py FrameStep.OFF_GATE_SEQ)");
typedef void (^cvstep_link)(void);
static const struct cvstepctl *cvStepCtl;static int cvAckFD=-1;static struct cvack cvAck;
static pthread_mutex_t cvAckLock=PTHREAD_MUTEX_INITIALIZER;
static _Atomic uint32_t cvStepActive;static _Atomic uint32_t cvStepParkGen;static _Atomic uint32_t cvStepAckN;
static uint64_t cvStepT0,cvStepComposed0;static int cvStepEmpty;
static _Atomic uint64_t cvStepIssued,cvStepDoneN,cvStepActiveIssue;   /* lab 3 v185: blocks handed to the scene queue / finished */
#define FL_STEP_LINK_COPY(l) [(l) copy]
/* FL_STEP_PARK_BEGIN: the park/release pair (review of #1136, P1 2). canon/stack/runner/tests/test_frame_step_park.py compiles
 * this region on the host (cvstep_link = void * there) and races a park against a release. The take flag is read INSIDE the
 * lock: a park that takes the lock after a release drained it sees take 0 and the link is scheduled as usual; one that takes it
 * before is drained by that release. Reading take before the lock let a park land after the drain, leaving live pacing with
 * nothing scheduled. */
#ifndef FL_STEP_PARK_HOOK
#define FL_STEP_PARK_HOOK()
#endif
#ifndef FL_STEP_LINK_COPY   /* the host test has no blocks; the device copies the block (heap) only once it is really parked */
#define FL_STEP_LINK_COPY(l) (l)
#endif
static pthread_mutex_t cvStepLock=PTHREAD_MUTEX_INITIALIZER;static cvstep_link cvStepParked;static uint32_t cvStepParks;
static int cvstep_park_put(const _Atomic uint32_t *take,cvstep_link link,uint32_t *parks) {   /* 1 = parked (the step thread runs it) */
    pthread_mutex_lock(&cvStepLock);
    int on=atomic_load_explicit(take,memory_order_acquire)!=0;
    FL_STEP_PARK_HOOK();
    if(on){cvStepParked=FL_STEP_LINK_COPY(link);cvStepParks++;}   /* copy only in a take: live ticks allocate nothing */
    if(parks)*parks=cvStepParks;   /* review of #1224: the count is read under the lock that changes it */
    pthread_mutex_unlock(&cvStepLock);
    return on;
}
static cvstep_link cvstep_park_take(void) {   /* the parked link, if any; nothing stays parked after this */
    pthread_mutex_lock(&cvStepLock);cvstep_link l=cvStepParked;cvStepParked=NULL;pthread_mutex_unlock(&cvStepLock);
    return l;
}
/* FL_STEP_PARK_END */
static long cvstep_sys(long n,long a,long b,long c,long d) {
    register long x8 __asm__("x8")=n,x0 __asm__("x0")=a,x1 __asm__("x1")=b,x2 __asm__("x2")=c,x3 __asm__("x3")=d,x4 __asm__("x4")=0,x5 __asm__("x5")=0;
    __asm__ volatile("svc #0":"+r"(x0):"r"(x8),"r"(x1),"r"(x2),"r"(x3),"r"(x4),"r"(x5):"memory","cc");
    return x0;
}
static long cvstep_sys6(long n,long a,long b,long c,long d,long e,long f) {
    register long x8 __asm__("x8")=n,x0 __asm__("x0")=a,x1 __asm__("x1")=b,x2 __asm__("x2")=c,x3 __asm__("x3")=d,x4 __asm__("x4")=e,x5 __asm__("x5")=f;
    __asm__ volatile("svc #0":"+r"(x0):"r"(x8),"r"(x1),"r"(x2),"r"(x3),"r"(x4),"r"(x5):"memory","cc");
    return x0;
}
enum {CVSTEP_NR_FUTEX=98,CVSTEP_NR_CLOCK_GETTIME=113,CVSTEP_FUTEX_WAIT=0,CVSTEP_FUTEX_WAKE=1,CVSTEP_FUTEX_PRIVATE=128,
      CVSTEP_NR_OPENAT=56,CVSTEP_NR_CLOSE=57,CVSTEP_NR_FSTAT=80,CVSTEP_NR_MMAP=222};
static int cvstep_bound_ms(void) {   /* lab 3 v185: the runner's sample bound, unless switched off here */
    static int off=-1;if(off<0){const char *e=getenv("FROSTLINE_FRAME_STEP_SAMPLE_TIMEOUT");off=e&&!strcmp(e,"0");}
    uint32_t v=atomic_load_explicit(&cvStepCtl->sampleBound,memory_order_acquire);
    return off?0:(int)(v>600000u?600000u:v);
}
static uint64_t cvstep_host_ns(void) {   /* the host's CLOCK_MONOTONIC (Linux id 1), not the held device clock */
    long ts[2]={0,0};if(cvstep_sys(CVSTEP_NR_CLOCK_GETTIME,1,(long)ts,0,0))return 0;
    return (uint64_t)ts[0]*1000000000ull+(uint64_t)ts[1];
}
static void cvstep_wait(const volatile void *w,uint32_t seen,long ms,int shared) {   /* host-time futex wait, bounded */
    long ts[2]={ms/1000,(ms%1000)*1000000L};
    cvstep_sys(CVSTEP_NR_FUTEX,(long)w,CVSTEP_FUTEX_WAIT|(shared?0:CVSTEP_FUTEX_PRIVATE),(long)seen,(long)ts);
}
static void cvstep_wake(const volatile void *w,int shared) {
    cvstep_sys(CVSTEP_NR_FUTEX,(long)w,CVSTEP_FUTEX_WAKE|(shared?0:CVSTEP_FUTEX_PRIVATE),0x7fffffff,0);
}
/* the same for the overlay's changes (arm-display/system_overlay_turn.h) */
__attribute__((visibility("default"))) uint64_t cv_host_ns(void);
__attribute__((visibility("default"))) void cv_host_wait(const volatile void *word,uint32_t seen,long ms);
__attribute__((visibility("default"))) void cv_host_wake(const volatile void *word);
uint64_t cv_host_ns(void) {return cvstep_host_ns();}
void cv_host_wait(const volatile void *word,uint32_t seen,long ms) {cvstep_wait(word,seen,ms,0);}
void cv_host_wake(const volatile void *word) {cvstep_wake(word,0);}
static uint64_t cvstep_composed(void) {
    struct cvpres *p=cvPres;if(!p)return 0;
    const struct cvcompose *c=(const void *)((const char *)p+64);return c->count;
}
static void cvack_publish_locked(void) {   /* seqlock over pwrite: seq odd, the record, seq even (the runner re-reads seq) */
    if(cvAckFD<0)return;
    cvAck.seq|=1;(void)!pwrite(cvAckFD,&cvAck.seq,4,8);
    (void)!pwrite(cvAckFD,&cvAck,sizeof cvAck,0);
    cvAck.seq++;(void)!pwrite(cvAckFD,&cvAck.seq,4,8);
}
static void cvstep_ack(uint32_t r,uint32_t outcome) {
    pthread_mutex_lock(&cvAckLock);
    cvAck.outcome=outcome;cvAck.count=cvPres?cvPres->count:0;cvAck.composed=cvstep_composed();
    cvAck.hostNS=cvStepT0?cvstep_host_ns()-cvStepT0:0;cvAck.ack=r;
    cvack_publish_locked();
    pthread_mutex_unlock(&cvAckLock);
    atomic_store_explicit(&cvStepAckN,r,memory_order_release);
    cvstep_wake(&cvStepAckN,0);
}
static void cvack_set(uint32_t *field,uint32_t v) {pthread_mutex_lock(&cvAckLock);*field=v;cvack_publish_locked();pthread_mutex_unlock(&cvAckLock);}
static void *cvstep_thread(void *unused) {
    (void)unused;pthread_setname_np("frostline.step");
    const struct cvstepctl *s=cvStepCtl;
    for(;;){
        uint32_t r=atomic_load_explicit(&s->req,memory_order_acquire),a=atomic_load_explicit(&cvStepAckN,memory_order_acquire);
        if(r==a){cvstep_wait(&s->req,r,1000,1);continue;}
        cvStepT0=cvstep_host_ns();
        if(!atomic_load_explicit(&s->take,memory_order_acquire)){   /* the take ended: the parked link runs as a normal tick */
            cvstep_link back=cvstep_park_take();
            if(back){atomic_fetch_add_explicit(&cvStepIssued,1,memory_order_acq_rel);back();}
            cvstep_ack(r,4);continue;}
        double (*media)(void)=(double (*)(void))dlsym(RTLD_DEFAULT,"CACurrentMediaTime");
        pthread_mutex_lock(&cvAckLock);cvAck.media=media?media():0;pthread_mutex_unlock(&cvAckLock);
        cvstep_link go=nil;
        int bound=cvstep_bound_ms();
        int out=bound && atomic_load_explicit(&cvStepDoneN,memory_order_acquire)<atomic_load_explicit(&cvStepIssued,memory_order_acquire);
        /* v185: a sample still out (an earlier step stalled) may be what keeps the chain from parking: wait the bound, not 5 s */
        for(uint64_t until=cvStepT0+(out&&bound<5000?(uint64_t)bound*1000000ull:5000000000ull);!go;){
            uint32_t gen=atomic_load_explicit(&cvStepParkGen,memory_order_acquire);
            go=cvstep_park_take();
            if(go || cvstep_host_ns()>=until)break;
            cvstep_wait(&cvStepParkGen,gen,50,0);
        }
        if(!go){cvstep_ack(r,out?6:3);continue;}
        cvStepComposed0=cvstep_composed();cvStepEmpty=0;
        atomic_store_explicit(&cvStepActiveIssue,atomic_fetch_add_explicit(&cvStepIssued,1,memory_order_acq_rel)+1,memory_order_release);
        atomic_store_explicit(&cvStepActive,r,memory_order_release);
        go();   /* performAfter:0 on the scene queue; its block calls cv_gca_frame_step_done() after the sample */
        uint64_t limit=bound?cvStepT0+(uint64_t)bound*1000000ull:0;
        while(atomic_load_explicit(&cvStepAckN,memory_order_acquire)!=r){
            if(limit && cvstep_host_ns()>=limit){   /* v185: the sample did not return in time: stalled, the clock moves */
                uint32_t want=r;
                if(atomic_compare_exchange_strong(&cvStepActive,&want,0))cvstep_ack(r,6);
                break;
            }
            cvstep_wait(&cvStepAckN,atomic_load_explicit(&cvStepAckN,memory_order_acquire),50,0);
        }
    }
    return NULL;
}
static const void *cvstep_map_page(const char *timePage,const char *suffix) {   /* raw Linux calls: a host path, as D251 */
    char path[340];
    if(!timePage || timePage[0]!='/' || strlen(timePage)>320)return NULL;
    snprintf(path,sizeof path,"%s%s",timePage,suffix);
    long fd=cvstep_sys(CVSTEP_NR_OPENAT,-100 /* AT_FDCWD */,(long)path,0 /* O_RDONLY */|02000000 /* O_CLOEXEC */|0100000 /* O_NOFOLLOW */,0);
    if(fd<0)return NULL;
    long st[16]={0};   /* Linux arm64 struct stat: st_mode at byte 16, st_size at byte 48 */
    const void *c=NULL;
    if(!cvstep_sys(CVSTEP_NR_FSTAT,fd,(long)st,0,0) && (((uint32_t *)st)[4]&0170000)==0100000 && st[6]>=4096){
        long m=cvstep_sys6(CVSTEP_NR_MMAP,0,4096,1 /* PROT_READ */,1 /* MAP_SHARED */,fd,0);
        if(m>0 && (unsigned long)m<(unsigned long)-4096L)c=(const void *)m;
    }
    cvstep_sys(CVSTEP_NR_CLOSE,fd,0,0,0);
    return c;
}
static const struct cvstepctl *cvstep_map_control(const char *timePage) {
    const struct cvstepctl *c=cvstep_map_page(timePage,".step");
    if(c && (c->magic!=0x43534c46u || c->version!=1))c=NULL;
    return c;
}
static int cvstep_on(void) {
    static _Atomic int on=-1;int v=atomic_load_explicit(&on,memory_order_acquire);
    if(__builtin_expect(v>=0,1))return v;
    static pthread_mutex_t once=PTHREAD_MUTEX_INITIALIZER;pthread_mutex_lock(&once);
    if((v=atomic_load(&on))<0){
        v=0;const char *path=getenv("FROSTLINE_FRAME_STEP");
        if(path && path[0]=='/'){
            const struct cvstepctl *ctl=cvstep_map_control(getenv("FROSTLINE_TIME_PAGE"));
            int fd=ctl?open(path,O_RDWR|O_CREAT|O_CLOEXEC|O_NOFOLLOW,0644):-1;
            if(fd>=0 && !ftruncate(fd,4096)){
                static const char zero[4096];
                memset(&cvAck,0,sizeof cvAck);cvAck.version=2;cvAck.magic=0x54534c46u;
                if(pwrite(fd,zero,sizeof zero,0)==(ssize_t)sizeof zero){
                    cvAckFD=fd;cvStepCtl=ctl;
                    atomic_store_explicit(&cvStepAckN,atomic_load_explicit(&ctl->req,memory_order_acquire),memory_order_release);
                    cvAck.ack=atomic_load(&cvStepAckN);
                    pthread_mutex_lock(&cvAckLock);cvack_publish_locked();pthread_mutex_unlock(&cvAckLock);
                    pthread_t th;
                    if(!pthread_create(&th,NULL,cvstep_thread,NULL)){pthread_detach(th);v=1;}
                    else {cvStepCtl=NULL;cvAckFD=-1;}
                }
            }
            if(fd>=0 && !v)close(fd);
            fprintf(stderr,"frostline-frame-step ack=%s control=%s on=%d\n",path,ctl?"mapped":"missing",v);
        }
        atomic_store_explicit(&on,v,memory_order_release);
    }
    pthread_mutex_unlock(&once);return v;
}
/* host_scene.m: hand the chain's next link here. 1 = parked (the step thread runs it on the next request), 0 = schedule as usual. */
__attribute__((visibility("default"))) int cv_gca_frame_step_park(void (^link)(void));
int cv_gca_frame_step_park(void (^link)(void)) {
    if(!cvstep_on() || !link)return 0;
    uint32_t parks=0;
    if(!cvstep_park_put(&cvStepCtl->take,link,&parks))return 0;
    pthread_mutex_lock(&cvAckLock);if(parks>cvAck.parks)cvAck.parks=parks;cvack_publish_locked();pthread_mutex_unlock(&cvAckLock);
    atomic_fetch_add_explicit(&cvStepParkGen,1,memory_order_release);cvstep_wake(&cvStepParkGen,0);
    return 1;
}
/* glass_ca.c (and this file): 1 while a take runs and the runner has not switched the glass grid off (control flags bit 0).
 * Review of #1136 (P2 5): the fixed hint/luma grid applies only in takes; live mode keeps the established cadence. */
__attribute__((visibility("default"))) int cv_gca_frame_step_grid(void);
int cv_gca_frame_step_grid(void) {
    if(!cvstep_on())return 0;
    const struct cvstepctl *s=cvStepCtl;
    return atomic_load_explicit(&s->take,memory_order_acquire) && !(atomic_load_explicit(&s->flags,memory_order_acquire)&1u);
}
/* lab 3 v181 input gate: control u64 gate_ns (runner: input may go out up to
 * this device time), u32 gate_seq (futex word); ack u32 gate_wait (this process: 1 while the injector waits).
 * MEASURED: a touch due at B_k and the app's display-link tick due at the same hold ran in either order (each wakes on its own
 * 5 ms re-check of the held clock), so a push started one step apart in two takes. While a take runs, the injector (same
 * image) sends an event only once the runner has opened the gate for the held time, which it does after the step is quiet:
 * the tick's work first, then the input, then the render, in every run. Live mode and between takes: one load, no wait. */
__attribute__((visibility("default"))) void cv_gca_frame_step_gate(void);
void cv_gca_frame_step_gate(void) {
    const struct cvstepctl *s=cvStepCtl;
    if(__builtin_expect(!s,1)||!atomic_load_explicit(&s->take,memory_order_acquire))return;
    uint64_t now=mach_absolute_time();   /* device time, held at B_k (Darling timebase 1/1 ns, the runner's B_k scale) */
    cvack_set(&cvAck.gateWait,1);
    while(atomic_load_explicit(&s->take,memory_order_acquire)){
        uint32_t seen=atomic_load_explicit(&s->gateSeq,memory_order_acquire);
        if(atomic_load_explicit(&s->gateNS,memory_order_acquire)>=now)break;
        cvstep_wait(&s->gateSeq,seen,50,1);   /* host time: the gate opens on the runner's clock, not the held one */
    }
    cvack_set(&cvAck.gateWait,0);
}
/* host_scene.m: the parked link's sample has returned (rendered, skipped or refused) */
__attribute__((visibility("default"))) void cv_gca_frame_step_done(void);
void cv_gca_frame_step_done(void) {
    if(__builtin_expect(!cvStepCtl,1))return;
    uint64_t n=atomic_fetch_add_explicit(&cvStepDoneN,1,memory_order_acq_rel)+1;   /* v185: this block's issue number (FIFO) */
    uint32_t r=atomic_load_explicit(&cvStepActive,memory_order_acquire);
    if(!r || n!=atomic_load_explicit(&cvStepActiveIssue,memory_order_acquire))return;   /* a stalled step's late sample: not this step's */
    if(!atomic_compare_exchange_strong(&cvStepActive,&r,0))return;   /* the bound acknowledged it first */
    cvstep_ack(r,cvstep_composed()!=cvStepComposed0?1:cvStepEmpty?2:5);
}
static int cvstep_rendering(void) {return atomic_load_explicit(&cvStepActive,memory_order_acquire)!=0;}
/* lab 3 v186 (DESIGN-lab3-v185-step-keyboard.md, addendum v186): a frame step's sample calls +[CATransaction synchronize]
 * (renderReservedRoot). MEASURED Pocketdex Search (tsamp, kill-switch take): at the stalled step the scene queue sat in
 * CA::Render::Context::wait_for_synchronize while the CA server thread and the app's main thread were idle, so the reply waits
 * for an app commit (keyboard bring-up) that only comes once device time moves: a deadlock with the held clock. While a take
 * renders, synchronize runs on one helper thread and the step waits for it at most FROSTLINE_FRAME_STEP_SYNC_BOUND ms of host
 * time (default 250); past that, the step renders what the server has applied at B_k (what a device shows until the held commit
 * lands). A synchronize still out is waited for, never issued twice. The ack's sync_bounded counts these steps. =0: as before.
 * Review of #1136 (P2 4): a helper that cannot start sets the ack's sync_unavailable, so the runner reports the unbounded call. */
static _Atomic uint32_t cvSyncReq,cvSyncDone;static void (*cvSyncImp)(id,SEL);
static void *cvsync_thread(void *unused) {
    (void)unused;pthread_setname_np("frostline.sync");
    for(;;){
        uint32_t q=atomic_load_explicit(&cvSyncReq,memory_order_acquire);
        if(q==atomic_load_explicit(&cvSyncDone,memory_order_acquire)){cvstep_wait(&cvSyncReq,q,1000,0);continue;}
        cvSyncImp(CATransaction.class,sel_registerName("synchronize"));
        atomic_store_explicit(&cvSyncDone,q,memory_order_release);cvstep_wake(&cvSyncDone,0);
    }
    return NULL;
}
static int cvstep_sync_bound_ms(void) {
    static int ms=-1;if(ms<0){const char *e=getenv("FROSTLINE_FRAME_STEP_SYNC_BOUND");ms=e&&*e?atoi(e):250;if(ms<0||ms>60000)ms=250;}
    return ms;
}
static int cvSyncThreadOK;
static void cvsync_start(void) {
    pthread_t th;cvSyncThreadOK=!pthread_create(&th,NULL,cvsync_thread,NULL);
    if(cvSyncThreadOK)pthread_detach(th);
    else {cvack_set(&cvAck.syncUnavailable,1);fprintf(stderr,"frostline-frame-step sync helper unavailable: synchronize is unbounded\n");}
}
static void cvstep_synchronize(void (*imp)(id,SEL)) {   /* synchronized, or bounded: the step renders the applied state */
    int ms=cvstep_sync_bound_ms();
    static pthread_once_t once=PTHREAD_ONCE_INIT;
    if(ms){cvSyncImp=imp;pthread_once(&once,cvsync_start);}
    if(!ms || !cvSyncThreadOK){imp(CATransaction.class,sel_registerName("synchronize"));return;}
    uint32_t q=atomic_load_explicit(&cvSyncReq,memory_order_acquire);
    if(q==atomic_load_explicit(&cvSyncDone,memory_order_acquire)){
        q++;atomic_store_explicit(&cvSyncReq,q,memory_order_release);cvstep_wake(&cvSyncReq,0);}
    for(uint64_t until=cvstep_host_ns()+(uint64_t)ms*1000000ull;;){
        uint32_t d=atomic_load_explicit(&cvSyncDone,memory_order_acquire);
        if(d==q)return;
        uint64_t now=cvstep_host_ns();
        if(now>=until)break;
        cvstep_wait(&cvSyncDone,d,(long)((until-now)/1000000ull)+1,0);
    }
    pthread_mutex_lock(&cvAckLock);uint32_t c=++cvAck.syncBounded;cvack_publish_locked();pthread_mutex_unlock(&cvAckLock);
    if(c<=8)fprintf(stderr,"frostline-frame-step sync-bounded n=%u ms=%d req=%u\n",c,ms,atomic_load(&cvStepCtl->req));
}
/* L4-0096 input boost. With damage pacing an idle display ticks once a period, so the first frame an input produces waits up to
 * a period (8 ms on average) for the next tick after the app's commit lands. The touch injector (same process, display.c) calls
 * cv_gca_input_boost() when it publishes a touch-down or key-down: for up to 250 ms, or until the first changed frame is
 * presented, the pacing clock samples every 2 ms, so the response is rendered within ~2 ms of its commit. Steady motion keeps the
 * one-period grid (the boost ends with the first changed frame). FROSTLINE_INPUT_BOOST=off disables it (A/B). */
static volatile uint64_t cvBoostUntilNS;static volatile int cvBoostOn=-1;static uint64_t cvBoosts,cvBoostHits;
__attribute__((visibility("default"))) void cv_gca_input_boost(void);
void cv_gca_input_boost(void) {
    if(cvBoostOn<0){const char *e=getenv("FROSTLINE_INPUT_BOOST");cvBoostOn=!(e && !strcmp(e,"off"));}
    if(!cvBoostOn)return;
    struct timespec t;if(clock_gettime(CLOCK_MONOTONIC,&t))return;
    cvBoostUntilNS=(uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec+250000000ull;cvBoosts++;
    cvQuietWake(1);   /* lab 3 v171 */
}
/* lab 2 C69: BackBoard's hit test for touch routing (display.c vs_hid_route). QuartzCore's own render-side hit test of DisplayHost's
 * output context, whose CALayerHosts host the app's scene layers, which host their own remote scenes (a view service's hosted
 * scene): CARenderContextHitTest descends into them, CARenderLayerGetContextId names the hit layer's context and
 * CARenderContextGetProcessId its client. MEASURED t25: a point in SafariViewService's sheet answers the service's scene window
 * context and pid; a point outside it answers the app's context. (-[CAWindowServerDisplay contextIdAtPosition:] answers 0 here:
 * DisplayHost renders its own context, it orders none on the display.) Injector thread and the AX hit server thread (lab 3 v134).
 * Returns 0 with *context set. */
static void *cvHitImage;static uint32_t cvHitOwnedContext;
__attribute__((visibility("default"))) int cv_gca_hit_test(double x,double y,uint32_t *context,int *pid);
int cv_gca_hit_test(double x,double y,uint32_t *context,int *pid) {
    if(!context||!pid)return EINVAL;
    *context=0;*pid=0;
    if(!cvHitImage||!cvHitOwnedContext)return ENODEV;
    static void *(*byId)(uint32_t);static void (*rel)(void *);static void (*lk)(void *),(*ulk)(void *);
    static void *(*hit)(void *,CGPoint,uint32_t);static uint32_t (*layerCtx)(void *);static int (*ctxPid)(void *);static int looked;
    /* lab 3 v134: also called from the AX hit server thread (below), so the lookups are published once, not raced */
    static pthread_mutex_t lookLock=PTHREAD_MUTEX_INITIALIZER;
    if(!__atomic_load_n(&looked,__ATOMIC_ACQUIRE)){pthread_mutex_lock(&lookLock);
        if(!looked){*(void **)&byId=dlsym(cvHitImage,"CARenderContextById");*(void **)&rel=dlsym(cvHitImage,"CARenderRelease");
        *(void **)&lk=dlsym(cvHitImage,"CARenderContextLock");*(void **)&ulk=dlsym(cvHitImage,"CARenderContextUnlock");
        *(void **)&hit=dlsym(cvHitImage,"CARenderContextHitTest");*(void **)&layerCtx=dlsym(cvHitImage,"CARenderLayerGetContextId");
        *(void **)&ctxPid=dlsym(cvHitImage,"CARenderContextGetProcessId");__atomic_store_n(&looked,1,__ATOMIC_RELEASE);}
        pthread_mutex_unlock(&lookLock);}
    if(!byId||!rel||!lk||!ulk||!hit||!layerCtx||!ctxPid)return ENOSYS;
    void *root=byId(cvHitOwnedContext);uint32_t c=0;
    if(!root)return ESRCH;
    lk(root);void *layer=hit(root,CGPointMake(x,y),0);c=layer?layerCtx(layer):0;ulk(root);rel(root);
    if(!c||c==cvHitOwnedContext)return ENOENT;
    void *hc=byId(c);if(hc){*pid=ctxPid(hc);rel(hc);}
    *context=c;return 0;
}
/* lab 3 v134: backboardd's "context id at a display point" for the system-wide AX server. XCTest's isHittable is the app's AX
 * visible point, which hit-tests through AXRuntime _AXUIElementCopyElementAtPositionWithParams: it asks the system-wide server
 * for attribute 91507 ([AXValue point, display id], display points) and hands the answer to the app. With a context id the app
 * (UIAccessibility __copyElementAtPositionCallback) picks that window and converts the point itself; with none it falls back to
 * +[UIWindow _findWithDisplayPoint:], which takes display PIXELS. At 1x points are pixels, so the fallback was right by luck;
 * at 3x every point outside the main window (keyboard, accessory bar) landed in the main window and the element's visible point
 * was {-1,-1}: 27/27 hittable at 1x, 0/27 at 3x (MEASURED lab 3 v133, Runestone). The system-wide server is a separate process
 * (app-runner/ax_systemwide.m), so DisplayHost serves this hit test (the one touch routing uses) on a Unix stream socket:
 * LINUX_DISPLAY_AX_HIT_SOCKET (default /frames/.fl-ax-hit), request {magic, seq, x, y} (display points), answer {magic, seq,
 * rc, context, pid, 0}; rc is cv_gca_hit_test's (0 = context set); #2606 adds the context-orientation request below. Its own
 * thread, up to 8 clients. LINUX_DISPLAY_AX_HIT=0 = off.
 * Logged: `frostline-axhit` lines (point, rc, context, pid), bounded. */
#define CV_AXHIT_MAGIC 0x54484146u   /* "FAHT" */
struct cv_axhit_req{uint32_t magic,seq;double x,y;};
struct cv_axhit_ans{uint32_t magic,seq;int32_t rc;uint32_t context;int32_t pid;int32_t orientation;};
static unsigned long long cvAxHitN,cvAxCtxN;
/* #2606: the orientation a context is drawn at, for the system-wide AX server's hosted conversions (ax_systemwide.m 91503..91506):
 * on iOS backboardd answers them with the context's layer transform, so a landscape app's frames reach XCTest in DISPLAY space and
 * XCTest turns them into interface space with the app's interface orientation (MEASURED 12-11 on the Mac simulator: the landscapeLeft
 * canvas pinch rect {{99.33, 297}, {252, 280}}). Request {CV_AXCTX_MAGIC, seq, x = the context id, y = 0} on the same socket;
 * answer {magic, seq, rc, context, 0, orientation}: rc 0 and the bound composition's interface orientation for a context it draws
 * inside the rotated scene layer (or its status-bar twin), 1 for one it hosts on the unrotated panel (cvPanelBound) or in an
 * unrotated composition, ENOENT for a context it does not host (the AX server keeps the identity). Before, every conversion was
 * the identity and interface frames went out as display frames, so a landscape pinch was clipped to the portrait display
 * (pinch 1.58 and a leftover rotation of 0.74 rad, #2606) and the AX hit server had to guess interface points (parityfix-B r14). */
#define CV_AXCTX_MAGIC 0x43484146u   /* "FAHC" */
static uint32_t cvHostedBuilt[CVGCAOwnedPortraitMaxLayers];static NSUInteger cvHostedBuiltN;static int cvHostedBuiltOrient=1;
static uint32_t cvHostedBound[CVGCAOwnedPortraitMaxLayers];static NSUInteger cvHostedBoundN;static int cvHostedBoundOrient=1;
static double cvHostedBuiltLevel[CVGCAOwnedPortraitMaxLayers],cvHostedBoundLevel[CVGCAOwnedPortraitMaxLayers];
static int cv_gca_context_orientation(uint32_t context,int *orientation);   /* defined with cvPanelBound */
/* SEC-2618 F1: the whole request or answer within CV_AXHIT_DEADLINE_MS, else the client is closed. The server is one thread for
 * every client: a blocking recv on a client that sent part of a request (or a send to one that never reads its answers) held it,
 * and with it every hosted conversion XCTest asks (MEASURED by the review on the extracted loop). poll with the time left, as
 * the AX server's side does (ax_systemwide.m fl_axhit_io); DisplayHost answers in microseconds. Clients are served one after
 * another, so stalls add up: 7 other clients x (request + answer) x 50 ms stays under the AX server's 1 s patience (SEC-2618
 * delta R1; 250 ms let 4-7 stalling clients push a good one past it). The clock starts once the request is readable, so load does
 * not count: 0 of 7,500 asks closed with 32 and 64 busy processes on 16 CPUs (MEASURED 12-11 on the host, the extracted loop). */
#define CV_AXHIT_DEADLINE_MS 50
static int cv_axhit_io(int fd,void *buf,size_t len,int out){
    size_t done=0;char *b=buf;struct timespec t0,t;clock_gettime(CLOCK_MONOTONIC,&t0);
    while(done<len){
        clock_gettime(CLOCK_MONOTONIC,&t);
        long left=CV_AXHIT_DEADLINE_MS-(long)((t.tv_sec-t0.tv_sec)*1000+(t.tv_nsec-t0.tv_nsec)/1000000);
        if(left<=0)return -1;
        struct pollfd p={.fd=fd,.events=out?POLLOUT:POLLIN};
        int pr=poll(&p,1,(int)left);
        if(pr<0&&errno==EINTR)continue;
        if(pr<=0)return -1;
        ssize_t r=out?send(fd,b+done,len-done,0):recv(fd,b+done,len-done,0);
        if(r>0){done+=(size_t)r;continue;}
        if(r<0&&errno==EINTR)continue;
        return -1;}
    return 0;
}
static void *cv_axhit_main(void *arg){
    int lfd=(int)(intptr_t)arg,cl[8],n=0;
    for(;;){
        struct pollfd p[9];p[0]=(struct pollfd){.fd=lfd,.events=POLLIN};
        for(int i=0;i<n;i++)p[i+1]=(struct pollfd){.fd=cl[i],.events=POLLIN};
        if(poll(p,(nfds_t)n+1,-1)<0){if(errno==EINTR)continue;fprintf(stderr,"frostline-axhit poll errno=%d (stopped)\n",errno);return NULL;}
        int keep[8],k=0;
        for(int i=0;i<n;i++){
            if(!p[i+1].revents){keep[k++]=cl[i];continue;}
            struct cv_axhit_req q;
            if(cv_axhit_io(cl[i],&q,sizeof q,0)||(q.magic!=CV_AXHIT_MAGIC&&q.magic!=CV_AXCTX_MAGIC)){close(cl[i]);continue;}
            if(q.magic==CV_AXCTX_MAGIC){   /* #2606: the orientation a context is drawn at */
                struct cv_axhit_ans a={.magic=CV_AXCTX_MAGIC,.seq=q.seq,.orientation=1};
                uint32_t ctx=fl_axctx_request_context(q.x,q.y);
                a.rc=ctx?cv_gca_context_orientation(ctx,&a.orientation):EINVAL;a.context=ctx;
                unsigned long long m=__atomic_add_fetch(&cvAxCtxN,1,__ATOMIC_RELAXED);
                if(fl_log_due(m))fprintf(stderr,"frostline-axctx n=%llu context=%u rc=%d orientation=%d\n",m,ctx,a.rc,a.orientation);
                if(cv_axhit_io(cl[i],&a,sizeof a,1)){close(cl[i]);continue;}
                keep[k++]=cl[i];continue;
            }
            struct cv_axhit_ans a={.magic=CV_AXHIT_MAGIC,.seq=q.seq};uint32_t c=0;int pid=0;
            a.rc=isfinite(q.x)&&isfinite(q.y)?cv_gca_hit_test(q.x,q.y,&c,&pid):EINVAL;
            a.context=c;a.pid=pid;
            unsigned long long m=__atomic_add_fetch(&cvAxHitN,1,__ATOMIC_RELAXED);
            if(fl_log_due(m))fprintf(stderr,"frostline-axhit n=%llu x=%.1f y=%.1f rc=%d context=%u pid=%d\n",m,q.x,q.y,a.rc,c,pid);
            if(cv_axhit_io(cl[i],&a,sizeof a,1)){close(cl[i]);continue;}
            keep[k++]=cl[i];
        }
        memcpy(cl,keep,sizeof(int)*(size_t)k);n=k;
        if(p[0].revents&POLLIN){int c=accept(lfd,NULL,NULL);
            if(c>=0){if(n<8)cl[n++]=c;else close(c);}
            else if(errno!=EINTR&&errno!=EAGAIN)fprintf(stderr,"frostline-axhit accept errno=%d\n",errno);}
    }
}
static void cv_axhit_start_once(void){
    const char *on=getenv("LINUX_DISPLAY_AX_HIT");
    if(on&&!strcmp(on,"0")){fprintf(stderr,"frostline-axhit off\n");return;}
    const char *path=getenv("LINUX_DISPLAY_AX_HIT_SOCKET");if(!path||!*path)path="/frames/.fl-ax-hit";
    struct sockaddr_un a;memset(&a,0,sizeof a);a.sun_family=AF_UNIX;a.sun_len=sizeof a;
    if(strlen(path)>=sizeof a.sun_path){fprintf(stderr,"frostline-axhit path-too-long\n");return;}
    strcpy(a.sun_path,path);unlink(path);
    int fd=socket(AF_UNIX,SOCK_STREAM,0);
    if(fd<0||bind(fd,(struct sockaddr *)&a,sizeof a)||listen(fd,8)){int e=errno;if(fd>=0)close(fd);
        fprintf(stderr,"frostline-axhit listen-failed path=%s errno=%d\n",path,e);return;}
    fcntl(fd,F_SETFD,FD_CLOEXEC);chmod(path,0600);
    pthread_t th;int rc=pthread_create(&th,NULL,cv_axhit_main,(void *)(intptr_t)fd);
    if(rc){close(fd);unlink(path);fprintf(stderr,"frostline-axhit thread-failed rc=%d\n",rc);return;}
    pthread_detach(th);fprintf(stderr,"frostline-axhit listening path=%s\n",path);
}
static void cv_axhit_start(void){static pthread_once_t once=PTHREAD_ONCE_INIT;pthread_once(&once,cv_axhit_start_once);}
/* lab 2 t116: where a touch lands inside the hosted context it hit, as backboardd delivers it (the window server's point in that
 * context). A scene-based view service (SafariViewService, the document picker) has screen-sized windows, so the display point is
 * already its own; a remote view controller's _UIHostedWindow (a custom keyboard extension, a legacy view service) is the size of
 * the host's _UIRemoteView and starts at its own (0,0), so UIKit there hit-tested the display point outside the window and the
 * touch reached no view (MEASURED t116, Scribe's keyboard: -[_UIHostedWindow hitTest:] got (240,658) in a 402x270 window ->
 * nil; the same tap moved by the remote view's origin hit English.KeyboardKey and typed). QuartzCore exports no point
 * conversion on render contexts, so the offset comes from its own hit test: (1) if the display point already hits the same
 * layer inside the hosted context, the offset is 0 (every screen-sized service, unchanged); (2) else the hosted context's
 * top-left on the display is found by bisection along the touch's row and column (the first point that still hits that
 * context), and the offset is kept only if the moved point hits that same layer inside the hosted context. Translation only
 * (no scaled or rotated hosts). Returns 0 with *dx/*dy to add to display points; ENOENT = not verified (keep 0). Injector thread
 * only. LINUX_DISPLAY_HOSTED_TOUCH_OFFSET=0 = off. */
__attribute__((visibility("default"))) int cv_gca_hit_offset(double x,double y,uint32_t context,double *dx,double *dy);
int cv_gca_hit_offset(double x,double y,uint32_t context,double *dx,double *dy) {
    if(!dx||!dy||!context)return EINVAL;
    *dx=0;*dy=0;
    static int off=-1;if(off<0){const char *e=getenv("LINUX_DISPLAY_HOSTED_TOUCH_OFFSET");off=e&&!strcmp(e,"0");}
    if(off)return ENOTSUP;
    if(!cvHitImage||!cvHitOwnedContext)return ENODEV;
    static void *(*byId)(uint32_t);static void (*rel)(void *);static void (*lk)(void *),(*ulk)(void *);
    static void *(*hit)(void *,CGPoint,uint32_t);static uint32_t (*layerCtx)(void *);static int looked;
    if(!looked){looked=1;*(void **)&byId=dlsym(cvHitImage,"CARenderContextById");*(void **)&rel=dlsym(cvHitImage,"CARenderRelease");
        *(void **)&lk=dlsym(cvHitImage,"CARenderContextLock");*(void **)&ulk=dlsym(cvHitImage,"CARenderContextUnlock");
        *(void **)&hit=dlsym(cvHitImage,"CARenderContextHitTest");*(void **)&layerCtx=dlsym(cvHitImage,"CARenderLayerGetContextId");}
    if(!byId||!rel||!lk||!ulk||!hit||!layerCtx)return ENOSYS;
    void *root=byId(cvHitOwnedContext);if(!root)return ESRCH;
    void *hc=byId(context);if(!hc){rel(root);return ESRCH;}
    /* the layer the display point hits, and the context of the layer at any display point (pointers compared, never dereferenced) */
    #define CV_ROOT_HIT(px,py,out_layer,out_ctx) do{lk(root);void *l_=hit(root,CGPointMake((px),(py)),0);(out_ctx)=l_?layerCtx(l_):0;(out_layer)=l_;ulk(root);}while(0)
    #define CV_HOSTED_HIT(px,py,out_layer) do{lk(hc);(out_layer)=hit(hc,CGPointMake((px),(py)),0);ulk(hc);}while(0)
    void *target=NULL,*local=NULL;uint32_t c=0;int e=ENOENT;
    CV_ROOT_HIT(x,y,target,c);
    if(!target||c!=context){e=ESTALE;goto done;}
    CV_HOSTED_HIT(x,y,local);
    if(local==target){e=0;goto done;}   /* (1) the display point is the context's own point */
    {   /* (2) bisection: lo is outside the context, hi inside; 16 halvings of <= 4096 pt is < 1/16 pt */
        double top=y,left=x;void *l;uint32_t lc;
        CV_ROOT_HIT(x,0,l,lc);
        if(lc==context)top=0;
        else{double lo=0,hi=y;for(int k=0;k<16;k++){double m=(lo+hi)/2;CV_ROOT_HIT(x,m,l,lc);if(lc==context)hi=m;else lo=m;}top=hi;}
        CV_ROOT_HIT(0,y,l,lc);
        if(lc==context)left=0;
        else{double lo=0,hi=x;for(int k=0;k<16;k++){double m=(lo+hi)/2;CV_ROOT_HIT(m,y,l,lc);if(lc==context)hi=m;else lo=m;}left=hi;}
        /* the edge lands within 1/16 pt above the true origin's pixel: snap to 1/8 pt (UIKit frames are pixel or half-pixel aligned) */
        top=floor(top*8+0.5)/8;left=floor(left*8+0.5)/8;
        const double cand[3][2]={{left,top},{0,top},{left,0}};
        for(int k=0;k<3;k++){
            if(cand[k][0]==0&&cand[k][1]==0)continue;
            CV_HOSTED_HIT(x-cand[k][0],y-cand[k][1],local);
            if(local==target){*dx=-cand[k][0];*dy=-cand[k][1];e=0;break;}
        }
        static int rows;
        if(rows++<64)fprintf(stderr,"linux-display hosted-touch-offset context=%u x=%.1f y=%.1f origin=%.3f,%.3f dx=%.3f dy=%.3f verified=%d\n",
                             context,x,y,left,top,*dx,*dy,e==0);
    }
done:
    #undef CV_ROOT_HIT
    #undef CV_HOSTED_HIT
    rel(hc);rel(root);
    return e;
}
/* lab 3 v176: the delay for one scene chain. quiet: that chain's own sleeping flag (NULL: a chain that cannot be kicked, which
 * never sleeps). The flag is cleared on entry (the chain is awake now) and set, with cvQuietChains, before the generation check,
 * so a wake between the tick and this point is seen here or kicks this chain. */
__attribute__((visibility("default"))) double cv_gca_pacing_next_delay_q(_Atomic int *quiet);
double cv_gca_pacing_next_delay_s(void) {return cv_gca_pacing_next_delay_q(NULL);}
double cv_gca_pacing_next_delay_q(_Atomic int *quiet) {
    cv_gca_pacing_quiet_clear(quiet);
    if(!cvPace.active || !cvPace.periodNS)return -1;
    uint64_t now=nowNS(),P=cvPace.periodNS;
    if(cvBoostUntilNS && now<cvBoostUntilNS)return 0.002;   /* L4-0096 */
    const _Atomic int *armed=atomic_load(&cvFramesArmed);
    if(quiet && cvQuietReady && cvPace.calm && atomic_load(&cvQuietKick) && armed && atomic_load(armed)){   /* lab 3 v171 quiet tick */
        atomic_store(quiet,1);atomic_fetch_add(&cvQuietChains,1);
        if(atomic_load(&cvWakeGen)==cvPace.calmGen && now>=cvInputUntilNS && !(cvBoostUntilNS && now<cvBoostUntilNS)){
            uint64_t beat=cvPace.lastRenderStartNS+(cvPace.beatNS?cvPace.beatNS:1000000000ull);   /* lab 3 v175: the rest beat too */
            double d=beat>now?(double)(beat-now)/1e9:0;
            if(cvclk.on && cvclk.next<1e300){double a=cvclk.next-cvclk.mediaTime();if(a<d)d=a;}
            {uint64_t o=cvbl_owed;if(o){double a=o>now?(double)(o-now)/1e9:0;if(a<d)d=a;}}   /* a picture is owed to the app (sw_backdrop_luma.h) */
            if(d<(double)P/1e9)d=(double)P/1e9;   /* never sooner than the every-period clock */
            atomic_fetch_add(&cvQuietEnters,1);
            return d;}
        cv_gca_pacing_quiet_clear(quiet);cvPace.calm=0;
    }
    if(cvPace.grid && cvPace.gridNS){uint64_t next=cvPace.gridNS+P;   /* L4-0094 */
        if(!cvPace.lastTickRendered && cvPace.holdUntilNS>now && now>=cvInputUntilNS)return (double)(cvPace.holdUntilNS-now)/1e9;
        if(!cvPace.lastTickRendered && now-cvPace.lastDamageNS<150000000ull)return (double)(P/4)/1e9;
        return next>now?(double)(next-now)/1e9:0;}
    if(cvPace.lastTickRendered){uint64_t el=now-cvPace.lastRenderStartNS;return el>=P?0:(double)(P-el)/1e9;}
    if(cvPace.holdUntilNS>now && now>=cvInputUntilNS)return (double)(cvPace.holdUntilNS-now)/1e9;   /* L4-0071: no polling inside a no-op hold (canon4.12: never inside the input window) */
    if(now-cvPace.lastDamageNS<150000000ull)return (double)(P/4)/1e9;
    return (double)P/1e9;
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
/* lab 3 v126: `frostline screenshot --native` asks for one render of the current root at N (1..3, default the apps' scale) into a
 * 402N x 874N buffer, so a screenshot can be compared with Apple's @3x captures. The CLI writes /frames/frostline-native-shot.req
 * ("<seq> <scale>"); the render lane answers frostline-native-shot-<seq>.bgra (rows top-down, BGRA, 4N*402 bytes each) and
 * frostline-native-shot-<seq>.json. The request file is looked at no more than every 100 ms; the presented frame, the
 * framebuffer and recordings are not touched (the next presented frame is a full render, so damage tracking restarts). */
#define CV_NATIVE_REQ "/frames/frostline-native-shot.req"
static int cvNativeWanted;   /* cvNativeCheckNS: above (cv_gca_pacing_wake clears it) */
static int cvNativeRequested(void) {
    struct timespec ts;clock_gettime(CLOCK_MONOTONIC,&ts);uint64_t n=(uint64_t)ts.tv_sec*1000000000ull+(uint64_t)ts.tv_nsec;
    if(n-__atomic_load_n(&cvNativeCheckNS,__ATOMIC_SEQ_CST)<100000000ull)return cvNativeWanted;
    __atomic_store_n(&cvNativeCheckNS,n,__ATOMIC_SEQ_CST);cvNativeWanted=!access(CV_NATIVE_REQ,F_OK);return cvNativeWanted;
}
/* lab 2 t130: `frostline record --native` (native-scale recorder). While /frames/frostline-native-record exists ("<scale> [dir]",
 * scale 1..3, 0 = the apps' scale, dir default /frames), every presented frame is also rendered at the native scale right after its
 * copy (the same render as screenshot --native, about 1.1-1.5 ms at 3x) and appended to DIR/native-rec.raw (BGRA, rows top-down,
 * W*N x H*N, back to back); DIR/native-rec.idx gets a header line and one line per frame: "<present count> <present_ns>
 * <render_media> <render_ms> <write_ms> <ok>". Removing the switch file ends the take: "end frames=<n> failed=<n>" is written
 * and DIR/native-rec.done appears. The switch is looked at no more than every 100 ms of the device clock; a recording frame
 * makes the next presented frame a full render, as a native shot does. Present counts with no native line are missed frames. */
#define CV_NATIVE_REC "/frames/frostline-native-record"
static int cvNRecOn,cvNRecRaw=-1,cvNRecIdx=-1;static unsigned cvNRecScale;
static uint64_t cvNRecFrames,cvNRecFailed;static char cvNRecDir[256];
static void cvNRecClose(void) {
    if(cvNRecIdx>=0){dprintf(cvNRecIdx,"end frames=%llu failed=%llu\n",(unsigned long long)cvNRecFrames,(unsigned long long)cvNRecFailed);close(cvNRecIdx);}
    if(cvNRecRaw>=0)close(cvNRecRaw);
    if(cvNRecIdx>=0){char p[300];snprintf(p,sizeof(p),"%s/native-rec.done",cvNRecDir);int d=open(p,O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC,0644);if(d>=0)close(d);}
    fprintf(stderr,"frostline-native-record stop frames=%llu failed=%llu dir=%s\n",(unsigned long long)cvNRecFrames,(unsigned long long)cvNRecFailed,cvNRecDir);
    cvNRecRaw=cvNRecIdx=-1;cvNRecOn=0;
}
static int cvNativeRecording(void) {
    struct timespec ts;clock_gettime(CLOCK_MONOTONIC,&ts);uint64_t n=(uint64_t)ts.tv_sec*1000000000ull+(uint64_t)ts.tv_nsec;
    if(n-__atomic_load_n(&cvNRecCheckNS,__ATOMIC_SEQ_CST)<100000000ull)return cvNRecOn;
    __atomic_store_n(&cvNRecCheckNS,n,__ATOMIC_SEQ_CST);
    char req[300]={0};int fd=open(CV_NATIVE_REC,O_RDONLY|O_CLOEXEC);
    if(fd<0){if(cvNRecOn)cvNRecClose();return 0;}
    if(cvNRecOn){close(fd);return 1;}
    ssize_t k=read(fd,req,sizeof(req)-1);close(fd);if(k>0)req[k]=0;
    unsigned sc=0;char dir[256]="/frames";if(sscanf(req,"%u %255s",&sc,dir)<1)sc=0;
    if(sc>3)sc=3;snprintf(cvNRecDir,sizeof(cvNRecDir),"%s",dir);cvNRecScale=sc;cvNRecFrames=cvNRecFailed=0;
    char p[300];snprintf(p,sizeof(p),"%s/native-rec.done",cvNRecDir);unlink(p);
    snprintf(p,sizeof(p),"%s/native-rec.raw",cvNRecDir);cvNRecRaw=open(p,O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC,0644);
    snprintf(p,sizeof(p),"%s/native-rec.idx",cvNRecDir);cvNRecIdx=open(p,O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC,0644);
    if(cvNRecRaw<0 || cvNRecIdx<0){fprintf(stderr,"frostline-native-record cannot open %s errno=%d\n",cvNRecDir,errno);
        if(cvNRecRaw>=0)close(cvNRecRaw);if(cvNRecIdx>=0)close(cvNRecIdx);cvNRecRaw=cvNRecIdx=-1;cvNRecOn=0;
        unlink(CV_NATIVE_REC);return 0;}
    cvNRecOn=1;fprintf(stderr,"frostline-native-record start scale=%u dir=%s\n",sc,cvNRecDir);
    return 1;
}
@implementation CVGenuineCAOutput {
    CVCAAPI _api; CVRenderDisplayLayer _renderDisplayLayer;
    void *_image; const void *_base;
    CVWindowServer *_server; CVVirtualDisplay *_display; CVCAContext *_context;
    CVRenderBuffer _buffer; mach_port_t _port; NSMutableData *_nativeRecRows;   /* lab 2 t130 */
    uint32_t _width,_height;         /* the picture's: of the lit screen, on a phone with one screen the framebuffer's (takeBuffer:) */
    uint32_t _lentWidth,_lentHeight; /* the framebuffer's and the virtual display's */
    NSDictionary *_geometry; NSData *_previous; NSMutableData *_previousStore;
    CALayer *_root; BOOL _busy; NSMutableData *_rgbaScratch;
    BOOL _firstHostedAttempted,_firstHostedCalling,_firstHostedPending,_firstHostedReadbackPending;
    CVSceneLayerRecord _firstHostedRecord; CALayer *_firstHostedRoot;
    /* lab 2 C42: the first frame's whole ordered layer set (records[0] stays _firstHostedRecord for the single-layer lanes) */
    CVSceneLayerRecord _firstHostedRecords[CVGCAOwnedPortraitMaxLayers]; NSUInteger _firstHostedCount;
    BOOL _nextHostedReady,_nextHostedCalling,_nextHostedReadbackPending;
    struct cv_provider_resource _hostedResource;
    BOOL _hostedFirstSucceeded,_currentMode,_currentCalling,_currentRetired,_currentReadbackPending;
    CVSceneLayerRecord _currentRecord; CALayer *_currentRoot,*_currentPendingRoot;
    CALayer *_portraitPreviousRoot; /* Retain old root on admitted failure. */
    BOOL _portraitMode,_portraitBound;
    uint64_t _portraitEpoch; NSUInteger _portraitCount; int64_t _portraitOrientation;   /* lab 2 C98 */
    CVGCAOwnedPortraitLayer _portraitRecords[CVGCAOwnedPortraitMaxLayers];
    uint64_t _generation; audit_token_t _child;
    /* L4-0027 frame pacing: pinned 23F77 render-context seed exports */
    void *(*_pcById)(uint32_t); uint32_t (*_pcChanged)(void *); uint32_t (*_pcCommit)(void *); void (*_pcRelease)(void *);
    BOOL _pcReady; uint64_t _pcSeedHash,_pcPendingHash; int _pcSettle; uint64_t _pcLastRenderNS,_pcStatNS;
    unsigned _pcNoop; uint64_t _pcNoopHolds;   /* L4-0071 */
    BOOL _pcRestEqual,_pcFullRender; uint64_t _pcRestBeats;   /* lab 3 v175: the last render proved the screen still; heartbeats not taken */
    uint64_t _pcTicks,_pcSkips,_pcRenders,_pcCopies,_pcCommits,_pcRenderNS,_pcMaxRenderNS;
    uint32_t _pcLastCommit[CVGCAOwnedPortraitMaxLayers+1],_pcLastId[CVGCAOwnedPortraitMaxLayers+1];
    BOOL _rearmed;   /* lab 4 L4-0141: reset for the provider's next app child; the owned context and buffer are kept */
    uint32_t _appScale;   /* lab 3 v126: the virtual display is _width*_appScale x _height*_appScale px; root/buffer stay 1x */
    CVRenderBuffer _nativeBuffer;   /* lab 3 v126: screenshot --native (one Nx render on request) */
}
- (instancetype)initWithPinnedQuartzCore:(NSString *)path width:(uint32_t)w
                                 height:(uint32_t)h error:(NSError **)error {
    self=[super init];if(!self)return nil;
    if(!path.isAbsolutePath || !w || !h || w>4096 || h>4096 || getenv("CA_FORCE_LOCAL_SERVER")) {
        fail(error,EINVAL,@"Need bounded geometry and fresh provider without inherited local-server flag.");return nil;}
    if(!quartzCorePinned(fl_cached_path(path.fileSystemRepresentation),path)) {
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
static int cvIsStatusBar(uint32_t context);
- (BOOL)initializeImage:(NSString *)path width:(uint32_t)w height:(uint32_t)h error:(NSError **)error {
    _lentWidth=w;_lentHeight=h;_width=cvLitW(w);_height=cvLitH(h);
    _image=dlopen(path.fileSystemRepresentation,RTLD_NOW|RTLD_LOCAL);
    if(!_image)return fail(error,ENOENT,@"Pinned QuartzCore dlopen failed.");
    Dl_info origin={0};void *anchor=dlsym(_image,"CARenderServerStart");
    if(!anchor || !dladdr(anchor,&origin) ||
        !quartzCorePinned(fl_cached_image_at(origin.dli_fbase),readableImage(origin.dli_fname)))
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
    /* L4-0027: optional; pacing stays off when any of the four is not at its pinned 23F77 offset */
    *(void **)&_pcById=dlsym(_image,"CARenderContextById");*(void **)&_pcChanged=dlsym(_image,"CARenderContextGetChangedSeed");
    *(void **)&_pcCommit=dlsym(_image,"CARenderContextGetCommitSeed");*(void **)&_pcRelease=dlsym(_image,"CARenderRelease");
    _pcReady=atOptional((const void *)_pcById,_base,0xa7e08) && atOptional((const void *)_pcChanged,_base,0xa7e84) &&
        atOptional((const void *)_pcCommit,_base,0xa7e7c) && atOptional((const void *)_pcRelease,_base,0xa7d30);
    if(!_pcReady){atomic_store(&cvPacingRefused,1);   /* before the host's sample chain asks */
        fprintf(stderr,"frostline-pacing refused: a render context function is not at its place (this phone takes the clock of one without pacing, and every picture is drawn whole)\n");}
    /* lab 3 v171 quiet tick: the commit wake. CARenderNotificationAddObserver(name, object, callback, context) at its pinned
     * 23F77 offset (+0xa83f0: mov w4,#0; b CA::Render::add_observer); a NULL object observes every context. Refused: the
     * every-period clock stays. */
    if(_pcReady && cvPacingMode()==2 && cvQuietEnabled()){
        void (*addObs)(uint32_t,void *,void (*)(void *,void *,void *),void *)=dlsym(_image,"CARenderNotificationAddObserver");
        if(atOptional((const void *)addObs,_base,0xa83f0)){addObs(0,NULL,cvCommitObserved,NULL);cvQuietReady=1;}
        fprintf(stderr,"frostline-pacing quiet %s\n",cvQuietReady?"on (commit, input and /frames wakes)":"refused: no pinned CARenderNotificationAddObserver");
    }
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
    int fillError=cv18_install_fill();if(fillError)return fail(error,fillError,@"Pinned software fill adapter refused.");
    /* The patches behind `byPlace` ask for no UUID: they compare a few words at the default runtime's places. In a QuartzCore that has rows
     * (cached_images.h) other code lies there, and that its words differ would be luck, not a rule. So they are not tried on it; each comes
     * back when it finds its place by the UUID, as the others here do. */
    const BOOL byPlace=!fl_cached_image_at(_base);
    if(!byPlace)fprintf(stderr,"frostline-by-place skipped: this QuartzCore has rows, and raster pool, distance memo, secure display, card search and bar squares"
        " know only the default runtime's places\n");
    /* L4-0071: optional; a refused pin leaves the genuine dispatch_apply in place (logged, not fatal) */
    if(byPlace)(void)cvsw_install(_base);
    if(byPlace)(void)cvsdf_install(_base);   /* L4-0071: same policy */
    (void)cvhid_install(_base);   /* lab 2 C93: a refused pin leaves QuartzCore unchanged (logged, not fatal) */
    if(byPlace)(void)cvsec_install(_base);   /* lab 2 C94: same policy */
    (void)cvia_install(_base);   /* lab 2 t146: same policy */
    (void)cvsc_install(_base);   /* np1 r4: same policy */
    (void)cvbl_install(_base);cvbl_bar=cvIsStatusBar;   /* glass 12-16: same policy */
    (void)cvmin_install(_base);   /* sharp-1x: same policy (point sampled again) */
    (void)cvmin_cases_install(_base);   /* glass 12-16: same policy (downsampled captures drawn again) */
    (void)cvvb_install(_base);   /* glass-2 12-16: same policy (backdrop-aware vibrant layers drawn) */
    (void)cvop_install(_base);   /* same policy (the opacityPair filter's layers drawn) */
    {int de=cvdmg_install(_base,_image);if(de){cvdmg.mode=0;fprintf(stderr,"frostline-damage refused: %d (full renders)\n",de);}}   /* L4-0081 */
    {int ce=cvclk_install(_base,_image);if(ce){cvclk.on=0;fprintf(stderr,"frostline-animclock refused: %d (1 s fallback)\n",ce);}}   /* L4-0094 */
    if(cvclk.on)cvDemandInstall(_base);
    if(byPlace && cvDemand.installed && cvdmg.mode)cvBarGateInstall(_base);   /* needs the damage and the places */
    if(byPlace)cvcard_install(_base);
    if(_api.isRunning() || [(id)ws serverIfRunning])return fail(error,EBUSY,@"Existing CA owner refused.");
    if(!_api.start() || !_api.isRunning())return fail(error,EIO,@"Genuine receiver did not start.");
    _port=_api.serverPort(NULL);mach_port_type_t type=0;
    if(!MACH_PORT_VALID(_port) || mach_port_type(mach_task_self(),_port,&type) ||
        !(type&MACH_PORT_TYPE_SEND) || !(type&MACH_PORT_TYPE_RECEIVE))
        return fail(error,EPROTO,@"No genuine in-process receive/send endpoint.");
    _server=[(id)ws serverWithOptions:@{@"local":@YES}];
    if(!_server || _server.displays.count)return fail(error,EBUSY,@"Need empty genuine window server.");
    /* lab 3 v126 (screen scale phase 2): the virtual display is the screen apps see, 402N x 874N px; apps read its mode
     * (CADisplay) and MobileGestalt's main-screen-scale N, so UIScreen is 402 x 874 pt at scale N. This provider's own root,
     * render buffer and framebuffer stay w x h (1x): it renders its root with the identity transform, as before, and the
     * composite samples the apps' Nx backing stores down. */
    _appScale=fl_screen_app_scale();
    if(!_appScale)return fail(error,EINVAL,@"Malformed LINUX_DISPLAY_SCREEN_SCALE.");
    uint32_t dw=w*_appScale,dh=h*_appScale;
    int scaleError=cvds_install(_base);if(scaleError)return fail(error,scaleError,@"The display's scale function is not where this build has it.");
    _display=[(CVVirtualDisplay *)[vd alloc] initWithOptions:@{@"kCAVirtualDisplayWidth":@(dw),
        /* Pinned customer-build QuartzCore query_displays (0x17f00..0x1816c) makes only a display
         * named "LCD" main ("CAVirtualMainDisplay" only on internal builds); our display is created
         * with that name (app-h84-N-DNS-20261101T030823Z-a6c6a1: "defaultDisplay" left mainDisplay nil). */
        @"kCAVirtualDisplayHeight":@(dh),@"kCAVirtualDisplayName":@"LCD"}];
    if(!_display)return fail(error,ENODEV,@"No genuine virtual display.");
    _display.disablesUpdates=YES;[_server addDisplay:_display];
    cvHitImage=_image;   /* lab 2 C69 */
    CGRect bounds=[(id)_display bounds];CGSize native=[(id)_display nativeSize];
    CGFloat scale=[(id<CVGCAScale>)_display scale];uint32_t did=[(id)_display displayId];
    if(![_server.displays containsObject:_display] || ![_display.name isEqual:@"LCD"] ||
        !CGRectEqualToRect(bounds,CGRectMake(0,0,dw,dh)) ||
        /* Genuine -[CAWindowServerDisplay nativeSize] (QC 0x20ae64) returns the record's native-mode size,
         * {0,0} for this virtual display with no native mode (genuine-ca-20261101T025625Z-629ffc); bounds
         * (0x20ad8c) is the authoritative geometry. Accept only exactly that zero size or the requested size. */
        !(CGSizeEqualToSize(native,CGSizeMake(dw,dh)) || CGSizeEqualToSize(native,CGSizeZero)) ||
        scale!=1 || !did)return fail(error,ENODEV,[NSString stringWithFormat:
            @"Actual display getter geometry/scale/id refused; no synthetic replacement. actual: contained=%d name=%@ "
            @"bounds={%g,%g,%g,%g} nativeSize={%g,%g} scale=%g displayId=%u requested=%ux%u",
            (int)[_server.displays containsObject:_display],_display.name,bounds.origin.x,bounds.origin.y,
            bounds.size.width,bounds.size.height,native.width,native.height,(double)scale,did,dw,dh]);
    fprintf(stderr,"frostline-screen-scale app=%u display=%ux%u framebuffer=%ux%u\n",_appScale,dw,dh,w,h);
    _geometry=@{@"name":_display.name,@"display_id":@(did),@"width":@(w),@"height":@(h),@"app_scale":@(_appScale),
        @"native_size":@[@(native.width),@(native.height)],
        @"scale":@(scale),@"bounds":@[@(bounds.origin.x),@(bounds.origin.y),@(bounds.size.width),@(bounds.size.height)]};
    return YES;
}
- (BOOL)prepareOwnedOutput:(NSError **)error {
    if(_context && _buffer)return YES;
    _context=[(id)NSClassFromString(@"CAContext") remoteContextWithOptions:@{}];
    if(!_context || !_context.contextId)return fail(error,EIO,@"Host remote RegisterClient failed.");
    cvHitOwnedContext=_context.contextId;   /* lab 2 C69 */
    cv_axhit_start();   /* lab 3 v134: the system-wide AX server's context id at a point (91507) */
    return [self takeBuffer:error];
}
/* What QuartzCore draws into is as large as the lit screen, and no larger: a blur or a piece of glass reads its target beyond the
 * edge it lies on, and there the edge's own colour has to go on, not rows no layer draws (they stay black: a dark wedge beside
 * the keyboard on the smaller screen of a phone that folds). */
- (BOOL)takeBuffer:(NSError **)error {
    if(_buffer){CFRelease(_buffer);_buffer=NULL;}
    _width=cvLitW(_lentWidth);_height=cvLitH(_lentHeight);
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
    if(row==(size_t)_width*4)
        return [NSData dataWithBytesNoCopy:(void *)p length:(size_t)_width*_height*4 freeWhenDone:NO];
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
        !CGRectEqualToRect(bounds,CGRectMake(0,0,_lentWidth*_appScale,_lentHeight*_appScale)) || scale!=1 ||
        ![_display.name isEqual:_geometry[@"name"]] ||
        [(id)_display displayId]!=[_geometry[@"display_id"] unsignedIntValue]) {
        fail(error,ENOTSUP,@"Actual retained display must remain a finite origin-zero scale-one viewport.");return NO;}
    return YES;
}
/* lab 2 C42 (multi-layer scene composition): FrontBoard composes a scene's layers by window level, lowest first;
 * equal levels keep the client's received order (SpringBoard's layer host does the same: every FBSSceneLayer becomes
 * one CALayerHost in level order). Writes the composition order of count (<= max) records into order[]. Stable
 * insertion sort: no allocation, no Apple calls. */
static void cvLevelOrder(const double *levels,NSUInteger count,NSUInteger *order) {
    for(NSUInteger i=0;i<count;i++) {
        NSUInteger j=i;
        while(j>0 && levels[order[j-1]]>levels[i]) {order[j]=order[j-1];j--;}
        order[j]=i;
    }
}
/* p-landscape-keys: a retired current/owned lane is permanent (the display keeps its last frame), so say so once on stderr with
 * the reason; the rows that carry it are capped. */
static void cvLaneRetired(BOOL *retired,const char *lane,NSError *why) {
    if(!*retired)fprintf(stderr,"frostline-gca-lane retired lane=%s errno=%ld error=%s\n",lane,(long)why.code,
        why.localizedDescription.UTF8String?:"(none)");
    *retired=YES;
}
static void cvLogComposition(const char *lane,const uint32_t *ids,const double *levels,const NSUInteger *order,NSUInteger count) {
    static char last[512];char line[512];int n=snprintf(line,sizeof(line),"frostline-compose %s n=%lu",lane,(unsigned long)count);
    for(NSUInteger k=0;k<count && n>0 && n<(int)sizeof(line)-40;k++)
        n+=snprintf(line+n,sizeof(line)-n," %u@%g(#%lu)",ids[order[k]],levels[order[k]],(unsigned long)order[k]);
    if(strcmp(line,last)){strncpy(last,line,sizeof(last)-1);fprintf(stderr,"%s\n",line);}
}
/* lab 2 C42: transparent provider container with one genuine numeric host per actual CA-context scene layer, in
 * level order. Replaces the single-host first-frame root (and L2-SN-0001's base-window choice in host_scene.m). */
/* lab 2 C47: DisplayHost's system overlay (system_alert.m: SpringBoard-style alerts) is composed above every app window.
 * The weak default (no alert module linked) adds nothing. */
__attribute__((weak)) CALayer *cv_system_overlay_layer(void) {return nil;}
__attribute__((weak)) void cv_system_overlay_hold(int on) {(void)on;}
__attribute__((weak)) void cv_system_overlay_stand(CGSize screen,long orientation) {(void)screen;(void)orientation;}
static void cvAddSystemOverlay(CALayer *root,long orientation) {CALayer *overlay=cv_system_overlay_layer();if(!overlay)return;
    if(fl_screens(NULL))cv_system_overlay_stand(root.bounds.size,orientation);   /* the screen the root is made for, and how the app stands on it */
    [root addSublayer:overlay];}
/* The overlay lies over every scene layer, the status bar's (level 1000, LinuxUIObserver status_bar.m) and the keyboard's (1e7)
 * too: under a permission alert Apple's simulator dims the bar with the page (MEASURED on its pictures, iOS 26.5 23F77: white
 * writing 255 is 204 while the alert is up, as the page beside it, in two apps; under an app's own dim it stays 255). The squares
 * of the bar's page brightness see what lies below them only, so they measure the page and not the alert's dim. */
/* The keyboard window's context (UIWindowLevel 1e7, see above) is a window of the keyboard's own scene: UIKit turns its content to
 * the interface orientation inside the window (its own layer carries the quarter turn), and SpringBoard hosts it on the UNROTATED
 * panel. Inside the rotated scene layer it was turned twice: a landscape keyboard drew upside down at the panel's top edge
 * (MEASURED lab 3 r10, Moonlight: hiding this host removes the keyboard, so this loop draws it; hosting it on the unrotated root
 * draws it upright at the bottom of the landscape screen, as Apple's simulator does; the accessibility frames were right all
 * along). The glass hints of such a window are written unturned too (LinuxUIObserver scene_rotate.h gh_window_panel_hosted:
 * keep the band equal). */
/* The rule is screen_geometry.h fl_host_on_unrotated_panel (band, not ==: the exact level prints as 1e+07 with %g, see the log
 * line below). The contexts the bound composition hosts on the unrotated panel, for the touch injector (iohid_touch_injector.m): a
 * touch in such a context is delivered in display points, not in the rotated scene's space (screen_geometry.h
 * fl_synth_in_scene). Built with the tree (cvPanelBuilt, the current lane only), published when the tree is bound. */
static uint32_t cvPanelBuilt[CVGCAOwnedPortraitMaxLayers];static NSUInteger cvPanelBuiltN;
static uint32_t cvPanelBound[CVGCAOwnedPortraitMaxLayers];static NSUInteger cvPanelBoundN;
static pthread_mutex_t cvPanelLock=PTHREAD_MUTEX_INITIALIZER;
static void cvPanelPublishBuilt(void) {
    pthread_mutex_lock(&cvPanelLock);
    memcpy(cvPanelBound,cvPanelBuilt,sizeof(cvPanelBound));cvPanelBoundN=cvPanelBuiltN;
    memcpy(cvHostedBound,cvHostedBuilt,sizeof(cvHostedBound));cvHostedBoundN=cvHostedBuiltN;cvHostedBoundOrient=cvHostedBuiltOrient;
    memcpy(cvHostedBoundLevel,cvHostedBuiltLevel,sizeof(cvHostedBoundLevel));
    pthread_mutex_unlock(&cvPanelLock);
}
static int cv_gca_context_on_unrotated_panel_locked(uint32_t context) {
    int on=0;
    for(NSUInteger k=0;k<cvPanelBoundN&&!on;k++)on=context&&cvPanelBound[k]==context;
    return on;
}
__attribute__((visibility("default"))) int cv_gca_context_on_unrotated_panel(uint32_t context);
int cv_gca_context_on_unrotated_panel(uint32_t context) {
    pthread_mutex_lock(&cvPanelLock);
    int on=cv_gca_context_on_unrotated_panel_locked(context);
    pthread_mutex_unlock(&cvPanelLock);
    return on;
}
/* Whose windows IDS are, for the injector (its one thread): 0 = not known, -1 = the window is gone. NO when nobody can say. */
static BOOL cvWindowOwners(const uint32_t *ids,int *pids,NSUInteger n) {
    static void *(*byId)(uint32_t);static void (*rel)(void *);static int (*ctxPid)(void *);static int looked;
    if(!cvHitImage)return NO;
    if(!looked){looked=1;*(void **)&byId=dlsym(cvHitImage,"CARenderContextById");*(void **)&rel=dlsym(cvHitImage,"CARenderRelease");
        *(void **)&ctxPid=dlsym(cvHitImage,"CARenderContextGetProcessId");}
    if(!byId||!rel||!ctxPid)return NO;
    for(NSUInteger k=0;k<n;k++){void *c=byId(ids[k]);pids[k]=c?ctxPid(c):-1;if(c)rel(c);}
    return YES;
}
/* Whether the window a finger went down in is gone. One that is only hidden is not: it still gets the end of its touch. */
__attribute__((visibility("default"))) int cv_gca_window_gone(uint32_t context);
int cv_gca_window_gone(uint32_t context) {int pid=0;return cvWindowOwners(&context,&pid,1)&&pid==-1;}
/* The window an input plan for ASKED goes to now, for the injector: fl_input_window over what the bound tree hosts.
 * PID is the app that holds the input lease; 0 = it has no window on the screen. */
__attribute__((visibility("default"))) uint32_t cv_gca_input_window(uint32_t asked,long pid);
uint32_t cv_gca_input_window(uint32_t asked,long pid) {
    uint32_t ids[CVGCAOwnedPortraitMaxLayers];int pids[CVGCAOwnedPortraitMaxLayers];double levels[CVGCAOwnedPortraitMaxLayers];NSUInteger n;
    pthread_mutex_lock(&cvPanelLock);
    n=cvHostedBoundN;memcpy(ids,cvHostedBound,sizeof(ids));memcpy(levels,cvHostedBoundLevel,sizeof(levels));
    pthread_mutex_unlock(&cvPanelLock);
    if(!cvWindowOwners(ids,pids,n))return asked;
    return fl_input_window(asked,pid,ids,pids,levels,(unsigned)n);
}
/* Whether CONTEXT is a window on the status bar's level in the bound tree (sw_backdrop_luma.h cvbl_bar) */
static int cvIsStatusBar(uint32_t context) {
    int is=0;
    pthread_mutex_lock(&cvPanelLock);
    for(NSUInteger k=0;k<cvHostedBoundN&&!is;k++)is=cvHostedBound[k]==context&&cvHostedBoundLevel[k]==FL_STATUS_BAR_LEVEL;
    pthread_mutex_unlock(&cvPanelLock);
    return is;
}
static int cv_gca_context_orientation(uint32_t context,int *orientation) {
    int rc=ENOENT;*orientation=1;
    pthread_mutex_lock(&cvPanelLock);
    for(NSUInteger k=0;k<cvHostedBoundN&&rc;k++)if(cvHostedBound[k]==context)rc=0;
    if(!rc)*orientation=fl_axctx_orientation(cvHostedBoundOrient,cv_gca_context_on_unrotated_panel_locked(context));
    pthread_mutex_unlock(&cvPanelLock);
    return rc;
}
- (CALayer *)newHostedRootForRecords:(const CVSceneLayerRecord *)records count:(NSUInteger)count bounds:(CGRect)bounds
    scale:(CGFloat)scale error:(NSError **)error {
    if(!records || !count || count>CVGCAOwnedPortraitMaxLayers){fail(error,ENOTSUP,@"Scene layer count outside 1..64.");return nil;}
    NSArray<NSDictionary *> *references=[self prepareNumericReferences:records count:count error:error];
    if(!references)return nil;
    double levels[CVGCAOwnedPortraitMaxLayers];uint32_t ids[CVGCAOwnedPortraitMaxLayers];NSUInteger order[CVGCAOwnedPortraitMaxLayers];
    for(NSUInteger i=0;i<count;i++){levels[i]=records[i].level;ids[i]=records[i].context_id;}
    cvLevelOrder(levels,count,order);
    CALayer *root=[CALayer layer];
    [CATransaction begin];
    @try {
        [CATransaction setDisableActions:YES];
        root.frame=bounds;root.contentsScale=scale;
        for(NSUInteger k=0;k<count;k++) {
            CALayer *host=references[order[k]][@"layer"];
            host.frame=root.bounds;host.contentsScale=scale;
            [root addSublayer:host];
        }
        cvAddSystemOverlay(root,0);   /* lab 2 C47 */
    } @finally {[CATransaction commit];}
    cvLogComposition("first",ids,levels,order,count);
    return root;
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
    /* lab 2 C42: the whole actual CA-context layer set (1..64, t139), composed by level; no record is dropped. */
    if(count>CVGCAOwnedPortraitMaxLayers){fail(error,ENOTSUP,@"More than 64 scene layers; no records are dropped.");return nil;}
    for(NSUInteger i=0;i<count;i++) if(!records[i].context_id || !isfinite(records[i].level)) {
        fail(error,EINVAL,@"Need nonzero full32 contextID and finite level.");return nil;}
    /* A scene's windows are distinct contexts and its base window sits at level 0 (UIWindowLevelNormal): a set that repeats a
     * context or has no level-0 layer is not an app scene this host composes (unchanged refusals of the original fixtures). */
    { BOOL base=NO;
      for(NSUInteger i=0;i<count;i++){ if(records[i].level==0)base=YES;
        for(NSUInteger j=0;j<i;j++) if(records[j].context_id==records[i].context_id) {
            fail(error,ENOTSUP,@"A scene layer set repeats a context; no records are dropped.");return nil;} }
      if(!base){fail(error,ENOTSUP,@"No level-0 base window in the scene layer set.");return nil;} }
    const CVSceneLayerRecord record=records[0];
    struct cv_provider_resource frozen={0};if(r){frozen=*r;r=&frozen;}
    CALayer *root=nil;
    BOOL setChanged=NO;
    @synchronized(self) {
        if(_busy || _firstHostedCalling || _nextHostedCalling || _currentCalling || _currentMode || _portraitMode || (_firstHostedAttempted && !_firstHostedPending) ||
            (!_firstHostedAttempted && (_root || _previous || (!_rearmed && (_context || _buffer))))) {
            fail(error,EBUSY,@"First hosted frame needs a serial unused or readback-pending output; no second visible copy.");return nil;}
        if(_firstHostedAttempted) {
            setChanged=count!=_firstHostedCount;
            for(NSUInteger i=0;!setChanged && i<count;i++)
                setChanged=records[i].context_id!=_firstHostedRecords[i].context_id ||
                    records[i].render_id!=_firstHostedRecords[i].render_id || records[i].level!=_firstHostedRecords[i].level;
            /* lab 2 C42: a pending first frame copied nothing yet (blank or unchanged readback), so a grown or changed
             * window set rebinds a new root instead of ending the first frame (Simplenote adds its level-10 window
             * after the first attempts). Once anything was copied the old rule holds. */
            if(setChanged && _previous) {
                _firstHostedPending=NO;
                fail(error,ESTALE,@"Pending first frame cannot rebind context/root provenance after a copy.");return nil;}
        }
        /* Reserve the lane before any Apple work. renderOwnedRoot refuses other
         * roots while this attempt prepares and after it finishes/fails. */
        _firstHostedAttempted=YES;_firstHostedCalling=YES;_firstHostedPending=NO;_firstHostedReadbackPending=NO;
        _firstHostedRecord=record;
        for(NSUInteger i=0;i<count;i++)_firstHostedRecords[i]=records[i];
        _firstHostedCount=count;
        if(setChanged){_firstHostedRoot=nil;_root=nil;}
        root=_firstHostedRoot;
    }
    @try {
        if(![self validateHostedViewport:error])return nil;
        CGRect bounds=CGRectMake(0,0,_width,_height);CGFloat scale=1;   /* lab 3 v126: the root is in points (the 1x buffer) */
        if(!root) {
            root=[self newHostedRootForRecords:records count:count bounds:bounds scale:scale error:error];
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
        NSMutableArray *composed=[NSMutableArray arrayWithCapacity:count];
        for(NSUInteger i=0;i<count;i++)[composed addObject:@{@"context":@(records[i].context_id),@"level":@(records[i].level),@"ordinal":@(i)}];
        [result addEntriesFromDictionary:@{@"first_hosted_frame_copied":@YES,
            @"scene_layer":@{@"context":@(record.context_id),@"render":@(record.render_id),
                @"level":@(record.level),@"ordinal":@0},@"scene_layers_composed":composed,@"display":self.displaySnapshot,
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
        if(_busy || _firstHostedCalling || _nextHostedCalling || _currentCalling || _currentMode || _portraitMode || !_nextHostedReady) {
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
        if(_portraitMode) {fail(error,EBUSY,@"Owned portrait lane is exclusive; legacy current cannot escape it.");return nil;}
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
            fstat(r->framebuffer_fd,&st) || !S_ISREG(st.st_mode) || (st.st_size!=(off_t)r->framebuffer_bytes && !fl_picture_of_screen(st.st_size))) {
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
            CGRect bounds=CGRectMake(0,0,_width,_height);CGFloat scale=1;   /* lab 3 v126: points (the 1x buffer) */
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
            @synchronized(self) {if(!keep)cvLaneRetired(&_currentRetired,"current",error?*error:nil);_currentCalling=NO;_busy=NO;}
        }
    }
}
/* Entire explicit-policy tree; each host's numeric namespace remains genuine.
 * Metadata is retained separately, never used as provider pixel content. */
- (CALayer *)newOwnedPortraitRoot:(const CVGCAOwnedPortraitLayer *)records count:(NSUInteger)count
    geometry:(CVGCAOwnedPortraitGeometry)geometry error:(NSError **)error {
    Class hostClass=NSClassFromString(@"CALayerHost");
#define PM(s,t,o) if(!method(hostClass,s,t,NO,_base,o)) {fail(error,EPROTO,@"Pinned owned-portrait host flag ABI differs.");return nil;}
    PM("setInheritsTiming:","v20@0:8B16",0x1db68c);PM("inheritsTiming","B16@0:8",0x1db67c);
    PM("setInheritsSecurity:","v20@0:8B16",0x24a11c);PM("inheritsSecurity","B16@0:8",0x24a0bc);
    PM("setResizesHostedContext:","v20@0:8B16",0x24a610);PM("resizesHostedContext","B16@0:8",0x24a5b0);
#undef PM
    CVSceneLayerRecord numeric[CVGCAOwnedPortraitMaxLayers]={0};
    for(NSUInteger i=0;i<count;i++)numeric[i]=(CVSceneLayerRecord){records[i].context_id,records[i].render_id,records[i].level};
    NSArray *references=[self prepareNumericReferences:numeric count:count error:error];
    if(!references)return nil;
    if(references.count!=count){fail(error,EPROTO,@"Numeric whole-set reference count differs.");return nil;}
    /* lab 2 C42: compose by window level (stable on the received ordinal), as FrontBoard's layer host does. */
    double levels[CVGCAOwnedPortraitMaxLayers];uint32_t ids[CVGCAOwnedPortraitMaxLayers];NSUInteger order[CVGCAOwnedPortraitMaxLayers];
    for(NSUInteger i=0;i<count;i++){levels[i]=records[i].level;ids[i]=records[i].context_id;}
    cvLevelOrder(levels,count,order);
    CALayer *root=[CALayer layer];
    if(!root){fail(error,ENOMEM,@"No transparent owned portrait root.");return nil;}
    CGRect frame=CGRectMake(geometry.scene_frame.x,geometry.scene_frame.y,geometry.scene_frame.width,geometry.scene_frame.height);
    CGRect bounds=CGRectMake(geometry.scene_bounds.x,geometry.scene_bounds.y,geometry.scene_bounds.width,geometry.scene_bounds.height);
    [CATransaction begin];
    @try {
        [CATransaction setDisableActions:YES];
        /* lab 2 C90: a scene granted another interface orientation (a landscape-only app) is drawn by UIKit in its own
         * rotated bounds (874x402 for landscape) and rotated onto the fixed portrait display by the host, as SpringBoard's
         * scene host does (MEASURED lab 2 t38: Panda Nap's window is 874x402 at the origin; the Mac frame shows it rotated,
         * UI top at the display's right edge for LandscapeRight). The hosts go into a rotated scene layer; the system
         * overlay (DisplayHost's alerts, display coordinates) stays on the unrotated root. Orientation 1: unchanged. */
        CALayer *container=root;
        if(geometry.interface_orientation==1) root.frame=frame,root.bounds=bounds;
        else root.frame=frame,root.bounds=CGRectMake(0,0,frame.size.width,frame.size.height);
        root.contentsScale=geometry.scale;
        root.transform=CATransform3DIdentity;root.sublayerTransform=CATransform3DIdentity;
        root.opaque=NO;root.opacity=1;root.masksToBounds=YES;
        if(geometry.interface_orientation!=1) {
            CGFloat angle=geometry.interface_orientation==3 ? M_PI_2 : geometry.interface_orientation==4 ? -M_PI_2 : M_PI;   /* C98: UIKit LandscapeRight=3 */
            CALayer *scene=[CALayer layer];
            scene.bounds=bounds;scene.position=CGPointMake(frame.size.width/2,frame.size.height/2);
            scene.transform=CATransform3DMakeRotation(angle,0,0,1);scene.contentsScale=geometry.scale;
            scene.opaque=NO;scene.opacity=1;scene.masksToBounds=YES;
            [root addSublayer:scene];container=scene;
            static int64_t logged;
            if(logged!=geometry.interface_orientation){logged=geometry.interface_orientation;
                fprintf(stderr,"frostline-scene-rotate orientation=%lld angle=%g bounds=%gx%g\n",(long long)logged,angle,bounds.size.width,bounds.size.height);}
        }
        cvPanelBuiltN=0;cvHostedBuiltN=0;cvHostedBuiltOrient=container!=root?(int)geometry.interface_orientation:1;   /* #2606 */
        for(NSUInteger k=0;k<count;k++) {
            cvHostedBuiltLevel[cvHostedBuiltN]=levels[order[k]];
            CALayer *dest=container;cvHostedBuilt[cvHostedBuiltN++]=ids[order[k]];
            if(fl_host_on_unrotated_panel(container!=root,levels[order[k]])) {
                dest=root;cvPanelBuilt[cvPanelBuiltN++]=ids[order[k]];}
            if(dest==root && container!=root){static double seen;if(seen!=levels[order[k]]){seen=levels[order[k]];fprintf(stderr,"frostline-keyboard-panel level=%.17g hosted on the unrotated root\n",seen);}}
            CVGCANumericHost *host=references[order[k]][@"layer"];
            host.frame=dest.bounds;host.contentsScale=geometry.scale;
            host.transform=CATransform3DIdentity;host.sublayerTransform=CATransform3DIdentity;
            host.opaque=NO;host.opacity=1;host.masksToBounds=YES;host.zPosition=0;
            host.inheritsTiming=NO;host.inheritsSecurity=NO;host.resizesHostedContext=NO;
            if(host.inheritsTiming || host.inheritsSecurity || host.resizesHostedContext) {
                fail(error,EPROTO,@"Genuine host did not retain explicit v1 flags.");return nil;}
            [dest addSublayer:host]; /* lab 2 C42: level order (sublayer index), zPosition stays 0 */
        }
        cvAddSystemOverlay(root,(long)geometry.interface_orientation);   /* lab 2 C47 */
    } @finally {[CATransaction commit];}
    cvLogComposition("owned",ids,levels,order,count);
    return root;
}
- (NSDictionary *)renderOwnedPortraitSceneSnapshot:(const CVGCAOwnedPortraitLayer *)records
    count:(NSUInteger)count geometry:(const CVGCAOwnedPortraitGeometry *)geometry
    snapshotEpoch:(uint64_t)epoch enabled:(BOOL)enabled
    expected:(const struct cv_provider_resource *)r child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease deadlineNS:(uint64_t)deadline error:(NSError **)error {
    if(!enabled){fail(error,ENOTSUP,@"owned_portrait_identity_v1 is default-off.");return nil;}
    @synchronized(self) {
        if(_busy || _firstHostedCalling || _nextHostedCalling || _currentCalling || !_hostedFirstSucceeded) {
            fail(error,EBUSY,@"Need real first copy and serial original current lane.");return nil;}
        if(_currentRetired){fail(error,ESTALE,@"Owned/current lane retired permanently.");return nil;}
        /* Exclusive reservation occurs BEFORE scope validation as well: a
         * fatal missing/stale scope must not leave legacy-next/generic armed. */
        _portraitMode=YES;_nextHostedReady=NO;
        _currentCalling=YES;_busy=YES;_currentReadbackPending=NO;
    }
    if(error)*error=nil;
    BOOL keep=NO;
    __attribute__((objc_precise_lifetime)) CALayer *priorRoot=_root;
    @try {
        if(!r || !withLease){fail(error,EINVAL,@"Missing original resource/live owner lease.");return nil;}
        struct cv_provider_resource frozen=*r;r=&frozen;
        struct stat st={0};
        if(!same(r,&_hostedResource) || r->genuine_ca_server!=_hostedResource.genuine_ca_server ||
            memcmp(r->genuine_display_name,_hostedResource.genuine_display_name,sizeof(r->genuine_display_name)) ||
            memcmp(&_child,&child,sizeof(child)) || r->generation!=_generation ||
            fstat(r->framebuffer_fd,&st) || !S_ISREG(st.st_mode) || (st.st_size!=(off_t)r->framebuffer_bytes && !fl_picture_of_screen(st.st_size))) {
            fail(error,ESTALE,@"Owned portrait changed original full audit/resource/generation/FD.");return nil;}
        uint64_t now=nowNS();
        if(now>=deadline || deadline-now>20000000000ull){fail(error,ETIMEDOUT,@"Need live owned-portrait deadline <=20s.");return nil;}
        if(!priorRoot || priorRoot!=(_currentMode?_currentRoot:_firstHostedRoot) ||
            !_context || !_buffer || !_previous || _context.layer!=priorRoot || ![self validateHostedViewport:NULL]) {
            fail(error,ESTALE,@"Original owned context/root/buffer/baseline/viewport drift.");return nil;}
        /* Once admitted, this API exclusively owns current mode even when a
         * later actual unsupported/empty set temporarily prevents rendering. */
        if(!_currentMode){_currentMode=YES;_nextHostedReady=NO;_currentRoot=priorRoot;}
        CVGCAOwnedPortraitGeometry g={0};if(geometry)g=*geometry;
        CVGCAOwnedPortraitLayer frozenRecords[CVGCAOwnedPortraitMaxLayers]={0};
        const CVGCAOwnedPortraitLayer *input=NULL;
        if(records && count<=CVGCAOwnedPortraitMaxLayers) {
            for(NSUInteger i=0;i<count;i++)frozenRecords[i]=records[i];input=frozenRecords;
        }
        /* a phone with two screens: the scene fills one of them; of one screen: the framebuffer */
        const fl_screen_row *lit=fl_screen_of_size(g.scene_frame.width,g.scene_frame.height);
        int shape=CVGCAOwnedPortraitValidate(geometry?&g:NULL,epoch,input,count,lit?(uint32_t)lit->w:_width,lit?(uint32_t)lit->h:_height);
        if(shape){keep=YES;fail(error,shape,@"Whole scene absent/unsupported under explicit owned_portrait_identity_v1; no bind/render/copy.");return nil;}
        records=frozenRecords;
        BOOL replaced=!_portraitBound || count!=_portraitCount || !CVGCAOwnedPortraitLayersEqual(records,_portraitRecords,count) ||
            g.interface_orientation!=_portraitOrientation ||   /* lab 2 C98: a runtime rotation rebuilds the (rotated) scene tree */
            (lit && (lit->w!=FL_SCREEN_PT_W || lit->h!=FL_SCREEN_PT_H));   /* the phone was folded: the other screen's tree */
        if(epoch<_portraitEpoch || (epoch==_portraitEpoch && replaced)) {
            fail(error,ESTALE,@"Older epoch or changed whole set at the same accepted epoch; retire.");return nil;}
        if(nowNS()>=deadline){fail(error,ETIMEDOUT,@"Deadline after whole-set validation.");return nil;}
        CALayer *root=_currentRoot;
        if(replaced) {
            root=[self newOwnedPortraitRoot:records count:count geometry:g error:error];
            if(!root)return nil;
            /* Retain both roots across setter/getter uncertainty. No rollback.
             * Only the reserved current lane can change this existing context. */
            _portraitPreviousRoot=priorRoot;_currentPendingRoot=root;
            if(nowNS()>=deadline){fail(error,ETIMEDOUT,@"Deadline after tree construction; no bind/render/copy.");return nil;}
            _context.layer=root;
            if(_context.layer!=root){fail(error,EIO,@"Own context root binding uncertain; retire.");return nil;}
            _root=root;_currentRoot=root;_currentPendingRoot=nil;
            if(lit && (lit->w!=FL_SCREEN_PT_W || lit->h!=FL_SCREEN_PT_H)) {
                fprintf(stderr,"frostline-screen lit %dx%d -> %dx%d\n",FL_SCREEN_PT_W,FL_SCREEN_PT_H,lit->w,lit->h);
                if(cvFoldMoving())fm_keep(&cvFold,_previous.bytes,(int)_width,(int)_height);
                fl_screen_light(lit->w,lit->h);cvdmg.fallback=cvdmg.fallback>2?cvdmg.fallback:2;   /* nothing of the other screen's picture is kept */
                if(![self takeBuffer:error])return nil;}
            cvPanelPublishBuilt();
            for(NSUInteger i=0;i<count;i++)_portraitRecords[i]=records[i];
            _portraitCount=count;_portraitBound=YES;
            if(_portraitOrientation && _portraitOrientation!=g.interface_orientation)
                fprintf(stderr,"frostline-scene-rotate runtime %lld -> %lld\n",(long long)_portraitOrientation,(long long)g.interface_orientation);
            _portraitOrientation=g.interface_orientation;
            if(cvFoldMoving() && cvFold.kept)cvFoldStands=(long long)g.interface_orientation;   /* the other screen's picture is not seen yet: with it (lendPicture:) */
            else CVGCAPublishOrientation((long long)g.interface_orientation);   /* lab 2 C119 */
        }
        _portraitEpoch=epoch;
        NSError *readbackError=nil;
        NSDictionary *copy=[self renderReservedRoot:root expected:r child:child withLease:withLease
            requireChanged:YES deadlineNS:deadline error:&readbackError];
        if(!copy){keep=_currentReadbackPending;if(error)*error=readbackError;return nil;}
        NSMutableArray *rows=[NSMutableArray arrayWithCapacity:count];
        for(NSUInteger i=0;i<count;i++) {
            CVGCAOwnedPortraitLayer a=records[i];
            [rows addObject:@{@"context_id":@(a.context_id),@"render_id_decimal":[NSString stringWithFormat:@"%llu",(unsigned long long)a.render_id],
                @"level":@(a.level),@"ordinal":@(a.ordinal),@"type_raw":@(a.type_raw),@"alignment_raw":@(a.alignment_raw),
                @"is_ca_context":@((BOOL)a.is_ca_context),@"is_keyboard":@((BOOL)a.is_keyboard),@"flags":@(a.flags),
                @"transform":@[@1,@0,@0,@1,@0,@0]}];
        }
        NSMutableDictionary *result=[copy mutableCopy];
        [result addEntriesFromDictionary:@{@"owned_portrait_scene_snapshot_copied":@YES,@"host_root_replaced":@(replaced),
            @"policy":@CVGCA_OWNED_PORTRAIT_POLICY_NAME,@"policy_is_new_provider_definition":@YES,
            @"uikit_policy_parity_proved":@NO,@"ack_sent":@NO,@"input_supported":@NO,
            @"geometry_provenance_is_caller_obligation":@YES,@"scene_epoch_decimal":[NSString stringWithFormat:@"%llu",(unsigned long long)epoch],
            @"scene_layers":rows,@"scene_frame":@[@0,@0,@(g.scene_frame.width),@(g.scene_frame.height)],
            @"scene_bounds":@[@0,@0,@(g.scene_bounds.width),@(g.scene_bounds.height)],@"interface_orientation":@(g.interface_orientation),
            @"scene_to_display":@[@1,@0,@0,@1,@0,@0],@"display":self.displaySnapshot,
            @"producer_root_render_id_verified":@NO,@"foreign_commit_fence_established":@NO,
            @"server_pid_ownership_proved":@NO,@"numeric_host_namespace_only":@YES}];
        NSDictionary *finished=[result copy];keep=YES;return finished;
    } @catch(id exception) {(void)exception;keep=NO;@throw;}
    @finally {
        @try {
            if(error && *error) {
                NSError *cause=*error;NSMutableDictionary *info=[NSMutableDictionary dictionaryWithDictionary:cause.userInfo?:@{}];
                info[@"owned_portrait_snapshot_retryable"]=@(keep);
                info[@"owned_portrait_snapshot_lane_retired"]=@(!keep);
                *error=[NSError errorWithDomain:cause.domain code:cause.code userInfo:info];
            }
        } @catch(id exception) {(void)exception;keep=NO;@throw;}
        @finally {@synchronized(self){if(!keep)cvLaneRetired(&_currentRetired,"owned",error?*error:nil);_currentCalling=NO;_busy=NO;}}
    }
}

- (NSDictionary *)renderOwnedRoot:(CALayer *)root expected:(const struct cv_provider_resource *)r
    child:(audit_token_t)child withLease:(CVGCAWithLease)withLease requireChanged:(BOOL)requireChanged
    deadlineNS:(uint64_t)deadline error:(NSError **)error {
    if(!root || !r || !withLease || ![root isKindOfClass:CALayer.class]) {
        fail(error,EINVAL,@"Missing real provider tree/resource/lease gate.");return nil;}
    @synchronized(self){if(_busy || _currentCalling || _currentMode || _portraitMode || (_firstHostedAttempted && root!=_firstHostedRoot)) {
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
/* PICTURE (BGRA, the lit screen's), as it is seen now (cvFoldShow), into the framebuffer the owner lends, with its present record. 0, or an errno;
 * *CALLS is how often the owner called back: 1 when it lent it. */
- (int)lendPicture:(const unsigned char *)picture to:(const struct cv_provider_resource *)r child:(audit_token_t)child withLease:(CVGCAWithLease)withLease
    deadlineNS:(uint64_t)deadline copied:(uint64_t *)copiedNS calls:(unsigned *)callsOut {
    uint32_t w=_width,h=_height;const unsigned char *p=cvFoldShow(picture,&w,&h);
    const int painted=p!=picture;const NSUInteger n=(NSUInteger)w*h*4;
    if(cvFoldStands && w==_width && h==_height){CVGCAPublishOrientation(cvFoldStands);cvFoldStands=0;}   /* before its first picture, as ever */
    if(!_rgbaScratch || _rgbaScratch.length!=n)_rgbaScratch=[NSMutableData dataWithLength:n];
    __attribute__((objc_precise_lifetime)) NSMutableData *rgba=_rgbaScratch;
    cvsw_swizzle(rgba.mutableBytes,p,n);
    /* Resolve NSData getters before the owner acquires its copy lock. */
    const void *rgbaBytes=rgba.bytes;const NSUInteger rgbaLength=n;
    __block unsigned calls=0;__block uint64_t copied=0;
    int e=withLease(r,child,^int(const struct cv_provider_resource *live){
        if(calls++)return EPROTO;
        if(!live || !same(live,r))return ESTALE;
        if(nowNS()>=deadline)return ETIMEDOUT;
        struct cvpres *pr=cvpres_get(w,h);uint64_t ps=0;   /* L4-0152 */
        if(pr){ps=atomic_load_explicit(&pr->seq,memory_order_relaxed);atomic_store_explicit(&pr->seq,ps|1,memory_order_relaxed);
            atomic_thread_fence(memory_order_release);}
        /* the file is as long as the picture in it; the mapping stays as long as the framebuffer and is never touched behind the file's end */
        if(pr && (pr->width!=w || pr->height!=h || fl_screens(NULL)) && ftruncate(live->framebuffer_fd,(off_t)rgbaLength)){
            int why=errno;atomic_store_explicit(&pr->seq,(ps|1)+1,memory_order_release);return why;}
        cvsw_memcpy(live->framebuffer_address,rgbaBytes,rgbaLength);
        if(!cvsw_equal(live->framebuffer_address,rgbaBytes,rgbaLength)){if(pr)atomic_store_explicit(&pr->seq,(ps|1)+1,memory_order_release);return EIO;}
        if(pr){pr->width=w;pr->height=h;}
        copied=nowNS();
        if(pr){pr->count++;pr->present_ns=copied;pr->render_media=cvclk.media;pr->present_media=cvclk.mediaTime?cvclk.mediaTime():0;
            atomic_store_explicit(&pr->seq,(ps|1)+1,memory_order_release);}
        return nowNS()>=deadline?ETIMEDOUT:0;
    });
    if(!e && calls==1)cvFoldPainted=painted;
    if(copiedNS)*copiedNS=copied;
    if(callsOut)*callsOut=calls;
    return e;
}
- (NSDictionary *)renderReservedRoot:(CALayer *)root expected:(const struct cv_provider_resource *)r
    child:(audit_token_t)child withLease:(CVGCAWithLease)withLease requireChanged:(BOOL)requireChanged
    deadlineNS:(uint64_t)deadline error:(NSError **)error {
    int tapArm=cvst.armed;cvst.armed=0;   /* taken at the start: an early return leaves no arm for a later render */
    if(!_busy || (_currentMode && (!_currentCalling || _currentRetired || root!=_currentRoot))) {
        fail(error,EBUSY,@"Private renderer requires its bound reserved lane.");return nil;}
    uint64_t frameStartNS=nowNS(),flushNS=0,syncNS=0,renderStartNS=0,renderEndNS=0,packedNS=0;
    uint64_t copyNS=0;
    int timingClip=0;
    int32_t timingBox[4]={0};
    NSDictionary *result=nil;
    int dmgRendered=0,dmgSettled=0;   /* L4-0085: a damage render that neither presented nor matched the presented frame */
    _pcRestEqual=NO;   /* lab 3 v175: set below only by a render that proves the presented frame current */
    @try {
    struct cv_provider_resource frozen=*r;r=&frozen;
    struct stat st={0};
    if(r->provider_pid!=(uint32_t)getpid() || !r->generation || child.val[5]==0 ||
        r->ca!=_port || r->width!=_lentWidth || r->height!=_lentHeight || r->scale!=1 ||
        r->display_id!=[_geometry[@"display_id"] unsignedIntValue] ||
        r->row_bytes!=(size_t)_lentWidth*4 || r->framebuffer_bytes!=r->row_bytes*_lentHeight ||
        r->framebuffer_fd<0 || !r->framebuffer_address || r->framebuffer_address==MAP_FAILED ||
        fstat(r->framebuffer_fd,&st) || !S_ISREG(st.st_mode) || (st.st_size!=(off_t)r->framebuffer_bytes && !fl_picture_of_screen(st.st_size))) {
        fail(error,ESTALE,@"Owned RGBA lease identity/geometry/FD mismatch.");return nil;}
    if((_generation && (_generation!=r->generation || memcmp(&_child,&child,sizeof(child)))) ||
        (_root && _root!=root)) {fail(error,ESTALE,@"No cross-generation/child/tree baseline reuse.");return nil;}
    uint64_t now=nowNS();
    if(now>=deadline || deadline-now>25000000000ull){fail(error,ETIMEDOUT,@"Need live deadline within 25 seconds before flush.");return nil;}
    if(![self prepareOwnedOutput:error])return nil;
    /* Freeze scope even if the first readback is blank; later event-driven
     * first-frame attempts may not reuse this tree across child/generation. */
    _generation=r->generation;_child=child;_root=root;_context.layer=root;
    [CATransaction flush];flushNS=nowNS();
    Method sync=class_getClassMethod(CATransaction.class,sel_registerName("synchronize"));
    if(!method(CATransaction.class,"synchronize","v16@0:8",YES,_base,0x267480)) {
        fail(error,EPROTO,@"Synchronize origin changed.");return nil;}
    if(cvstep_rendering())cvstep_synchronize((void (*)(id,SEL))method_getImplementation(sync));   /* lab 3 v186: bounded in a take */
    else ((void (*)(id,SEL))method_getImplementation(sync))(CATransaction.class,sel_registerName("synchronize"));
    if(nowNS()>=deadline){fail(error,ETIMEDOUT,@"Deadline after synchronize; no render/copy.");return nil;}
    syncNS=nowNS();renderStartNS=syncNS;
    if(cvNativeWanted && cvNativeRequested()){[self renderNativeShot:root];if(cvdmg.fallback<1)cvdmg.fallback=1;}   /* lab 3 v126 */
    int demandQuiet=cvDemandSuppressed();   /* every tick, the first included: it opens the page and reads the requests this frame will answer */
    int owed=cvbl_due(nowNS());if(owed)cvbl_owed=0;   /* nobody looks, but the page changed behind a place the app wants to hear of: this one is drawn (sw_backdrop_luma.h) */
    BOOL suppress=_previous && !cvFoldPainted && !cvstep_rendering() && !cvNativeRequested() && !cvNativeRecording() && demandQuiet && !owed && cvScreenShown();   /* folded: the first picture of the other screen is drawn, asked for or not */
    int noSignal=cvActNoSignal;cvActNoSignal=0;   /* r7: this tick only the heartbeat or a pixel request drove (pacingWantsFrame) */
    if(cvDemand.installed && !suppress && cvDemand.suppressed && (cvdmg.undrawnOff || !cvdmg.mode))cvDemand.refresh=1;   /* density-budget: else undrawn holds what changed */
    cvDemand.suppressed=suppress;
    int32_t dmgBox[4]={0};uint32_t dmgSeed=0;int dmgOk=0;
    if(cvdmg.mode && _pcReady){void *c=_pcById(_context.contextId);dmgOk=cvdmg_collect(c,_width,_height,dmgBox,&dmgSeed);if(c)_pcRelease(c);}
    cvdmg.tw=(int32_t)_width;cvdmg.th=(int32_t)_height;

    /* L4-0085: damage an earlier query consumed without rendering it (a held no-op box) belongs to this frame */
    if(dmgOk && cvdmg.carry[2]>0){cvdmg_rect_union(dmgBox,cvdmg.carry);cvdmg_rect_clamp(dmgBox,0,(int32_t)_width,(int32_t)_height);cvdmg.carried++;}
    if(dmgOk)memset(cvdmg.carry,0,sizeof(cvdmg.carry));
    /* density-budget: the first drawn frame after unobserved ticks renders what they changed (a full frame when refresh) */
    if(!suppress && cvdmg.undrawn[2]>0){if(dmgOk && !cvDemand.refresh){cvdmg_rect_union(dmgBox,cvdmg.undrawn);
            cvdmg_rect_clamp(dmgBox,0,(int32_t)_width,(int32_t)_height);cvdmg.undrawnClipped++;}
        memset(cvdmg.undrawn,0,sizeof(cvdmg.undrawn));}
    int32_t glass[64*5];int nglass=0;
    if(cvdmg.mode){static int looked;if(!looked){looked=1;*(void **)&cvdmg.glassRects=dlsym(RTLD_DEFAULT,"frostline_glass_rects");
            *(void **)&cvdmg.glassBegin=dlsym(RTLD_DEFAULT,"frostline_glass_render_begin");
            fprintf(stderr,"frostline-damage glass interface rects=%d begin=%d\n",cvdmg.glassRects!=NULL,cvdmg.glassBegin!=NULL);}
        if(cvdmg.glassRects)nglass=cvdmg.glassRects(glass,64);
        /* a glass face still easing its luma changes pixels with no commit: its element is damage (and pacing keeps ticking) */
        cvdmg.glassAnim=0;
        for(int i=0;i<nglass;i++)if(glass[i*5+4]){cvdmg.glassAnim=1;if(dmgOk){int32_t g[4]={glass[i*5],glass[i*5+1],glass[i*5+2],glass[i*5+3]};
            cvdmg_rect_union(dmgBox,g);cvdmg_rect_clamp(dmgBox,0,(int32_t)_width,(int32_t)_height);}}}
    /* active-density r7: the screen-changed signal, rendered or not (the anim clock's forced row below is not a change) */
    if((!dmgOk || (dmgBox[2]>0 && dmgBox[3]>0)) && !(noSignal && dmgOk && !cvdmg.lastAnim)){int32_t full[4]={0,0,(int32_t)_width,(int32_t)_height};
        cvact_publish((uint32_t)_width,(uint32_t)_height,dmgOk?dmgBox:full,nowNS(),suppress?0:1,cvDemand.st.served);}
    /* L4-0094: the pacing clock woke for an animation with nothing else damaged: one row, so the snapshot update prepares
     * and its final shape (the animated layers) is kept */
    if(dmgOk && cvclk.due && (dmgBox[2]<=0 || dmgBox[3]<=0)){dmgBox[0]=0;dmgBox[1]=0;dmgBox[2]=(int32_t)_width;dmgBox[3]=1;cvclk.forced++;}
    /* the squares of the status bar: is their answer due in this picture (sw_backdrop_luma.h). What only the heartbeat drove is no change */
    const int32_t still[4]={0};int idle=noSignal && dmgOk && !cvdmg.lastAnim;
    int barDue=cvbl_turn(nowNS(),idle?still:dmgBox,!dmgOk || cvdmg.lastAnim,suppress);
    if(cvstep_rendering())cvbl_sq.out=0;   /* a take that steps its frames is the same each time: nothing in it may hang on how long a step took */
    if(barDue)for(int i=0;i<cvbl_sq.n;i++){cvdmg_rect_union(dmgBox,cvbl_sq.at[i]);cvdmg_rect_clamp(dmgBox,0,(int32_t)_width,(int32_t)_height);}
    /* nobody looks and the app's answers are the same for a while: only a few rows, the rest stays owed to the next picture (cvbl_strip) */
    int32_t rows[4];int strip=owed && demandQuiet && dmgOk && !cvDemand.refresh && !cvdmg.settleFull && cvdmg.fallback<=0 && !cvdmg.glassAnim && !cvdmg.lastAnim &&
        !atomic_load(&cvdmg.othersNew) && !cvst.active && !cvstep_rendering() && !cvNativeRequested() && !cvNativeRecording() && cvbl_strip(nowNS(),rows);
    if(strip){cvdmg_rect_union(cvdmg.undrawn,dmgBox);memcpy(dmgBox,rows,sizeof(dmgBox));}
    cvdmg.strip=strip;
    /* L4-0081: render only the damage (padded), keep the presented pixels elsewhere. Needs a presented baseline; after a
     * fallback (a native shot, a render the island did not see) the next frame renders in full. */
    /* somebody else's update may have consumed damage of the contexts it drew (see preValid above): the next frame is full */
    if(atomic_exchange(&cvdmg.othersNew,0) && cvdmg.fallback<1)cvdmg.fallback=1;
    /* L4-0089 settle refresh (diagnostic, FROSTLINE_DAMAGE_SETTLE_MS, default 0 = off): once nothing has changed on screen
     * for that long after a clipped frame was presented, one frame is rendered in full. Clips that start at row 0 (the
     * island) made clipped renders exact, so this is off by default. */
    int settle=cvdmg.settleFull;cvdmg.settleFull=0;if(settle)cvdmg.settles++;
    int clip=cvdmg.mode && dmgOk && _previous && _previous.length==(NSUInteger)_width*_height*4 && cvdmg.fallback<=0 && !settle && !suppress && !cvDemand.refresh;
    _pcFullRender=!clip;   /* review 11-22: this render composes in full (a pending glass redraw ends when it composes) */
    if(cvdmg.fallback>0)cvdmg.fallback--;
    int32_t clipBox[4]={0};
    if(clip && dmgBox[2]>0){int32_t x0=dmgBox[0]-cvdmg.pad,y0=dmgBox[1]-cvdmg.pad,x1=dmgBox[0]+dmgBox[2]+cvdmg.pad,y1=dmgBox[1]+dmgBox[3]+cvdmg.pad;
        x0=x0<0?0:x0;y0=y0<0?0:y0;x1=x1>(int32_t)_width?(int32_t)_width:x1;y1=y1>(int32_t)_height?(int32_t)_height:y1;
        clipBox[0]=x0;clipBox[1]=y0;clipBox[2]=x1-x0;clipBox[3]=y1-y0;}
    if(clip && !clipBox[2]){   /* nothing changed since the presented frame: no render */
        if(cvstep_rendering())cvStepEmpty=1;   /* lab 3 v180: a frame step that is exactly the previous frame */
        cvdmg.prev=dmgSeed;cvdmg.skipped++;cvdmg.frames++;
        _pcRestEqual=YES;   /* lab 3 v175: QuartzCore's own damage since the presented frame is empty */
        if(!cvDemand.refresh){cvdemand_answered((uint32_t)_width,(uint32_t)_height,0);fldemand_served(&cvDemand.st);cvact_publish((uint32_t)_width,(uint32_t)_height,NULL,0,-1,cvDemand.st.served);}
        if(cvFoldOwed())[self lendPicture:_previous.bytes to:r child:child withLease:withLease deadlineNS:deadline copied:NULL calls:NULL];   /* the app's picture is the same, the fold over it is not */
        _currentReadbackPending=_currentCalling && _currentMode;
        [self recordFirstNativeFrame:root];fail(error,EAGAIN,@"Damage empty; framebuffer untouched.");return nil;}
    int memoHit=-1;   /* L4-0089: the memo entry of this damage box */
    if(clip && clipBox[2]>0)for(int i=0;i<CVDMG_MEMO;i++)if(cvdmg.memoCounts[i] && !memcmp(clipBox,cvdmg.memoBoxes[i],sizeof(clipBox))){memoHit=i;break;}
    if(memoHit>=0 && cvdmg.memoCounts[memoHit]>=4 && !cvFoldOwed() && !cvclk.due && !barDue && !cvstep_rendering() && !cvDemandOwed() &&   /* L4-0094: a due animation (v180: a frame step) is never held; r7 review: nor is a tick that owes a pixel request an answer (the held damage would sit in carry while the reader was told "served") */
       nowNS()-cvdmg.memoNS[memoHit]<4*(cvPace.periodNS?cvPace.periodNS:16667000ull)){   /* L4-0085: the no-op box again, held */
        cvdmg.memoRenderNS=cvdmg.memoNS[memoHit];
        cvdmg_rect_union(cvdmg.carry,dmgBox);cvdmg.prev=dmgSeed;cvdmg.memoSkips++;cvdmg.frames++;   /* never answers a request: the damage is held, not drawn */
        _currentReadbackPending=_currentCalling && _currentMode;
        [self recordFirstNativeFrame:root];fail(error,EAGAIN,@"Damage is the no-op box; held.");return nil;}
    /* glass and blur elements sample the backdrop under and around them: a clip that touches an element's sample area covers
     * the whole sample area (repeated until stable: elements can overlap). L4-0089: the glass path records the sample area (the
     * backdrop CA captured for the element and every pixel the CPU path reads), so no proximity margin is added here (turn 16
     * grew the clip to the element's shape when within 16 px; MEASURED: that cut the glass's own sampling region). */
    int32_t memoKey[4];memcpy(memoKey,clipBox,sizeof(memoKey));   /* the memo is keyed by the damage box before glass growth */
    if(clip && clipBox[2]>0 && nglass){for(int pass=0;pass<8;pass++){int grew=0;
        for(int i=0;i<nglass;i++){int32_t g[4]={glass[i*5],glass[i*5+1],glass[i*5+2],glass[i*5+3]};
            if(g[0]<clipBox[0]+clipBox[2] && g[0]+g[2]>clipBox[0] && g[1]<clipBox[1]+clipBox[3] && g[1]+g[3]>clipBox[1]){
                int32_t e[4]={glass[i*5],glass[i*5+1],glass[i*5+2],glass[i*5+3]},before[4];memcpy(before,clipBox,sizeof(before));
                cvdmg_rect_union(clipBox,e);cvdmg_rect_clamp(clipBox,0,(int32_t)_width,(int32_t)_height);
                if(memcmp(before,clipBox,sizeof(before))){grew=1;cvdmg.glassGrown++;}}}
        if(!grew)break;}}
    /* the renderer's clip edge is not the full render's pixel (MEASURED: a 1 px column at the box edge): render a 2 px wider
     * box than the one kept */
    /* L4-0085: the island widens the box by the snapshot update's own damage (cvdmg.keep) and renders it 2 px wider */
    cvdmg.glassN=0;if(clip){cvdmg.glassN=nglass;memcpy(cvdmg.glassR,glass,sizeof(int32_t)*5*(size_t)nglass);}   /* L4-0094: for the island */
    if(clip){memcpy(cvdmg.keepReq,clipBox,sizeof(clipBox));memcpy(cvdmg.keep,clipBox,sizeof(clipBox));cvdmg.preValid=0;
        int32_t rb[4];memcpy(rb,clipBox,sizeof(rb));cvdmg_rect_clamp(rb,2,(int32_t)_width,(int32_t)_height);
        memcpy(cvdmg.box,rb,sizeof(rb));atomic_store(&cvdmg.force,0);} else {cvdmg.preValid=0;atomic_store(&cvdmg.force,1);}
    dmgRendered=cvdmg.mode;
    if(cvdmg.glassBegin && !suppress){int32_t full[4]={0,0,(int32_t)_width,(int32_t)_height};cvdmg.glassBegin(clip?cvdmg.box:full,(int32_t)_width,(int32_t)_height);}
    if(tapArm && _pcReady)[self sceneTapRender];   /* the walk next to the render, made current, within one budget (sceneTapRender) */
    NSString *displayName=_display.name;
    /* lab 3 L3-0315 test hook (default off): FROSTLINE_TEST_FAIL_FIRST_RENDERS=N reports the first N renders before the first
     * copy as failed, the v57 stall's first-frame-attempt errno 5, to exercise the retry (and the kill switch) on demand. */
    static long testFailFirst=-1;
    if(testFailFirst<0){const char *v=getenv("FROSTLINE_TEST_FAIL_FIRST_RENDERS");if(!v)v=getenv("FROSTLINE_CHILD_ENV_FROSTLINE_TEST_FAIL_FIRST_RENDERS");testFailFirst=v?strtol(v,NULL,10):0;if(testFailFirst<0)testFailFirst=0;}
    BOOL testFail=!_previous && testFailFirst>0 && testFailFirst--;
    cvDemand.armed=suppress && !testFail;
    cvDemand.skipped=0;
    atomic_store(&cvdmg.ask,(uint64_t)_width<<32|(uint32_t)_height);cvbl_shut=cvbl_sq.out;
    BOOL drawn=!testFail && [displayName isEqual:_geometry[@"name"]] && [(id)_context layer]==root &&
        _renderDisplayLayer(_port,(__bridge CFStringRef)displayName,_context.contextId,root,_buffer,
            0,0,&CATransform3DIdentity,0.0,0);
    atomic_store(&cvdmg.ask,0);cvbl_shut=0;
    if(!drawn) {
        /* lab 3 L3-0315: before the first copy, a failed render is the server not having the hosted context yet (the app's
         * first client-settings diff can name its layer before its first commit reached the server). It was EIO, which ended
         * the first-frame state for good: every later diff was refused and the display never rendered while the app was
         * ui-ready (2 in ~80 launches in v56; v57: first-frame-attempt 1 errno 5 -> state ended). Now it is retried like a
         * blank first readback (the first hosted readback stays pending, EAGAIN; bounded by the host's first-frame attempts).
         * After a copy it stays EIO. Kill switch: FROSTLINE_FIRST_RENDER_RETRY=0. */
        static int firstRenderRetry=-1;
        if(firstRenderRetry<0){const char *v=getenv("FROSTLINE_FIRST_RENDER_RETRY");if(!v)v=getenv("FROSTLINE_CHILD_ENV_FROSTLINE_FIRST_RENDER_RETRY");firstRenderRetry=!(v && !strcmp(v,"0"));}
        if(firstRenderRetry && !_previous && _firstHostedAttempted && root==_firstHostedRoot) {
            _firstHostedReadbackPending=YES;
            static unsigned retried;if(retried++<16)fprintf(stderr,"frostline-first-render-retry n=%u context=%u\n",retried,(unsigned)_context.contextId);
            fail(error,EAGAIN,@"Genuine synchronous named-display render failed before the first copy; retried.");return nil;}
        fail(error,EIO,@"Genuine synchronous named-display render failed.");return nil;}
    cvDemand.armed=0;
    if(!cvDemand.skipped)memset(cvUnseen.box,0,sizeof(cvUnseen.box));
    if(cvDemand.skipped) {
        dmgSettled=1;
        {int32_t ch[4];memcpy(ch,dmgBox,sizeof(ch));if(cvdmg.preValid)cvdmg_rect_union(ch,cvdmg.prePB);
         cvdmg_rect_union(ch,cvUnseen.box);   /* what the ticks before it changed, now that the places are known */
         if(!idle || cvUnseen.box[2]>0)cvbl_undrawn(ch,!dmgOk || cvdmg.preAnim || cvdmg.lastAnim);
         memset(cvUnseen.box,0,sizeof(cvUnseen.box));}
        cvbl_turned(cvdmg.preValid && !idle?cvdmg.prePB:still,cvdmg.preValid && cvdmg.preAnim,1);
        /* density-budget: the next drawn frame was full after any unobserved tick (refresh), so every pixel request in a flow's
         * settle, which follows a tick nobody watched, rasterized the whole screen (MEASURED lab 7, 4.38.39: 99 of 99 requests
         * rastered, ~33 a ParityLab flow). Such a tick's damage is the query's box plus what its own update consumed (prePB),
         * kept in undrawn; the next drawn frame clips to it, or draws nothing when it is empty. A tick that cannot say what it
         * changed (no damage history, an animation running or ending, glass easing, a pending glass redraw or a settle-full tick)
         * still makes the next drawn frame full. Unlike #1261's withdrawn dirty flag (REVIEW-1261-final 2a/2b), every box a
         * skipped tick consumed is kept, so a commit a heartbeat tick swallowed is still drawn. */
        if(cvdmg.undrawnOff || !dmgOk || !cvdmg.preValid || cvdmg.preAnim || cvdmg.lastAnim || cvdmg.glassAnim || cvGlassRedraw.pending || settle) {
            cvDemand.refresh=1;memset(cvdmg.undrawn,0,sizeof(cvdmg.undrawn));cvdmg.undrawnRefresh++;
        } else {cvdmg_rect_union(cvdmg.undrawn,dmgBox);cvdmg_rect_union(cvdmg.undrawn,cvdmg.prePB);
            cvdmg_rect_clamp(cvdmg.undrawn,0,(int32_t)_width,(int32_t)_height);cvdmg.undrawnTicks++;}
        if(dmgOk)cvdmg.prev=dmgSeed;   /* r7: per-tick damage for the activity record */
        if(noSignal && dmgOk && !cvdmg.lastAnim)_pcRestEqual=YES;   /* r7: the heartbeat's no-op box; the rest beat stretches as when drawn */
        /* r7 lab (parity2, Bark: glass_redraws 9/62, one prepared update a second for good): a pending glass redraw ends only
         * with a full render, and an undrawn tick never is one, so it came back every second as activity. The next drawn frame
         * is full (refresh), which is the redraw it asked for. */
        cvGlassRedrawDone(_pcFullRender);_pcFullRender=NO;
        _currentReadbackPending=_currentCalling && _currentMode;
        fail(error,EAGAIN,@"Unobserved compositor update prepared without rasterization.");
        return nil;
    }
    cvbl_looked(nowNS(),owed,strip);
    if(strip)cvdmg_rect_union(cvdmg.undrawn,cvdmg.prePB);   /* drawn, and not kept */
    renderEndNS=nowNS();cvbl_drawn=renderEndNS;cvbl_owed=0;
    cvbl_turned(cvdmg.preValid && !idle?cvdmg.prePB:still,cvdmg.preValid && cvdmg.preAnim,0);
    if(tapArm && _pcReady)[self sceneTapAfterRender:deadline];   /* what moved while it drew, stamped with its media */
    timingClip=clip;
    if(clip)memcpy(timingBox,cvdmg.box,sizeof(timingBox));
    else {timingBox[2]=(int32_t)_width;timingBox[3]=(int32_t)_height;}
    if(!cvDemand.installed)cvpres_composed((uint32_t)_width,(uint32_t)_height,renderEndNS);
    if(nowNS()>=deadline){fail(error,ETIMEDOUT,@"Deadline after render; no copy.");return nil;}
    NSData *actual=[self packed:error];if(!actual)return nil;packedNS=nowNS();
    int32_t keepBox[4];memcpy(keepBox,clipBox,sizeof(keepBox));
    if(clip){   /* outside the kept box the presented pixels stay (buffer rows top-down; FROSTLINE_DAMAGE_FLIP=1 mirrors the box) */
        /* L4-0085: the island did not run (no forced union in this render): nothing proves what was redrawn; full next frame */
        if(!cvdmg.preValid){cvdmg.fallback=cvdmg.fallback>1?cvdmg.fallback:1;static unsigned nopre;if(nopre++<20)fprintf(stderr,"frostline-damage-nopre n=%u\n",nopre);}
        else memcpy(keepBox,cvdmg.keep,sizeof(keepBox));
        if(cvdmg.postValid){   /* L4-0089 animation shape: what the update's own preparation added, whole rows */
            int32_t pr[4];memcpy(pr,cvdmg.post,sizeof(pr));if(pr[2]>0 && pr[3]>0){pr[0]=0;pr[2]=(int32_t)_width;}
            if(pr[2]>0 && !cvdmg_contains(keepBox,pr)){cvdmg_rect_union(keepBox,pr);cvdmg.postGrown++;}
            cvdmg.postValid=0;}
        int64_t x=keepBox[0],right=x+keepBox[2],y=cvdmg.flip?(int64_t)_height-keepBox[1]-keepBox[3]:keepBox[1],bottom=y+keepBox[3];
        unsigned char *dst=(void *)actual.bytes;const unsigned char *src=_previous.bytes;size_t stride=(size_t)_width*4;
        for(size_t row=0;row<_height;row++){
            if((int64_t)row<y || (int64_t)row>=bottom || !keepBox[2])memcpy(dst+row*stride,src+row*stride,stride);
            else {memcpy(dst+row*stride,src+row*stride,x*4);memcpy(dst+row*stride+right*4,src+row*stride+right*4,stride-right*4);}
        }
        cvdmg.clipped++;
    } else if(cvdmg.mode)cvdmg.full++;
    if(cvdmg.mode){static uint64_t lastStat;uint64_t t=nowNS();if(t-lastStat>=1000000000ull){lastStat=t;
        fprintf(stderr,"frostline-damage-stats frames=%llu clipped=%llu full=%llu skipped=%llu widened=%llu carried=%llu memo=%llu glassgrown=%llu glassgrownpre=%llu animclipped=%llu postgrown=%llu settles=%llu undrawn=%llu/%llu/%llu unseen=%llu\n",
            (unsigned long long)cvdmg.frames,(unsigned long long)cvdmg.clipped,(unsigned long long)cvdmg.full,(unsigned long long)cvdmg.skipped,
            (unsigned long long)cvdmg.preWidened,(unsigned long long)cvdmg.carried,(unsigned long long)cvdmg.memoSkips,(unsigned long long)cvdmg.glassGrown,(unsigned long long)cvdmg.glassGrownPre,
            (unsigned long long)cvdmg.animClipped,(unsigned long long)cvdmg.postGrown,(unsigned long long)cvdmg.settles,
            (unsigned long long)cvdmg.undrawnTicks,(unsigned long long)cvdmg.undrawnRefresh,(unsigned long long)cvdmg.undrawnClipped,(unsigned long long)cvUnseen.skips);
        if(cvdmg.snapAnim)fprintf(stderr,"frostline-damage-snapanim n=%llu\n",(unsigned long long)cvdmg.snapAnim);}}
    if(cvdmg.mode && dmgOk){cvdmg.prev=dmgSeed;cvdmg.frames++;}
    const unsigned char *p=actual.bytes;BOOL nonzero=NO;
    for(NSUInteger i=0;i<actual.length;i++)if(p[i]){nonzero=YES;break;}
    /* L4-0071: the whole-frame passes below run in chunks on the idle raster pool when it is on (identical bytes) */
    BOOL changed=_previous && !(actual.length==_previous.length && cvsw_equal(actual.bytes,_previous.bytes,actual.length));
    if(_previous && !changed && !cvScreenShown())changed=YES;   /* folded: the other screen, be its picture the same */
    if(nonzero && _previous && !changed)dmgSettled=1;   /* L4-0085: equal to the presented frame, nothing to carry */
    if(clip){   /* L4-0085: count consecutive no-op renders of the same box (L4-0089: per memo entry) */
        int e=-1,old=0;for(int i=0;i<CVDMG_MEMO;i++){if(cvdmg.memoCounts[i] && !memcmp(memoKey,cvdmg.memoBoxes[i],sizeof(memoKey))){e=i;break;}
            if(cvdmg.memoNS[i]<cvdmg.memoNS[old])old=i;}
        if(dmgSettled){if(e<0){e=old;memcpy(cvdmg.memoBoxes[e],memoKey,sizeof(memoKey));cvdmg.memoCounts[e]=0;}
            cvdmg.memoCounts[e]++;cvdmg.memoNS[e]=cvdmg.memoRenderNS=nowNS();}
        else if(e>=0)cvdmg.memoCounts[e]=0;}   /* a visible change resets that box's streak */
    else if(cvdmg.mode)memset(cvdmg.memoCounts,0,sizeof(cvdmg.memoCounts));
    /* lab 3 v175: the frame composed from this render (full, or QuartzCore's damage since the presented frame over the presented
     * pixels) equals the presented frame. MEASURED (kit K, still Settings): the heartbeat re-renders the same no-op damage box
     * (render_ms 7.5) every second, so a full-render-only proof never held. */
    if(nonzero && _previous && !changed)_pcRestEqual=YES;
    cvGlassRedrawDone(_pcFullRender);_pcFullRender=NO;
    if(!nonzero || (_previous && !changed) || (requireChanged && !_previous)) {
        _firstHostedReadbackPending=_firstHostedAttempted && root==_firstHostedRoot && !_previous;
        _nextHostedReadbackPending=_nextHostedCalling && root==_firstHostedRoot && _previous!=nil;
        _currentReadbackPending=_currentCalling && _currentMode;
        if(nonzero && _previous && !changed) {
            cvDemand.refresh=0;
            cvdemand_answered((uint32_t)_width,(uint32_t)_height,1);
            fldemand_served(&cvDemand.st);cvact_publish((uint32_t)_width,(uint32_t)_height,NULL,0,1,cvDemand.st.served);
            if(cvDemand.installed)cvpres_composed((uint32_t)_width,(uint32_t)_height,nowNS());
        }
        if(nonzero && _previous && !changed && cvFoldOwed())[self lendPicture:_previous.bytes to:r child:child withLease:withLease deadlineNS:deadline copied:NULL calls:NULL];
        if(nonzero && _previous)[self recordFirstNativeFrame:root];   /* lab 3 v177: unchanged = the presented screen */
        fail(error,nonzero?EAGAIN:ENODATA,@"No changed actual nonblank readback; framebuffer untouched.");return nil;}
    unsigned calls=0;
    int e=[self lendPicture:p to:r child:child withLease:withLease deadlineNS:deadline copied:&copyNS calls:&calls];
    __attribute__((objc_precise_lifetime)) NSMutableData *rgba=_rgbaScratch;
    /* Owned lane only (its gate is owned_scene_snapshot.c, the one source of EAGAIN before the copy): the scene moved to a newer
     * epoch while this frame rendered. Nothing was copied; the frame stays retryable and the next one renders the new epoch. */
    if(e==EAGAIN && calls==0 && _portraitMode && _currentCalling && _currentMode) {
        _currentReadbackPending=YES;
        if(error)*error=[NSError errorWithDomain:@"org.ios-linux-lab.GenuineCAOutput" code:EAGAIN userInfo:@{
            NSLocalizedDescriptionKey:@"Scene superseded during the frame; nothing copied, the next frame renders it.",
            @"owned_portrait_snapshot_superseded":@YES}];
        return nil;}
    if(e || calls!=1){fail(error,e?:EPROTO,@"Owner lease gate/copy failed; stop this run, no frame credit.");return nil;}
    {
        cvDemand.refresh=0;
        cvdemand_answered((uint32_t)_width,(uint32_t)_height,1);
        fldemand_served(&cvDemand.st);cvact_publish((uint32_t)_width,(uint32_t)_height,NULL,0,1,cvDemand.st.served);
        if(cvDemand.installed)cvpres_composed((uint32_t)_width,(uint32_t)_height,nowNS());
    }
    /* L4-0071: the baseline copy reuses one owned buffer (was a fresh 1.4 MB allocation, page faults included, per frame) */
    if(!_previousStore || _previousStore.length!=actual.length)_previousStore=[NSMutableData dataWithLength:actual.length];
    cvsw_memcpy(_previousStore.mutableBytes,actual.bytes,actual.length);
    _previous=_previousStore;_generation=r->generation;_child=child;
    if(cvNativeRecording()){struct cvpres *pr=cvpres_get((uint32_t)_width,(uint32_t)_height);
        [self recordNative:root count:pr?pr->count:0 presentNS:copyNS media:cvclk.media];}   /* lab 2 t130 */
    if(cvdmg.mode){cvdmg.lastChangeNS=nowNS();if(clip)cvdmg.clippedSinceFull=1;else cvdmg.clippedSinceFull=0;}   /* L4-0089 settle */
    /* L4-0094 diagnostic (FROSTLINE_CROP=x,y,w,h[,n], default off; L4-0159: wide rows, at most 4096 pixels): each presented frame's crop (BGRA hex) with its monotonic
     * time and the media time QuartzCore rendered it at, for frame strips and animation cadence; at most n frames (1200) */
    {static int cx=-1,cy,cw,ch,cn;static unsigned cdone;
     if(cx==-1){const char *e=getenv("FROSTLINE_CROP");cx=-2;cn=1200;
        if(e && sscanf(e,"%d,%d,%d,%d,%d",&cx,&cy,&cw,&ch,&cn)<4)cx=-2;
        if(cx>=0 && (cw<=0 || ch<=0 || cw>512 || ch>64 || (uint64_t)cw*ch>4096 || cx+cw>(int)_width || cy+ch>(int)_height))cx=-2;}
     if(cx>=0 && cdone<(unsigned)cn){cdone++;static char hex[64*64*8+1];size_t o=0;const unsigned char *a=actual.bytes;
        for(int y=cy;y<cy+ch;y++)for(int x=cx;x<cx+cw;x++){const unsigned char *px=a+((size_t)y*_width+x)*4;
            o+=(size_t)snprintf(hex+o,sizeof(hex)-o,"%02x%02x%02x",px[2],px[1],px[0]);}
        fprintf(stderr,"frostline-crop n=%u t=%llu media=%.4f rect=%d,%d,%d,%d rgb=%s\n",cdone,(unsigned long long)nowNS(),cvclk.media,cx,cy,cw,ch,hex);}}
    /* L4-0027: paced, the two whole-frame SHA-256s (about 2 ms per frame, evidence only) cover the first 64 copies */
    static unsigned pacedShaFrames;
    BOOL shaFrame=cvPacingMode()!=2 || pacedShaFrames++<64;
    result=@{@"actual_bgra_sha256":shaFrame?sha(actual):@"omitted-paced",@"owned_rgba_sha256":shaFrame?sha(rgba):@"omitted-paced",@"bytes":@(actual.length),
        @"changed_from_prior_copy":@(changed),@"host_context":@(_context.contextId),
        @"generation":@(_generation),@"presentation_passed":@NO,@"foreign_attachment_supported":@NO};
    return result;
    } @finally {
        cvDemand.armed=0;
        [self pacingRendered:frameStartNS copied:result!=nil];
        if(dmgRendered && !result && !dmgSettled)cvdmg.fallback=cvdmg.fallback>1?cvdmg.fallback:1;   /* L4-0085 */
        static unsigned frameTimingCount;
        if(getenv("FROSTLINE_FRAME_TIMING") && frameTimingCount++<8192)
            /* Log the primary render box. A frame without a successful render records an empty box. */
            fprintf(stderr,"frostline-frame-timing start=%llu flush=%llu sync=%llu render_begin=%llu render_end=%llu packed=%llu copied=%llu end=%llu clip=%d box=%d,%d,%d,%d\n",
                (unsigned long long)frameStartNS,(unsigned long long)flushNS,(unsigned long long)syncNS,
                (unsigned long long)renderStartNS,(unsigned long long)renderEndNS,(unsigned long long)packedNS,
                (unsigned long long)copyNS,(unsigned long long)nowNS(),timingClip,timingBox[0],timingBox[1],timingBox[2],timingBox[3]);
    }
}
/* L4-0027 frame pacing. Damage comes from QuartzCore's own render-side bookkeeping: every CA::Render::Context carries a
 * commit seed (bumped per commit) and a changed seed (bumped when a commit changed what renders). The host samples them
 * for its own context and for each hosted scene-layer context (the CALayerHost ids it composes), on the serial sample
 * queue, after flushing its own transaction. No app identity is consulted. */
/* lab 3 v126: one Nx render of the bound root for screenshot --native (render lane, after synchronize). */
- (BOOL)renderNative:(CALayer *)root scale:(uint32_t)n why:(const char **)why {
    uint32_t W=_width*n,H=_height*n;
    if(_nativeBuffer && (_api.width(_nativeBuffer)!=W || _api.height(_nativeBuffer)!=H)){CFRelease(_nativeBuffer);_nativeBuffer=NULL;}
    if(!_nativeBuffer)_nativeBuffer=_api.createBuffer(W,H);
    if(!_nativeBuffer || CFGetTypeID(_nativeBuffer)!=_api.bufferType()){*why="no buffer";return NO;}
    CATransform3D t=CATransform3DMakeScale(n,n,1);
    atomic_store(&cvdmg.force,1);cvdmg.preValid=0;   /* a full render, never clipped */
    /* lab 2 t118: the glass path (arm-display/glass) shades in points; it is told this render's N px per point */
    static void (*glassScale)(int);static int glassLooked;
    if(!glassLooked){glassLooked=1;*(void **)&glassScale=dlsym(RTLD_DEFAULT,"frostline_glass_render_scale");}
    if(glassScale)glassScale((int)n);
    atomic_store(&cvdmg.ask,(uint64_t)W<<32|H);
    cv_system_overlay_hold(1);
    atomic_store(&cvbl_hold,1);   /* the app hears no brightness from it (sw_backdrop_luma.h) */
    BOOL ok=_renderDisplayLayer(_port,(__bridge CFStringRef)_display.name,_context.contextId,root,_nativeBuffer,0,0,&t,0.0,0);
    atomic_store(&cvbl_hold,0);atomic_store(&cvdmg.ask,0);
    cv_system_overlay_hold(0);
    if(glassScale)glassScale(1);
    if(!ok)*why="render failed";
    return ok;
}
/* lab 3 v177: a render that presents nothing while a take's first frame is pending records the presented screen (frame COUNT is
 * still what the display shows). Called after the lane, lease-identity and generation checks at the top of the render, never
 * before anything was presented, and never touches the framebuffer. */
- (void)recordFirstNativeFrame:(CALayer *)root {
    if(!_previous || !cvNRecFirstPending(cvNativeRecording(),cvNRecFrames,cvNRecFailed))return;
    struct cvpres *pr=cvpres_get((uint32_t)_width,(uint32_t)_height);
    [self recordNative:root count:pr?pr->count:0 presentNS:nowNS() media:cvclk.media];
    static unsigned shown;if(shown++<8)fprintf(stderr,"frostline-native-record first frame from a still screen count=%llu\n",(unsigned long long)(pr?pr->count:0));
}
/* lab 2 t130: one recording frame (see CV_NATIVE_REC) after the presented frame COUNT. A take has one size: on a phone that is folded
 * meanwhile it ends before the first picture of the other screen, and its reader sees native-rec.done before it asked for the end. */
- (void)recordNative:(CALayer *)root count:(uint64_t)count presentNS:(uint64_t)pns media:(double)media {
    static uint64_t cvNRecSize;const uint64_t size=(uint64_t)_width<<32|_height;
    if(cvNRecFrames+cvNRecFailed==0)cvNRecSize=size;
    else if(size!=cvNRecSize){fprintf(stderr,"frostline-native-record ends: the phone was folded\n");unlink(CV_NATIVE_REC);cvNRecClose();return;}
    uint32_t n=cvNRecScale?cvNRecScale:(_appScale?_appScale:1);const char *why="";uint64_t t0=nowNS(),t1,t2;
    BOOL ok=[self renderNative:root scale:n why:&why];t1=nowNS();
    if(ok){
        uint32_t W=_width*n,H=_height*n;size_t row=_api.rowBytes(_nativeBuffer),len=(size_t)W*4*H;const unsigned char *px=_api.data(_nativeBuffer);
        if(!px || row<(size_t)W*4){ok=NO;why="no pixels";}
        else if(row==(size_t)W*4){for(size_t o=0;o<len && ok;){ssize_t w=write(cvNRecRaw,px+o,len-o);if(w<=0)ok=NO;else o+=(size_t)w;}}
        else {
            if(!_nativeRecRows || _nativeRecRows.length!=len)_nativeRecRows=[NSMutableData dataWithLength:len];
            unsigned char *d=_nativeRecRows.mutableBytes;for(uint32_t y=0;y<H;y++)memcpy(d+(size_t)y*W*4,px+(size_t)y*row,(size_t)W*4);
            for(size_t o=0;o<len && ok;){ssize_t w=write(cvNRecRaw,d+o,len-o);if(w<=0)ok=NO;else o+=(size_t)w;}
        }
        if(!ok && !*why)why="write failed";
        if(cvNRecFrames+cvNRecFailed==0)dprintf(cvNRecIdx,"native-rec v1 w=%u h=%u scale=%u format=bgra\n",W,H,n);
    }
    t2=nowNS();
    if(ok)cvNRecFrames++;else cvNRecFailed++;
    dprintf(cvNRecIdx,"%llu %llu %.6f %.2f %.2f %d\n",(unsigned long long)count,(unsigned long long)pns,media,(t1-t0)/1e6,(t2-t1)/1e6,ok?1:0);
    if(!ok){static unsigned bad;if(bad++<16)fprintf(stderr,"frostline-native-record frame count=%llu failed: %s\n",(unsigned long long)count,why);}
    if(cvdmg.fallback<1)cvdmg.fallback=1;   /* the next presented frame is a full render */
}
- (void)renderNativeShot:(CALayer *)root {
    char req[64]={0};unsigned long long seq=0;unsigned n=0;
    int fd=open(CV_NATIVE_REQ,O_RDONLY|O_CLOEXEC);
    if(fd>=0){ssize_t k=read(fd,req,sizeof(req)-1);close(fd);if(k>0)req[k]=0;}
    unlink(CV_NATIVE_REQ);cvNativeWanted=0;
    if(sscanf(req,"%llu %u",&seq,&n)<1)return;
    if(!n)n=_appScale?_appScale:1;
    char path[160],tmp[176],json[512];int jl=0;
    uint32_t W=_width*n,H=_height*n;uint64_t t0=nowNS(),t1=t0,t2=t0;BOOL ok=NO;const char *why="";
    if(n<1 || n>3)why="scale must be 1..3";
    else {
        ok=[self renderNative:root scale:n why:&why];
        {
            t1=nowNS();
            if(!ok){}
            else {
                size_t row=_api.rowBytes(_nativeBuffer);const unsigned char *px=_api.data(_nativeBuffer);
                snprintf(path,sizeof(path),"/frames/frostline-native-shot-%llu.bgra",seq);snprintf(tmp,sizeof(tmp),"%s.tmp",path);
                int out=px && row>=(size_t)W*4 ? open(tmp,O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC,0644) : -1;
                if(out<0){ok=NO;why="write failed";}
                else {
                    for(uint32_t y=0;y<H && ok;y++)if(write(out,px+(size_t)y*row,(size_t)W*4)!=(ssize_t)W*4){ok=NO;why="write failed";}
                    close(out);if(ok && rename(tmp,path)){ok=NO;why="rename failed";}
                }
                t2=nowNS();
            }
        }
    }
    jl=snprintf(json,sizeof(json),"{\"seq\":%llu,\"ok\":%s,\"w\":%u,\"h\":%u,\"scale\":%u,\"format\":\"bgra\",\"render_ms\":%.1f,"
        "\"write_ms\":%.1f,\"error\":\"%s\"}\n",seq,ok?"true":"false",W,H,n,(t1-t0)/1e6,(t2-t1)/1e6,why);
    snprintf(path,sizeof(path),"/frames/frostline-native-shot-%llu.json",seq);snprintf(tmp,sizeof(tmp),"%s.tmp",path);
    int out=open(tmp,O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC,0644);
    if(out>=0){if(write(out,json,(size_t)jl)!=jl){}close(out);rename(tmp,path);}
    fprintf(stderr,"frostline-native-shot seq=%llu ok=%d %ux%u scale=%u render_ms=%.1f write_ms=%.1f %s\n",seq,ok,W,H,n,(t1-t0)/1e6,(t2-t1)/1e6,why);
}
static int cvPacingMode(void) {
    static int mode=-1;
    if(mode<0){const char *v=getenv("FROSTLINE_FRAME_PACING");mode=!v?0:!strcmp(v,"damage")?2:!strcmp(v,"diag")?1:0;}
    return mode;
}
- (void)pacingCollect:(uint64_t *)hashOut commits:(uint64_t *)commitsOut {
    uint32_t ids[CVGCAOwnedPortraitMaxLayers+1];NSUInteger n=0;
    if(_context.contextId)ids[n++]=_context.contextId;
    for(NSUInteger i=0;i<_portraitCount && n<CVGCAOwnedPortraitMaxLayers+1;i++)ids[n++]=_portraitRecords[i].context_id;
    uint64_t h=1469598103934665603ull,commits=0;
    for(NSUInteger i=0;i<n;i++) {
        void *c=_pcById(ids[i]);uint32_t changed=0,commit=0;
        if(c){changed=_pcChanged(c);commit=_pcCommit(c);_pcRelease(c);}
        h=(h^ids[i])*1099511628211ull;h=(h^changed)*1099511628211ull;
        if(_pcLastId[i]==ids[i] && commit>=_pcLastCommit[i])commits+=commit-_pcLastCommit[i];
        _pcLastId[i]=ids[i];_pcLastCommit[i]=commit;
    }
    *hashOut=h;*commitsOut=commits;
}
- (void)pacingStats:(uint64_t)now {
    static unsigned lines;
    if(!_pcStatNS){_pcStatNS=now;return;}
    if(now-_pcStatNS<1000000000ull)return;
    if(lines++<4096)
        fprintf(stderr,"frostline-pacing mode=%s window_ms=%llu ticks=%llu skips=%llu renders=%llu copies=%llu commits=%llu render_ms=%.1f max_render_ms=%.1f noop_holds=%llu anim_wakes=%llu anim_forced=%llu anim_dropped=%llu input_boosts=%llu boost_hits=%llu quiet_enters=%llu quiet_wakes=%llu/%llu/%llu/%llu quiet_chains=%d rest_beats=%llu rest_breaks=%llu/%llu glass_redraws=%llu/%llu\n",
            cvPacingMode()==2?"damage":"diag",(unsigned long long)((now-_pcStatNS)/1000000ull),(unsigned long long)_pcTicks,
            (unsigned long long)_pcSkips,(unsigned long long)_pcRenders,(unsigned long long)_pcCopies,(unsigned long long)_pcCommits,
            _pcRenderNS/1e6,_pcMaxRenderNS/1e6,(unsigned long long)_pcNoopHolds,(unsigned long long)cvclk.wakes,(unsigned long long)cvclk.forced,(unsigned long long)cvclk.dropped,
            (unsigned long long)cvBoosts,(unsigned long long)cvBoostHits,(unsigned long long)atomic_load(&cvQuietEnters),
            (unsigned long long)atomic_load(&cvQuietWakes[0]),(unsigned long long)atomic_load(&cvQuietWakes[1]),(unsigned long long)atomic_load(&cvQuietWakes[2]),
            (unsigned long long)atomic_load(&cvQuietWakes[3]),atomic_load(&cvQuietChains),(unsigned long long)_pcRestBeats,
            (unsigned long long)atomic_load(&cvRestBreaks[0]),(unsigned long long)atomic_load(&cvRestBreaks[1]),
            (unsigned long long)cvGlassRedraw.refreshes,(unsigned long long)cvGlassRedraw.redraws);
    _pcStatNS=now;_pcRestBeats=0;_pcTicks=_pcSkips=_pcRenders=_pcCopies=_pcCommits=_pcRenderNS=_pcMaxRenderNS=_pcNoopHolds=0;
}
/* scene tap (DESIGN-scene-stream phase A; scene_tap.h, scene_tap_qc.h): while a host reader holds the lease on
 * /frames/scene.demand, each pacing tick walks the contexts whose changed seed moved and appends FLS1 messages to the ring
 * /frames/scene.fls1 (images first, then the commit that names them; a CLOCK a second, and at once when the clock's rate changes). No lease, no page or a torn page:
 * nothing runs. A pin self-check that fails turns it off for the device. */
#include "scene_tap_qc.h"
#include "scene_glass.h"
static struct { int init, active, refused_logged, wfail, armed, res_logged; uint32_t w, h; st_tap t; stq q; st_ring r; st_demand d; st_buf out; uint64_t clockNS, statNS, walkNS, walks;
                 uint64_t settle[STQ_SETTLE_WALKS + 2]; uint64_t after[3]; double media_at, clockRate, clockMedia; stg_state glass; const fg_said_table *(*said)(unsigned); } cvst;   /* settle: renders by extra walks made before them; the last, still moving after them */
/* a ring write that fails (ENOSPC, EIO): the viewer's state is no longer ours, so the next commit is a SNAPSHOT, and the
 * tick counts as a strike (st_tick_end) so a full /frames is not re-walked every tick */
static int cvst_put(const uint8_t *m, size_t n) {
    if (st_ring_put(&cvst.r, m, n)) { cvst.t.snapshot = 1; cvst.wfail = 1; return -1; }
    return 0;
}
static int cvst_emit(void *ctx, const uint8_t *m, size_t n) { (void)ctx; return cvst_put(m, n); }
static int cvst_room(void *ctx, size_t n, size_t keep) { (void)ctx; return st_demand_room(&cvst.d, &cvst.r, n, keep); }
static int cvst_u32cmp(const void *a, const void *b) { uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b; return x < y ? -1 : x > y; }
/* the lease ended (or the tap turned off): BYE, the ring back to its header, every buffer freed */
static void cvst_end(const char *why) {
    if (cvst.active) { st_buf m = {0}; st_msg_bye(&m, why); cvst_put(m.p, m.n); free(m.p); st_ring_end(&cvst.r); }   /* else no fd is open */
    cvst.active = 0;
    if (cvst.init > 0) { st_tap_free(&cvst.t); stq_free(&cvst.q); free(cvst.out.p); memset(&cvst.out, 0, sizeof cvst.out); cvst.init = 0; }
}
/* IOSurface contents for the reader: IOSurface's own calls (dlsym: a runtime without IOSurface tiles surfaces), each ref checked
 * to be an IOSurface before any call on it and to be held by a guest process in this DisplayHost's surface server (iosurface_remote.c
 * cv_iosurface_guest_held: a surface only DisplayHost holds, looked up by id as the compositor, is never read: SEC-3280; own: the
 * one it made for a snapshot's slot, which no guest can name: scene_tap_qc.h stq_stand_in), locked
 * read-only (kIOSurfaceLockReadOnly) as Surface::opacity_at locks it. The reader checks the geometry against the allocation. */
static struct { int looked; unsigned long (*type)(void); unsigned long (*typeOf)(const void *); uint32_t (*seed)(void *);
    int (*lock)(void *, uint32_t, uint32_t *), (*unlock)(void *, uint32_t, uint32_t *); void *(*base)(void *);
    size_t (*bpr)(void *), (*w)(void *), (*h)(void *), (*alloc)(void *), (*planes)(void *); uint32_t (*fmt)(void *), (*id)(void *);
    void *(*pbase)(void *, size_t); size_t (*pbpr)(void *, size_t), (*pw)(void *, size_t), (*ph)(void *, size_t);   /* of a plane; missing: such surfaces are tiled */
    int (*held)(uint32_t); } cvxs;
static int cvxs_ok(uintptr_t ref) { return ref && cvxs.typeOf((const void *)ref) == cvxs.type(); }
static uint32_t cvxs_seed(uintptr_t ref) { return cvxs_ok(ref) ? cvxs.seed((void *)ref) : 0; }
static int cvxs_lock(uintptr_t ref, stq_surf_px *px, int own) {
    if (!cvxs_ok(ref) || (!own && cvxs.held(cvxs.id((void *)ref)) != 1) || cvxs.lock((void *)ref, 1, NULL)) return -1;
    void *s = (void *)ref; size_t sw = cvxs.w(s), sh = cvxs.h(s), pl = cvxs.planes(s);
    px->base = (const uint8_t *)cvxs.base(s); px->rb = cvxs.bpr(s); px->alloc = cvxs.alloc(s);
    px->w = sw > 0xffffffffu ? 0 : (uint32_t)sw; px->h = sh > 0xffffffffu ? 0 : (uint32_t)sh; px->fourcc = cvxs.fmt(s);
    px->planes = pl > 0xffffffffu ? 0xffffffffu : (uint32_t)pl;
    if (pl == 2 && cvxs.pbase && cvxs.pbpr && cvxs.pw && cvxs.ph) for (size_t i = 0; i < 2; i++) {
        size_t w = cvxs.pw(s, i), h = cvxs.ph(s, i);
        px->plane[i].px = (const uint8_t *)cvxs.pbase(s, i); px->plane[i].rb = cvxs.pbpr(s, i);
        px->plane[i].w = w > 0xffffffffu ? 0 : (uint32_t)w; px->plane[i].h = h > 0xffffffffu ? 0 : (uint32_t)h; }
    return 0;
}
static void cvxs_unlock(uintptr_t ref) { cvxs.unlock((void *)ref, 1, NULL); }
static void cvxs_wire(stq *q) {
    if (!cvxs.looked) {
        cvxs.looked = 1;
#define XS(f, n) *(void **)&cvxs.f = dlsym(RTLD_DEFAULT, n)
        XS(type, "IOSurfaceGetTypeID"); XS(typeOf, "CFGetTypeID"); XS(seed, "IOSurfaceGetSeed"); XS(lock, "IOSurfaceLock");
        XS(unlock, "IOSurfaceUnlock"); XS(base, "IOSurfaceGetBaseAddress"); XS(bpr, "IOSurfaceGetBytesPerRow");
        XS(w, "IOSurfaceGetWidth"); XS(h, "IOSurfaceGetHeight"); XS(fmt, "IOSurfaceGetPixelFormat"); XS(id, "IOSurfaceGetID");
        XS(pbase, "IOSurfaceGetBaseAddressOfPlane"); XS(pbpr, "IOSurfaceGetBytesPerRowOfPlane"); XS(pw, "IOSurfaceGetWidthOfPlane"); XS(ph, "IOSurfaceGetHeightOfPlane");
        XS(alloc, "IOSurfaceGetAllocSize"); XS(planes, "IOSurfaceGetPlaneCount"); XS(held, "cv_iosurface_guest_held");
#undef XS
        if (!(cvxs.type && cvxs.typeOf && cvxs.seed && cvxs.lock && cvxs.unlock && cvxs.base && cvxs.bpr && cvxs.w && cvxs.h && cvxs.fmt &&
              cvxs.id && cvxs.alloc && cvxs.planes && cvxs.held)) {
            cvxs.looked = -1; fprintf(stderr, "frostline-scene-tap surfaces tiled: IOSurface calls or the surface server missing\n"); }
    }
    if (cvxs.looked > 0) { q->surf_seed = cvxs_seed; q->surf_lock = cvxs_lock; q->surf_unlock = cvxs_unlock; }
}
/* the name of one of QuartzCore's atoms (stq.atom): CAAtomGetString gives the CFString it keeps for it */
static size_t cvst_atom(uint32_t a, char *out, size_t cap) {
    static CFStringRef (*name)(uint32_t); static int looked;
    if (!looked) { looked = 1; *(void **)&name = dlsym(RTLD_DEFAULT, "CAAtomGetString"); }
    CFStringRef s = name && a ? name(a) : NULL;
    return s && CFGetTypeID(s) == CFStringGetTypeID() && CFStringGetCString(s, out, (CFIndex)cap, kCFStringEncodingASCII) ? strlen(out) : 0;
}
/* how fast media runs against the host's clock now (scene_tap.h st_clock_rate) */
static double cvst_rate(void) {
    static const uint64_t *page; static double n; static int looked;
    if (!looked) {
        looked = 1;
        const char *e = getenv("FROSTLINE_TIME_SCALE"); n = e ? atof(e) : 1;
        page = cvstep_map_page(getenv("FROSTLINE_TIME_PAGE"), "");
        if (page && page[1] != 0x3247415053544632ull) page = NULL;   /* TimePage.MAGIC */
    }
    return st_clock_rate(page, n, cvstep_on() && atomic_load_explicit(&cvStepCtl->take, memory_order_acquire));
}
static void cvst_tick(void *image, void *(*byId)(uint32_t), void (*rel)(void *), uint32_t (*changed)(void *), uint32_t (*commit)(void *), const uint32_t *ids,
                      unsigned n, uint32_t owned, uint32_t w, uint32_t h, unsigned scale, uint64_t now) {
    if (cvst.init < 0) return;
    int dem = st_demand_poll(&cvst.d, "/frames/scene.demand", now);
    int why = st_demand_refusal(&cvst.d);
    if (why) fprintf(stderr, "frostline-scene-tap demand page refused: why=%d (1 not a file, 2 short, 4 links, 8 owner, 16 writable)\n", why);
    if (!dem) { if (cvst.active || cvst.init) cvst_end("lease ended"); return; }
    if (!cvst.init) {
        void (*lk)(void *) = dlsym(image, "CARenderContextLock"), (*ulk)(void *) = dlsym(image, "CARenderContextUnlock");
        void *(*root)(void *) = dlsym(image, "CARenderContextGetRootLayer");
        Dl_info at; const stq_pins *pins = root && dladdr((void *)root, &at) ? stq_pins_for(fl_anchor_image_uuid(at.dli_fbase)) : NULL;
        if (!pins) { cvst.init = -1; fprintf(stderr, "frostline-scene-tap off: no numbers for this iOS\n"); return; }
        if (st_tap_init(&cvst.t) || stq_init(&cvst.q, pins, byId, rel, lk, ulk, root)) {
            cvst.init = -1; fprintf(stderr, "frostline-scene-tap off\n"); return; }
        cvst.q.changed = changed; cvst.q.commit = commit; cvst.q.emit = cvst_emit; cvst.q.room = cvst_room; cvst.q.atom = cvst_atom; cvxs_wire(&cvst.q); cvst.init = 1;
        memset(&cvst.glass, 0, sizeof cvst.glass); *(void **)&cvst.said = dlsym(RTLD_DEFAULT, "frostline_glass_said");
        /* glass B's resolver (portal and match-animation sources); FROSTLINE_SCENE_RESOLVER=0 leaves it off (C21's baseline) */
        const char *re = getenv("FROSTLINE_SCENE_RESOLVER"); if (!re) re = getenv("FROSTLINE_CHILD_ENV_FROSTLINE_SCENE_RESOLVER");
        if (re && !strcmp(re, "0") && cvst.q.res == 1) cvst.q.res = 0;
        cvst.res_logged = 0;
    }
    if (stq_check(&cvst.q, owned, w, h) != 1) {
        if (cvst.q.ok < 0 && !cvst.refused_logged) { cvst.refused_logged = 1; fprintf(stderr, "frostline-scene-tap refused: pins do not match this runtime\n"); }
        return;
    }
    if (st_held(&cvst.t, now)) return;   /* resting after a refused commit */
    if (!cvst.active) {
        if (st_ring_open(&cvst.r, "/frames/scene.fls1", "/frames/scene.tick", 32ull << 20, now)) return;
        cvst.active = 1; dem = 2;
    }
    int form = st_demand_form(&cvst.d, now); if (form != cvst.q.form) { cvst.q.form = form; dem = 2; }   /* what is said changes: from the start */
    if (w != cvst.w || h != cvst.h) { cvst.w = w; cvst.h = h; dem = 2; }   /* the phone was folded: a new screen, from the start */
    st_demand_slowest(&cvst.d, &cvst.r, now);   /* pictures wait for this reader */
    double now_media = CACurrentMediaTime(), media = stq_commit_media(cvst.media_at, now_media, cvst.t.media);   /* the commit's */
    cvst.wfail = 0;
    if (dem == 2) {
        cvst.t.snapshot = 1;
        st_buf m = {0}; st_msg_hello(&m, w, h, scale, now_media, now, 0, NULL); cvst_put(m.p, m.n); free(m.p);
    }
    uint64_t t0 = nowNS();
    int rc = stq_commit(&cvst.q, &cvst.t, ids, n, owned, media, &cvst.out);
    if (rc == 1) cvst_put(cvst.out.p, cvst.out.n);
    int rest = st_tick_end(&cvst.t, rc, cvst.wfail, now);
    if (rest < 0) {   /* three strikes: off for this device */
        fprintf(stderr, "frostline-scene-tap off: %s\n", rc < 0 ? "commits refused (caps)" : "ring writes failed"); cvst_end("refused"); cvst.init = -1; return; }
    if (rest) fprintf(stderr, "frostline-scene-tap %s: resting %llu s\n", rc < 0 ? "refused a commit" : "ring write failed",
                      (unsigned long long)(ST_BACKOFF_NS / 1000000000ull));
    cvst.walkNS += nowNS() - t0; cvst.walks++;
    /* fixed strings, no values (C19, C23). res < 0 always comes with res_off 1 (a pin is missing) or 2 (a table check failed):
     * stq_init sets both together; the second string is the fallback only if that ever changed */
    if (cvst.q.res < 0 && !cvst.res_logged) {
        cvst.res_logged = 1;
        fprintf(stderr, "frostline-scene-tap resolver off: %s\n", cvst.q.res_off == 1 ? "a pin is missing" : "a table check failed"); }
    double rate = cvst_rate();
    if (st_clock_due(rate, cvst.clockRate, now_media, cvst.clockMedia, now, cvst.clockNS)) {
        cvst.clockNS = now; cvst.clockRate = rate; cvst.clockMedia = now_media;
        st_buf m = {0}; st_msg_clock(&m, now_media, now, rate, 0); cvst_put(m.p, m.n); free(m.p); }
    if (now - cvst.statNS >= 5000000000ull) {
        if (cvst.statNS) fprintf(stderr, "frostline-scene-tap walks=%llu walk_ms=%.2f layers=%llu skipped_ctx=%llu img_new=%llu img_kb=%llu unsupported=%llu commits=%llu bytes=%llu refused=%llu surf_reads=%llu surf_hits=%llu surf_cpu_ms=%.2f surf_kb=%llu surf_other=%llu surf_wait=%llu surf_spent=%llu surf_seeds=%llu surf_checks=%llu scratch_kb=%llu settle=%llu/%llu/%llu/%llu after=%llu/%llu/%llu ring_waits=%llu\n",
            (unsigned long long)cvst.walks, cvst.walkNS / 1e6, (unsigned long long)cvst.q.layers, (unsigned long long)cvst.q.skipped_ctx,
            (unsigned long long)cvst.q.img_new, (unsigned long long)(cvst.q.img_bytes >> 10), (unsigned long long)cvst.q.unsupported,
            (unsigned long long)cvst.t.commits, (unsigned long long)cvst.t.bytes, (unsigned long long)cvst.t.refused,
            (unsigned long long)cvst.q.surf_reads, (unsigned long long)cvst.q.surf_hits, cvst.q.surf_ns / 1e6,
            (unsigned long long)(cvst.q.surf_bytes >> 10), (unsigned long long)cvst.q.surf_other, (unsigned long long)cvst.q.surf_wait, (unsigned long long)cvst.q.surf_spent, (unsigned long long)cvst.q.surf_seeds, (unsigned long long)cvst.q.surf_checks,
            (unsigned long long)(cvst.q.scratch_cap >> 10), (unsigned long long)cvst.settle[0], (unsigned long long)cvst.settle[1],
            (unsigned long long)cvst.settle[2], (unsigned long long)cvst.settle[3], (unsigned long long)cvst.after[0],
            (unsigned long long)cvst.after[1], (unsigned long long)cvst.after[2], (unsigned long long)cvst.q.ring_waits);   /* after: no walk / one / one skipped for time */
        if (cvst.statNS) {   /* glass B: counts only (C19), and each walked context's lock hold, p50/p99 of the last 4096 (C21) */
            static uint32_t hs[4096]; size_t hn = cvst.q.nhold < 4096 ? (size_t)cvst.q.nhold : 4096;
            memcpy(hs, cvst.q.hold, hn * sizeof hs[0]); qsort(hs, hn, sizeof hs[0], cvst_u32cmp);
            fprintf(stderr, "frostline-scene-tap resolver=%d hit=%llu miss=%llu xctx=%llu cap=%llu cycle=%llu moved=%llu bad=%llu flags=%llu hold_us=%.1f/%.1f\n",
                cvst.q.res, (unsigned long long)cvst.q.res_hit, (unsigned long long)cvst.q.res_miss, (unsigned long long)cvst.q.res_xctx,
                (unsigned long long)cvst.q.res_cap, (unsigned long long)cvst.q.res_cycle, (unsigned long long)cvst.q.res_moved,
                (unsigned long long)cvst.q.res_bad, (unsigned long long)cvst.q.res_flags,
                hn ? hs[hn / 2] / 1e3 : 0.0, hn ? hs[hn * 99 / 100] / 1e3 : 0.0);
            /* the refused portal descriptions by reason (stq_portal_why: bits 5 6 7 8, 9 and up, opacity scale), and by sole reason */
            const uint64_t *fw = cvst.q.res_fwhy, *fs = cvst.q.res_fsole;
            fprintf(stderr, "frostline-scene-tap portal-refused why=%llu/%llu/%llu/%llu/%llu/%llu sole=%llu/%llu/%llu/%llu/%llu/%llu\n",
                (unsigned long long)fw[0], (unsigned long long)fw[1], (unsigned long long)fw[2], (unsigned long long)fw[3],
                (unsigned long long)fw[4], (unsigned long long)fw[5],
                (unsigned long long)fs[0], (unsigned long long)fs[1], (unsigned long long)fs[2], (unsigned long long)fs[3],
                (unsigned long long)fs[4], (unsigned long long)fs[5]);
        }
        cvst.statNS = now; cvst.walks = 0; cvst.walkNS = 0; memset(cvst.settle, 0, sizeof cvst.settle); memset(cvst.after, 0, sizeof cvst.after);
    }
}

/* L4-0071 diagnostic (FROSTLINE_COMMIT_PROBE=1 only): a 1 ms poll of the same render-context seeds the pacing gate reads,
 * logging every changed-seed move with a monotonic timestamp (capped at 20000 lines). Measures the app's own frame cadence
 * independently of the display clock. Never enabled by default. */
static volatile uint32_t cvProbeIds[CVGCAOwnedPortraitMaxLayers+1]; static volatile unsigned cvProbeCount;
static void *(*cvProbeById)(uint32_t); static uint32_t (*cvProbeChanged)(void *),(*cvProbeCommit)(void *); static void (*cvProbeRelease)(void *);
static void *cvCommitProbe(void *unused){
    (void)unused;pthread_setname_np("frostline.commit-probe");
    uint32_t last[CVGCAOwnedPortraitMaxLayers+1]={0},lastc[CVGCAOwnedPortraitMaxLayers+1]={0},lastId[CVGCAOwnedPortraitMaxLayers+1]={0};unsigned lines=0;
    while(lines<20000){
        unsigned n=cvProbeCount;
        for(unsigned i=0;i<n && i<CVGCAOwnedPortraitMaxLayers+1;i++){
            uint32_t id=cvProbeIds[i];void *c=id?cvProbeById(id):NULL;if(!c)continue;
            uint32_t ch=cvProbeChanged(c),cm=cvProbeCommit(c);cvProbeRelease(c);
            if(lastId[i]==id && (ch!=last[i] || cm!=lastc[i])){
                fprintf(stderr,"frostline-commit-probe t=%llu ctx=%u changed=%u commit=%u\n",(unsigned long long)nowNS(),id,ch,cm);lines++;}
            lastId[i]=id;last[i]=ch;lastc[i]=cm;
        }
        usleep(1000);
    }
    return NULL;
}
/* one scene tap tick over the display context and the portrait contexts. pacingWantsFrame runs one, and arms a second that
 * renderReservedRoot runs just before the render: the bridge reaches the render several steps later (lease checks, capture,
 * flush and synchronize), and an app commit landing in that gap was drawn in the frame but missing from the stream until
 * the next tick (MEASURED, Wikipedia article swipes: 67 of 342 motion frames showed a state no COMMIT carried). The second
 * walk skips every context whose changed seed did not move, so with nothing new it costs only the seed reads. */
- (void)sceneTapTick:(uint64_t)now {
    uint32_t sids[CVGCAOwnedPortraitMaxLayers+1];unsigned sn=0;if(_context.contextId)sids[sn++]=_context.contextId;
    for(NSUInteger si=0;si<_portraitCount && sn<CVGCAOwnedPortraitMaxLayers+1;si++)sids[sn++]=_portraitRecords[si].context_id;
    cvst_tick(_image,_pcById,_pcRelease,_pcChanged,_pcCommit,sids,sn,_context.contextId,_width,_height,_appScale?_appScale:1,now);
}
/* #3372: a commit that reached a walked context after the walk next to the render (or whose layers were in before its changed
 * seed moved) is drawn by the render but was not in the stream: the moved contexts are walked again, at most
 * STQ_SETTLE_WALKS times (stq_settle). MEASURED, Wikipedia feed swipes: 18 of 18 frames whose stream was a commit behind. */
static void cvst_settle_walk(void *s){[(__bridge CVGenuineCAOutput *)s sceneTapTick:nowNS()];}
/* the walk next to the render and its settle walks share one visit and digest budget (stq_render_begin, SEC-3376 F3) */
- (void)sceneTapRender {
    stq_render_begin(&cvst.q);[self sceneTapTick:nowNS()];[self sceneTapSettle];stq_render_end(&cvst.q);
}
/* what the render drew and no walk can know, stamped with the render's media as the walk after it is: where UIKit's presentation modifiers put
 * their layers (stq_mods_commit), then each glass (scene_glass.h) */
static void cvst_drawn(double render, uint32_t owned) {
    if (cvst.t.snapshot || cvst.wfail || st_held(&cvst.t, nowNS())) return;
    if (stq_mods_commit(&cvst.q, &cvst.t, stq_after_media(render, cvst.t.media), owned, &cvst.out) == 1) cvst_put(cvst.out.p, cvst.out.n);
    const fg_said_table *g = cvst.said ? cvst.said(sizeof(fg_said)) : NULL;
    if (!g || cvst.t.snapshot || cvst.wfail) return;
    if (stg_commit(&cvst.glass, &cvst.t, g, stq_after_media(render, cvst.t.media), owned, &cvst.out) == 1) cvst_put(cvst.out.p, cvst.out.n);
}
/* the walk after the render (stq_after_render), stamped with the render's media: the page pairs it with that picture. With too
 * little time left before the frame's deadline it is not made; a render that then had a moved context counts in after[2]. */
- (void)sceneTapAfterRender:(uint64_t)deadline {
    if(cvst.init!=1 || !cvst.active)return;
    if(!stq_after_time(nowNS(),deadline,cvst.walkNS,cvst.walks)){cvst.after[stq_moved(&cvst.q)?2:0]++;cvst_drawn(cvclk.on?cvclk.media:0,_context.contextId);return;}
    unsigned k=stq_after_render(&cvst.q,&cvst.media_at,cvclk.on?cvclk.media:0,cvst.t.media,cvst_settle_walk,(__bridge void *)self);
    cvst.after[k?1:0]++;
    cvst_drawn(cvclk.on?cvclk.media:0,_context.contextId);
}
- (void)sceneTapSettle {
    if(cvst.init!=1 || !cvst.active)return;
    unsigned k=stq_settle(&cvst.q,cvst_settle_walk,(__bridge void *)self,STQ_SETTLE_WALKS);
    if(k==STQ_SETTLE_WALKS && stq_moved(&cvst.q))k++;
    cvst.settle[k]++;
}
/* cvUnseen's tick: YES when the damage query was enough. Everything that asks for a picture, or for an update of its own, says no here */
- (BOOL)unseenTick:(uint64_t)now damage:(BOOL)damage asked:(BOOL)asked {
    int alone=!asked && cvdmg.mode && !cvdmg.undrawnOff && cvDemand.installed && _previous && cvclk.on && !(cvclk.next<1e300) && !cvclk.due &&
        !cvdmg.settleFull && !cvdmg.glassAnim && cvdmg.fallback<=0 && !(cvdmg.carry[2]>0) && !cvGlassRedraw.pending && _pcSettle<=0 &&
        now>=cvInputUntilNS && !(cvBoostUntilNS && now<cvBoostUntilNS) && !cvbl_kept && !cvbl_due(now) && !cvst.active && !cvstep_rendering() &&
        !cvNativeRequested() && !cvNativeRecording() && !cvNRecOn && !cvDemandPending();
    if(!cvunseen_skip(&cvUnseen,now,alone,damage) || !cvDemandSuppressed())return NO;
    int32_t box[4]={0};uint32_t seed=0;int tail=cvdmg.animTail,ok=0;
    void *c=_pcById(_context.contextId);ok=cvdmg_collect(c,_width,_height,box,&seed);if(c)_pcRelease(c);
    if(!ok || cvdmg.lastAnim){cvdmg.animTail=tail;return NO;}   /* the tick's own query asks again: the baseline did not move */
    cvdmg.prev=seed;
    if(box[2]>0 && box[3]>0){
        cvact_publish((uint32_t)_width,(uint32_t)_height,box,nowNS(),0,cvDemand.st.served);
        if(!cvDemand.refresh)cvdmg_rect_union(cvdmg.undrawn,box);
        cvdmg_rect_union(cvUnseen.box,box);cvbl_undrawn(box,0);cvbl_turn(now,box,0,1);
    }
    cvunseen_skipped(&cvUnseen);
    return YES;
}
- (BOOL)pacingWantsFrame {
    static int probe=-1;
    if(probe<0){probe=getenv("FROSTLINE_COMMIT_PROBE") && !strcmp(getenv("FROSTLINE_COMMIT_PROBE"),"1") && _pcReady;
        if(probe){cvProbeById=_pcById;cvProbeChanged=_pcChanged;cvProbeCommit=_pcCommit;cvProbeRelease=_pcRelease;
            pthread_t th;if(!pthread_create(&th,NULL,cvCommitProbe,NULL))pthread_detach(th);}}
    if(probe){unsigned n=0;if(_context.contextId)cvProbeIds[n++]=_context.contextId;
        for(NSUInteger i=0;i<_portraitCount && n<CVGCAOwnedPortraitMaxLayers+1;i++)cvProbeIds[n++]=_portraitRecords[i].context_id;cvProbeCount=n;}
    int mode=cvPacingMode();
    if(!mode || !_pcReady){if(cvbl_look_again(nowNS()))cvdmg.settleFull=1;return YES;}   /* no clock: every tick draws, and what is kept goes out all the same */
    uint64_t wakeGen=atomic_load(&cvWakeGen);   /* lab 3 v171: before the flush and the seed read (see cvQuietWake) */
    [CATransaction flush];
    uint64_t now=nowNS(),h=0,commits=0;
    [self pacingCollect:&h commits:&commits];
    [self sceneTapTick:now];cvst.armed=1;   /* scene tap; renderReservedRoot walks again just before the render (sceneTapTick) */
    _pcTicks++;_pcCommits+=commits;
    BOOL damage=h!=_pcSeedHash;
    /* lab 3 v175 rest beat. MEASURED (v174 profile, still Settings, kit J): the 1 s
     * heartbeat below was the only render on a still screen: with damage on, it re-renders a no-op damage box (or nothing, when
     * QuartzCore's damage is empty) after two lease validations (16 mach_port_type calls, ~80 Linux syscalls/s), two scene snapshots, a watchdog arm,
     * a CA flush + synchronize and a record row. While the last render proved the presented frame current (_pcRestEqual: empty
     * QuartzCore damage, or a composed frame equal to it) and nothing else asks for a frame (no seed damage, settle, input window
     * or boost, animation-clock time, glass easing, carried box, settle-full, native shot or record), the heartbeat stretches
     * to FROSTLINE_PACING_REST_BEAT_MS (default 5000). A commit or input wakes the quiet clock and its seeds or input window
     * render at once, so a real change is not delayed; only a pixel change with none of those signals waits up to the rest
     * beat. The bridge also renders at once when the live lease generation moves (provider_bridge.m). 1000 = the old heartbeat. */
    static long restBeatMs=-1;
    if(restBeatMs<0){const char *v=getenv("FROSTLINE_PACING_REST_BEAT_MS");restBeatMs=v?strtol(v,NULL,10):5000;
        if(restBeatMs<1000)restBeatMs=1000;if(restBeatMs>60000)restBeatMs=60000;
        fprintf(stderr,"frostline-pacing rest beat %ld ms%s\n",restBeatMs,restBeatMs==1000?" (off: the 1 s heartbeat)":"");}
    int breaks=atomic_exchange(&cvRestBreak,0);BOOL broke=breaks!=0;   /* lab 3 v177: a lease or glass hint change since the last tick */
    if(broke)_pcRestEqual=NO;
    static int (*glassRefresh)(void);static int refreshLooked;
    if(!refreshLooked){refreshLooked=1;glassRefresh=(int (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_glass_hint_refresh");}
    BOOL glassRedraw=cvGlassRedrawGate((breaks&CV_REST_BREAK_GLASS)!=0,glassRefresh,now,&cvdmg.settleFull);   /* review 11-22 */
    static int (*glassServices)(void);static int glassLooked;
    if(!glassLooked){glassLooked=1;glassServices=(int (*)(void))dlsym(RTLD_MAIN_ONLY,"cv_glass_hint_services");}
    BOOL rest=restBeatMs>1000 && mode==2 && _pcRestEqual && !damage && cvRestInputsQuiet(glassServices!=NULL,glassServices?glassServices():0) && _pcSettle<=0 && now>=cvInputUntilNS &&
        !(cvBoostUntilNS && now<cvBoostUntilNS) && cvRestSignalsQuiet(cvclk.on,cvclk.next<1e300,cvGlassRedraw.pending) && !cvNativeWanted && !cvNRecOn &&
        !(cvdmg.mode && (cvdmg.carry[2]>0 || cvdmg.glassAnim || (cvdmg.settleMs && cvdmg.clippedSinceFull)));
    uint64_t beatNS=rest?(uint64_t)restBeatMs*1000000ull:1000000000ull;
    cvPace.beatNS=beatNS;
    BOOL heartbeat=now-_pcLastRenderNS>=1000000000ull;
    if(rest && heartbeat && now-_pcLastRenderNS<beatNS)_pcRestBeats++;
    BOOL want=mode==1 || damage || broke || glassRedraw || _pcSettle>0 || now-_pcLastRenderNS>=beatNS || now<cvInputUntilNS;   /* canon4.12: input window */
    /* L4-0071: seeds that keep moving while every render reproduces the same pixels (MEASURED: an RN app detail page
     * commits ~360 times/s at rest, DisplayHost rendered 53 frames/s and 8/s differed). After FROSTLINE_PACING_NOOP_STREAK
     * (default 4) unchanged damage renders in a row, render at most every FROSTLINE_PACING_NOOP_MS (default 4 periods)
     * until a render changes pixels again; the damage stays pending (the seed baseline is not advanced), so the next
     * allowed tick renders it. A changed frame restores full rate at once. canon4.12: never inside the input-active window
     * (P140: injected input must find the refresh clock running). STOPGAP: remove when the gate reads QuartzCore's update region. */
    static long noopStreak=-1,noopMs=-1;
    if(noopStreak<0){const char *v=getenv("FROSTLINE_PACING_NOOP_STREAK");noopStreak=v?strtol(v,NULL,10):4;if(noopStreak<0)noopStreak=0;
        v=getenv("FROSTLINE_PACING_NOOP_MS");noopMs=v?strtol(v,NULL,10):-1;}
    /* L4-0085: with damage history (cvdmg.mode) the hold is replaced by the no-op box memo; it stays only as the fallback
     * when damage history is off or its pins were refused. A carried no-op box that has come due is rendered. */
    if(cvdmg.mode && cvdmg.carry[2]>0 && now-cvdmg.memoRenderNS>=4*(cvPace.periodNS?cvPace.periodNS:16667000ull))want=YES;
    if(cvdmg.mode && cvdmg.glassAnim)want=YES;   /* a glass face is easing (no commit drives it) */
    if(cvbl_look_again(now)){cvdmg.settleFull=1;want=YES;}   /* a page that turned black: is it black still (sw_backdrop_luma.h) */
    if(cvbl_due(now))want=YES;   /* a page that changed while nobody looked: the app hears of it all the same */
    if(cvNativeRequested())want=YES;   /* lab 3 v126: screenshot --native */
    if(cvFoldOwed())want=YES;   /* a fold is being shown, or its last picture is still there */
    {int wasRecording=cvNRecOn;if(cvNRecGateWants(wasRecording,cvNativeRecording(),cvNRecFrames,cvNRecFailed))want=YES;}   /* lab 3 v176/v177: a take's first frame */
    if(cvdmg.mode && cvdmg.settleMs && cvdmg.clippedSinceFull && now-cvdmg.lastChangeNS>=(uint64_t)cvdmg.settleMs*1000000ull){   /* L4-0089 */
        cvdmg.clippedSinceFull=0;cvdmg.settleFull=1;want=YES;}
    /* canon4.12 r14: L4-0071's hold is kept for the damage-off path (lab 4: without it dmgoff idles at 184-307 %). */
    if(mode==2 && want && noopStreak && _pcNoop>=(unsigned)noopStreak && !_pcSettle && now>=cvInputUntilNS && !cvdmg.mode) {
        uint64_t hold=noopMs>=0?(uint64_t)noopMs*1000000ull:4*(cvPace.periodNS?cvPace.periodNS:16667000ull);
        if(now-_pcLastRenderNS<hold){want=NO;_pcNoopHolds++;cvPace.holdUntilNS=_pcLastRenderNS+hold;}
    }
    /* L4-0094 animation clock: render at the first tick at or after QuartzCore's next update time */
    if(mode==2 && cvclk.on && cvclk.next<1e300){double m=cvclk.mediaTime();
        if(m>=cvclk.next){if(!want){cvclk.wakes++;if(cvclk.lines++<400)fprintf(stderr,"frostline-animclock wake t=%llu media=%.4f next=%.4f late_ms=%.2f\n",
                (unsigned long long)now,m,cvclk.next,(m-cvclk.next)*1e3);}
            want=YES;cvclk.due=1;}}
    if(cvunseen_due(&cvUnseen,now))want=YES;
    if(now<cvInputUntilNS)cvbl_pace_new();
    if(cvstep_rendering())want=YES;   /* lab 3 v180: a requested frame step always renders (after every hold rule) */
    if(cvDemandPending())want=YES;   /* r7: a pixel request or lease beat the compositor has not answered */
    cvActNoSignal=mode==2 && want && !damage && !broke && !glassRedraw && _pcSettle<=0 && now>=cvInputUntilNS &&
        !(cvBoostUntilNS && now<cvBoostUntilNS) && !cvclk.due && !cvstep_rendering() && !cvNativeRequested() && !cvNRecOn &&
        !(cvdmg.mode && (cvdmg.carry[2]>0 || cvdmg.glassAnim));
    BOOL unseen=mode==2 && want && [self unseenTick:now damage:damage asked:broke || glassRedraw];
    if(unseen){want=NO;_pcSeedHash=h;_pcRestEqual=NO;}
    else if(want)cvunseen_prepared(&cvUnseen,now);
    _pcPendingHash=h;
    if(mode==2) {
        if(!cvPace.periodNS){const char *us=getenv("FROSTLINE_HOSTED_FRAME_PERIOD_US");long u=us?strtol(us,NULL,10):16667;
            if(u<8000)u=8000;cvPace.periodNS=(uint64_t)u*1000ull;
            const char *g=getenv("FROSTLINE_PACING_GRID");cvPace.grid=!(g && !strcmp(g,"off"));}
        {uint64_t P=cvPace.periodNS;   /* L4-0094: the grid point nearest this tick */
         if(!cvPace.gridNS || now<cvPace.gridNS)cvPace.gridNS=now;
         else cvPace.gridNS+=(now+P/2-cvPace.gridNS)/P*P;}
        if(damage)cvPace.lastDamageNS=now;
        cvPace.lastTickRendered=want || unseen;if(want)cvPace.lastRenderStartNS=now;   /* a queried tick keeps the period too */
        /* lab 3 v171: nothing to do now and nothing can change without an event the quiet clock is woken by */
        cvPace.calmGen=wakeGen;
        cvPace.calm=cvQuietEnabled() && !want && !damage && !cvUnseen.owed && !cvbl_kept && _pcSettle<=0 && now>=cvInputUntilNS && !(cvBoostUntilNS && now<cvBoostUntilNS) &&
            now-cvPace.lastDamageNS>=(uint64_t)CV_QUIET_CALM_MS*1000000ull && !cvNativeWanted && !cvNRecOn &&
            !(cvst.active && stq_waits(&cvst.q)) &&   /* the scene tap still has pictures for a reader */
            !(cvdmg.mode && (cvdmg.carry[2]>0 || cvdmg.glassAnim || (cvdmg.settleMs && cvdmg.clippedSinceFull)));
        cvPace.active=1;
    }
    if(!want)_pcSkips++;
    /* L4-0094 diagnostic (with FROSTLINE_FRAME_TIMING, capped): every tick and why it rendered, so the fps analysis can tell a
     * tick with nothing new (no damage) from a missed one. dmg = render-context changed seeds moved since the last render */
    {static int on=-1;static unsigned n;if(on<0)on=getenv("FROSTLINE_FRAME_TIMING")!=NULL;
     if(on && n++<40000)fprintf(stderr,"frostline-tick t=%llu want=%d dmg=%d commits=%llu anim=%d\n",(unsigned long long)now,want,damage,(unsigned long long)commits,cvclk.due);}
    [self pacingStats:now];
    return want;
}
- (void)pacingRendered:(uint64_t)startNS copied:(BOOL)copied {
    if(!cvPacingMode() || !_pcReady)return;
    uint64_t now=nowNS(),cost=now-startNS;
    _pcRenders++;_pcRenderNS+=cost;if(cost>_pcMaxRenderNS)_pcMaxRenderNS=cost;
    _pcLastRenderNS=now;_pcSeedHash=_pcPendingHash;
    /* L4-0094: a due wake whose frame never reached the post-render island (held, refused) keeps the next time; after 8 such
     * wakes in a row it is dropped (the next render that runs sets it again) so a stale value cannot keep the clock busy */
    if(cvclk.due){cvclk.due=0;if(cvclk.hits!=cvclk.lastHits)cvclk.miss=0;else if(++cvclk.miss>=8){cvclk.miss=0;cvclk.next=HUGE_VAL;cvclk.dropped++;}}
    cvclk.lastHits=cvclk.hits;
    cvPublishAnimationPending();
    cvsw_stats();
    /* a changed frame keeps the next two ticks rendering: server-side animations move without a new commit */
    if(copied && cvBoostUntilNS){cvBoostUntilNS=0;cvBoostHits++;}   /* L4-0096: the input's first changed frame ends the boost */
    if(copied){_pcCopies++;_pcSettle=cvclk.on && !cvclk.settle?0:2;_pcNoop=0;}   /* L4-0094: the clock replaces the settle ticks */ else {if(_pcSettle>0)_pcSettle--;_pcNoop++;}
}
/* lab 4 L4-0141 (app-only): the provider's app child was replaced. Everything bound to the old child's scene goes (its roots,
 * the first/next/current/portrait lanes, the damage baseline, the generation and child it was bound to, the portrait epoch),
 * so the new child's first hosted frame is rendered and copied as a fresh provider's first frame is. The genuine server,
 * display, the owned remote context and buffer stay (process-owned, not child-bound). EBUSY while a render runs. */
- (int)resetForNextChild {
    @synchronized(self) {
        if(_busy || _firstHostedCalling || _nextHostedCalling || _currentCalling)return EBUSY;
        _firstHostedAttempted=NO;_firstHostedPending=NO;_firstHostedReadbackPending=NO;_firstHostedRoot=nil;_firstHostedCount=0;
        memset(&_firstHostedRecord,0,sizeof(_firstHostedRecord));memset(_firstHostedRecords,0,sizeof(_firstHostedRecords));
        _nextHostedReady=NO;_nextHostedReadbackPending=NO;memset(&_hostedResource,0,sizeof(_hostedResource));
        _hostedFirstSucceeded=NO;_currentMode=NO;_currentRetired=NO;_currentReadbackPending=NO;_currentRoot=nil;_currentPendingRoot=nil;
        memset(&_currentRecord,0,sizeof(_currentRecord));
        _portraitPreviousRoot=nil;_portraitMode=NO;_portraitBound=NO;_portraitEpoch=0;_portraitCount=0;
        memset(_portraitRecords,0,sizeof(_portraitRecords));
        _root=nil;_previous=nil;_generation=0;memset(&_child,0,sizeof(_child));
        cvPanelBuiltN=0;cvHostedBuiltN=0;cvHostedBuiltOrient=1;cvPanelPublishBuilt();   /* the next child's contexts are not this one's */
        _pcSeedHash=0;_pcPendingHash=0;_pcSettle=0;_pcNoop=0;_pcRestEqual=NO;
        memset(_pcLastCommit,0,sizeof(_pcLastCommit));memset(_pcLastId,0,sizeof(_pcLastId));
        cvclk.next=HUGE_VAL;cvclk.due=0;cvclk.miss=0;
        cvPublishAnimationPending();
        _rearmed=YES;
    }
    return 0;
}
- (void)dealloc {
    /* Owner retires admission and finishes all render calls before release.
     * Genuine server/display and image stay process-owned. Never destroy port,
     * stop the receiver or dlclose an ObjC image. Task exit reclaims them. */
    if(_buffer)CFRelease(_buffer);
    if(MACH_PORT_VALID(_port))mach_port_deallocate(mach_task_self(),_port);
}
@end

int cv_gca_reset_for_next_child(void *owner) {   /* lab 4 L4-0141 */
    if(!owner)return EINVAL;
    @autoreleasepool {@try{return [(__bridge CVGenuineCAOutput *)owner resetForNextChild];}@catch(NSException *e){(void)e;return EPROTO;}}
}

/* C entry point for display.c. Returns only genuine server/display readiness.
 * The owner publishes the port AFTER this succeeds and before UIS/UIKit loads. */
int cv_gca_provider_startup(const char *path,uint32_t width,uint32_t height,
    void **retained_owner,struct cv_gca_startup_result *out) {
    if(!path || !retained_owner || !out || *retained_owner)return EINVAL;
    memset(out,0,sizeof(*out));
    (void)cvstep_on();   /* lab 3 v180: with FROSTLINE_FRAME_STEP the page exists from startup (the runner waits for it) */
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
