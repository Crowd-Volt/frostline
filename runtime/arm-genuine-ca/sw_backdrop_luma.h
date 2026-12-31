/* glass 12-16: the software renderer measures backdrop luma, so UIKit's luma-driven glass and scroll-edge states work.
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, static RE; glass-gen phase O 0030 on lab 2; glass lane 12-16 on lab 4):
 *   - CA::OGL::update_backdrop_luma +0x265b2c walks the backdrop groups whose layers track luma (CABackdropLayer tracksLuma,
 *     tracksLumaWhileHidden, lumaSubrect, lumaUpdateRate). For each one due, it picks the group's capture surface, turns the
 *     layer's luma subrect into surface-local integer bounds, and calls the context's virtual calculate_average_luma(surface,
 *     bounds, block) (vtable +0x330 from the vptr). The block quantizes the value to 1/64 and sends BackdropDidChangeLuma
 *     (Mach message 40409) to the layer's client; UIKit then switches the glass material, label vibrancy and the scroll-edge
 *     pocket (ScrollEdgeEffectView.LuminanceAdjustment: replay the background over the content when the backdrop is light,
 *     darken the content when it is dark).
 *   - CA::OGL::SWContext inherits Context::calculate_average_luma +0x9788c, which returns false without calling the block.
 *     MetalContext has its own (+0x14fb80). So on Linux no luma ever reaches the app: UIKit stays in its light-backdrop state.
 *   - The Render::Update constructor +0xe8ab8 builds the update's capability word (+0x420) from two immediates, +0xe8cbc
 *     movz w8,#0x6,lsl #16 and +0xe8cc0 movz w10,#0x16,lsl #16. Bit 26 (0x4000000) gates luma tracking: preparing the
 *     tracked groups, keeping their captures for the measurement, and calling update_backdrop_luma at all. Neither word has it,
 *     so replacing the virtual alone produced no requests; with the bit, CA asks (phase O).
 * Rule: SWContext measures luma the way MetalContext does, on the CPU: the mean Rec.709 luma of the requested bounds of the
 * capture surface (premultiplied BGRA8, over black). CA keeps its own scheduling, update rates, subrects, quantization,
 * protected-content handling and Mach delivery; the block runs on a serial queue, off the render thread, as Metal completes it.
 * A request whose bounds hold no coverage at all (alpha 0 everywhere: a capture CA never drew) is declined, so the app keeps its
 * last state instead of being told the backdrop is black; but the status bar's window lies over every page, and where it finds nothing
 * there is the display itself, which is black (cvbl_bar). Each word is checked before it is written; any mismatch leaves
 * QuartzCore unchanged (one log line). Uses sw_surface_clear.h's SWContext vtable
 * anchor (same translation unit). */
/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */
#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif
/* quartzcore.context.calculate-average-luma: CA::OGL::Context::calculate_average_luma in QuartzCore.framework/QuartzCore */
static const fl_anchor_row fl_anchor_cvbl_calculate_luma[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x9788c, 0, {0}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0xb4e58, 0, {0}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0xb4e58, 0, {0}, 0, {0}},
};
/* quartzcore.render-update.capability-words: CA::Render::Update::Update +0x204 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvbl_update_caps_23F77 = 0xe8cbc };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvbl_update_caps_24B8117 = 0x10c234 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvbl_update_caps_24B91016s = 0x10c234 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvbl_update_caps[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0xe8cbc, 4, {0x52a000c8,0x52a002ca,0x3d810660,0x9a880148}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x10c234, 4, {0x52a000c8,0x52a010ca,0x9a880148,0xaa090108}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x10c234, 4, {0x52a000c8,0x52a010ca,0x9a880148,0xaa090108}, 0, {0}},
};
/* END GENERATED runtime anchors */
/* what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_SCAN("sw-backdrop-luma.calculate-luma-slot", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvsc_vtable_23F77, 0x343ba0, 0x343f00, 0x09788c, 1);
DH_CACHE_TEXT("sw-backdrop-luma.update-capability-words", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvbl_update_caps_23F77, 0x0e8cbc, 16);
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <time.h>
extern void *_Block_copy(const void *);
extern void _Block_release(const void *);

/* Surface fields (update_backdrop_luma, create_surface_with_properties): origin +0x30, size +0x38 (int32 pairs), protected
 * content +0x48, row bytes +0x98, pixels +0xa0, capacity in bytes +0xb0. On iOS 27 all of them are 8 further (cvsc_field_shift). */
typedef int (*cvbl_fn)(void *ctx, void *surface, const int32_t *bounds, void *block);
static unsigned cvbl_shift;
/* What differs by build. The bit of the capability word that gates luma: Renderer::render tests it in front of
 * update_backdrop_luma (READ: byte +0x423 bit 2 on 26.5, word +0x420; byte +0x493 bit 5 on 27.2 and 27.3, word +0x490). It is
 * in the upper half of the word the two movz ..., lsl #16 build. The vtable: 26.5 scans the pinned range, [vtable, +0x360),
 * slot 104; 27 has more functions in front of it, slot 109. */
