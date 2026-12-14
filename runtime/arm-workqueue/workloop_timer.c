/* Public GCD timers on a genuine workloop: actual deadlines, rearm and cancel. */
#include <dispatch/dispatch.h>
#include <mach/mach_time.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
struct trial {dispatch_semaphore_t fired,cancelled;dispatch_source_t source;_Atomic unsigned callbacks;uint64_t earliest;const char *nonce;};
static void fired(void *arg){
 struct trial *t=arg;uint64_t observed=mach_absolute_time();unsigned index=atomic_fetch_add(&t->callbacks,1);
 unsigned long count=dispatch_source_get_data(t->source);int ok=observed>=t->earliest && count>0 && index<2;
 printf("workloop-timer-callback nonce=%s index=%u count=%lu earliest=%llx observed=%llx deadline_ok=%d\n",t->nonce,index,count,(unsigned long long)t->earliest,(unsigned long long)observed,ok);fflush(stdout);
 if(!ok)_exit(52);dispatch_semaphore_signal(t->fired);
}
static void cancelled(void *arg){struct trial*t=arg;printf("workloop-timer-cancelled nonce=%s\n",t->nonce);fflush(stdout);dispatch_semaphore_signal(t->cancelled);}
int main(int argc,char **argv){
 if(argc!=3)return 2;setbuf(stdout,NULL);struct trial t={.nonce=argv[2]};
 mach_timebase_info_data_t tb;if(mach_timebase_info(&tb)||!tb.numer||!tb.denom)return 50;
 dispatch_workloop_t loop=dispatch_workloop_create("dev.frostline.timer.workloop");
 t.fired=dispatch_semaphore_create(0);t.cancelled=dispatch_semaphore_create(0);
 t.source=dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER,0,0,loop);
 if(!loop||!t.fired||!t.cancelled||!t.source)return 51;
 dispatch_set_context(t.source,&t);dispatch_source_set_event_handler_f(t.source,fired);dispatch_source_set_cancel_handler_f(t.source,cancelled);
 for(unsigned i=0;i<2;i++){
  uint64_t delay=50000000; t.earliest=mach_absolute_time()+(uint64_t)(((__uint128_t)delay*tb.denom)/tb.numer);
  printf("workloop-timer-arm nonce=%s index=%u delay_ns=%llu leeway_ns=5000000\n",t.nonce,i,(unsigned long long)delay);
  dispatch_source_set_timer(t.source,dispatch_time(DISPATCH_TIME_NOW,(int64_t)delay),DISPATCH_TIME_FOREVER,5000000);
  if(!i)dispatch_resume(t.source);
  if(dispatch_semaphore_wait(t.fired,dispatch_time(DISPATCH_TIME_NOW,2000000000)))return 53;
  if(atomic_load(&t.callbacks)!=i+1)return 54;
 }
 /* Cancellation must beat a genuinely pending deadline: arm a third ~200ms
  * one-shot, cancel it while pending, require the cancel handler to complete,
  * then wait past that deadline and require no third callback. */
 t.earliest=mach_absolute_time()+(uint64_t)(((__uint128_t)200000000*tb.denom)/tb.numer);
 printf("workloop-timer-arm nonce=%s index=2 delay_ns=200000000 leeway_ns=5000000\n",t.nonce);
 dispatch_source_set_timer(t.source,dispatch_time(DISPATCH_TIME_NOW,200000000),DISPATCH_TIME_FOREVER,5000000);
 dispatch_source_cancel(t.source);
 if(dispatch_semaphore_wait(t.cancelled,dispatch_time(DISPATCH_TIME_NOW,2000000000)))return 55;
 usleep(600000);if(atomic_load(&t.callbacks)!=2)return 56;
 printf("workloop-timer-complete nonce=%s callbacks=2 rearm=1 cancellation=1 pending-cancel=1 no-early-delivery=1\n",t.nonce);return 0;
}
