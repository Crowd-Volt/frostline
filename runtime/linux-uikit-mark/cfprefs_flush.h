// Make the device's cfprefsd write its preferences when asked. cfprefsd keeps a changed preference in memory until its next 10 s
// tick, and its SIGTERM flush never runs here (MEASURED: a SIGTERMed cfprefsd neither wrote nor exited), so a `down` lost what
// the app had set since the tick. Included by uikit_mark.c: its dylib is already in every job DisplayHost spawns, and this part
// does nothing outside cfprefsd.
//
// One thread blocks in read() on the FIFO /frames/frostline-cfprefs-flush, so an idle device wakes nobody. A request is a line of
// 16 hex digits. When every changed preference file is written the thread creates /frames/frostline-cfprefs-flushed-<those
// digits>; when it cannot write (it never saw the synchronizer, or had no memory), frostline-cfprefs-unflushed-<those digits>.
// The host side is canon/go/adapters/hostfacts/prefsflush_linux.go. Any process of the device can write the FIFO; all that does
// is write the device's own preferences sooner.
//
// By design (REVIEW-2034 P3) an answer is best effort, not proof: a process of the device's account can read a request off the
// FIFO and make the answer itself. All it gains is that its own device's recent preferences are lost, as without a flush.
//
// The writing is what the tick does. CoreFoundation's _CFPrefsSynchronizer keeps the changed sources in a set; its -synchronize
// is a direct method that nothing outside can send, so this does the tick's three steps for each source in the set, which are
// ordinary messages: -lockedSync: around -createDiskWrite, the returned block, -finishedNonRequestWriteWithResult:. It runs on
// the synchronizer's own queue, the tick's, so a tick that is still writing is finished first. The synchronizer's state is only
// read: the next tick finds those sources clean. The one hook is on -init, to know the instance.
//
// The Objective-C runtime and CoreFoundation are reached with dlsym, so the dylib links only libSystem. A runtime without one of
// these classes, methods or fields, or with one of another type (REVIEW-2034 P1), gets no FIFO, says so on cfprefsd's stderr,
// and the host finds no flusher. Only the runtime's own /usr/sbin/cfprefsd serves it, not any process of that name (P4).
#include <Block.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <stdint.h>
#include <os/lock.h>
#include <pthread.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define FL_PREFS_FIFO "/frames/frostline-cfprefs-flush"
#define FL_PREFS_DONE "/frames/frostline-cfprefs-flushed-"
#define FL_PREFS_NOT "/frames/frostline-cfprefs-unflushed-"
#define FL_PREFS_TOKEN 16
#define FL_PREFS_ANSWERS 8   // answered per read, and answer files kept: the host sends one and removes its answer (P2)

typedef void *fl_id;
typedef void *fl_sel;
typedef void *(^fl_disk_write)(void);   // what -createDiskWrite returns: it writes the file and answers an error or NULL

static struct {
    void *(*msg)(void);                  // objc_msgSend, cast at each call
    void *(*pool_push)(void);
    void (*pool_pop)(void *);
    long (*set_count)(const void *);
    void (*set_values)(const void *, const void **);
    const void *(*retain)(const void *);
    void (*release)(const void *);
    fl_sel locked_sync, create_write, finished;
    ptrdiff_t queue, dirty, lock;        // the synchronizer's fields
    fl_id (*init)(fl_id, fl_sel);
    void *(*class_of)(fl_id);            // object_getClass
    void *synchronizer_class;
    fl_id synchronizer;
} fl_prefs;

static fl_id fl_prefs_init(fl_id self, fl_sel sel) {
    fl_id made = fl_prefs.init(self, sel);
    if (made && fl_prefs.class_of(made) == fl_prefs.synchronizer_class)
        __atomic_store_n(&fl_prefs.synchronizer, made, __ATOMIC_RELEASE);
    return made;
}

// The type encodings of the pinned runtime: a field or method of another type is not the one the flush was written against.
static int fl_prefs_typed(const char *found, const char *want) { return found && !strcmp(found, want); }

