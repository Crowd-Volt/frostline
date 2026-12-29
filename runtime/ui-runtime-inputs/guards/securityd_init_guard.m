#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#import <dispatch/dispatch.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <stdatomic.h>
#include <unistd.h>
#include <stdio.h>
#include <string.h>
/* The genuine CKSyncEngine constructor can return SQLite BUSY while securityd's
 * startup database work is active. Its NSBlockOperation is then finished with
 * no engines, so a preflight's dependency is already satisfied and its unlock
 * retry spins. Retry ONLY this transient constructor error, asynchronously on
 * the controller's own serial queue. Preflight waits on that result. Genuine
 * local SecItem operations and all database contents remain untouched. */
typedef void (^Completion)(NSError *);
@interface FLPreflightWaiter : NSObject
@property(copy) Completion completion;
@property BOOL delay;
@end
@implementation FLPreflightWaiter
@end
@interface FLInitState : NSObject
@property BOOL pending;
@property BOOL awaitingFirstInit;
@property BOOL succeeded;
@property unsigned attempts;
@property(strong) NSError *terminalError;
@property(strong) id privateDB;
@property(strong) id sharedDB;
@property(strong) NSMutableArray *initialCompletions;
@property(strong) NSMutableArray<FLPreflightWaiter *> *preflightWaiters;
@end
@implementation FLInitState
- (instancetype)init { if((self=[super init])){_initialCompletions=[NSMutableArray new];_preflightWaiters=[NSMutableArray new];}return self; }
@end
static void (*originalPreflight)(id,SEL,Completion,BOOL);
static void (*originalInit)(id,SEL,id,id,Completion);
static Ivar initOperation;
static char stateKey;
static _Atomic unsigned evidenceCount;
static id get(id value,const char *name) {return ((id(*)(id,SEL))objc_msgSend)(value,sel_registerName(name));}
static FLInitState *stateFor(id self) {
 @synchronized(self) {
  FLInitState *state=objc_getAssociatedObject(self,&stateKey);
  if(!state){state=[FLInitState new];objc_setAssociatedObject(self,&stateKey,state,OBJC_ASSOCIATION_RETAIN_NONATOMIC);}
  return state;
 }
}
static void evidence(const char *event,FLInitState *state,NSError *error) {
 if(atomic_fetch_add(&evidenceCount,1)<64)
  fprintf(stderr,"frostline-kcsharing %s attempts=%u error_domain=%s error_code=%ld\n",event,state.attempts,error ? error.domain.UTF8String : "none",(long)error.code);
}
static void settle(id self,FLInitState *state,NSError *error) {
 state.pending=NO;state.terminalError=error;
 state.succeeded=!error && get(self,"privateSyncEngine") && get(self,"sharedSyncEngine");
 if(!error && !state.succeeded)error=[NSError errorWithDomain:@"CKErrorDomain" code:6 userInfo:nil];
 state.terminalError=error;evidence(state.succeeded ? "init-ready" : "init-failed",state,error);
 NSArray *initial=[state.initialCompletions copy];[state.initialCompletions removeAllObjects];
 NSArray<FLPreflightWaiter *> *preflights=[state.preflightWaiters copy];[state.preflightWaiters removeAllObjects];
 state.privateDB=nil;state.sharedDB=nil;
 for(Completion completion in initial)completion(error);
 for(FLPreflightWaiter *waiter in preflights) {
  if(error){if(waiter.completion)waiter.completion(error);}
  else originalPreflight(self,sel_registerName("preflightWithCompletion:delay:"),waiter.completion,waiter.delay);
 }
}
static void attemptInit(id self,SEL cmd,FLInitState *state) {
 state.attempts++;
 originalInit(self,cmd,state.privateDB,state.sharedDB,^(NSError *error){
  dispatch_queue_t queue=get(self,"queue");
  dispatch_async(queue,^{
   BOOL busy=error && [error.domain isEqualToString:@"com.apple.utilities.sqlite3"] && error.code==5;
   if(busy && state.attempts<8) {
    unsigned delayMS=25u<<(state.attempts-1);if(delayMS>1000)delayMS=1000;
    evidence("sqlite-busy-retry",state,error);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,(int64_t)delayMS*1000000),queue,^{attemptInit(self,cmd,state);});
   } else settle(self,state,error);
  });
 });
}
static void initEngines(id self,SEL cmd,id privateDB,id sharedDB,Completion completion) {
 dispatch_queue_t queue=get(self,"queue");
 dispatch_async(queue,^{
  FLInitState *state=stateFor(self);
  /* Later account/lock lifecycle initialization keeps the native behavior. */
  if(state.succeeded){originalInit(self,cmd,privateDB,sharedDB,completion);return;}
  if(state.pending) {
   if(state.privateDB==privateDB && state.sharedDB==sharedDB) {
    if(completion)[state.initialCompletions addObject:[completion copy]];
   } else originalInit(self,cmd,privateDB,sharedDB,completion);
   return;
  }
  state.awaitingFirstInit=NO;state.pending=YES;state.attempts=0;state.terminalError=nil;state.privateDB=privateDB;state.sharedDB=sharedDB;
  if(completion)[state.initialCompletions addObject:[completion copy]];
  attemptInit(self,cmd,state);
 });
}
static void preflight(id self,SEL cmd,Completion completion,BOOL delay) {
 dispatch_queue_t queue=get(self,"queue");
 dispatch_async(queue,^{
  FLInitState *state=stateFor(self);
  if(state.pending) {
   FLPreflightWaiter *waiter=[FLPreflightWaiter new];waiter.completion=completion;waiter.delay=delay;
   [state.preflightWaiters addObject:waiter];evidence("preflight-deferred",state,nil);return;
  }
  if(state.terminalError && (!get(self,"privateSyncEngine") || !get(self,"sharedSyncEngine"))) {
   /* Exhaustion or non-BUSY failures retain the genuine constructor error.
    * Never fabricate successful CloudKit or keychain results. */
   if(completion)completion(state.terminalError);return;
  }
  NSOperation *op=object_getIvar(self,initOperation);
  if(!get(self,"privateSyncEngine") && !get(self,"sharedSyncEngine") && op.finished && !state.succeeded) {
   FLPreflightWaiter *waiter=[FLPreflightWaiter new];waiter.completion=completion;waiter.delay=delay;
   [state.preflightWaiters addObject:waiter];evidence("preflight-awaiting-first-init",state,nil);
   if(!state.awaitingFirstInit) {
    state.awaitingFirstInit=YES;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,5000000000ll),queue,^{
     if(state.awaitingFirstInit && !state.pending && state.attempts==0)
      settle(self,state,[NSError errorWithDomain:@"CKErrorDomain" code:6 userInfo:nil]);
    });
   }
   return;
  }
  originalPreflight(self,cmd,completion,delay);
 });
}
/* known places (begin): where preflightWithCompletion:delay: stands in the services whose two methods were read: iOS 26.5 (23F77) and
 * 27.2 (24B8117). They make the same calls in the same order there, with the same types and the same variables. */