static unsigned cvbl_caps_bit(const char *runtime) { return dh_row_27(runtime) ? 29 : 26; }
static int cvbl_slots(const char *runtime) { return dh_row_27(runtime) ? 128 : 108; }
static dispatch_queue_t cvbl_queue;
static _Atomic unsigned long cvbl_asked, cvbl_sent, cvbl_empty;
/* 1 while the screen is rendered once more for a sharp picture (genuine_ca_output.m, renderNative: look --scale native, record --native).
 * That render is ours, no screen shows it: the app must not hear of it. CA measures the page behind a tab bar in a copy 16 times smaller, and
 * at 3 pixels a point the strip falls on other rows: 0.978 for the 0.959 of the shown picture. The app changed its bar's material and back,
 * and the bar stood without its glass for 0.5 s (MEASURED: 5 of 5 tries, 0 of 20 with this). */
static _Atomic int cvbl_hold;
/* A page that turned black: the app hears of it when it is black still CVBL_BLACK_NS later.
 * An app lets the animation that brings a page in begin 25 to 45 ms after the picture that is drawn next (MEASURED iOS 26.5, a change of tabs, 4 of 4).
 * Until then the page has the opacity 0, and only its black ground was measured: 0.000, and 0.441 in the next picture. UIKit gave the tab bar its dark
 * material for that and kept it, since 0.44 is bright enough for either. So the bar depended on whether somebody looked in that moment (MEASURED: dark
 * in 16 of 16 changes with a recording, in 6 to 10 of 32 with `look` right after the tap, in 0 of 32 with neither).
 * QuartzCore asks once for each change of a capture, and at most four times a second. So the answer is kept, not refused: a whole picture CVBL_LOOK_NS
 * before the end lets QuartzCore ask again if anything changed, and a newer answer takes the place of the one that is kept.
 * Only a place that its app last heard to be bright waits. A new one is told at once. The place is the layer and its client, as QuartzCore's block names
 * them (update_backdrop_luma +0x2661a0: 64 bits at +0x20, 32 at +0x40, the block 0x48 long; of another length: nobody waits). */
