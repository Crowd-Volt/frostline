/* Thread stack bounds and signal alternate stacks as an app thread sees them.
 * Measured on h72 (app-h72-N-DNS-20261031T191608Z-6b25d2): after the real
 * Metro bundle was read and the Hermes runtime (threads com.facebook.react.*,
 * hades) was live, the app died with SIGSEGV at 217s and Darling's sigexc
 * handler, which reports every native fault on its alternate stack, printed
 * nothing. Hermes bounds its native stack with pthread_get_stackaddr_np and
 * pthread_get_stacksize_np. Darwin reference: the reported range below the
 * stack top is the thread's mapped stack (libpthread _pthread_allocate);
 * Darling invariant: a thread its sigexc handler serves has an alternate
 * signal stack (sigexc_thread_setup), or a stack-guard fault kills silently.
 * mincore only queries mappings; nothing here faults deliberately. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
static const char *nonce;
struct observation {const char *name;size_t requested;uintptr_t top;size_t size;int top_mapped,low_mapped,alt_present;size_t alt_size;int done;};
static int mapped(uintptr_t address){
 long page=sysconf(_SC_PAGESIZE);char vec;
 return mincore((void*)(address&~(uintptr_t)(page-1)),(size_t)page,&vec)==0;
}
static void observe(struct observation *o){
 pthread_t self=pthread_self();
 o->top=(uintptr_t)pthread_get_stackaddr_np(self);o->size=pthread_get_stacksize_np(self);
 long page=sysconf(_SC_PAGESIZE);
 o->top_mapped=mapped(o->top-(uintptr_t)page);
 /* Lowest usable page reported: one page above the reported bottom. */
 o->low_mapped=o->size>(size_t)(2*page)?mapped(o->top-o->size+(uintptr_t)page):0;
 stack_t alt;memset(&alt,0,sizeof(alt));
 if(!sigaltstack(NULL,&alt)){o->alt_present=alt.ss_sp!=NULL&&!(alt.ss_flags&SS_DISABLE);o->alt_size=alt.ss_size;}
 __atomic_store_n(&o->done,1,__ATOMIC_RELEASE);
}
static void *thread_main(void *p){observe(p);return NULL;}
static void report(struct observation *o){
 printf("thread-stacks-case nonce=%s case=%s requested=%zu reported-size=%zu top-mapped=%d low-mapped=%d altstack=%d altstack-size=%zu\n",
  nonce,o->name,o->requested,o->size,o->top_mapped,o->low_mapped,o->alt_present,o->alt_size);
}
static int on_thread(struct observation *o){
 pthread_attr_t a;pthread_attr_init(&a);
 if(o->requested&&pthread_attr_setstacksize(&a,o->requested))return 0;
 pthread_t t;if(pthread_create(&t,&a,thread_main,o))return 0;
 pthread_join(t,NULL);pthread_attr_destroy(&a);return o->done;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);
 struct observation cases[5]={{.name="main"},{.name="pthread-default"},{.name="pthread-2MiB",.requested=2u<<20},{.name="pthread-8MiB",.requested=8u<<20},{.name="dispatch-worker"}};
 observe(&cases[0]);
 for(int i=1;i<=3;i++)if(!on_thread(&cases[i]))return 10+i;
 dispatch_semaphore_t s=dispatch_semaphore_create(0);struct observation *worker=&cases[4];
 dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{observe(worker);dispatch_semaphore_signal(s);});
 if(dispatch_semaphore_wait(s,dispatch_time(DISPATCH_TIME_NOW,5*NSEC_PER_SEC)))return 14;
 int ok=1;
 for(int i=0;i<5;i++){
  report(&cases[i]);
  if(!cases[i].top_mapped||!cases[i].low_mapped||!cases[i].alt_present)ok=0;
  if(cases[i].requested&&cases[i].size<cases[i].requested)ok=0;
 }
 if(!ok){printf("thread-stacks-refused nonce=%s\n",nonce);return 20;}
 printf("thread-stacks-complete nonce=%s cases=5 reported-ranges-mapped=5 requested-sizes-honoured=2 altstacks=5\n",nonce);
 return 0;
}
