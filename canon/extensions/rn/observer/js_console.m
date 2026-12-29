/* Frostline UI canon: JS console capture, embedded in LinuxUIObserver.dylib.
 *
 * The Metro inspector socket answers 500 here, so console output and LogBox errors
 * never leave the app. This sink writes them to /frames/frostline-js-console.log as
 * JSON lines, size-capped and rotating (one previous file kept as .log.1). Every
 * capture point is read-only and calls the original implementation.
 *
 *   rctlog          RCTAddLogFunction (React.framework): every JS console.warn/error
 *                   (nativeLoggingHook -> _RCTLogJavaScriptInternal) and native
 *                   RCTLogWarn/RCTLogError. Lower levels only when the text looks like
 *                   a promise rejection. Re-added if the app later replaces the
 *                   log function.
 *   js-error        -[RCTHost instance:didReceiveJSErrorStack:...]: the bridgeless
 *                   JsErrorHandler pipeline (RN$handleException), which carries every
 *                   "Uncaught (in promise, id: N)" with its parsed stack.
 *   soft-exception  -[RCTExceptionsManager reportSoftException:stack:exceptionId:] (the bridge-era entry).
 *   js-exception    -[RCTExceptionsManager reportException:] (L4-0170): React Native >= 0.83's TurboModule entry,
 *                   which production builds take for every handled error, including one an error boundary caught
 *                   (ExceptionsManager.handleException(e, false) -> NativeExceptionsManager.reportException). The
 *                   argument is JS::NativeExceptionsManager::ExceptionData &, a struct holding one NSDictionary.
 *                   When that method's type encoding is not the expected one, the two private methods it calls
 *                   (reportSoft:/reportFatal:stack:exceptionId:extraDataAsJSON:) are wrapped instead. Level 3
 *                   (error) or 4 (fatal), message, name, component stack and parsed JS stack. Not written again
 *                   when the same error already came through the RCTHost delegate (js-error) on this thread.
 *
 * Messages and raw stacks are redacted before they are written (bearer/JWT tokens, key=value secrets, long opaque
 * strings), so the log never holds what a request or an error message carried.
 *   http-failure    -[RCTHTTPRequestHandler URLSession:task:didCompleteWithError:] with a
 *                   non-nil error: URL, method, NSError domain/code. A JS "Network request
 *                   failed" carries no URL; this record is how a failure is attributed.
 */
#import <Foundation/Foundation.h>
#import <objc/runtime.h>

#include <dlfcn.h>
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/uio.h>
#include <unistd.h>

enum { JS_LOG_MAX_BYTES = 2 * 1024 * 1024, JS_ENTRY_MAX_BYTES = 16 * 1024, JS_STACK_MAX = 24 };
static const char *const JS_LOG = "/frames/frostline-js-console.log";
static const char *const JS_LOG_PREVIOUS = "/frames/frostline-js-console.log.1";

static dispatch_queue_t js_queue;
static int js_fd = -1;
static off_t js_bytes;
static _Atomic long js_entries, js_dropped;

static void js_open(void) {
    js_fd = open(JS_LOG, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    struct stat st;
    js_bytes = (js_fd >= 0 && fstat(js_fd, &st) == 0) ? st.st_size : 0;
}

/* Serial queue: one writer, rotation when the next entry would pass the cap. */
/* L4-0170: tokens never reach the log. Bearer/Basic credentials, JWTs, key=value pairs whose key names a secret, and
 * opaque runs of 40+ token characters (no '/', so file paths and bundle URLs stay readable). */
static NSArray<NSRegularExpression *> *js_redactors(void) {
    static NSArray *list;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        NSMutableArray *rx = [NSMutableArray array];
        for (NSString *pattern in @[@"(?i)\\b(bearer|basic)\\s+[A-Za-z0-9._~+/=-]{8,}",
                                    @"eyJ[A-Za-z0-9_-]{6,}\\.[A-Za-z0-9_-]{6,}\\.[A-Za-z0-9_-]*",
                                    @"(?i)((?:access|refresh|id|auth|session|csrf|api|secret|private)?[_-]?(?:token|key|secret|password|passwd|pwd|cookie|authorization|signature|sig)[\"']?\\s*[:=]\\s*[\"']?)[^\\s\"'&,;}]{4,}",
                                    @"[A-Za-z0-9+_=-]{40,}"]) {
            NSRegularExpression *r = [NSRegularExpression regularExpressionWithPattern:pattern options:0 error:NULL];
            if (r) [rx addObject:r];
        }
        list = rx;
    });
    return list;
}

