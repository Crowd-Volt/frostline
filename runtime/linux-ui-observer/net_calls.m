/* net_calls.m: the app's own requests, seen from inside, and answers in the server's place (`frostline net calls`, `net fake`, `net clear`; d.net).
 *
 * On and off. Nothing here is installed until somebody asks: an app that nobody asks about has every method as Apple made it, and nothing is noted.
 * The host asks through the app's text channel (text_input.m, "net-…"), and it keeps /frames/frostline-net.json while it wants the calls: the
 * runner carries that file over to the next start of the app, so that a call of the app's first second is seen and faked too.
 *
 * Seeing. Every request of URLSession, whatever way the app starts it (async, handler, delegate, upload, download; Swift or Objective-C), goes through
 * one class of the system, __NSCFLocalSessionTask. Its steps are noted on their way and handed on unchanged, above TLS: no certificate, no proxy.
 * What was noted stays in the app's memory (the newest 500 calls, 1 MiB of each body, 32 MiB in all) until the host asks: no file, no log line.
 *
 * Answering. A fake names requests and says what they get: an answer, one of the system's own errors, or only a wait. The request is matched when its
 * task starts. A task that gets an answer or an error is loaded by a URL protocol of ours, which never opens a connection; every other task keeps the
 * system's own loader, and one that only waits is held before that loader starts. The protocol is offered to CFNetwork alone: what the app reads
 * and copies from a configuration's protocolClasses is what it put there. How often each fake was met is kept in /frames/frostline-net.hits
 * (one number for each fake, nothing else), so that "times" holds over a relaunch and the host can say which fake nobody met.
 *
 * Not seen: Network.framework and sockets of the app's own, what a web view loads in its own process, extensions, background sessions (another process
 * does those). What of it the app has is counted for the answer.
 *
 * The kinds of failure and the way a protocol hands an answer to its client follow x86sim's host/simnet/simnet.m at commit
 * c4e2836ace555679ead606e4d8d13801e7e1178e (GPL-3.0-or-later); looking at __NSCFLocalSessionTask is an idea of Pulse (Alexander Grebenyuk). */
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#include <arpa/inet.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <mach-o/getsect.h>
#include <mach-o/loader.h>
#include <netinet/in.h>
#include <os/lock.h>
#include <stdatomic.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#define NET_FILE "/frames/frostline-net.json"
#define NET_HITS "/frames/frostline-net.hits"
enum { CALLS = 500, BODY = 1 << 20, ALL = 32 << 20, FAKES = 1024, FILE_MAX = 32 << 20, OTHERS = 32, FDS = 1024 };

// ---------- a fake, as the host wrote it
@interface FrostlineNetRule : NSObject {
@public
    uint32_t n, times;   // times 0: every time
    NSInteger status;   // 0: no answer of its own
    double delay;
    NSString *method, *fail;
    NSArray<NSString *> *parts;   // of the address, between its stars
    NSRegularExpression *regex;
    NSDictionary<NSString *, NSString *> *headers;
    NSData *body;
}
@end
@implementation FrostlineNetRule
@end

@interface FrostlineNetCall : NSObject {
@public
    long n, status;
    int leg, tries, owed;
    BOOL done, told, held, answered, stream, cut, sentCut, dropped, cache;
    double begin, end;
    long long size, sentSize;
    NSString *method, *url, *kind, *errorDomain, *errorText, *address;
    long errorCode;
    NSDictionary *asked, *got;
    NSData *sent;
    dispatch_data_t body;
    NSMutableDictionary *times;
    FrostlineNetRule *rule;
    __weak NSURLSessionTask *task;
}
@end
@implementation FrostlineNetCall
@end

static dispatch_queue_t q;   // what is written into a call after its start, `calls`, `others`
static NSMutableArray<FrostlineNetCall *> *calls;
static NSMutableArray<NSDictionary *> *others;
static NSMutableArray<NSString *> *missing;
static long ever, otherCount, bodyBytes;
static double since;
static BOOL fromStart;
static char CALL, UP;

static os_unfair_lock fakesLock = OS_UNFAIR_LOCK_INIT;   // fakes, hits, hitsFile
static NSArray<FrostlineNetRule *> *fakes;   // the newest first
static uint32_t hits[FAKES];
static int hitsFile = -1;
static atomic_bool anyFake;

/* What a step of a call leaves to write down waits here and is done on q, in its order, twenty times a second at most: to wake a thread for
 * each step of each call would cost the app more than all the rest. Who reads what is written down has it done first. */
static os_unfair_lock leftLock = OS_UNFAIR_LOCK_INIT;   // left
static NSMutableArray<dispatch_block_t> *left;   // nil: nobody is on the way to do it
static void catch_up(void) {   // on q
    os_unfair_lock_lock(&leftLock);
    NSArray<dispatch_block_t> *steps = left;
    left = nil;
    os_unfair_lock_unlock(&leftLock);
    for (dispatch_block_t step in steps) step();
}
static void later(dispatch_block_t step) {
    os_unfair_lock_lock(&leftLock);
    BOOL first = !left;
    if (first) left = [NSMutableArray new];
    [left addObject:[step copy]];
    os_unfair_lock_unlock(&leftLock);
    if (first) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 50 * NSEC_PER_MSEC), q, ^{ @autoreleasepool { catch_up(); } });
}
static void now(dispatch_block_t work) {
    dispatch_sync(q, ^{
        catch_up();
        work();
    });
}

