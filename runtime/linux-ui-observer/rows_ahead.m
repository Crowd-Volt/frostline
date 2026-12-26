/* rows_ahead.m: rows ahead of the glass while a viewer draws the phone's scene, and the app hears of a row only when it is on the glass.
 *
 * A viewer that draws the phone from its layers (`frostline scene`) moves a list with the finger at once, a round trip before the phone does. The rows
 * that come into view are then not there yet: UIKit makes a row when its own list gets to it. While a viewer asks for it (`frostline scene`, {"rows_ahead":POINTS} on stdin),
 * a list makes its rows POINTS above and below the glass. With nobody asking nothing here is installed: every method and every pointer is Apple's own.
 *
 * What the app must not notice. It is told of a row ("will display", onAppear, task) when the row touches the glass and "did end" when it leaves it, as
 * without this; visibleCells and indexPathsForVisibleItems name no row ahead. Only its cells are asked for earlier (cellForItem), as on a taller phone.
 *   UIKit    -[UICollectionView _updateVisibleCellsNow:] asks _visibleBounds which rows to make: larger only while it runs. The two notes to the
 *            delegate wait for the glass.
 *   SwiftUI  the list's "will display" is also what makes a row be drawn, so it goes through. onAppear is run by AppearanceEffect's update, and Apple's
 *            own flag "removed" (what a row waiting for reuse has) keeps the action without running it. It is set here for the rows ahead, by standing in
 *            for the update function in the effect's attribute type: one pointer in data, no code is changed. When the row touches the glass,
 *            AppearanceEffect.didReinsert(attribute:) over the row's graph, when it leaves it willRemove(attribute:), both exported, as
 *            GraphHost.updateRemovedState does it. Read in SwiftUICore 26.5 (23F77). What is not as it was read there leaves SwiftUI's lists as Apple
 *            makes them, and says so in the log.
 * Not covered: UITableView, LazyVStack and other lazy stacks, web pages.
 *
 * On and off. The reader of the scene puts the points into /frames/scene.rows and takes the file away when it ends. The app's text channel already waits
 * for names in /frames (text_input.m) and says this one here, so an app nobody looks at has no thread and no timer more. While it is on, the file
 * and the beat of /frames/scene.demand (the scene tap's own lease) are read four times a second: a reader that was killed ends it within 2 s. */
#import <UIKit/UIKit.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <os/lock.h>
#include <unistd.h>
#include "../arm-genuine-ca/scene_tap.h"

#ifdef FL_ROWS_LOG   // a measuring build: what is told and when, one line each, in the app's tmp/ahead.log
#include <time.h>
static int out = -1;
static void say(const char *f, ...) {
    if (out < 0) return;
    struct timespec t; clock_gettime(CLOCK_UPTIME_RAW, &t);
    char b[400]; int n = snprintf(b, sizeof b, "%.1f ", t.tv_sec * 1e3 + t.tv_nsec / 1e6); va_list a; va_start(a, f); n += vsnprintf(b + n, sizeof b - n, f, a); va_end(a);
    if (n > (int)sizeof b - 2) n = sizeof b - 2;
    b[n++] = '\n'; write(out, b, n);
}
#define LINE(k, v, r, c) say("%c %x %ld.%ld %.0f %.0f %.0f %.0f", k, (unsigned)((uintptr_t)(v) >> 4) & 0xfffff, (long)[(r)->at indexAtPosition:0], (long)[(r)->at indexAtPosition:1], CGRectGetMinY((c).frame), CGRectGetMaxY((c).frame), CGRectGetMinY((v).bounds), CGRectGetMaxY((v).bounds))
#define note(...) say("! " __VA_ARGS__)
#else
#define LINE(...) ((void)0)
#define note(f, ...) fprintf(stderr, "frostline-rows-ahead " f "\n", ##__VA_ARGS__)
#endif

static double points;   // 0: off
static __unsafe_unretained id widening;

