/* What a Swift value holds, in words, for `frostline device at`: read, never asked.
 *
 * Swift's own `dump` runs the app's `description` and `customMirror`. On a thread that is stopped in the middle of anything that can wait for a lock the
 * same thread holds, or break a change that is half done. So we go by what the compiler wrote down about each type: the names, the types and the places of
 * its stored fields (the layout of these records is part of Swift's ABI on Apple's systems). Nothing that the author of the app wrote runs here. What does
 * run is Swift's runtime, to find a type by its name, and the two functions that the compiler makes for every enum: which case is it, and where is its value;
 * they get a copy of the bytes.
 *
 * Every address is read by way of the kernel, which answers "no" where a plain read would end the app: a variable before its first value holds anything.
 * What cannot be told is named as what it is, never guessed. */
#import <Foundation/Foundation.h>
#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <mach/mach.h>
#include <malloc/malloc.h>
#include <objc/runtime.h>
#include <time.h>

enum { DEEP = 7, ITEMS = 24, LINES = 80, LARGEST = 1 << 16, OBJECTS = 32, TEXT = 2000 };
enum { STRUCT = 0x200, ENUM, OPTIONAL, FOREIGN, OPAQUE = 0x300, TUPLE, FUNCTION, EXISTENTIAL, METATYPE, WRAPPED, EXISTENTIAL_METATYPE };
typedef const uint8_t *Bytes;
typedef struct {
    __unsafe_unretained NSMutableString *to;
    int lines;
    uint64_t object[OBJECTS];      // the ones we are in, and were in: a ring ends here
    int objects;
} Out;
#define SWIFT __attribute__((swiftcall))
typedef struct { const char *at; uint64_t length; } Name;

static SWIFT const void *(*typeNamed)(const char *name, size_t size, const void *context, const void *arguments);
static SWIFT Name (*nameOf)(const void *type, bool whole);
static const void *arrayIs, *dictionaryIs, *setIs, *stringIs, *numberIs[13];
static const char *const numbers[13] = {"$sSiN", "$sSuN", "$ss4Int8VN", "$ss5Int16VN", "$ss5Int32VN", "$ss5Int64VN", "$ss5UInt8VN", "$ss6UInt16VN", "$ss6UInt32VN", "$ss6UInt64VN", "$sSdN", "$sSfN", "$sSbN"};
static BOOL ready(void) {
    static BOOL known;
    if (known) return typeNamed && nameOf && stringIs;
    known = YES;
    typeNamed = dlsym(RTLD_DEFAULT, "swift_getTypeByMangledNameInContext");
    nameOf = dlsym(RTLD_DEFAULT, "swift_getTypeName");
    arrayIs = dlsym(RTLD_DEFAULT, "$sSaMn");
    dictionaryIs = dlsym(RTLD_DEFAULT, "$sSDMn");
    setIs = dlsym(RTLD_DEFAULT, "$sShMn");
    stringIs = dlsym(RTLD_DEFAULT, "$sSSN");
    for (int i = 0; i < 13; i++) numberIs[i] = dlsym(RTLD_DEFAULT, numbers[i]);
    return typeNamed && nameOf && stringIs;
}
/* Every class there is, in order: memory that was given back may hold an address that looks like one */
static uint64_t *classes;
static unsigned classesThere;
static int byAddress(const void *a, const void *b) { uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b; return (x > y) - (x < y); }
void fl_value_prepare(void) {      // before anything is stopped
    if (!ready()) return;
    uint64_t *all = (uint64_t *)(void *)objc_copyClassList(&classesThere), *old = classes;
    if (all) qsort(all, classesThere, 8, byAddress);
    classes = all;
    free(old);
}
static BOOL isClassHere(uint64_t at) { return classes && bsearch(&at, classes, classesThere, 8, byAddress); }