static double wall(void) { return CFAbsoluteTimeGetCurrent() + kCFAbsoluteTimeIntervalSince1970; }
static NSString *string_of(id x) { return [x isKindOfClass:NSString.class] ? x : nil; }
static NSDictionary *words(NSDictionary *d) {
    NSMutableDictionary *r = [NSMutableDictionary new];
    for (id k in d) r[[k description]] = [d[k] description];
    return r;
}

// ---------- which fake a request meets
static BOOL has_parts(NSString *url, NSArray<NSString *> *parts) {   // the parts, one behind the other, anywhere in the address
    NSUInteger at = 0;
    for (NSString *p in parts) {
        if (!p.length) continue;
        NSRange r = [url rangeOfString:p options:NSCaseInsensitiveSearch range:NSMakeRange(at, url.length - at)];
        if (r.location == NSNotFound) return NO;
        at = NSMaxRange(r);
    }
    return YES;
}

static BOOL names(FrostlineNetRule *r, NSString *method, NSString *url) {
    if (r->method && [r->method caseInsensitiveCompare:method] != NSOrderedSame) return NO;
    if (r->regex) return [r->regex firstMatchInString:url options:0 range:NSMakeRange(0, url.length)] != nil;
    if (has_parts(url, r->parts)) return YES;
    if ([url rangeOfString:@"%" options:NSLiteralSearch].location == NSNotFound) return NO;
    NSString *plain = url.stringByRemovingPercentEncoding;   // "a b" names a%20b
    return plain && has_parts(plain, r->parts);
}

/* the fake that this request meets now, counted; nil: none. Only http and https: no fake answers for a file or a data address */
static FrostlineNetRule *meet(NSURLRequest *request) {
    if (!atomic_load_explicit(&anyFake, memory_order_acquire)) return nil;
    NSString *scheme = request.URL.scheme.lowercaseString, *url = request.URL.absoluteString ?: @"", *method = request.HTTPMethod ?: @"GET";
    if (![scheme isEqualToString:@"http"] && ![scheme isEqualToString:@"https"]) return nil;
    FrostlineNetRule *met = nil;
    os_unfair_lock_lock(&fakesLock);
    for (FrostlineNetRule *r in fakes) {
        if (r->times && hits[r->n] >= r->times) continue;
        if (!names(r, method, url)) continue;
        met = r;
        hits[r->n]++;
        if (hitsFile >= 0) (void)!pwrite(hitsFile, &hits[r->n], sizeof hits[0], r->n * sizeof hits[0]);
        break;
    }
    os_unfair_lock_unlock(&fakesLock);
    return met;
}

