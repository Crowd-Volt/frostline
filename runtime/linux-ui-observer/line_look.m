/* What the app's variables hold when it comes by a line of its source, for `frostline device at App.swift:42`.
 *
 * The app looks at itself: a breakpoint instruction is put at the line, and the signal it causes comes to us on the very thread that came by. There we read
 * the variables, have Swift's own `dump` write them out, take the instruction away and let the thread go on. Nobody traces the app, so nothing here needs a right
 * that the app has not, and it stands still for no longer than the reading takes. Where the line and its variables are, the host knows from the build's
 * debug information; it says so as "this far into this function" and as the bytes of a DWARF expression.
 *
 * What can go wrong, and what is done about it. A variable that holds nonsense: a fault while we read jumps back to us and the value is told as unreadable.
 * The host goes away: what is set is taken out by itself when its time is over. A crash reporter in the app listens for breakpoints: it does not
 * hear of any while ours are set. A breakpoint that is not ours goes where it would have gone. */
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <libkern/OSCacheControl.h>
#include <mach-o/dyld.h>
#include <mach-o/nlist.h>
#include <mach-o/stab.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <os/lock.h>
#include <pthread.h>
#include <setjmp.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/ucontext.h>

NSString *fl_plain_name(const char *symbol);      // cpu_profile.m

enum { SITES = 16, HITS = 20, FRAMES = 24, OBJECTS = 4000, VALUE = 4000, BRK = 0xd4200000 };
typedef struct {
    uint32_t *at, word;      // where, and what stood there
    BOOL in;
    uint32_t *then[2], thenWord[2];      // where the thread comes next: there the breakpoint is put back for the next time
} Site;
static Site site[SITES];
static int sites, taken, wanted;
static BOOL armed;
static uint64_t turn;      // which setting this is, for the clock that ends it
static NSArray *places;
static NSMutableArray *hits;
static NSMutableString *asked;      // the host's JSON, in the parts that one command can hold
static os_unfair_lock lock = OS_UNFAIR_LOCK_INIT;      // over all of the above but PLACES and ASKED, which change only while nothing is set
static struct sigaction beforeTrap, beforeSegv, beforeBus;
static _Thread_local sigjmp_buf back;
static _Thread_local int reading, inside;

static BOOL put(uint32_t *at, uint32_t word) {
    size_t page = (size_t)getpagesize();
    void *from = (void *)((uintptr_t)at & ~(page - 1));
    if (mprotect(from, page, PROT_READ | PROT_WRITE | PROT_EXEC)) return NO;
    __atomic_store_n(at, word, __ATOMIC_RELEASE);
    sys_icache_invalidate(at, 4);
    mprotect(from, page, PROT_READ | PROT_EXEC);
    return YES;
}

/* The app's own images and their symbols */
typedef struct {
    const struct mach_header_64 *head;
    const struct nlist_64 *list;
    const char *names;
    uint32_t count, size;
    intptr_t slide;
} Image;
static BOOL imageAt(uint32_t n, Image *out) {
    const char *path = _dyld_get_image_name(n), *home = NSBundle.mainBundle.bundlePath.UTF8String;
    const struct mach_header_64 *mh = (const void *)_dyld_get_image_header(n);
    if (!path || !home || strncmp(path, home, strlen(home)) || !mh || mh->magic != MH_MAGIC_64) return NO;
    const struct load_command *lc = (const void *)(mh + 1);
    const struct symtab_command *table = NULL;
    uint64_t base = 0;
    *out = (Image){.head = mh, .slide = _dyld_get_image_vmaddr_slide(n)};
    for (uint32_t i = 0; i < mh->ncmds; i++, lc = (const void *)((const char *)lc + lc->cmdsize)) {
        const struct segment_command_64 *seg = (const void *)lc;
        if (lc->cmd == LC_SYMTAB) table = (const void *)lc;
        if (lc->cmd == LC_SEGMENT_64 && !strcmp(seg->segname, SEG_LINKEDIT)) base = seg->vmaddr + (uint64_t)out->slide - seg->fileoff;
    }
    if (!table || !base) return NO;
    out->list = (const void *)(base + table->symoff);
    out->names = (const void *)(base + table->stroff);
    out->count = table->nsyms;
    out->size = table->strsize;
    return YES;
}
static const char *nameIn(const Image *g, uint32_t i) { return g->list[i].n_un.n_strx < g->size ? g->names + g->list[i].n_un.n_strx : ""; }

