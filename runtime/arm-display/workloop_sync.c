/* Actual contended ownership through public libdispatch APIs. A serial queue
 * targets a workloop: dispatch_sync on the workloop itself is not permitted.
 * The native waiter may finish only after the real blocker has been released.
 */
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>
#include <mach/mach_time.h>
static _Atomic unsigned started,entered,released,finished;
static dispatch_semaphore_t gate;
static void *release_owner(void *unused) {
 (void)unused;
 while(!atomic_load(&entered))usleep(1000);
 usleep(200000);atomic_store(&released,1);dispatch_semaphore_signal(gate);return NULL;
}
int linux_display_workloop_probe(void) {
 uint64_t nonce=mach_absolute_time(),observed=0;
 dispatch_workloop_t loop=dispatch_workloop_create("dev.frostline.display.ownership");
 dispatch_queue_t queue=dispatch_queue_create_with_target("dev.frostline.display.serial",DISPATCH_QUEUE_SERIAL,loop);
 gate=dispatch_semaphore_create(0);if(!loop||!queue||!gate)return 40;
 dispatch_async(queue,^{
  atomic_store(&started,1);puts("display-workloop-blocker-enter");fflush(stdout);
  dispatch_semaphore_wait(gate,DISPATCH_TIME_FOREVER);
  if(!atomic_load(&released))_exit(41);
  atomic_store(&finished,1);puts("display-workloop-blocker-return");fflush(stdout);
 });
 for(unsigned i=0;!atomic_load(&started)&&i<3000;i++)usleep(1000);
 if(!atomic_load(&started))return 42;
 pthread_t releaser;if(pthread_create(&releaser,NULL,release_owner,NULL))return 43;
 __block uint64_t result=observed;
 printf("display-workloop-sync-enter nonce=%llx\n",(unsigned long long)nonce);fflush(stdout);atomic_store(&entered,1);
 dispatch_sync(queue,^{
  if(!atomic_load(&released)||!atomic_load(&finished))_exit(44);
  result=nonce;
 });
 if(pthread_join(releaser,NULL))return 45;
 int ok=result==nonce&&atomic_load(&finished)&&atomic_load(&released);
 printf("display-workloop-complete nonce=%llx observed=%llx order_ok=%d\n",(unsigned long long)nonce,(unsigned long long)result,ok);fflush(stdout);
 return ok?0:46;
}

/* Independent workloops must not share a dispatcher blocked by a callback.
 * There is only one dependency, A waits for B; B never waits for A. */
int linux_display_workloop_cross_probe(void) {
 uint64_t nonce=mach_absolute_time();
 dispatch_workloop_t a=dispatch_workloop_create("dev.frostline.display.cross.A");
 dispatch_workloop_t b=dispatch_workloop_create("dev.frostline.display.cross.B");
 dispatch_semaphore_t answer=dispatch_semaphore_create(0),done=dispatch_semaphore_create(0);
 if(!a||!b||!answer||!done)return 47;
 __block uint64_t observed=0;__block int passed=0;
 puts("display-workloop-cross-main-enter");fflush(stdout);
 dispatch_async(a,^{
  puts("display-workloop-cross-A-enter");fflush(stdout);
  dispatch_async(b,^{
   observed=nonce;printf("display-workloop-cross-B-enter nonce=%llx\n",(unsigned long long)nonce);fflush(stdout);
   dispatch_semaphore_signal(answer);
  });
  long wait=dispatch_semaphore_wait(answer,dispatch_time(DISPATCH_TIME_NOW,2000000000LL));
  passed=wait==0&&observed==nonce;
  printf("display-workloop-cross-A-return wait=%ld dependency_ok=%d\n",wait,passed);fflush(stdout);
  dispatch_semaphore_signal(done);
 });
 long wait=dispatch_semaphore_wait(done,dispatch_time(DISPATCH_TIME_NOW,4000000000LL));
 printf("display-workloop-cross-complete nonce=%llx observed=%llx dependency_ok=%d outer_wait=%ld\n",(unsigned long long)nonce,(unsigned long long)observed,passed,wait);fflush(stdout);
 return wait==0&&passed?0:48;
}