// ---------- a call, from its start to its end. The app's own queue only makes the object and goes on; all that is written into it later is written on q
static FrostlineNetCall *begun(NSURLSessionTask *task, double at, NSString *kind, FrostlineNetRule *rule, BOOL answered) {
    FrostlineNetCall *c = [FrostlineNetCall new];
    c->begin = at;
    c->kind = kind;
    c->task = task;
    c->rule = rule;
    c->answered = answered;
    if (task) objc_setAssociatedObject(task, &CALL, c, OBJC_ASSOCIATION_RETAIN);
    return c;
}
static void add(FrostlineNetCall *c, NSURLRequest *r, long n) {
    c->n = n ?: ++ever;
    c->method = r.HTTPMethod ?: @"GET";
    c->url = r.URL.absoluteString ?: @"";
    c->asked = words(r.allHTTPHeaderFields ?: @{});
    c->times = [NSMutableDictionary new];
    [calls addObject:c];
    if (calls.count > CALLS) {
        FrostlineNetCall *old = calls[0];
        bodyBytes -= old->sent.length + (old->body ? dispatch_data_get_size(old->body) : 0);
        old->dropped = YES;
        old->sent = nil;
        old->body = nil;
        [calls removeObjectAtIndex:0];
    }
}
static void hold(FrostlineNetCall *c, long more) {   // the oldest bodies go first when there are too many
    bodyBytes += more;
    for (FrostlineNetCall *o in calls) {
        if (bodyBytes <= ALL) return;
        if (o == c || !o->done) continue;
        long has = o->sent.length + (o->body ? dispatch_data_get_size(o->body) : 0);
        if (!has) continue;
        bodyBytes -= has;
        o->sent = nil;
        o->body = nil;
        o->dropped = YES;
    }
}
static NSData *beginning(NSData *d) {   // a copy: a part of a large body would keep all of it
    if (d.length <= BODY) return d;
    NSMutableData *head = [NSMutableData dataWithLength:BODY];
    [d getBytes:head.mutableBytes length:BODY];
    return head;
}
static void give(FrostlineNetCall *c, NSData *d, long long whole) {   // whole: the size of what was sent, of which d is all or the beginning
    if (!d.length || c->dropped) return;
    c->sentSize = whole;
    c->sentCut = whole > BODY;
    c->sent = beginning(d);
    hold(c, c->sent.length);
}
static void take(FrostlineNetCall *c, NSData *d) {
    c->size += d.length;
    size_t has = c->body ? dispatch_data_get_size(c->body) : 0;
    if (has >= BODY || c->dropped) {
        c->cut = YES;
        return;
    }
    dispatch_data_t more = [d conformsToProtocol:@protocol(OS_dispatch_data)] ? (dispatch_data_t)d
                                                                              : dispatch_data_create(d.bytes, MIN(d.length, BODY), NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
    if (d.length > BODY) c->cut = YES;
    size_t n = dispatch_data_get_size(more);
    if (has + n > BODY) {
        more = dispatch_data_create_subrange(more, 0, BODY - has);
        n = BODY - has;
        c->cut = YES;
    }
    c->body = c->body ? dispatch_data_create_concat(c->body, more) : more;
    hold(c, n);
}
static void note(FrostlineNetCall *c, NSURLResponse *r) {
    if (![r isKindOfClass:NSHTTPURLResponse.class]) return;
    c->status = ((NSHTTPURLResponse *)r).statusCode;
    c->got = words(((NSHTTPURLResponse *)r).allHeaderFields);
}
static void finish(FrostlineNetCall *c, double at, NSError *e) {
    if (c->done) return;
    c->done = YES;
    c->end = at;
    if (!e) return;
    c->errorDomain = e.domain;
    c->errorCode = e.code;
    c->errorText = e.localizedDescription;
}

static NSDictionary *when(NSURLSessionTaskTransactionMetrics *t) {   // ms since the system took the request up
    NSMutableDictionary *d = [NSMutableDictionary new];
    double b = t.fetchStartDate.timeIntervalSince1970;
    void (^put)(NSString *, NSDate *) = ^(NSString *k, NSDate *at) { if (at) d[k] = @(round((at.timeIntervalSince1970 - b) * 1e4) / 10); };
    put(@"dns", t.domainLookupStartDate);
    put(@"dns_end", t.domainLookupEndDate);
    put(@"connect", t.connectStartDate);
    put(@"tls", t.secureConnectionStartDate);
    put(@"tls_end", t.secureConnectionEndDate);
    put(@"connect_end", t.connectEndDate);
    put(@"ask_end", t.requestEndDate);
    put(@"answer", t.responseStartDate);
    put(@"answer_end", t.responseEndDate);
    if (t.networkProtocolName) d[@"protocol"] = t.networkProtocolName;
    return d;
}
@interface NSURLSessionTask (FrostlineNet)
- (NSURLSessionTaskMetrics *)_incompleteTaskMetrics;
- (dispatch_queue_t)workQueue;
- (NSURLSessionConfiguration *)_effectiveConfiguration;
@end
static NSURLSessionTaskMetrics *measured(NSURLSessionTask *t) { return [t respondsToSelector:@selector(_incompleteTaskMetrics)] ? t._incompleteTaskMetrics : nil; }
static NSString *peer(NSURLSessionTaskTransactionMetrics *m) {
    return m.remoteAddress ? [NSString stringWithFormat:@"%@ %@", m.remoteAddress, m.remotePort] : nil;
}
static void measure(FrostlineNetCall *last, NSArray<NSURLSessionTaskTransactionMetrics *> *all) {   // one entry for each time the system asked a server
    for (FrostlineNetCall *c in calls) {
        if (c->n != last->n) continue;
        int mine = 0;
        NSURLSessionTaskTransactionMetrics *m = nil;
        for (NSURLSessionTaskTransactionMetrics *x in all) {
            if (![x.request.URL.absoluteString isEqual:c->url]) continue;
            BOOL out = x.requestStartDate && x.resourceFetchType != NSURLSessionTaskMetricsResourceFetchTypeLocalCache;   // a look into its own cache is an entry too
            mine += out;
            if (out || !m.requestStartDate) m = x;
        }
        if (!m) continue;
        c->tries = mine;
        [c->times addEntriesFromDictionary:when(m)];
        c->address = peer(m);
        c->cache = !c->answered && m.resourceFetchType == NSURLSessionTaskMetricsResourceFetchTypeLocalCache;   // a protocol's answer is measured as one, too
        if (m.request.allHTTPHeaderFields.count) c->asked = words(m.request.allHTTPHeaderFields);
        if (!c->sentSize && m.countOfRequestBodyBytesBeforeEncoding) c->sentSize = m.countOfRequestBodyBytesBeforeEncoding;
    }
}

// ---------- an answer in the server's place
static NSError *failure(NSString *kind, NSURL *url) {
    NSDictionary *codes = @{@"offline": @[@(NSURLErrorNotConnectedToInternet), @"The Internet connection appears to be offline."],
                            @"timeout": @[@(NSURLErrorTimedOut), @"The request timed out."],
                            @"dns": @[@(NSURLErrorCannotFindHost), @"A server with the specified hostname could not be found."],
                            @"refused": @[@(NSURLErrorCannotConnectToHost), @"Could not connect to the server."],
                            @"lost": @[@(NSURLErrorNetworkConnectionLost), @"The network connection was lost."],
                            @"tls": @[@(NSURLErrorSecureConnectionFailed), @"A TLS error caused the secure connection to fail."],
                            @"redirects": @[@(NSURLErrorHTTPTooManyRedirects), @"too many HTTP redirects"]};
    NSArray *c = codes[kind] ?: codes[@"offline"];
    /* the system's own sentence, in the app's language */
    NSString *text = [[NSBundle bundleForClass:NSURLSession.class] localizedStringForKey:[NSString stringWithFormat:@"Err%@", c[0]] value:c[1] table:@"Localizable"];
    NSMutableDictionary *info = [@{NSLocalizedDescriptionKey: text ?: c[1]} mutableCopy];
    if (url) {
        info[NSURLErrorFailingURLErrorKey] = url;
        info[NSURLErrorFailingURLStringErrorKey] = url.absoluteString ?: @"";
    }
    return [NSError errorWithDomain:NSURLErrorDomain code:[c[0] integerValue] userInfo:info];
}

/* how long the app waits for an answer: the request's own limit, or else (60 is what a request says that has none) its session's, and never past
 * the session's limit for the whole call. MEASURED on a phone: session 3 and request unset end after 3 s, session 3 and request 10 after 10 s */
static double limit_of(NSURLRequest *r, NSURLSessionTask *t) {
    NSURLSessionConfiguration *c = [t respondsToSelector:@selector(_effectiveConfiguration)] ? t._effectiveConfiguration : nil;
    double own = r.timeoutInterval > 0 ? r.timeoutInterval : 60, whole = c.timeoutIntervalForResource;
    if (own == 60 && c.timeoutIntervalForRequest > 0) own = c.timeoutIntervalForRequest;
    return whole > 0 ? MIN(own, whole) : own;
}
static NSHTTPURLResponse *response_of(FrostlineNetRule *r, NSURL *url) {
    NSMutableDictionary *h = [NSMutableDictionary dictionaryWithDictionary:r->headers ?: @{}];
    h[@"Content-Length"] = [NSString stringWithFormat:@"%lu", (unsigned long)r->body.length];
    return [[NSHTTPURLResponse alloc] initWithURL:url statusCode:r->status HTTPVersion:@"HTTP/1.1" headerFields:h];
}
/* the beginning of the file that is uploaded, and its size */
static NSData *file_head(NSURL *file, long long *whole) {
    NSFileHandle *f = [NSFileHandle fileHandleForReadingFromURL:file error:nil];
    NSData *d = [f readDataUpToLength:BODY error:nil];
    unsigned long long end = d.length;
    if (d.length == BODY) [f seekToEndReturningOffset:&end error:nil];
    [f closeAndReturnError:nil];
    *whole = (long long)end;
    return d;
}
/* the request that a fake's own redirect leads to; nil: it is none */
static NSURLRequest *onward(NSURLRequest *r, NSHTTPURLResponse *response) {
    NSString *to = [response valueForHTTPHeaderField:@"Location"];
    NSInteger status = response.statusCode;
    NSURL *next = to && status >= 301 && status <= 308 && status != 304 ? [NSURL URLWithString:to relativeToURL:r.URL].absoluteURL : nil;
    if (!next) return nil;
    NSMutableURLRequest *again = [r mutableCopy];
    again.URL = next;
    if (status <= 303 && ![again.HTTPMethod isEqualToString:@"HEAD"]) {   // as a browser and URLSession do
        again.HTTPMethod = @"GET";
        again.HTTPBody = nil;
    }
    return again;
}

static FrostlineNetCall *call_of(id task) { return objc_getAssociatedObject(task, &CALL); }

@interface FrostlineNetFake : NSURLProtocol {
    NSThread *thread;
    NSArray<NSString *> *modes;
    BOOL stopped;
}
@end
@implementation FrostlineNetFake
+ (BOOL)canInitWithRequest:(NSURLRequest *)r { return NO; }
+ (BOOL)canInitWithTask:(NSURLSessionTask *)t {
    FrostlineNetCall *c = call_of(t);
    return c && c->answered;
}
+ (NSURLRequest *)canonicalRequestForRequest:(NSURLRequest *)r { return r; }
- (void)startLoading {
    FrostlineNetRule *r = call_of(self.task)->rule;
    thread = NSThread.currentThread;   // the client hears everything on this thread
    NSString *mode = NSRunLoop.currentRunLoop.currentMode;
    modes = mode && ![mode isEqualToString:NSDefaultRunLoopMode] ? @[mode, NSDefaultRunLoopMode] : @[NSDefaultRunLoopMode];
    double wait = r->delay, limit = limit_of(self.request, self.task);
    void (^answer)(void) = ^{ [self answer:r late:NO]; };
    if (wait >= limit) {   // the app gives up first, as it does with a slow server
        wait = limit;
        answer = ^{ [self answer:r late:YES]; };
    }
    if (wait <= 0) {
        answer();
        return;
    }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(wait * NSEC_PER_SEC)), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        [self performSelector:@selector(run:) onThread:self->thread withObject:[answer copy] waitUntilDone:NO modes:self->modes];
    });
}
- (void)run:(void (^)(void))work {
    if (!stopped) work();
}
- (void)stopLoading { stopped = YES; }
- (void)answer:(FrostlineNetRule *)r late:(BOOL)late {
    id<NSURLProtocolClient> client = self.client;
    NSURL *url = self.request.URL;
    if (late || r->fail) {
        [client URLProtocol:self didFailWithError:failure(late ? @"timeout" : r->fail, url)];
        return;
    }
    NSHTTPURLResponse *response = response_of(r, url);
    NSArray *cookies = [NSHTTPCookie cookiesWithResponseHeaderFields:response.allHeaderFields forURL:url];
    if (cookies.count && self.request.HTTPShouldHandleCookies && [self.task respondsToSelector:@selector(_effectiveConfiguration)])
        [self.task._effectiveConfiguration.HTTPCookieStorage setCookies:cookies forURL:url mainDocumentURL:self.request.mainDocumentURL];
    NSURLRequest *next = onward(self.request, response);
    if (next) {
        [client URLProtocol:self wasRedirectedToRequest:next redirectResponse:response];
        return;
    }
    [client URLProtocol:self didReceiveResponse:response cacheStoragePolicy:NSURLCacheStorageNotAllowed];
    if (r->body.length && ![self.request.HTTPMethod isEqualToString:@"HEAD"]) [client URLProtocol:self didLoadData:r->body];
    [client URLProtocolDidFinishLoading:self];
}
@end