static BOOL get(uint64_t from, void *to, size_t n) {
    vm_size_t got = 0;
    return from > 4096 && !vm_read_overwrite(mach_task_self(), from, n, (vm_address_t)to, &got) && got == n;
}
static uint64_t word(uint64_t at) { uint64_t v = 0; return get(at, &v, 8) ? v : 0; }
static uint32_t half(uint64_t at) { uint32_t v = 0; return get(at, &v, 4) ? v : 0; }
static uint64_t away(uint64_t at) { int32_t v = (int32_t)half(at); return v ? at + (uint64_t)(int64_t)v : 0; }      // Swift writes down how far it is
static BOOL inImage(uint64_t at) { Dl_info d; return at && dladdr((void *)at, &d); }
static BOOL text(uint64_t at, char *to, size_t most) {      // a name of the compiler's
    for (size_t i = 0; i + 1 < most; i++) {
        if (!get(at + i, to + i, 1)) return NO;
        if (!to[i]) return i > 0;
    }
    return NO;
}

typedef struct { uint64_t size, stride, align; uint32_t flags; uint64_t witness; } Shape;
static BOOL shapeOf(uint64_t type, Shape *s) {
    s->witness = word(type - 8);
    s->size = word(s->witness + 64);
    s->stride = word(s->witness + 72);
    s->flags = half(s->witness + 80);
    s->align = (s->flags & 0xff) + 1;
    return s->witness && s->stride && s->size <= LARGEST;
}
static BOOL isClass(uint64_t type) { uint64_t k = word(type); return !k || k > 0x7ff; }
static BOOL isSwift(uint64_t class) { return word(class + 32) & 2; }
static uint64_t madeAs(uint64_t type) {      // the compiler's record of the type, if this is a type
    uint64_t k = word(type), d = 0;
    if (isClass(type)) d = isSwift(type) ? word(type + 64) : 0;
    else if (k >= STRUCT && k <= OPTIONAL) d = word(type + 8);
    uint32_t is = half(d) & 31;
    return d && inImage(d) && is == (isClass(type) ? 16u : k == STRUCT ? 17u : 18u) ? d : 0;
}
static BOOL known(uint64_t type) {
    uint64_t k = word(type);
    if (!isClass(type)) return (k >= STRUCT && k <= OPTIONAL) ? madeAs(type) != 0 : k == FOREIGN || (k >= OPAQUE && k < 0x400);
    return isSwift(type) ? madeAs(type) != 0 : isClassHere(type);
}

static void put(Out *o, NSString *s) { [o->to appendString:s]; }
static void line(Out *o, int deep) { o->lines++; [o->to appendFormat:@"\n%*s", deep * 2, ""]; }
static BOOL full(const Out *o) { return o->lines >= LINES || o->to.length > 30000; }
static void putName(Out *o, uint64_t type) {
    Name n = known(type) ? nameOf((const void *)type, true) : (Name){0};
    NSString *s = n.at ? [[NSString alloc] initWithBytes:n.at length:MIN(n.length, 300) encoding:NSUTF8StringEncoding] : nil;
    s = [s stringByReplacingOccurrencesOfString:@"__C." withString:@""];
    put(o, [s stringByReplacingOccurrencesOfString:@"\\(unknown context at [^)]*\\)\\." withString:@"" options:NSRegularExpressionSearch range:(NSRange){0, s.length}] ?: @"?");
}

