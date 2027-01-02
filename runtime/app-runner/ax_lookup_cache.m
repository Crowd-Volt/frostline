// lab 4 L4-0139 (root note 2026-11-10, lab 3 verdict47 §2): the accessibility lookup storm.
//
// AccessibilityUtilities' -[AXIPCClient connectWithError:] (called from -[AXServer _connectIfNecessary] before each AX
// request) looks its service up in the bootstrap registry every time it is not connected. Frostline hosts no AX server, so
// for com.apple.accessibility.AXBackBoardServer every call is a bootstrap_look_up answered 124, and in device mode the
// registry forwards it to the device host first (two IPC round trips). MEASURED lab 4 turn 40: an iSH launch makes 100-199 of
// them in its first 5 s (DisplayHost's bootstrap-reply n=100 line), lab 3 counted 100-999 per launch, and one lookup whose
// reply is lost (lab 3's darlingserver wakeup) stalls the main thread: the remaining iSH first-screen stalls.
//
// Fix: a negative cache in each process that has it inserted (the app child, and the WebKit helpers through the bridge's
// keep list: MEASURED turn 40, iSH's storm comes from its WebContent processes, not the app). After a connect to a service
// fails, later connects to the same service name fail at once with the same error, without a lookup, for
// FROSTLINE_AX_NEGCACHE_TTL_S seconds (default 600: one launch; 0 turns the whole cache off). A connect that succeeds clears
// the entry. Names in FROSTLINE_AX_UNHOSTED start negative. Nothing changes for a service that answers. Counts are logged as
// `frostline-ax-negcache` lines (1-9, then 10, 20, ..., 100, 200, ...), never any message content.
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#import <os/lock.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <unistd.h>
#include <dispatch/dispatch.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <math.h>   /* lab 2 t119 */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sys/stat.h>
#include "../linux-ui-observer/fl_image_name.h"
#include "../arm-iohid-transport/person_keys.h"

#include "uitest_appearance.h"   // XCUIDevice.shared.appearance in a UI test
#include "uitest_hinge.h"   // XCUIDevice.shared.hinge in a UI test on a phone with two screens

static BOOL (*fl_ax_orig_connect)(id, SEL, NSError **);
static os_unfair_lock fl_ax_lock = OS_UNFAIR_LOCK_INIT;
static NSMutableDictionary<NSString *, NSArray *> *fl_ax_negative;   // name -> @[deadline (NSNumber, s), error or NSNull]
static double fl_ax_ttl_s = 600;
static unsigned long long fl_ax_skipped, fl_ax_misses;
static int fl_ax_installed;

static double fl_ax_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

static int fl_ax_due(unsigned long long n) {
    while (n >= 10 && n % 10 == 0) n /= 10;
    return n == 1;
}

static NSString *fl_ax_name(id client) {
    @try {
        if ([client respondsToSelector:@selector(serviceName)]) {
            id n = [client performSelector:@selector(serviceName)];
            if ([n isKindOfClass:[NSString class]]) return n;
        }
    } @catch (__unused id e) {
    }
    return nil;
}

static BOOL fl_ax_connect(id self, SEL _cmd, NSError **error) {
    NSString *name = fl_ax_name(self);
    if (name) {
        NSError *cached = nil;
        BOOL skip = NO;
        unsigned long long n = 0;
        os_unfair_lock_lock(&fl_ax_lock);
        NSArray *e = fl_ax_negative[name];
        if (e && fl_ax_now() < [e[0] doubleValue]) {
            skip = YES;
            n = ++fl_ax_skipped;
            cached = [e[1] isKindOfClass:[NSError class]] ? e[1] : nil;
        }
        os_unfair_lock_unlock(&fl_ax_lock);
        if (skip) {
            if (fl_ax_due(n))
                fprintf(stderr, "frostline-ax-negcache skip name=%s n=%llu\n", name.UTF8String, n);
            if (error) *error = cached;
            return NO;
        }
    }
    BOOL ok = fl_ax_orig_connect(self, _cmd, error);
    if (name) {
        unsigned long long n = 0;
        os_unfair_lock_lock(&fl_ax_lock);
        if (ok) {
            [fl_ax_negative removeObjectForKey:name];
        } else {
            fl_ax_negative[name] = @[ @(fl_ax_now() + fl_ax_ttl_s), (error && *error) ? *error : (id)[NSNull null] ];
            n = ++fl_ax_misses;
        }
        os_unfair_lock_unlock(&fl_ax_lock);
        if (!ok && fl_ax_due(n))
            fprintf(stderr, "frostline-ax-negcache miss name=%s n=%llu ttl_s=%.0f error=%s/%ld\n", name.UTF8String, n, fl_ax_ttl_s,
                    (error && *error) ? (*error).domain.UTF8String : "nil", (error && *error) ? (long)(*error).code : 0L);
    }
    return ok;
}

static void fl_ax_install(void) {
    if (__atomic_load_n(&fl_ax_installed, __ATOMIC_ACQUIRE)) return;
    Class c = objc_getClass("AXIPCClient");
    if (!c) return;
    if (__atomic_exchange_n(&fl_ax_installed, 1, __ATOMIC_ACQ_REL)) return;
    Method m = class_getInstanceMethod(c, @selector(connectWithError:));
    if (!m) {
        fprintf(stderr, "frostline-ax-negcache off (AXIPCClient has no connectWithError:)\n");
        return;
    }
    fl_ax_orig_connect = (BOOL (*)(id, SEL, NSError **))method_setImplementation(m, (IMP)fl_ax_connect);
    fprintf(stderr, "frostline-ax-negcache on ttl_s=%.0f\n", fl_ax_ttl_s);
}

// AccessibilityUtilities is dlopened by CoreFoundation after launch (MEASURED turn 40). dyld's add-image callback runs
// before the ObjC runtime has registered the image's classes (objc_getClass found nothing there), and objc_addLoadImageFunc
// from this constructor trapped the app (SIGTRAP, MEASURED). So the callback only notices the image; a utility queue then
// installs as soon as the class is registered (polled every 1 ms, at most 2 s).
static void fl_ax_image_added(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    static int queued;
    if (__atomic_load_n(&fl_ax_installed, __ATOMIC_ACQUIRE) || __atomic_load_n(&queued, __ATOMIC_ACQUIRE)) return;
    const char *name = fl_image_install_name(mh);   // dladdr here: 18 ms of every iOS service's start (MEASURED in assetsd)
    if (!name || !strstr(name, "/AccessibilityUtilities.framework/")) return;
    if (__atomic_exchange_n(&queued, 1, __ATOMIC_ACQ_REL)) return;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0), ^{
        for (int i = 0; i < 2000 && !__atomic_load_n(&fl_ax_installed, __ATOMIC_ACQUIRE); i++) {
            fl_ax_install();
            if (!__atomic_load_n(&fl_ax_installed, __ATOMIC_ACQUIRE)) usleep(1000);
        }
    });
}



