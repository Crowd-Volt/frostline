/* Diagnostic only, not a control: after the workloop_idle_threads round and 12s idle, start 60
 * more workloops so the shim's dispatcher count passes 256 and its manager report (0088/0091)
 * prints how many dispatchers retired; the task_threads counts are printed alongside. */
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <stdio.h>
#include <unistd.h>
static int threads(void){
 thread_act_array_t list;mach_msg_type_number_t n=0;
 if(task_threads(mach_task_self(),&list,&n)!=KERN_SUCCESS)return -1;
 for(mach_msg_type_number_t i=0;i<n;i++)mach_port_deallocate(mach_task_self(),list[i]);
 vm_deallocate(mach_task_self(),(vm_address_t)list,n*sizeof(*list));
 return (int)n;
}
static int run(int count,long seconds){
 dispatch_group_t g=dispatch_group_create();char label[32];
 for(int i=0;i<count;i++){snprintf(label,sizeof(label),"diag.%d",i);dispatch_workloop_t w=dispatch_workloop_create(label);
  dispatch_group_enter(g);dispatch_async(w,^{dispatch_group_leave(g);});}
 return !dispatch_group_wait(g,dispatch_time(DISPATCH_TIME_NOW,seconds*NSEC_PER_SEC));
}
int main(int argc,char **argv){
 if(argc!=3)return 2;setbuf(stdout,NULL);alarm(28);
 int ok1=run(200,8),t1=threads();sleep(12);int t2=threads();
 int ok2=run(60,6),t3=threads();
 printf("workloop-idle-diag nonce=%s round1=%d threads=%d idle=%d round2=%d after=%d\n",argv[2],ok1,t1,t2,ok2,t3);
 return 0;
}