// ---------- the steps of the system's classes
static void (*resume)(id, SEL), (*answered)(id, SEL, id, NSURLResponse *, id), (*received)(id, SEL, id, NSData *, id),
    (*redirected)(id, SEL, id, NSURLResponse *, NSURLRequest *, id), (*finished)(id, SEL, NSError *), (*cancelled)(id, SEL, NSError *),
    (*socketResume)(id, SEL), (*backgroundResume)(id, SEL), (*setClasses)(id, SEL, NSArray *);
static id (*uploading)(id, SEL, id);
static NSData *(*sync_)(Class, SEL, NSURLRequest *, NSURLResponse *__autoreleasing *, NSError *__autoreleasing *);
static NSArray *(*classesOf)(id, SEL);

/* the request gets nothing from its server; NO: it does, at once or after a wait */
static BOOL answers(FrostlineNetRule *rule, NSURLRequest *r, NSURLSessionTask *t) { return rule && (rule->status || rule->fail || rule->delay >= limit_of(r, t)); }

static void our_resume(NSURLSessionTask *t, SEL s) {
    FrostlineNetCall *k = call_of(t);
    if (k) {
        if (k->held) k->owed++;
        else resume(t, s);
        return;
    }
    NSURLRequest *r = t.currentRequest ?: t.originalRequest;
    if (!r) {
        resume(t, s);
        return;
    }
    NSString *cls = NSStringFromClass(object_getClass(t));
    NSString *kind = [cls containsString:@"Download"] ? @"download" : [cls containsString:@"Upload"] ? @"upload" : @"data";
    double at = wall();
    id up = objc_getAssociatedObject(t, &UP);
    FrostlineNetRule *rule = meet(r);
    NSData *d = r.HTTPBody ?: [up isKindOfClass:NSData.class] ? up : nil;
    long long whole = d.length;
    if (!d && [up isKindOfClass:NSURL.class]) d = file_head(up, &whole);
    FrostlineNetCall *c = begun(t, at, kind, rule, answers(rule, r, t));
    later(^{
        add(c, r, 0);
        give(c, d, whole);
        c->stream = !d && r.HTTPBodyStream;
    });
    if (!rule || c->answered || rule->delay <= 0) {
        resume(t, s);
        return;
    }
    c->held = YES;   // the server's own answer, only later: on the task's queue, where every step of it runs
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(rule->delay * NSEC_PER_SEC)), t.workQueue, ^{
        c->held = NO;
        if (c->told) return;   // cancelled meanwhile
        for (int i = 0; i <= c->owed; i++) resume(t, s);
    });
}
static void our_answered(NSURLSessionTask *t, SEL s, id c, NSURLResponse *r, id then) {
    FrostlineNetCall *k = call_of(t);
    if (k) later(^{ note(k, r); });
    answered(t, s, c, r, then);
}
static void our_received(NSURLSessionTask *t, SEL s, id c, NSData *d, id then) {
    FrostlineNetCall *k = call_of(t);
    if (k && d.length) later(^{ take(k, d); });
    received(t, s, c, d, then);
}
/* The app decides on a redirect: it lets it go on, changes the request, or refuses it (nil), and the redirect itself is then its answer. So the
 * next call begins where the app's word arrives, with the request that is asked in truth, and meets a fake there. */