// The language model of kbd's input managers loads in the background by default (TILanguageModelLoader hands out a stub
// until the real one is in), and an input manager is only made at the first focus. So the first keyboard's candidate request
// ran against the stub and came back empty, and nothing asks again until the text changes: an empty QuickType bar where the
// Mac shows I / The / I'm (MEASURED parityfix-B r1, FSNotes new note: empty in 8 of 8 fresh launches, also after 25 s of
// kbd idle time; after type + delete the same three candidates appear). Loading on the request instead makes the first answer
// the real one. Queued from the constructor, so it runs on kbd's main queue before the first client's request.
static void fl_kbd_load_model_on_request(void) {
    Class c = objc_getClass("TILanguageModelLoaderManager");
    SEL sel = sel_registerName("setAsynchronousLoad:");
    if (!c || !class_getClassMethod(c, sel)) { fprintf(stderr, "frostline-kbd-model no setAsynchronousLoad:\n"); return; }
    ((void (*)(Class, SEL, BOOL))objc_msgSend)(c, sel, NO);
    fprintf(stderr, "frostline-kbd-model load=on-request\n");
}

// A letter that a person types as a hardware key while the software keyboard is on the glass gets its touch, and a program's
// letters stay as they were sent.
//
// Apple's typing engine in kbd weighs touches, not letters. For a hardware keyboard kbd makes the touch itself, in the middle
// of the key (-[TIKeyboardInputManagerWrapper handleKeyboardInput:...] asks isHardwareKeyboardAutocorrectionEnabled, then calls
// addSynthesizedTouchToInput:keyboardState:); from the software keyboard the finger's touch comes along. A Frostline phone
// shows the software keyboard and takes hardware keys, and UIKit, which sees no keyboard attached, sends kbd "no hardware
// keyboard" with a key that has no touch: neither case, so the engine read letters it had no touch for. After a curly
// apostrophe it then took the last two words for a slip of the first ("know what" -> "know"), and each later word was lost the
// same way (MEASURED 26.5: 22 of 25 sentences with "don't" or "can't" lost words; Apple's simulator loses none). With the
// touch, as Apple makes it, every sentence is whole, and words are corrected as on a phone in the hand.
//
// A program's keys (person_keys.h) stay without a touch, and a correction that comes of them is blocked the way Apple blocks one
// that the person has undone (shouldBlockAutocorrection:): the text stands as it was sent, as after a UI test's typeText on
// Apple's simulator, and no word is lost here either. The suggestions stay. The finger's next key ends it: it has a touch. The
// Chinese and Japanese input managers are left out: what they put for the letters is what was typed them for, no correction.
// Only a key gets a touch: one character or a backspace, corrections on, no touch yet and no accepted candidate. The mode
// itself stays: hardware mode would take the software keyboard and its suggestions away.
// isHardwareKeyboardAutocorrectionEnabled has two other callers, both ask it in hardware mode only (READ, TextInputCore 26.5).
// Host test: canon/stack/runner/tests/test_kbd_touch.py compiles from here to the end mark as C.
static id fl_kbd_get(id o, const char *name) { return ((id (*)(id, SEL))objc_msgSend)(o, sel_registerName(name)); }
static BOOL fl_kbd_is(id o, const char *name) { return ((BOOL (*)(id, SEL))objc_msgSend)(o, sel_registerName(name)); }
static BOOL (*fl_kbd_asks_orig)(id, SEL);
static void (*fl_kbd_touch_orig)(id, SEL, id, id);
static BOOL (*fl_kbd_block_orig)(id, SEL, id);
static BOOL fl_kbd_program;   // the last key was a program's
static BOOL fl_kbd_asks(id self, SEL _cmd) {   // -isHardwareKeyboardAutocorrectionEnabled, at each key: may it be given a touch?
    fl_kbd_program = NO;
    if (fl_kbd_asks_orig(self, _cmd)) return YES;
    return fl_kbd_is(fl_kbd_get(self, "keyboardState"), "autocorrectionEnabled");
}
static void fl_kbd_touch(id self, SEL _cmd, id input, id state) {   // -addSynthesizedTouchToInput:keyboardState:, for a key without one
    if (!fl_kbd_is(state, "hardwareKeyboardMode")) {   // the answer above is ours: a key, and nothing else that comes without a touch
        id text = fl_kbd_get(input, "string");
        BOOL letter = text && ((unsigned long (*)(id, SEL))objc_msgSend)(text, sel_registerName("length")) == 1;
        if (fl_kbd_get(input, "acceptedCandidate") || !(letter || fl_kbd_is(input, "isBackspace"))) return;
        if (!fl_person_keys()) { fl_kbd_program = YES; return; }
    }
    fl_kbd_touch_orig(self, _cmd, input, state);
}
static BOOL fl_kbd_converts(id self) {
    Class converting = objc_getClass("TIKeyboardInputManagerMecabra");
    for (Class c = object_getClass(self); converting && c; c = class_getSuperclass(c)) if (c == converting) return YES;
    return NO;
}
static BOOL fl_kbd_block(id self, SEL _cmd, id correction) {   // -shouldBlockAutocorrection:
    return (fl_kbd_program && !fl_kbd_converts(self)) || fl_kbd_block_orig(self, _cmd, correction);
}
static void fl_kbd_touch_for_keys(void) {
    Class c = objc_getClass("TIKeyboardInputManager"), in = objc_getClass("TIKeyboardInput");
    Class st = objc_getClass("TIKeyboardState");
    Method asks = c ? class_getInstanceMethod(c, sel_registerName("isHardwareKeyboardAutocorrectionEnabled")) : NULL;
    Method touch = c ? class_getInstanceMethod(c, sel_registerName("addSynthesizedTouchToInput:keyboardState:")) : NULL;
    Method block = c ? class_getInstanceMethod(c, sel_registerName("shouldBlockAutocorrection:")) : NULL;
    BOOL known = asks && touch && block && class_getInstanceMethod(c, sel_registerName("keyboardState")) && in && st
        && class_getInstanceMethod(in, sel_registerName("string")) && class_getInstanceMethod(in, sel_registerName("isBackspace"))
        && class_getInstanceMethod(in, sel_registerName("acceptedCandidate"))
        && class_getInstanceMethod(st, sel_registerName("autocorrectionEnabled"))
        && class_getInstanceMethod(st, sel_registerName("hardwareKeyboardMode"));
    if (!known) { fprintf(stderr, "frostline-kbd-touch off (this TextInputCore is another one)\n"); return; }
    fl_kbd_touch_orig = (void (*)(id, SEL, id, id))method_setImplementation(touch, (IMP)fl_kbd_touch);
    fl_kbd_block_orig = (BOOL (*)(id, SEL, id))method_setImplementation(block, (IMP)fl_kbd_block);
    fl_kbd_asks_orig = (BOOL (*)(id, SEL))method_setImplementation(asks, (IMP)fl_kbd_asks);
    fprintf(stderr, "frostline-kbd-touch on\n");
}
// end of the touch for keys

