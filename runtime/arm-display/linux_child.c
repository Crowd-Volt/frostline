/* Linux host launcher boundary, not an Apple syscall implementation.
 * clone(SIGCHLD) creates an actual Linux child. The child uses Linux syscalls
 * until it replaces its address space with mldr.
 * The registered Darwin parent owns the real bootstrap receive service.
 */
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include <sys/wait.h>
#include <fcntl.h>
#include <unistd.h>
extern char **environ;
int linux_display_wait_child(long);
#ifdef ARM_UIS_INITIALIZATION
extern void linux_display_publish_child(long);
extern void linux_display_child_exited(long);
extern void linux_display_apps_first(const char *);   /* launcher.c (p-crashes) */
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

#include <stdlib.h>
#include "spawn_env_dump.h"   /* metal-16: fl_spawn_env_line, one line of a job's spawn-env dump */
static int guest_policy_fd = -1;
enum { guest_policy_exit = 96 };

/* Only the two trusted bootstrap images inherit the ruleset. The serving image
 * retains it for subsequent guest spawns and removes both keys before making
 * any of the snapshots used for guest environments. */
static int generation_channel_fd = -1;
static char protected_image[4096];

/* The persistent DeviceHost's private channel to the runner: an inherited AF_UNIX SOCK_SEQPACKET descriptor. The serving
 * image keeps it close-on-exec; stage one closes its copy. No path names it, so no device file can stand in for it. */
static int generation_channel(int retain) {
 const char *value = getenv("LINUX_DISPLAY_GENERATION_CHANNEL");
 if(!value)return 0;
 char *end = NULL;
 long fd = strtol(value,&end,10);
 int type = 0;
 unsigned length = sizeof(type);
 if(end==value || *end || fd<3 || fd>INT32_MAX || unsetenv("LINUX_DISPLAY_GENERATION_CHANNEL") ||
    linux_call(209,fd,1,3,(long)&type,(long)&length) || type!=5 || linux_call(25,fd,2,1,0,0)<0) {
  fprintf(stderr,"linux-display generation-channel rejected\n");
  return guest_policy_exit;
 }
 if(retain)generation_channel_fd=(int)fd;
 else linux_call(57,fd,0,0,0,0);
 return 0;
}

int linux_display_generation_channel(void) { return generation_channel_fd; }

/* lab 3 v194: a warm-pool standby's bind channel, a second private
 * AF_UNIX SOCK_SEQPACKET descriptor from the runner. The device host holds it close-on-exec and hands it to generation 1 only,
 * when that request asks for a standby generation, then closes its own copy (one bind per launch). The generation's serving
 * image keeps it close-on-exec, waits on it for the claimed app's identity and closes it once bound. No path names it. */
static int bind_channel_fd = -1;
static int bind_channel(int retain) {
 const char *value = getenv("LINUX_DISPLAY_BIND_CHANNEL");
 if(!value)return 0;
 char *end = NULL;
 long fd = strtol(value,&end,10);
 int type = 0;
 unsigned length = sizeof(type);
 if(end==value || *end || fd<3 || fd>INT32_MAX || unsetenv("LINUX_DISPLAY_BIND_CHANNEL") ||
    linux_call(209,fd,1,3,(long)&type,(long)&length) || type!=5 || linux_call(25,fd,2,1,0,0)<0) {
  fprintf(stderr,"linux-display bind-channel rejected\n");
  return guest_policy_exit;
 }
 if(retain)bind_channel_fd=(int)fd;
 else linux_call(57,fd,0,0,0,0);
 return 0;
}
int linux_display_bind_channel(void) { return bind_channel_fd; }
void linux_display_bind_channel_close(void) {
 if(bind_channel_fd>=0)linux_call(57,bind_channel_fd,0,0,0,0);
 bind_channel_fd=-1;
}
int linux_display_guest_policy_held(void) { return guest_policy_fd>=0; }
int linux_display_guest_policy_number(void) { return guest_policy_fd; }
const char *linux_display_protected_image(void) { return protected_image[0] ? protected_image : NULL; }