#define CVBL_STEP (1.0f / 64)   /* QuartzCore tells the brightness in steps of this size */
enum { CVBL_BLACK_NS = 310000000, CVBL_LOOK_NS = 50000000, CVBL_PLACES = 32 };
typedef struct { void *block; float luma; int empty; uint64_t cover; } cvbl_done;   /* the block as a C pointer (ARC: no object in a C struct) */
static struct { uint64_t layer; uint32_t client; int bright, looked; uint64_t since, until, seen; cvbl_done *kept; int heard; float told; uint64_t cover; } cvbl_place[CVBL_PLACES];
static _Atomic int cvbl_news;   /* an answer that its app did not have yet went out, or one is kept */
static pthread_mutex_t cvbl_lock = PTHREAD_MUTEX_INITIALIZER;   /* the render asks, the pacing clock sends */
static _Atomic int cvbl_kept;   /* how many answers wait: the clock does not rest meanwhile */
static int cvbl_listed;   /* the display says who listens (cvbl_listening): else every word is said */
static int cvbl_waits;   /* this build's block is the one above: else every answer goes out at once */
static int (*cvbl_bar)(uint32_t context);   /* whether that CA context is the status bar's window (genuine_ca_output.m); nobody can say: no */
static uint64_t cvbl_now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec; }
static void cvbl_complete(void *arg) {
    cvbl_done *d = arg;
    void (*invoke)(void *, float);
    memcpy(&invoke, (char *)d->block + 0x10, sizeof invoke);   /* Block ABI: the invoke function follows isa, flags, reserved */
    invoke(d->block, d->luma);
    _Block_release(d->block);
    free(d);
}
/* Every block that was accepted is called once: it holds its client's context. Below 0 it sends nothing and only lets that go. */
static void cvbl_answer(cvbl_done *d, float luma) { d->luma = luma; dispatch_async_f(cvbl_queue, d, cvbl_complete); }
/* whose place it is that BLOCK answers: its layer and its client, a CA context id (READ: update_backdrop_luma +0x265f80 looks it up). 0: another block */
static int cvbl_who(const void *block, uint64_t *layer, uint32_t *client) {
    uint64_t size = 0; const void *about;
    memcpy(&about, (const char *)block + 0x18, sizeof about);
    if (about) memcpy(&size, (const char *)about + 8, sizeof size);
    if (!cvbl_waits || size != 0x48) return 0;
    memcpy(layer, (const char *)block + 0x20, sizeof *layer); memcpy(client, (const char *)block + 0x40, sizeof *client);
    return 1;
}
/* the answer D of a place, or with SHARP the word that a sharp picture asked for it (that uses up QuartzCore's turn: the wait begins anew) */
static void cvbl_tell(const void *block, cvbl_done *d, uint64_t now, int sharp) {
    uint64_t layer = 0; uint32_t client = 0;
    if (!cvbl_who(block, &layer, &client)) { if (!sharp) cvbl_answer(d, d->luma); return; }
    cvbl_done *old = NULL, *out = d;
    int black = !sharp && d->luma <= 0, at = 0;
    pthread_mutex_lock(&cvbl_lock);
    for (int i = 0; i < CVBL_PLACES; i++) {
        if (cvbl_place[i].layer == layer && cvbl_place[i].client == client) { at = i; break; }
        if (cvbl_place[i].seen < cvbl_place[at].seen) at = i;   /* the one not asked for longest */
    }
    __typeof__(cvbl_place[0]) *p = &cvbl_place[at];
    int same = p->layer == layer && p->client == client;
    if (sharp) {
        if (same && p->kept) { p->until = now + CVBL_BLACK_NS; p->looked = 0; }
        pthread_mutex_unlock(&cvbl_lock);
        return;
    }
    old = p->kept; p->kept = NULL;
    if (!same) { p->layer = layer; p->client = client; p->bright = d->empty; p->heard = 0; }   /* an app that has drawn nothing yet: a new place waits with that */
    if (p->heard && !old && d->luma == p->told && d->cover == p->cover && !(cvbl_bar && cvbl_bar(client))) {   /* it listens still, and knows it (cvbl_listening) */
        p->seen = now;
        pthread_mutex_unlock(&cvbl_lock);
        cvbl_answer(d, -1);
        return;
    }
    p->seen = now;
    if (black && p->bright) {
        if (!old) { p->since = now; p->until = now + CVBL_BLACK_NS; p->looked = 0; }
        if (now - p->since < CVBL_BLACK_NS) { p->kept = d; out = NULL; }
    }
    if (!out || old || !same || d->luma - p->told >= CVBL_STEP || p->told - d->luma >= CVBL_STEP) cvbl_news = 1;   /* before D can be gone. OLD: TOLD was kept, not said */
    if (out) p->bright = !black;
    p->heard = out != NULL && cvbl_listed; p->told = d->luma; p->cover = d->cover;
    cvbl_kept += (p->kept != NULL) - (old != NULL);
    pthread_mutex_unlock(&cvbl_lock);
    if (old) cvbl_answer(old, same ? -1 : 0);   /* a newer answer stands for it; one that has to make room goes out */
    if (out) cvbl_answer(out, out->luma);
}
/* The pacing clock's part. 1: a whole picture is owed, so that QuartzCore asks again also when nothing on the screen moves */
static int cvbl_look_again(uint64_t now) {
    int owed = 0;
    if (!cvbl_kept) return 0;
    pthread_mutex_lock(&cvbl_lock);
    for (int i = 0; i < CVBL_PLACES; i++) {
        __typeof__(cvbl_place[0]) *p = &cvbl_place[i];
        if (!p->kept) continue;
        if (!p->looked) { if (now >= p->until - CVBL_LOOK_NS) { p->looked = 1; owed = 1; if (p->until < now + CVBL_LOOK_NS) p->until = now + CVBL_LOOK_NS; } }
        else if (now >= p->until) { cvbl_answer(p->kept, 0); p->kept = NULL; p->bright = 0; p->heard = 0; cvbl_kept--; }
    }
    pthread_mutex_unlock(&cvbl_lock);
    return owed;
}
/* The same word is not said twice to a place that listens on. With a GPU QuartzCore copies the page behind a backdrop anew only when something changed there;
 * here every drawn picture is a new copy, so an app heard the same number after each of them, also while a finger lay on a tab and the page stood still.
 * One such word came when the app had just stopped listening for the page it was leaving (MEASURED iOS 26.5, 6 changes of tabs of 6). UIKit forgets its
 * number there, kept this one instead, and began with it on the way back: the edge under the tab bar was dark over a page of middle brightness. A
 * simulator on a Mac shows it bright and leaves it so (3 returns of 3): it begins with nothing, which is bright, and the number that comes then is the one
 * it had before, for which UIKit lays nothing out (READ, ScrollEdgeEffectView: its callback compares with the last number it passed on).
 * So a copy that shows what the last one showed (the same mean and the same coverage, to the bit) says nothing. A place that is not measured in an update
 * of the display has stopped listening, or its page is gone: it is told anew when it comes back. */