static int known_place(unsigned long place) { return place==0x4d8b8||place==0x40fb0; }
/* known places (end) */
__attribute__((constructor)) static void install(void) {
 char path[4096];uint32_t length=sizeof(path);if(_NSGetExecutablePath(path,&length))return;
 const char *last=strrchr(path,'/');if(strcmp(last ? last+1 : path,"securityd"))return;
 Class cls=objc_getClass("KCSharingSyncController");
 Method p=class_getInstanceMethod(cls,sel_registerName("preflightWithCompletion:delay:"));
 Method i=class_getInstanceMethod(cls,sel_registerName("initSyncEnginesWithPrivateDB:sharedDB:withCompletion:"));
 initOperation=class_getInstanceVariable(cls,"_initializeEnginesOperation");Dl_info image={0};IMP imp=p ? method_getImplementation(p) : NULL;
 if(!p||!i||!initOperation||ivar_getOffset(initOperation)!=32||method_getNumberOfArguments(p)!=4||method_getNumberOfArguments(i)!=5||
    !dladdr((void *)imp,&image)||!known_place((uintptr_t)imp-(uintptr_t)image.dli_fbase)) {
  /* another service than those: it runs as Apple made it. Ending it here took the whole keychain from every app of iOS 27.2 */
  fprintf(stderr,"frostline-kcsharing init-guard not installed: this keychain service is not one of those read\n");return;
 }
 originalPreflight=(void *)method_setImplementation(p,(IMP)preflight);originalInit=(void *)method_setImplementation(i,(IMP)initEngines);
 fprintf(stderr,"frostline-kcsharing init-guard installed preflight_type=%s init_type=%s\n",method_getTypeEncoding(p),method_getTypeEncoding(i));
}