// lab 2 t70 C182: the keyboard daemon's first input manager. kbd builds it for the first keyboard state of the first text field
// (-[TIKeyboardInputManager initWithConfig:keyboardState:]); about 60% of that init is +[TIAppAutofillManager sharedInstance], a
// process-wide dispatch-once whose SFAppAutoFillOneTimeCodeProvider soft-links IMCore (dlopen) and connects SafariCore's agents
// (MEASURED lab 2 t70: 99 of 163 busy kbd main-thread samples, 64 of them that dlopen; Frostline has no dyld shared cache, so the
// dlopen maps every image one by one). In kbd only, the singleton is made once on kbd's main queue (where the input manager
// makes it) as soon as kbd runs; with kbd prewarmed after the first UI (launch.py kbd@ui) the first keyboard no longer waits for
// it: Wikipedia (services route) keyboard did-show 1721-1812 ms without the warm, 1407-1463 with it (MEASURED t70, 3+3; the warm
// itself takes 410-880 ms in kbd). LINUX_DISPLAY_KBD_WARM=0 (run.py FROSTLINE_KBD_WARM=0) = off.
static void fl_kbd_warm_init(void) {
    const char *prog = getprogname();
    if (!prog || strcmp(prog, "kbd")) return;
    dispatch_async(dispatch_get_main_queue(), ^{ fl_kbd_load_model_on_request(); fl_kbd_touch_for_keys(); });
    const char *on = getenv("LINUX_DISPLAY_KBD_WARM");
    if (on && !strcmp(on, "0")) { fprintf(stderr, "frostline-kbd-warm off\n"); return; }
    dispatch_async(dispatch_get_main_queue(), ^{
        Class c = objc_getClass("TIAppAutofillManager");
        SEL sel = sel_registerName("sharedInstance");
        if (!c || !class_getClassMethod(c, sel)) { fprintf(stderr, "frostline-kbd-warm no TIAppAutofillManager\n"); return; }
        double t0 = fl_ax_now();
        id shared = ((id (*)(Class, SEL))objc_msgSend)(c, sel);
        fprintf(stderr, "frostline-kbd-warm autofill=%d ms=%.1f\n", shared != nil, (fl_ax_now() - t0) * 1000);
    });
}

// lab 2 t60 C165 (the AXRuntime requesting-client override) was removed in canon4.35: Darling D175 answers proc_name from the
// executable path, so AXRuntime derives testmanagerd's client type itself (MEASURED lab 2 t61: C165 logged "name ok" and did nothing).
__attribute__((constructor)) static void fl_ax_negcache_init(void) {
    fl_kbd_warm_init();    // C182: independent of the negative cache
    const char *t = getenv("FROSTLINE_AX_NEGCACHE_TTL_S");
    if (t && *t) fl_ax_ttl_s = atof(t);
    if (fl_ax_ttl_s <= 0) {
        fprintf(stderr, "frostline-ax-negcache off (FROSTLINE_AX_NEGCACHE_TTL_S=%s)\n", t);
        return;
    }
    fl_ax_negative = [NSMutableDictionary dictionary];
    // Names Frostline never hosts start negative, so not even the first connect looks them up (MEASURED turn 40: one miss
    // per process is ~9 lookups per iSH launch, the app plus its WebKit helpers). The error is the one the real miss returns
    // (domain IPC, code 0, MEASURED). FROSTLINE_AX_UNHOSTED: comma-separated names; empty or "-" = none.
    const char *u = getenv("FROSTLINE_AX_UNHOSTED");
    NSString *unhosted = u ? @(u) : @"com.apple.accessibility.AXBackBoardServer";
    for (NSString *n in [unhosted componentsSeparatedByString:@","])
        if (n.length > 1)
            fl_ax_negative[n] = @[ @(1e300), [NSError errorWithDomain:@"IPC" code:0 userInfo:nil] ];
    fl_ax_install();   // AccessibilityUtilities is usually mapped already (UIKitCore links it)
    if (!__atomic_load_n(&fl_ax_installed, __ATOMIC_ACQUIRE)) {
        fprintf(stderr, "frostline-ax-negcache waiting for AccessibilityUtilities\n");
        _dyld_register_func_for_add_image(fl_ax_image_added);   // else when it loads
    }
}

