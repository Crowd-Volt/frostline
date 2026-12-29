// The part of `flb dev` inside the running app, for its live edits: it takes a patch from flb, loads it, and says what happened.
//
// It is in the app only while `flb dev` has live edits, and never in what a build makes: carry.py puts it into a copy of the
// finished app. It speaks with flb alone. The copy carries a number and a key (FLBLive.json); the app sends the number and a random
// one, flb answers with HMAC-SHA256(key, random number), and before that answer the app takes no order.
#import <CommonCrypto/CommonHMAC.h>
#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <arpa/inet.h>
#import <dlfcn.h>
#import <netinet/in.h>
#import <netinet/tcp.h>
#import <objc/runtime.h>
#import <sys/socket.h>

static double now(void) { return clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) / 1e6; }

static NSString *hex(const unsigned char *bytes, size_t count) {
    NSMutableString *s = [NSMutableString new];
    for (size_t i = 0; i < count; i++) [s appendFormat:@"%02x", bytes[i]];
    return s;
}

static BOOL take(int s, void *to, size_t count) {
    while (count) {
        ssize_t r = read(s, to, count);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) return NO;
        to = (char *)to + r; count -= r;
    }
    return YES;
}

static NSDictionary *takeLine(int s) {
    NSMutableData *d = [NSMutableData new]; char c;
    while (d.length < 65536 && take(s, &c, 1)) {
        if (c == '\n') { id o = [NSJSONSerialization JSONObjectWithData:d options:0 error:nil]; return [o isKindOfClass:NSDictionary.class] ? o : nil; }
        [d appendBytes:&c length:1];
    }
    return nil;
}

static dispatch_queue_t speaks;          // one line at a time: an answer, and what a block says when it runs
static BOOL say(int s, NSDictionary *what) {
    NSMutableData *d = [[NSJSONSerialization dataWithJSONObject:what options:0 error:nil] mutableCopy];
    [d appendBytes:"\n" length:1];
    __block BOOL sent = YES;
    dispatch_sync(speaks, ^{
        const char *p = d.bytes; size_t left = d.length;
        while (left) { ssize_t r = write(s, p, left); if (r < 0 && errno == EINTR) continue; if (r <= 0) { sent = NO; return; } p += r; left -= r; }
    });
    return sent;
}

static BOOL proven(NSString *key, NSString *number, id proof) {
    if (![proof isKindOfClass:NSString.class] || key.length != 64 || [proof length] != 64) return NO;
    NSData *k = [key dataUsingEncoding:NSUTF8StringEncoding], *n = [number dataUsingEncoding:NSUTF8StringEncoding];
    unsigned char mac[CC_SHA256_DIGEST_LENGTH];
    CCHmac(kCCHmacAlgSHA256, k.bytes, k.length, n.bytes, n.length, mac);
    const char *a = hex(mac, sizeof mac).UTF8String, *b = [proof UTF8String]; int differs = 0;
    if (!b || strlen(b) != 64) return NO;
    for (int i = 0; i < 64; i++) differs |= a[i] ^ b[i];
    return differs == 0;
}

/// The connection to flb, proven, or -1.
static int door(NSDictionary *card) {
    int s = socket(AF_INET, SOCK_STREAM, 0), one = 1; struct timeval wait = { 5, 0 }, forever = { 0, 0 };
    if (s < 0) return -1;
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof wait);
    struct sockaddr_in to = { .sin_len = sizeof to, .sin_family = AF_INET, .sin_port = htons([card[@"port"] intValue]), .sin_addr.s_addr = inet_addr("127.0.0.1") }, me;
    socklen_t size = sizeof me;
    if (connect(s, (struct sockaddr *)&to, sizeof to)) { close(s); return -1; }
    // nobody waits there, and the system gave us that very number: connected to ourselves
    if (!getsockname(s, (struct sockaddr *)&me, &size) && me.sin_port == to.sin_port) { close(s); return -1; }
    unsigned char random[16]; arc4random_buf(random, sizeof random); NSString *number = hex(random, sizeof random);
    say(s, @{ @"copy": card[@"copy"], @"number": number, @"pid": @(getpid()), @"app": NSBundle.mainBundle.bundleIdentifier ?: @"" });
    if (!proven(card[@"key"], number, takeLine(s)[@"proof"])) { close(s); return -1; }
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &forever, sizeof forever);
    return s;
}