static NSString *js_redact(NSString *text) {
    if (![text isKindOfClass:[NSString class]] || !text.length) return text;
    NSArray *rx = js_redactors();
    NSMutableString *out = [text mutableCopy];
    [rx[0] replaceMatchesInString:out options:0 range:NSMakeRange(0, out.length) withTemplate:@"$1 <redacted>"];
    [rx[1] replaceMatchesInString:out options:0 range:NSMakeRange(0, out.length) withTemplate:@"<redacted-jwt>"];
    [rx[2] replaceMatchesInString:out options:0 range:NSMakeRange(0, out.length) withTemplate:@"$1<redacted>"];
    [rx[3] replaceMatchesInString:out options:0 range:NSMakeRange(0, out.length) withTemplate:@"<redacted>"];
    return out;
}

static void js_write(NSDictionary *entry) {
    NSMutableDictionary *row = [entry mutableCopy];
    for (NSString *key in @[@"message", @"original_message", @"raw_stack", @"component_stack", @"url"])
        if ([row[key] isKindOfClass:[NSString class]]) row[key] = js_redact(row[key]);
    row[@"t"] = @([NSDate date].timeIntervalSince1970);
    row[@"seq"] = @(atomic_fetch_add(&js_entries, 1) + 1);
    NSData *json = [NSJSONSerialization dataWithJSONObject:row options:0 error:NULL];
    if (!json) { atomic_fetch_add(&js_dropped, 1); return; }
    if (json.length > JS_ENTRY_MAX_BYTES) {
        NSString *message = [row[@"message"] isKindOfClass:[NSString class]] ? row[@"message"] : @"";
        row[@"message"] = [message substringToIndex:MIN(message.length, (NSUInteger)4096)];
        row[@"truncated"] = @YES;
        if ([row[@"stack"] isKindOfClass:[NSArray class]] && [row[@"stack"] count] > 8)
            row[@"stack"] = [row[@"stack"] subarrayWithRange:NSMakeRange(0, 8)];
        json = [NSJSONSerialization dataWithJSONObject:row options:0 error:NULL];
        if (!json || json.length > JS_ENTRY_MAX_BYTES) { atomic_fetch_add(&js_dropped, 1); return; }
    }
    dispatch_async(js_queue, ^{
        if (js_fd < 0) js_open();
        if (js_fd < 0) return;
        if (js_bytes + (off_t)json.length + 1 > JS_LOG_MAX_BYTES) {
            close(js_fd);
            rename(JS_LOG, JS_LOG_PREVIOUS);
            js_open();
            if (js_fd < 0) return;
        }
        struct iovec parts[2] = {{(void *)json.bytes, json.length}, {(void *)"\n", 1}};
        ssize_t w = writev(js_fd, parts, 2);
        if (w > 0) js_bytes += w;
    });
}

static NSString *js_string(id value) {
    return [value isKindOfClass:[NSString class]] ? value : (value ? [value description] : nil);
}

/* Stack frames as {method, file, line, column}; bounded. */
static NSArray *js_frames(NSArray *stack) {
    NSMutableArray *frames = [NSMutableArray array];
    if (![stack isKindOfClass:[NSArray class]]) return frames;
    for (id frame in stack) {
        if (frames.count >= JS_STACK_MAX) break;
        if (![frame isKindOfClass:[NSDictionary class]]) continue;
        NSMutableDictionary *f = [NSMutableDictionary dictionary];
        for (NSString *key in @[@"methodName", @"file", @"lineNumber", @"column", @"collapse"]) {
            id v = frame[key];
            if ([v isKindOfClass:[NSString class]] || [v isKindOfClass:[NSNumber class]]) f[key] = v;
        }
        [frames addObject:f];
    }
    return frames;
}

