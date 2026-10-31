/* Live Linux threads held by idle workloops.
 * workloop_idle_threads measures through task_threads, which on h76/h77 keeps listing exited
 * threads (204 after idle although the shim reported retired=200); that red result stays an
 * unpassed Darwin API gap. This control measures what the 256-task unit limit counts: the
 * Linux tasks of this process, read from /proc/self/task through Darling's vchroot exit
 * (/Volumes/SystemRoot). Darwin reference: an idle workloop holds no thread, so after the
 * work drains the live thread count returns near its baseline, and a workloop whose thread
 * retired runs again when it gets work.
 * Cases: 200 workloops, one block each; after 12s idle the live count above baseline is at
 * most 80; the same 200 workloops again; after a second 9s idle (past the shim's 5s
 * dispatcher retirement) the bound holds again. */
#include <dirent.h>
#include <dispatch/dispatch.h>
#include <stdio.h>
#include <unistd.h>
#define LOOPS 200
#define TASKS "/Volumes/SystemRoot/proc/self/task"
static const char *nonce;
/* Number of numeric entries in this process's Linux task directory, or -1. */
static int live(void){
 DIR *d=opendir(TASKS);if(!d)return -1;
 int n=0;struct dirent *e;
 while((e=readdir(d)))if(e->d_name[0]>='0'&&e->d_name[0]<='9')n++;
 closedir(d);return n;
}
static int round_completes(dispatch_workloop_t *loops,long seconds){
 dispatch_group_t g=dispatch_group_create();
 for(int i=0;i<LOOPS;i++){dispatch_group_enter(g);dispatch_async(loops[i],^{dispatch_group_leave(g);});}
 return !dispatch_group_wait(g,dispatch_time(DISPATCH_TIME_NOW,seconds*NSEC_PER_SEC));
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(28);
 int baseline=live();
 if(baseline<1){printf("workloop-idle-proc-unmeasurable nonce=%s path=%s\n",nonce,TASKS);return 10;}
 static dispatch_workloop_t loops[LOOPS];
 char label[32];
 for(int i=0;i<LOOPS;i++){snprintf(label,sizeof(label),"idle.%d",i);loops[i]=dispatch_workloop_create(label);}
 for(int round=1;round<=2;round++){
  if(!round_completes(loops,round==1?8:6)){printf("workloop-idle-proc-round nonce=%s round=%d completed=0\n",nonce,round);return 10+round;}
  int busy=live();
  sleep(round==1?12:9);
  int idle=live();
  printf("workloop-idle-proc nonce=%s round=%d baseline=%d after-round=%d after-idle=%d\n",nonce,round,baseline,busy,idle);
  if(idle<1||idle-baseline>80)return 20+round;
 }
 printf("workloop-idle-proc-complete nonce=%s loops=%d rounds=2 idle-above-baseline-at-most=80\n",nonce,LOOPS);
 return 0;
}