/// How often a person touched the app: only an untouched one may be restarted without asking, and compared with the finished one.
static unsigned touches;
static void (*sendEvent)(id, SEL, UIEvent *);
static void countEvent(id self, SEL name, UIEvent *event) { if (event.type == UIEventTypeTouches || event.type == UIEventTypePresses) touches++; sendEvent(self, name, event); }
static void countTouches(void) {
    Method m = class_getInstanceMethod(UIWindow.class, @selector(sendEvent:));      // every touch comes through it, whoever sent it
    sendEvent = (void (*)(id, SEL, UIEvent *))method_setImplementation(m, (IMP)countEvent);
}

/// Which changed parts of the patches have run (livediff's Marks): one byte each. A number is given once in the life of an app. The first time a
/// part runs, flb hears of it by itself: numbers that come within a tenth of a second go in one line.
static unsigned char ran[1 << 16];
static int line = -1;                    // the proven connection; only touched on `tells`
static dispatch_queue_t tells;
static NSMutableArray *news;
__attribute__((visibility("default"))) void flb_live_mark(uint32_t number) {
    if (number >= sizeof ran || __atomic_exchange_n(&ran[number], 1, __ATOMIC_RELAXED)) return;
    dispatch_async(tells, ^{
        [news addObject:@(number)];
        if (news.count > 1) return;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC / 10), tells, ^{ NSArray *all = news; news = [NSMutableArray new]; if (line >= 0) say(line, @{ @"ran": all }); });
    });
}
static NSArray *marks(NSDictionary *order) {
    NSMutableArray *found = [NSMutableArray new];
    for (id n in [order[@"marks"] isKindOfClass:NSArray.class] ? order[@"marks"] : @[]) {
        unsigned long number = [n isKindOfClass:NSNumber.class] ? [n unsignedLongValue] : sizeof ran;
        if (number < sizeof ran && __atomic_load_n(&ran[number], __ATOMIC_RELAXED)) [found addObject:n];
    }
    return found;
}

/// Where the page stands, for the comparison with the finished app: one that is longer than the screen may be scrolled to another place there, and a text field may have the keyboard.
/// Rectangles and points of the screen. On the main thread.
static CGRect keyboard;                  // where it is, or will be in a moment; empty when there is none
static NSArray *box(CGRect r) {
    if (CGRectIsNull(r) || !isfinite(r.origin.x + r.origin.y + r.size.width + r.size.height)) r = CGRectZero;
    return @[ @(r.origin.x), @(r.origin.y), @(r.size.width), @(r.size.height) ];
}
static void stands(UIView *v, CGRect all, CGRect open, NSMutableDictionary *said) {
    if (v.hidden || v.alpha < 0.01) return;
    if (v.isFirstResponder && [v conformsToProtocol:@protocol(UITextInput)]) {
        UITextRange *at = ((id<UITextInput>)v).selectedTextRange; said[@"field"] = box([v convertRect:v.bounds toView:nil]);
        if (at) said[@"caret"] = box(CGRectInset([v convertRect:[(id<UITextInput>)v caretRectForPosition:at.end] toView:nil], -3, -3));
    }
    if ([v isKindOfClass:UITextField.class]) return;        // while somebody can write in it, it has a scroll view of its own
    if ([v isKindOfClass:UIScrollView.class]) {        // its own coordinates are those of what it holds: `zero` is where that begins, also inside of another one that is scrolled
        UIScrollView *s = (UIScrollView *)v; CGPoint zero = [s convertPoint:CGPointZero toView:nil];
        all = CGRectIntersection(all, [s convertRect:s.bounds toView:nil]); open = CGRectIntersection(open, [s convertRect:UIEdgeInsetsInsetRect(s.bounds, s.adjustedContentInset) toView:nil]);
        if (isfinite(zero.x + zero.y)) [said[@"scrolled"] addObject:@{ @"all": box(all), @"open": box(open), @"zero": @[ @(zero.x), @(zero.y) ] }];
    }
    for (UIView *w in v.subviews) stands(w, all, open, said);
}
static NSDictionary *places(void) {
    NSMutableDictionary *said = [@{ @"scrolled": [NSMutableArray new], @"keyboard": box(keyboard) } mutableCopy];
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes)
        if ([scene isKindOfClass:UIWindowScene.class]) for (UIWindow *w in ((UIWindowScene *)scene).windows) if (w.windowLevel == UIWindowLevelNormal) stands(w, w.bounds, w.bounds, said);
    return said;
}
static void watchKeyboard(void) {
    for (NSString *name in @[ UIKeyboardWillShowNotification, UIKeyboardWillHideNotification ])
        [NSNotificationCenter.defaultCenter addObserverForName:name object:nil queue:nil usingBlock:^(NSNotification *n) { keyboard = [name isEqual:UIKeyboardWillHideNotification] ? CGRectZero : [n.userInfo[UIKeyboardFrameEndUserInfoKey] CGRectValue]; }];
}