/* Strings: up to 15 bytes in the value itself, or an object's tail, or one of Foundation's */
static void quoted(Out *o, NSString *s, BOOL cut) {
    if (!s) { put(o, @"(text that cannot be read)"); return; }
    NSMutableString *m = [s mutableCopy];
    NSRange all = {0, m.length};
    [m replaceOccurrencesOfString:@"\\" withString:@"\\\\" options:NSLiteralSearch range:all];
    [m replaceOccurrencesOfString:@"\"" withString:@"\\\"" options:NSLiteralSearch range:(NSRange){0, m.length}];
    [m replaceOccurrencesOfString:@"\n" withString:@"\\n" options:NSLiteralSearch range:(NSRange){0, m.length}];
    [o->to appendFormat:@"\"%@%@\"", m, cut ? @"..." : @""];
}
static BOOL foundations(Out *o, uint64_t object) {      // text, a URL or a number, and only of a class of the system: a subclass in the app would run the app's code
    BOOL inPointer = object >> 63;      // the value is in the pointer itself, and every other number looks like one
    uint64_t class = inPointer || word(object) & 0x0000000ffffffff8ull ? (uint64_t)(__bridge void *)object_getClass((__bridge id)(void *)object) : 0;
    if (inPointer && (!isClassHere(class) || !strcmp(class_getName((__bridge Class)(void *)class), "__NSUnrecognizedTaggedPointer"))) return NO;
    Dl_info d;
    const char *home = NSBundle.mainBundle.bundlePath.UTF8String;
    if (!inPointer && (!isClassHere(class) || (!malloc_size((const void *)object) && !inImage(object)))) return NO;      // it was given back
    if (!inPointer && (!dladdr((void *)class, &d) || (home && !strncmp(d.dli_fname, home, strlen(home))))) return NO;
    CFTypeID is = CFGetTypeID((CFTypeRef)object);
    if (is == CFNumberGetTypeID() || is == CFBooleanGetTypeID()) {
        NSNumber *n = (__bridge NSNumber *)(void *)object;
        put(o, is == CFBooleanGetTypeID() ? n.boolValue ? @"true" : @"false" : n.stringValue);
        return YES;
    }
    if (is == CFErrorGetTypeID()) {
        [o->to appendFormat:@"%s %@ %ld", object_getClassName((__bridge id)(void *)object), (__bridge id)CFErrorGetDomain((CFErrorRef)object), (long)CFErrorGetCode((CFErrorRef)object)];
        return YES;
    }
    if (is == CFURLGetTypeID()) object = (uint64_t)CFURLGetString((CFURLRef)object);
    else if (is != CFStringGetTypeID()) return NO;
    CFIndex n = CFStringGetLength((CFStringRef)object), most = MIN(n, TEXT);
    UniChar *c = calloc((size_t)most + 1, 2);
    if (!c) return NO;
    CFStringGetCharacters((CFStringRef)object, CFRangeMake(0, most), c);
    quoted(o, [NSString stringWithCharacters:c length:(NSUInteger)most], most < n);
    free(c);
    return YES;
}
static void string(Out *o, Bytes b, uint64_t from, uint64_t to) {      // and a part of one, from byte to byte
    uint64_t w[2];
    memcpy(w, b, 16);
    if (w[1] >> 61 & 1) {
        to = MIN(to, MIN(w[1] >> 56 & 15, 15));
        quoted(o, [[NSString alloc] initWithBytes:(const char *)w + MIN(from, to) length:to - MIN(from, to) encoding:NSUTF8StringEncoding], NO);
        return;
    }
    uint64_t n = MIN(to, w[0] & 0xffffffffffffull), at = w[1] & 0x0fffffffffffffffull;
    from = MIN(from, n), n -= from;
    if (w[0] >> 60 & 1) {      // the text follows its object, or is a constant told as if it did
        char *c = malloc(TEXT + 1);
        size_t most = MIN(n, TEXT);
        NSString *s = nil;
        if (c && (!most || get(at + 32 + from, c, most))) {
            size_t whole = most;      // not in the middle of a letter
            for (; most < n && whole && (c[whole - 1] & 0xc0) == 0x80; whole--) {}
            if (most < n && whole && c[whole - 1] & 0x80) whole--;
            s = [[NSString alloc] initWithBytes:c length:whole encoding:NSUTF8StringEncoding];
        }
        free(c);
        quoted(o, s, most < n);
        return;
    }
    if (!w[1] || !word(at) || !foundations(o, at)) put(o, @"(text that cannot be read)");
}

static void value(Out *o, Bytes b, uint64_t type, int deep);
static void valueAt(Out *o, uint64_t at, uint64_t type, int deep) {
    Shape s;
    uint8_t *copy = NULL;
    if (shapeOf(type, &s) && !posix_memalign((void **)&copy, 64, (s.size + 127) & ~63ull)) {
        if (!s.size || get(at, copy, s.size)) value(o, copy, type, deep);
        else put(o, @"(cannot be read)");
        free(copy);
    } else put(o, @"(cannot be read)");
}