// lab 2 C175: Spotlight's searchd has a usable index before its first client query.
//
// MEASURED lab 2 turn 65 (canon 4.34, G2 ShapeScript and U13 Readium, document browser / picker Recents):
// 1. Every index open crashed searchd: SpotlightIndex's ContentIndexExceptionHandler (makeThreadId) registers each index
//    thread for EXC_BAD_ACCESS with thread_set_exception_ports(thread, 0x22, port, EXCEPTION_STATE_IDENTITY |
//    MACH_EXCEPTION_CODES, ARM_EXCEPTION_STATE64) and asserts krc == KERN_SUCCESS (writes 0xBAD: SIGSEGV, 5-8 searchd
//    restarts per launch). On those index threads darlingserver answers KERN_INVALID_ARGUMENT for any state-carrying
//    behavior (flavor 6 or 7, fresh port or not), and KERN_SUCCESS for EXCEPTION_DEFAULT; the same call succeeds on other
//    searchd threads (the main thread, a global-queue thread). The exception port only matters when a mapped index page
//    faults (INFERRED: Darling delivers that as a signal, so the handler would not run either way). Fix: in searchd only, SpotlightIndex's import of
//    thread_set_exception_ports is rebound (its __got slot must hold the libsystem_kernel function, else nothing is
//    changed) to a wrapper that, only after that exact refusal, registers the same port with EXCEPTION_DEFAULT |
//    MACH_EXCEPTION_CODES. Kill switch FROSTLINE_SEARCHD_EXC_FALLBACK=0.
// 2. With searchd running, the index of a new device (or a cleared app's data) does not exist yet: searchd's start only
//    opens an existing index, so the first client queries (the picker's, 18-30 ms after searchd starts) get no task ("no
//    indexers are available") and the picker shows "Content Unavailable" without retrying. The index is created later by
//    the first indexing client (readyIndex: YES, ~1.7 s on). A device always has its index. Fix: when
//    -[SPCoreSpotlightIndexer start] returns, each concrete indexer is readied on its own indexQueue with readyIndex:YES
//    (open or create), and a query that finds no indexer while that is in progress waits for it (at most
//    FROSTLINE_SEARCHD_HOLD_MS, default 6000) and is tried once more. searchd is a demand job (C172), so an app that never
//    uses Spotlight pays nothing. Kill switch FROSTLINE_SEARCHD_READY_INDEX=0 (no readying and no hold).
#import <mach/mach.h>
#import "../linux-ui-observer/indirect_names.h"
#include "../linux-ui-observer/shared_slots.h"
#import <objc/message.h>
#include <sys/mman.h>
#include <errno.h>

