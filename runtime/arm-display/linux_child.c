/* Linux host launcher boundary, not an Apple syscall implementation.
 * clone(SIGCHLD) creates an actual Linux child. It does only raw execve or exit
 * before replacing its address space with mldr; no Darwin code runs post-fork.
 * The registered Darwin parent owns the real bootstrap receive service.
 */
#include <stdint.h>
#include <stdio.h>
#include <sys/wait.h>
extern char **environ;
static long linux_call(long n,long a,long b,long c,long d,long e) {
 register long x8 __asm__("x8")=n,x0 __asm__("x0")=a,x1 __asm__("x1")=b,x2 __asm__("x2")=c,x3 __asm__("x3")=d,x4 __asm__("x4")=e;
 __asm__ volatile("svc #0":"+r"(x0):"r"(x8),"r"(x1),"r"(x2),"r"(x3),"r"(x4):"memory","cc");return x0;
}
int linux_display_child(const char *mldr,const char *program,const char *mode) {
 char *args[]={(char *)mldr,(char *)program,(char *)mode,NULL};
 long child=linux_call(220,17,0,0,0,0);
 if(child==0){linux_call(221,(long)mldr,(long)args,(long)environ,0,0);linux_call(93,127,0,0,0,0);__builtin_unreachable();}
 if(child<0){fprintf(stderr,"linux-display clone failed %ld\n",child);return 91;}
 int status=0;long waited;
 do{waited=linux_call(260,child,(long)&status,0,0,0);}while(waited==-4);
 fprintf(stderr,"linux-display real-child pid=%ld waited=%ld status=%x\n",child,waited,status);
 if(waited!=child)return 92;
 return WIFEXITED(status)?WEXITSTATUS(status):WIFSIGNALED(status)?128+WTERMSIG(status):93;
}