/* The type of a field. Its name may hold places in the program, four or eight bytes behind a small number; the two last letters say how it is held */
static uint64_t typeOfField(uint64_t name, uint64_t record, uint64_t arguments, const char **how) {
    size_t n = 0;
    char last[2] = {0};
    *how = NULL;
    for (uint8_t c; n < 2000; n++) {
        if (!get(name + n, &c, 1)) return 0;
        if (!c) break;
        last[0] = last[1], last[1] = (char)c;
        if (c < 0x20) n += c < 0x18 ? 4 : 8, last[1] = 0;
    }
    if (!n) return 0;
    if (last[0] == 'X') *how = last[1] == 'w' ? "(weak)" : last[1] == 'o' ? "(unowned)" : last[1] == 'u' ? "(unmanaged)" : NULL;
    return *how ? 0 : (uint64_t)typeNamed((const char *)name, n, (const void *)record, (const void *)arguments);
}
typedef struct { uint64_t records, count, record, arguments; } Fields;
static uint64_t ownPart(uint64_t class, uint64_t record) {      // where in a class's type its own members begin
    uint32_t f = half(record) >> 16;
    if (f >> 13 & 1) return class + word(away(record + 24));      // after a class of another library, whose size is known only now
    return f >> 12 & 1 ? class - half(record + 24) * 8ull : class + (half(record + 28) - (uint64_t)half(record + 32)) * 8;
}
static BOOL fieldsOf(uint64_t type, Fields *f) {
    f->record = madeAs(type);
    uint64_t d = f->record ? away(f->record + 16) : 0;
    if (!d) return NO;
    f->records = d + 16;
    f->count = half(d + 12);
    f->arguments = isClass(type) ? ownPart(type, f->record) : type + 16;
    return f->count < 2000 && half(d + 8) >> 16 == 12;
}
static uint64_t fieldPlace(uint64_t type, const Fields *f, uint64_t i) {
    if (!isClass(type)) return half(type + half(f->record + 24) * 8ull + i * 4);
    uint64_t v = half(f->record + 40) * 8ull;
    return word((half(f->record) >> 29 & 1 ? ownPart(type, f->record) : type) + v + i * 8);
}
static BOOL fieldName(const Fields *f, uint64_t i, char *to, size_t most) { return text(away(f->records + i * 12 + 8), to, most); }

/* `@Published` and `@State` keep the present value in an object of their own: the field currentValue of the type WANTED, somewhere in what is at AT */
static BOOL present(Out *o, uint64_t at, uint64_t type, uint64_t wanted, int left, int deep) {
    Fields f;
    Shape s;
    if (!left || !known(type) || !shapeOf(type, &s)) return NO;
    uint64_t k = word(type);
    if (!isClass(type) && (k == ENUM || k == OPTIONAL)) {
        uint8_t *copy = NULL;
        uint64_t its = 0;
        const char *how;
        BOOL found = NO;
        uint64_t which = word(s.witness + 88), what = word(s.witness + 96);
        if (!fieldsOf(type, &f) || !(s.flags & 0x200000) || !which || !what || posix_memalign((void **)&copy, 64, (s.size + 127) & ~63ull)) return NO;
        uint32_t tag = get(at, copy, s.size) ? ((SWIFT uint32_t (*)(const void *, const void *))which)(copy, (const void *)type) : UINT32_MAX;
        if (tag < (half(f.record + 20) & 0xffffff) && tag < f.count && !(half(f.records + tag * 12) & 1)) its = away(f.records + tag * 12 + 4);
        if (its) ((SWIFT void (*)(void *, const void *))what)(copy, (const void *)type);
        if (its && (its = typeOfField(its, f.record, f.arguments, &how))) {
            found = its == wanted && k == ENUM;
            if (found) valueAt(o, (uint64_t)copy, its, deep);
            else found = present(o, (uint64_t)copy, its, wanted, left - 1, deep);
        }
        free(copy);
        return found;
    }
    uint64_t object = isClass(type) ? word(at) : 0, c = type;
    if (object) c = object >> 63 || !word(object) ? 0 : (uint64_t)(__bridge void *)object_getClass((__bridge id)(void *)object);
    else if (isClass(type) || k != STRUCT) return NO;
    for (; c && (!object || isSwift(c)) && fieldsOf(c, &f); c = object ? word(c + 8) : 0)
        for (uint64_t i = 0; i < f.count; i++) {
            char name[200];
            const char *how;
            uint64_t t = typeOfField(away(f.records + i * 12 + 4), f.record, f.arguments, &how), from = (object ? object : at) + fieldPlace(c, &f, i);
            if (!t || !fieldName(&f, i, name, sizeof name)) continue;
            if (t == wanted && !strcmp(name, "currentValue")) { valueAt(o, from, t, deep); return YES; }
            if (strcmp(name, "host") && present(o, from, t, wanted, left - 1, deep)) return YES;
        }
    return NO;
}
static BOOL wrapper(uint64_t type) {      // one of the two
    Name n = known(type) && word(type) == STRUCT ? nameOf((const void *)type, true) : (Name){0};
    return (n.length > 14 && !strncmp(n.at, "SwiftUI.State<", 14)) || (n.length > 18 && !strncmp(n.at, "Combine.Published<", 18));
}