int linux_display_guest_policy(int retain) {
 if(generation_channel(retain)||bind_channel(retain))return guest_policy_exit;
 const char *image = getenv("LINUX_DISPLAY_PROTECTED_BOOTSTRAP");
 const char *value = getenv("LINUX_DISPLAY_GUEST_POLICY_FD");
 if(!image && !value)return 0; /* standalone fixtures; the runner always sets both for a software display */
 char *end = NULL;
 long fd = value ? strtol(value,&end,10) : -1;
 if(!image || image[0]!='/' || !value || end==value || *end || fd<3 || fd>INT32_MAX){
  fprintf(stderr,"linux-display guest-policy rejected phase=bootstrap errno=22\n");
  return guest_policy_exit;
 }
 long rc = linux_call(25,fd,2,1,0,0); /* fcntl(F_SETFD, FD_CLOEXEC) */
 if(retain && snprintf(protected_image,sizeof(protected_image),"%s",image)>=(int)sizeof(protected_image))rc=-36;
 if(rc<0 || unsetenv("LINUX_DISPLAY_GUEST_POLICY_FD") || unsetenv("LINUX_DISPLAY_PROTECTED_BOOTSTRAP")){
  fprintf(stderr,"linux-display guest-policy rejected phase=bootstrap errno=%ld\n",rc<0 ? -rc : 22L);
  return guest_policy_exit;
 }
 if(retain){
  guest_policy_fd=(int)fd;
  /* lab 3 v161 (#1023 review A): the runner fails a launch it marked required unless this line is in the generation's log */
  fprintf(stderr,"linux-display guest-policy retained fd=%ld\n",fd);
 }
 else linux_call(57,fd,0,0,0,0);
 return 0;
}

/* One frostline-limit-hit line per refused guest (status, run show and doctor list it): which program was not started
 * and the Linux error of its confinement setup. The caller decides what else fails (launch, or the job's names). */
static void guest_policy_refused(const char *program,long error) {
 const char *base=program?__builtin_strrchr(program,'/'):NULL;
 base=base?base+1:program?program:"?";
 long ts[2]={0,0};
 linux_call(113,1,(long)ts,0,0,0); /* clock_gettime(CLOCK_MONOTONIC) */
 fprintf(stderr,"frostline-limit-hit name=guest-confinement-setup lane=lab3 pid=%ld proc=%.64s value=%ld limit=0 real=none "
         "action=refused n=1 t_us=%llu\n",linux_call(172,0,0,0,0,0),base,error,
         (unsigned long long)ts[0]*1000000ull+(unsigned long long)ts[1]/1000ull);
}

/* #1023 review E: a tripwire, inside the serving image, for a child that did not come through clone_guest (for example a
 * Darwin fork or posix_spawn in framework code linked here), which would run outside the nested ruleset. clone_guest records
 * each child that acknowledged landlock_restrict_self. The record is this image's memory, which a nested guest cannot
 * write; the list of children is the kernel's. A live direct child missing from the record at two looks ends the image.
 * Trusted stage images are cloned by other images (stage one, the device host), never by the serving image.
 * It is not a boundary: such a child runs unconfined until the next look (every 30 s), a shorter-lived one is never seen,
 * on a Yama ptrace_scope=0 host it can attach to this image first, and the device host starts no watcher. */
unsigned long long linux_display_start_ticks(long pid);
/* One word per guest, so a reader never sees half an entry: start ticks above the 22 bits a PID needs (PID_MAX_LIMIT).
 * A reused PID has another start time, so it does not count as the guest that had it before. */
