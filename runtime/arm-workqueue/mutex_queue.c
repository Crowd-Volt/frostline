/* Eight real threads contend while main holds the mutex; exercise real wakeups. */
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>
#define THREADS 8
#define LOOPS 512
static pthread_mutex_t lock=PTHREAD_MUTEX_INITIALIZER;
static _Atomic unsigned ready;
static uint64_t counter,weighted;
static int failures[THREADS];
static void *worker(void *arg) {
    size_t slot=(size_t)arg;
    atomic_fetch_add_explicit(&ready,1,memory_order_release);
    for(unsigned i=0;i<LOOPS;i++) {
        if(pthread_mutex_lock(&lock)) {failures[slot]=1;return NULL;}
        counter++;weighted+=slot+1;
        if(pthread_mutex_unlock(&lock)) {failures[slot]=1;return NULL;}
    }
    return NULL;
}
int main(int argc,char **argv) {
    if(argc!=3)return 2;setbuf(stdout,NULL);
    if(pthread_mutex_lock(&lock))return 3;
    pthread_t threads[THREADS];
    for(size_t i=0;i<THREADS;i++)if(pthread_create(&threads[i],NULL,worker,(void*)i))return 4;
    for(unsigned i=0;i<10000 && atomic_load_explicit(&ready,memory_order_acquire)!=THREADS;i++)usleep(100);
    if(atomic_load(&ready)!=THREADS)return 5;
    usleep(100000);
    if(counter || weighted)return 9; /* No worker may cross the held mutex. */
    printf("mutex-queue-ready nonce=%s ready-threads=%u main-still-holds-lock=1\n",argv[2],atomic_load(&ready));
    if(pthread_mutex_unlock(&lock))return 6;
    for(size_t i=0;i<THREADS;i++)if(pthread_join(threads[i],NULL) || failures[i])return 7;
    int ok=counter==THREADS*LOOPS && weighted==(uint64_t)LOOPS*THREADS*(THREADS+1)/2;
    printf("mutex-queue-complete nonce=%s protected-count=%llu weighted=%llu actual-threads=%d ok=%d\n",argv[2],(unsigned long long)counter,(unsigned long long)weighted,THREADS,ok);
    return ok?0:8;
}
