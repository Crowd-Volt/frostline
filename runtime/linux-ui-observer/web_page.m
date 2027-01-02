/* The page in an app's web view, for `frostline device web`: which pages are on the screen, a script run in one of them, and what it writes to its
 * console.
 *
 * WebKit's public call does it (-[WKWebView callAsyncJavaScript:arguments:inFrame:inContentWorld:completionHandler:]), from the app's own side: the
 * page needs not be inspectable, and the app needs no change. The script runs in the page's own world, where its variables are, and as a user's
 * script: a Content-Security-Policy does not refuse it. What it gives is made JSON inside the page (SHOW), cut there, and the text of a password
 * field is taken out of it.
 *
 * The console. Nothing of the page is changed until somebody asks. The first question puts a list behind console.log and its like, and has WebKit do the
 * same at the start of every page that this web view loads later. What was written before is not known; a reload tells it.
 *
 * Not seen: a page in another program's view (SFSafariViewController, a payment sheet), and a frame inside a page. */
#import <UIKit/UIKit.h>
#import <objc/runtime.h>

@interface NSObject (FrostlineWebPage)      // WKWebView's, WKContentWorld's, WKWebViewConfiguration's, WKUserContentController's and WKUserScript's
- (void)callAsyncJavaScript:(NSString *)body arguments:(NSDictionary *)arguments inFrame:(id)frame inContentWorld:(id)world
          completionHandler:(void (^)(id value, NSError *error))done;
+ (id)pageWorld;
- (id)configuration;
- (id)userContentController;
- (void)addUserScript:(id)script;
- (id)initWithSource:(NSString *)source injectionTime:(NSInteger)time forMainFrameOnly:(BOOL)only;
- (NSURL *)URL;
- (BOOL)isLoading;
@end

enum { PAGES = 16, WORDS = 2000 };      // web views of one answer, characters of a title or an address

// A value of the page as JSON: {"type": ..., "value": ..., "cut": true when something is missing}
static NSString *const SHOW =
@"const show=(all)=>{let left=60000,cut=false;const above=[];"
"const secrets=[...document.querySelectorAll('input')].filter(e=>e.value&&(/^password$/i.test(e.type)||/(^|\\s)(cc-[a-z-]+|one-time-code)(\\s|$)/i.test(e.getAttribute('autocomplete')||''))).map(e=>e.value);"
"const text=(s,most)=>{for(const one of secrets){if(one.length>3||s===one)s=s.split(one).join('(hidden)');}"
"most=Math.min(most,Math.max(0,left));if(s.length>most){s=s.slice(0,most)+'...';cut=true;}left-=s.length+4;return s;};"
"const kind=v=>v===null?'null':typeof Node!=='undefined'&&v instanceof Node?'element':Array.isArray(v)?'array':v instanceof Error?'error':typeof v;"
"const walk=(v,deep)=>{if(left<=0){cut=true;return '(cut)';}left-=4;"
"switch(typeof v){case 'string':return text(v,20000);case 'number':return isFinite(v)?v:String(v);case 'boolean':return v;case 'undefined':return null;"
"case 'bigint':return text(String(v),1000);case 'symbol':return text(String(v),200);case 'function':return text('(function '+(v.name||'without a name')+')',200);}"
"if(v===null)return null;if(v===window)return '(window)';"
"if(kind(v)==='element')return v.nodeType===1?text(v.outerHTML,500):v.nodeType===9?'(document)':text(v.textContent||'',500);"
"if(v instanceof Error)return text(String(v),2000);if(v instanceof Date)return isNaN(v)?'(no date)':v.toISOString();"
"if(above.includes(v))return '(it holds itself)';if(deep>6){cut=true;return '(more)';}"
"above.push(v);let out;try{"
"if(v instanceof Map)out=[...v].slice(0,1000).map(p=>walk(p,deep+1));"
"else if(Array.isArray(v)||v instanceof Set||v instanceof NodeList||v instanceof HTMLCollection||ArrayBuffer.isView(v)&&!(v instanceof DataView)){const some=[...v];if(some.length>1000)cut=true;out=some.slice(0,1000).map(o=>walk(o,deep+1));}"
"else{out={};const keys=Object.keys(v);if(keys.length>200)cut=true;for(const k of keys.slice(0,200)){let one;try{one=v[k];}catch(e){one='(it throws)';}if(one!==undefined)out[text(k,200)]=walk(one,deep+1);}}"
"}finally{above.pop();}return out;};"
"const value=walk(all,0);return JSON.stringify({type:kind(all),value,cut});};\n";