enum { nested_max = 1024, nested_pid_bits = 22 };
static uint64_t nested[nested_max];
static int nested_broken;   /* 0, or why the record is incomplete: every later audit would name innocent guests */
enum { nested_full = 1, nested_no_start = 2 };
static uint64_t nested_key(long pid) {
 unsigned long long start=linux_display_start_ticks(pid);
 return start?(uint64_t)start<<nested_pid_bits|(uint64_t)pid:0;
}
static void nested_record(long pid) {
 uint64_t key=nested_key(pid);
 if(!key){__atomic_store_n(&nested_broken,nested_no_start,__ATOMIC_RELEASE);return;}
 for(int pass=0;pass<2;pass++)
  for(int i=0;i<nested_max;i++){
   uint64_t old=__atomic_load_n(&nested[i],__ATOMIC_ACQUIRE);
   /* second pass: reuse the slot of a guest that is gone */
   if(old && (!pass || nested_key((long)(old&((1u<<nested_pid_bits)-1)))==old))continue;
   if(__atomic_compare_exchange_n(&nested[i],&old,key,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE))return;
  }
 __atomic_store_n(&nested_broken,nested_full,__ATOMIC_RELEASE);
}
static int nested_has(long pid) {
 uint64_t key=nested_key(pid);
 if(key)for(int i=0;i<nested_max;i++)if(__atomic_load_n(&nested[i],__ATOMIC_ACQUIRE)==key)return 1;
 return 0;
}
static long proc_read(const char *path,char *buf,unsigned long size) {
 long fd=linux_call(56,-100,(long)path,0x80000,0,0);   /* openat(AT_FDCWD, O_RDONLY|O_CLOEXEC): the host's /proc */
 if(fd<0)return fd;
 unsigned long used=0;long n=0;
 while(used+1<size){
  do{n=linux_call(63,fd,(long)(buf+used),size-1-used,0,0);}while(n==-4);
  if(n<=0)break;
  used+=(unsigned long)n;
 }
 linux_call(57,fd,0,0,0,0);
 buf[used]=0;
 return n<0?n:(long)used;
}
static int running(long pid) {
 char path[64],buf[512];
 snprintf(path,sizeof(path),"/proc/%ld/stat",pid);
 if(proc_read(path,buf,sizeof(buf))<=0)return 0;
 const char *end=__builtin_strrchr(buf,')');
 return end && end[1]==' ' && end[2]!='Z' && end[2]!='X';
}
/* The running direct children of this process that are not in the record: their count (the first MAX in OUT), or a negative
 * Linux error. *SEEN gets the number of children listed. */
int linux_display_unnested_children(long *out,int max,int *seen) {
 long dir=linux_call(56,-100,(long)"/proc/self/task",0x80000|0x4000,0,0);   /* O_DIRECTORY (arm64) */
 if(dir<0)return (int)dir;
 int found=0,listed=0;
 char entries[2048],path[96],list[8192];
 long n;
 while((n=linux_call(61,dir,(long)entries,sizeof(entries),0,0))>0){   /* getdents64 */
  for(long at=0;at<n;){
   unsigned short length;__builtin_memcpy(&length,entries+at+16,sizeof(length));
   const char *name=entries+at+19;
   at+=length;
   if(name[0]<'0'||name[0]>'9')continue;
   snprintf(path,sizeof(path),"/proc/self/task/%s/children",name);
   long got=proc_read(path,list,sizeof(list));
   if(got<0 && got!=-3){   /* ESRCH: a thread that ended after it was listed. ENOENT can be that, or no children file at all */
    char task[96];
    snprintf(task,sizeof(task),"/proc/self/task/%s/stat",name);
    char one[64];
    if(got!=-2 || proc_read(task,one,sizeof(one))>0){linux_call(57,dir,0,0,0,0);return (int)got;}
   }
   if(got<=0)continue;
   for(char *p=list;*p;){
    char *end;long child=strtol(p,&end,10);
    if(end==p)break;
    p=end;
    if(child<=0)continue;
    listed++;
    if(!nested_has(child) && running(child)){if(found<max)out[found]=child;found++;}
   }
  }
 }
 linux_call(57,dir,0,0,0,0);
 if(seen)*seen=listed;
 return n<0?(int)n:found;
}
static void nap(long ms) {
 struct timespec t={ms/1000,(ms%1000)*1000000L};
 while(nanosleep(&t,&t)&&errno==EINTR){}
}
/* One audit: a child seen unrecorded, and still unrecorded SETTLE_MS later (clone_guest records it only after its
 * acknowledgement). Returns that child, 0 when there is none, or a negative reason when the audit could not run: a Linux
 * error, or -1 for an incomplete record or an empty child list (a serving image has spawned its app and daemons, so a
 * list with nothing in it was not read). */
