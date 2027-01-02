/* cpu_profile.m: which functions of the app use the CPU, and what holds its main thread up (`frostline device profile`; d.device.profile).
 *
 * On and off. Nothing here runs until somebody asks: no thread, no observer of the run loop, no memory. The host asks through the app's text
 * channel (text_input.m, "profile-…"): start, stop, and the stop's answer is the whole result.
 *
 * Looking. One thread of ours wakes some tens of times a second, never evenly (an even step would always meet the same part of a picture). It asks
 * Linux which threads of this process run at that moment, stops each for some microseconds, notes where it is and who called it (the chain of frame
 * pointers, read only inside that thread's own stack) and lets it go on. Between stop and go there is no lock, no allocation and no Objective-C: the
 * stopped thread may hold any of them. Its stack is read through Linux (process_vm_readv on ourselves), never by following the pointer: a thread that
 * is ending has given its stack back, and a frame pointer may be a number of another kind. What is not there ends the chain. Names are
 * looked up after the end. How much CPU time each thread had is Linux's own count; the looks only divide it among the thread's functions.
 *
 * Times and waits are the machine's, by raw Linux calls: the app's own clock can be slowed, moved or stand still.
 *
 * Stalls. Two marks in the main run loop, one first and one last, say since when it has been busy. When that is longer than STALL_MS it is noted, and
 * from HELD_MS on the main thread is looked at even when it does not run: then it waits for something, and the callers say for what.
 *
 * Not seen: other processes (web views, extensions, the display service), and why a thread that waits is woken. */
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

enum {
    DEEP = 256,          // callers of one look
    KNOWN = 1024,        // threads
    AT_ONCE = 4,         // threads looked at in one go; of more that run, these many by chance
    PIECE = 4096,        // bytes of a stack read at once
    ROOM = 6 << 20,      // numbers of 8 bytes for all looks: 48 MB of address space, used only as far as they are written
    STALL_MS = 100, HELD_MS = 50, STALLS = 256,
    STACKS = 6000,       // different stacks in the answer
    LONGEST_S = 600,     // a profile nobody ends ends by itself
};
#define HELD (1ull << 63)     // in a look: the thread did not run, it held the main loop up
#define LINK (1ull << 63)     // in a place: the link register, which is the caller only when the function has not saved it yet
#define ADDRESS ((1ull << 47) - 1)     // of a pointer, the bits that are its place: the rest is a signature

// ---------- Linux, without the app's libraries
enum { L_OPENAT = 56, L_CLOSE = 57, L_GETDENTS64 = 61, L_PREAD64 = 67, L_NANOSLEEP = 101, L_CLOCK_GETTIME = 113, L_GETPID = 172, L_GETTID = 178, L_PROCESS_VM_READV = 270 };
static long linux_call(long number, long a, long b, long c, long d) {
    register long x8 __asm__("x8") = number;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory", "cc");
    return x0;
}
/* LENGTH bytes at FROM, wherever that is: how many could be read, or less than 0. Nothing faults. */
static long read_here(long pid, uintptr_t from, void *into, size_t length) {
    struct { uintptr_t base; size_t length; } here = {(uintptr_t)into, length}, there = {from, length};
    register long x8 __asm__("x8") = L_PROCESS_VM_READV;
    register long x0 __asm__("x0") = pid;
    register long x1 __asm__("x1") = (long)&here;
    register long x2 __asm__("x2") = 1;
    register long x3 __asm__("x3") = (long)&there;
    register long x4 __asm__("x4") = 1;
    register long x5 __asm__("x5") = 0;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5) : "memory", "cc");
    return x0;
}
typedef struct { int64_t s, ns; } LinuxTime;
static double host_ms(void) {
    LinuxTime t = {0};
    linux_call(L_CLOCK_GETTIME, 1, (long)&t, 0, 0);
    return t.s * 1e3 + t.ns / 1e6;
}
static double cpu_ms(void) {
    LinuxTime t = {0};
    linux_call(L_CLOCK_GETTIME, 2 /* CLOCK_PROCESS_CPUTIME_ID */, (long)&t, 0, 0);
    return t.s * 1e3 + t.ns / 1e6;
}
static void host_sleep(double ms) {
    if (ms <= 0) return;
    LinuxTime t = {(int64_t)(ms / 1e3), (int64_t)((ms - (int64_t)(ms / 1e3) * 1e3) * 1e6)};
    linux_call(L_NANOSLEEP, (long)&t, 0, 0, 0);
}
static int open_read(const char *path) { return (int)linux_call(L_OPENAT, -100, (long)path, 02000000 /* O_CLOEXEC */, 0); }

