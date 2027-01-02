/* What the app's variables hold when it comes by a line of its source, for `frostline device at App.swift:42`.
 *
 * The app looks at itself. The instruction at the line becomes a branch to a few instructions of ours, which keep every register, have the variables read,
 * do what the replaced instruction did, and go on behind it. That happens on the very thread that came by, as an ordinary call: no signal, no debugger, no
 * right that the app has not, and every thread that comes by is seen once. Where the line and its variables are, the host knows from the build's debug
 * information; it says so as "this far into this function" and as the bytes of a DWARF expression.
 *
 * Nothing the app's author wrote runs while we look (swift_value.m), and no address is trusted: a variable before its first value holds anything.
 * The host goes away: what is set is taken out by itself when its time is over. The app is another build than the files the host read: the function's
 * instructions are compared first, and nothing is set when they differ. What we put beside the program stays there, for a thread may still be in it. */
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
#include <stddef.h>
#include <sys/mman.h>

NSString *fl_plain_name(const char *symbol);      // cpu_profile.m
void fl_value_prepare(void);      // swift_value.m
NSString *fl_value_told(const void *at, const void *type);
NSString *fl_object_told(const void *at);
uint64_t fl_value_size(const void *type);

enum { SITES = 16, HITS = 20, FRAMES = 24, OBJECTS = 4000, VALUE = 4000, STUBS = 512, STUB = 128, NEAR = 120 << 20, CALLERS = 4 };
typedef struct {      // one place that was looked at once. It is kept as long as the app lives
    uint32_t *at, word, branch;      // where, what stands there, and what we put there
    uint32_t *code;      // ours, STUB bytes
    int place;      // of PLACES, while it is IN
    BOOL in;
} Stub;
static Stub stub[STUBS];
static int stubs;
static uint8_t *page;      // for the next ones, near the program
static size_t pageUsed;
static int taken, wanted;
static BOOL armed;
static NSString *whose;      // the caller who set it
static uint64_t turn;      // which setting this is, for the clock that ends it
static NSArray *places;
static NSMutableArray *hits;
static NSMutableDictionary *asked;      // by caller: the host's JSON, in the parts that one command can hold
static int reading;      // threads that read now
static os_unfair_lock lock = OS_UNFAIR_LOCK_INIT;      // over all of the above
static _Thread_local int inside;

static BOOL get(uint64_t from, void *to, size_t n) {
    vm_size_t got = 0;
    return from > 4096 && !vm_read_overwrite(mach_task_self(), from, n, (vm_address_t)to, &got) && got == n;
}
static BOOL put(uint32_t *at, uint32_t word) {
    size_t whole = (size_t)getpagesize();
    void *from = (void *)((uintptr_t)at & ~(whole - 1));
    if (mprotect(from, whole, PROT_READ | PROT_WRITE | PROT_EXEC)) return NO;
    __atomic_store_n(at, word, __ATOMIC_RELEASE);
    sys_icache_invalidate(at, 4);
    mprotect(from, whole, PROT_READ | PROT_EXEC);
    return YES;
}