static void fields(Out *o, Bytes b, uint64_t object, uint64_t type, int deep) {      // of a value in B, or of an OBJECT
    Fields f;
    Name n = nameOf((const void *)type, true);
    BOOL kept = n.length > 14 && !strncmp(n.at, "SwiftUI.State<", 14);
    if (!fieldsOf(type, &f)) { line(o, deep + 1); put(o, @"(its fields are not written down)"); return; }
    for (uint64_t i = 0; i < f.count; i++) {
        char name[200];
        const char *how;
        if (full(o)) { line(o, deep + 1); put(o, @"..."); return; }
        if (!fieldName(&f, i, name, sizeof name)) return;
        uint64_t t = typeOfField(away(f.records + i * 12 + 4), f.record, f.arguments, &how), at = fieldPlace(type, &f, i);
        line(o, deep + 1);
        if (!how && t && *name == '_' && wrapper(t)) {
            [o->to appendFormat:@"%s: ", name + 1];
            if (present(o, object ? object + at : (uint64_t)b + at, t, word(t + 16), 9, deep + 1)) continue;
        } else [o->to appendFormat:@"%s: ", strncmp(name, "$__lazy_storage_$_", 18) ? name : name + 18];
        if (how) put(o, @(how));
        else if (!t) put(o, @"(a type that cannot be told)");
        else if (object) valueAt(o, object + at, t, deep + 1);
        else value(o, b + at, t, deep + 1);
        if (kept && !strcmp(name, "_value")) put(o, @" (as it began: SwiftUI keeps the present one)");
    }
}

static void object(Out *o, uint64_t at, int deep) {
    if (!at) { put(o, @"nil"); return; }
    if (at >> 63) {      // one in the pointer itself: a short text, a number, a date of Foundation's
        if (foundations(o, at)) return;
        Class is = object_getClass((__bridge id)(void *)at);
        put(o, isClassHere((uint64_t)(__bridge void *)is) ? @(class_getName(is)) : @"(cannot be read)");
        return;
    }
    uint64_t is = word(at) ? (uint64_t)(__bridge void *)object_getClass((__bridge id)(void *)at) : 0;
    for (; is && !isSwift(is) && !isClassHere(is); is = word(is + 8)) {}      // one that was made while the app ran, as for key-value observing
    if (!is || !known(is)) { put(o, @"(cannot be read)"); return; }
    if (!isSwift(is)) {
        if (!foundations(o, at)) put(o, @(class_getName((__bridge Class)(void *)is)));
        return;
    }
    putName(o, is);
    for (int i = 0; i < o->objects; i++) if (o->object[i] == at) { put(o, @" (as above)"); return; }
    if (deep >= DEEP || o->objects == OBJECTS) return;
    o->object[o->objects++] = at;
    for (uint64_t c = is; c && isSwift(c) && known(c); c = word(c + 8)) fields(o, NULL, at, c, deep);
}