static void our_redirected(NSURLSessionTask *t, SEL s, id c, NSURLResponse *r, NSURLRequest *next, void (^then)(NSURLRequest *)) {
    FrostlineNetCall *k = call_of(t);
    if (!k || !next || !then) {
        redirected(t, s, c, r, next, then);
        return;
    }
    redirected(t, s, c, r, next, ^(NSURLRequest *real) {
        if (!real || k->told) {
            then(real);
            return;
        }
        double at = wall();
        FrostlineNetRule *rule = meet(real);
        FrostlineNetCall *m = begun(t, at, k->kind, rule, answers(rule, real, t));
        m->leg = k->leg + 1;
        later(^{
            note(k, r);
            finish(k, at, nil);
            add(m, real, k->n);
            give(m, real.HTTPBody, real.HTTPBody.length);
        });
        if (rule && !m->answered && rule->delay > 0)
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(rule->delay * NSEC_PER_SEC)), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ then(real); });
        else
            then(real);
    });
}
static void over(NSURLSessionTask *t, NSError *e) {
    FrostlineNetCall *k = call_of(t);
    double at = wall();
    if (!k || k->told) return;
    k->told = YES;
    NSURLSessionTaskMetrics *all = measured(t);
    later(^{
        measure(k, all.transactionMetrics.copy);
        finish(k, at, e);
    });
}
static void our_finished(NSURLSessionTask *t, SEL s, NSError *e) {
    over(t, e ?: t.error);
    finished(t, s, e);
}
static void our_cancelled(NSURLSessionTask *t, SEL s, NSError *e) {
    over(t, e);
    cancelled(t, s, e);
}
/* Data(contentsOf:) and String(contentsOf:) with an address: they ask on the calling thread, past URLSession */
enum { HOPS = 20 };   // CFNetwork's own number of redirects
static NSData *sync_hop(Class cls, SEL s, NSURLRequest *r, NSURLResponse *__autoreleasing *response, NSError *__autoreleasing *error, int hop) {
    if (!r.URL) return sync_(cls, s, r, response, error);
    double at = wall();
    FrostlineNetRule *rule = meet(r);
    FrostlineNetCall *c = begun(nil, at, @"data", rule, answers(rule, r, nil));
    later(^{
        add(c, r, 0);
        give(c, r.HTTPBody, r.HTTPBody.length);
    });
    if (rule && rule->delay > 0) [NSThread sleepForTimeInterval:MIN(rule->delay, limit_of(r, nil))];
    NSURLResponse *__autoreleasing got = nil;
    NSError *__autoreleasing wrong = nil;
    NSURLRequest *next = nil;
    NSData *d = nil;
    if (!c->answered) {
        d = sync_(cls, s, r, &got, &wrong);
    } else if (rule->fail || rule->delay >= limit_of(r, nil)) {
        wrong = failure(rule->fail ?: @"timeout", r.URL);
    } else {
        got = response_of(rule, r.URL);
        next = onward(r, (NSHTTPURLResponse *)got);
        d = [r.HTTPMethod isEqualToString:@"HEAD"] ? [NSData data] : rule->body ?: [NSData data];
        if (next && hop >= HOPS) {
            next = nil;
            d = nil;
            wrong = failure(@"redirects", r.URL);
        }
    }
    double end = wall();
    NSURLResponse *last = got;
    NSError *why = d ? nil : wrong;
    later(^{
        note(c, last);
        if (d.length) take(c, d);
        finish(c, end, why);
    });
    if (next) return sync_hop(cls, s, next, response, error, hop + 1);
    if (response) *response = got;
    if (error && why) *error = why;
    return d;
}
static NSData *our_sync(Class cls, SEL s, NSURLRequest *r, NSURLResponse *__autoreleasing *response, NSError *__autoreleasing *error) {
    return sync_hop(cls, s, r, response, error, 0);
}
static id our_uploading(id session, SEL s, id what) {   // an upload's body is in no request: it is in the system's own description of the task
    id t = uploading(session, s, what), up = nil;
    for (Class c = object_getClass(what); c && c != NSObject.class && !up; c = class_getSuperclass(c)) {
        unsigned n = 0;
        Ivar *v = class_copyIvarList(c, &n);
        for (unsigned i = 0; i < n && !up; i++) {
            const char *type = ivar_getTypeEncoding(v[i]), *name = ivar_getName(v[i]);
            if (!type || type[0] != '@' || !name || (strcmp(name, "bodyData") && strcmp(name, "uploadFile"))) continue;
            id x = object_getIvar(what, v[i]);
            if ([x isKindOfClass:NSData.class] || ([x isKindOfClass:NSURL.class] && [x isFileURL])) up = x;
        }
        free(v);
    }
    if (t && up) objc_setAssociatedObject(t, &UP, up, OBJC_ASSOCIATION_RETAIN);
    return t;
}
/* what the app has besides: said in the answer, never followed */
static void other(NSString *kind, NSURLSessionTask *t) {
    NSString *url = (t.currentRequest ?: t.originalRequest).URL.absoluteString ?: @"";
    double at = wall();
    later(^{
        otherCount++;
        if (others.count < OTHERS) [others addObject:@{@"kind": kind, @"url": url, @"begin": @(at)}];
    });
}
static void our_socket(NSURLSessionTask *t, SEL s) {
    other(@"websocket", t);
    socketResume(t, s);
}
static void our_background(NSURLSessionTask *t, SEL s) {
    other(@"background", t);
    backgroundResume(t, s);
}