// ---------- SwiftUI: the graphs of the rows that are held back
enum { MOST = 1024, OF_A_ROW = 16 };
typedef struct { uintptr_t self, value; void *update, *context; } EffectType;   // the beginning of AttributeGraph's record of an attribute type
typedef struct { EffectType *type; uint8_t *body; } Info;
typedef __attribute__((swiftcall)) void (*UpdateFn)(uint8_t *, uint32_t, __attribute__((swift_context)) void *);
typedef __attribute__((swiftcall)) void *(*GetFn)(__attribute__((swift_context)) void *);
enum { SEEN = 0x28, REMOVED = 0x29 };   // in AppearanceEffect: it has been told; it is removed
static struct {
    void (*apply)(void *, uint32_t, void *, void *); Info (*info)(uint32_t); void (*begin)(void), (*end)(void), (*insert)(uint32_t), (*remove)(uint32_t), (*release)(void *);
    GetFn current, parent, root, graph; uintptr_t effect; EffectType *type; UpdateFn update; const char *why;   // why: no rows ahead in SwiftUI's lists
} sui;
static os_unfair_lock lock = OS_UNFAIR_LOCK_INIT;   // SwiftUI brings a row up to date on a thread of its own, too
static void *held[MOST]; static _Atomic int many;

static BOOL isHeld(void *host) {
    os_unfair_lock_lock(&lock); BOOL is = NO; for (int i = 0; i < many && !is; i++) is = held[i] == host;
    os_unfair_lock_unlock(&lock); return is;
}
static void hold(void *host, BOOL yes) {
    os_unfair_lock_lock(&lock); int i = 0; while (i < many && held[i] != host) i++;
    if (yes && i == many && many < MOST) held[many++] = host; else if (!yes && i < many) held[i] = held[--many];
    os_unfair_lock_unlock(&lock);
}
// in place of the effect's own update. The graph it is of, or one around it (a page of its own in a row), is held back: removed, whatever it was
__attribute__((swiftcall)) static void updated(uint8_t *self, uint32_t attribute, __attribute__((swift_context)) void *context) {
    if (many) {
        void *h = sui.current(NULL);
        for (int up = 0; h && up < 6; up++) {
            if (isHeld(h)) { self[REMOVED] = 1; break; }
            void *p = sui.parent(h); sui.release(h); h = p;
        }
        if (h) sui.release(h);
    }
#ifdef FL_ROWS_LOG
    if (!self[SEEN] && !self[REMOVED]) say("A");
#endif
    sui.update(self, attribute, context);
}
__attribute__((swiftcall)) static void insertOne(uint32_t a, __attribute__((swift_context)) void *c) { Info i = sui.info(a); if (i.type && i.type->self == sui.effect) sui.insert(a); }
__attribute__((swiftcall)) static void removeOne(uint32_t a, __attribute__((swift_context)) void *c) { Info i = sui.info(a); if (i.type && i.type->self == sui.effect) sui.remove(a); }
__attribute__((swiftcall)) static void typeOne(uint32_t a, __attribute__((swift_context)) void *c) { if (sui.type) return; Info i = sui.info(a); if (i.type && i.type->self == sui.effect) sui.type = i.type; }
static void over(void *host, void *f) {
    sui.begin(); void *g = sui.root(host); if (g) { sui.apply(g, 2, f, NULL); CFRelease(g); }   // 2: attributes that want to hear of being removed
    sui.end();
}
// the first effect that is met shows the type's record: from then on every update of one comes here first
static void stand(void *host) {
    if (sui.type) return;
    over(host, (void *)typeOne); if (!sui.type) return;
    // An app may bring its own copy of that function (Ice Cubes does: what Swift specialised in it first is what stands in the one record of the type). AttributeGraph calls whichever it is in one way
    EffectType *t = sui.type; Dl_info of; if (!t->update || !dladdr(t->update, &of)) { sui.type = NULL; sui.why = "the effect has no update"; note("%s", sui.why); return; }
    sui.update = (UpdateFn)t->update; __atomic_store_n(&t->update, (void *)updated, __ATOMIC_RELEASE); note("stands in for the update of %s", strrchr(of.dli_fname, '/') + 1);
}
static const char *readSwiftUI(void) {
    struct { void *to; const char *name; } need[] = {{&sui.apply, "AGSubgraphApply"}, {&sui.info, "AGGraphGetAttributeInfo"}, {&sui.begin, "$s7SwiftUI6UpdateO5beginyyFZ"}, {&sui.end, "$s7SwiftUI6UpdateO3endyyFZ"},
        {&sui.current, "$s7SwiftUI9GraphHostC07currentD0ACvgZ"}, {&sui.parent, "$s7SwiftUI9GraphHostC06parentD0ACSgvgTj"}, {&sui.root, "$s7SwiftUI9GraphHostC12rootSubgraphSo13AGSubgraphRefavg"}, {&sui.release, "swift_release"},
        {&sui.insert, "$s7SwiftUI16AppearanceEffectV11didReinsert9attributeySo11AGAttributea_tFZ"}, {&sui.remove, "$s7SwiftUI16AppearanceEffectV10willRemove9attributeySo11AGAttributea_tFZ"},
        {&sui.graph, "$s7SwiftUI14_UIHostingViewC9viewGraphAA0dF0Cvg"}};
    for (unsigned i = 0; i < sizeof need / sizeof *need; i++) if (!(*(void **)need[i].to = dlsym(RTLD_DEFAULT, need[i].name))) return need[i].name;
    uintptr_t (*metadata)(long) = dlsym(RTLD_DEFAULT, "$s7SwiftUI16AppearanceEffectVMa"); const uint32_t *f = dlsym(RTLD_DEFAULT, "$s7SwiftUI16AppearanceEffectV11updateValueyyF");
    if (!metadata || !f) return "no AppearanceEffect";
    // the flag's place, by the update's own question for it: ldrb w8, [x20, #0x29]; tbz w8, #0
    for (int i = 4; i < 72; i++) if (f[i] == (0x39400288u | REMOVED << 10) && (f[i + 1] & 0xfff8001f) == 0x36000008) { sui.effect = metadata(0); return NULL; }
    return "the flag is not where it was";
}