/* The app's own images and their symbols */
typedef struct {
    const struct mach_header_64 *head;
    const struct nlist_64 *list;
    const char *names;
    uint32_t count, size;
    intptr_t slide;
    uint64_t code, codeEnd;      // its instructions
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
        const struct section_64 *part = (const void *)(seg + 1);
        for (uint32_t k = 0; lc->cmd == LC_SEGMENT_64 && k < seg->nsects; k++)
            if (!strcmp(part[k].sectname, SECT_TEXT) && !strcmp(part[k].segname, SEG_TEXT)) out->code = part[k].addr + (uint64_t)out->slide, out->codeEnd = out->code + part[k].size;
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

static NSData *bytesOf(NSString *hex) {
    NSMutableData *d = [NSMutableData new];
    for (NSUInteger i = 0; i + 1 < hex.length; i += 2) {
        uint8_t b = (uint8_t)strtoul([hex substringWithRange:NSMakeRange(i, 2)].UTF8String, NULL, 16);
        [d appendBytes:&b length:1];
    }
    return d;
}

/* Is the function that runs the one of the host's object file? SKIP has a bit for each word that the linker writes anew, SUM is of the others */
static BOOL sameCode(const uint32_t *f, uint64_t most, NSDictionary *code) {
    if (![code isKindOfClass:NSDictionary.class]) return NO;
    uint64_t words = [code[@"words"] unsignedLongLongValue], sum = 0xcbf29ce484222325ull;
    NSData *skip = bytesOf(code[@"skip"]);
    if (!words || words > most || skip.length * 8 < words) return NO;
    const uint8_t *bits = skip.bytes;
    for (uint64_t i = 0; i < words; i++) {
        if (bits[i / 8] >> (i & 7) & 1) continue;
        uint32_t w = f[i];
        for (int k = 0; k < 4; k++, w >>= 8) sum = (sum ^ (w & 0xff)) * 0x100000001b3ull;
    }
    return [[NSString stringWithFormat:@"%016llx", sum] isEqual:code[@"sum"]];
}

static uint64_t placeNamed(NSString *image, const char *name) {      // of anything in the image, by its symbol
    for (uint32_t n = 0; n < _dyld_image_count(); n++) {
        Image g;
        if (!imageAt(n, &g) || ![@(_dyld_get_image_name(n)).lastPathComponent isEqual:image]) continue;
        for (uint32_t i = 0; i < g.count; i++)
            if (!(g.list[i].n_type & N_STAB) && (g.list[i].n_type & N_TYPE) == N_SECT && !strcmp(nameIn(&g, i), name)) return g.list[i].n_value + (uint64_t)g.slide;
    }
    return 0;
}
/* The function NAME that was made from the object file OBJECT, by what the linker wrote down: two files may each have one of that name. One that several
 * files have and the program only once is written down for one of them, so then any of this name whose instructions are the same is the one */
static uint64_t functionOf(NSDictionary *p, BOOL *named) {
    const char *name = [p[@"symbol"] UTF8String], *object = [p[@"object"] UTF8String];
    uint64_t any = 0;
    *named = NO;
    for (uint32_t n = 0; name && object && n < _dyld_image_count(); n++) {
        Image g;
        if (!imageAt(n, &g) || ![@(_dyld_get_image_name(n)).lastPathComponent isEqual:p[@"image"]]) continue;
        BOOL here = NO;
        for (uint32_t i = 0; i < g.count; i++) {
            uint8_t is = g.list[i].n_type;
            if (is == N_OSO) here = !strcmp(nameIn(&g, i), object);
            BOOL exact = is == N_FUN && here;
            if ((!exact && (is & N_STAB || (is & N_TYPE) != N_SECT || any)) || strcmp(nameIn(&g, i), name)) continue;
            uint64_t f = g.list[i].n_value + (uint64_t)g.slide;
            if (f < g.code || f >= g.codeEnd || f & 3) continue;
            *named = YES;
            BOOL same = sameCode((const uint32_t *)f, (g.codeEnd - f) / 4, p[@"code"]);
            if (exact) return same ? f : 0;
            if (same) any = f;
        }
    }
    return any;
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
        else if (op == 0x06 && n) { if (!get(v[n - 1], &v[n - 1], 8)) return none; }
        else if (op == 0x23 && n) v[n - 1] += numberAt(&p, end, NO);
        else if (op == 0x22 && n > 1) { v[n - 2] += v[n - 1]; n--; }
        else if (op == 0x1c && n > 1) { v[n - 2] -= v[n - 1]; n--; }
        else if (op == 0x96) continue;
        else if (op == 0x9f && n) { out.held = YES; out.value = v[n - 1]; return out; }
        else if (op == 0xa3 || op == 0xf3) {      // x22 as it was at the entry: where an async function keeps its variables
            uint64_t size = numberAt(&p, end, NO);
            if (size != 1 || p >= end || *p++ != 0x50 + 22) return none;
            if (frame == 29) {      // it has a frame and wrote that place below it; a part that goes on after an await has taken the step back to it already
                if (!get(s->__fp - 8, &v[n++], 8)) return none;
                if (p < end && *p == 0x06) p++;
            } else v[n++] = s->__x[22];      // a part without a frame calls nobody: the register is as it was
        } else return none;
    }
    if (!n) return none;
    out.address = v[n - 1];
    return out;
}