static void many(Out *o, uint64_t n) { [o->to appendFormat:n == 1 ? @"%llu element" : n ? @"%llu elements" : @"empty", n]; }
static const char *storage(uint64_t at) {      // the class of a collection's memory; one of Foundation's has another
    uint64_t is = at && !(at & 7) && word(at) ? (uint64_t)(__bridge void *)object_getClass((__bridge id)(void *)at) : 0;
    return is && (isSwift(is) ? inImage(word(is + 64)) : inImage(is)) ? class_getName((__bridge Class)(void *)is) : "";
}
static void array(Out *o, uint64_t at, uint64_t element, int deep) {
    Shape s;
    if (!strstr(storage(at), "ArrayStorage") || !shapeOf(element, &s)) { put(o, @"(an array that cannot be read)"); return; }
    uint64_t n = word(at + 16), first = at + ((32 + s.align - 1) & ~(s.align - 1));
    many(o, n);
    for (uint64_t i = 0; i < n && deep < DEEP; i++) {
        line(o, deep + 1);
        if (i == ITEMS || full(o)) { [o->to appendFormat:@"... and %llu more", n - i]; return; }
        put(o, @"- ");
        valueAt(o, first + i * s.stride, element, deep + 1);
    }
}
static void table(Out *o, uint64_t at, uint64_t key, uint64_t held, int deep) {      // a dictionary, or a set when nothing is HELD
    const char *is = storage(at);
    Shape k, v = {0};
    if (!(strstr(is, held ? "Dictionary" : "Set") && (strstr(is, "Storage") || strstr(is, "EmptyS") || strstr(is, "EmptyD"))) || !shapeOf(key, &k) || (held && !shapeOf(held, &v))) {
        put(o, held ? @"(a dictionary that cannot be read)" : @"(a set that cannot be read)");
        return;
    }
    uint64_t n = word(at + 16), slots = 1ull << (half(at + 32) & 31), keys = word(at + 48), values = held ? word(at + 56) : 0, bits = at + (held ? 64 : 56), shown = 0;
    many(o, n);
    for (uint64_t i = 0; i < slots && shown < n && deep < DEEP; i++) {
        uint64_t w = word(bits + i / 64 * 8);
        if (!w) { i |= 63; continue; }
        if (!(w >> (i & 63) & 1)) continue;
        line(o, deep + 1);
        if (shown == ITEMS || full(o)) { [o->to appendFormat:@"... and %llu more", n - shown]; return; }
        shown++;
        put(o, @"- ");
        valueAt(o, keys + i * k.stride, key, deep + 1);
        if (!held) continue;
        put(o, @": ");
        valueAt(o, values + i * v.stride, held, deep + 1);
    }
}

static void oneOf(Out *o, Bytes b, uint64_t type, int deep) {      // an enum
    Fields f;
    Shape s;
    if (!fieldsOf(type, &f) || !shapeOf(type, &s) || !(s.flags & 0x200000)) {
        long long n = 0;      // of C: it has a number and no names
        if (known(type) && shapeOf(type, &s) && s.size && s.size <= 8 && madeAs(type)) {
            memcpy(&n, b, s.size);
            [o->to appendFormat:@"%lld", n];
        } else put(o, @"(a case that cannot be told)");
        return;
    }
    uint64_t which = word(s.witness + 88), what = word(s.witness + 96);
    uint8_t *copy = NULL;
    char name[200];
    if (!which || !what || posix_memalign((void **)&copy, 64, (s.size + 127) & ~63ull)) { put(o, @"(a case that cannot be told)"); return; }
    memcpy(copy, b, s.size);
    uint32_t tag = ((SWIFT uint32_t (*)(const void *, const void *))which)(copy, (const void *)type), holding = half(f.record + 20) & 0xffffff;
    BOOL maybe = word(type) == OPTIONAL;
    if (maybe && tag) put(o, @"nil");
    else if (tag >= f.count || !fieldName(&f, tag, name, sizeof name)) put(o, @"(a case that cannot be told)");
    else {
        if (!maybe) [o->to appendFormat:@".%s", name];
        uint64_t its = away(f.records + tag * 12 + 4);
        if (tag < holding && its) {
            const char *how;
            ((SWIFT void (*)(void *, const void *))what)(copy, (const void *)type);
            uint64_t t = typeOfField(its, f.record, f.arguments, &how);
            Shape in;
            if (!maybe) put(o, @" ");
            if (how || !t || !shapeOf(t, &in)) put(o, how ? @(how) : @"(a type that cannot be told)");
            else if (half(f.records + tag * 12) & 1) {      // in a box of its own
                uint64_t box;
                memcpy(&box, copy, 8);
                valueAt(o, box + ((16 + in.align - 1) & ~(in.align - 1)), t, deep);
            } else value(o, copy, t, deep);
        }
    }
    free(copy);
}

