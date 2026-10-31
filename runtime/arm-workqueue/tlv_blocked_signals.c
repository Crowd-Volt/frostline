/* Thread-local variables read while the thread blocks signals.
 * Measured on h73 (app-h73-N-DNS-20261031T193945Z-19ec68): with Hermes live,
 * the app died by SIGSEGV at 220s and no tpidrro-emulation decline or
 * native-fault line was printed. Darling emulates every __tlv_get_addr read of
 * TPIDRRO_EL0 from a SIGSEGV handler (382384 hits in that run). Linux kills a
 * thread outright when a fault arrives while SIGSEGV is blocked, so any
 * thread-local read with all signals blocked dies silently. Darwin reference:
 * a thread-local read never faults, whatever the signal mask, and the mask the
 * thread set is the mask it reads back (sigprocmask(2), pthread_sigmask(3)).
 * Cases: unblocked baseline; main thread with all signals blocked; a thread
 * created while all signals are blocked (it inherits the mask); an app
 * signal handler installed with a full sa_mask; and a genuine fault in a
 * spawned child of this same executable that blocks SIGSEGV with its own
 * SIGSEGV handler installed: XNU (handle_ux_exception) and Linux
 * (force_sig_fault) end a thread whose synchronous fault is blocked with the
 * default action, without its handler. */
#include <crt_externs.h>
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
static const char *nonce;
static __thread volatile long slot;
static int reads;
/* Write then read back this thread's slot; noinline keeps each access a TLV call. */
static __attribute__((noinline)) int touch(long value){slot=value;return slot==value;}
static int segv_blocked(void){sigset_t now;sigemptyset(&now);return !pthread_sigmask(SIG_BLOCK,NULL,&now)&&sigismember(&now,SIGSEGV);}
static void begin(const char *name){printf("tlv-blocked-begin nonce=%s case=%s\n",nonce,name);}
static void *blocked_thread(void *p){
 int *ok=p;*ok=segv_blocked()&&touch(3)&&touch(4)&&segv_blocked();
 return NULL;
}
static volatile int handler_ok;
static void on_usr1(int sig){(void)sig;handler_ok=segv_blocked()&&touch(5)&&touch(6);}
static void on_segv(int sig){(void)sig;static const char m[]="tlv-blocked-child-handler-ran\n";write(1,m,sizeof(m)-1);_exit(40);}
/* Fault-child mode, entered by argv marker before the cases above, so a spawned
 * child never spawns again. It completes normal framework init first, then
 * installs its own SIGSEGV handler, blocks SIGSEGV, and loads from an unmapped
 * page; it reads no thread-local after the block. Every setup failure exits
 * with its own code so the parent reports it distinctly: 41 handler install,
 * 42 mask, 43 survived the load. */
static int fault_child(const char *child_nonce){
 setbuf(stdout,NULL);alarm(20);
 printf("tlv-blocked-fault-child nonce=%s begin\n",child_nonce);
 struct sigaction sa;memset(&sa,0,sizeof(sa));sa.sa_handler=on_segv;
 sigset_t segv;sigemptyset(&segv);sigaddset(&segv,SIGSEGV);
 if(sigaction(SIGSEGV,&sa,NULL))_exit(41);
 if(pthread_sigmask(SIG_BLOCK,&segv,NULL)||!segv_blocked())_exit(42);
 printf("tlv-blocked-fault-child nonce=%s armed-handler=1 blocked=1 address=16\n",child_nonce);
 volatile long *bad=(volatile long*)16;(void)*bad;
 printf("tlv-blocked-fault-child nonce=%s survived\n",child_nonce);
 _exit(43);
}
/* Reap exactly this child, retrying only on EINTR; status is always written. */
static int wait_child(pid_t pid,int *status){
 *status=0;
 for(;;){
  pid_t r=waitpid(pid,status,0);
  if(r==pid)return 0;
  if(r<0&&errno==EINTR)continue;
  return -1;
 }
}
int main(int argc,char **argv){
 if(argc==3&&strcmp(argv[1],"fault-child")==0)return fault_child(argv[2]);
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);
 sigset_t all,old;sigfillset(&all);
 begin("unblocked");if(!touch(1))return 10;reads++;
 begin("main-blocked");
 if(pthread_sigmask(SIG_SETMASK,&all,&old))return 11;
 if(!segv_blocked()||!touch(2))return 12;
 if(!segv_blocked())return 13;reads++;
 begin("thread-created-blocked");
 pthread_t t;int ok=0;
 if(pthread_create(&t,NULL,blocked_thread,&ok)||pthread_join(t,NULL)||!ok)return 14;reads++;
 if(pthread_sigmask(SIG_SETMASK,&old,NULL)||segv_blocked())return 15;
 begin("handler-full-mask");
 struct sigaction sa;memset(&sa,0,sizeof(sa));sa.sa_handler=on_usr1;sigfillset(&sa.sa_mask);
 if(sigaction(SIGUSR1,&sa,NULL)||raise(SIGUSR1)||!handler_ok)return 16;reads++;
 if(segv_blocked())return 17;
 begin("spawn-blocked-genuine-fault");
 /* Spawn this same fixture through ordinary argv, with argv[0] the fixture path
  * inside the prefix exactly as the executor passed it to us. The child inherits
  * our environment, the executor's process group (killpg covers it), and our
  * restored unblocked mask; its own alarm(20) bounds it if the fault misfires. */
 char *cargv[4]={argv[0],"fault-child",(char*)nonce,NULL};
 char **env=*_NSGetEnviron();
 pid_t pid;
 if(posix_spawn(&pid,argv[0],NULL,NULL,cargv,env))return 18;
 int status;
 if(wait_child(pid,&status))return 19;
 printf("tlv-blocked-child nonce=%s signaled=%d signal=%d exited=%d\n",nonce,WIFSIGNALED(status),WIFSIGNALED(status)?WTERMSIG(status):0,WIFEXITED(status)?WEXITSTATUS(status):-1);
 if(WIFEXITED(status))return 20+WEXITSTATUS(status);
 if(!WIFSIGNALED(status)||WTERMSIG(status)!=SIGSEGV)return 21;reads++;
 printf("tlv-blocked-complete nonce=%s cases=%d mask-preserved=1 blocked-fault-default=1\n",nonce,reads);
 return 0;
}