#define SWIFT __attribute__((swiftcall))
static NSString *plainNumber(uint64_t at, NSString *type) {      // of C: "c", the encoding, the size
    int size = type.length > 2 ? [type substringFromIndex:2].intValue : 0;
    union { uint64_t u8; uint32_t u4; uint16_t u2; uint8_t u1; int64_t i8; int32_t i4; int16_t i2; int8_t i1; double d; float f; } v = {0};
    if ((size != 1 && size != 2 && size != 4 && size != 8) || !get(at, &v, (size_t)size)) return nil;
    switch ([type characterAtIndex:1]) {
    case 'b': return v.u1 ? @"true" : @"false";
    case 'f': return size == 4 ? [NSString stringWithFormat:@"%g", v.f] : size == 8 ? [NSString stringWithFormat:@"%g", v.d] : nil;
    case 'i': return [NSString stringWithFormat:@"%lld", size == 1 ? v.i1 : size == 2 ? v.i2 : size == 4 ? v.i4 : v.i8];
    case 'u': return [NSString stringWithFormat:@"%llu", v.u8];
    case 'o': return fl_object_told((const void *)v.u8);
    case 'p': return [NSString stringWithFormat:@"0x%llx", v.u8];
    }
    return nil;
}

/* A type by its mangled name. Swift itself does not find a private one: its name for the part of the file that holds it is left out of the app. The app's own
 * function that hands the type out is in its symbol table, under the same name. One that wants to be told its arguments is not called. */
static const void *typeCalled(NSString *image, NSString *type) {
    static SWIFT const void *(*typeNamed)(const char *name, size_t size, const void *context, const void *const *arguments);
    if (!typeNamed) typeNamed = dlsym(RTLD_DEFAULT, "swift_getTypeByMangledNameInContext");
    if (!type.length || [type hasPrefix:@"c"] || !typeNamed) return NULL;
    const void *t = typeNamed(type.UTF8String, strlen(type.UTF8String), NULL, NULL);
    if (t) return t;
    uint64_t record = placeNamed(image, [NSString stringWithFormat:@"_$s%@Mn", type].UTF8String), f = placeNamed(image, [NSString stringWithFormat:@"_$s%@Ma", type].UTF8String);
    uint32_t is = 0x80;
    return f && get(record, &is, 4) && !(is & 0x80) ? ((SWIFT const void *(*)(uint64_t))f)(0) : NULL;
}

static NSString *read_(NSDictionary *v, int frame, const _STRUCT_ARM_THREAD_STATE64 *s, const void *const *arguments, int many) {
    Spot at = spotOf(v[@"e"], frame, s);
    if (!at.good || (!at.held && !at.address)) return nil;
    const void *value = at.held ? &at.value : (const void *)at.address;
    NSString *type = v[@"t"];
    if ([type hasPrefix:@"c"] && type.length > 1) return plainNumber((uint64_t)value, type);
    const void *t = [type isEqual:@"x"] && many > 0 ? arguments[0] : [type isEqual:@"q_"] && many > 1 ? arguments[1] : [v[@"m"] pointerValue];
    if (!t || fl_value_size(t) > (at.held ? 8 : UINT64_MAX - 1)) return nil;
    return fl_value_told(value, t);
}