/* ---- rctlog: RCTAddLogFunction ---- */
typedef void (^RCTLogFunctionBlock)(NSInteger level, NSInteger source, NSString *file, NSNumber *line, NSString *message);
static void (*rct_add_log_function)(RCTLogFunctionBlock);
static RCTLogFunctionBlock (*rct_get_log_function)(void);
static RCTLogFunctionBlock js_installed;   /* the composed function right after our add */
static int js_installs;

static BOOL js_looks_like_rejection(NSString *message) {
    return [message rangeOfString:@"in promise" options:NSCaseInsensitiveSearch].location != NSNotFound ||
           [message rangeOfString:@"Unhandled Promise Rejection" options:NSCaseInsensitiveSearch].location != NSNotFound ||
           [message rangeOfString:@"unhandled promise rejection" options:NSCaseInsensitiveSearch].location != NSNotFound;
}

static void js_install_log_function(void) {
    if (!rct_add_log_function || !rct_get_log_function) {
        rct_add_log_function = (void (*)(RCTLogFunctionBlock))dlsym(RTLD_DEFAULT, "RCTAddLogFunction");
        rct_get_log_function = (RCTLogFunctionBlock (*)(void))dlsym(RTLD_DEFAULT, "RCTGetLogFunction");
    }
    if (!rct_add_log_function || !rct_get_log_function || js_installs >= 16) return;
    if (js_installed && rct_get_log_function() == js_installed) return;
    ++js_installs;
    rct_add_log_function(^(NSInteger level, NSInteger source, NSString *file, NSNumber *line, NSString *message) {
        /* RCTLogLevel: 0 trace, 1 info, 2 warning, 3 error, 4 fatal; RCTLogSource: 1 native, 2 JS */
        if (level < 2 && !js_looks_like_rejection(message)) return;
        NSMutableDictionary *row = [@{@"kind": @"rctlog", @"level": @(level),
                                      @"source": source == 2 ? @"js" : @"native",
                                      @"message": message ?: @""} mutableCopy];
        if (file) row[@"file"] = file;
        if (line) row[@"line"] = line;
        js_write(row);
    });
    js_installed = rct_get_log_function();
    fprintf(stderr, "frostline-js-console rctlog-sink installed n=%d\n", js_installs);
}

/* ---- js-error: RCTHost (RCTInstanceDelegate) ---- */
/* returns BOOL in this React build (type encoding B84@0:8@16@24@32@40@48@56Q64B72@76, measured canon2) */
typedef BOOL (*JSErrorIMP)(id, SEL, id, NSArray *, NSString *, NSString *, NSString *, NSString *, NSUInteger, BOOL, NSDictionary *);
static JSErrorIMP original_js_error;
static _Thread_local int js_in_host_error;   /* L4-0170: the C++ pipeline then calls reportException: on this thread */
static BOOL js_error(id self, SEL cmd, id instance, NSArray *stack, NSString *message, NSString *originalMessage,
                     NSString *name, NSString *componentStack, NSUInteger exceptionId, BOOL isFatal, NSDictionary *extraData) {
    @try {
        NSMutableDictionary *row = [@{@"kind": @"js-error", @"level": isFatal ? @4 : @3, @"message": message ?: @"", @"exception_id": @(exceptionId),
                                      @"fatal": @(isFatal), @"stack": js_frames(stack)} mutableCopy];
        if (originalMessage) row[@"original_message"] = originalMessage;
        if (name) row[@"name"] = name;
        if ([extraData isKindOfClass:[NSDictionary class]]) {
            NSString *raw = js_string(extraData[@"rawStack"]);
            if (raw) row[@"raw_stack"] = [raw substringToIndex:MIN(raw.length, (NSUInteger)4096)];
            row[@"extra_keys"] = [extraData.allKeys valueForKey:@"description"] ?: @[];
        }
        js_write(row);
    } @catch (NSException *exception) { (void)exception; }
    ++js_in_host_error;
    BOOL handled = original_js_error(self, cmd, instance, stack, message, originalMessage, name, componentStack, exceptionId,
                                     isFatal, extraData);
    --js_in_host_error;
    return handled;
}