// The list behind the console, as a script at the start of a page and now: the newest 300 lines
static NSString *const KEEP =
@"(()=>{if(window.__frostlineConsole)return;const kept=[];let n=0;"
"const word=v=>{try{if(typeof v==='string')return v;if(v instanceof Error)return v.stack&&!v.stack.includes(v.message)?String(v)+'\\n'+v.stack:v.stack||String(v);"
"if(typeof v==='object'&&v!==null){const s=JSON.stringify(v);if(s!==undefined)return s;}return String(v);}catch(e){return Object.prototype.toString.call(v);}};"
"const note=(level,words)=>{n++;kept.push({at:Date.now(),level,text:words.map(word).join(' ').slice(0,2000)});if(kept.length>300)kept.shift();};"
"for(const level of ['log','info','warn','error','debug']){const real=console[level];if(typeof real!=='function')continue;"
"console[level]=function(...words){try{note(level,words);}catch(e){}return real.apply(this,words);};}"
"window.addEventListener('error',e=>{if(e.target!==window&&e.target&&(e.target.src||e.target.href))note('error',['did not load: '+(e.target.src||e.target.href)]);"
"else note('error',[(e.message||'error')+(e.filename?' ('+e.filename+':'+e.lineno+')':'')]);},true);"
"window.addEventListener('unhandledrejection',e=>{note('error',['a promise was rejected and nobody took it:',e.reason]);});"
"Object.defineProperty(window,'__frostlineConsole',{value:{kept,count:()=>n}});})();\n";

// The web views below V, the one in front first. Each with what is seen of it: points of the screen, less than 0 when something else lies over its middle.
static void find(UIView *v, Class kind, UIWindow *w, NSMutableArray<NSArray *> *out) {
    if (v.hidden || v.alpha < .01 || out.count >= PAGES) return;
    if ([v isKindOfClass:kind]) {
        CGRect seen = CGRectIntersection([v convertRect:v.bounds toView:nil], w.bounds);
        if (CGRectIsNull(seen) || seen.size.width < 1 || seen.size.height < 1) return;
        double points = seen.size.width * seen.size.height;
        BOOL open = [[w hitTest:CGPointMake(CGRectGetMidX(seen), CGRectGetMidY(seen)) withEvent:nil] isDescendantOfView:v];
        [out addObject:@[v, @(open ? points : points - 1e9)]];
        return;
    }
    for (UIView *child in v.subviews.reverseObjectEnumerator) find(child, kind, w, out);
}

// The one that a person looks at first: nothing over it, and the largest
static NSArray<UIView *> *pages(void) {
    NSMutableArray *all = [NSMutableArray new], *out = [NSMutableArray new], *windows = [NSMutableArray new];
    Class kind = NSClassFromString(@"WKWebView");
    if (!kind) return out;
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes)
        if ([scene isKindOfClass:UIWindowScene.class]) [windows addObjectsFromArray:((UIWindowScene *)scene).windows];
    [windows sortWithOptions:NSSortStable usingComparator:^(UIWindow *a, UIWindow *b) { return a.windowLevel < b.windowLevel ? NSOrderedAscending : a.windowLevel > b.windowLevel ? NSOrderedDescending : NSOrderedSame; }];
    for (UIWindow *w in windows.reverseObjectEnumerator) find(w, kind, w, all);
    [all sortWithOptions:NSSortStable usingComparator:^(NSArray *a, NSArray *b) { return [b[1] compare:a[1]]; }];
    for (NSArray *one in all) [out addObject:one[0]];
    return out;
}

static NSString *words(NSString *s) {
    return ![s isKindOfClass:NSString.class] ? @"" : s.length > WORDS ? [s substringToIndex:[s rangeOfComposedCharacterSequenceAtIndex:WORDS].location] : s;
}

static NSDictionary *told(UIView *web) {
    CGRect r = [web convertRect:web.bounds toView:nil];
    NSMutableArray *at = [NSMutableArray new];
    for (NSNumber *n in @[@(r.origin.x), @(r.origin.y), @(r.size.width), @(r.size.height)]) [at addObject:isfinite(n.doubleValue) ? @(round(n.doubleValue)) : @0];
    return @{@"title": words([web valueForKey:@"title"]), @"url": words([web URL].absoluteString), @"loading": @([web isLoading]), @"at": at};
}

static void keepConsole(UIView *web) {
    static char asked;
    id controller = [[web configuration] userContentController];
    if (!controller || objc_getAssociatedObject(controller, &asked)) return;
    objc_setAssociatedObject(controller, &asked, @YES, OBJC_ASSOCIATION_RETAIN);
    [controller addUserScript:[[NSClassFromString(@"WKUserScript") alloc] initWithSource:KEEP injectionTime:0 /* at document start */ forMainFrameOnly:YES]];
}

