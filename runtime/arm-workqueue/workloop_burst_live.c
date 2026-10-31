/* Live Linux threads during a burst of distinct workloops.
 * Measured on h78 (app-h78-N-DNS-20261031T213710Z-1db8fb): within about 10s the app gave
 * work to some 190 distinct workloops; each kept its own parked dispatcher for the 5s idle
 * window (192 threads waiting on per-record request semaphores), the unit reached its
 * 256-task limit (pids.events max 1) and the next dispatcher creation failed with EAGAIN
 * ("workloop dispatcher creation failed: 35"), which aborts. Darwin reference: idle workqueue
 * threads park in one pool that serves every workloop, so a burst of distinct workloops with
 * short work does not hold one thread per workloop.
 * Live threads are the numeric entries of /proc/self/task, read through Darling's vchroot exit,
 * sampled every 5ms by one extra thread (counted in the baseline).
 * Cases: 300 workloops, one short block each, twice; in each round the peak is at most 120
 * above baseline and 1s after the round at most 40 above baseline. */
#include <dirent.h>
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <unistd.h>
#define LOOPS 300
#define TASKS "/Volumes/SystemRoot/proc/self/task"
static const char *nonce;
static atomic_int peak,stop;
/* Number of numeric entries in this process's Linux task directory, or -1. */
static int live(void){
 DIR *d=opendir(TASKS);if(!d)return -1;
 int n=0;struct dirent *e;
 while((e=readdir(d)))if(e->d_name[0]>='0'&&e->d_name[0]<='9')n++;
 closedir(d);return n;
}
static void *sampler(void *unused){
 (void)unused;
 while(!atomic_load(&stop)){int n=live();if(n>atomic_load(&peak))atomic_store(&peak,n);usleep(5000);}
 return NULL;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);
 pthread_t t;if(pthread_create(&t,NULL,sampler,NULL))return 3;
 usleep(50000);
 int baseline=live();
 if(baseline<2){printf("workloop-burst-live-unmeasurable nonce=%s path=%s\n",nonce,TASKS);return 10;}
 static dispatch_workloop_t loops[LOOPS];
 char label[32];
 for(int i=0;i<LOOPS;i++){snprintf(label,sizeof(label),"burst.%d",i);loops[i]=dispatch_workloop_create(label);}
 for(int round=1;round<=2;round++){
  atomic_store(&peak,live());
  dispatch_group_t g=dispatch_group_create();
  for(int i=0;i<LOOPS;i++){dispatch_group_enter(g);dispatch_async(loops[i],^{dispatch_group_leave(g);});}
  if(dispatch_group_wait(g,dispatch_time(DISPATCH_TIME_NOW,6*NSEC_PER_SEC))){printf("workloop-burst-live-round nonce=%s round=%d completed=0\n",nonce,round);return 10+round;}
  int top=atomic_load(&peak);
  sleep(1);
  int settled=live();
  printf("workloop-burst-live nonce=%s round=%d baseline=%d peak=%d settled=%d\n",nonce,round,baseline,top,settled);
  if(top-baseline>120)return 20+round;
  if(settled<1||settled-baseline>40)return 30+round;
 }
 atomic_store(&stop,1);pthread_join(t,NULL);
 printf("workloop-burst-live-complete nonce=%s loops=%d rounds=2 peak-above-baseline-at-most=120 settled-above-baseline-at-most=40\n",nonce,LOOPS);
 return 0;
}
