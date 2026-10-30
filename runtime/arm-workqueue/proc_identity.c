/* Genuine self process metadata, matching the server audit generation and Mach-O UUID. */
#define PRIVATE 1
#include <mach/mach.h>
#include <mach/task_info.h>
#include <mach-o/loader.h>

#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
/* Private ABI declaration from the pinned XNU bsd/sys/proc_info.h
 * SHA256 7773ddaccec1956ab289ffa23ab9e4827d7e6f38d1513f1797b0e208502dd06a; absent from the public simulator SDK. */
#define PROC_PIDUNIQIDENTIFIERINFO 17
struct proc_uniqidentifierinfo {
	uint8_t                 p_uuid[16];             /* UUID of the main executable */
	uint64_t                p_uniqueid;             /* 64 bit unique identifier for process */
	uint64_t                p_puniqueid;            /* unique identifier for process's parent */
	int32_t                 p_idversion;            /* pid version */
	uint32_t                p_reserve2;             /* reserved for future use */
	uint64_t                p_reserve3;             /* reserved for future use */
	uint64_t                p_reserve4;             /* reserved for future use */
};
_Static_assert(sizeof(struct proc_uniqidentifierinfo)==56,"pinned unique-info ABI");
extern int proc_pidinfo(int,int,uint64_t,void*,int);
extern const struct mach_header_64 _mh_execute_header;
static struct proc_uniqidentifierinfo initial;
static int thread_ok;
static int query(void *buffer,int bytes) {return proc_pidinfo(getpid(),PROC_PIDUNIQIDENTIFIERINFO,1,buffer,bytes);}
static void *worker(void *unused) {
    (void)unused;struct proc_uniqidentifierinfo info;
    thread_ok=query(&info,sizeof(info))==(int)sizeof(info) && !memcmp(&info,&initial,sizeof(info));
    return NULL;
}
int main(int argc,char **argv) {
    if(argc!=3)return 2;setbuf(stdout,NULL);
    audit_token_t audit;mach_msg_type_number_t count=TASK_AUDIT_TOKEN_COUNT;
    if(task_info(mach_task_self(),TASK_AUDIT_TOKEN,(task_info_t)&audit,&count))return 10;
    errno=0;int n=query(&initial,sizeof(initial));
    printf("proc-identity nonce=%s returned=%d errno=%d uniqueid=%llu generation=%u audit-generation=%u\n",argv[2],n,errno,(unsigned long long)initial.p_uniqueid,initial.p_idversion,audit.val[7]);
    if(n!=(int)sizeof(initial))return 3;
    if(!initial.p_uniqueid || initial.p_uniqueid!=audit.val[7] || (uint32_t)initial.p_idversion!=audit.val[7])return 4;
    const struct mach_header_64 *header=&_mh_execute_header;
    const unsigned char *commands=(const void*)(header+1);int uuid_ok=0;
    for(uint32_t i=0,off=0;i<header->ncmds;i++) {
        const struct load_command *cmd=(const void*)(commands+off);
        if(cmd->cmdsize<8 || off+cmd->cmdsize>header->sizeofcmds)return 11;
        if(cmd->cmd==LC_UUID)uuid_ok=cmd->cmdsize==sizeof(struct uuid_command) && !memcmp(initial.p_uuid,((const struct uuid_command*)cmd)->uuid,16);
        off+=cmd->cmdsize;
    }
    if(!uuid_ok)return 5;
    for(int i=0;i<16;i++) {struct proc_uniqidentifierinfo info;if(query(&info,sizeof(info))!=(int)sizeof(info) || memcmp(&info,&initial,sizeof(info)))return 6;}
    pthread_t t;if(pthread_create(&t,NULL,worker,NULL) || pthread_join(t,NULL) || !thread_ok)return 7;
    struct {struct proc_uniqidentifierinfo info;uint64_t canary;} buffer,before;
    memset(&buffer,0x5a,sizeof(buffer));memcpy(&before,&buffer,sizeof(buffer));errno=0;
    n=query(&buffer.info,sizeof(buffer.info)-1);
    int short_ok=n<=0 && errno==ENOSPC && !memcmp(&before,&buffer,sizeof(buffer));
    errno=0;n=query((void*)8,sizeof(initial));int bad_ok=n<=0 && errno==EFAULT;
    errno=0;n=proc_pidinfo(0x7fffffff,PROC_PIDUNIQIDENTIFIERINFO,1,&buffer.info,sizeof(buffer.info));
    int absent_ok=n<=0 && errno==ESRCH && !memcmp(&before,&buffer,sizeof(buffer));
    n=query(&buffer.info,sizeof(buffer));int exact_ok=n==(int)sizeof(initial) && buffer.canary==before.canary && !memcmp(&buffer.info,&initial,sizeof(initial));
    printf("proc-identity-complete nonce=%s uniqueid=%llu generation=%u parent=%llu uuid-matches-image=%d thread-stable=%d short-refused=%d bad-pointer-refused=%d absent-pid-refused=%d exact-copyout=%d\n",argv[2],(unsigned long long)initial.p_uniqueid,initial.p_idversion,(unsigned long long)initial.p_puniqueid,uuid_ok,thread_ok,short_ok,bad_ok,absent_ok,exact_ok);
    return short_ok && bad_ok && absent_ok && exact_ok?0:8;
}