// [[image, object file, source file], ...]: what the program was made from, as the linker wrote it down. With FILE only what was made of it, if that is named
static NSArray *objects(NSString *file) {
    NSMutableArray *all = [NSMutableArray new], *these = [NSMutableArray new];
    for (uint32_t n = 0; n < _dyld_image_count(); n++) {
        Image g;
        if (!imageAt(n, &g)) continue;
        NSString *source = @"", *image = @(_dyld_get_image_name(n)).lastPathComponent;
        for (uint32_t i = 0; i < g.count && all.count < OBJECTS; i++) {
            if (g.list[i].n_type == N_SO && *nameIn(&g, i)) source = @(nameIn(&g, i)).lastPathComponent ?: @"";
            if (g.list[i].n_type != N_OSO) continue;
            NSArray *one = @[image, @(nameIn(&g, i)) ?: @"", source];
            [all addObject:one];
            if ([source isEqual:file]) [these addObject:one];
        }
    }
    return these.count ? these : all;
}

static uint64_t functionNamed(NSString *image, const char *name) {
    for (uint32_t n = 0; n < _dyld_image_count(); n++) {
        Image g;
        if (!imageAt(n, &g) || ![@(_dyld_get_image_name(n)).lastPathComponent isEqual:image]) continue;
        for (uint32_t i = 0; i < g.count; i++)
            if (!(g.list[i].n_type & N_STAB) && (g.list[i].n_type & N_TYPE) == N_SECT && !strcmp(nameIn(&g, i), name)) return g.list[i].n_value + (uint64_t)g.slide;
    }
    return 0;
}

/* Where a variable is: its DWARF expression over the thread's registers. ADDRESS, or the VALUE itself */
typedef struct { uint64_t address, value; BOOL held, good; } Spot;
static uint64_t numberAt(const uint8_t **p, const uint8_t *end, BOOL sign) {
    uint64_t v = 0;
    int shift = 0;
    uint8_t b = 0;
    while (*p < end && shift < 64) {
        b = *(*p)++;
        v |= (uint64_t)(b & 127) << shift;
        shift += 7;
        if (!(b & 128)) break;
    }
    if (sign && shift < 64 && b & 64) v |= ~0ull << shift;
    return v;
}
static uint64_t registerOf(const _STRUCT_ARM_THREAD_STATE64 *s, uint64_t n) { return n < 29 ? s->__x[n] : n == 29 ? s->__fp : n == 30 ? s->__lr : s->__sp; }
static Spot spotOf(NSData *code, int frame, const _STRUCT_ARM_THREAD_STATE64 *s) {
    const uint8_t *p = code.bytes, *end = p + code.length;
    uint64_t v[16];
    int n = 0;
    Spot none = {0}, out = {.good = YES};
    while (p < end) {
        uint8_t op = *p++;
        if (n > 14) return none;
        if (op == 0x91) v[n++] = registerOf(s, (uint64_t)frame) + numberAt(&p, end, YES);      // from the frame
        else if (op >= 0x70 && op < 0x90) v[n++] = registerOf(s, op - 0x70) + numberAt(&p, end, YES);
        else if (op >= 0x50 && op < 0x70) { out.held = YES; out.value = registerOf(s, op - 0x50); return p == end ? out : none; }
        else if (op >= 0x30 && op < 0x50) v[n++] = op - 0x30;
        else if (op == 0x10) v[n++] = numberAt(&p, end, NO);
        else if (op == 0x11) v[n++] = numberAt(&p, end, YES);
        else if (op == 0x06 && n) v[n - 1] = *(uint64_t *)v[n - 1];
        else if (op == 0x23 && n) v[n - 1] += numberAt(&p, end, NO);
        else if (op == 0x22 && n > 1) { v[n - 2] += v[n - 1]; n--; }
        else if (op == 0x1c && n > 1) { v[n - 2] -= v[n - 1]; n--; }
        else if (op == 0x96) continue;
        else if (op == 0x9f && n) { out.held = YES; out.value = v[n - 1]; return out; }
        else if (op == 0xa3 || op == 0xf3) {      // x22 as it was at the entry: where an async function keeps its variables
            uint64_t size = numberAt(&p, end, NO);
            if (size != 1 || p >= end || *p++ != 0x50 + 22) return none;
            if (frame == 29) {      // it has a frame and wrote that place below it; a part that goes on after an await has taken the step back to it already
                v[n++] = *(uint64_t *)(s->__fp - 8);
                if (p < end && *p == 0x06) p++;
            } else v[n++] = s->__x[22];      // a part without a frame calls nobody: the register is as it was
        } else return none;
    }
    if (!n) return none;
    out.address = v[n - 1];
    return out;
}