long linux_display_nesting_audit(long settle_ms,int *seen) {
 long first[16],again[16];
 if(__atomic_load_n(&nested_broken,__ATOMIC_ACQUIRE))return -1;
 int listed=0;
 int a=linux_display_unnested_children(first,16,&listed);
 if(seen)*seen=listed;
 if(a<0)return a;
 if(!listed)return -1;
 if(!a)return 0;
 nap(settle_ms);
 int b=linux_display_unnested_children(again,16,seen);
 if(b<0)return b;
 for(int i=0;i<a&&i<16;i++)for(int j=0;j<b&&j<16;j++)if(first[i]==again[j])return again[j];
 return 0;
}
/* A frostline-limit-hit line (status, run show and doctor list it): the tripwire is off, and why. */
static void nesting_unavailable(long why,int seen) {
 long ts[2]={0,0};
 linux_call(113,1,(long)ts,0,0,0);
 fprintf(stderr,"linux-display guest-policy nesting-audit children=%d result=unavailable reason=%ld\n",seen,why);
 fprintf(stderr,"frostline-limit-hit name=guest-nesting-audit lane=lab3 pid=%ld proc=DisplayHost value=%ld limit=%d real=none "
         "action=unavailable n=1 t_us=%llu\n",linux_call(172,0,0,0,0,0),why,nested_max,
         (unsigned long long)ts[0]*1000000ull+(unsigned long long)ts[1]/1000ull);
}
/* Before the image ends: kill each unrecorded child, and the process group it leads if it made one (a child in its own
 * session is outside the group the runner ends). They are unreaped, so their PIDs still name them. Returns the rounds'
 * kill count; a few rounds cover more than one list's worth and children that appear meanwhile. */
static int nesting_kill(void) {
 int killed=0;
 for(int round=0;round<8;round++){
  long found[16];int seen=0;
  int n=linux_display_unnested_children(found,16,&seen);
  if(n<=0)break;
  for(int i=0;i<n&&i<16;i++){
   linux_call(129,-found[i],9,0,0,0);
   if(linux_call(129,found[i],9,0,0,0)==0)killed++;
  }
  nap(20);
 }
 return killed;
}
static void *nesting_watch(void *unused) {
 (void)unused;
 long last=1;   /* no answer reported yet; then 0 or the last negative reason */
 for(long wait_ms=5000;;wait_ms=30000){
  nap(wait_ms);
  int seen=0;
  long child=linux_display_nesting_audit(2000,&seen);
  if(child>0){
   int killed=nesting_kill();
   fprintf(stderr,"linux-display guest-policy unconfined-child pid=%ld children=%d killed=%d\n",child,seen,killed);
   guest_policy_refused("unconfined-child",child);
   fflush(stderr);
   linux_call(94,guest_policy_exit,0,0,0,0);   /* exit_group: fail closed */
  }
  if(child==last)continue;
  if(child<0)nesting_unavailable(child,seen);
  else fprintf(stderr,"linux-display guest-policy nesting-audit children=%d result=all-nested\n",seen);
  fflush(stderr);
  last=child;
 }
}
static void nesting_watch_start(void) {
 static int started;
 if(guest_policy_fd<0 || __atomic_exchange_n(&started,1,__ATOMIC_ACQ_REL))return;
 pthread_t thread;
 int error=pthread_create(&thread,NULL,nesting_watch,NULL);
 if(error){nesting_unavailable(-error,0);return;}
 pthread_detach(thread);
}

/* Confirm nesting before publishing the PID or handing it to a job registry.
 * No guest instruction executes on a setup failure. The single pipe word has
 * only one writer and the acknowledgement descriptors never cross exec. */