// Find everything the flush uses and hook -init. Runs in this dylib's initializer, before cfprefsd's main makes a synchronizer.
static int fl_prefs_bind(void) {
#define FL_SYMBOL(name, symbol) \
    __typeof__(name) found_##symbol = (__typeof__(name))dlsym(RTLD_DEFAULT, #symbol); \
    if (!found_##symbol) return 0; \
    name = found_##symbol
    void *(*get_class)(const char *);
    fl_sel (*selector)(const char *);
    void *(*instance_method)(void *, fl_sel);
    void *(*variable)(void *, const char *);
    ptrdiff_t (*offset)(void *);
    void *(*superclass)(void *);
    const char *(*ivar_type)(void *);
    const char *(*method_type)(void *);
    void *(*implementation)(void *);
    void *(*replace)(void *, void *);
    FL_SYMBOL(get_class, objc_getClass);
    FL_SYMBOL(selector, sel_registerName);
    FL_SYMBOL(instance_method, class_getInstanceMethod);
    FL_SYMBOL(variable, class_getInstanceVariable);
    FL_SYMBOL(offset, ivar_getOffset);
    FL_SYMBOL(superclass, class_getSuperclass);
    FL_SYMBOL(ivar_type, ivar_getTypeEncoding);
    FL_SYMBOL(method_type, method_getTypeEncoding);
    FL_SYMBOL(implementation, method_getImplementation);
    FL_SYMBOL(fl_prefs.class_of, object_getClass);
    FL_SYMBOL(replace, method_setImplementation);
    FL_SYMBOL(fl_prefs.msg, objc_msgSend);
    FL_SYMBOL(fl_prefs.pool_push, objc_autoreleasePoolPush);
    FL_SYMBOL(fl_prefs.pool_pop, objc_autoreleasePoolPop);
    FL_SYMBOL(fl_prefs.set_count, CFSetGetCount);
    FL_SYMBOL(fl_prefs.set_values, CFSetGetValues);
    FL_SYMBOL(fl_prefs.retain, CFRetain);
    FL_SYMBOL(fl_prefs.release, CFRelease);
#undef FL_SYMBOL
    void *synchronizer = get_class("_CFPrefsSynchronizer"), *source = get_class("CFPDSource");
    if (!synchronizer || !source) return 0;
    fl_prefs.locked_sync = selector("lockedSync:");
    fl_prefs.create_write = selector("createDiskWrite");
    fl_prefs.finished = selector("finishedNonRequestWriteWithResult:");
    void *locked_sync = instance_method(source, fl_prefs.locked_sync), *create = instance_method(source, fl_prefs.create_write),
         *finished = instance_method(source, fl_prefs.finished);
    if (!locked_sync || !create || !finished || !fl_prefs_typed(method_type(locked_sync), "v24@0:8@?16") ||
        !fl_prefs_typed(method_type(create), "@?16@0:8") || !fl_prefs_typed(method_type(finished), "v24@0:8^{__CFDictionary=}16"))
        return 0;
    void *queue = variable(synchronizer, "_synchQueue"), *dirty = variable(synchronizer, "_dirtySources"),
         *lock = variable(synchronizer, "_CFPrefsDirtySourcesLock"), *init = instance_method(synchronizer, selector("init")),
         *inherited = instance_method(superclass(synchronizer), selector("init"));
    if (!queue || !dirty || !lock || !init || !fl_prefs_typed(ivar_type(queue), "@\"NSObject<OS_dispatch_queue>\"") ||
        !fl_prefs_typed(ivar_type(dirty), "^{__CFSet=}") ||
        !fl_prefs_typed(ivar_type(lock), "{os_unfair_lock_s=\"_os_unfair_lock_opaque\"I}"))
        return 0;
    // an -init it only inherits is NSObject's: hooking that would take every object of cfprefsd for the synchronizer
    if (!fl_prefs_typed(method_type(init), "@16@0:8") || (inherited && implementation(init) == implementation(inherited))) return 0;
    fl_prefs.synchronizer_class = synchronizer;
    fl_prefs.queue = offset(queue);
    fl_prefs.dirty = offset(dirty);
    fl_prefs.lock = offset(lock);
    fl_prefs.init = (fl_id (*)(fl_id, fl_sel))replace(init, (void *)fl_prefs_init);
    return fl_prefs.init != NULL;
}

static void fl_prefs_write_source(fl_id source) {
    __block fl_disk_write write = NULL;
    ((void (*)(fl_id, fl_sel, dispatch_block_t))fl_prefs.msg)(source, fl_prefs.locked_sync, ^{
        write = ((fl_disk_write (*)(fl_id, fl_sel))fl_prefs.msg)(source, fl_prefs.create_write);
    });
    if (!write) return;   // nothing changed since its last write
    void *result = write();
    ((void (*)(fl_id, fl_sel, void *))fl_prefs.msg)(source, fl_prefs.finished, result);
    if (result) fl_prefs.release(result);
    _Block_release((const void *)write);
}

// On the synchronizer's queue: every source that is changed now. Returns 0 only when there was no memory for the list.
static void fl_prefs_write_all(void *ok) {
    char *synchronizer = (char *)fl_prefs.synchronizer;
    os_unfair_lock_t lock = (os_unfair_lock_t)(void *)(synchronizer + fl_prefs.lock);
    const void *dirty = *(const void **)(void *)(synchronizer + fl_prefs.dirty);
    void *pool = fl_prefs.pool_push();
    os_unfair_lock_lock(lock);
    long n = dirty ? fl_prefs.set_count(dirty) : 0;
    const void **sources = n > 0 ? malloc((size_t)n * sizeof(*sources)) : NULL;
    if (sources) {
        fl_prefs.set_values(dirty, sources);
        for (long i = 0; i < n; i++) fl_prefs.retain(sources[i]);
    }
    os_unfair_lock_unlock(lock);
    *(int *)ok = n <= 0 || sources != NULL;
    for (long i = 0; sources && i < n; i++) {
        fl_prefs_write_source((fl_id)sources[i]);
        fl_prefs.release(sources[i]);
    }
    free(sources);
    fl_prefs.pool_pop(pool);
}

static int fl_prefs_synchronize(void) {
    char *synchronizer = (char *)__atomic_load_n(&fl_prefs.synchronizer, __ATOMIC_ACQUIRE);
    if (!synchronizer) return 0;   // never seen: none made yet, or made before the hook; either way nothing was written (P5)
    dispatch_queue_t queue = *(dispatch_queue_t *)(void *)(synchronizer + fl_prefs.queue);
    int ok = 0;
    if (queue) dispatch_sync_f(queue, &ok, fl_prefs_write_all);
    return ok;
}

static int fl_prefs_token(const char *line, size_t n) {
    if (n != FL_PREFS_TOKEN) return 0;
    for (size_t i = 0; i < n; i++)
        if (!((line[i] >= '0' && line[i] <= '9') || (line[i] >= 'a' && line[i] <= 'f'))) return 0;
    return 1;
}

// One answer file for TOKEN. Only the last FL_PREFS_ANSWERS stay: the oldest goes first, so a flood, or a host that gave up,
// never fills frames/. Called by the one thread.
static void fl_prefs_answer(int written, const char *token) {
    static char kept[FL_PREFS_ANSWERS][sizeof(FL_PREFS_NOT) + FL_PREFS_TOKEN];
    static unsigned next;
    char *path = kept[next++ % FL_PREFS_ANSWERS];
    if (*path) unlink(path);
    snprintf(path, sizeof(kept[0]), "%s%.*s", written ? FL_PREFS_DONE : FL_PREFS_NOT, FL_PREFS_TOKEN, token);
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd >= 0) close(fd);
    else *path = 0;   // not ours to remove
}