/// The second tick of the display after a change: the change was given to the screen before it.
@interface FLBLiveTick : NSObject { @public void (^done)(void); CADisplayLink *link; int count; } @end
@implementation FLBLiveTick
- (void)tick { if (++count == 2) { [link invalidate]; done(); } }
@end

/// Load the patch at `path` and have it draw. The answer is given when it is on the screen.
static void load(NSString *path, void (^answer)(NSDictionary *)) {
    NSMutableDictionary *said = [NSMutableDictionary new]; double start = now();
    void *image = dlopen(path.fileSystemRepresentation, RTLD_NOW | RTLD_LOCAL);
    if (!image) { said[@"error"] = @(dlerror() ?: "it does not load"); answer(said); return; }
    double loaded = now(); said[@"load_ms"] = @(loaded - start);
    const char *(*redraw)(void) = (const char *(*)(void))dlsym(image, "flb_live_redraw");
    @try { const char *why = redraw ? redraw() : "the patch cannot redraw"; if (why) said[@"redraw"] = @(why); }
    @catch (NSException *e) { said[@"error"] = [NSString stringWithFormat:@"%@: %@", e.name, e.reason]; answer(said); return; }
    double drawn = now(); said[@"draw_ms"] = @(drawn - loaded);
    FLBLiveTick *t = [FLBLiveTick new];
    t->done = ^{ said[@"frame_ms"] = @(now() - drawn); answer(said); };
    t->link = [CADisplayLink displayLinkWithTarget:t selector:@selector(tick)];
    [t->link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
}

static void work(NSDictionary *card) {
    for (int turn = 0;;) {
        int s = door(card);
        if (s < 0) { usleep(300000); continue; }
        dispatch_sync(tells, ^{ line = s; });
        for (NSDictionary *order; (order = takeLine(s));) {
            NSUInteger size = [order[@"size"] unsignedLongValue];
            if (!size || size > 256u << 20) {
                NSMutableDictionary *answer = [@{ @"id": order[@"id"] ?: @0, @"alive": @YES, @"ran": marks(order), @"touches": @(touches) } mutableCopy];
                if ([order[@"places"] isEqual:@YES]) {
                    __block NSDictionary *found = nil; dispatch_semaphore_t ready = dispatch_semaphore_create(0);
                    dispatch_async(dispatch_get_main_queue(), ^{ @try { found = places(); } @catch (NSException *e) { } dispatch_semaphore_signal(ready); });
                    if (!dispatch_semaphore_wait(ready, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC)) && found) answer[@"places"] = found;
                }
                if (!say(s, answer)) break;
                continue;
            }
            NSMutableData *patch = [NSMutableData dataWithLength:size];
            if (!take(s, patch.mutableBytes, size)) break;
            NSString *path = [NSTemporaryDirectory() stringByAppendingFormat:@"flb-live-%d-%d.bundle", getpid(), ++turn];
            [patch writeToFile:path atomically:NO];
            __block NSDictionary *said = nil; dispatch_semaphore_t ready = dispatch_semaphore_create(0);
            dispatch_async(dispatch_get_main_queue(), ^{ load(path, ^(NSDictionary *a) { said = a; dispatch_semaphore_signal(ready); }); });
            BOOL late = dispatch_semaphore_wait(ready, dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_SEC)) != 0;
            NSMutableDictionary *answer = late ? [@{ @"error": @"the app's main thread did not get to it in 20 s", @"late": @YES } mutableCopy] : [said mutableCopy];
            answer[@"id"] = order[@"id"] ?: @0; answer[@"ran"] = marks(order);
            unlink(path.fileSystemRepresentation);
            if (!say(s, answer)) break;
        }
        dispatch_sync(tells, ^{ line = -1; });
        close(s);
    }
}

__attribute__((constructor)) static void begin(void) {
    if ([NSBundle.mainBundle.bundlePath hasSuffix:@".appex"]) return;
    NSData *d = [NSData dataWithContentsOfFile:[NSBundle.mainBundle.bundlePath stringByAppendingPathComponent:@"FLBLive.json"]];
    NSDictionary *card = d ? [NSJSONSerialization JSONObjectWithData:d options:0 error:nil] : nil;
    if (![card isKindOfClass:NSDictionary.class] || ![card[@"key"] isKindOfClass:NSString.class] || ![card[@"copy"] isKindOfClass:NSString.class]) return;
    speaks = dispatch_queue_create("flb.live.speaks", DISPATCH_QUEUE_SERIAL); tells = dispatch_queue_create("flb.live.tells", DISPATCH_QUEUE_SERIAL); news = [NSMutableArray new];
    countTouches(); watchKeyboard();
    [NSThread detachNewThreadWithBlock:^{ work(card); }];
}