static long clone_guest(const char *program) {
 if(guest_policy_fd<0)return linux_call(220,17,0,0,0,0);
 int pipefd[2];
 long result=linux_call(59,(long)pipefd,0x80000,0,0,0); /* pipe2(O_CLOEXEC) */
 if(result<0){
  fprintf(stderr,"linux-display guest-policy rejected phase=pipe errno=%ld\n",-result);
  guest_policy_refused(program,-result);
  return -guest_policy_exit;
 }
 long child=linux_call(220,17,0,0,0,0);
 if(!child){
  linux_call(57,pipefd[0],0,0,0,0);
  result=linux_call(446,guest_policy_fd,0,0,0,0); /* landlock_restrict_self */
  linux_call(57,guest_policy_fd,0,0,0,0);
  long written;
  do{written=linux_call(64,pipefd[1],(long)&result,sizeof(result),0,0);}while(written==-4);
  linux_call(57,pipefd[1],0,0,0,0);
  if(result || written!=sizeof(result)){linux_call(93,guest_policy_exit,0,0,0,0);__builtin_unreachable();}
  return 0;
 }
 linux_call(57,pipefd[1],0,0,0,0);
 long count=0;
 if(child>0)do{count=linux_call(63,pipefd[0],(long)&result,sizeof(result),0,0);}while(count==-4);
 linux_call(57,pipefd[0],0,0,0,0);
 if(child>0 && count==sizeof(result) && !result)nested_record(child);
 if(child<0 || (count==sizeof(result) && !result))return child;
 long waited;
 do{waited=linux_call(260,child,0,0,0,0);}while(waited==-4);
 fprintf(stderr,"linux-display guest-policy rejected phase=restrict pid=%ld errno=%ld\n",
         child,count==sizeof(result) ? -result : count<0 ? -count : 5L);
 guest_policy_refused(program,count==sizeof(result) ? -result : count<0 ? -count : 5L);
 return -guest_policy_exit;
}
/* lab 4 L4-0056: spawn and wait are separate so launcher.c can start the app child before linux_display_start()
 * (early children). publish=0 leaves the registry publication to the caller, after initialization; the child's
 * bootstrap requests are held until then. Returns the child PID or a negative launcher exit code. */
