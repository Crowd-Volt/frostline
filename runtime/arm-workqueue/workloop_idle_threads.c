/* Threads held by idle workloops.
 * Measured on h76 (app-h76-N-DNS-20261031T204211Z-b2ef3f): the shim had started 128
 * per-workloop dispatchers, which never exit; with the app's own threads the unit reached
 * its 256-task limit at t+50s and the workloop manager then spun in mldr's
 * __darling_thread_create (sched_yield until a thread that was never created checked in),
 * so no further workloop was serviced. Darwin reference: a workloop is a kernel object; an
 * idle one holds no thread, and idle workqueue threads time out, so the thread count after
 * the work drains returns near its baseline. Each round below must also complete, which
 * shows a dispatcher that retired is started again when its workloop gets work.
 * Cases: 200 workloops, one block each; after 12s idle the thread count above baseline is
 * at most 80; the same 200 workloops again. */
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <stdio.h>
#include <unistd.h>
#define LOOPS 200
static const char *nonce;
static int threads(void){
 thread_act_array_t list;mach_msg_type_number_t n=0;
 if(task_threads(mach_task_self(),&list,&n)!=KERN_SUCCESS)return -1;
 for(mach_msg_type_number_t i=0;i<n;i++)mach_port_deallocate(mach_task_self(),list[i]);
 vm_deallocate(mach_task_self(),(vm_address_t)list,n*sizeof(*list));
 return (int)n;
}
static int round_completes(dispatch_workloop_t *loops,long seconds){
 dispatch_group_t g=dispatch_group_create();
 for(int i=0;i<LOOPS;i++){dispatch_group_enter(g);dispatch_async(loops[i],^{dispatch_group_leave(g);});}
 return !dispatch_group_wait(g,dispatch_time(DISPATCH_TIME_NOW,seconds*NSEC_PER_SEC));
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(28);
 int baseline=threads();if(baseline<0){printf("workloop-idle-unmeasurable nonce=%s call=task_threads\n",nonce);return 10;}
 static dispatch_workloop_t loops[LOOPS];
 char label[32];
 for(int i=0;i<LOOPS;i++){snprintf(label,sizeof(label),"idle.%d",i);loops[i]=dispatch_workloop_create(label);}
 if(!round_completes(loops,8)){printf("workloop-idle-round nonce=%s round=1 completed=0\n",nonce);return 11;}
 int busy=threads();
 sleep(12);
 int idle=threads();
 printf("workloop-idle-threads nonce=%s baseline=%d after-round=%d after-idle=%d\n",nonce,baseline,busy,idle);
 if(idle<0||idle-baseline>80)return 12;
 if(!round_completes(loops,6)){printf("workloop-idle-round nonce=%s round=2 completed=0\n",nonce);return 13;}
 printf("workloop-idle-complete nonce=%s loops=%d rounds=2 idle-above-baseline-at-most=80\n",nonce,LOOPS);
 return 0;
}