static void anything(Out *o, Bytes b, uint64_t type, int deep) {      // `any P`, `Any`, `Error`
    uint64_t w[4] = {0};
    uint32_t f = half(type + 8);
    Shape s;
    if (!shapeOf(type, &s) || s.size < 8) { put(o, @"(cannot be read)"); return; }
    memcpy(w, b, MIN(s.size, 32));
    if ((f >> 24 & 63) == 1) {
        SWIFT void (*inError)(const void *, void **, uint64_t *) = dlsym(RTLD_DEFAULT, "swift_getErrorValue");
        uint64_t got[3] = {0};
        void *room = NULL;
        uint64_t is = w[0] >> 63 || !word(w[0]) ? 0 : (uint64_t)(__bridge void *)object_getClass((__bridge id)(void *)w[0]);
        if (!isClassHere(is) || (!malloc_size((const void *)w[0]) && !inImage(w[0])) || !inError) { put(o, @"(cannot be read)"); return; }      // Swift reads it plainly
        ((void (*)(const void *, void **, uint64_t *))inError)((const void *)w[0], &room, got);
        if (known(got[1]) && (isClass(got[1]) || word(got[1]) == WRAPPED)) object(o, word(got[0]), deep);
        else if (known(got[1])) { putName(o, got[1]); put(o, @" "); valueAt(o, got[0], got[1], deep); }
        else put(o, @"an error");
        return;
    }
    if (!(f >> 31)) { object(o, w[0], deep); return; }
    Shape in;
    if (!w[3] || !known(w[3]) || !shapeOf(w[3], &in)) { put(o, @"(cannot be read)"); return; }
    if (in.flags & 0x20000) valueAt(o, w[0] + ((16 + in.align - 1) & ~(in.align - 1)), w[3], deep);
    else value(o, (Bytes)w, w[3], deep);
}

static BOOL plain(Out *o, Bytes b, uint64_t type) {
    int i = 0;
    while (i < 13 && (uint64_t)numberIs[i] != type) i++;
#define AS(T, F) { T v; memcpy(&v, b, sizeof v); [o->to appendFormat:F, v]; break; }
    switch (i) {
    case 0: case 5: AS(long long, @"%lld")
    case 1: case 9: AS(unsigned long long, @"%llu")
    case 2: AS(int8_t, @"%d")
    case 3: AS(int16_t, @"%d")
    case 4: AS(int32_t, @"%d")
    case 6: AS(uint8_t, @"%u")
    case 7: AS(uint16_t, @"%u")
    case 8: AS(uint32_t, @"%u")
    case 10: { double v; memcpy(&v, b, 8); put(o, [@(v) stringValue]); break; }
    case 11: { float v; memcpy(&v, b, 4); put(o, [@(v) stringValue]); break; }
    case 12: put(o, *b & 1 ? @"true" : @"false"); break;
    default: return NO;
    }
    return YES;
}
static BOOL wellKnown(Out *o, Bytes b, uint64_t type) {      // of the system, and better told in their own way than by their fields
    Name n = nameOf((const void *)type, true);
    if (!n.at || n.length > 40) return NO;
    char s[48] = "";
    memcpy(s, n.at, n.length);
    double v;
    if (!strcmp(s, "Swift.String") || !strcmp(s, "Swift.Character")) string(o, b, 0, UINT64_MAX);
    else if (!strcmp(s, "Swift.Substring")) { uint64_t at[2]; memcpy(at, b, 16); string(o, b + 16, at[0] >> 16, at[1] >> 16); }
    else if (!strcmp(s, "__C.NSDecimal")) { NSDecimal d; memcpy(&d, b, sizeof d); put(o, NSDecimalString(&d, nil)); }
    else if (!strcmp(s, "CoreGraphics.CGFloat") || !strcmp(s, "CoreFoundation.CGFloat")) { memcpy(&v, b, 8); put(o, [@(v) stringValue]); }
    else if (!strcmp(s, "Foundation.Date")) {
        memcpy(&v, b, 8);
        struct tm t;
        time_t at = (time_t)(v + NSTimeIntervalSince1970);
        char as[40] = "";
        if (!(fabs(v) < 1e11) || !gmtime_r(&at, &t)) return NO;
        strftime(as, sizeof as, "%Y-%m-%d %H:%M:%S UTC", &t);
        put(o, @(as));
    } else if (!strcmp(s, "Foundation.UUID")) put(o, [[NSUUID alloc] initWithUUIDBytes:b].UUIDString);
    else if (!strcmp(s, "Foundation.Data")) {
        uint64_t w[2];
        int32_t from, to;
        memcpy(w, b, 16);
        memcpy(&from, b, 4);
        memcpy(&to, b + 4, 4);
        if (w[1] >> 62 == 2) put(o, @"Data");
        else [o->to appendFormat:@"%lld bytes", w[1] >> 62 == 3 ? 0ll : w[1] >> 62 ? (long long)to - from : (long long)b[14]];
    } else return NO;
    return YES;
}