/* Our protocol stands first in what CFNetwork reads from a configuration. What anybody else reads is what the app put there, and a
 * configuration that CFNetwork copies does not get ours (it copies through this getter and this setter). */
static const char *cfText, *cfEnd;
static NSArray *our_classes(id configuration, SEL s) {
    NSArray *a = classesOf(configuration, s);
    const char *from = __builtin_extract_return_addr(__builtin_return_address(0));
    if (!atomic_load_explicit(&anyFake, memory_order_acquire) || from < cfText || from >= cfEnd) return a;
    return [@[FrostlineNetFake.class] arrayByAddingObjectsFromArray:a ?: @[]];
}
static void our_set_classes(id configuration, SEL s, NSArray *a) {
    if ([a containsObject:FrostlineNetFake.class]) {
        NSMutableArray *theirs = [a mutableCopy];
        [theirs removeObject:FrostlineNetFake.class];
        a = theirs;
    }
    setClasses(configuration, s, a);
}

static BOOL lead(NSString *cls, NSString *sel, const char *types, IMP ours, void *theirs) {   // only a method that takes what it took when this was written
    BOOL ofClass = [cls hasPrefix:@"+"];
    Class at = NSClassFromString(ofClass ? [cls substringFromIndex:1] : cls);
    Method m = class_getInstanceMethod(ofClass ? object_getClass(at) : at, NSSelectorFromString(sel));
    const char *e = m ? method_getTypeEncoding(m) : "";
    char a[160] = {0};
    int k = 0;
    for (; *e && k < 159; e++)
        if (*e < '0' || *e > '9') a[k++] = *e;
    if (!m || strcmp(a, types)) {
        [missing addObject:[NSString stringWithFormat:@"%@ %@", cls, sel]];
        return NO;
    }
    *(IMP *)theirs = method_getImplementation(m);
    method_setImplementation(m, ours);
    return YES;
}