// On the app's thread, between two of its instructions. They are the app's own, so it holds no lock of the allocator or of Swift.
static NSDictionary *look(NSDictionary *p, int place, const _STRUCT_ARM_THREAD_STATE64 *s) {
    int frame = [p[@"frame"] intValue];
    const void *arguments[2] = {0};
    int many = 0;
    for (NSData *g in p[@"generics"]) {
        Spot at = spotOf(g, frame, s);
        uint64_t t = at.held ? at.value : 0;
        if (many == 2 || !at.good || (!at.held && !get(at.address, &t, 8)) || !t) break;
        arguments[many++] = (const void *)t;
    }
    NSMutableArray *vars = [NSMutableArray new];
    NSUInteger room = 30000;
    for (NSDictionary *v in p[@"vars"]) {
        NSString *whole = read_(v, frame, s, arguments, many);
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
    uint64_t pc = s->__pc, fp = s->__fp, link[2];
    for (int i = 0; i < FRAMES && pc; i++) {
        Dl_info d = {0};
        uint64_t in = i ? pc - 1 : pc;
        BOOL known = dladdr((void *)in, &d) && d.dli_fname;
        [callers addObject:@[known && d.dli_sname ? fl_plain_name(d.dli_sname) : @"?", known && home && !strncmp(d.dli_fname, home, strlen(home)) ? @YES : @NO, known && d.dli_sname ? @(d.dli_sname) : @"",
                             @(known && d.dli_saddr ? in - (uint64_t)d.dli_saddr : 0), known ? @(d.dli_fname).lastPathComponent : @"?"]];
        if (fp & 7 || !get(fp, link, 16)) break;
        pc = link[1];
        link[0] &= ~(1ull << 60);      // an async function marks its frame so
        if (link[0] <= fp) break;
        fp = link[0];
    }
    char thread[64] = "";
    pthread_getname_np(pthread_self(), thread, sizeof thread);
    return @{@"place": @(place), @"main": pthread_main_np() ? @YES : @NO, @"thread": @(thread) ?: @"", @"vars": vars, @"callers": callers};
}

/* The way from the program to us and back. A stub makes room below what the function may have under its stack pointer, keeps the registers it needs, and
 * calls this with itself in x17; here all the others are kept, and the state is handed on as the kernel would write it. x18 is the system's. */
__asm__(".text\n.p2align 2\n.private_extern _fl_line_enter\n_fl_line_enter:\n"
        "sub sp, sp, #816\n"
        "stp x0, x1, [sp]\n stp x2, x3, [sp, #16]\n stp x4, x5, [sp, #32]\n stp x6, x7, [sp, #48]\n stp x8, x9, [sp, #64]\n stp x10, x11, [sp, #80]\n"
        "stp x12, x13, [sp, #96]\n stp x14, x15, [sp, #112]\n stp x18, x19, [sp, #144]\n stp x20, x21, [sp, #160]\n stp x22, x23, [sp, #176]\n"
        "stp x24, x25, [sp, #192]\n stp x26, x27, [sp, #208]\n str x28, [sp, #224]\n"
        "ldr x0, [sp, #816]\n ldr x1, [sp, #824]\n stp x0, x1, [sp, #128]\n"      // x16 and x17 as they were
        "ldr x0, [sp, #832]\n ldr x1, [sp, #840]\n stp x0, x1, [sp, #232]\n"      // the frame and the return address
        "add x0, sp, #976\n ldr x1, [x17]\n stp x0, x1, [sp, #248]\n"      // the stack pointer, and where the thread was
        "mrs x0, nzcv\n str x0, [sp, #264]\n mrs x0, fpsr\n mrs x1, fpcr\n str x0, [sp, #784]\n str x1, [sp, #792]\n str x30, [sp, #800]\n"
        "stp q0, q1, [sp, #272]\n stp q2, q3, [sp, #304]\n stp q4, q5, [sp, #336]\n stp q6, q7, [sp, #368]\n stp q8, q9, [sp, #400]\n stp q10, q11, [sp, #432]\n"
        "stp q12, q13, [sp, #464]\n stp q14, q15, [sp, #496]\n stp q16, q17, [sp, #528]\n stp q18, q19, [sp, #560]\n stp q20, q21, [sp, #592]\n stp q22, q23, [sp, #624]\n"
        "stp q24, q25, [sp, #656]\n stp q26, q27, [sp, #688]\n stp q28, q29, [sp, #720]\n stp q30, q31, [sp, #752]\n"
        "mov x0, x17\n mov x1, sp\n bl _fl_line_passed\n"
        "ldp q0, q1, [sp, #272]\n ldp q2, q3, [sp, #304]\n ldp q4, q5, [sp, #336]\n ldp q6, q7, [sp, #368]\n ldp q8, q9, [sp, #400]\n ldp q10, q11, [sp, #432]\n"
        "ldp q12, q13, [sp, #464]\n ldp q14, q15, [sp, #496]\n ldp q16, q17, [sp, #528]\n ldp q18, q19, [sp, #560]\n ldp q20, q21, [sp, #592]\n ldp q22, q23, [sp, #624]\n"
        "ldp q24, q25, [sp, #656]\n ldp q26, q27, [sp, #688]\n ldp q28, q29, [sp, #720]\n ldp q30, q31, [sp, #752]\n"
        "ldr x30, [sp, #800]\n ldr x0, [sp, #784]\n ldr x1, [sp, #792]\n msr fpsr, x0\n msr fpcr, x1\n ldr x0, [sp, #264]\n msr nzcv, x0\n"
        "ldp x2, x3, [sp, #16]\n ldp x4, x5, [sp, #32]\n ldp x6, x7, [sp, #48]\n ldp x8, x9, [sp, #64]\n ldp x10, x11, [sp, #80]\n"
        "ldp x12, x13, [sp, #96]\n ldp x14, x15, [sp, #112]\n ldr x19, [sp, #152]\n ldp x20, x21, [sp, #160]\n ldp x22, x23, [sp, #176]\n"
        "ldp x24, x25, [sp, #192]\n ldp x26, x27, [sp, #208]\n ldr x28, [sp, #224]\n ldp x0, x1, [sp]\n"
        "add sp, sp, #816\n ret\n");
void fl_line_enter(void);
_Static_assert(offsetof(Stub, at) == 0 && sizeof(_STRUCT_ARM_THREAD_STATE64) == 272, "fl_line_enter knows both");

__attribute__((used, visibility("hidden"))) void fl_line_passed(Stub *t, const _STRUCT_ARM_THREAD_STATE64 *s) {
    if (inside) return;
    os_unfair_lock_lock(&lock);
    BOOL take = armed && t->in && taken < wanted;
    int place = t->place, nth = taken;
    NSDictionary *p = take ? places[(NSUInteger)place] : nil;
    NSMutableArray *to = take ? hits : nil;      // of this setting: when its time is over while we read, nobody asks for it any more
    taken += take;
    reading += take;
    os_unfair_lock_unlock(&lock);
    if (!take) return;
    inside++;
    @autoreleasepool {
        NSDictionary *hit = look(p, place, s);
        os_unfair_lock_lock(&lock);
        [to addObject:@[@(nth), hit]];
        reading--;
        os_unfair_lock_unlock(&lock);
    }
    inside--;
}

/* What the instruction W did at PC, done at TO: at most nine words, 0 when it cannot be done elsewhere */
static uint32_t branch(const uint32_t *from, uint64_t to) { return 0x14000000 | (uint32_t)((int64_t)(to - (uint64_t)from) >> 2 & 0x3ffffff); }
static int number(uint32_t *to, uint32_t reg, uint64_t v) {
    for (uint32_t i = 0; i < 4; i++) to[i] = (i ? 0xf2800000 : 0xd2800000) | i << 21 | (uint32_t)(v >> 16 * i & 0xffff) << 5 | reg;
    return 4;
}
static int moved(uint32_t w, uint64_t pc, uint32_t *to) {
    uint32_t reg = w & 31;
    if ((w & 0x1f000000) == 0x10000000) {      // adr, adrp
        int64_t far = (int64_t)((uint64_t)(w >> 5 & 0x7ffff) << 45 | (uint64_t)(w >> 29 & 3) << 43) >> 43;
        return number(to, reg, w >> 31 ? (pc & ~0xfffull) + (uint64_t)(far << 12) : pc + (uint64_t)far);
    }
    if ((w & 0x7c000000) == 0x14000000) {      // b, bl
        uint64_t there = pc + (uint64_t)((int64_t)(int32_t)(w << 6) >> 4);
        int n = w >> 31 ? number(to, 30, pc + 4) : 0;
        to[n] = branch(to + n, there);
        return n + 1;
    }
    if ((w & 0xfffffc1f) == 0xd63f0000) {      // blr
        if ((w >> 5 & 31) == 30) return 0;
        int n = number(to, 30, pc + 4);
        to[n] = w & ~0x00200000u;      // br
        return n + 1;
    }
    BOOL bit = (w & 0x7e000000) == 0x36000000;
    if (bit || (w & 0xff000010) == 0x54000000 || (w & 0x7e000000) == 0x34000000) {      // tbz; b.cond, cbz: over the next one to the one that goes there
        int64_t far = bit ? (int64_t)(int32_t)(w << 13) >> 16 & ~3ll : (int64_t)(int32_t)(w << 8) >> 11 & ~3ll;
        to[0] = (w & ~(bit ? 0x0007ffe0u : 0x00ffffe0u)) | 2 << 5;
        to[1] = branch(to + 1, (uint64_t)(to + 3));
        to[2] = branch(to + 2, pc + (uint64_t)far);
        return 3;
    }
    if ((w & 0x3b000000) == 0x18000000) {      // ldr from beside the program
        uint32_t as = w >> 30;
        if (w >> 26 & 1 || as == 3 || reg == 31) return 0;
        int n = number(to, reg, pc + (uint64_t)((int64_t)(int32_t)(w << 8) >> 11 & ~3ll));
        to[n] = (as == 0 ? 0xb9400000 : as == 1 ? 0xf9400000 : 0xb9800000) | reg << 5 | reg;
        return n + 1;
    }
    if ((w & 0x3f000000) == 0x08000000 || (w & 0xff000000) == 0xd4000000 || !(w >> 16)) return 0;      // one of a pair that nobody may come between; a trap, a call of the kernel
    to[0] = w;
    return 1;
}
static uint8_t *roomNear(uint64_t at) {      // a page that one branch reaches from AT
    if (page && pageUsed + STUB <= (size_t)getpagesize() && llabs((int64_t)((uint64_t)page - at)) < NEAR) return page + pageUsed;
    size_t whole = (size_t)getpagesize();
    for (uint64_t far = 1 << 20; far < NEAR; far += 1 << 20)
        for (int side = 0; side < 2; side++) {
            void *p = mmap((void *)((side ? at - far : at + far) & ~(whole - 1)), whole, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
            if (p == MAP_FAILED) continue;
            if (llabs((int64_t)((uint64_t)p - at)) < NEAR) { page = p, pageUsed = 0; return page; }
            munmap(p, whole);
        }
    return NULL;
}
static Stub *stubAt(uint32_t *at) {      // with the lock
    for (int i = 0; i < stubs; i++) if (stub[i].at == at) return stub[i].word == *at ? &stub[i] : NULL;
    uint8_t *room = stubs < STUBS ? roomNear((uint64_t)at) : NULL;
    if (!room) return NULL;
    Stub *t = &stub[stubs];
    *t = (Stub){.at = at, .word = *at, .code = (uint32_t *)room};
    uint32_t c[STUB / 4] = {0xd10283ff /* sub sp, sp, #160 */, 0xa90047f0 /* stp x16, x17, [sp] */, 0xa9017bfd /* stp x29, x30, [sp, #16] */,
                            0x58000011 | (26 - 3) << 5 /* ldr x17: the stub */, 0x58000010 | (28 - 4) << 5 /* ldr x16: fl_line_enter */, 0xd63f0200 /* blr x16 */,
                            0xa9417bfd /* ldp x29, x30, [sp, #16] */, 0xa94047f0 /* ldp x16, x17, [sp] */, 0x910283ff /* add sp, sp, #160 */};
    uint32_t work[12];      // done where it will stand, for the branches in it
    size_t whole = (size_t)getpagesize();
    if (mprotect(page, whole, PROT_READ | PROT_WRITE | PROT_EXEC)) return NULL;
    int n = moved(t->word, (uint64_t)at, t->code + 9);
    if (n) {
        memcpy(work, t->code + 9, (size_t)n * 4);
        memcpy(c + 9, work, (size_t)n * 4);
        c[9 + n] = branch(t->code + 9 + n, (uint64_t)(at + 1));
        uint64_t ours[2] = {(uint64_t)t, (uint64_t)(void *)fl_line_enter};
        memcpy(c + 26, ours, 16);
        memcpy(t->code, c, sizeof c);
        sys_icache_invalidate(t->code, sizeof c);
        t->branch = branch(at, (uint64_t)t->code);
    }
    mprotect(page, whole, PROT_READ | PROT_EXEC);
    if (!n) return NULL;
    pageUsed += STUB;
    stubs++;
    return t;
}
static void takeOut(void) {      // with the lock
    armed = NO;
    for (int i = 0; i < stubs; i++)
        if (stub[i].in && put(stub[i].at, stub[i].word)) stub[i].in = NO;
}

static NSString *arm(NSString *who, double ms) {
    os_unfair_lock_lock(&lock);
    NSString *json = asked[who];
    [asked removeObjectForKey:who];
    os_unfair_lock_unlock(&lock);
    NSDictionary *o = [NSJSONSerialization JSONObjectWithData:[json dataUsingEncoding:NSUTF8StringEncoding] ?: NSData.data options:NSJSONReadingMutableContainers error:NULL];
    NSArray *all = [o isKindOfClass:NSDictionary.class] && [o[@"places"] isKindOfClass:NSArray.class] ? o[@"places"] : @[];
    if (!all.count || all.count > SITES) return @"bad-places";
    uint32_t *at[SITES];
    int n = 0;
    fl_value_prepare();
    os_unfair_lock_lock(&lock);
    BOOL busy = armed;
    os_unfair_lock_unlock(&lock);
    if (busy) return @"busy";      // somebody's branches are in the instructions that are compared now
    for (NSMutableDictionary *p in all) {
        BOOL named;
        uint64_t f = functionOf(p, &named), offset = [p[@"offset"] unsignedLongLongValue];
        if (!f) return named ? @"other-build" : @"no-function";
        if (offset & 3 || offset / 4 >= [p[@"code"][@"words"] unsignedLongLongValue]) return @"bad-places";
        at[n++] = (uint32_t *)(f + offset);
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
    if (armed) { os_unfair_lock_unlock(&lock); return @"busy"; }
    places = all;
    whose = who;
    hits = [NSMutableArray new];
    taken = 0;
    wanted = MIN(MAX([o[@"times"] intValue], 1), HITS);
    BOOL good = YES;
    for (int i = 0; i < n && good; i++) {
        Stub *t = stubAt(at[i]);
        if (t && t->in) continue;      // two places that are one instruction
        if ((good = t != NULL)) t->place = i, t->in = YES, good = put(t->at, t->branch);
        if (t && !good) t->in = NO;
    }
    armed = good;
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

/* The host's commands, off the main thread. WHO is a word of the caller's own: two may ask at once.
 *   line-objects FILE    what the program was made from
 *   line-part WHO TEXT   a part of the JSON for line-arm
 *   line-arm WHO MS      {"places": [{"image", "object", "symbol", "offset", "frame", "code": {"words", "skip", "sum"}, "generics": [hex], "vars": [{"n", "e": hex, "t"}]}],
 *                        "times"}: set, for MS at most
 *   line-take WHO MS     waits until they were passed as often as asked, MS at most, takes them out and answers */
void fl_line_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    result[@"status"] = @"ok";
    NSRange cut = [argument rangeOfString:@" "];
    NSString *who = cut.length ? [argument substringToIndex:cut.location] : @"", *what = cut.length ? [argument substringFromIndex:cut.location + 1] : argument;
    if ([verb isEqual:@"line-objects"]) result[@"objects"] = objects(argument);
    else if ([verb isEqual:@"line-part"]) {
        os_unfair_lock_lock(&lock);
        if (!asked || asked.count >= CALLERS) asked = [NSMutableDictionary new];      // one that never came back
        NSString *whole = [asked[who] ?: @"" stringByAppendingString:what];
        if (whole.length < 1 << 20) asked[who] = whole;
        os_unfair_lock_unlock(&lock);
    } else if ([verb isEqual:@"line-arm"]) result[@"status"] = arm(who, what.doubleValue);
    else if ([verb isEqual:@"line-take"]) {
        mach_timebase_info_data_t tb;
        mach_timebase_info(&tb);
        uint64_t second = NSEC_PER_SEC * tb.denom / tb.numer, end = mach_absolute_time() + (uint64_t)(MIN(MAX(what.doubleValue, 0), 300000) * 1e6 * tb.denom / tb.numer);
        for (BOOL over = NO, out = NO; !over;) {
            os_unfair_lock_lock(&lock);
            BOOL mine = [whose isEqual:who];
            if (!mine) { os_unfair_lock_unlock(&lock); result[@"status"] = @"gone"; break; }      // the time was over, and somebody else has set theirs
            if (!out && (taken >= wanted || !armed || mach_absolute_time() > end)) {
                takeOut();
                out = YES;
                end = mach_absolute_time() + 2 * second;      // for the threads that read now
            }
            over = out && (!reading || mach_absolute_time() > end);
            NSArray *seen = over ? [hits sortedArrayUsingComparator:^(NSArray *a, NSArray *b) { return [a[0] compare:b[0]]; }] ?: @[] : nil;
            os_unfair_lock_unlock(&lock);
            if (!over) { usleep(5000); continue; }
            NSMutableArray *plain = [NSMutableArray new];
            for (NSArray *one in seen) [plain addObject:one[1]];
            result[@"hits"] = plain;
        }
    } else result[@"status"] = @"unknown-command";
}