static kern_return_t (*fl_sd_tsep_real)(thread_act_t, exception_mask_t, mach_port_t, exception_behavior_t, thread_state_flavor_t);
static int fl_sd_tsep_fallbacks;
static kern_return_t fl_sd_tsep(thread_act_t t, exception_mask_t m, mach_port_t p, exception_behavior_t b, thread_state_flavor_t f) {
    kern_return_t kr = fl_sd_tsep_real(t, m, p, b, f);
    if (kr == KERN_INVALID_ARGUMENT && MACH_PORT_VALID(p) && (b & ~MACH_EXCEPTION_MASK) != EXCEPTION_DEFAULT) {
        kern_return_t k2 = fl_sd_tsep_real(t, m, p, (exception_behavior_t)(EXCEPTION_DEFAULT | (b & MACH_EXCEPTION_MASK)), THREAD_STATE_NONE);
        int n = __atomic_add_fetch(&fl_sd_tsep_fallbacks, 1, __ATOMIC_RELAXED);
        if (n <= 3 || n % 50 == 0) fprintf(stderr, "frostline-searchd exc-ports fallback n=%d mask=0x%x behavior=0x%x flavor=%d kr=0x%x default_kr=0x%x\n", n, m, b, f, kr, k2);
        if (k2 == KERN_SUCCESS) kr = k2;
    }
    return kr;
}
// 3. (found with logs.searchd once 1 was fixed) the new index is never "fully created": searchd writes its indexState with
//    MetadataUtilities' fd_pwrite -> guarded_pwrite_np, which Darling does not implement (ENOSYS, "pwrite(.. indexState ..)
//    err:78"), so every open reports "Not fully created" and each query ends CSSearchQueryErrorDomain -2001 ("Content
//    Unavailable"). Darling enforces no fd guards (guarded_open_np keeps no guard either), so in searchd a guarded write that
//    the kernel answers ENOSYS is done as the plain write it guards. Same rebinding and checks as 1; kill switch
//    FROSTLINE_SEARCHD_GUARDED_WRITE=0. The general fix is Darling implementing syscalls 485/486/487 (note to lab 3).
static ssize_t (*fl_sd_gpw_real)(int, const void *, const void *, size_t, off_t);
static ssize_t (*fl_sd_gw_real)(int, const void *, const void *, size_t);
static int fl_sd_gw_plain;
static void fl_sd_gw_note(const char *what) {
    int n = __atomic_add_fetch(&fl_sd_gw_plain, 1, __ATOMIC_RELAXED);
    if (n <= 3 || n % 100 == 0) fprintf(stderr, "frostline-searchd %s ENOSYS -> plain write n=%d\n", what, n);
}
static ssize_t fl_sd_gpw(int fd, const void *guard, const void *buf, size_t n, off_t off) {
    ssize_t r = fl_sd_gpw_real(fd, guard, buf, n, off);
    if (r < 0 && errno == ENOSYS) { fl_sd_gw_note("guarded_pwrite_np"); r = pwrite(fd, buf, n, off); }
    return r;
}
static ssize_t fl_sd_gw(int fd, const void *guard, const void *buf, size_t n) {
    ssize_t r = fl_sd_gw_real(fd, guard, buf, n);
    if (r < 0 && errno == ENOSYS) { fl_sd_gw_note("guarded_write_np"); r = write(fd, buf, n); }
    return r;
}
// Rebinds `symbol` (C name) in one image's symbol-pointer sections to `repl`. A slot is changed only while it holds the
// libsystem_kernel function (dlsym), which is then saved in *real; anything else is left alone and logged.
static int fl_sd_rebind(const struct mach_header_64 *mh, intptr_t slide, const char *symbol, void *repl, void **real) {
    struct fl_names names; void *want = dlsym(RTLD_DEFAULT, symbol);
    if (!want || !fl_names_of(mh, slide, &names)) { fprintf(stderr, "frostline-rebind %s not rebound (no symbol tables)\n", symbol); return 0; }
    int done = 0;
    const struct load_command *lc = (const void *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, lc = (const void *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *sg = (const void *)lc;
        const struct section_64 *sc = (const void *)(sg + 1);
        for (uint32_t j = 0; j < sg->nsects; j++) {
            uint32_t ty = sc[j].flags & SECTION_TYPE;
            if (ty != S_NON_LAZY_SYMBOL_POINTERS && ty != S_LAZY_SYMBOL_POINTERS) continue;
            void **slots = (void **)((uintptr_t)slide + sc[j].addr);
            for (uint64_t k = 0; k < sc[j].size / sizeof(void *); k++) {
                uint32_t room; const char *nm = fl_name_at(&names, sc[j].reserved1 + k, &room);
                if (!nm || nm[0] != '_' || !fl_name_is(nm + 1, room - 1, symbol)) continue;
                if (slots[k] != want) {   // the original binding check: anything else (already patched, interposed) is left alone
                    fprintf(stderr, "frostline-rebind %s not rebound (slot holds %p, expected %p)\n", symbol, slots[k], want);
                    continue;
                }
                uintptr_t page = (uintptr_t)&slots[k] & ~(uintptr_t)(getpagesize() - 1);
                if (mprotect((void *)page, getpagesize(), PROT_READ | PROT_WRITE)) { fprintf(stderr, "frostline-rebind %s mprotect failed\n", symbol); continue; }
                *real = want;
                slots[k] = repl;
                done++;
            }
        }
    }
    if (!done && fl_shared_stubs((const struct mach_header *)mh, slide, &(uint32_t *){NULL})) {   // iOS 27: no table of its own
        *real = want;
        done = fl_stubs_rebind((const struct mach_header *)mh, slide, want, repl);
    }
    fprintf(stderr, "frostline-rebind %s rebound=%d\n", symbol, done);
    return done;
}
static int fl_sd_exc_on = 1, fl_sd_gw_on = 1;
static void fl_sd_image_added(const struct mach_header *mh, intptr_t slide) {
    Dl_info di;
    if (mh->magic != MH_MAGIC_64 || !dladdr(mh, &di) || !di.dli_fname) return;
    if (fl_sd_exc_on && strstr(di.dli_fname, "/SpotlightIndex.framework/SpotlightIndex"))
        fl_sd_rebind((const struct mach_header_64 *)mh, slide, "thread_set_exception_ports", (void *)fl_sd_tsep, (void **)&fl_sd_tsep_real);
    if (fl_sd_gw_on && strstr(di.dli_fname, "/MetadataUtilities.framework/MetadataUtilities")) {
        fl_sd_rebind((const struct mach_header_64 *)mh, slide, "guarded_pwrite_np", (void *)fl_sd_gpw, (void **)&fl_sd_gpw_real);
        fl_sd_rebind((const struct mach_header_64 *)mh, slide, "guarded_write_np", (void *)fl_sd_gw, (void **)&fl_sd_gw_real);
    }
}

static IMP fl_sd_orig_start, fl_sd_orig_task;
static dispatch_group_t fl_sd_readying;
static long fl_sd_hold_ms = 6000;
static void fl_sd_ready_all(id indexer) {
    id list = ((id (*)(id, SEL))objc_msgSend)(indexer, sel_registerName("concreteIndexers"));
    if ([list isKindOfClass:[NSDictionary class]]) list = [(NSDictionary *)list allValues];
    if (![list conformsToProtocol:@protocol(NSFastEnumeration)]) { fprintf(stderr, "frostline-searchd ready-index: no indexer list\n"); return; }
    int queued = 0;
    for (id ci in (id<NSFastEnumeration>)list) {
        if (![ci respondsToSelector:sel_registerName("indexQueue")] || ![ci respondsToSelector:sel_registerName("readyIndex:")]) {
            fprintf(stderr, "frostline-searchd ready-index: skipped %s\n", object_getClassName(ci));
            continue;
        }
        dispatch_queue_t q = ((id (*)(id, SEL))objc_msgSend)(ci, sel_registerName("indexQueue"));
        if (!q) continue;
        struct timespec t0; clock_gettime(CLOCK_MONOTONIC, &t0);
        dispatch_group_async(fl_sd_readying, q, ^{
            BOOL ok = ((BOOL (*)(id, SEL, BOOL))objc_msgSend)(ci, sel_registerName("readyIndex:"), YES);
            struct timespec t1; clock_gettime(CLOCK_MONOTONIC, &t1);
            fprintf(stderr, "frostline-searchd ready-index ok=%d ms=%.0f\n", ok, (t1.tv_sec - t0.tv_sec) * 1e3 + (t1.tv_nsec - t0.tv_nsec) / 1e6);
        });
        queued++;
    }
    fprintf(stderr, "frostline-searchd ready-index queued=%d\n", queued);
}
static void fl_sd_start(id self, SEL _cmd) {   // -[SPCoreSpotlightIndexer start] returns void
    ((void (*)(id, SEL))fl_sd_orig_start)(self, _cmd);
    fl_sd_ready_all(self);
}
static id fl_sd_task(id self, SEL _cmd, id q, id ctx, id ev, id res, id done) {
    id t = ((id (*)(id, SEL, id, id, id, id, id))fl_sd_orig_task)(self, _cmd, q, ctx, ev, res, done);
    if (!t && dispatch_group_wait(fl_sd_readying, DISPATCH_TIME_NOW) != 0) {   // no indexer yet and readying in progress
        long w = dispatch_group_wait(fl_sd_readying, dispatch_time(DISPATCH_TIME_NOW, fl_sd_hold_ms * NSEC_PER_MSEC));
        t = ((id (*)(id, SEL, id, id, id, id, id))fl_sd_orig_task)(self, _cmd, q, ctx, ev, res, done);
        fprintf(stderr, "frostline-searchd query held until index ready (wait=%s) task=%d\n", w ? "timeout" : "ok", t != nil);
    }
    static int logged;
    if (__atomic_add_fetch(&logged, 1, __ATOMIC_RELAXED) <= 5) fprintf(stderr, "frostline-searchd query task=%d\n", t != nil);   // the first few only
    return t;
}
static void fl_sd_hook(int tries) {
    Class k = objc_getClass("SPCoreSpotlightIndexer");
    Method ms = k ? class_getInstanceMethod(k, sel_registerName("start")) : NULL;
    Method mt = k ? class_getInstanceMethod(k, sel_registerName("_taskForQueryWithQueryString:queryContext:eventHandler:resultsHandler:completionHandler:")) : NULL;
    if (ms && mt) {
        fl_sd_orig_task = method_setImplementation(mt, (IMP)fl_sd_task);
        fl_sd_orig_start = method_setImplementation(ms, (IMP)fl_sd_start);
        fprintf(stderr, "frostline-searchd ready-index hooked tries=%d\n", tries);
        return;
    }
    if (tries >= 2000) { fprintf(stderr, "frostline-searchd ready-index: SPCoreSpotlightIndexer not found\n"); return; }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 1000000), dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0), ^{ fl_sd_hook(tries + 1); });
}
__attribute__((constructor)) static void fl_searchd_init(void) {
    const char *pn = getprogname();
    if (!pn || strcmp(pn, "searchd")) return;
    const char *x = getenv("FROSTLINE_SEARCHD_EXC_FALLBACK"), *g = getenv("FROSTLINE_SEARCHD_GUARDED_WRITE");
    fl_sd_exc_on = !(x && !strcmp(x, "0"));
    fl_sd_gw_on = !(g && !strcmp(g, "0"));
    if (fl_sd_exc_on || fl_sd_gw_on) _dyld_register_func_for_add_image(fl_sd_image_added);
    const char *r = getenv("FROSTLINE_SEARCHD_READY_INDEX");
    if (r && !strcmp(r, "0")) return;
    const char *h = getenv("FROSTLINE_SEARCHD_HOLD_MS");
    if (h && *h) fl_sd_hold_ms = atol(h);
    fl_sd_readying = dispatch_group_create();
    Class k = objc_getClass("SPCoreSpotlightIndexer");
    if (k) fl_sd_hook(0);   // SpotlightDaemon is linked by searchd, so the class is normally there already
    else fl_sd_hook(1);
}

