/* A reused worker must resume with bounded stack consumption, same real thread. */
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
extern int _pthread_workqueue_init(void (*)(unsigned long),int,int);
extern int _pthread_workqueue_addthreads(int,unsigned long);
#define JOBS 512
static _Atomic unsigned started,finished,failed;
static uintptr_t first,min_sp=UINTPTR_MAX,max_sp;
static pthread_t identity;
static long native_tid;
static const char *nonce;
static long tid(void){register long x0 __asm__("x0")=0;register long x8 __asm__("x8")=178;__asm__ volatile("svc #0":"+r"(x0):"r"(x8):"memory","cc");return x0;}
static void worker(unsigned long priority) {
 uintptr_t sp;__asm__ volatile("mov %0, sp":"=r"(sp));
 unsigned slot=atomic_fetch_add_explicit(&started,1,memory_order_relaxed);
 if(slot>=JOBS)_exit(3);
 pthread_t self=pthread_self();long current=tid();
 if(!slot){identity=self;native_tid=current;first=sp;}
 if(sp<min_sp)min_sp=sp;if(sp>max_sp)max_sp=sp;
 if(self!=identity || current!=native_tid || priority!=0x8ff || max_sp-min_sp>1024)atomic_store(&failed,1);
 if(slot<2 || !(slot&31) || slot==JOBS-1)printf("stack-reuse-callback nonce=%s slot=%u self=%p tid=%ld sp=%llx first=%llx span=%llu\n",nonce,slot,(void*)self,current,(unsigned long long)sp,(unsigned long long)first,(unsigned long long)(max_sp-min_sp));
 atomic_store_explicit(&finished,slot+1,memory_order_release);
}
int main(int argc,char **argv) {
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);
 if(_pthread_workqueue_init(worker,0,0))return 4;
 for(unsigned n=0;n<JOBS;n++) {
  if(_pthread_workqueue_addthreads(1,0x8ff))return 5;
  unsigned wait=0;while(atomic_load_explicit(&finished,memory_order_acquire)<=n && wait++<10000)usleep(100);
  if(wait>=10000)return 6;
  if(atomic_load(&failed)){printf("stack-reuse-failed nonce=%s completed=%u span=%llu\n",nonce,n+1,(unsigned long long)(max_sp-min_sp));return 7;}
  usleep(1000); /* Let the callback return and park before requesting reuse. */
 }
 printf("stack-reuse-complete nonce=%s callbacks=%u same-pthread-and-native-tid=1 bounded-span=%llu first=%llx min=%llx max=%llx\n",nonce,atomic_load(&finished),(unsigned long long)(max_sp-min_sp),(unsigned long long)first,(unsigned long long)min_sp,(unsigned long long)max_sp);
 return 0;
}