static void cvbl_listening(const void *update) {   /* each update of the display, before it is drawn */
    uint64_t id[CVBL_PLACES]; uint32_t client[CVBL_PLACES]; int n = 0;
    const char *e, *node, *layer, *state, *context; const char *const *data; uint32_t flags;
    if (!cvbl_waits || cvbl_hold || !update) return;
    for (memcpy(&e, (const char *)update + 0x230, sizeof e); e && n < CVBL_PLACES; memcpy(&e, e, sizeof e)) {
        memcpy(&node, e + 8, sizeof node);
        if (!node) continue;
        memcpy(&layer, node + 0x20, sizeof layer); memcpy(&state, node + 0x100, sizeof state);
        if (!layer || !state) continue;
        memcpy(&data, layer + 0x88, sizeof data); memcpy(&context, state + 0x10, sizeof context);
        if (!data || !*data || !context) continue;
        memcpy(&flags, *data + 0xc, sizeof flags);
        if ((flags & 0x4ff) != 0x403) continue;
        memcpy(&id[n], *data + 0x10, sizeof id[n]); memcpy(&client[n++], context + 0x10, sizeof client[0]);
    }
    pthread_mutex_lock(&cvbl_lock);
    cvbl_listed = 1;
    for (int i = 0; i < CVBL_PLACES; i++) {
        int there = 0;
        for (int k = 0; k < n && !there; k++) there = cvbl_place[i].layer == id[k] && cvbl_place[i].client == client[k];
        if (!there) cvbl_place[i].heard = 0;
    }
    pthread_mutex_unlock(&cvbl_lock);
}
/* A tick that nobody looks at is prepared and not drawn (genuine_ca_output.m, cvDemandRaster), and what is not drawn is not measured. So the app heard
 * nothing of a page that turned while nobody looked, and whoever looked next saw the bar of the page before (MEASURED iOS 26.5, a page that turns black
 * and white by a timer, one `look` after each turn: the writing of the status bar white on white or black on black in 4 of 6). iOS tells the app
 * whether or not somebody looks, four times a second at most (update_backdrop_luma +0x265d04 rounds its times to 0.25 s). So a change behind a place that
 * is measured is owed one drawn picture CVBL_OWED_NS after the last one, and nothing else is drawn for it: a page at rest costs nothing. While QuartzCore
 * runs an animation of its own it does not say where, nor does a build whose layout nobody read: those are owed one a second. */
enum { CVBL_OWED_NS = 250000000, CVBL_OWED_ANYWHERE_NS = 1000000000 };
static _Atomic uint64_t cvbl_drawn, cvbl_owed;   /* the last drawn picture, and when the next one is due (0: nothing is owed). The lane writes, the clock reads */
/* A page that moves for good and that nobody watches (a headline that turns, a mark that beats) was drawn whole four times a second, only to say the
 * same brightness again (MEASURED: about 50 ms of processor in all threads for each, so 0.2 of a processor for good. A mark of 60 x 60 points is
 * enough: the change QuartzCore reports is a box around it and every glass that samples the page, so nearly the screen). After CVBL_SAME of them in a
 * row without news only the rows of the status bar's squares are drawn (on a page without a status bar one row), still four times a second, and the
 * whole once in CVBL_OWED_ANYWHERE_NS. No place hears later by that, a tab bar at the other end of the screen neither: a place that is measured is in the
 * own damage of every update, so QuartzCore draws and measures it whatever rows we ask for (MEASURED iOS 26.5, a page that changes behind its tab bar
 * alone and rests, 83 times with such a picture next: the new value was in it 80 times, and 3 times, where it began within 6 ms of the change, in the one
 * after it, of few rows too. Also after an update that had taken the change and was not drawn). News is an answer that the app does not have: the next
 * picture is whole. An input and a picture that somebody looks at begin anew. */
enum { CVBL_SAME = 8 };
static struct { int same; uint64_t whole; } cvbl_pace;   /* the lane's: pictures without news, and when the last whole one was drawn */
static void cvbl_pace_new(void) { cvbl_pace.same = 0; }
static void cvbl_looked(uint64_t now, int owed, int strip) {   /* a picture was drawn; OWED: only for the answers; STRIP: only a few rows of it */
    int news = cvbl_news; cvbl_news = 0;   /* the render that asked is over */
    if (!strip) cvbl_pace.whole = now;
    if (!owed || news) cvbl_pace.same = 0; else if (cvbl_pace.same < CVBL_SAME) cvbl_pace.same++;
}
static struct { int n; int32_t at[CVBL_PLACES][4]; } cvbl_seen;   /* the places of the last prepared update, x y w h in pixels of the display; n < 0: not known */
/* The places UPDATE measures. READ (update_backdrop_luma +0x265ba8 to +0x265c24, Update::invalidate_backdrops +0xe998c to +0xe99b0): the list at +0x230 of
 * the update, next and layer node in each entry; the node's layer +0x20, whose subclass data +0x88 holds the backdrop, flags +0xc: 0x403 of 0x4ff is one
 * that tracks luma; the node's backdrop state +0x100, its bounds +0x50. */