static BOOL install(void) {   // once; YES when this call did it
    static dispatch_once_t once;
    __block BOOL did = NO;
    dispatch_once(&once, ^{
        did = YES;
        q = dispatch_queue_create("frostline.net", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0));
        calls = [NSMutableArray new];
        others = [NSMutableArray new];
        missing = [NSMutableArray new];
        since = wall();
        Dl_info cf;
        if (dladdr((__bridge const void *)NSURLSession.class, &cf) && cf.dli_fbase) {
            unsigned long size = 0;
            cfText = (const char *)getsegmentdata((const struct mach_header_64 *)cf.dli_fbase, "__TEXT", &size);
            cfEnd = cfText + size;
        }
        NSString *t = @"__NSCFLocalSessionTask", *f = @"NSURLSessionConfiguration";
        lead(t, @"_onqueue_resume", "v@:", (IMP)our_resume, &resume);
        lead(t, @"connection:didReceiveResponse:completion:", "v@:@@@?", (IMP)our_answered, &answered);
        lead(t, @"connection:didReceiveData:completion:", "v@:@@@?", (IMP)our_received, &received);
        lead(t, @"connection:wasRedirected:newRequest:responseCallback:", "v@:@@@@?", (IMP)our_redirected, &redirected);
        lead(t, @"_onqueue_didFinishWithError:", "v@:@", (IMP)our_finished, &finished);
        lead(t, @"_onqueue_cancel_with_error:", "v@:@", (IMP)our_cancelled, &cancelled);
        lead(@"__NSURLSessionLocal", @"_uploadTaskWithTaskForClass:", "@@:@", (IMP)our_uploading, &uploading);
        lead(@"+NSURLConnection", @"sendSynchronousRequest:returningResponse:error:", "@@:@^@^@", (IMP)our_sync, &sync_);
        lead(@"__NSURLSessionWebSocketTask", @"_onqueue_resume", "v@:", (IMP)our_socket, &socketResume);
        lead(@"__NSCFBackgroundSessionTask", @"_onqueue_resume", "v@:", (IMP)our_background, &backgroundResume);
        if (lead(f, @"setProtocolClasses:", "v@:@", (IMP)our_set_classes, &setClasses)) lead(f, @"protocolClasses", "@@:", (IMP)our_classes, &classesOf);
    });
    return did;
}

// ---------- what the host wants
static NSData *whole_file(const char *path, off_t most) {
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return nil;
    struct stat st;
    NSMutableData *d = nil;
    if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_size <= most) {
        d = [NSMutableData dataWithLength:(NSUInteger)st.st_size];
        size_t at = 0;
        ssize_t n;
        while (at < d.length && (n = read(fd, (char *)d.mutableBytes + at, d.length - at)) > 0) at += (size_t)n;
        if (at != d.length) d = nil;
    }
    close(fd);
    return d;
}

static FrostlineNetRule *rule_of(NSDictionary *o) {
    if (![o isKindOfClass:NSDictionary.class]) return nil;
    long n = [o[@"n"] isKindOfClass:NSNumber.class] ? [o[@"n"] longValue] : 0;
    if (n < 1 || n >= FAKES) return nil;
    FrostlineNetRule *r = [FrostlineNetRule new];
    r->n = (uint32_t)n;
    r->times = [o[@"times"] isKindOfClass:NSNumber.class] ? [o[@"times"] unsignedIntValue] : 0;
    r->status = [o[@"status"] isKindOfClass:NSNumber.class] ? [o[@"status"] integerValue] : 0;
    r->delay = [o[@"delay"] isKindOfClass:NSNumber.class] ? [o[@"delay"] doubleValue] : 0;
    r->method = string_of(o[@"method"]);
    r->fail = string_of(o[@"fail"]);
    r->headers = [o[@"headers"] isKindOfClass:NSDictionary.class] ? words(o[@"headers"]) : nil;
    r->body = string_of(o[@"body"]) ? [[NSData alloc] initWithBase64EncodedString:o[@"body"] options:0] : nil;
    if (string_of(o[@"regex"])) {
        r->regex = [NSRegularExpression regularExpressionWithPattern:o[@"regex"] options:NSRegularExpressionCaseInsensitive error:nil];
        if (!r->regex) return nil;
    } else {
        r->parts = [string_of(o[@"url"]) ?: @"" componentsSeparatedByString:@"*"];
    }
    return r;
}

static NSDictionary *wanted(void) {   // the host's file; nil: there is none, or it cannot be read
    NSData *d = whole_file(NET_FILE, FILE_MAX);
    NSDictionary *o = d.length ? [NSJSONSerialization JSONObjectWithData:d options:0 error:nil] : nil;
    return [o isKindOfClass:NSDictionary.class] && [o[@"fakes"] isKindOfClass:NSArray.class] ? o : nil;
}
static BOOL load(NSMutableArray<NSNumber *> *refused) {   // the fakes that are asked for now; refused: the numbers whose pattern Apple's NSRegularExpression does not take
    NSDictionary *o = wanted();
    if (!o) return NO;
    NSMutableArray<FrostlineNetRule *> *all = [NSMutableArray new];
    for (id x in [o[@"fakes"] reverseObjectEnumerator]) {   // the newest wins
        FrostlineNetRule *r = rule_of(x);
        if (r) [all addObject:r];
        else if ([x isKindOfClass:NSDictionary.class] && [x[@"n"] isKindOfClass:NSNumber.class]) [refused addObject:x[@"n"]];
    }
    os_unfair_lock_lock(&fakesLock);
    if (all.count && hitsFile < 0) {
        hitsFile = open(NET_HITS, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
        if (hitsFile >= 0) (void)!pread(hitsFile, hits, sizeof hits, 0);   // an earlier start's count goes on
    }
    fakes = all;
    os_unfair_lock_unlock(&fakesLock);
    atomic_store_explicit(&anyFake, all.count > 0, memory_order_release);
    return YES;
}

static BOOL has_web(UIView *v, int depth) {
    if (depth > 60) return NO;
    static Class web;
    if (!web) web = NSClassFromString(@"WKWebView");
    if ([v isKindOfClass:web]) return YES;
    for (UIView *s in v.subviews)
        if (has_web(s, depth + 1)) return YES;
    return NO;
}
static NSNumber *web_view(void) {   // nil: the main thread was busy, so nobody looked
    if (!NSClassFromString(@"WKWebView")) return @NO;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block BOOL found = NO;
    dispatch_async(dispatch_get_main_queue(), ^{
        for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
            if (![scene isKindOfClass:UIWindowScene.class]) continue;
            for (UIWindow *w in ((UIWindowScene *)scene).windows) found = found || has_web(w, 0);
        }
        dispatch_semaphore_signal(done);
    });
    return dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 300 * NSEC_PER_MSEC)) ? nil : @(found);
}