/* A Swift value in words, by the library's own dump */
typedef struct { uint64_t count, object; } SwiftString;
#define SWIFT __attribute__((swiftcall))
static const void *(*SWIFT typeNamed)(const char *name, size_t size, const void *context, const void *const *arguments);
static SWIFT void (*dumpOf)(__attribute__((swift_indirect_result)) void *copy, const void *value, SwiftString *to, uint64_t name, uint64_t name2, long indent, long depth, long items,
                            const void *type, const void *stream, const void *witness);
static SWIFT id (*bridged)(uint64_t count, uint64_t object);
static void (*letGo)(uint64_t object);
static const void *stringType, *stringStream;
static void findSwift(void) {
    typeNamed = dlsym(RTLD_DEFAULT, "swift_getTypeByMangledNameInContext");
    dumpOf = dlsym(RTLD_DEFAULT, "$ss4dump_2to4name6indent8maxDepth0E5Itemsxx_q_zSSSgS3its16TextOutputStreamR_r0_lF");
    bridged = dlsym(RTLD_DEFAULT, "$sSS10FoundationE19_bridgeToObjectiveCSo8NSStringCyF");
    letGo = dlsym(RTLD_DEFAULT, "swift_bridgeObjectRelease");
    stringType = dlsym(RTLD_DEFAULT, "$sSSN");
    stringStream = dlsym(RTLD_DEFAULT, "$sSSs16TextOutputStreamsWP");
}
static NSString *dumped(const void *value, const void *type) {
    const uint64_t *witness = ((const uint64_t *const *)type)[-1];      // 8: the size, 10: flags, 1: how one is destroyed
    size_t size = witness[8];
    if ((uint32_t)witness[10] & 0x00800000) return nil;      // one that cannot be copied
    void *copy = size > 1 << 20 ? NULL : aligned_alloc(256, (size + 511) & ~255ul);
    if (!copy) return nil;
    SwiftString to = {0, 0xE000000000000000};
    dumpOf(copy, value, &to, 0, 0, 0, 7, 80, type, stringType, stringStream);
    ((SWIFT void (*)(void *, const void *))witness[1])(copy, type);
    free(copy);
    NSString *s = [bridged(to.count, to.object) copy];
    letGo(to.object);
    return s;
}