static void cvbl_look_at(const void *update) {
    cvbl_seen.n = -1;
    if (!cvbl_waits || !update) return;
    int n = 0;
    const char *e, *node, *layer, *state; const char *const *data; uint32_t flags;
    for (memcpy(&e, (const char *)update + 0x230, sizeof e); e; memcpy(&e, e, sizeof e)) {
        memcpy(&node, e + 8, sizeof node);
        if (!node) continue;
        memcpy(&layer, node + 0x20, sizeof layer); memcpy(&state, node + 0x100, sizeof state);
        if (!layer || !state) continue;
        memcpy(&data, layer + 0x88, sizeof data);
        if (!data || !*data) continue;
        memcpy(&flags, *data + 0xc, sizeof flags);
        if ((flags & 0x4ff) != 0x403) continue;
        if (n == CVBL_PLACES) return;
        memcpy(cvbl_seen.at[n++], state + 0x50, sizeof cvbl_seen.at[0]);
    }
    cvbl_seen.n = n;
}
/* A tick was prepared and not drawn. BOX is what it changed (empty: nothing); SOMEWHERE: an animation runs, or nobody can say what changed */
static void cvbl_undrawn(const int32_t box[4], int somewhere) {
    int behind = 0;
    if (box[2] > 0 && box[3] > 0) for (int i = 0; i < cvbl_seen.n && !behind; i++) {
        const int32_t *p = cvbl_seen.at[i];
        behind = p[0] < box[0] + box[2] && p[0] + p[2] > box[0] && p[1] < box[1] + box[3] && p[1] + p[3] > box[1];
    }
    if (cvbl_seen.n < 0 && box[2] > 0 && box[3] > 0) somewhere = 1;
    if (!behind && !(somewhere && cvbl_seen.n)) return;   /* no place is measured on this page: nobody waits for an answer */
    uint64_t due = cvbl_drawn + (behind ? CVBL_OWED_NS : CVBL_OWED_ANYWHERE_NS), owed = cvbl_owed;
    if (!owed || due < owed) cvbl_owed = due;
}
static int cvbl_due(uint64_t now) { uint64_t owed = cvbl_owed; return owed && now >= owed; }
/* The squares of the status bar are in a drawn picture only when their answer is due: the page changed behind them, and CVBL_OWED_NS went by since the
 * last one. They show nothing, but every picture paid for them (MEASURED, a page that scrolls and is watched: 0.13 of a processor):
 *   - with a backdrop in the update and a plain framebuffer to draw into, QuartzCore draws the whole picture into a surface of its own and copies it
 *     over (READ, Renderer::render +0x3b77c);
 *   - its own limit of four answers a second does not hold here: the clock of a place (its state +0x60) starts at now only where bit 2 of the update's
 *     word +0x420 is clear (update_backdrop_luma +0x265c98), and the render to a target sets it (+0x239938). So it starts at 0 and goes on by 0.25 s
 *     with each answer: on a machine that is up for a day the app hears of every picture, 120 times a second.
 * A backdrop without a state is no part of a picture: BackdropLayer::update looks for it first (+0x12c788) and leaves the layer's node without one, and
 * prepare_layer lists only nodes that have one (+0xe572c). There cvbl_gate says for the squares of the bar's window that they have none. The app's own
 * backdrops, a square that was never measured, the look for what changed and a picture that nobody looks at (it is not drawn, and says where the squares
 * are) stay as they are. */
enum { CVBL_SQUARES = 8, CVBL_TRIES = 3 };
static struct {
    int on;             /* this build's place is patched */
    int out;            /* the lane's word for the picture in hand: they stay out */
    int changed;        /* the page behind them changed since the last picture they were in */
    int left, asked;    /* in the picture in hand: squares left out, squares measured */
    int tries;          /* pictures they were in and nothing was asked */
    int moved, whole;   /* in the picture in hand they are not where it was drawn for them; so the next one for them is the whole screen */
    uint64_t turn, in;  /* when the picture in hand began, and the last one they were in for a change */
    struct { uint64_t layer; uint32_t client; } known[CVBL_SQUARES]; unsigned next;   /* the squares that were measured */
    int n; int32_t at[CVBL_SQUARES][4];   /* where they are, x y w h in pixels of the display */
} cvbl_sq;
static _Atomic int cvbl_shut;   /* cvbl_sq.out while that picture is drawn */
static int cvbl_known(uint64_t layer, uint32_t client) {
    for (int i = 0; i < CVBL_SQUARES; i++) if (cvbl_sq.known[i].layer == layer && cvbl_sq.known[i].client == client) return 1;
    return 0;
}
static void cvbl_forget(uint64_t layer) {   /* 0: all of them */
    for (int i = 0; i < CVBL_SQUARES; i++) if (!layer || cvbl_sq.known[i].layer == layer) { cvbl_sq.known[i].layer = 0; cvbl_sq.known[i].client = 0; }
}
static void cvbl_measured(const void *block) {
    uint64_t layer; uint32_t client;
    if (!cvbl_sq.on || !cvbl_bar || !cvbl_who(block, &layer, &client) || !cvbl_bar(client)) return;
    cvbl_sq.asked++;
    if (cvbl_known(layer, client)) return;
    unsigned i = cvbl_sq.next++ % CVBL_SQUARES;
    cvbl_sq.known[i].layer = layer; cvbl_sq.known[i].client = client;
}
/* READ: the context of a backdrop's state +0x10, and its id +0x10 */
static int cvbl_of_bar(const char *state, uint32_t *client) {
    const char *context;
    if (!state || !cvbl_bar) return 0;
    memcpy(&context, state + 0x10, sizeof context);
    if (!context) return 0;
    memcpy(client, context + 0x10, sizeof *client);
    return cvbl_bar(*client);
}
/* BackdropLayer::update's `ldr x25, [x0, #0x88]`: the state of the backdrop OBJECT, or NULL for a square that stays out. READ: the object's flags +0xc
 * (0x400: it asks for the brightness) and its id +0x10, the same as in the block */
