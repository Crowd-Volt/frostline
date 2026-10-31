/* Workloops created over a process's lifetime, beyond the shim's 1024 records.
 * Measured on h77 (app-h77-N-DNS-20261031T211523Z-5db2d0): the shim's workloop table never
 * released a record, so after 1024 distinct workloops a thread-request kevent returned ENOSPC
 * and libdispatch trapped ("BUG IN LIBDISPATCH: Unexpected error from kevent", x8=28) in
 * _dispatch_event_loop_poke from dispatch_async at 82s. Darwin reference: a dynamic workloop is
 * freed when nothing references it, so a process may create any number of workloops over time.
 * Cases: three waves of 360 workloops (1080 in all), each running one block, then idle 6.5s;
 * every wave completes. The workloops stay alive to the end, as the app's do, so their ids
 * (object addresses) stay distinct: a released workloop's address is reused by the next. */
#include <dispatch/dispatch.h>
#include <stdio.h>
#include <unistd.h>
#define WAVE 360
static const char *nonce;
static dispatch_workloop_t loops[3][WAVE];
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(28);
 char label[32];
 for(int wave=0;wave<3;wave++){
  dispatch_group_t g=dispatch_group_create();
  for(int i=0;i<WAVE;i++){snprintf(label,sizeof(label),"slot.%d.%d",wave,i);loops[wave][i]=dispatch_workloop_create(label);
   dispatch_group_enter(g);dispatch_async(loops[wave][i],^{dispatch_group_leave(g);});}
  long late=dispatch_group_wait(g,dispatch_time(DISPATCH_TIME_NOW,6*NSEC_PER_SEC));
  dispatch_release(g);
  printf("workloop-slots-wave nonce=%s wave=%d completed=%d\n",nonce,wave,!late);
  if(late)return 10+wave;
  if(wave<2)usleep(6500000);
 }
 printf("workloop-slots-complete nonce=%s waves=3 workloops=%d\n",nonce,3*WAVE);
 return 0;
}