// ---------- a list
@interface FLRowAhead : NSObject { @public NSIndexPath *at; BOOL seen, told; void *hosts[OF_A_ROW]; int n; }   // seen: it touches the glass. told: the app has been told so
@end
static void forget(FLRowAhead *r) { while (r->n) { void *h = r->hosts[--r->n]; hold(h, NO); sui.release(h); } }
@implementation FLRowAhead
- (void)dealloc { forget(self); }   // its cell is gone without a word
@end
typedef long (*PassFn)(id, SEL, BOOL);
typedef CGRect (*RectFn)(id, SEL);
typedef void (*NoteFn)(id, SEL, id, id);
typedef NSArray *(*ListFn)(id, SEL);
static PassFn pass0; static RectFn bounds0; static NoteFn will0, end0; static ListFn cells0, paths0;
static char ROWS; static NSHashTable *lists; static SEL PASS, WILL, END, NOTED;

static NSMapTable *rowsOf(id v) {
    NSMapTable *m = objc_getAssociatedObject(v, &ROWS);
    if (!m) { m = [NSMapTable mapTableWithKeyOptions:NSPointerFunctionsWeakMemory | NSPointerFunctionsObjectPointerPersonality valueOptions:NSPointerFunctionsStrongMemory]; objc_setAssociatedObject(v, &ROWS, m, OBJC_ASSOCIATION_RETAIN_NONATOMIC); [lists addObject:v]; }
    return m;
}
static BOOL ofSwiftUI(UICollectionView *v) { id d = v.delegate; return d && strstr(object_getClassName(d), "SwiftUI") != NULL; }
// a list that fills most of a phone's width and half of its height: not the keyboard's rows, not a strip of cards
static BOOL widens(UICollectionView *v) { CGSize s = v.bounds.size; return points > 0 && s.height >= 400 && s.width >= 300 && v.window && (!sui.why || !ofSwiftUI(v)); }
static BOOL onGlass(UICollectionView *v, UIView *c) { return CGRectIntersectsRect(c.frame, v.bounds); }

