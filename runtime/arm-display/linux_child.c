/* Linux host launcher boundary, not an Apple syscall implementation.
 * clone(SIGCHLD) creates an actual Linux child. It does only raw execve or exit
 * before replacing its address space with mldr; no Darwin code runs post-fork.
 * The registered Darwin parent owns the real bootstrap receive service.
 */
#include <stdint.h>
#include <stdio.h>
#include <sys/wait.h>
#include <fcntl.h>
#include <unistd.h>
extern char **environ;
int linux_display_wait_child(long);
#ifdef ARM_UIS_INITIALIZATION
extern void linux_display_publish_child(long);
extern void linux_display_child_exited(long);
#endif
static long linux_call(long n,long a,long b,long c,long d,long e) {
 register long x8 __asm__("x8")=n,x0 __asm__("x0")=a,x1 __asm__("x1")=b,x2 __asm__("x2")=c,x3 __asm__("x3")=d,x4 __asm__("x4")=e;
 __asm__ volatile("svc #0":"+r"(x0):"r"(x8),"r"(x1),"r"(x2),"r"(x3),"r"(x4):"memory","cc");return x0;
}
/* Raw rt_sigaction(SIGPIPE, SIG_DFL) in a raw clone child, before execve: the provider ignores
 * SIGPIPE (launcher.c) and an ignored disposition survives execve. */
static void child_default_sigpipe(void) {
 long act[4]={0,0,0,0}; /* sa_handler=SIG_DFL, sa_flags, sa_restorer, sa_mask */
 linux_call(134,13,(long)act,0,8,0);
}
/* lab 4 L4-0056: spawn and wait are separate so launcher.c can start the app child before linux_display_start()
 * (early children). publish=0 leaves the registry publication to the caller, after initialization; the child's
 * bootstrap requests are held until then. Returns the child PID or a negative launcher exit code. */
long linux_display_spawn_child(const char *mldr,char *const *args,const char *pid_path,int publish) {
 long child=linux_call(220,17,0,0,0,0);
 if(child==0){child_default_sigpipe();linux_call(221,(long)mldr,(long)args,(long)environ,0,0);linux_call(93,127,0,0,0,0);__builtin_unreachable();}
 if(child<0){fprintf(stderr,"linux-display clone failed %ld\n",child);return -91;}
#ifdef ARM_UIS_INITIALIZATION
 /* Publish the real parent-side clone result before any PID-file I/O. The
  * independent registry audit must match this still-owned child lifetime. */
 if(publish)linux_display_publish_child(child);
#else
 (void)publish;
#endif
 if(pid_path){
  int fd=open(pid_path,O_WRONLY|O_CREAT|O_EXCL,0600);
  if(fd<0)return -94;
  int n=dprintf(fd,"%ld\n",child);int rc=close(fd);
  if(n<=0||rc)return -95;
 }
 fprintf(stderr,"linux-display launched actual-child pid=%ld\n",child);
 return child;
}
int linux_display_argv(const char *mldr,char *const *args,const char *pid_path) {
 long child=linux_display_spawn_child(mldr,args,pid_path,1);
 if(child<0)return (int)-child;
 return linux_display_wait_child(child);
}
/* lab 4 L4-0141 (app-only): the raw wait alone; the caller decides between the exit hook and a replacement child.
 * Returns the launcher exit code of that child, as linux_display_wait_child does. */
int linux_display_wait_child_status(long child,long *waited_out) {
 int status=0;long waited;
 do{waited=linux_call(260,child,(long)&status,0,0,0);}while(waited==-4);
 fprintf(stderr,"linux-display real-child pid=%ld waited=%ld status=%x\n",child,waited,status);
 if(waited_out)*waited_out=waited;
 if(waited!=child)return 92;
 return WIFEXITED(status)?WEXITSTATUS(status):WIFSIGNALED(status)?128+WTERMSIG(status):93;
}
int linux_display_wait_child(long child) {
 long waited=0;int rc=linux_display_wait_child_status(child,&waited);
#ifdef ARM_UIS_INITIALIZATION
 linux_display_child_exited(child);
#endif
 return rc;
}

/* The provider's own second image: same raw clone/execve boundary, no PID
 * publication. The caller owns waiting and termination. */