// lab 2 t119: XCTest screenshots show the screen.
//
// Every XCTest screenshot (XCUIScreen / XCUIElement screenshots, the automatic ones each element resolution attaches, users'
// XCTAttachments) is taken by testmanagerd's ScreenshotProvider: _UIRenderingBufferCreate (an IOSurface), then
// _UIRenderDisplay(options, surface) = CARenderServerSnapshot -> CARenderServerRenderDisplay of the named display, then
// _UIRenderingBufferCreateCGImage (MEASURED, 23F77 testmanagerd + UIKitCore + QuartzCore disassembly). The genuine render
// server in DisplayHost only posts that request to its WindowServer display ("render_display" -> post_notification), and
// Frostline runs no WindowServer compositing: DisplayHost renders its composed root explicitly into its own buffers, with
// the "LCD" display's updates disabled. The surface comes back untouched: every XCTest screenshot was black (lab 4 board v2:
// 164 of 164; lab 2 t119: 7 of 7, 402x874, max channel 0). Giving the root context to the display did not change that.
// Fix: in testmanagerd, its import of _UIRenderDisplay is rebound to a function that fills the IOSurface from the screen
// DisplayHost composes, honouring the request's source rectangle (src-rect, points) and the surface's size (any scale;
// nearest pixel). A request for more than 1 pixel per point from an app that draws at 2x or 3x gets one render at the app's
// scale from DisplayHost's native lane (the render behind `screenshot --native`), as Apple's simulator answers with its
// native pixels: the presented frame is 1x, and upscaling it gave 3x3 blocks on every glyph edge (MEASURED parityfix-B r3,
// 8 apps: 100 % of the 3x3 edge blocks of an XCTest screenshot were one flat colour, Apple's about 31 %). Otherwise, and when the lane
// does not answer, the presented frame (/frames/display.rgba, RGBA, FL_SCREEN_PT_W x FL_SCREEN_PT_H). The
// buffer is UIKit's SDR/HDR pair (_UIRenderingMultiBuffer) or a bare IOSurface; another type or a pixel format other than
// 8-bit BGRA/RGBA is left as UIKit made it (logged). Switch: FROSTLINE_XCT_SCREENSHOT_FRAME=0 = off.
#define FL_SCREEN_OUTSIDE 1
#include "../arm-display/screen_geometry.h"
typedef const void *FLIOSurfaceRef;
// _UIRenderDisplay(options, createBuffer): UIKit computes the destination size and calls createBuffer(size, bufferOptions),
// testmanagerd's closure, which returns the buffer (_UIRenderingBufferCreate); UIKit then renders into it and returns
// (MEASURED t119 k1: the second argument is a block). The hook wraps that block to keep the buffer, lets UIKit run, then
// fills the buffer from the frame.
typedef CFTypeRef (^FLXSCreateBuffer)(CGSize, NSDictionary *);
static uintptr_t (*fl_xs_real)(NSDictionary *, FLXSCreateBuffer);
static CFTypeID (*fl_xs_surface_type)(void);
static int (*fl_xs_lock)(FLIOSurfaceRef, uint32_t, uint32_t *), (*fl_xs_unlock)(FLIOSurfaceRef, uint32_t, uint32_t *);
static void *(*fl_xs_base)(FLIOSurfaceRef);
static size_t (*fl_xs_bpr)(FLIOSurfaceRef), (*fl_xs_w)(FLIOSurfaceRef), (*fl_xs_h)(FLIOSurfaceRef);
static uint32_t (*fl_xs_format)(FLIOSurfaceRef);
static CFTypeID (*fl_xs_multi_type)(void);
static CFTypeRef (*fl_xs_multi_sdr)(CFTypeRef), (*fl_xs_multi_hdr)(CFTypeRef);
static BOOL fl_xs_fill(NSDictionary *options, CFTypeRef dst);
static BOOL fl_xs_fill_any(NSDictionary *options, CFTypeRef dst) {
    // UIKit's SDR/HDR pair (_UIRenderingMultiBuffer): each 8-bit surface of it; else a bare IOSurface
    if (dst && fl_xs_multi_type && CFGetTypeID(dst) == fl_xs_multi_type()) {
        CFTypeRef sdr = fl_xs_multi_sdr ? fl_xs_multi_sdr(dst) : NULL, hdr = fl_xs_multi_hdr ? fl_xs_multi_hdr(dst) : NULL;
        BOOL ok = sdr && fl_xs_fill(options, sdr);
        if (hdr) ok = fl_xs_fill(options, hdr) || ok;
        return ok;
    }
    return fl_xs_fill(options, dst);
}
// The part of the screen that is asked for, in points: the request's src-rect, the lit screen without one or for the whole display of a phone
// with two screens.
static CGRect fl_xs_source(NSDictionary *options) {
    CGRect src = {{0, 0}, {FL_SCREEN_PT_W, FL_SCREEN_PT_H}};
    id v = [options isKindOfClass:NSDictionary.class] ? options[@"src-rect"] : nil;
    if ([v isKindOfClass:NSValue.class] && !strcmp([v objCType], @encode(CGRect))) {
        CGRect r; [v getValue:&r size:sizeof r];
        if (r.size.width > 0 && r.size.height > 0 && isfinite(r.origin.x) && isfinite(r.origin.y)) {
            double w = r.size.width, h = r.size.height;
            if (fl_screens(0) && !r.origin.x && !r.origin.y &&
                fl_lit_picture(&w, &h, fl_framebuffer_w(), fl_framebuffer_h(), (int)src.size.width, (int)src.size.height)) return src;
            src = r;
        }
    }
    return src;
}
static uintptr_t fl_xs_render(NSDictionary *options, FLXSCreateBuffer create) {
    __block CFTypeRef made = NULL;
    FLXSCreateBuffer wrapped = create ? ^CFTypeRef(CGSize size, NSDictionary *bufferOptions) {
        if (fl_screens(0)) {   // UIKit asks for the size of the whole display
            double w = size.width, h = size.height; CGRect src = fl_xs_source(options);
            if (!src.origin.x && !src.origin.y && fl_lit_picture(&w, &h, fl_framebuffer_w(), fl_framebuffer_h(), (int)src.size.width, (int)src.size.height))
                size = (CGSize){w, h};
        }
        CFTypeRef b = create(size, bufferOptions); made = b; return b; } : nil;
    uintptr_t r = fl_xs_real ? fl_xs_real(options, wrapped) : 0;
    if (made) fl_xs_fill_any(options, made);   // UIKit's render left it untouched (see above); the result is UIKit's own
    return r;
}
// One render of the screen at the app's scale: BGRA, FL_SCREEN_PT_W*N x FL_SCREEN_PT_H*N, or nil. The request file is one
// name DisplayHost polls and host captures also write (they replace it, under their own lock): ours is published with
// link(), which never replaces a pending request, and published again after a host request has replaced it.
#define FL_XS_REQ "/frames/frostline-native-shot.req"
#define FL_XS_NATIVE_S 2.0
// The lane looks for a request every 100 ms; before the first presented frame it has no screen to render and takes none
// (MEASURED parityfix-B r3: XCTest's two pictures before the app's launch). Do not hold XCTest for those.
#define FL_XS_TAKE_S 0.5
// Has the lane presented a frame? Its present record (genuine_ca_output.m cvpres_get: display.present, made at the first
// present) starts u32 magic 'FLPR' (bytes; 'RPLF' as a little-endian u32), u32 version, u64 seq, u64 count. No record, or a count of 0: the lane would take no
// request, so XCTest's two pictures before the app's launch skip it and keep the 1x frame at once instead of each waiting out
// FL_XS_TAKE_S (MEASURED perf-blitz-01 12-14: 2 x 0.5 s of every UI test's launch). With FROSTLINE_PRESENT_RECORD=0 set in
// this process the record is never made, so the lane is asked as before.
static BOOL fl_xs_presented(void) {
    const char *off = getenv("FROSTLINE_PRESENT_RECORD");
    if (off && !strcmp(off, "0")) return YES;
    int fd = open("/frames/display.present", O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return NO;
    struct { uint32_t magic, version; uint64_t seq, count; } h;
    ssize_t k = pread(fd, &h, sizeof h, 0); close(fd);
    return k == (ssize_t)sizeof h && h.magic == 'RPLF' && h.count > 0;
}
static BOOL fl_xs_request_is(const char *want, BOOL *present) {
    char got[64] = {0};
    int fd = open(FL_XS_REQ, O_RDONLY);
    *present = fd >= 0;
    if (fd < 0) return NO;
    ssize_t k = read(fd, got, sizeof got - 1); close(fd);
    return k > 0 && !strcmp(got, want);
}
static NSData *fl_xs_native(unsigned *scale, const char **why) {
    static pthread_mutex_t one = PTHREAD_MUTEX_INITIALIZER;
    pthread_mutex_lock(&one);
    uint64_t seq = 0;
    while (!seq) { arc4random_buf(&seq, sizeof seq); seq &= (UINT64_C(1) << 53) - 1; }   // exact as a JSON number
    char req[48], tmp[96], js[96], px[96];
    int len = snprintf(req, sizeof req, "%llu 0\n", (unsigned long long)seq);   // 0 = the scale the app sees
    snprintf(tmp, sizeof tmp, FL_XS_REQ ".xct-%llu", (unsigned long long)seq);
    snprintf(js, sizeof js, "/frames/frostline-native-shot-%llu.json", (unsigned long long)seq);
    snprintf(px, sizeof px, "/frames/frostline-native-shot-%llu.bgra", (unsigned long long)seq);
    NSData *frame = nil; *why = "request not written";
    int fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL, 0644);
    BOOL written = fd >= 0 && write(fd, req, (size_t)len) == len;
    if (fd >= 0) close(fd);
    BOOL published = NO, replaced = NO;
    for (double t0 = fl_ax_now(); written; usleep(2000)) {
        BOOL present = NO, ours = fl_xs_request_is(req, &present);
        if (!published || (replaced && !present)) {
            if (!link(tmp, FL_XS_REQ)) { published = YES; replaced = NO; }
            else if (errno != EEXIST) { *why = "request not published"; break; }
        } else if (present && !ours) replaced = YES;
        NSData *answer = [NSData dataWithContentsOfFile:@(js) options:NSDataReadingUncached error:nil];
        if (answer) {
            id a = [NSJSONSerialization JSONObjectWithData:answer options:0 error:nil];
            NSDictionary *d = [a isKindOfClass:NSDictionary.class] ? a : nil;
            unsigned n = [d[@"scale"] unsignedIntValue];
            *why = "render refused";
            if ([d[@"ok"] boolValue] && n >= 1 && n <= 3) {
                NSData *b = [NSData dataWithContentsOfFile:@(px) options:NSDataReadingUncached error:nil];
                if (b.length == (size_t)FL_SCREEN_PT_W * n * FL_SCREEN_PT_H * n * 4) { frame = b; *scale = n; }
                else *why = "wrong size";
            }
            break;
        }
        double waited = fl_ax_now() - t0;
        if (waited > FL_XS_NATIVE_S) { *why = "no answer"; break; }
        if (waited > FL_XS_TAKE_S && published && fl_xs_request_is(req, &present)) { *why = "request not taken"; break; }
    }
    BOOL present = NO;
    if (fl_xs_request_is(req, &present)) unlink(FL_XS_REQ);   // still ours: nobody answered it
    unlink(tmp); unlink(js); unlink(px);
    pthread_mutex_unlock(&one);
    return frame;
}
static BOOL fl_xs_fill(NSDictionary *options, CFTypeRef dst) {
    static unsigned logged;
    if (!dst || !fl_xs_surface_type || CFGetTypeID(dst) != fl_xs_surface_type()) {
        if (logged++ < 8) { CFStringRef d = dst ? CFCopyDescription(dst) : NULL;
            fprintf(stderr, "frostline-xct-screenshot skip destination=%.160s\n", d ? [(__bridge NSString *)d UTF8String] : "null"); if (d) CFRelease(d); }
        return NO;
    }
    uint32_t fmt = fl_xs_format(dst);
    if (fmt != 'BGRA' && fmt != 'RGBA') {
        if (logged++ < 8) fprintf(stderr, "frostline-xct-screenshot skip format=%c%c%c%c\n", (char)(fmt >> 24), (char)(fmt >> 16), (char)(fmt >> 8), (char)fmt);
        return NO;
    }
    const size_t SW = FL_SCREEN_PT_W, SH = FL_SCREEN_PT_H, FB = SW * SH * 4;
    double t0 = fl_ax_now();
    CGRect src = fl_xs_source(options);
    size_t W = fl_xs_w(dst), H = fl_xs_h(dst), bpr = fl_xs_bpr(dst);
    if (!W || !H) return NO;
    unsigned n = 1; const char *why = "";
    NSData *fb = nil;
    if (fl_screen_app_scale() > 1 && (W > src.size.width * 1.01 || H > src.size.height * 1.01)) {
        why = "no presented frame yet";
        if (fl_xs_presented()) fb = fl_xs_native(&n, &why);
        if (!fb) { n = 1; static unsigned missed;
            if (missed++ < 8) fprintf(stderr, "frostline-xct-screenshot native unavailable: %s (using the 1x frame)\n", why); }
    }
    int in_bgra = fb != nil;
    if (!fb) {
        fb = [NSData dataWithContentsOfFile:@"/frames/display.rgba" options:NSDataReadingUncached error:nil];
        if (fb.length != FB) {
            if (logged++ < 8) fprintf(stderr, "frostline-xct-screenshot no-frame bytes=%lu\n", (unsigned long)fb.length);
            return NO;
        }
    }
    if (fl_xs_lock(dst, 0, NULL)) return NO;
    uint8_t *out = fl_xs_base(dst); const uint8_t *in = fb.bytes;
    int swap = (fmt == 'BGRA') != in_bgra;
    for (size_t y = 0; y < H && out; y++) {
        long sy = (long)floor((src.origin.y + (y + 0.5) * src.size.height / H) * n);
        uint8_t *row = out + y * bpr;
        for (size_t x = 0; x < W; x++) {
            long sx = (long)floor((src.origin.x + (x + 0.5) * src.size.width / W) * n);
            uint8_t *d = row + x * 4;
            if (sx < 0 || sy < 0 || sx >= (long)(SW * n) || sy >= (long)(SH * n)) { d[0] = d[1] = d[2] = 0; d[3] = 255; continue; }
            const uint8_t *p = in + ((size_t)sy * SW * n + (size_t)sx) * 4;
            if (swap) { d[0] = p[2]; d[1] = p[1]; d[2] = p[0]; d[3] = p[3]; } else memcpy(d, p, 4);
        }
    }
    fl_xs_unlock(dst, 0, NULL);
    if (logged++ < 32) fprintf(stderr, "frostline-xct-screenshot src=%.0f,%.0f,%.0fx%.0f dst=%zux%zu scale=%u ms=%.1f\n",
                               src.origin.x, src.origin.y, src.size.width, src.size.height, W, H, n, (fl_ax_now() - t0) * 1000);
    return YES;
}
static void fl_xs_image_added(const struct mach_header *mh, intptr_t slide) {
    Dl_info di;
    if (mh->magic != MH_MAGIC_64 || !dladdr(mh, &di) || !di.dli_fname) return;
    const char *base = strrchr(di.dli_fname, '/');
    if (!base || strcmp(base + 1, "testmanagerd")) return;
    fl_sd_rebind((const struct mach_header_64 *)mh, slide, "_UIRenderDisplay", (void *)fl_xs_render, (void **)&fl_xs_real);
}
__attribute__((constructor)) static void fl_xct_screenshot_init(void) {
    const char *pn = getprogname();
    if (!pn || strcmp(pn, "testmanagerd")) return;
    const char *off = getenv("FROSTLINE_XCT_SCREENSHOT_FRAME") ?: getenv("FROSTLINE_CHILD_ENV_FROSTLINE_XCT_SCREENSHOT_FRAME");
    if (off && !strcmp(off, "0")) { fprintf(stderr, "frostline-xct-screenshot off\n"); return; }
    void *ios = RTLD_DEFAULT;   // the IOSurface image UIKit and testmanagerd already use (a path dlopen could map a second copy)
    *(void **)&fl_xs_surface_type = ios ? dlsym(ios, "IOSurfaceGetTypeID") : NULL;
    *(void **)&fl_xs_lock = ios ? dlsym(ios, "IOSurfaceLock") : NULL; *(void **)&fl_xs_unlock = ios ? dlsym(ios, "IOSurfaceUnlock") : NULL;
    *(void **)&fl_xs_base = ios ? dlsym(ios, "IOSurfaceGetBaseAddress") : NULL; *(void **)&fl_xs_bpr = ios ? dlsym(ios, "IOSurfaceGetBytesPerRow") : NULL;
    *(void **)&fl_xs_w = ios ? dlsym(ios, "IOSurfaceGetWidth") : NULL; *(void **)&fl_xs_h = ios ? dlsym(ios, "IOSurfaceGetHeight") : NULL;
    *(void **)&fl_xs_format = ios ? dlsym(ios, "IOSurfaceGetPixelFormat") : NULL;
    *(void **)&fl_xs_multi_type = dlsym(RTLD_DEFAULT, "_UIRenderingMultiBufferRefGetTypeID");
    *(void **)&fl_xs_multi_sdr = dlsym(RTLD_DEFAULT, "_UIRenderingMultiBufferGetSDRBuffer");
    *(void **)&fl_xs_multi_hdr = dlsym(RTLD_DEFAULT, "_UIRenderingMultiBufferGetHDRBuffer");
    if (!fl_xs_surface_type || !fl_xs_lock || !fl_xs_unlock || !fl_xs_base || !fl_xs_bpr || !fl_xs_w || !fl_xs_h || !fl_xs_format) {
        fprintf(stderr, "frostline-xct-screenshot unavailable (IOSurface)\n"); return; }
    _dyld_register_func_for_add_image(fl_xs_image_added);   // the main executable is reported first
}
