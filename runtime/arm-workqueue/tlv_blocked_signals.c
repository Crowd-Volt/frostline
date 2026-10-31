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
 * forked child that blocks SIGSEGV with its own SIGSEGV handler installed:
 * XNU (handle_ux_exception) and Linux (force_sig_fault) end a thread whose
 * synchronous fault is blocked with the default action, without its handler. */
#include <pthread.h>
#include <signal.h>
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
/* Child: SIGSEGV handler installed, SIGSEGV blocked, then a load from an unmapped page.
 * The child reads no thread-local: Darling never emulates TPIDRRO in a forked child. */
static int blocked_fault_status(void){
 pid_t pid=fork();
 if(pid<0)return -1;
 if(pid==0){
  struct sigaction sa;memset(&sa,0,sizeof(sa));sa.sa_handler=on_segv;
  sigset_t segv;sigemptyset(&segv);sigaddset(&segv,SIGSEGV);
  if(sigaction(SIGSEGV,&sa,NULL)||pthread_sigmask(SIG_BLOCK,&segv,NULL)||!segv_blocked())_exit(41);
  volatile long *bad=(volatile long*)16;(void)*bad;
  _exit(42);
 }
 int status=0;if(waitpid(pid,&status,0)!=pid)return -1;
 return status;
}
int main(int argc,char **argv){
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
 begin("child-blocked-genuine-fault");
 int status=blocked_fault_status();
 printf("tlv-blocked-child nonce=%s signaled=%d signal=%d exited=%d\n",nonce,WIFSIGNALED(status),WIFSIGNALED(status)?WTERMSIG(status):0,WIFEXITED(status)?WEXITSTATUS(status):-1);
 if(!WIFSIGNALED(status)||WTERMSIG(status)!=SIGSEGV)return 18;reads++;
 printf("tlv-blocked-complete nonce=%s cases=%d mask-preserved=1 blocked-fault-default=1\n",nonce,reads);
 return 0;
}