static void hostsIn(UIView *v, FLRowAhead *r, int deep) {
    for (Class c = object_getClass(v); c && c != UIView.class; c = class_getSuperclass(c)) if (strstr(class_getName(c), "_UIHostingView")) { if (r->n < OF_A_ROW) r->hosts[r->n++] = sui.graph((__bridge void *)v); break; }
    if (deep < 14) for (UIView *w in v.subviews) hostsIn(w, r, deep + 1);
}
// the graphs in the row as they are now: a page of its own may have come into it
static void take(FLRowAhead *r, UIView *cell, BOOL back) {
    if (sui.why) return;
    forget(r); hostsIn(cell, r, 0);
    for (int k = 0; k < r->n; k++) { stand(r->hosts[k]); hold(r->hosts[k], back); }
}
static FLRowAhead *rowFor(UICollectionView *v, UIView *cell, NSIndexPath *p) {
    FLRowAhead *r = [FLRowAhead new]; r->at = p; r->seen = onGlass(v, cell); [rowsOf(v) setObject:r forKey:cell]; return r;
}
// what has come onto the glass since the last pass, or has left it
static void look(UICollectionView *v) {
    NSMapTable *m = rowsOf(v); BOOL sw = ofSwiftUI(v), wide = widens(v);
    for (UICollectionViewCell *c in m.keyEnumerator.allObjects) {
        FLRowAhead *r = [m objectForKey:c]; BOOL is = r && onGlass(v, c);
        if (!r || is == r->seen) continue;
        r->seen = is; LINE(is ? 'S' : 'G', v, r, c);
        if (is ? r->told : !r->told || !wide) continue;
        r->told = is; r->at = [v indexPathForCell:c] ?: r->at; take(r, c, !is); LINE(is ? 'W' : 'E', v, r, c);
        if (sw) for (int k = 0; k < r->n; k++) over(r->hosts[k], is ? (void *)insertOne : (void *)removeOne);
        else (is ? will0 : end0)(v, is ? WILL : END, c, r->at);
    }
}
static long pass1(UICollectionView *v, SEL s, BOOL b) {
    id was = widening; widening = widens(v) ? v : nil; BOOL mine = widening || objc_getAssociatedObject(v, &ROWS); long r = pass0(v, s, b); widening = was;
    if (mine) look(v);
    return r;
}
static CGRect bounds1(id v, SEL s) { CGRect r = bounds0(v, s); if (widening == v) { r.origin.y -= points; r.size.height += 2 * points; } return r; }
static void will1(UICollectionView *v, SEL s, UICollectionViewCell *c, NSIndexPath *p) {
    if (!widens(v) || ((BOOL (*)(id, SEL))objc_msgSend)(c, NOTED)) { will0(v, s, c, p); return; }
    BOOL sw = ofSwiftUI(v); FLRowAhead *old = [rowsOf(v) objectForKey:c];
    if (old && !old->told && !sw) { old->at = p; return; }   // UIKit asks again at every pass, for it has told nobody
    if (old) forget(old);
    FLRowAhead *r = rowFor(v, c, p); r->told = r->seen; take(r, c, !r->told); LINE(r->told ? 'W' : 'H', v, r, c);
    if (r->seen) LINE('S', v, r, c);
    if (r->told || sw) will0(v, s, c, p);
}
static void end1(UICollectionView *v, SEL s, UICollectionViewCell *c, NSIndexPath *p) {
    NSMapTable *m = objc_getAssociatedObject(v, &ROWS); FLRowAhead *r = c ? [m objectForKey:c] : nil;
    if (r && r->told) LINE('E', v, r, c);
    end0(v, s, c, p);   // of a row held back nobody hears: UIKit knows that it told nobody, and SwiftUI's effects are removed
    if (r) { forget(r); [m removeObjectForKey:c]; }
}
// The app asks which rows are seen. UIKit and SwiftUI ask, too, to bring them up to date: they get all
static BOOL theAppAsks(void *back) {
    static const void *mine; Dl_info i; if (!mine) mine = dladdr((void *)theAppAsks, &i) ? i.dli_fbase : NULL;
    return dladdr(back, &i) && i.dli_fname && i.dli_fbase != mine && !strstr(i.dli_fname, "/UIKitCore") && !strstr(i.dli_fname, "/SwiftUI");
}
static NSArray *cells1(UICollectionView *v, SEL s) {
    NSArray *a = cells0(v, s); if (!widens(v) || !theAppAsks(__builtin_return_address(0))) return a;
    return [a filteredArrayUsingPredicate:[NSPredicate predicateWithBlock:^BOOL(UIView *c, id x) { return onGlass(v, c); }]];
}
static NSArray *paths1(UICollectionView *v, SEL s) {
    NSArray *a = paths0(v, s); if (!widens(v) || !theAppAsks(__builtin_return_address(0))) return a;
    return [a filteredArrayUsingPredicate:[NSPredicate predicateWithBlock:^BOOL(NSIndexPath *p, id x) { UIView *c = [v cellForItemAtIndexPath:p]; return !c || onGlass(v, c); }]];
}