long linux_display_clone_image(const char *mldr,char *const *args) {
 long child=linux_call(220,17,0,0,0,0);
 if(child==0){child_default_sigpipe();linux_call(221,(long)mldr,(long)args,(long)environ,0,0);linux_call(93,127,0,0,0,0);__builtin_unreachable();}
 return child;
}
int linux_display_wait_image(long child,int kill_first) {
 if(kill_first)linux_call(129,child,9,0,0,0);
 int status=0;long waited;
 do{waited=linux_call(260,child,(long)&status,0,0,0);}while(waited==-4);
 fprintf(stderr,"linux-display bootstrap-stage image pid=%ld waited=%ld status=%x killed=%d\n",child,waited,status,kill_first);
 if(waited!=child)return 92;
 return WIFEXITED(status)?WEXITSTATUS(status):WIFSIGNALED(status)?128+WTERMSIG(status):93;
}

/* lab 2 C55: a device-host generation (the per-app DisplayHost chain): explicit environment, own session (setsid), so the
 * runner can end exactly that generation with killpg(pid) while the device host and its daemons stay. */
long linux_display_clone_image_envp_session(const char *mldr,char *const *args,char *const *envp) {
 long child=linux_call(220,17,0,0,0,0);
 if(child==0){child_default_sigpipe();linux_call(157,0,0,0,0,0);linux_call(221,(long)mldr,(long)args,(long)envp,0,0);linux_call(93,127,0,0,0,0);__builtin_unreachable();}
 return child;
}

int linux_display_child(const char *mldr,const char *program,const char *mode) {
 char *args[]={(char *)mldr,(char *)program,(char *)mode,NULL};
 return linux_display_argv(mldr,args,NULL);
}

/* Same raw clone/execve boundary, but the child's stdout/stderr are redirected
 * to owned files and a few DYLD diagnostics are enabled for this child only. */
/* lab 2 C16: the same, with an explicit environment (hosted daemons start from the provider's pre-child snapshot, never
 * from the live environment the launcher later prepares for the app child). */
long linux_display_clone_image_redirect_envp(const char *mldr,char *const *args,const char *out_path,const char *err_path,
                                             char *const *envp);
long linux_display_clone_image_redirect(const char *mldr,char *const *args,const char *out_path,const char *err_path) {
 extern char **environ;
 return linux_display_clone_image_redirect_envp(mldr,args,out_path,err_path,environ);
}
long linux_display_clone_image_redirect_envp(const char *mldr,char *const *args,const char *out_path,const char *err_path,
                                             char *const *envp) {
 char dump[4096]; { size_t i=0; for(;out_path[i]&&i<sizeof(dump)-24;i++)dump[i]=out_path[i]; dump[i]=0; }
 { char *sl=__builtin_strrchr(dump,'/'); if(sl){ char *dot=__builtin_strrchr(sl,'.'); if(dot)__builtin_strcpy(dot,"-spawn-env.txt"); else __builtin_strcpy(sl+1,"daemon-spawn-env.txt"); } }
 long child=linux_call(220,17,0,0,0,0);
 if(child==0){
  /* lab 2 C16: O_WRONLY|O_CREAT|O_APPEND (was O_TRUNC): a relaunched job (crash or demand) appends to its own per-launch
   * files, so the crashed instance's last lines survive (MEASURED fe2/fe4: the relaunch erased lsd's crash output). */
  long fd_out=linux_call(56,-100,(long)out_path,0x441,0600,0);  /* openat(AT_FDCWD,...) */
  long fd_err=linux_call(56,-100,(long)err_path,0x441,0600,0);
  if(fd_out>=0&&fd_out!=1)linux_call(24,fd_out,1,0,0,0);  /* dup3(old,new,0) */
  if(fd_err>=0&&fd_err!=2)linux_call(24,fd_err,2,0,0,0);
  { long df=linux_call(56,-100,(long)dump,0x241,0600,0);
    if(df>=0){ char line[8192]; int n;
      for(char *const *e=envp;*e;e++){ n=0; for(char *p=*e;*p&&n<(int)sizeof(line)-2;p++)line[n++]=*p; line[n++]='\n'; linux_call(64,df,(long)line,n,0,0); }
      n=0; for(char **a=args;*a;a++){ for(char *p=*a;*p&&n<(int)sizeof(line)-40;p++)line[n++]=*p; line[n++]=32; }
      line[n++]='\n'; linux_call(64,df,(long)line,n,0,0);
      char cw[512]; long c=linux_call(17,(long)cw,4096,0,0,0); if(c>0){ linux_call(64,df,(long)"cwd=",4,0,0); linux_call(64,df,(long)cw,c,0,0); linux_call(64,df,(long)"\n",1,0,0);} 
      linux_call(57,df,0,0,0,0); } }
  child_default_sigpipe();
  linux_call(157,0,0,0,0,0); /* setsid: own session/process group, like launchd */
  linux_call(221,(long)mldr,(long)args,(long)envp,0,0);
  linux_call(93,127,0,0,0,0);__builtin_unreachable();
 }
 return child;
}