static __attribute__((used)) const void *cvbl_gate(const void *object) {
    const char *state; uint32_t flags, client; uint64_t id;
    memcpy(&state, (const char *)object + 0x88, sizeof state);
    memcpy(&flags, (const char *)object + 0xc, sizeof flags); memcpy(&id, (const char *)object + 0x10, sizeof id);
    if (!state || !(flags & 0x400)) { cvbl_forget(id); return state; }   /* the bar measures nothing now: when it asks again it is a new one */
    if (!cvbl_shut && !cvbl_hold) return state;
    if (!cvbl_of_bar(state, &client) || (!cvbl_hold && !cvbl_known(id, client))) return state;   /* a sharp picture measures nothing: never in it */
    cvbl_sq.left++;
    return NULL;
}
/* UPDATE has the squares in it: where they are. (Not a sharp picture: it has none, and other pixels) */
static void cvbl_look_at_bar(const void *update) {
    const char *e, *node, *state; uint32_t client; int n = 0, same = 0; int32_t at[CVBL_SQUARES][4];
    if (!cvbl_sq.on || cvbl_hold || !update) return;
    for (memcpy(&e, (const char *)update + 0x230, sizeof e); e && n < CVBL_SQUARES; memcpy(&e, e, sizeof e)) {
        memcpy(&node, e + 8, sizeof node);
        if (!node) continue;
        memcpy(&state, node + 0x100, sizeof state);
        if (cvbl_of_bar(state, &client)) memcpy(at[n++], state + 0x50, sizeof at[0]);
    }
    if (cvbl_shut && n <= cvbl_sq.n) return;   /* only new ones are in it: nothing about the others */
    if (!n) cvbl_forget(0);   /* no bar on this page: when it comes back they are new ones, and the app hears of them in that picture */
    for (int i = 0; i < n; i++) for (int j = 0; j < cvbl_sq.n; j++) if (!memcmp(at[i], cvbl_sq.at[j], sizeof at[0])) { same++; break; }
    cvbl_sq.moved = n && cvbl_sq.n && !cvbl_sq.whole && (same != n || n != cvbl_sq.n); cvbl_sq.whole = 0;
    memcpy(cvbl_sq.at, at, (size_t)n * sizeof at[0]); cvbl_sq.n = n;
}
static int cvbl_behind(const int32_t box[4]) {   /* BOX changed: is one of them over it (no place yet: any change) */
    if (box[2] <= 0 || box[3] <= 0) return 0;
    for (int i = 0; i < cvbl_sq.n; i++) {
        const int32_t *p = cvbl_sq.at[i];
        if (p[0] < box[0] + box[2] && p[0] + p[2] > box[0] && p[1] < box[1] + box[3] && p[1] + p[3] > box[1]) return 1;
    }
    return !cvbl_sq.n;
}
/* A picture begins at NOW and draws the change BOX (ANYWHERE: nobody can say where; UNDRAWN: nobody looks at it). 1: the squares are due, so their places
 * (cvbl_sq.at) are drawn also when the page rests by now. While a black answer is kept, QuartzCore must be able to take it back in every picture. */
