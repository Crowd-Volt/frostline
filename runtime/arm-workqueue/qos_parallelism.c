/* QoS maximum parallelism and dispatch_apply.
 * Measured on h80 (ca-fixture-20261031T224346Z-3a2578): QuartzCore's software rasterizer
 * (CA::OGL::SW::draw_polygon) calls dispatch_apply; libdispatch's _dispatch_apply_with_attr_f
 * asks _pthread_qos_max_parallelism, whose __bsdthread_ctl(BSDTHREAD_CTL_QOS_MAX_PARALLELISM)
 * got ENOTSUP from Darling, and libpthread crashed ("qos_max_parallelism failed", SIGTRAP at
 * _pthread_workqueue_parallelism_for_priority+116). Darwin reference (XNU
 * bsdthread_get_max_parallelism, sched_qos_max_parallelism): the logical CPU count, or the
 * physical one, from host_info(HOST_BASIC_INFO), the counts hw.logicalcpu and hw.physicalcpu report.
 * Cases: pthread_qos_max_parallelism for user-initiated QoS equals hw.logicalcpu, and with
 * PTHREAD_MAX_PARALLELISM_PHYSICAL equals hw.physicalcpu; an invalid QoS
 * class is refused with EINVAL; dispatch_apply runs all 64 iterations on a user-initiated queue. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <pthread/qos.h>
#include <stdatomic.h>
#include <stdio.h>
#include <sys/sysctl.h>
#include <unistd.h>
/* libsystem_pthread export (pthread/qos_private.h is not in the iOS SDK). */
extern int pthread_qos_max_parallelism(qos_class_t qos, unsigned long flags);
#define PTHREAD_MAX_PARALLELISM_PHYSICAL 0x1
static const char *nonce;
static int count(const char *name){int v=0;size_t n=sizeof(v);return sysctlbyname(name,&v,&n,NULL,0)?-1:v;}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);
 int logical=count("hw.logicalcpu"),physical=count("hw.physicalcpu");
 if(logical<1||physical<1)return 10;
 int l=pthread_qos_max_parallelism(QOS_CLASS_USER_INITIATED,0);
 int p=pthread_qos_max_parallelism(QOS_CLASS_USER_INITIATED,PTHREAD_MAX_PARALLELISM_PHYSICAL);
 printf("qos-parallelism nonce=%s logical=%d physical=%d hw-logical=%d hw-physical=%d\n",nonce,l,p,logical,physical);
 if(l!=logical||p!=physical)return 11;
 errno=0;int bad=pthread_qos_max_parallelism((qos_class_t)0x7,0);
 if(bad!=-1||errno!=EINVAL)return 12;
 static atomic_int done;
 dispatch_apply(64,dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^(size_t i){(void)i;atomic_fetch_add(&done,1);});
 if(atomic_load(&done)!=64)return 13;
 printf("qos-parallelism-complete nonce=%s apply=64 bad-class=EINVAL\n",nonce);
 return 0;
}
