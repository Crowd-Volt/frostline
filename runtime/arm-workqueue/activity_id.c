/* Exercise the public trap and the original server's atomic range allocator. */
#include <mach/mach.h>
#include <mach/mach_voucher_types.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
extern kern_return_t mach_generate_activity_id(mach_port_name_t, int, uint64_t *);
#define THREADS 8
#define CALLS 16
#define BLOCK MACH_ACTIVITY_ID_COUNT_MAX
static uint64_t ids[THREADS*CALLS];
static int errors[THREADS];
static void *worker(void *arg) {
    size_t slot=(size_t)arg;
    for (size_t n=0;n<CALLS;n++) {
        uint64_t id=0;
        kern_return_t kr=mach_generate_activity_id(mach_task_self(),BLOCK,&id);
        if (kr || !id) {errors[slot]=1;break;}
        ids[slot*CALLS+n]=id;
    }
    return NULL;
}
static int compare(const void *a,const void *b) {
    uint64_t x=*(const uint64_t*)a,y=*(const uint64_t*)b;
    return (x>y)-(x<y);
}
int main(int argc,char **argv) {
    if (argc!=3)return 2;
    setbuf(stdout,NULL);
    uint64_t first=0,sentinel=UINT64_C(0xfedcba9876543210);
    kern_return_t kr=mach_generate_activity_id(mach_task_self(),BLOCK,&first);
    printf("activity-id nonce=%s first=%llx kr=%x\n",argv[2],(unsigned long long)first,kr);
    if(kr || !first)return 3;
    const int invalid_counts[]={0,-1,BLOCK+1};
    for(size_t i=0;i<sizeof(invalid_counts)/sizeof(invalid_counts[0]);i++) {
        int count=invalid_counts[i];
        uint64_t value=sentinel;
        kr=mach_generate_activity_id(mach_task_self(),count,&value);
        if(kr!=KERN_INVALID_ARGUMENT || value!=sentinel)return 4;
    }
    pthread_t threads[THREADS];
    for(size_t i=0;i<THREADS;i++)if(pthread_create(&threads[i],NULL,worker,(void*)i))return 5;
    for(size_t i=0;i<THREADS;i++)if(pthread_join(threads[i],NULL) || errors[i])return 6;
    qsort(ids,THREADS*CALLS,sizeof(ids[0]),compare);
    if(ids[0]<first+BLOCK)return 7;
    for(size_t i=1;i<THREADS*CALLS;i++)if(ids[i]-ids[i-1]<BLOCK)return 8;
    kr=mach_generate_activity_id(mach_task_self(),BLOCK,(uint64_t*)8);
    if(kr==KERN_SUCCESS)return 9;
    printf("activity-id-complete nonce=%s threads=%d ranges=%d block=%d no-overlap=1 invalid-counts-refused=1 invalid-output-refused=1\n",argv[2],THREADS,THREADS*CALLS,BLOCK);
    return 0;
}
