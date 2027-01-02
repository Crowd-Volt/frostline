/* An app's background task, run now, for `frostline device background-task`.
 *
 * iOS decides by itself when it gives an app a moment in the background (BGTaskScheduler), and in a simulator never: each request is refused with
 * BGTaskSchedulerErrorCodeUnavailable. That stays so here; the app sees what it would see in Apple's. What the app registered lies in Apple's
 * scheduler all the same: an identifier, a queue and the handler. On a command, and only then, a task of Apple's own class is made for an identifier
 * and given to that handler on that queue, as iOS does on an iPhone. Apple's task tells us when the app says that it is done, and with what.
 *
 * Not as on an iPhone: the app is not started for it and stays where it is, in front or not, and no time limit ends it. */
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <pthread.h>

#include "linux_time.h"

@interface NSObject (FrostlineBackgroundTasks)      // BGTaskScheduler's, _BGTaskSchedulerRegistration's and BGTask's
+ (id)sharedScheduler;
- (NSDictionary *)_registrations;
- (dispatch_queue_t)queue;
- (id)launchHandler;
- (id)_initWithIdentifier:(NSString *)identifier activity:(id)activity;
- (void)_setHandlerQueue:(dispatch_queue_t)queue;
- (void)_setCompletionHandler:(void (^)(BOOL success))handler;
- (void (^)(void))expirationHandler;
@end

@interface FrostlineTaskRun : NSObject
@property id task;      // held until the app is done with it, as the scheduler does
@property NSString *kind;
@property double began, ended;
@property BOOL done, success, expired;
@end
@implementation FrostlineTaskRun
@end

static NSMutableDictionary<NSString *, FrostlineTaskRun *> *runs;      // the last one of each identifier
static Class kindClass(NSString *kind) {
    return [kind isEqual:@"refresh"] ? NSClassFromString(@"BGAppRefreshTask") : [kind isEqual:@"processing"] ? NSClassFromString(@"BGProcessingTask") : Nil;
}
static id noActivity(__unused id task, __unused SEL name) { return nil; }

static NSString *run(NSString *identifier, NSString *kind) {
    Class class = kindClass(kind), base = NSClassFromString(@"BGTask");
    id registration = [[NSClassFromString(@"BGTaskScheduler") sharedScheduler] _registrations][identifier];
    if (!registration) return @"not-registered";
    for (NSString *name in @[@"_initWithIdentifier:activity:", @"_setHandlerQueue:", @"_setCompletionHandler:", @"expirationHandler"])
        if (![class instancesRespondToSelector:NSSelectorFromString(name)]) return @"unsupported";
    if (![registration respondsToSelector:@selector(queue)] || ![registration respondsToSelector:@selector(launchHandler)]) return @"unsupported";
    FrostlineTaskRun *last = runs[identifier];
    if (last && !last.done) return @"running";
    // A refresh task asks for this at its end; a simulator's class has no such method, and the app would end
    class_addMethod(base, NSSelectorFromString(@"_activity"), (IMP)noActivity, "@@:");
    void (^handler)(id) = [registration launchHandler];
    dispatch_queue_t queue = [registration queue] ?: dispatch_get_global_queue(QOS_CLASS_BACKGROUND, 0);
    id task = [[class alloc] _initWithIdentifier:identifier activity:nil];
    if (!handler || !task) return @"unsupported";
    FrostlineTaskRun *now = [FrostlineTaskRun new];
    now.task = task;
    now.kind = kind;
    now.began = host_ms();
    [task _setHandlerQueue:queue];
    [task _setCompletionHandler:^(BOOL success) {
        now.success = success;
        now.ended = host_ms();
        now.done = YES;
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ now.task = nil; });      // not from within its own method
    }];
    runs[identifier] = now;
    dispatch_async(queue, ^{ handler(task); });
    return @"ok";
}

static NSString *expire(NSString *identifier) {
    FrostlineTaskRun *now = runs[identifier];
    id task = now.task;
    if (now.done) return @"ok";      // it was done a moment before its time was over: its state says so
    if (!task) return @"not-running";
    void (^handler)(void) = [task expirationHandler];
    if (!handler) return @"no-expiration-handler";
    now.expired = YES;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), handler);
    return @"ok";
}

static NSDictionary *told(FrostlineTaskRun *now) {
    BOOL done = now.done, success = now.success, expired = now.expired;
    return @{@"kind": now.kind, @"done": @(done), @"success": @(success), @"expired": @(expired), @"ms": @((done ? now.ended : host_ms()) - now.began)};
}

/* The host's commands, off the main thread, one at a time (the lock). JSON: {"id": ..., "kind": "refresh" or "processing"}
 *   task-list      what the app registered, its background modes, and the runs so far
 *   task-run       gives the handler of ID a task of KIND, and does not wait for it
 *   task-state     the run of ID
 *   task-expire    tells the running task of ID that its time is over, as iOS does */
void fl_background_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    static pthread_mutex_t one = PTHREAD_MUTEX_INITIALIZER;
    NSDictionary *o = [NSJSONSerialization JSONObjectWithData:[argument dataUsingEncoding:NSUTF8StringEncoding] ?: NSData.data options:0 error:NULL];
    NSString *identifier = [o isKindOfClass:NSDictionary.class] ? o[@"id"] : nil, *kind = identifier ? o[@"kind"] : nil;
    pthread_mutex_lock(&one);
    @try {
        if (!runs) runs = [NSMutableDictionary new];
        if (!NSClassFromString(@"BGTaskScheduler")) {
            result[@"status"] = @"not-linked";
        } else if ([verb isEqual:@"task-list"]) {
            NSMutableDictionary *all = [NSMutableDictionary new];
            for (NSString *name in runs) all[name] = told(runs[name]);
            id modes = [NSBundle.mainBundle objectForInfoDictionaryKey:@"UIBackgroundModes"];
            result[@"registered"] = [[[NSClassFromString(@"BGTaskScheduler") sharedScheduler] _registrations].allKeys sortedArrayUsingSelector:@selector(compare:)] ?: @[];
            result[@"modes"] = [modes isKindOfClass:NSArray.class] ? modes : @[];
            result[@"runs"] = all;
            result[@"status"] = @"ok";
        } else if (![identifier isKindOfClass:NSString.class]) {
            result[@"status"] = @"unsupported";
        } else if ([verb isEqual:@"task-run"]) {
            result[@"status"] = [kind isKindOfClass:NSString.class] ? run(identifier, kind) : @"unsupported";
        } else if ([verb isEqual:@"task-expire"]) {
            result[@"status"] = expire(identifier);
        } else if (runs[identifier]) {
            result[@"run"] = told(runs[identifier]);
            result[@"status"] = @"ok";
        } else {
            result[@"status"] = @"not-running";
        }
    } @catch (NSException *e) {      // Apple's scheduler is not as it was: nothing is held
        result[@"status"] = @"unsupported";
    }
    pthread_mutex_unlock(&one);
}