static void *fl_prefs_main(void *arg) {
    int fd = (int)(intptr_t)arg;
    char buf[512];
    size_t len = 0;
    for (;;) {
        ssize_t got = read(fd, buf + len, sizeof(buf) - len);
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0) break;   // we hold a write end, so this is an error, not the end: stop rather than spin
        len += (size_t)got;
        // one synchronize answers every request that had arrived before it started
        int written = -1, answered = 0;
        size_t start = 0;
        for (size_t i = 0; i < len; i++) {
            if (buf[i] != '\n') continue;
            if (answered < FL_PREFS_ANSWERS && fl_prefs_token(buf + start, i - start)) {
                if (written < 0) written = fl_prefs_synchronize();
                fl_prefs_answer(written, buf + start);
                answered++;
            }
            start = i + 1;
        }
        len -= start;
        memmove(buf, buf + start, len);
        if (len == sizeof(buf)) len = 0;   // a line no request has: drop it
    }
    close(fd);
    return NULL;
}

static void frostline_cfprefs_flush_init(void) {
    const char *name = getprogname();
    if (!name || strcmp(name, "cfprefsd")) return;
    static const char daemon[] = "/usr/sbin/cfprefsd";
    char path[1024];
    uint32_t size = sizeof(path);
    if (_NSGetExecutablePath(path, &size) || strlen(path) < strlen(daemon) || strcmp(path + strlen(path) - strlen(daemon), daemon))
        return;
    if (!fl_prefs_bind()) {
        fprintf(stderr, "frostline-cfprefs-flush: this runtime's preference classes are not the ones it knows; no flush on request\n");
        return;
    }
    unlink(FL_PREFS_FIFO);   // an earlier cfprefsd of this device
    if (mkfifo(FL_PREFS_FIFO, 0600)) return;
    int fd = open(FL_PREFS_FIFO, O_RDWR | O_CLOEXEC);   // read and write: a read waits for a request instead of ending
    pthread_t thread;
    if (fd < 0 || pthread_create(&thread, NULL, fl_prefs_main, (void *)(intptr_t)fd)) {
        if (fd >= 0) close(fd);
        unlink(FL_PREFS_FIFO);
        return;
    }
    pthread_detach(thread);
}
