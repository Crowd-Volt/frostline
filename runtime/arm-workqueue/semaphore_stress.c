/* Owned Linux helper: compile the exact extracted production functions.
 * Syscall shims are explicit; this does not qualify Darwin ABI behaviour. */
#define _GNU_SOURCE
#include <pthread.h>
#include <stdatomic.h>
#include <sys/syscall.h>
#include <linux/futex.h>
#include <unistd.h>
#include <time.h>
#include <stdio.h>
#include <stdlib.h>
#include <errno.h>
#include <signal.h>

#define __linux_syscall(...) syscall(__VA_ARGS__)
#define __simple_printf printf
#define __simple_abort abort
static int __linux_futex_reterr(int *p,int op,int value,const struct timespec *t,int *other,int bits) {
    long result=syscall(SYS_futex,p,op,value,t,other,bits);
    return result<0?-errno:(int)result;
}
static int __linux_futex(int *p,int op,int value,const struct timespec *t,int *other,int bits) {
    return (int)syscall(SYS_futex,p,op,value,t,other,bits);
}
#include "production-semaphore.inc"

static unsigned checks;
static void check(int ok,const char *name) {
    printf("semaphore-check %s %s\n",name,ok?"ok":"FAIL");
    if(!ok)exit(43);
    ++checks;
}
static void *watchdog(void *unused) {
    (void)unused;sleep(20);fprintf(stderr,"semaphore-watchdog expired\n");_exit(42);
}
static double now(void) {
    struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);
    return t.tv_sec+t.tv_nsec/1e9;
}
struct waiter {int *sem;_Atomic int entered,done;int result;};
static void *wait_one(void *context) {
    struct waiter *w=context;atomic_store(&w->entered,1);
    w->result=sem_down(w->sem,-1);atomic_store(&w->done,1);return NULL;
}
static void signal_only(int value) {(void)value;}
static void wait_entered(struct waiter *w) {
    while(!atomic_load(&w->entered))sched_yield();usleep(50000);
}
static int stress_sem;
static _Atomic unsigned offered,done;
static void *stress_consumer(void *unused) {
    (void)unused;
    for(unsigned i=0;i<1000000;i++) {
        if(!sem_down(&stress_sem,-1)) {
            printf("PREMATURE-RETURN offered=%u done=%u sem=%d errno=%d\n",offered,done,stress_sem,errno);
            _exit(44);
        }
        atomic_fetch_add(&done,1);
    }
    return NULL;
}
int main(void) {
    setbuf(stdout,NULL);pthread_t watchdog_thread;
    check(pthread_create(&watchdog_thread,NULL,watchdog,NULL)==0,"start-watchdog");
    int sem=0;
    check(sem_down(&sem,-2)==0 && sem==0,"invalid-timeout-preserves-count");
    sem_up(&sem);sem_up(&sem);
    check(sem==2 && sem_down(&sem,0)==1 && sem_down(&sem,0)==1 && sem==0,"preposted-count-consumed-once");
    double start=now();int result=sem_down(&sem,1);double elapsed=now()-start;
    check(result==0 && sem==0 && elapsed>=0.85 && elapsed<2.0,"real-bounded-timeout");
    struct sigaction action={.sa_handler=signal_only};sigemptyset(&action.sa_mask);
    check(sigaction(SIGUSR1,&action,NULL)==0,"install-nonrestarting-signal");
    struct waiter a={.sem=&sem};pthread_t ta;
    check(pthread_create(&ta,NULL,wait_one,&a)==0,"start-real-waiter");wait_entered(&a);
    check(!atomic_load(&a.done),"waiter-is-blocked");
    check(pthread_kill(ta,SIGUSR1)==0,"interrupt-real-waiter");usleep(50000);
    check(!atomic_load(&a.done),"interruption-is-not-a-token");
    __linux_futex_reterr(&sem,FUTEX_WAKE,1,NULL,NULL,0);usleep(50000);
    check(!atomic_load(&a.done),"spurious-wake-is-not-a-token");
    sem_up(&sem);check(pthread_join(ta,NULL)==0 && a.result==1 && sem==0,"real-release-completes-once");
    struct waiter b={.sem=&sem},c={.sem=&sem};pthread_t tb,tc;
    check(pthread_create(&tb,NULL,wait_one,&b)==0 && pthread_create(&tc,NULL,wait_one,&c)==0,"start-two-waiters");
    wait_entered(&b);wait_entered(&c);sem_up(&sem);sem_up(&sem);
    check(pthread_join(tb,NULL)==0 && pthread_join(tc,NULL)==0 && b.result==1 && c.result==1 && sem==0,"two-releases-wake-two-waiters");
    pthread_t consumer;
    check(pthread_create(&consumer,NULL,stress_consumer,NULL)==0,"start-stress-consumer");
    for(unsigned i=0;i<1000000;i++) {
        atomic_store(&offered,i+1);sem_up(&stress_sem);
        while(atomic_load(&done)!=i+1)sched_yield();
    }
    check(pthread_join(consumer,NULL)==0 && done==1000000 && offered==1000000 && stress_sem==0,"million-real-handoffs");
    printf("semaphore-complete checks=%u handoffs=%u\n",checks,done);return 0;
}
