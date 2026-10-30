#include <mach/mach.h>
#include <mach/task_info.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
static audit_token_t initial;
static const char *nonce;
static int worker_ok;
static int query(audit_token_t *token) {
 mach_msg_type_number_t count=TASK_AUDIT_TOKEN_COUNT;
 kern_return_t kr=task_info(mach_task_self(),TASK_AUDIT_TOKEN,(task_info_t)token,&count);
 return kr==KERN_SUCCESS && count==TASK_AUDIT_TOKEN_COUNT;
}
static void *worker(void *unused) {
 audit_token_t t;worker_ok=query(&t) && !memcmp(&initial,&t,sizeof(t));
 printf("task-identity-thread nonce=%s self=%p stable=%d\n",nonce,(void *)pthread_self(),worker_ok);
 return NULL;
}
int main(int argc,char **argv) {
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);
 if(!query(&initial))return 3;
 printf("task-identity nonce=%s pid=%d generation=%u fields=%u,%u,%u,%u,%u,%u,%u,%u\n",nonce,getpid(),initial.val[7],initial.val[0],initial.val[1],initial.val[2],initial.val[3],initial.val[4],initial.val[5],initial.val[6],initial.val[7]);
 if(initial.val[5]!=(uint32_t)getpid() || !initial.val[7])return 4;
 for(int i=0;i<32;i++){audit_token_t t;if(!query(&t)||memcmp(&t,&initial,sizeof(t)))return 5;}
 pthread_t thread;if(pthread_create(&thread,NULL,worker,NULL))return 6;
 if(pthread_join(thread,NULL) || !worker_ok)return 7;
 struct {audit_token_t token;uint64_t guard;} short_buffer;
 memset(&short_buffer,0x5a,sizeof(short_buffer));struct {audit_token_t token;uint64_t guard;} before;
 memcpy(&before,&short_buffer,sizeof(before));
 mach_msg_type_number_t count=TASK_AUDIT_TOKEN_COUNT-1;
 kern_return_t kr=task_info(mach_task_self(),TASK_AUDIT_TOKEN,(task_info_t)&short_buffer.token,&count);
 int short_refused=kr==KERN_INVALID_ARGUMENT && !memcmp(&short_buffer,&before,sizeof(before));
 audit_token_t t;count=TASK_AUDIT_TOKEN_COUNT;
 kern_return_t invalid=task_info(MACH_PORT_NULL,TASK_AUDIT_TOKEN,(task_info_t)&t,&count);
 int invalid_refused=invalid!=KERN_SUCCESS;
 printf("task-identity-complete nonce=%s pid=%d generation=%u thread_stable=%d short_refused=%d invalid_port_refused=%d\n",nonce,getpid(),initial.val[7],worker_ok,short_refused,invalid_refused);
 return worker_ok && short_refused && invalid_refused?0:8;
}