/* ---- soft-exception: RCTExceptionsManager ---- */
typedef void (*SoftIMP)(id, SEL, NSString *, NSArray *, double);
static SoftIMP original_soft;
static void js_soft(id self, SEL cmd, NSString *message, NSArray *stack, double exceptionId) {
    @try {
        js_write(@{@"kind": @"soft-exception", @"level": @3, @"message": message ?: @"", @"exception_id": @(exceptionId),
                   @"stack": js_frames(stack)});
    } @catch (NSException *exception) { (void)exception; }
    original_soft(self, cmd, message, stack, exceptionId);
}

/* ---- js-exception: RCTExceptionsManager reportException: (RN >= 0.83 TurboModule entry), L4-0170 ---- */
static void js_exception_row(NSString *message, NSArray *stack, double exceptionId, BOOL fatal, NSDictionary *data,
                             NSString *extraJSON, const char *via) {
    if (js_in_host_error) return;   /* already written as js-error */
    NSMutableDictionary *row = [@{@"kind": @"js-exception", @"level": fatal ? @4 : @3, @"fatal": @(fatal), @"via": @(via),
                                  @"message": js_string(message) ?: @"", @"exception_id": @(exceptionId),
                                  @"stack": js_frames(stack)} mutableCopy];
    if (data) {
        NSString *original = js_string(data[@"originalMessage"]), *name = js_string(data[@"name"]);
        NSString *component = js_string(data[@"componentStack"]);
        if (original.length && ![original isEqualToString:row[@"message"]]) row[@"original_message"] = original;
        if (name.length) row[@"name"] = name;
        if (component.length) row[@"component_stack"] = [component substringToIndex:MIN(component.length, (NSUInteger)2048)];
        if ([data[@"extraData"] isKindOfClass:[NSDictionary class]])
            row[@"extra_keys"] = [[data[@"extraData"] allKeys] valueForKey:@"description"] ?: @[];
    }
    if (extraJSON.length) row[@"extra_json_bytes"] = @(extraJSON.length);
    js_write(row);
}

/* JS::NativeExceptionsManager::ExceptionData holds exactly one NSDictionary (encoded {ExceptionData=@}); the method
 * receives a reference, i.e. a pointer to that struct. Wrapped only when the encoding says so. */
typedef void (*ReportIMP)(id, SEL, void *);
static ReportIMP original_report;
static void js_report(id self, SEL cmd, void *data) {
    @try {
        id dict = data ? *(__unsafe_unretained id *)data : nil;
        if ([dict isKindOfClass:[NSDictionary class]]) {
            NSDictionary *d = dict;
            js_exception_row(d[@"message"], d[@"stack"], [d[@"id"] doubleValue], [d[@"isFatal"] boolValue], d, nil,
                             "reportException");
        }
    } @catch (NSException *exception) { (void)exception; }
    original_report(self, cmd, data);
}

/* Fallback: the private methods reportException: calls (same in 0.7x-0.83). */
typedef void (*ReportPrivIMP)(id, SEL, NSString *, NSArray *, double, NSString *);
static ReportPrivIMP original_report_soft, original_report_fatal;
static void js_report_soft(id self, SEL cmd, NSString *message, NSArray *stack, double exceptionId, NSString *extra) {
    @try { js_exception_row(message, stack, exceptionId, NO, nil, extra, "reportSoft"); } @catch (NSException *e) { (void)e; }
    original_report_soft(self, cmd, message, stack, exceptionId, extra);
}
static void js_report_fatal(id self, SEL cmd, NSString *message, NSArray *stack, double exceptionId, NSString *extra) {
    @try { js_exception_row(message, stack, exceptionId, YES, nil, extra, "reportFatal"); } @catch (NSException *e) { (void)e; }
    original_report_fatal(self, cmd, message, stack, exceptionId, extra);
}