static void value(Out *o, Bytes b, uint64_t type, int deep) {
    uint64_t k = word(type), w = 0, made;
    Shape s;
    if (full(o)) { put(o, @"..."); return; }
    if (!known(type) || !shapeOf(type, &s)) { put(o, @"(cannot be read)"); return; }
    if (s.size >= 8) memcpy(&w, b, 8);
    if (isClass(type) || k == WRAPPED || k == FOREIGN) { object(o, w, deep); return; }
    switch (k) {
    case STRUCT:
        if (plain(o, b, type) || wellKnown(o, b, type)) return;
        made = word(type + 8);
        if (made == (uint64_t)arrayIs) { array(o, w & 0x0ffffffffffffff8ull, word(type + 16), deep); return; }
        if (made == (uint64_t)dictionaryIs) { table(o, w & 0x0ffffffffffffff8ull, word(type + 16), word(type + 24), deep); return; }
        if (made == (uint64_t)setIs) { table(o, w & 0x0ffffffffffffff8ull, word(type + 16), 0, deep); return; }
        putName(o, type);
        if (deep < DEEP) fields(o, b, 0, type, deep);
        return;
    case ENUM: case OPTIONAL: oneOf(o, b, type, deep); return;
    case TUPLE: {
        uint64_t n = word(type + 8);
        put(o, n ? @"(" : @"()");
        for (uint64_t i = 0; i < n && i < 32; i++) {
            if (i) put(o, @", ");
            value(o, b + word(type + 24 + i * 16 + 8), word(type + 24 + i * 16), deep);
        }
        if (n) put(o, @")");
        return;
    }
    case FUNCTION: put(o, @"(a function)"); return;
    case EXISTENTIAL: anything(o, b, type, deep); return;
    case METATYPE: case EXISTENTIAL_METATYPE: if (s.size >= 8 && known(w)) putName(o, w); else put(o, @"(a type)"); return;
    case OPAQUE: if (s.size == 8) [o->to appendFormat:@"0x%llx", w]; else put(o, @"(memory)"); return;
    }
    putName(o, type);
}

// The value at AT, which is memory of the app, or a copy of a register
NSString *fl_value_told(const void *at, const void *type) {
    if (!ready() || !type) return nil;
    NSMutableString *s = [NSMutableString new];
    Out o = {.to = s};
    valueAt(&o, (uint64_t)at, (uint64_t)type, 0);
    return s;
}
NSString *fl_object_told(const void *at) {
    if (!ready()) return nil;
    NSMutableString *s = [NSMutableString new];
    Out o = {.to = s};
    object(&o, (uint64_t)at, 0);
    return s;
}
uint64_t fl_value_size(const void *type) { Shape s; return known((uint64_t)type) && shapeOf((uint64_t)type, &s) ? s.size : UINT64_MAX; }