// ---------- the app's threads, as Linux and as Mach know them: a thread's pthread number is its Linux number
typedef struct {
    uint64_t tid;
    mach_port_t port;
    uintptr_t low, high;
} Thread;
typedef struct {
    uint64_t tid;
    int stat, sched;
    uint64_t first, last;    // ns of CPU time
    BOOL here;
} Counted;
static Thread known[KNOWN];
static int many;
static Counted counted[KNOWN];
static int counts;

static void learn(void) {
    thread_act_array_t all;
    mach_msg_type_number_t n = 0;
    if (task_threads(mach_task_self(), &all, &n)) return;
    for (int i = 0; i < many; i++) mach_port_deallocate(mach_task_self(), known[i].port);
    many = 0;
    for (mach_msg_type_number_t i = 0; i < n; i++) {
        pthread_t p = pthread_from_mach_thread_np(all[i]);
        uint64_t id = 0;
        if (!p || many == KNOWN || pthread_threadid_np(p, &id)) {
            mach_port_deallocate(mach_task_self(), all[i]);
            continue;
        }
        uintptr_t top = (uintptr_t)pthread_get_stackaddr_np(p);
        known[many++] = (Thread){id, all[i], top - pthread_get_stacksize_np(p), top};
    }
    vm_deallocate(mach_task_self(), (vm_address_t)all, n * sizeof *all);
}
static Thread *find(uint64_t tid) {
    for (int i = 0; i < many; i++)
        if (known[i].tid == tid) return &known[i];
    return NULL;
}

static uint64_t cpu_ns(Counted *c) {
    char b[96] = {0};
    return linux_call(L_PREAD64, c->sched, (long)b, sizeof b - 1, 0) > 0 ? strtoull(b, NULL, 10) : c->last;
}
/* which threads there are; a new one is counted from now on */
static void count_threads(void) {
    char b[8192];
    for (int i = 0; i < counts; i++) counted[i].here = NO;
    int dir = open_read("/proc/self/task");
    if (dir < 0) return;
    for (long n; (n = linux_call(L_GETDENTS64, dir, (long)b, sizeof b, 0)) > 0;) {
        for (long at = 0; at < n;) {
            uint16_t size = *(uint16_t *)(b + at + 16);
            uint64_t tid = strtoull(b + at + 19, NULL, 10);
            at += size;
            if (!tid) continue;
            int i = 0;
            while (i < counts && counted[i].tid != tid) i++;
            if (i < counts) { counted[i].here = YES; continue; }
            if (counts == KNOWN) {      // the place of the one that ended with the least
                for (int k = i = 0; k < counts; k++)
                    if (counted[k].stat < 0 && (counted[i].stat >= 0 || counted[k].last - counted[k].first < counted[i].last - counted[i].first)) i = k;
                if (counted[i].stat >= 0) continue;
            }
            char path[64];
            Counted c = {.tid = tid, .here = YES};
            snprintf(path, sizeof path, "/proc/self/task/%llu/stat", tid);
            c.stat = open_read(path);
            snprintf(path, sizeof path, "/proc/self/task/%llu/schedstat", tid);
            c.sched = open_read(path);
            if (c.stat < 0 || c.sched < 0) {
                if (c.stat >= 0) linux_call(L_CLOSE, c.stat, 0, 0, 0);
                if (c.sched >= 0) linux_call(L_CLOSE, c.sched, 0, 0, 0);
                continue;
            }
            c.first = c.last = cpu_ns(&c);
            counted[i] = c;
            if (i == counts) counts++;
        }
    }
    linux_call(L_CLOSE, dir, 0, 0, 0);
    for (int i = 0; i < counts; i++) {
        if (counted[i].here || counted[i].stat < 0) continue;     // it has ended: its count stays as it was last read
        linux_call(L_CLOSE, counted[i].stat, 0, 0, 0);
        linux_call(L_CLOSE, counted[i].sched, 0, 0, 0);
        counted[i].stat = counted[i].sched = -1;
    }
}
static BOOL runs(const Counted *c) {
    char b[256] = {0};
    if (c->stat < 0 || linux_call(L_PREAD64, c->stat, (long)b, sizeof b - 1, 0) <= 0) return NO;
    const char *end = strrchr(b, ')');
    return end && end[1] == ' ' && end[2] == 'R';
}

