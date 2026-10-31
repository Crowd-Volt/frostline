/* Per-thread override identity (gettid).
 * Measured on h82 (app-h82-N-DNS-20261031T232228Z-265582): the Demoapp JS thread entered
 * ReactInstance::loadScript and crashed in glog LogMessage::Init calling a LogStream method through
 * vptr 0x0000000500000000. Just before, glog's GetTID (ReactNativeDependencies +0x19224) calls
 * syscall(SYS_gettid) with no arguments to probe for Linux gettid; Darwin's variadic syscall takes
 * uidp/gidp from the caller's stack, and Darling's sys_gettid stored the process uid/gid through
 * them unconditionally and returned 0. Darwin reference (XNU bsd/kern/kern_prot.c gettid): a thread
 * without a settid override identity (UT_SETUID) gets ESRCH and nothing is stored.
 * Cases: gettid with sentinel uid/gid fails with ESRCH and leaves both unchanged; the same when the
 * call passes no arguments and the stack slots the variadic call reads hold the sentinel addresses
 * (glog's shape); the same on a second thread; getuid/getgid are unchanged. */
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <sys/syscall.h>
#include <unistd.h>
#define SENTINEL 0x5a5a5a5a
static const char *nonce;
/* Darwin arm64 passes the ninth and tenth fixed arguments in the stack slots where the variadic
 * syscall reads its first two arguments, so this calls syscall(SYS_gettid) with no arguments of its
 * own while those slots hold chosen addresses. */
typedef long (*fixed_syscall_t)(int,long,long,long,long,long,long,long,int*,int*);
static int check(const char *shape,int stack_only){
 volatile int uid=SENTINEL,gid=SENTINEL;errno=0;long r;
 if(stack_only)r=((fixed_syscall_t)(void*)syscall)(SYS_gettid,0,0,0,0,0,0,0,(int*)&uid,(int*)&gid);
 else r=syscall(SYS_gettid,(int*)&uid,(int*)&gid);
 int e=errno;
 printf("gettid-identity nonce=%s shape=%s result=%ld errno=%d uid=%#x gid=%#x\n",nonce,shape,r,e,(unsigned)uid,(unsigned)gid);
 if(uid!=SENTINEL||gid!=SENTINEL)return 1;
 if(r!=-1||e!=ESRCH)return 2;
 return 0;
}
static void *second(void *arg){(void)arg;return (void*)(long)check("thread",0);}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);
 uid_t u=getuid();gid_t g=getgid();int r;
 if((r=check("direct",0)))return 10+r;
 if((r=check("stack",1)))return 20+r;
 pthread_t t;void *v;
 if(pthread_create(&t,NULL,second,NULL)||pthread_join(t,&v))return 30;
 if((r=(int)(long)v))return 30+r;
 if(getuid()!=u||getgid()!=g)return 40;
 printf("gettid-identity-complete nonce=%s cases=3 esrch=3 stores=0\n",nonce);
 return 0;
}