static void ask(UIView *web, NSString *body, void (^done)(id value, NSError *error)) {
    [web callAsyncJavaScript:body arguments:@{} inFrame:nil inContentWorld:[NSClassFromString(@"WKContentWorld") pageWorld] completionHandler:done];
}

static NSString *thrown(NSError *error) {      // what the script said of itself; nil when WebKit could not run it
    NSString *message = error.userInfo[@"WKJavaScriptExceptionMessage"];
    return [message isKindOfClass:NSString.class] ? message : nil;
}

/* SCRIPT is an expression, or statements that end in `return VALUE`. The page's own parser says which: a function that returns before the
 * expression runs nothing of it, and throws when it cannot be read. */
static void runScript(UIView *web, NSString *script, void (^done)(id value, NSError *error)) {
    NSString *expression = [NSString stringWithFormat:@"%@return show(await (%@\n));", SHOW, script];
    ask(web, [@"return '';\n" stringByAppendingString:expression], ^(id nothing, NSError *error) {
        if (error && !thrown(error)) done(nil, error);
        else ask(web, !error ? expression : [NSString stringWithFormat:@"%@const all=await (async()=>{%@\n})();return show(all);", SHOW, script], done);
    });
}

/* The host's commands, off the main thread. JSON: {"page": 1 for the first of the list, "script": ..., "wait_ms": ...}
 *   web-list       the pages on the screen
 *   web-run        runs SCRIPT and waits for a promise that it gives
 *   web-console    what the page wrote to its console since the first such question */
void fl_web_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    NSDictionary *o = [NSJSONSerialization JSONObjectWithData:[argument dataUsingEncoding:NSUTF8StringEncoding] ?: NSData.data options:0 error:NULL];
    if (![o isKindOfClass:NSDictionary.class]) o = @{};
    NSString *script = [o[@"script"] isKindOfClass:NSString.class] ? o[@"script"] : @"";
    NSUInteger end = [script rangeOfCharacterFromSet:[[NSCharacterSet characterSetWithCharactersInString:@"; \n\t"] invertedSet] options:NSBackwardsSearch].location;
    script = end == NSNotFound ? @"" : [script substringToIndex:end + 1];      // `document.title;` is an expression too
    long page = [o[@"page"] isKindOfClass:NSNumber.class] ? [o[@"page"] longValue] : 1;
    double wait = [o[@"wait_ms"] isKindOfClass:NSNumber.class] ? [o[@"wait_ms"] doubleValue] : 5000;
    dispatch_semaphore_t over = dispatch_semaphore_create(0);
    NSMutableDictionary *said = [NSMutableDictionary new];      // written on the main thread before OVER, or by nobody who is still listened to
    void (^done)(id, NSError *) = ^(id value, NSError *error) {
        if (error) said[@"message"] = words(thrown(error) ?: error.localizedDescription);
        else if ([value isKindOfClass:NSString.class]) said[@"answer"] = value;
        said[@"status"] = !error ? @"ok" : thrown(error) ? @"threw" : @"failed";
        dispatch_semaphore_signal(over);
    };
    dispatch_async(dispatch_get_main_queue(), ^{
        NSString *status = nil;
        @try {
            NSArray<UIView *> *all = pages();
            if ([verb isEqual:@"web-list"]) {
                NSMutableArray *list = [NSMutableArray new];
                for (UIView *web in all) [list addObject:told(web)];
                said[@"pages"] = list;
                status = @"ok";
            } else if (page < 1 || page > (long)all.count) {
                said[@"count"] = @(all.count);
                status = @"no-page";
            } else if (![all[page - 1] respondsToSelector:@selector(callAsyncJavaScript:arguments:inFrame:inContentWorld:completionHandler:)]) {
                status = @"unsupported";
            } else if ([verb isEqual:@"web-run"]) {
                runScript(all[page - 1], script, done);
            } else if ([verb isEqual:@"web-console"]) {
                keepConsole(all[page - 1]);
                ask(all[page - 1], [NSString stringWithFormat:@"const began=!window.__frostlineConsole;%@%@const all=window.__frostlineConsole;"
                                                               "return show({began,count:all.count(),lines:all.kept});", SHOW, KEEP], done);
            } else status = @"unsupported";
        } @catch (NSException *e) { status = @"unsupported"; }
        if (!status) return;
        said[@"status"] = status;
        dispatch_semaphore_signal(over);
    });
    if (dispatch_semaphore_wait(over, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(MIN(MAX(wait, 100), 240000) * NSEC_PER_MSEC)))) result[@"status"] = @"timeout";
    else [result addEntriesFromDictionary:said];
}