// ---------- the book of looks: when (ms since the start, in tenths), which thread, how many places, the places
static uint64_t *book;
static size_t at;
static _Atomic int going;            // 0 nothing, 1 it looks, 2 it is to end, 3 it has ended
static double began, ended, spent, longest;
static long ticks, looks, missed;
static double cpu_began, cpu_ended;      // ms of CPU time of the whole app, threads that came and went with it
static uint64_t main_id, own_id;
static long own_pid;
static double rate, limit_s;

static _Atomic double busy;          // since when the main loop has been busy, 0: it waits
static struct { double from, ms; } stall[STALLS];
static _Atomic int stalls;
static CFRunLoopObserverRef marks[2];

static CFRunLoopObserverRef mark(CFRunLoopActivity when, CFIndex order) {
    return CFRunLoopObserverCreateWithHandler(NULL, when, true, order, ^(CFRunLoopObserverRef o, CFRunLoopActivity a) {
        (void)o;
        if (a == kCFRunLoopAfterWaiting) { busy = host_ms(); return; }
        double since = busy, ms = since ? host_ms() - since : 0;
        if (ms >= STALL_MS && stalls < STALLS) {
            stall[stalls].from = since;
            stall[stalls].ms = ms;
            stalls++;
        }
        busy = 0;
    });
}

static void unmark(void) {
    for (int i = 0; i < 2; i++) {
        if (!marks[i]) continue;
        CFRunLoopObserverInvalidate(marks[i]);
        CFRelease(marks[i]);
        marks[i] = NULL;
    }
}

/* between stop and go: no lock, no allocation, no Objective-C */
static BOOL look_at(Thread *t, double when, uint64_t how) {
    if (at + 3 + DEEP + 2 > ROOM) return NO;
    if (thread_suspend(t->port)) { t->tid = 0; return NO; }      // it has ended, and Linux may give its number to another
    arm_thread_state64_t s;
    mach_msg_type_number_t m = ARM_THREAD_STATE64_COUNT;
    kern_return_t bad = thread_get_state(t->port, ARM_THREAD_STATE64, (thread_state_t)&s, &m);
    uint64_t *w = book + at + 3;
    int n = 0;
    if (!bad) {
        w[n++] = __darwin_arm_thread_state64_get_pc(s);
        w[n++] = __darwin_arm_thread_state64_get_lr(s) | LINK;
        uintptr_t f = __darwin_arm_thread_state64_get_fp(s), low = MAX(t->low, __darwin_arm_thread_state64_get_sp(s)), have = 0;
        static uint64_t piece[PIECE / 8];      // of the stack, to the end of one page: a page is there or it is not
        for (; n < DEEP && f >= low && f + 16 <= t->high && !(f & 7);) {
            uintptr_t page = f & ~(uintptr_t)(PIECE - 1);
            uint64_t pair[2];
            if (f + 16 > page + PIECE) {
                if (read_here(own_pid, f, pair, 16) != 16) break;
            } else {
                long rest = (long)(page + PIECE - f);
                if (page != have && read_here(own_pid, f, (char *)piece + (f - page), rest) != rest) break;
                have = page;      // the chain goes up: what lies below f is not asked for
                memcpy(pair, (char *)piece + (f - page), 16);
            }
            if (!pair[1]) break;
            w[n++] = pair[1] & ADDRESS;
            if (pair[0] <= f) break;
            f = pair[0];
        }
    }
    thread_resume(t->port);
    if (bad) return NO;
    book[at] = (uint64_t)(when * 10);
    book[at + 1] = t->tid | how;
    book[at + 2] = n;
    at += 3 + n;
    return YES;
}