static int cvbl_turn(uint64_t now, const int32_t box[4], int anywhere, int undrawn) {
    if (!cvbl_sq.on) return 0;
    if (anywhere || cvbl_behind(box)) cvbl_sq.changed = 1;
    cvbl_sq.left = cvbl_sq.asked = cvbl_sq.moved = 0; cvbl_sq.turn = now;
    cvbl_sq.out = !undrawn && cvbl_sq.in && !cvbl_kept && (!cvbl_sq.changed || now - cvbl_sq.in < CVBL_OWED_NS);
    return !undrawn && !cvbl_sq.out && cvbl_sq.changed;
}
/* Is this picture, that only the app's answers want, drawn in a few rows alone. OUT: those of the squares, or the first one where there are none */
static int cvbl_strip(uint64_t now, int32_t out[4]) {
    if (!cvbl_sq.on || cvbl_sq.out || cvbl_sq.whole || cvbl_kept || cvbl_pace.same < CVBL_SAME || now - cvbl_pace.whole >= CVBL_OWED_ANYWHERE_NS) return 0;
    static const int32_t first[4] = {0, 0, 1, 1};   /* a clip is whole rows (genuine_ca_output.m, cvdmg_union) */
    memcpy(out, cvbl_sq.n ? cvbl_sq.at[0] : first, 4 * sizeof out[0]);
    for (int i = 1; i < cvbl_sq.n; i++) {
        const int32_t *p = cvbl_sq.at[i];
        int32_t x1 = out[0] + out[2] > p[0] + p[2] ? out[0] + out[2] : p[0] + p[2], y1 = out[1] + out[3] > p[1] + p[3] ? out[1] + out[3] : p[1] + p[3];
        if (p[0] < out[0]) out[0] = p[0];
        if (p[1] < out[1]) out[1] = p[1];
        out[2] = x1 - out[0]; out[3] = y1 - out[1];
    }
    return out[2] > 0 && out[3] > 0;
}
/* It was made; PRE is what its own update changed besides. A page that rests now is owed the picture with the squares in it */
static void cvbl_turned(const int32_t pre[4], int anywhere, int undrawn) {
    if (!cvbl_sq.on) return;
    if (undrawn || cvbl_sq.out) {
        if (anywhere || cvbl_behind(pre)) cvbl_sq.changed = 1;
        if (undrawn || (!cvbl_sq.left && !cvbl_sq.n)) return;   /* cvbl_undrawn owes for the one that nobody saw; a page without a bar is owed nothing. A
                                                                 * picture of another part of the page need not come to the squares: still owed */
    } else {
        if (cvbl_sq.changed || !cvbl_sq.in) cvbl_sq.in = cvbl_sq.turn;   /* not when only a black answer was looked at again */
        /* where they moved to nothing may have been drawn (an iPad that was turned): the next one is drawn everywhere, once */
        if (cvbl_sq.moved) { static const int32_t all[4] = {0, 0, 16384, 16384}; memcpy(cvbl_sq.at[0], all, sizeof all); cvbl_sq.n = cvbl_sq.whole = 1; }
        /* QuartzCore can say: not yet */
        if (!cvbl_sq.n || (!cvbl_sq.moved && (cvbl_sq.asked || ++cvbl_sq.tries >= CVBL_TRIES))) cvbl_sq.changed = cvbl_sq.tries = 0;
    }
    uint64_t due = cvbl_sq.in + CVBL_OWED_NS, owed = cvbl_owed;
    if (cvbl_sq.changed && (!owed || due < owed)) cvbl_owed = due;
}
/* The mean luma of [x0,x1)x[y0,y1) in a premultiplied BGRA8 surface; *cov = the summed alpha (0: nothing drawn there). */
static float cvbl_mean(const uint8_t *px, size_t st, int x0, int y0, int x1, int y1, uint64_t *cov) {
    uint64_t r = 0, g = 0, b = 0, a = 0;
    for (int y = y0; y < y1; y++) {
        const uint8_t *q = px + (size_t)y * st + (size_t)x0 * 4;
        for (int x = x0; x < x1; x++, q += 4) { b += q[0]; g += q[1]; r += q[2]; a += q[3]; }
    }
    *cov = a;
    double n = 255.0 * (double)(x1 - x0) * (double)(y1 - y0);
    return (float)((0.2126 * (double)r + 0.7152 * (double)g + 0.0722 * (double)b) / n);
}
static int cvbl_calculate(void *ctx, void *surface, const int32_t *bounds, void *block) {
    (void)ctx;
    unsigned long n = ++cvbl_asked;
    if (cvbl_hold) { if (block) cvbl_tell(block, NULL, cvbl_now(), 1); return 0; }   /* nothing measured, nothing sent: the app keeps what the last shown picture told it */
    if (!surface || !bounds || !block) return 0;
    const uint8_t *s = (const uint8_t *)surface + cvbl_shift;
    void *prot; int32_t o[2], sz[2]; size_t st, cap; const uint8_t *px;
    memcpy(&prot, s + 0x48, sizeof prot); memcpy(o, s + 0x30, sizeof o); memcpy(sz, s + 0x38, sizeof sz);
    memcpy(&st, s + 0x98, sizeof st); memcpy(&px, s + 0xa0, sizeof px); memcpy(&cap, s + 0xb0, sizeof cap);
    if (prot || !px || sz[0] <= 0 || sz[1] <= 0 || sz[0] > 16384 || sz[1] > 16384 || st < (size_t)sz[0] * 4 ||
        st > cap / (size_t)sz[1]) return 0;
    int64_t x0 = bounds[0] > 0 ? bounds[0] : 0, y0 = bounds[1] > 0 ? bounds[1] : 0;
    int64_t x1 = (int64_t)bounds[0] + bounds[2], y1 = (int64_t)bounds[1] + bounds[3];
    if (x1 > sz[0]) x1 = sz[0];
    if (y1 > sz[1]) y1 = sz[1];
    if (x0 >= x1 || y0 >= y1) return 0;
    uint64_t t = mach_absolute_time(), cov;
    float luma = cvbl_mean(px, st, (int)x0, (int)y0, (int)x1, (int)y1, &cov);
    if (n <= 24)   /* the first requests, always: which captures CA measures and what they hold */
        fprintf(stderr, "frostline-sw-backdrop-luma ask=%lu surface=%dx%d@%d,%d bounds=%d,%d,%dx%d Y=%.4f cov=%llu ns=%llu\n", n, sz[0], sz[1],
                o[0], o[1], bounds[0], bounds[1], bounds[2], bounds[3], luma, (unsigned long long)cov, (unsigned long long)(mach_absolute_time() - t));
    if (!cov) {
        uint64_t layer; uint32_t client;
        cvbl_empty++;
        if (!cvbl_bar || !cvbl_who(block, &layer, &client) || !cvbl_bar(client)) return 0;
    }
    cvbl_done *d = malloc(sizeof *d);
    if (!d) return 0;
    d->block = _Block_copy(block);
    d->luma = luma; d->empty = !cov; d->cover = cov;
    if (!d->block) { free(d); return 0; }
    cvbl_measured(block);
    cvbl_tell(block, d, cvbl_now(), 0);
    unsigned long k = ++cvbl_sent, m = k;
    while (m >= 10 && m % 10 == 0) m /= 10;
    if (m == 1) fprintf(stderr, "frostline-sw-backdrop-luma sent=%lu asked=%lu empty=%lu\n", k, (unsigned long)cvbl_asked, (unsigned long)cvbl_empty);
    return 1;
}
static int cvbl_install(const void *qcBase) {
    const fl_anchor_row *at_vt = FL_ANCHOR(cvsc_vtable, qcBase), *at_fn = FL_ANCHOR(cvbl_calculate_luma, qcBase),
                        *at_up = FL_ANCHOR(cvbl_update_caps, qcBase);
    if (!at_vt || !at_fn || !at_up) { fprintf(stderr, "frostline-sw-backdrop-luma refused: no anchors for this QuartzCore LC_UUID\n"); return EPROTO; }
    struct dh_img qc; if (dh_img_row(&qc, qcBase, at_vt->runtime)) { fprintf(stderr, "frostline-sw-backdrop-luma refused: %s\n", qc.why); return EPROTO; }
    uintptr_t b = (uintptr_t)qcBase;
    /* the capability words, as pinned, and both forms with the luma bit; checked before anything is written */
    uint32_t *w = (uint32_t *)(b + at_up->offset);
    if (at_up->nwords < 2 || w[0] != at_up->words[0] || w[1] != at_up->words[1]) {
        fprintf(stderr, "frostline-sw-backdrop-luma refused: Render::Update capability words differ\n"); return EPROTO;
    }
    const int slots = cvbl_slots(at_vt->runtime);
    uintptr_t *vt = (uintptr_t *)dh_img_addr(&qc, at_vt->offset, (uint64_t)slots * sizeof(uintptr_t));
    if (!vt) { fprintf(stderr, "frostline-sw-backdrop-luma refused: vtable +0x%x not in a loaded segment\n", at_vt->offset); return EPROTO; }
    int slot = -1;
    for (int i = 0; i < slots; i++) if (vt[i] == b + at_fn->offset) { if (slot >= 0) { slot = -2; break; } slot = i; }
    if (slot < 0) { fprintf(stderr, "frostline-sw-backdrop-luma refused: %s\n", slot == -2 ? "two slots hold calculate_average_luma" : "no slot holds calculate_average_luma"); return EPROTO; }
    cvbl_shift = cvsc_field_shift(at_vt->runtime);
    cvbl_waits = !dh_row_27(at_vt->runtime);   /* iOS 27's is another (READ: 0x62 long, the client at +0x48), and nobody saw it ask yet */
    cvbl_queue = dispatch_queue_create("frostline.backdrop-luma", DISPATCH_QUEUE_SERIAL);
    if (!cvbl_queue) return ENOMEM;
    size_t page = getpagesize(); uintptr_t pg = (uintptr_t)&vt[slot] & ~(uintptr_t)(page - 1);
    if (mprotect((void *)pg, page, PROT_READ | PROT_WRITE)) return errno;
    vt[slot] = (uintptr_t)cvbl_calculate;
    if (mprotect((void *)pg, page, PROT_READ)) return errno;
    /* movz w8/w10, #imm16, lsl #16: bit n of the word is bit n-16 of imm16, instruction bit n-11 */
    const uint32_t bit = 1u << (cvbl_caps_bit(at_up->runtime) - 11);
    const uint32_t caps[2] = {at_up->words[0] | bit, at_up->words[1] | bit};
    int pe = dh_code_write(b + at_up->offset, caps, sizeof caps);
    if (pe) { fprintf(stderr, "frostline-sw-backdrop-luma: capability word write failed (%d); no luma requests\n", pe); return pe; }
    fprintf(stderr, "MEASURED frostline-sw-backdrop-luma installed (SWContext measures backdrop luma) slot=%d provider=%d\n", slot, getpid());
    return 0;
}