static NSString *plainNumber(const void *p, NSString *type) {      // of C: "c", the encoding, the size
    int size = type.length > 2 ? [type substringFromIndex:2].intValue : 0;
    switch ([type characterAtIndex:1]) {
    case 'b': return *(uint8_t *)p ? @"true" : @"false";
    case 'f': return size == 4 ? [NSString stringWithFormat:@"%g", *(float *)p] : size == 8 ? [NSString stringWithFormat:@"%g", *(double *)p] : nil;
    case 'i': return [NSString stringWithFormat:@"%lld", size == 1 ? *(int8_t *)p : size == 2 ? *(int16_t *)p : size == 4 ? *(int32_t *)p : *(long long *)p];
    case 'u': return [NSString stringWithFormat:@"%llu", size == 1 ? *(uint8_t *)p : size == 2 ? *(uint16_t *)p : size == 4 ? *(uint32_t *)p : *(unsigned long long *)p];
    case 'o': { id o = (__bridge id)*(void **)p; return [o description] ?: @"nil"; }
    case 'p': return [NSString stringWithFormat:@"0x%llx", *(unsigned long long *)p];
    }
    return nil;
}

static NSData *bytesOf(NSString *hex) {
    NSMutableData *d = [NSMutableData new];
    for (NSUInteger i = 0; i + 1 < hex.length; i += 2) {
        uint8_t b = (uint8_t)strtoul([hex substringWithRange:NSMakeRange(i, 2)].UTF8String, NULL, 16);
        [d appendBytes:&b length:1];
    }
    return d;
}

/* A type by its mangled name. Swift itself does not find a private one: its name for the part of the file that holds it is left out of the app. The app's own
 * function that hands the type out is in its symbol table, under the same name; a generic type has none under the name of one of its kinds. */
static const void *typeCalled(NSString *image, NSString *type) {
    if (!type.length || [type hasPrefix:@"c"] || !typeNamed) return NULL;
    const void *t = typeNamed(type.UTF8String, strlen(type.UTF8String), NULL, NULL);
    if (t) return t;
    uint64_t f = functionNamed(image, [NSString stringWithFormat:@"_$s%@Ma", type].UTF8String);
    return f ? ((SWIFT const void *(*)(uint64_t))f)(0) : NULL;
}

static NSString *read_(NSDictionary *v, int frame, const _STRUCT_ARM_THREAD_STATE64 *s, const void *const *arguments, int many) {
    Spot at = spotOf(v[@"e"], frame, s);
    if (!at.good || (!at.held && !at.address)) return nil;
    const void *value = at.held ? &at.value : (const void *)at.address;
    NSString *type = v[@"t"];
    if ([type hasPrefix:@"c"] && type.length > 1) return plainNumber(value, type);
    if (!typeNamed || !dumpOf || !bridged || !letGo || !stringType || !stringStream) return nil;
    const void *t = [type isEqual:@"x"] && many > 0 ? arguments[0] : [type isEqual:@"q_"] && many > 1 ? arguments[1] : [v[@"m"] pointerValue];
    if (!t || (at.held && ((const uint64_t *const *)t)[-1][8] > 8)) return nil;
    return dumped(value, t);
}