static void *sampler(void *unused) {
    (void)unused;
    pthread_setname_np("frostline-profile");
    pthread_threadid_np(NULL, &own_id);
    own_pid = linux_call(L_GETPID, 0, 0, 0, 0);
    learn();
    count_threads();
    began = host_ms();
    cpu_began = cpu_ms();
    double threads_at = began;
    while (going == 1) {
        double a = host_ms();
        if ((a - began) / 1e3 >= limit_s) break;
        if (a - threads_at > 250 || ticks < 3) {
            count_threads();
            for (int i = 0; i < counts; i++)
                if (counted[i].sched >= 0) counted[i].last = cpu_ns(&counted[i]);
            threads_at = a;
        }
        uint64_t now[KNOWN];
        int n = 0;
        for (int i = 0; i < counts; i++)
            if (counted[i].tid != own_id && runs(&counted[i])) now[n++] = counted[i].tid;
        for (int i = 0; i < AT_ONCE && n > AT_ONCE; i++) {      // some of them by chance, each as likely as the others
            int k = i + (int)arc4random_uniform((uint32_t)(n - i));
            uint64_t x = now[i];
            now[i] = now[k];
            now[k] = x;
        }
        if (n > AT_ONCE) n = AT_ONCE;
        double first = host_ms(), since = busy;
        BOOL main_ran = NO;
        for (int i = 0; i < n; i++) {
            main_ran |= now[i] == main_id;
            Thread *t = find(now[i]);
            if (!t) { learn(); t = find(now[i]); }
            double stop = host_ms();
            if (t && look_at(t, first - began, 0)) looks++; else missed++;
            stop = host_ms() - stop;
            spent += stop;
            if (stop > longest) longest = stop;
        }
        if (since && !main_ran && first - since > HELD_MS) {
            Thread *t = find(main_id);
            if (t) look_at(t, first - began, HELD);
        }
        ticks++;
        host_sleep((.5 + arc4random_uniform(1000) / 1e3) * 1e3 / rate - (host_ms() - a));
    }
    for (int i = 0; i < counts; i++)
        if (counted[i].sched >= 0) counted[i].last = cpu_ns(&counted[i]);
    ended = host_ms();
    cpu_ended = cpu_ms();
    going = 3;
    return NULL;
}

