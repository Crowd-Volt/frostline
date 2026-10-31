/* __ulock_wait success value. Pinned xnu bsd/kern/sys_ulock.c is the
 * reference: ulock_wait_cleanup sets *retval = --ull_nwaiters, the waiters
 * still on the address after this one leaves (a value mismatch takes the same
 * cleanup), and ULF_NO_ERRNO turns an error into -errno. Measured on h69
 * (app-h69-N-DNS-20261031T181411Z-947187): the iOS 26 libdispatch single-waiter
 * wait (__ulock_wait UL_UNFAIR_LOCK|ULF_NO_ERRNO) accepts only 0, -EINTR,
 * -EFAULT and -EOWNERDEAD and trapped with "BUG IN LIBDISPATCH: Unexpected
 * __ulock_wait error" because the emulation returns 1 after every wake.
 * Cases: one unfair-lock waiter with a genuine owner port; two compare-and-wait
 * waiters woken one at a time (1 then 0); a stale value (0); a timeout. */
#include <errno.h>
#include <mach/mach.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
extern int __ulock_wait(uint32_t,void*,uint64_t,uint32_t);
extern int __ulock_wake(uint32_t,void*,uint64_t);
enum {UL_COMPARE_AND_WAIT=1,UL_UNFAIR_LOCK=2,ULF_NO_ERRNO=0x01000000};
static const char *nonce;
static _Alignas(64) uint32_t lock_word,shared_word,stale_word=5,timeout_word=9;
static _Atomic int results[3],returned,entered;
struct waiter {uint32_t op;uint32_t *word;uint32_t value;int slot;};
static void *wait_one(void *p){
 struct waiter *w=p;atomic_fetch_add(&entered,1);
 int rc=__ulock_wait(w->op|ULF_NO_ERRNO,w->word,w->value,0);
 atomic_store(&results[w->slot],rc);atomic_fetch_add(&returned,1);return NULL;
}
static int await_returned(int n){
 for(unsigned i=0;i<3000&&atomic_load(&returned)<n;i++)usleep(1000);
 return atomic_load(&returned)>=n;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);signal(SIGPIPE,SIG_IGN);
 /* Unfair lock held by this thread: the lock word is its real port name. */
 mach_port_t self=mach_thread_self();lock_word=self;
 struct waiter lw={UL_UNFAIR_LOCK,&lock_word,self,0};pthread_t t0;
 if(pthread_create(&t0,NULL,wait_one,&lw))return 3;
 usleep(300000);lock_word=0;
 int wake0=__ulock_wake(UL_UNFAIR_LOCK|ULF_NO_ERRNO,&lock_word,0);
 if(!await_returned(1))return 4;pthread_join(t0,NULL);
 int unfair=atomic_load(&results[0]);
 printf("ulock-waiters-case nonce=%s case=unfair-single wake=%d wait=%d\n",nonce,wake0,unfair);
 /* Two compare-and-wait waiters; each wake releases one. */
 shared_word=7;atomic_store(&returned,0);atomic_store(&entered,0);
 struct waiter a={UL_COMPARE_AND_WAIT,&shared_word,7,1},b={UL_COMPARE_AND_WAIT,&shared_word,7,2};pthread_t t1,t2;
 if(pthread_create(&t1,NULL,wait_one,&a)||pthread_create(&t2,NULL,wait_one,&b))return 5;
 for(unsigned i=0;i<2000&&atomic_load(&entered)<2;i++)usleep(1000);
 usleep(300000);
 int wake1=__ulock_wake(UL_COMPARE_AND_WAIT|ULF_NO_ERRNO,&shared_word,0);
 if(!await_returned(1))return 6;
 usleep(100000);
 int wake2=__ulock_wake(UL_COMPARE_AND_WAIT|ULF_NO_ERRNO,&shared_word,0);
 if(!await_returned(2))return 7;pthread_join(t1,NULL);pthread_join(t2,NULL);
 int lo=atomic_load(&results[1])<atomic_load(&results[2])?atomic_load(&results[1]):atomic_load(&results[2]);
 int hi=atomic_load(&results[1])<atomic_load(&results[2])?atomic_load(&results[2]):atomic_load(&results[1]);
 printf("ulock-waiters-case nonce=%s case=two-waiters wake=%d,%d waits=%d,%d\n",nonce,wake1,wake2,lo,hi);
 /* Stale value: no wait, no other waiter. */
 int stale=__ulock_wait(UL_COMPARE_AND_WAIT|ULF_NO_ERRNO,&stale_word,6,0);
 printf("ulock-waiters-case nonce=%s case=stale-value wait=%d\n",nonce,stale);
 /* Timeout: -ETIMEDOUT under ULF_NO_ERRNO. */
 int timed=__ulock_wait(UL_COMPARE_AND_WAIT|ULF_NO_ERRNO,&timeout_word,9,50000);
 printf("ulock-waiters-case nonce=%s case=timeout wait=%d\n",nonce,timed);
 int ok=!wake0&&unfair==0&&!wake1&&!wake2&&lo==0&&hi==1&&stale==0&&timed==-ETIMEDOUT;
 if(!ok){printf("ulock-waiters-refused nonce=%s\n",nonce);return 20;}
 printf("ulock-waiters-complete nonce=%s cases=4 unfair-single=0 two-waiters=1,0 stale=0 timeout=-ETIMEDOUT\n",nonce);
 return 0;
}