/* ---- http-failure: RCTHTTPRequestHandler ---- */
typedef void (*CompleteIMP)(id, SEL, NSURLSession *, NSURLSessionTask *, NSError *);
static CompleteIMP original_complete;
static void js_complete(id self, SEL cmd, NSURLSession *session, NSURLSessionTask *task, NSError *error) {
    @try {
        NSURLResponse *response = task.response;
        if ([response isKindOfClass:NSHTTPURLResponse.class]) {
            NSURLComponents *origin = [NSURLComponents componentsWithURL:response.URL resolvingAgainstBaseURL:NO];
            if (origin.host.length && ([origin.scheme isEqualToString:@"https"] || [origin.scheme isEqualToString:@"http"])) {
                origin.user = nil;
                origin.password = nil;
                origin.path = @"";
                origin.query = nil;
                origin.fragment = nil;
                NSString *value = origin.string;
                if (value.length && value.length <= 300)
                    js_write(@{@"kind": @"http-origin", @"origin": value});
            }
        }
    } @catch (NSException *exception) { (void)exception; }
    if (error) {
        @try {
            NSURLRequest *request = task.originalRequest ?: task.currentRequest;
            NSMutableDictionary *row = [@{@"kind": @"http-failure", @"url": request.URL.absoluteString ?: @"",
                                          @"method": request.HTTPMethod ?: @"", @"domain": error.domain ?: @"",
                                          @"code": @(error.code), @"message": error.localizedDescription ?: @""} mutableCopy];
            NSError *underlying = error.userInfo[NSUnderlyingErrorKey];
            if ([underlying isKindOfClass:[NSError class]])
                row[@"underlying"] = [NSString stringWithFormat:@"%@ %ld", underlying.domain, (long)underlying.code];
            js_write(row);
        } @catch (NSException *exception) { (void)exception; }
    }
    original_complete(self, cmd, session, task, error);
}

/* Replace an instance method only when its type encoding is exactly the expected one. */
/* types may list alternatives separated by '|' (L4-0170: a const reference may encode as r^{...}). */
static BOOL js_types_match(const char *actual, const char *types) {
    size_t n = strlen(actual);
    for (const char *p = types; p && *p;) {
        const char *bar = strchr(p, '|');
        size_t len = bar ? (size_t)(bar - p) : strlen(p);
        if (len == n && !strncmp(p, actual, n)) return YES;
        p = bar ? bar + 1 : NULL;
    }
    return NO;
}

static BOOL js_wrap(const char *class_name, const char *selector, const char *types, IMP replacement, IMP *original) {
    Class cls = objc_getClass(class_name);
    Method method = cls ? class_getInstanceMethod(cls, sel_registerName(selector)) : NULL;
    const char *actual = method ? method_getTypeEncoding(method) : NULL;
    if (!method || !actual || !js_types_match(actual, types)) {
        fprintf(stderr, "frostline-js-console wrap-skipped class=%s sel=%s types=%s\n", class_name, selector, actual ?: "<none>");
        return NO;
    }
    *original = method_getImplementation(method);
    if (*original == replacement) return YES;
    /* Wrap on the class itself so a superclass implementation stays untouched. */
    if (!class_addMethod(cls, sel_registerName(selector), replacement, actual))
        method_setImplementation(method, replacement);
    fprintf(stderr, "frostline-js-console wrapped class=%s sel=%s\n", class_name, selector);
    return YES;
}

/* Keeping the sink in place, without waking an app that rests. React may be loaded late, and the app may put its own log function there
 * while it starts React. Both are looked for when a pass of the main run loop ends, which is when the app has done something: a compare
 * of two pointers, or, while there is no React, of the number of images; only when that number has changed are the two functions
 * searched for, and not on the main thread. MEASURED: the visit to the main thread every 2 s that this replaces ran for the first
 * 20 minutes of every app, with React or without, and cost a fifth of the processor time of one at rest; the glass hints, which take
 * every pass that is not theirs for a change, went back to ten looks a second after each visit, and that cost more than the visit. */
