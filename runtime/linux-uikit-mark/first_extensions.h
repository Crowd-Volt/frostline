/* The first share sheet waits until iOS's sharing service knows the apps' extensions.
 *
 * On iOS 27 sharingd keeps the share extensions in a list of its own that a task fills from the moment sharingd starts, and makes a sheet's rows from
 * what is in that list then (READ in Sharing of 24B8117, SFApplicationExtensionsCache). A real phone starts sharingd with the phone, so the list is long
 * there. A phone here starts it for the first sheet, because it holds more than 200 MB. MEASURED: the rows were made 70 ms after sharingd's start of that
 * task and the extensions were in the list about 400 ms after it, so the first sheet had no app's extension, and the second had them all.
 *
 * The two questions a sheet asks that list are worked on one after the other in a queue of the list's own. With the first of them a wait goes into that
 * queue ahead of it, until the first extensions are in the list. Nobody else is held up, and the order stays iOS's: a question that came only after the
 * extensions would stand behind the 25 kinds of things iOS then works out ahead of time (MEASURED: 1.3 s). The list has all of the phone's extensions,
 * iOS's own too, so an app without any waits no longer than the others. There is one wait in the life of sharingd. It ends with the extensions, or at the
 * limit, after which the sheet opens as it did before and a line says so. run.py gives the limit (LINUX_DISPLAY_FIRST_EXTENSIONS_MS) on an iOS with a
 * library cache of its own only; iOS 26.5 makes the rows another way and gets nothing of this.
 *
 * The list is a Swift dictionary behind a lock, both fields of the object, as the queue is: the number of entries stands 16 bytes into the dictionary, the
 * lock's word 16 bytes into the lock. An iOS whose object has no such fields keeps its own way, and a line says so. Host test: test_share_sheet_first.py. */
#include <os/lock.h>
#include <time.h>

typedef void *(*fl_fe_method)(void *self, void *selector, void *attributes, void *more);
static fl_fe_method fl_fe_answer, fl_fe_prepare;
static long fl_fe_list, fl_fe_lock, fl_fe_queue, fl_fe_limit_ms;
static pthread_mutex_t fl_fe_once = PTHREAD_MUTEX_INITIALIZER;
static int fl_fe_asked;

static uint64_t fl_fe_now_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000 + (uint64_t)t.tv_nsec / 1000000; }

static long fl_fe_known(void *cache) {
    char *self = cache, *lock = *(char **)(void *)(self + fl_fe_lock);
    if (!lock) return 0;
    os_unfair_lock_lock((os_unfair_lock_t)(void *)(lock + 16));
    char *list = *(char **)(void *)(self + fl_fe_list);
    long count = list ? *(long *)(void *)(list + 16) : 0;
    os_unfair_lock_unlock((os_unfair_lock_t)(void *)(lock + 16));
    return count;
}

static void fl_fe_wait(void *self) {
    uint64_t since = fl_fe_now_ms(), waited = 0;
    long known;
    while (!(known = fl_fe_known(self)) && (waited = fl_fe_now_ms() - since) < (uint64_t)fl_fe_limit_ms) usleep(5000);
    if (known) fprintf(stderr, "frostline-first-extensions known=%ld waited_ms=%llu\n", known, (unsigned long long)waited);
    else fprintf(stderr, "frostline-first-extensions LIMIT waited_ms=%llu: iOS named no extension in time, the first share sheet may miss the app's own\n", (unsigned long long)waited);
}

static void fl_fe_ahead(void *self) {
    pthread_mutex_lock(&fl_fe_once);   /* a second question at the same moment goes on once the wait is in the queue */
    void *queue = fl_fe_asked ? NULL : *(void **)(void *)((char *)self + fl_fe_queue);
    fl_fe_asked = 1;
    if (queue) dispatch_async_f((dispatch_queue_t)queue, self, fl_fe_wait);   /* self: the one list of this process, there until it ends */
    pthread_mutex_unlock(&fl_fe_once);
}

static void *fl_fe_answer_after(void *self, void *selector, void *attributes, void *dump) { fl_fe_ahead(self); return fl_fe_answer(self, selector, attributes, dump); }
static void *fl_fe_prepare_after(void *self, void *selector, void *attributes, void *more) { fl_fe_ahead(self); return fl_fe_prepare(self, selector, attributes, more); }

static void frostline_first_extensions_init(void) {
    const char *limit = getenv("LINUX_DISPLAY_FIRST_EXTENSIONS_MS"), *program = getprogname();
    if (!limit || !program || strcmp(program, "sharingd") || (fl_fe_limit_ms = atol(limit)) <= 0) return;
    void *(*class_named)(const char *) = (void *(*)(const char *))dlsym(RTLD_DEFAULT, "objc_getClass");
    void *(*selector)(const char *) = (void *(*)(const char *))dlsym(RTLD_DEFAULT, "sel_registerName");
    void *(*method)(void *, void *) = (void *(*)(void *, void *))dlsym(RTLD_DEFAULT, "class_getInstanceMethod");
    void *(*replace)(void *, void *) = (void *(*)(void *, void *))dlsym(RTLD_DEFAULT, "method_setImplementation");
    void *(*implementation)(void *) = (void *(*)(void *))dlsym(RTLD_DEFAULT, "method_getImplementation");
    void *(*field)(void *, const char *) = (void *(*)(void *, const char *))dlsym(RTLD_DEFAULT, "class_getInstanceVariable");
    long (*offset)(void *) = (long (*)(void *))dlsym(RTLD_DEFAULT, "ivar_getOffset");
    void *cache = class_named && selector && method && replace && implementation && field && offset ? class_named("SFApplicationExtensionsCache") : NULL;
    void *list = cache ? field(cache, "cachedExtensionIdentitiesByIdentifier") : NULL, *lock = cache ? field(cache, "cachedExtensionIdentitiesLock") : NULL,
         *queue = cache ? field(cache, "queue") : NULL;
    void *answer = cache ? method(cache, selector("extensionsResultWithMatchingAttributes:testingReferenceDataDump:")) : NULL;
    void *prepare = cache ? method(cache, selector("primeExtensionsResultWithMatchingAttributes:")) : NULL;
    if (!list || !lock || !queue || !answer || !prepare) {
        fprintf(stderr, "frostline-first-extensions: this iOS keeps its extensions another way; the first share sheet may miss the app's own\n");
        return;
    }
    fl_fe_list = offset(list); fl_fe_lock = offset(lock); fl_fe_queue = offset(queue);
    fl_fe_answer = (fl_fe_method)implementation(answer); fl_fe_prepare = (fl_fe_method)implementation(prepare);
    replace(answer, (void *)(uintptr_t)fl_fe_answer_after); replace(prepare, (void *)(uintptr_t)fl_fe_prepare_after);
}