// ---------- on and off, on the main thread
static struct { const char *name; void *ours; IMP theirs; } methods[] = {{"_updateVisibleCellsNow:", pass1, nil}, {"_visibleBounds", bounds1, nil}, {"_notifyWillDisplayCellIfNeeded:forIndexPath:", will1, nil},
    {"_notifyDidEndDisplayingCellIfNeeded:forIndexPath:", end1, nil}, {"visibleCells", cells1, nil}, {"indexPathsForVisibleItems", paths1, nil}};
enum { METHODS = sizeof methods / sizeof *methods };
static BOOL in;

static void listsIn(UIView *v, NSMutableArray *to, int deep) { if ([v isKindOfClass:UICollectionView.class]) [to addObject:v]; if (deep < 60) for (UIView *w in v.subviews) listsIn(w, to, deep + 1); }
static void put(BOOL yes) { for (int i = 0; i < METHODS; i++) method_setImplementation(class_getInstanceMethod(UICollectionView.class, sel_registerName(methods[i].name)), yes ? (IMP)methods[i].ours : methods[i].theirs); in = yes; }

#ifdef FL_ROWS_LOG
// whether every method and the effect's update are Apple's own, by the image they lie in
static void ownCheck(const char *when) {
    char b[200] = "none"; int n = 0; Dl_info i;
    for (int k = 0; k < METHODS; k++) { IMP p = method_getImplementation(class_getInstanceMethod(UICollectionView.class, sel_registerName(methods[k].name)));
        if (!(dladdr((void *)p, &i) && strstr(i.dli_fname, "/UIKitCore")) && n < 150) n += snprintf(b + n, sizeof b - n, "%s of %s ", methods[k].name, dladdr((void *)p, &i) ? i.dli_fname + (strlen(i.dli_fname) > 60 ? strlen(i.dli_fname) - 60 : 0) : "?"); }
    note("%s: methods that are not Apple's: %s; the update is %s", when, b, !sui.type ? "not looked at" : sui.type->update == (void *)sui.update ? "its own" : "ours");
}
#else
#define ownCheck(when) ((void)0)
#endif
static const char *begin(double by) {
    if (in) { points = by; for (UICollectionView *v in lists.allObjects) pass1(v, PASS, YES); return NULL; }
    for (int i = 0; i < METHODS; i++) { Method m = class_getInstanceMethod(UICollectionView.class, sel_registerName(methods[i].name)); if (!m) return methods[i].name; methods[i].theirs = method_getImplementation(m); }
    pass0 = (PassFn)methods[0].theirs; bounds0 = (RectFn)methods[1].theirs; will0 = (NoteFn)methods[2].theirs; end0 = (NoteFn)methods[3].theirs; cells0 = (ListFn)methods[4].theirs; paths0 = (ListFn)methods[5].theirs;
    PASS = sel_registerName(methods[0].name); WILL = sel_registerName(methods[2].name); END = sel_registerName(methods[3].name); NOTED = sel_registerName("_hasNotifiedIsDisplaying"); lists = [NSHashTable weakObjectsHashTable];
    if (!sui.effect && !sui.why) sui.why = readSwiftUI();
    note("begins, %.0f points, SwiftUI's lists: %s", by, sui.why ?: "yes"); points = by; put(YES);
    if (sui.type) __atomic_store_n(&sui.type->update, (void *)updated, __ATOMIC_RELEASE);
    // the rows that are there already have been told
    NSMutableArray *found = [NSMutableArray new];
    for (UIScene *s in UIApplication.sharedApplication.connectedScenes) if ([s isKindOfClass:UIWindowScene.class]) for (UIWindow *w in ((UIWindowScene *)s).windows) listsIn(w, found, 0);
    for (UICollectionView *v in found) if (widens(v)) {
        for (UICollectionViewCell *c in cells0(v, sel_registerName("visibleCells"))) { FLRowAhead *r = rowFor(v, c, [v indexPathForCell:c]); r->told = YES; take(r, c, NO); if (r->seen) LINE('S', v, r, c); }
        pass1(v, PASS, YES);
    }
    return NULL;
}
static void finish(void) {
    if (!in) return;
    points = 0;
    for (UICollectionView *v in lists.allObjects) pass1(v, PASS, YES);   // the rows ahead go, and nobody hears of it
    int left = 0, ahead_ = 0;
#ifdef FL_ROWS_LOG
    for (UICollectionView *v in lists.allObjects) for (UIView *c in cells0(v, sel_registerName("visibleCells"))) ahead_ += !onGlass(v, c);
#endif
    for (UICollectionView *v in lists.allObjects) { NSMapTable *m = rowsOf(v); for (id c in m.keyEnumerator.allObjects) { FLRowAhead *r = [m objectForKey:c]; if (!r->told) left++; forget(r); } objc_setAssociatedObject(v, &ROWS, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    if (sui.type) __atomic_store_n(&sui.type->update, (void *)sui.update, __ATOMIC_RELEASE);
    put(NO); note("ends, %d rows ahead are still there, %d of them held back", ahead_, left); (void)left; (void)ahead_; ownCheck("off");
}

// ---------- the scene's reader asks for them
#define ROWS_PAGE "/frames/scene.rows"
static int asked(void) {   // the points on the page (text, 1 to 2000), 0 when there is none
    char b[8] = {0}; struct stat st; int f = open(ROWS_PAGE, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK); if (f < 0) return 0;
    ssize_t n = !fstat(f, &st) && S_ISREG(st.st_mode) ? read(f, b, sizeof b - 1) : 0; close(f); int by = n > 0 ? atoi(b) : 0;
    return by > 0 && by <= 2000 ? by : 0;
}
static void follow(void) {   // on the main thread, four times a second while they are on
    static dispatch_source_t t; static st_demand lease; int by = asked();
    if (by && !t) { memset(&lease, 0, sizeof lease); lease.fd = -1; }
    if (by && !st_demand_poll(&lease, "/frames/scene.demand", clock_gettime_nsec_np(CLOCK_UPTIME_RAW))) by = 0;
    if (!by) { if (t) { dispatch_source_cancel(t); t = nil; if (lease.fd >= 0) close(lease.fd); lease.fd = -1; finish(); } return; }
    if (!in || points != by) { const char *why = begin(by); if (why) { note("off: no %s", why); return; } }
    if (t) return;
    t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue()); dispatch_source_set_timer(t, dispatch_time(DISPATCH_TIME_NOW, 250 * NSEC_PER_MSEC), 250 * NSEC_PER_MSEC, 50 * NSEC_PER_MSEC);
    dispatch_source_set_event_handler(t, ^{ follow(); }); dispatch_resume(t);
}
extern void (*_Atomic fl_frames_named)(const char *name);   // text_input.m: a name that came into /frames, on its own thread
static void named(const char *name) { if (!strcmp(name, "scene.rows")) dispatch_async(dispatch_get_main_queue(), ^{ follow(); }); }
__attribute__((constructor)) static void start(void) {
#ifdef FL_ROWS_LOG
    NSString *p = [NSHomeDirectory() stringByAppendingPathComponent:@"tmp/ahead.log"]; out = open(p.fileSystemRepresentation, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600); ownCheck("at the start");
#endif
    fl_frames_named = named; if (asked()) dispatch_async(dispatch_get_main_queue(), ^{ follow(); });   // a viewer was there before the app
}