// ---------- names, after the end
/* where the function that holds P begins, from the image's own list (it is there in a stripped program too); 0 without one */
typedef struct { const struct mach_header_64 *header; uint64_t size; const uint8_t *starts; uint32_t length; } Image;
static Image image_of(const struct mach_header_64 *h) {
    Image out = {h, 0, NULL, 0};
    uint64_t text = 0, link = 0, link_file = 0;
    const struct linkedit_data_command *list = NULL;
    const struct load_command *c = (const void *)(h + 1);
    for (uint32_t i = 0; i < h->ncmds; i++, c = (const void *)((const char *)c + c->cmdsize)) {
        if (c->cmd == LC_SEGMENT_64) {
            const struct segment_command_64 *s = (const void *)c;
            if (!strcmp(s->segname, "__TEXT")) { text = s->vmaddr; out.size = s->vmsize; }
            if (!strcmp(s->segname, "__LINKEDIT")) { link = s->vmaddr; link_file = s->fileoff; }
        }
        if (c->cmd == LC_FUNCTION_STARTS) list = (const void *)c;
    }
    if (list && link) {
        out.starts = (const uint8_t *)((uintptr_t)h - text + link - link_file + list->dataoff);
        out.length = list->datasize;
    }
    return out;
}
static uint64_t begins(const Image *g, uint64_t p) {
    uint64_t place = (uint64_t)g->header, best = 0;
    for (uint32_t i = 0; i < g->length;) {
        uint64_t step = 0;
        int shift = 0;
        uint8_t b;
        do { b = g->starts[i++]; step |= (uint64_t)(b & 0x7f) << shift; shift += 7; } while (b & 0x80 && i < g->length && shift < 63);
        if (!step) break;
        place += step;
        if (place > p) break;
        best = place;
    }
    return best;
}
NSString *fl_plain_name(const char *symbol) {
    static char *(*demangle)(const char *, size_t, char *, size_t *, uint32_t);
    static dispatch_once_t once;
    dispatch_once(&once, ^{ demangle = dlsym(RTLD_DEFAULT, "swift_demangle"); });
    char *swift = demangle && (!strncmp(symbol, "$s", 2) || !strncmp(symbol, "$S", 2) || !strncmp(symbol, "_T", 2)) ? demangle(symbol, strlen(symbol), NULL, NULL, 0) : NULL;
    NSString *name = @(swift ?: symbol);
    free(swift);
    return name ?: @"?";
}

/* the same for app_memory.m, one address at a time */
NSString *fl_function_name(uint64_t p, BOOL *apps) {
    Dl_info d = {0};
    if (!dladdr((void *)p, &d) || !d.dli_fbase) return @"?";
    *apps = [@(d.dli_fname ?: "") hasPrefix:NSBundle.mainBundle.bundlePath];
    Image g = image_of(d.dli_fbase);
    uint64_t real = begins(&g, p);
    if (real && real != (uint64_t)d.dli_saddr) return [NSString stringWithFormat:@"function at 0x%llx", real - (uint64_t)d.dli_fbase];
    return d.dli_sname ? fl_plain_name(d.dli_sname) : @"?";
}

/* the function that holds an address: its number in the answer's list */
static NSMutableArray *functions, *libraries;
static NSMutableDictionary<NSNumber *, NSNumber *> *number_of_place, *number_of_function;
static NSMutableDictionary<NSNumber *, NSNumber *> *number_of_image;
static NSNumber *function_at(uint64_t p) {
    NSNumber *known_one = number_of_place[@(p)];
    if (known_one) return known_one;
    Dl_info d = {0};
    if (!dladdr((void *)p, &d)) d = (Dl_info){0};
    const struct mach_header_64 *h = d.dli_fbase;
    NSNumber *library = @-1;
    uint64_t start = (uint64_t)d.dli_saddr;
    NSString *name = d.dli_sname ? fl_plain_name(d.dli_sname) : nil;
    if (h && h->magic == MH_MAGIC_64) {
        NSString *path = @(d.dli_fname ?: "?");
        BOOL apps = [path hasPrefix:NSBundle.mainBundle.bundlePath];
        library = number_of_image[@((uint64_t)h)];
        if (!library) {
            number_of_image[@((uint64_t)h)] = library = @(libraries.count);
            [libraries addObject:@[path.lastPathComponent ?: @"?", @(apps)]];
        }
        if (apps) {      // a program without its names still has the list of its functions: the nearest name before it would be another function's
            Image g = image_of(h);
            uint64_t real = begins(&g, p);
            if (real && real != start) {
                start = real;
                name = [NSString stringWithFormat:@"function at 0x%llx", real - (uint64_t)h];
            }
        }
    }
    if (!start) start = p;
    NSNumber *number = number_of_function[@(start)];
    if (!number) {
        number_of_function[@(start)] = number = @(functions.count);
        [functions addObject:@[name ?: @"?", library]];
    }
    return number_of_place[@(p)] = number;
}