static _Atomic int js_searching;
static void *js_found_add, *js_found_get;   /* written by the search, read on the main thread after it */
static void js_found(void *unused) {        /* main thread */
    (void)unused;
    if (!rct_add_log_function || !rct_get_log_function) {
        rct_add_log_function = (void (*)(RCTLogFunctionBlock))js_found_add;
        rct_get_log_function = (RCTLogFunctionBlock (*)(void))js_found_get;
    }
    js_install_log_function();
}
static void js_search(void *unused) {       /* js_queue */
    (void)unused;
    void *add = dlsym(RTLD_DEFAULT, "RCTAddLogFunction"), *get = dlsym(RTLD_DEFAULT, "RCTGetLogFunction");
    if (!add || !get) { atomic_store(&js_searching, 0); return; }
    js_found_add = add;
    js_found_get = get;
    dispatch_async_f(dispatch_get_main_queue(), NULL, js_found);   /* js_searching stays set: there is nothing more to search for */
}
static void js_pass(CFRunLoopObserverRef observer, CFRunLoopActivity activity, void *info) {
    (void)observer; (void)activity; (void)info;
    static uint32_t searched;
    if (rct_add_log_function && rct_get_log_function) { js_install_log_function(); return; }
    uint32_t images = _dyld_image_count();
    if (images == searched || atomic_exchange(&js_searching, 1)) return;
    searched = images;
    dispatch_async_f(js_queue, NULL, js_search);
}

/* An app that has React from its first moment: its log function is also looked at from outside for the first minute, for one that is
 * replaced on another thread while the main thread sleeps. */
static void *js_watch(void *unused) {
    (void)unused;
    for (int k = 0; k < 30; ++k) {
        dispatch_sync(dispatch_get_main_queue(), ^{ js_install_log_function(); });
        sleep(2);
    }
    return NULL;
}

__attribute__((constructor)) static void frostline_js_console_install(void) {
    js_queue = dispatch_queue_create("frostline.js-console", DISPATCH_QUEUE_SERIAL);
    js_install_log_function();
    if (!rct_add_log_function) fprintf(stderr, "frostline-js-console rctlog-not-yet-available (looked for when images are loaded)\n");
    js_wrap("RCTHost", "instance:didReceiveJSErrorStack:message:originalMessage:name:componentStack:exceptionId:isFatal:extraData:",
            "B84@0:8@16@24@32@40@48@56Q64B72@76", (IMP)js_error, (IMP *)&original_js_error);
    js_wrap("RCTExceptionsManager", "reportSoftException:stack:exceptionId:", "v40@0:8@16@24d32",
            (IMP)js_soft, (IMP *)&original_soft);
    if (!js_wrap("RCTExceptionsManager", "reportException:", "v24@0:8^{ExceptionData=@}16|v24@0:8r^{ExceptionData=@}16",
                 (IMP)js_report, (IMP *)&original_report) && objc_getClass("RCTExceptionsManager")) {
        js_wrap("RCTExceptionsManager", "reportSoft:stack:exceptionId:extraDataAsJSON:", "v48@0:8@16@24d32@40",
                (IMP)js_report_soft, (IMP *)&original_report_soft);
        js_wrap("RCTExceptionsManager", "reportFatal:stack:exceptionId:extraDataAsJSON:", "v48@0:8@16@24d32@40",
                (IMP)js_report_fatal, (IMP *)&original_report_fatal);
    }
    js_wrap("RCTHTTPRequestHandler", "URLSession:task:didCompleteWithError:", "v40@0:8@16@24@32",
            (IMP)js_complete, (IMP *)&original_complete);
    CFRunLoopObserverRef passes = CFRunLoopObserverCreate(NULL, kCFRunLoopBeforeWaiting, true, 0, js_pass, NULL);
    if (passes) CFRunLoopAddObserver(CFRunLoopGetMain(), passes, kCFRunLoopCommonModes);   /* kept: it lives as long as the app */
    pthread_t watcher;
    if (rct_add_log_function && rct_get_log_function && pthread_create(&watcher, NULL, js_watch, NULL) == 0) pthread_detach(watcher);
}