// On the app's thread, in its signal handler. It came from the app's own line, so it holds no lock of the allocator or of Swift.
static void look(int place, const _STRUCT_ARM_THREAD_STATE64 *s) {
    @autoreleasepool {
        NSDictionary *p = places[(NSUInteger)place];
        int frame = [p[@"frame"] intValue];
        const void *arguments[2] = {0};
        int many = 0;
        for (NSData *g in p[@"generics"]) {
            if (many == 2) break;
            reading = 1;
            if (!sigsetjmp(back, 1)) {
                Spot at = spotOf(g, frame, s);
                arguments[many] = at.good ? at.held ? (const void *)at.value : *(const void **)at.address : NULL;
            }
            reading = 0;
            if (!arguments[many++]) { many--; break; }
        }
        NSMutableArray *vars = [NSMutableArray new];
        NSUInteger room = 30000;
        for (NSDictionary *v in p[@"vars"]) {
            NSString *volatile words = nil;
            reading = 1;
            if (!sigsetjmp(back, 1)) {
                @try { words = read_(v, frame, s, arguments, many); } @catch (id e) { words = nil; }
            }
            reading = 0;
            NSString *whole = words;
            BOOL cut = whole.length > MIN(VALUE, room);
            if (cut) whole = [whole substringToIndex:[whole rangeOfComposedCharacterSequenceAtIndex:MIN(VALUE, room)].location];
            room -= MIN(room, whole.length);
            NSMutableDictionary *one = [@{@"name": v[@"n"]} mutableCopy];
            if (whole) one[@"value"] = whole;
            if (cut) one[@"cut"] = @YES;
            [vars addObject:one];
        }
        NSMutableArray *callers = [NSMutableArray new];
        const char *home = NSBundle.mainBundle.bundlePath.UTF8String;
        uint64_t pc = s->__pc, fp = s->__fp, top = (uint64_t)pthread_get_stackaddr_np(pthread_self()), low = top - pthread_get_stacksize_np(pthread_self());
        for (int i = 0; i < FRAMES && pc; i++) {
            Dl_info d = {0};
            uint64_t in = i ? pc - 1 : pc;
            BOOL known = dladdr((void *)in, &d) && d.dli_fname;
            [callers addObject:@[known && d.dli_sname ? fl_plain_name(d.dli_sname) : @"?", known && home && !strncmp(d.dli_fname, home, strlen(home)) ? @YES : @NO, known && d.dli_sname ? @(d.dli_sname) : @"",
                                 @(known && d.dli_saddr ? in - (uint64_t)d.dli_saddr : 0), known ? @(d.dli_fname).lastPathComponent : @"?"]];
            if (fp & 7 || fp < low || fp + 16 > top) break;
            uint64_t up = *(uint64_t *)fp & ~(1ull << 60);
            pc = *(uint64_t *)(fp + 8);
            if (up <= fp) break;
            fp = up;
        }
        char thread[64] = "";
        pthread_getname_np(pthread_self(), thread, sizeof thread);
        NSDictionary *hit = @{@"place": @(place), @"main": pthread_main_np() ? @YES : @NO, @"thread": @(thread) ?: @"", @"vars": vars, @"callers": callers};
        os_unfair_lock_lock(&lock);
        [hits addObject:hit];
        os_unfair_lock_unlock(&lock);
    }
}

static int next(uint32_t w, uint64_t pc, const _STRUCT_ARM_THREAD_STATE64 *s, uint64_t out[2]) {      // where this instruction can lead, a call by way of its return
    int64_t far = 0;
    out[0] = pc + 4;
    if ((w & 0xfc000000) == 0x14000000) { out[0] = pc + (uint64_t)((int64_t)(int32_t)(w << 6) >> 4); return 1; }      // b
    if ((w & 0xff000010) == 0x54000000 || (w & 0x7e000000) == 0x34000000) far = (int64_t)(int32_t)(w << 8) >> 11 & ~3ll;      // b.cond, cbz
    else if ((w & 0x7e000000) == 0x36000000) far = (int64_t)(int32_t)(w << 13) >> 16 & ~3ll;      // tbz
    else if ((w & 0xfffffc1f) == 0xd61f0000 || (w & 0xfffffc1f) == 0xd65f0000) out[0] = registerOf(s, w >> 5 & 31);      // br, ret
    if (!far) return 1;
    out[1] = pc + (uint64_t)far;
    return 2;
}

static void onward(int s, struct sigaction *to, siginfo_t *info, void *context) {      // not ours
    if (to->sa_flags & SA_SIGINFO && to->sa_sigaction) to->sa_sigaction(s, info, context);
    else if (to->sa_handler != SIG_DFL && to->sa_handler != SIG_IGN) to->sa_handler(s);
    else signal(s, SIG_DFL);      // it comes again at the same place, and ends the app as it would have
}