/* the TCP connections that are open now and belong to no call that was seen: a library's own socket, Network.framework, or a call from before (on q) */
static NSArray<NSString *> *sockets(void) {
    NSMutableSet *known = [NSMutableSet new];
    for (FrostlineNetCall *c in calls) {
        if (c->address) [known addObject:c->address];
        NSURLSessionTask *t = c->done ? nil : c->task;
        for (NSURLSessionTaskTransactionMetrics *m in t ? measured(t).transactionMetrics.copy : nil)
            if (peer(m)) [known addObject:peer(m)];
    }
    NSMutableArray *out = [NSMutableArray new];
    for (int fd = 0; fd < FDS && out.count < OTHERS; fd++) {
        int type = 0;
        socklen_t z = sizeof type;
        if (getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &z) || type != SOCK_STREAM) continue;
        struct sockaddr_storage a;
        z = sizeof a;
        char text[INET6_ADDRSTRLEN] = {0};
        if (getpeername(fd, (struct sockaddr *)&a, &z)) continue;
        int port = 0;
        if (a.ss_family == AF_INET) {
            inet_ntop(AF_INET, &((struct sockaddr_in *)&a)->sin_addr, text, sizeof text);
            port = ntohs(((struct sockaddr_in *)&a)->sin_port);
        } else if (a.ss_family == AF_INET6) {
            inet_ntop(AF_INET6, &((struct sockaddr_in6 *)&a)->sin6_addr, text, sizeof text);
            port = ntohs(((struct sockaddr_in6 *)&a)->sin6_port);
        } else {
            continue;
        }
        const char *plain = strncmp(text, "::ffff:", 7) ? text : text + 7;
        NSString *one = [NSString stringWithFormat:@"%s %d", plain, port];
        if (![known containsObject:one] && ![out containsObject:one]) [out addObject:one];
    }
    return out;
}

static NSMutableDictionary *line_of(FrostlineNetCall *c) {   // one call without its headers and bodies
    NSMutableDictionary *d = [@{@"n": @(c->n), @"leg": @(c->leg), @"method": c->method, @"url": c->url, @"kind": c->kind, @"begin": @(c->begin), @"done": @(c->done)} mutableCopy];
    if (c->status) d[@"status"] = @(c->status);
    if (c->done) d[@"end"] = @(c->end);
    d[@"size"] = @(c->size);
    d[@"sent_size"] = @(c->sentSize);
    if (c->errorDomain) d[@"error"] = @{@"domain": c->errorDomain, @"code": @(c->errorCode), @"text": c->errorText ?: @""};
    if (c->rule) d[@"fake"] = @(c->rule->n);
    if (c->cache) d[@"cache"] = @YES;
    if (c->tries > 1) d[@"tries"] = @(c->tries);
    return d;
}

/* The host's commands, off the main thread: the app may hang because of the very call that is asked about.
 *   net-load          read the fakes again (and begin to note calls)
 *   net-calls         every call that was kept, and what is not seen here
 *   net-call N LEG    one call with its headers and bodies */
void fl_net_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    NSMutableArray<NSNumber *> *refused = [NSMutableArray new];
    BOOL began = install(), loaded = began || [verb isEqualToString:@"net-load"] ? load(refused) : YES;
    if (!loaded) {
        result[@"status"] = @"no-file";
        return;
    }
    result[@"status"] = @"ok";
    result[@"began"] = @(began);
    result[@"since"] = @(since);
    result[@"from_start"] = @(fromStart);
    if (missing.count) result[@"missing"] = [missing copy];
    if (refused.count) result[@"refused"] = refused;
    if ([verb isEqualToString:@"net-call"]) {
        NSArray<NSString *> *w = [argument componentsSeparatedByString:@" "];
        long n = w[0].integerValue, leg = w.count > 1 ? w[1].integerValue : 0;
        now(^{
            for (FrostlineNetCall *c in calls) {
                if (c->n != n || c->leg != leg) continue;
                NSMutableDictionary *d = line_of(c);
                d[@"asked"] = c->asked ?: @{};
                if (c->got) d[@"got"] = c->got;
                d[@"times"] = c->times;
                if (c->address) d[@"address"] = c->address;
                if (c->sent) d[@"sent"] = [c->sent base64EncodedStringWithOptions:0];
                if (c->body) d[@"body"] = [(NSData *)c->body base64EncodedStringWithOptions:0];
                if (c->stream) d[@"sent_stream"] = @YES;
                if (c->cut) d[@"body_cut"] = @YES;
                if (c->sentCut) d[@"sent_cut"] = @YES;
                if (c->dropped) d[@"bodies_dropped"] = @YES;
                result[@"call"] = d;
            }
        });
        return;
    }
    if (![verb isEqualToString:@"net-calls"]) return;
    NSNumber *web = web_view();
    now(^{
        NSMutableArray *all = [NSMutableArray new];
        for (FrostlineNetCall *c in calls) [all addObject:line_of(c)];
        result[@"calls"] = all;
        result[@"ever"] = @(ever);
        result[@"others"] = [others copy];
        result[@"other_count"] = @(otherCount);
        result[@"sockets"] = sockets();
    });
    result[@"web"] = web ?: @"busy";
}

__attribute__((constructor)) static void fl_net_begin(void) {   // asked for before this start of the app
    if (access(NET_FILE, F_OK)) return;
    @autoreleasepool {
        NSDictionary *o = wanted();
        if (!o || [o[@"off"] isEqual:@YES]) return;   // `net clear` took everything back
        fromStart = YES;
        install();
        load(nil);
    }
}