static NSDictionary *result_of_book(void) {
    functions = [NSMutableArray new];
    libraries = [NSMutableArray new];
    number_of_place = [NSMutableDictionary new];
    number_of_function = [NSMutableDictionary new];
    number_of_image = [NSMutableDictionary new];
    NSMutableDictionary<NSArray *, NSMutableArray *> *same = [NSMutableDictionary new];      // [thread, held, the functions, innermost first] -> [how often, the first times]
    for (size_t i = 0; i + 2 < at; i += 3 + book[i + 2]) @autoreleasepool {
        uint64_t n = book[i + 2], *w = book + i + 3;
        if (!n) continue;
        NSMutableArray *stack = [NSMutableArray new];
        NSNumber *own = function_at(w[0]), *link = nil;
        for (uint64_t k = 2; k < n; k++) [stack addObject:function_at(w[k] - 1)];      // an address to come back to belongs to the call before it
        if (n > 1 && w[1] & ~LINK) link = function_at((w[1] & ADDRESS) - 1);
        if (link && ![link isEqual:own] && ![link isEqual:stack.firstObject]) [stack insertObject:link atIndex:0];
        [stack insertObject:own atIndex:0];
        BOOL held = (book[i + 1] & HELD) != 0;
        NSArray *key = @[@(book[i + 1] & ~HELD), @(held), stack];
        NSMutableArray *count = same[key] ?: (same[key] = [@[@0, [NSMutableArray new]] mutableCopy]);
        count[0] = @([count[0] longValue] + 1);
        if (book[i + 1] == main_id || held) [count[1] addObject:@(book[i] / 10.0)];      // when: for the stalls of the main thread
    }
    NSArray *order = [same.allKeys sortedArrayUsingComparator:^(NSArray *x, NSArray *y) { return [same[y][0] compare:same[x][0]]; }];
    NSMutableArray *stacks = [NSMutableArray new];
    long left = 0;
    for (NSArray *key in order) {
        if (stacks.count == STACKS) { left += [same[key][0] longValue]; continue; }
        [stacks addObject:@[key[0], key[1], key[2], same[key][0], same[key][1]]];
    }
    NSMutableDictionary *threads = [NSMutableDictionary new];
    learn();
    double cpu = cpu_ended - cpu_began;
    for (int i = 0; i < counts; i++) {
        uint64_t used = counted[i].last - counted[i].first;
        if (counted[i].tid == own_id) cpu -= used / 1e6;
        if (!used || counted[i].tid == own_id) continue;
        char name[64] = {0};
        Thread *t = find(counted[i].tid);
        pthread_t p = t ? pthread_from_mach_thread_np(t->port) : NULL;
        if (p) pthread_getname_np(p, name, sizeof name);
        threads[[NSString stringWithFormat:@"%llu", counted[i].tid]] = @[counted[i].tid == main_id ? @"main" : (@(name) ?: @""), @(used / 1e6)];
    }
    NSMutableArray *blocked = [NSMutableArray new];
    for (int i = 0; i < stalls; i++) [blocked addObject:@[@(stall[i].from - began), @(stall[i].ms)]];
    double since = busy;
    if (since && ended - since > STALL_MS) [blocked addObject:@[@(since - began), @(ended - since)]];
    NSDictionary *out = @{@"ms": @(ended - began), @"cpu_ms": @(MAX(cpu, 0)), @"ticks": @(ticks), @"looks": @(looks), @"missed": @(missed), @"spent_ms": @(spent), @"longest_ms": @(longest),
                          @"functions": functions, @"libraries": libraries, @"stacks": stacks, @"left_out": @(left), @"threads": threads,
                          @"main": [NSString stringWithFormat:@"%llu", main_id], @"stalls": blocked, @"full": at + 3 + DEEP + 2 > ROOM ? @YES : @NO, @"timed_out": (ended - began) / 1e3 >= limit_s ? @YES : @NO};
    functions = libraries = nil;
    number_of_place = number_of_function = number_of_image = nil;
    return out;
}