static void onTrap(int s, siginfo_t *info, void *context) {
    const _STRUCT_ARM_THREAD_STATE64 *state = &((ucontext_t *)context)->uc_mcontext->__ss;
    uint32_t *pc = (uint32_t *)state->__pc;
    os_unfair_lock_lock(&lock);
    for (int i = 0; i < sites; i++) {
        Site *t = &site[i];
        for (int k = 0; k < 2; k++) {
            if (t->then[k] != pc) continue;
            for (int j = 0; j < 2; j++) if (t->then[j]) { put(t->then[j], t->thenWord[j]); t->then[j] = NULL; }
            if (armed && taken < wanted) t->in = put(t->at, BRK);
            os_unfair_lock_unlock(&lock);
            return;
        }
        if (t->at != pc || !t->in) continue;
        BOOL take = armed && !inside && taken < wanted;
        taken += take;
        put(t->at, t->word);
        t->in = NO;
        if (armed && taken < wanted) {
            uint64_t to[2] = {0};
            int many = next(t->word, state->__pc, state, to);
            for (int k = 0; k < many; k++) {
                uint32_t *at = (uint32_t *)to[k];
                if (*at == BRK || at == t->at) continue;
                t->thenWord[k] = *at;
                if (put(at, BRK)) t->then[k] = at;
            }
        }
        os_unfair_lock_unlock(&lock);
        if (take) {
            inside++;
            look(i, state);
            inside--;
        }
        return;
    }
    os_unfair_lock_unlock(&lock);
    if (*pc != BRK && (*pc & 0xffe0001f) != BRK) return;      // another thread has just taken it out: go on
    if (reading) siglongjmp(back, 1);      // Swift gave up on a value
    onward(s, &beforeTrap, info, context);
}
static void onFault(int s, siginfo_t *info, void *context) {
    if (reading) siglongjmp(back, 1);
    onward(s, s == SIGBUS ? &beforeBus : &beforeSegv, info, context);
}

static exception_mask_t masks[EXC_TYPES_COUNT];
static mach_port_t ports[EXC_TYPES_COUNT];
static exception_behavior_t behaviours[EXC_TYPES_COUNT];
static thread_state_flavor_t flavours[EXC_TYPES_COUNT];
static mach_msg_type_number_t listeners;
enum { OURS = EXC_MASK_BREAKPOINT | EXC_MASK_BAD_ACCESS };

static void listen_(void) {
    listeners = EXC_TYPES_COUNT;
    if (task_swap_exception_ports(mach_task_self(), OURS, MACH_PORT_NULL, EXCEPTION_DEFAULT, THREAD_STATE_NONE, masks, &listeners, ports, behaviours, flavours)) listeners = 0;
    struct sigaction a = {.sa_flags = SA_SIGINFO | SA_NODEFER};
    a.sa_sigaction = onTrap;
    sigaction(SIGTRAP, &a, &beforeTrap);
    a.sa_sigaction = onFault;
    sigaction(SIGSEGV, &a, &beforeSegv);
    sigaction(SIGBUS, &a, &beforeBus);
}
static void takeOut(void) {      // with the lock
    if (!armed) return;
    armed = NO;
    for (int i = 0; i < sites; i++) {
        for (int k = 0; k < 2; k++) if (site[i].then[k]) { put(site[i].then[k], site[i].thenWord[k]); site[i].then[k] = NULL; }
        if (site[i].in) put(site[i].at, site[i].word);
        site[i].in = NO;
    }
    for (mach_msg_type_number_t i = 0; i < listeners; i++) task_set_exception_ports(mach_task_self(), masks[i], ports[i], behaviours[i], flavours[i]);
    sigaction(SIGSEGV, &beforeSegv, NULL);
    sigaction(SIGBUS, &beforeBus, NULL);
}      // the handler for breakpoints stays: a thread may be on its way to it