long linux_display_spawn_child(const char *mldr,char *const *args,const char *pid_path,int publish) {
 long child=clone_guest(args[1]);
 if(child==0){child_default_sigpipe();linux_call(221,(long)mldr,(long)args,(long)environ,0,0);linux_call(93,127,0,0,0,0);__builtin_unreachable();}
 if(child<0){fprintf(stderr,"linux-display clone failed %ld\n",child);return child==-guest_policy_exit ? child : -91;}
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
 fprintf(stderr,"\nlinux-display launched actual-child pid=%ld\n",child);
 nesting_watch_start();   /* only a serving image spawns an app */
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
 fprintf(stderr,"\nlinux-display real-child pid=%ld waited=%ld status=%x\n",child,waited,status);
 if(waited_out)*waited_out=waited;
 if(waited!=child)return 92;
 return WIFEXITED(status)?WEXITSTATUS(status):WIFSIGNALED(status)?128+WTERMSIG(status):93;
}
int linux_display_wait_child(long child) {
 long waited=0;int rc=linux_display_wait_child_status(child,&waited);
#ifdef ARM_UIS_INITIALIZATION
 linux_display_apps_first("child-exit");   /* p-crashes: the app under test dies before the provider's connections close */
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
/* SEC-2571 N2: the stage-reap record. The `bootstrap-stage image` line goes to the stderr this image shares with the app, which
 * can write the same line itself, so "the render watchdog killed DisplayHost" read from it is the app's word. A generation's
 * stage one also writes its stage image's reap to a pipe its starter made (LINUX_DISPLAY_STAGE_REAP_FD: the device host, which
 * forwards it to the runner on the private generation channel, or the runner itself). Stage one takes it before it clones the
 * stage image and keeps it close-on-exec, so neither the provider nor the app ever holds it; one record, then it is closed. */
static int stage_reap_fd = -1;
int linux_display_stage_reap_take(void) {
 const char *value = getenv("LINUX_DISPLAY_STAGE_REAP_FD");
 if(!value)return 0;
 char *end = NULL;
 long fd = strtol(value,&end,10);
 if(end==value || *end || fd<3 || fd>INT32_MAX || unsetenv("LINUX_DISPLAY_STAGE_REAP_FD") || linux_call(25,fd,2,1,0,0)<0) {
  fprintf(stderr,"linux-display stage-reap rejected\n");
  return guest_policy_exit;
 }
 stage_reap_fd = (int)fd;
 return 0;
}
/* Every other image drops it at once (a non-UIS build has no stage one): the provider and the app must never hold the pipe. */
void linux_display_stage_reap_drop(void) {
 const char *value = getenv("LINUX_DISPLAY_STAGE_REAP_FD");
 if(!value)return;
 char *end = NULL;
 long fd = strtol(value,&end,10);
 if(end!=value && !*end && fd>=3 && fd<=INT32_MAX)linux_call(57,fd,0,0,0,0);
 unsetenv("LINUX_DISPLAY_STAGE_REAP_FD");
}
/* The starter's side (the device host, launcher.c): the pipe, raw Linux calls (this image's Darwin libc would not do). */
int linux_display_stage_reap_pipe(int fds[2]) {
 int raw[2]={-1,-1};
 if(linux_call(59,(long)raw,02000000|04000,0,0,0)<0){fds[0]=fds[1]=-1;return -1;}   /* pipe2(O_CLOEXEC|O_NONBLOCK) */
 fds[0]=raw[0];fds[1]=raw[1];return 0;
}
/* All the pipe holds, up to SIZE bytes (stage one has been reaped, so all of it is there): a reader that got SIZE knows it was stuffed. */
long linux_display_stage_reap_drain(int fd,char *buf,unsigned long size) {
 if(fd<0||!size)return -1;
 unsigned long got=0;
 while(got<size) {
  long r=linux_call(63,fd,(long)(buf+got),(long)(size-got),0,0);
  if(r==-4)continue;
  if(r<=0)break;
  got+=(unsigned long)r;
 }
 return (long)got;
}
/* SEC-2595 F3: the one record stage_reap_record writes, "<pid> <waited> <status hex> <killed>\n" and nothing after it, canonical:
 * no padding, sign or leading zero. A process that reached the pipe before stage one could pad it or stuff it full (stage one's own
 * write then fails, the pipe being O_NONBLOCK); anything but exactly one canonical line is no record. 0 when B[0..N) is one. */
int linux_display_stage_reap_parse(const char *b,long n,long *pid,long *waited,unsigned *status,int *killed) {
 long i=0,p=0,w=0; unsigned long st=0; int d=0,neg=0;
 if(i>=n||b[i]<'1'||b[i]>'9')return -1;
 for(;i<n&&b[i]>='0'&&b[i]<='9';i++){ if(++d>10)return -1; p=p*10+(b[i]-'0'); }
 if(i>=n||b[i++]!=' ')return -1;
 if(i<n&&b[i]=='-'){neg=1;i++;}
 if(i>=n||b[i]<'0'||b[i]>'9'||(b[i]=='0'&&neg))return -1;
 if(b[i]=='0')i++;
 else for(d=0;i<n&&b[i]>='0'&&b[i]<='9';i++){ if(++d>10)return -1; w=w*10+(b[i]-'0'); }
 if(i>=n||b[i++]!=' ')return -1;
 for(d=0;i<n&&((b[i]>='0'&&b[i]<='9')||(b[i]>='a'&&b[i]<='f'));i++){ if(++d>8)return -1; st=st*16+(unsigned long)(b[i]<='9'?b[i]-'0':b[i]-'a'+10); }
 if(!d||i>=n||b[i++]!=' ')return -1;
 if(i>=n||(b[i]!='0'&&b[i]!='1'))return -1;
 int k=b[i++]-'0';
 if(i!=n-1||b[i]!='\n')return -1;
 *pid=p;*waited=neg?-w:w;*status=(unsigned)st;*killed=k;
 return 0;
}
void linux_display_stage_reap_close(int fd) { if(fd>=0)linux_call(57,fd,0,0,0,0); }
static void stage_reap_record(long child,long waited,int status,int kill_first) {
 if(stage_reap_fd<0)return;
 char line[96];
 int n=snprintf(line,sizeof(line),"%ld %ld %x %d\n",child,waited,(unsigned)status,kill_first);
 if(n>0 && n<(int)sizeof(line))linux_call(64,stage_reap_fd,(long)line,n,0,0);
 linux_call(57,stage_reap_fd,0,0,0,0);
 stage_reap_fd = -1;
}
int linux_display_wait_image(long child,int kill_first) {
 if(kill_first)linux_call(129,child,9,0,0,0);
 int status=0;long waited;
 do{waited=linux_call(260,child,(long)&status,0,0,0);}while(waited==-4);
 fprintf(stderr,"\nlinux-display bootstrap-stage image pid=%ld waited=%ld status=%x killed=%d\n",child,waited,status,kill_first);
 stage_reap_record(child,waited,status,kill_first);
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

/* The persistent DeviceHost's generation: a trusted DisplayHost image in the outer domain, in its own session. The device host's
 * ruleset descriptor is inherited by this exec only (close-on-exec cleared in the child), with its number and the verified image
 * in envp, so the generation's own stage images nest its guests exactly as an ordinary launch does. */
/* lab 3 v194: PASS_FD (the bind channel of a standby generation, or -1) and REAP_FD (the generation's stage-reap pipe, or -1;
 * SEC-2571 N2) are inherited by this exec too, close-on-exec cleared in the child only, as the ruleset descriptor is. */
long linux_display_clone_generation_fd(const char *mldr,char *const *args,char *const *envp,int pass_fd,int reap_fd) {
 long child=linux_call(220,17,0,0,0,0);
 if(child==0){
  child_default_sigpipe();
  if(guest_policy_fd>=0 && linux_call(25,guest_policy_fd,2,0,0,0)<0){linux_call(93,guest_policy_exit,0,0,0,0);__builtin_unreachable();}
  if(pass_fd>=0 && linux_call(25,pass_fd,2,0,0,0)<0){linux_call(93,guest_policy_exit,0,0,0,0);__builtin_unreachable();}
  if(reap_fd>=0 && linux_call(25,reap_fd,2,0,0,0)<0){linux_call(93,guest_policy_exit,0,0,0,0);__builtin_unreachable();}
  linux_call(157,0,0,0,0,0);
  linux_call(221,(long)mldr,(long)args,(long)envp,0,0);linux_call(93,127,0,0,0,0);__builtin_unreachable();
 }
 return child;
}

/* /proc/<pid>/stat field 22 (boot-relative clock ticks) of a child this process has not reaped yet, or 0. */
unsigned long long linux_display_start_ticks(long pid) {
 char path[48], data[1024];
 snprintf(path,sizeof(path),"/proc/%ld/stat",pid);
 long fd=linux_call(56,-100,(long)path,0x80000,0,0);
 if(fd<0)return 0;
 long n=linux_call(63,fd,(long)data,sizeof(data)-1,0,0);
 linux_call(57,fd,0,0,0,0);
 if(n<=0)return 0;
 data[n]=0;
 char *at=__builtin_strrchr(data,')');
 for(int field=2;at&&field<22;field++)at=__builtin_strchr(at+1,' ');
 return at?strtoull(at+1,NULL,10):0;
}

/* One whole message on the generation channel: its length, 0 at end of stream, or a negative Linux error. */
long linux_display_channel_recv(int fd,char *buf,unsigned long size) {
 long n;
 do{n=linux_call(207,fd,(long)buf,size,0x20,0);}while(n==-4); /* recvfrom, MSG_TRUNC: a longer message reports its length */
 return n;
}
long linux_display_channel_send(int fd,const char *buf,unsigned long size) {
 long n;
 do{n=linux_call(206,fd,(long)buf,size,0x4000,0);}while(n==-4); /* sendto, MSG_NOSIGNAL */
 return n;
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
 long child=clone_guest(args[1]);
 if(child==0){
  /* lab 2 C16: O_WRONLY|O_CREAT|O_APPEND (was O_TRUNC): a relaunched job (crash or demand) appends to its own per-launch
   * files, so the crashed instance's last lines survive (MEASURED fe2/fe4: the relaunch erased lsd's crash output). */
  long fd_out=linux_call(56,-100,(long)out_path,0x441,0600,0);  /* openat(AT_FDCWD,...) */
  long fd_err=linux_call(56,-100,(long)err_path,0x441,0600,0);
  if(fd_out>=0&&fd_out!=1)linux_call(24,fd_out,1,0,0,0);  /* dup3(old,new,0) */
  if(fd_err>=0&&fd_err!=2)linux_call(24,fd_err,2,0,0,0);
  { long df=linux_call(56,-100,(long)dump,0x241,0600,0);
    if(df>=0){ char line[8192]; int n;
      /* metal-16: caller and test data as NAME=<n bytes> (spawn_env_dump.h); everything else verbatim */
      for(char *const *e=envp;*e;e++){ n=fl_spawn_env_line(*e,line,(int)sizeof(line)); linux_call(64,df,(long)line,n,0,0); }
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