static void forget(void) {
    for (int i = 0; i < counts; i++) {
        if (counted[i].stat >= 0) linux_call(L_CLOSE, counted[i].stat, 0, 0, 0);
        if (counted[i].sched >= 0) linux_call(L_CLOSE, counted[i].sched, 0, 0, 0);
    }
    counts = 0;
    at = 0;
    ticks = looks = missed = 0;
    spent = longest = 0;
    stalls = 0;
    busy = 0;
    if (book) munmap(book, ROOM * sizeof *book);
    book = NULL;
}

/* The host's commands, off the main thread, which may be the very one that hangs; one at a time (the lock).
 *   profile-start RATE SECONDS    looks that many times a second, for so long at most
 *   profile-stop                  ends it; the answer is what was seen
 *   profile-status                whether it looks */
void fl_profile_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    static pthread_mutex_t one = PTHREAD_MUTEX_INITIALIZER;
    static pthread_t thread;
    pthread_mutex_lock(&one);
    result[@"status"] = @"ok";
    if ([verb isEqualToString:@"profile-start"]) {
        NSArray<NSString *> *w = [argument componentsSeparatedByString:@" "];
        uint64_t self_id = 0;
        pthread_threadid_np(NULL, &self_id);
        int main_state = -1;
        if (going == 1) {
            result[@"status"] = @"running";
        } else if (self_id != (uint64_t)linux_call(L_GETTID, 0, 0, 0, 0)) {
            result[@"status"] = @"threads-unknown";      // the numbers of Linux and of pthread differ: what runs could not be told
        } else {
            if (going == 3) { pthread_join(thread, NULL); going = 0; }
            unmark();      // of one that ended by itself and that nobody came for
            forget();
            rate = MIN(MAX(w[0].doubleValue, 1), 250);
            limit_s = MIN(MAX(w.count > 1 ? w[1].doubleValue : 0, 1), LONGEST_S);
            book = mmap(NULL, ROOM * sizeof *book, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
            char path[64];
            learn();
            main_id = many ? known[0].tid : 0;      // the kernel lists the threads in the order they came
            snprintf(path, sizeof path, "/proc/self/task/%llu/stat", main_id);
            main_state = open_read(path);
            if (main_state >= 0) linux_call(L_CLOSE, main_state, 0, 0, 0);
            if (book == MAP_FAILED) { book = NULL; result[@"status"] = @"no-memory"; }
            else if (main_state < 0) { forget(); result[@"status"] = @"threads-unknown"; }
            else {
                marks[0] = mark(kCFRunLoopAfterWaiting, LONG_MIN);
                marks[1] = mark(kCFRunLoopBeforeWaiting | kCFRunLoopExit, LONG_MAX);
                for (int i = 0; i < 2; i++) CFRunLoopAddObserver(CFRunLoopGetMain(), marks[i], kCFRunLoopCommonModes);
                going = 1;
                if (pthread_create(&thread, NULL, sampler, NULL)) { going = 0; forget(); result[@"status"] = @"no-thread"; }
            }
        }
    } else if (!going) {
        result[@"status"] = [verb isEqualToString:@"profile-status"] ? @"ok" : @"not-running";
        result[@"running"] = @NO;
    } else if ([verb isEqualToString:@"profile-stop"]) {
        int looking = 1;
        atomic_compare_exchange_strong(&going, &looking, 2);
        pthread_join(thread, NULL);
        [result addEntriesFromDictionary:result_of_book()];
        forget();
        going = 0;
    } else {
        result[@"running"] = going == 1 ? @YES : @NO;
    }
    if (going != 1) unmark();
    pthread_mutex_unlock(&one);
}