static NSString *arm(double ms) {
    NSDictionary *o = [NSJSONSerialization JSONObjectWithData:[asked dataUsingEncoding:NSUTF8StringEncoding] ?: NSData.data options:NSJSONReadingMutableContainers error:NULL];
    asked = nil;
    NSArray *all = [o isKindOfClass:NSDictionary.class] && [o[@"places"] isKindOfClass:NSArray.class] ? o[@"places"] : @[];
    if (!all.count || all.count > SITES) return @"bad-places";
    uint64_t at[SITES];
    int n = 0;
    findSwift();
    for (NSMutableDictionary *p in all) {
        uint64_t f = functionNamed(p[@"image"], [p[@"symbol"] UTF8String]);
        if (!f) return @"no-function";
        at[n++] = f + [p[@"offset"] unsignedLongLongValue];
        for (NSMutableDictionary *v in p[@"vars"]) {
            v[@"e"] = bytesOf(v[@"e"]);
            const void *t = typeCalled(p[@"image"], v[@"t"]);
            if (t) v[@"m"] = [NSValue valueWithPointer:t];
        }
        NSMutableArray *g = [NSMutableArray new];
        for (NSString *hex in p[@"generics"]) [g addObject:bytesOf(hex)];
        p[@"generics"] = g;
    }
    os_unfair_lock_lock(&lock);
    static BOOL first = YES;
    if (armed) { os_unfair_lock_unlock(&lock); return @"busy"; }
    places = all;
    hits = [NSMutableArray new];
    taken = 0;
    wanted = MIN(MAX([o[@"times"] intValue], 1), HITS);
    struct sigaction now;
    if (first || (!sigaction(SIGTRAP, NULL, &now) && now.sa_sigaction != onTrap)) listen_();
    else { struct sigaction was = beforeTrap; listen_(); beforeTrap = was; }
    first = NO;
    armed = YES;
    sites = n;
    BOOL good = YES;
    for (int i = 0; i < n; i++) {
        site[i] = (Site){.at = (uint32_t *)at[i], .word = *(uint32_t *)at[i]};
        good = (site[i].in = put(site[i].at, BRK)) && good;
    }
    if (!good) takeOut();
    uint64_t mine = ++turn;
    os_unfair_lock_unlock(&lock);
    if (!good) return @"no-place";
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(MIN(MAX(ms, 100), 300000) * NSEC_PER_MSEC)), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        os_unfair_lock_lock(&lock);
        if (turn == mine) takeOut();
        os_unfair_lock_unlock(&lock);
    });
    return @"ok";
}

/* The host's commands, off the main thread.
 *   line-objects FILE    what the program was made from
 *   line-part TEXT       a part of the JSON for line-arm
 *   line-arm MS          {"places": [{"image", "symbol", "offset", "frame", "generics": [hex], "vars": [{"n", "e": hex, "t"}]}], "times"}: set, for MS at most
 *   line-take MS         waits until they were hit as often as asked, MS at most, takes them out and answers */
void fl_line_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    result[@"status"] = @"ok";
    if ([verb isEqual:@"line-objects"]) result[@"objects"] = objects(argument);
    else if ([verb isEqual:@"line-part"]) {
        if (!asked || [argument hasPrefix:@"{\"places\""]) asked = [NSMutableString new];
        if (asked.length + argument.length < 1 << 20) [asked appendString:argument];
    } else if ([verb isEqual:@"line-arm"]) result[@"status"] = arm(argument.doubleValue);
    else if ([verb isEqual:@"line-take"]) {
        mach_timebase_info_data_t tb;
        mach_timebase_info(&tb);
        uint64_t end = mach_absolute_time() + (uint64_t)(MIN(MAX(argument.doubleValue, 0), 300000) * 1e6 * tb.denom / tb.numer);
        for (BOOL over = NO; !over;) {
            os_unfair_lock_lock(&lock);
            over = (int)hits.count >= wanted || !armed || mach_absolute_time() > end;
            if (over) {
                takeOut();
                result[@"hits"] = [hits copy] ?: @[];
            }
            os_unfair_lock_unlock(&lock);
            if (!over) usleep(5000);
        }
    } else result[@"status"] = @"unknown-command";
}
