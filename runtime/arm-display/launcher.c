/* Explicit experimental display-host launcher for an unchanged app input.
 * A normal child exec inherits the real registered bootstrap service. */
#include <stdio.h>
#include <dlfcn.h>
#include <time.h>
#include <stdlib.h>
#include <stdarg.h>
#include <string.h>
#include <signal.h>
#include <fcntl.h>
#include <ctype.h>
#include <pthread.h>
extern long linux_display_clone_image_redirect(const char *,char *const *,const char *,const char *);
extern int linux_display_guest_policy(int);
#include <sys/wait.h>
#include <sys/stat.h>
#include <unistd.h>
extern int linux_display_start(const char *);
extern int linux_display_argv(const char *,char *const *,const char *);
extern long linux_display_spawn_child(const char *,char *const *,const char *,int);
extern int linux_display_wait_child(long);
#ifdef ARM_UIS_INITIALIZATION
#include <mach/mach.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
extern void linux_display_finish(void);
extern int linux_display_adopt_registry(mach_port_t);
extern long linux_display_clone_image(const char *,char *const *);
extern long linux_display_clone_image_redirect(const char *,char *const *,const char *,const char *);
#include <pthread.h>
extern int linux_display_wait_image(long,int);
/* The sim libxpc initializer reads TASK_BOOTSTRAP_PORT once, during libSystem
 * initialization, and latches "services unavailable" when it is null; every
 * later lookup in that image then fails with 141 (MACH_SEND_INVALID_DEST)
 * without sending. launchd creates the bootstrap before a job starts, so do
 * the same: stage one allocates the registry receive right and installs it as
 * its bootstrap, then runs this unchanged provider as a second image, which
 * inherits the port before its own initializers and receives the receive right
 * back through a real MOVE_RECEIVE descriptor. Only the stage-two image, whose
 * kernel audit PID equals the clone result, is answered. */
enum { STAGE_REQUEST_ID=0x4c445331, STAGE_TIMEOUT_MS=30000 };
struct stage_request { mach_msg_header_t h; };
struct stage_reply { mach_msg_header_t h; mach_msg_body_t body; mach_msg_port_descriptor_t port; };
static int stage_refuse(const void *bytes,size_t length,const char *reason) {
 int fd=open("/frames/bootstrap-stage-refused.msg",O_WRONLY|O_CREAT|O_EXCL,0600);
 if(fd>=0){if(write(fd,bytes,length)!=(ssize_t)length){}close(fd);}
 fprintf(stderr,"linux-display bootstrap-stage refused reason=%s preserved=%zu\n",reason,length);
 return 1;
}
struct stage_reply2 { mach_msg_header_t h; mach_msg_body_t body; mach_msg_port_descriptor_t port; mach_msg_port_descriptor_t parent; };
static int bootstrap_stage_one(int argc,char **argv) {
 mach_port_t task=mach_task_self(),registry=MACH_PORT_NULL;
 /* lab 2 C55: a generation started by the device host inherits the device registry as its bootstrap port. Keep a send
  * right to it (the parent registry: names this generation does not serve are looked up there, as in a launchd subset
  * bootstrap) and hand it to stage two with the registry receive right. */
 mach_port_t parent=MACH_PORT_NULL; const char *dhe=getenv("LINUX_DISPLAY_DEVICE_HOST"),*dce=getenv("LINUX_DISPLAY_DEVICE_CHILD");
 int device_host=dhe&&!strcmp(dhe,"1");
 if(dce&&!strcmp(dce,"1")&&(task_get_special_port(task,TASK_BOOTSTRAP_PORT,&parent)||!MACH_PORT_VALID(parent)))parent=MACH_PORT_NULL;
 kern_return_t kr=mach_port_allocate(task,MACH_PORT_RIGHT_RECEIVE,&registry);
 if(!kr)kr=mach_port_insert_right(task,registry,registry,MACH_MSG_TYPE_MAKE_SEND);
 if(!kr)kr=task_set_special_port(task,TASK_BOOTSTRAP_PORT,registry);
 if(kr){fprintf(stderr,"linux-display bootstrap-stage port kr=%d\n",kr);return 10;}
 if(setenv("LINUX_DISPLAY_BOOTSTRAP_STAGE","2",1)||setenv("__mldr_sockpath",argv[3],1)||setenv("__mldr_vchroot",argv[4],1)||
    setenv("__mldr_host_profile","experimental-darwin23",1)||
    setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1))return 11;
 /* mldr opens a host path; this image's own argv[0] is relative to the exact
  * vchroot prefix it was started under (measured: "/bin/DisplayHost"). */
 char self[4096];
 const char *protected_image=getenv("LINUX_DISPLAY_PROTECTED_BOOTSTRAP");
 if(protected_image){
  if(protected_image[0]!='/'||snprintf(self,sizeof(self),"%s",protected_image)>=(int)sizeof(self))return 12;
 } else if(argv[0][0]!='/'||snprintf(self,sizeof(self),"%s%s",argv[4],argv[0])>=(int)sizeof(self))return 12;
 char **image=calloc((size_t)argc+2,sizeof(char *));if(!image)return 12;
 image[0]=argv[1];image[1]=self;for(int i=1;i<argc;i++)image[i+1]=argv[i];
 /* SEC-2571 N2: before the clone, so the stage image (and the app it starts) never inherits the stage-reap pipe */
 { extern int linux_display_stage_reap_take(void); int rc=linux_display_stage_reap_take(); if(rc){free(image);return rc;} }
 long child=linux_display_clone_image(argv[1],image);free(image);
 if(child<=0){fprintf(stderr,"linux-display bootstrap-stage clone failed %ld\n",child);return 13;}
 int policy=linux_display_guest_policy(0);
 if(policy){linux_display_wait_image(child,1);return policy;}
 int fd=open(device_host?"/device/host-stage-pid.txt":"/frames/provider-stage-pid.txt",O_WRONLY|O_CREAT|O_EXCL,0600);   /* lab 2 C55 */
 if(fd<0||dprintf(fd,"%ld\n",child)<=0||close(fd))return linux_display_wait_image(child,1),14;
 fprintf(stderr,"linux-display bootstrap-stage one registry=%u image=%s host-image=%s child=%ld\n",registry,argv[0],self,child);
 union {mach_msg_header_t h;unsigned char bytes[4096];} raw={0};
 kr=mach_msg(&raw.h,MACH_RCV_MSG|MACH_RCV_TIMEOUT|MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0)|
             MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AUDIT),0,sizeof(raw),registry,STAGE_TIMEOUT_MS,MACH_PORT_NULL);
 if(kr){fprintf(stderr,"linux-display bootstrap-stage receive kr=%d\n",kr);linux_display_wait_image(child,1);return 15;}
 size_t offset=((size_t)raw.h.msgh_size+3)&~(size_t)3;mach_msg_audit_trailer_t trailer;
 if(raw.h.msgh_size!=sizeof(struct stage_request)||offset+sizeof(trailer)>sizeof(raw)) {
  stage_refuse(raw.bytes,sizeof(raw),"size");linux_display_wait_image(child,1);return 16;
 }
 memcpy(&trailer,raw.bytes+offset,sizeof(trailer));
 if((uint32_t)raw.h.msgh_id!=STAGE_REQUEST_ID||(raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)||raw.h.msgh_voucher_port||
    MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE||!MACH_PORT_VALID(raw.h.msgh_remote_port)||
    trailer.msgh_trailer_type!=MACH_MSG_TRAILER_FORMAT_0||trailer.msgh_trailer_size<sizeof(trailer)||
    trailer.msgh_audit.val[5]!=(uint32_t)child) {
  stage_refuse(raw.bytes,offset+sizeof(trailer),"identity");linux_display_wait_image(child,1);return 17;
 }
 struct stage_reply2 reply={0};   /* lab 2 C55: a second descriptor (the parent registry) only for a device generation */
 mach_msg_size_t reply_size=MACH_PORT_VALID(parent)?sizeof(struct stage_reply2):sizeof(struct stage_reply);
 reply.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0)|MACH_MSGH_BITS_COMPLEX;
 reply.h.msgh_size=reply_size;reply.h.msgh_remote_port=raw.h.msgh_remote_port;
 reply.h.msgh_id=STAGE_REQUEST_ID+100;reply.body.msgh_descriptor_count=MACH_PORT_VALID(parent)?2:1;
 reply.port.name=registry;reply.port.disposition=MACH_MSG_TYPE_MOVE_RECEIVE;reply.port.type=MACH_MSG_PORT_DESCRIPTOR;
 if(MACH_PORT_VALID(parent)){reply.parent.name=parent;reply.parent.disposition=MACH_MSG_TYPE_MOVE_SEND;reply.parent.type=MACH_MSG_PORT_DESCRIPTOR;}
 kr=mach_msg(&reply.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,reply_size,0,MACH_PORT_NULL,STAGE_TIMEOUT_MS,MACH_PORT_NULL);
 fprintf(stderr,"linux-display bootstrap-stage receive-right-moved kr=%d audit-pid=%u parent-registry=%u\n",kr,trailer.msgh_audit.val[5],parent);
 if(kr){linux_display_wait_image(child,1);return 18;}
 return linux_display_wait_image(child,0);
}
static int bootstrap_stage_two(void) {
 mach_port_t task=mach_task_self(),inherited=MACH_PORT_NULL,reply=MACH_PORT_NULL;
 if(unsetenv("LINUX_DISPLAY_BOOTSTRAP_STAGE"))return errno;
 kern_return_t kr=task_get_special_port(task,TASK_BOOTSTRAP_PORT,&inherited);
 if(kr||!MACH_PORT_VALID(inherited))return EPROTO;
 kr=mach_port_allocate(task,MACH_PORT_RIGHT_RECEIVE,&reply);if(kr)return kr;
 /* One buffer: a combined send/receive mach_msg receives into the message it sent. */
 union {struct stage_request q;struct stage_reply r;struct stage_reply2 r2;unsigned char bytes[sizeof(struct stage_reply2)+sizeof(mach_msg_max_trailer_t)];} in={0};
 in.q.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE);
 in.q.h.msgh_size=sizeof(in.q);in.q.h.msgh_remote_port=inherited;in.q.h.msgh_local_port=reply;
 in.q.h.msgh_id=STAGE_REQUEST_ID;
 kr=mach_msg(&in.q.h,MACH_SEND_MSG|MACH_RCV_MSG|MACH_SEND_TIMEOUT|MACH_RCV_TIMEOUT,sizeof(in.q),sizeof(in),reply,
             STAGE_TIMEOUT_MS,MACH_PORT_NULL);
 if(kr){fprintf(stderr,"linux-display bootstrap-stage two kr=%d\n",kr);return kr;}
 mach_port_type_t received_type=0;mach_port_type(task,in.r.port.name,&received_type);
 fprintf(stderr,"linux-display bootstrap-stage two reply id=%d bits=%x size=%u descriptors=%u type=%u disposition=%u name=%u inherited=%u name-type=%x\n",
  in.r.h.msgh_id,in.r.h.msgh_bits,in.r.h.msgh_size,in.r.body.msgh_descriptor_count,in.r.port.type,in.r.port.disposition,
  in.r.port.name,inherited,received_type);
 int two=in.r.body.msgh_descriptor_count==2;   /* lab 2 C55: device generation (parent registry) */
 if(in.r.h.msgh_id!=STAGE_REQUEST_ID+100||!(in.r.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)||
    in.r.h.msgh_size!=(two?sizeof(struct stage_reply2):sizeof(struct stage_reply))||
    (in.r.body.msgh_descriptor_count!=1&&!two)||in.r.port.type!=MACH_MSG_PORT_DESCRIPTOR||
    in.r.port.disposition!=MACH_MSG_TYPE_PORT_RECEIVE||in.r.port.name!=inherited)return EPROTO;
 if(two){ extern void linux_display_set_parent_registry(mach_port_t);
   if(in.r2.parent.type!=MACH_MSG_PORT_DESCRIPTOR||in.r2.parent.disposition!=MACH_MSG_TYPE_PORT_SEND||!MACH_PORT_VALID(in.r2.parent.name))return EPROTO;
   linux_display_set_parent_registry(in.r2.parent.name); }
 mach_port_mod_refs(task,reply,MACH_PORT_RIGHT_RECEIVE,-1);
 fprintf(stderr,"linux-display bootstrap-stage two received registry=%u inherited-before-initializers=1\n",inherited);
 return linux_display_adopt_registry(inherited);
}
#endif
/* Owned second Darwin child: a service named by its plist. It inherits this
 * image's registered bootstrap (the provider registry) and publishes its
 * MachServices there. Lifetime is tied to the provider. */
extern long linux_display_clone_image(const char *,char *const *);
static long trustd_pid;
static void trustd_stop(void) {
 if(trustd_pid>0) {
  fprintf(stderr,"linux-display trustd-stop pid=%ld\n",trustd_pid);
  kill((pid_t)trustd_pid,SIGKILL);
  trustd_pid=0;
 }
}
extern int linux_display_reserve_service(const char *);
extern void linux_display_reserve_owner(const char *,long);
static int reserve_plist_impl(const char *plist,long owner) {
 FILE *f=fopen(plist,"r"); if(!f)return -1;
 static char buf[65536]; size_t n=fread(buf,1,sizeof(buf)-1,f); fclose(f);
 int count=0;
 /* Binary plists contain NUL bytes, so scan by length, never by strstr. */
 for(size_t off=0; off+10<=n; ) {
  size_t k=off; int found=0;
  for(;k+10<=n;k++) if(!memcmp(buf+k,"com.apple.",10)){found=1;break;}
  if(!found)break;
  size_t i=0; char name[128];
  while(k+i<n && i<sizeof(name)-1 &&
        (isalnum((unsigned char)buf[k+i])||buf[k+i]=='.'||buf[k+i]=='_'||buf[k+i]=='-')){name[i]=buf[k+i];i++;}
  name[i]=0;
  if(i>10){
   if(owner>0)linux_display_reserve_owner(name,owner);
   else linux_display_reserve_service(name);
   count++;
  }
  off=k+(i>0?i:1);
 }
 return count;
}
static int reserve_plist(const char *plist){return reserve_plist_impl(plist,0);}
#define JOB_NAMES_BYTES 8192   /* a job's record keeps as many (daemon_spec): a name it cuts off would be reserved and never get its owner */
/* "=a,b,c": reserve exactly these MachServices names. The byte scan above also picks up
 * LaunchEvents / activity names (e.g. com.apple.xpc.activity), which would then answer
 * lookups with a right nobody ever services, so a daemon spec can name its services.
 * Returns how many; -1 when one of them could not be reserved (no room, a list longer than the buffer). Its port comes later
 * (bootstrap_reserved_right). */
static int reserve_names(const char *list,long owner) {
 char nb[JOB_NAMES_BYTES]; int count=0,refused=0; char *save=NULL;
 if(snprintf(nb,sizeof(nb),"%s",list)>=(int)sizeof(nb))return -1;
 for(char *nm=strtok_r(nb,",",&save);nm;nm=strtok_r(NULL,",",&save)) {
  if(!*nm)continue;
  if(owner>0)linux_display_reserve_owner(nm,owner); else refused+=linux_display_reserve_service(nm)!=0;
  count++;
 }
 return refused?-1:count;
}
#define DAEMON_OPT_ARGS_MAX 256   /* lab 2 C153: launch-option bounds per open request */
#define DAEMON_OPT_ENV_MAX 128
#define DAEMON_OPT_BYTES 65536
#define MAX_DAEMONS 640   /* about 100 jobs of `up`, the extensions, and whatever services of iOS the app asks for (iOS 26.5 has some 400 that may start); an entry
                           * takes no memory before it is used */   /* lab 2 t149: was 96; a test run with route parity (testparity) asks for the ~92 demand jobs of `up` plus the
                                 * test jobs and stopped at the bound with a bare exit 13 (MEASURED FSNotes, home-t148B). */   /* lab 2 C59: the runtime view services (64 apps) as demand jobs */   /* lab 2 L2-LS-0002: was 8; the hosted LaunchServices stack adds lsd, pkd, containermanagerd(_system), installd; lab 2 C16: 24 (demand jobs) */
static long daemon_pids[MAX_DAEMONS];
static unsigned long long daemon_instance_seq;   /* review of #1137: the last instance number handed out */
static int daemon_count;
static const char *daemon_status_paths[MAX_DAEMONS];
static int daemons_stopping;   /* lab 2 L2-LS-0018 */
static int device_host, device_child;   /* lab 2 C55 (canon4.16 port): set by main(), read by the helpers below */
#define DAEMON_DEMAND_PLACEHOLDER 0x7f000000L   /* lab 2 C16: owner of a never-started demand job's names */
static void daemons_stop(void) {
 daemons_stopping=1;
 for(int i=0;i<daemon_count;i++) if(daemon_pids[i]>0&&daemon_pids[i]<DAEMON_DEMAND_PLACEHOLDER) {
  fprintf(stderr,"linux-display daemon-stop idx=%d pid=%ld\n",i,daemon_pids[i]);
  kill((pid_t)daemon_pids[i],SIGKILL); daemon_pids[i]=0;
 }
}
/* lab 2 L2-LS-0018: one hosted daemon spawn from its stored spec (first launch and relaunches share it). */
static const char *daemon_image, *daemon_prefix;
/* A text of a job's record, as long as it is: as arrays of 4 KB they took 27 KB a job in every phone's DisplayHost, about 120 jobs. The text it
 * had before stays: another thread may still read it (only an extension that starts again has one, some 100 bytes each time).
 * 0, or -1: too long, or no memory; the field keeps what it had. */
#define DAEMON_TEXT_BYTES (JOB_NAMES_BYTES+1)
static int daemon_text(const char **field,const char *fmt,...) {
 char b[DAEMON_TEXT_BYTES]; va_list a; va_start(a,fmt); int n=vsnprintf(b,sizeof(b),fmt,a); va_end(a);
 char *s=n>=0&&n<(int)sizeof(b)?strdup(b):NULL; if(!s)return -1;
 __atomic_store_n(field,s,__ATOMIC_RELEASE); return 0;
}
struct daemon_spec { const char *prog,*ppath; char *dargv[12]; char tag[128]; const char *plist,*d_out,*d_err;   /* daemon_text */
                     int relaunch, relaunches, state;   /* state: 0 running/idle, 1 demand (exited cleanly), 2 launching */
                     int on_demand, late_crashes; int crashes, loops; long started; unsigned long long started_ms;   /* lab 2 C74: consecutive crashes, crash loops, spawn time (monotonic s; lab 3 v196: and ms) */
                     int ext; char xpcname[256]; char extenv[2048]; long prev_pid;
                     int ext_slot; long ext_host; unsigned long long ext_instance;   /* an extension with a process per host: 1 the first, 2.. the others; the host it runs for, and which of that host's instances it is (0: it names none) */
                     /* lab 2 C153: a top-level UIKitApplication job's launch options (FrontBoard open request __Arguments /
                      * __Environment, as XCUIApplication.launchArguments/launchEnvironment reach SpringBoard): NUL-separated
                      * arguments and K=V\n lines, owned here (daemon_opt_lock), applied by its next spawn */
                     char *optargs; size_t optargs_len; int optargc; char *optenv;
                     int terminating;      /* lab 2 C154: a RunningBoard terminate request killed it (not a crash) */
                     /* review of #1137: a number for each spawn of this job and whether that process is still running. A pid alone
                      * names nobody: the slot keeps a reaped pid until the next spawn, and the kernel may give it to another process. */
                     unsigned long long instance; int live;
                     int idle_exit_s;      /* job_idle.h: a Metal daemon stopped after this long idle (0: never) */
                     int top_app;
                     /* a service of iOS that joined because an app asked for one of its names (linux_display_service_take_in): its label, the environment of
                      * its launch list (K=V|...), the names that start nothing; 'x': an XPC service of a framework; whether it may end when idle;
                      * whether it starts for an app alone (service_table.py FOR_AN_APP_ALONE); whether the app declares that it uses it; whether it may ask the internet (ONLINE);
                      * whether it does without those that start for an app alone (DOES_WITHOUT); whether the app itself
                      * asked for it, and whether it was said that it does not stay up (service_given_up) */
                     const char *label,*jobenv,*quiet; int service, may_end, for_app, declared, online, without, by_app, given_up;
                     int unserved;   /* ends in a row that left the message it was started for (daemon_left_it) */
                     unsigned long long let_in_ms;   /* when a service was last let start (service_has_room) */
                     int keyboard; };   /* a keyboard extension job (com.apple.keyboard-service): its touches never take key focus */   /* p-crashes: a top-level application job (daemon_tag_is_top_app at its spawn), for apps_first_kill */   /* lab 2 C95: an extension job (RunningBoard launch), its service name, its launch environment (K=V\n...) */
static struct daemon_spec daemon_specs[MAX_DAEMONS];
extern int linux_display_job_watch_owner(long);
extern int linux_display_job_reclaim(long,int,int);
extern int linux_display_job_demand_arm(long);
extern int linux_display_job_fail(long,int);   /* lab 2 C74 */
extern int linux_display_job_drain_orphans(long);   /* lab 2 C74 */
extern int linux_display_job_waiting(long);
static long daemon_mono_s(void){ struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts); return (long)ts.tv_sec; }
static unsigned long long daemon_mono_ms(void){ struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts); return (unsigned long long)ts.tv_sec*1000ULL+(unsigned long long)ts.tv_nsec/1000000ULL; }
extern void (*linux_display_job_demand_hook)(long);
static void *daemon_reaper(void *arg);
static void daemon_idle_start(void);   /* job_idle.h */
static void daemon_demand(long old_owner);   /* lab 2 C50: companions */
/* lab 2 C16: the daemons' environment snapshot and an explicit envp builder (see daemon_spawn). */
extern long linux_display_clone_image_redirect_envp(const char *,char *const *,const char *,const char *,char *const *);
static pthread_mutex_t daemon_env_lock=PTHREAD_MUTEX_INITIALIZER;
static char **daemon_env_snapshot; static int daemon_env_n;
/* metal-16 (AUDIT-spawn-env-dumps fix 1): set once spawn_daemons has parsed its list; from then on no job takes the snapshot
 * from the live environment, which app_child_environment() fills with the app child's (secrets included) */
static int daemon_env_sealed;
static void daemon_env_capture_locked(void) {
 extern char **environ;
 if(daemon_env_snapshot)return;
 int n=0; while(environ[n])n++;
 char **v=calloc((size_t)n+1,sizeof(char *)); if(!v)return;
 for(int i=0;i<n;i++){ v[i]=strdup(environ[i]); if(!v[i]){ n=i; break; } }
 daemon_env_snapshot=v; daemon_env_n=n;
}
static void daemon_env_capture(void){ pthread_mutex_lock(&daemon_env_lock); daemon_env_capture_locked(); pthread_mutex_unlock(&daemon_env_lock); }
#include "secondary_open_auth.h"   /* fl_job_is_view_service_kind (review of #1137) */
#include "spawn_env.h"   /* struct denv, denv_init/get/set/unset/release, denv_add_uitarget_indium (lab 2 t70) */
#include "job_idle.h"   /* jidle_*: the Metal daemons' idle exit (daemon_idle_main) */
#include "secret_env_file.h"   /* fl_secret_env_load (up --secret-env values for the app child's environment) */
#include "secret_args_file.h"   /* metal-16: fl_secret_args_load (up --secret-arg values for the app child's mldr) */
#include "../arm-genuine-ca/dh_image.h"   /* fix-1215: dh_islands_ready before DisplayHost maps its hooks into the cache */
/* lab 2 t65 (security review 4.35 F11): a per-DisplayHost random token, given only to view-service jobs (vs_ tags, not a UI
 * test's top-level app) as FROSTLINE_GLASS_VS_TOKEN. A service's glass hint file must start with "W <token>" or DisplayHost
 * (glass_ca.c fg_vs_files) ignores it, so an app cannot plant service hint files in the shared tmp. */
static pthread_once_t cv_gvt_once=PTHREAD_ONCE_INIT; static char cv_gvt[33];
static void cv_gvt_init(void){ unsigned char b[16]; arc4random_buf(b,sizeof(b)); for(int i=0;i<16;i++) snprintf(cv_gvt+2*i,3,"%02x",b[i]); }
const char *cv_glass_vs_token(void){ pthread_once(&cv_gvt_once,cv_gvt_init); return cv_gvt; }
static pthread_mutex_t daemon_opt_lock=PTHREAD_MUTEX_INITIALIZER;   /* lab 2 C153 */
/* lab 2 C153: whether hosted job <tag> is a top-level application (LINUX_DISPLAY_JOB_LABELS <tag>=UIKitApplication:<id>,
 * not a view service vs_*) and the UI-test application route is on (LINUX_DISPLAY_UITEST_APP_UI=1) */
static int daemon_tag_is_top_app(const char *tag) {
 const char *enable=getenv("LINUX_DISPLAY_UITEST_APP_UI"); size_t tl=tag?strlen(tag):0;
 if(!enable||strcmp(enable,"1")||!tl||!strncmp(tag,"vs_",3))return 0;
 for(const char *q=getenv("LINUX_DISPLAY_JOB_LABELS");q&&*q;){
  const char *end=strchr(q,',');size_t n=end?(size_t)(end-q):strlen(q);const char *eq=memchr(q,'=',n);
  if(eq&&(size_t)(eq-q)==tl&&!strncmp(q,tag,tl)&&n-tl-1>17&&!strncmp(eq+1,"UIKitApplication:",17))return 1;
  q=end?end+1:NULL;
 }
 return 0;
}
/* lab 2 C153: the request environment keys a launch may not set: Frostline's own job control and the loader (the job's
 * DYLD_INSERT_LIBRARIES/DYLD_ROOT_PATH are the runtime's), and launchd's XPC_SERVICE_NAME */
static int daemon_opt_env_refused(const char *k,size_t n) {
 static const char *pre[]={"DYLD_","LINUX_","FROSTLINE_","__XPC_","XPC_SERVICE_NAME"};
 for(unsigned i=0;i<sizeof(pre)/sizeof(pre[0]);i++){ size_t pl=strlen(pre[i]); if(n>=pl&&!strncmp(k,pre[i],pl))return 1; }
 return 0;
}
static int tag_listed(const char *list,const char *s);
/* After how many seconds without anything to do this start of a job may end (job_idle_end.h), 0: never. LINUX_DISPLAY_JOB_IDLE_END=<seconds>,
 * LINUX_DISPLAY_JOB_IDLE_END_TAGS the jobs (run.py: those whose own launch list lets launchd end them). Each start doubles the time, up to
 * 64 times: two services that ask each other, or an app that asks now and then, start one again a few times and not for ever. */
static int daemon_idle_end_s(const char *seconds,const char *tags,const char *tag,int starts) {
 int s=seconds?atoi(seconds):0; if(s<=0||s>86400||!tag_listed(tags,tag))return 0;
 return s<<(starts<=1?0:starts>7?6:starts-1);
}
#include <sys/socket.h>
#include <sys/un.h>
#define SERVICE_DECLARED_IDLE_S 300   /* linux_display_service_declared */
/* Where a service of the table that has no business on the internet asks for a server's name (service_table.py ONLINE): iOS's own client takes the
 * path of the name service from DNSSD_UDS_PATH, where linux-uikit-mark/names_of_nobody.h lets it. Whoever comes is let in and shown out, so the answer is
 * "no name service" at once; at a path where nobody listens the client tries again for three seconds each time. */
#define NAMES_OF_NOBODY "/private/tmp/com.apple.dnssd.none"
static void *names_of_nobody_main(void *arg) { int fd=(int)(long)arg; for(;;){ int c=accept(fd,NULL,NULL); if(c>=0)close(c); else if(errno!=EINTR)usleep(200000); } return NULL; }
static const char *names_of_nobody(void) {
 static pthread_mutex_t once=PTHREAD_MUTEX_INITIALIZER; static int made;
 pthread_mutex_lock(&once);
 if(!made){ made=1; struct sockaddr_un a; memset(&a,0,sizeof(a)); a.sun_family=AF_UNIX; snprintf(a.sun_path,sizeof(a.sun_path),"%s",NAMES_OF_NOBODY); unlink(a.sun_path);
  int fd=socket(AF_UNIX,SOCK_STREAM,0),ok=fd>=0&&!fcntl(fd,F_SETFD,FD_CLOEXEC)&&!bind(fd,(struct sockaddr *)&a,sizeof(a))&&!listen(fd,64); pthread_t th;
  if(ok&&!pthread_create(&th,NULL,names_of_nobody_main,(void *)(long)fd))pthread_detach(th); else ok=0;
  fprintf(stderr,"linux-display names-of-nobody path=%s ok=%d errno=%d\n",a.sun_path,ok,ok?0:errno); }
 pthread_mutex_unlock(&once);
 return NAMES_OF_NOBODY;
}
static long daemon_spawn(int idx) {
    struct daemon_spec *sp=&daemon_specs[idx];
    const char *tag=sp->tag, *plist=sp->plist, *d_out=sp->d_out, *d_err=sp->d_err;
    long pid;
    /* lab 2 C16: every hosted daemon starts from the provider environment as it was when the daemons were set up (the
     * snapshot), with its per-daemon changes applied to an explicit envp. Before, the daemon got the live environment: a
     * daemon started after the app (a relaunch, and now every demand start) inherited the app child's DYLD_INSERT_LIBRARIES
     * (UI observer, TLS/map guards) and XPC_SERVICE_NAME=<app bundle id> (MEASURED fe2: the relaunched lsd loaded
     * LinuxUIObserver). The process environment is never modified here, so the main thread's child preparation cannot race. */
    pthread_mutex_lock(&daemon_env_lock);
    if(!daemon_env_snapshot&&!daemon_env_sealed)daemon_env_capture_locked();   /* the first job of spawn_daemons' own list */
    if(!daemon_env_snapshot){pthread_mutex_unlock(&daemon_env_lock);
     fprintf(stderr,"linux-display job-env-refused tag=%s reason=no-snapshot (never the live environment)\n",tag);return -15;}
    struct denv e;
    /* lab 2 C153: + launch environment; C180: + Indium. lab 2 t70: every failure below leaves through env_fail (denv_release). */
    if(denv_init(&e,daemon_env_snapshot,daemon_env_n,48+DAEMON_OPT_ENV_MAX)){pthread_mutex_unlock(&daemon_env_lock);return -15;}
    {
      /* lab 4 L4-0005 (canon P164): cfprefsd is the preferences daemon itself; it never runs CF's in-process direct mode. */
      if(!strcmp(tag,"cfprefsd"))denv_unset(&e,"__CFPREFERENCES_AVOID_DAEMON");
      /* w3-fixes r6: an application job (a UI test's app under test) uses the genuine cfprefsd, as the app child of `up` does
       * (LINUX_CHILD_CFPREFS_DAEMON, below). MEASURED on a lab (4.37.13, `frostline test`): cfprefsd ran, but the app under test
       * had __CFPREFERENCES_AVOID_DAEMON=1, so its UserDefaults lived in the process (direct mode) until a sync and a SIGKILL ~4 s
       * after a write lost them (the restore probe's flake); on iOS cfprefsd owns the write and survives the app. */
      if(daemon_tag_is_top_app(tag)){ const char *cp=denv_get(&e,"LINUX_CHILD_CFPREFS_DAEMON");
        if(cp&&!strcmp(cp,"1"))denv_unset(&e,"__CFPREFERENCES_AVOID_DAEMON"); }
      /* lab 2 C16: launchd's XPC_SERVICE_NAME = the job's Label (LINUX_DISPLAY_JOB_LABELS=<tag>=<label>,...); a daemon with no
       * label gets none (never the provider's or the app's). */
      denv_unset(&e,"XPC_SERVICE_NAME");
      { const char *jl=denv_get(&e,"LINUX_DISPLAY_JOB_LABELS"); size_t tl=strlen(tag); char lab[256]={0};
        for(const char *q=jl;q&&*q;){ const char *qe=strchr(q,','); size_t n=qe?(size_t)(qe-q):strlen(q); const char *eq=memchr(q,'=',n);
          if(eq&&(size_t)(eq-q)==tl&&!strncmp(q,tag,tl)&&n-tl-1<sizeof(lab)){ memcpy(lab,eq+1,n-tl-1); lab[n-tl-1]=0; }
          q=qe?qe+1:NULL; }
        if(sp->service)snprintf(lab,sizeof(lab),"%s",sp->label);
        if(lab[0]&&denv_set(&e,"XPC_SERVICE_NAME",lab)){goto env_fail;} }
      /* launchd_sim gives every service the folder that the programs of a phone share under this name too, and 14 of iOS 26.5 read it (MEASURED:
       * mediaremoted made a string of it and ended, for it was not there). Only for these jobs: nobody else sees a difference. */
      if(sp->service){ const char *shared=denv_get(&e,"SIMULATOR_SHARED_RESOURCES_DIRECTORY");
        if(shared&&!denv_get(&e,"IPHONE_SHARED_RESOURCES_DIRECTORY")&&denv_set(&e,"IPHONE_SHARED_RESOURCES_DIRECTORY",shared)){goto env_fail;}
        if(!sp->online&&denv_set(&e,"DNSSD_UDS_PATH",names_of_nobody())){goto env_fail;}
      }
      /* Swift's pauses in a service (linux-uikit-mark/service_pauses.h): in one that an app's question brought, and on iOS 27 in every job (run.py
       * job_pauses). A UI test's app has a library of its own for them. */
      { const char *every=denv_get(&e,"LINUX_DISPLAY_JOB_PAUSES"); int all=every&&!strcmp(every,"1")&&!daemon_tag_is_top_app(tag);
        denv_unset(&e,"LINUX_DISPLAY_JOB_PAUSES");
        if((sp->service||all)&&denv_set(&e,"FROSTLINE_SERVICE_PAUSES","1")){goto env_fail;} }
      /* the environment of its own launch list, without what would load or steer anything of ours */
      for(const char *q=sp->service?sp->jobenv:NULL;q&&*q;){ const char *qe=strchr(q,'|'); size_t n=qe?(size_t)(qe-q):strlen(q); char kv[1024];
        if(n&&n<sizeof(kv)){ memcpy(kv,q,n); kv[n]=0; char *eq=strchr(kv,'='); if(eq&&eq!=kv){ *eq=0; if(!daemon_opt_env_refused(kv,strlen(kv))&&denv_set(&e,kv,eq+1)){goto env_fail;} } }
        q=qe?qe+1:NULL; }
      /* lab 2 C153: the open request's environment (XCUIApplication.launchEnvironment) for a top-level application job, applied
       * before the runtime's own per-job settings below (those win); refused keys are counted, values are never logged */
      int opt_env_n=0,opt_env_refused=0;
      if(sp->optenv&&daemon_tag_is_top_app(tag)){ pthread_mutex_lock(&daemon_opt_lock);
        for(char *q=sp->optenv;q&&*q&&opt_env_n<DAEMON_OPT_ENV_MAX;){ char *nl=strchr(q,'\n'); size_t n=nl?(size_t)(nl-q):strlen(q); char *eq=memchr(q,'=',n);
          if(eq&&eq!=q&&(size_t)(eq-q)<256&&n<DAEMON_OPT_BYTES){ char k[256],*v=malloc(n-(size_t)(eq-q)); memcpy(k,q,(size_t)(eq-q)); k[eq-q]=0;
            if(v){ memcpy(v,eq+1,n-(size_t)(eq-q)-1); v[n-(size_t)(eq-q)-1]=0;
              if(daemon_opt_env_refused(k,strlen(k)))opt_env_refused++; else if(!denv_set(&e,k,v))opt_env_n++; free(v); } }
          q=nl?nl+1:NULL; }
        pthread_mutex_unlock(&daemon_opt_lock); }
      /* canon4.3 (lab 3 verdict16 0132): the receipt-bound KCSharing engine-init adapter is securityd-only; it is
       * never inherited by trustd, DisplayHost itself or the app. */
      const char *insert=denv_get(&e,"LINUX_DISPLAY_SECURITYD_INSERT");
      int add_insert=insert && !strcmp(tag,"securityd");
      if(add_insert && strcmp(insert,"/usr/lib/libFrostlineSecuritydInitGuard.dylib")){goto env_fail;}
      /* lab 2 L2-SS-0005 (diagnostic, opt-in): the daemon crash-reason dylib, every provider-spawned daemon. */
      const char *diag=denv_get(&e,"LINUX_DISPLAY_DAEMON_DIAG");
      if(diag && strcmp(diag,"/bin/LinuxDaemonDiag.dylib")){goto env_fail;}
      /* lab 2 L2-SS-0010: the extension registry in every provider-spawned daemon too (the genuine sharingd runs ExtensionKit
       * discovery itself: -[SHQuickNoteActivity init] -> _EXQueryController, which aborts without extensionkitservice). */
      const char *extreg=denv_get(&e,"LINUX_DISPLAY_DAEMON_EXT_REGISTRY");
      if(extreg && strcmp(extreg,"/bin/LinuxExtRegistry.dylib")){goto env_fail;}
      /* lab 2 C17: a hosted framework XPC service (LINUX_DISPLAY_XPCSERVICE_TAGS=<tag>=<service name>,...) gets the XPC-service
       * role library (lab 4 L4-0025/0033 port) and FROSTLINE_XPC_SERVICE=<service name>, that daemon only. */
      const char *xsrole=NULL; char xsname[256]={0};
      { const char *xt=denv_get(&e,"LINUX_DISPLAY_XPCSERVICE_TAGS"); size_t tl=strlen(tag);
        for(const char *q=xt;q&&*q;){ const char *qe=strchr(q,','); size_t n=qe?(size_t)(qe-q):strlen(q); const char *eq=memchr(q,'=',n);
          if(eq&&(size_t)(eq-q)==tl&&!strncmp(q,tag,tl)&&n-tl-1<sizeof(xsname)){ memcpy(xsname,eq+1,n-tl-1); xsname[n-tl-1]=0; }
          q=qe?qe+1:NULL; }
        if(!xsname[0]&&sp->ext&&sp->xpcname[0])snprintf(xsname,sizeof(xsname),"%s",sp->xpcname);   /* lab 2 C95 */
        if(xsname[0]&&sp->ext){ xsrole="/bin/FrostlineXPCServiceRole.dylib"; denv_set(&e,"XPC_SERVICE_NAME",xsname);
          if(denv_set(&e,"FROSTLINE_XPC_SERVICE",xsname)){goto env_fail;} }
        else if(sp->service=='x'){ xsrole="/bin/FrostlineXPCServiceRole.dylib"; if(denv_set(&e,"FROSTLINE_XPC_SERVICE",sp->label)){goto env_fail;} }
        else if(xsname[0]){ xsrole=denv_get(&e,"LINUX_DISPLAY_XPCSERVICE_INSERT");
          if(!xsrole||strcmp(xsrole,"/bin/FrostlineXPCServiceRole.dylib")||denv_set(&e,"FROSTLINE_XPC_SERVICE",xsname)){goto env_fail;} }
        /* lab 2 C113: the role library's file-system compat (xpc_service_role.m); LINUX_DISPLAY_XPC_FS_COMPAT=0 = off */
        if(xsrole){ const char *fc=denv_get(&e,"LINUX_DISPLAY_XPC_FS_COMPAT"); if(fc&&denv_set(&e,"FROSTLINE_XPC_FS_COMPAT",fc)){goto env_fail;} } }
      /* lab 2 C31: lab 3's receipt-provisioned TLV-getter guard (canon P61, libFrostlineTLS19.dylib) in every provider-spawned
       * daemon when the launch has it for the app child (LINUX_DISPLAY_DAEMON_TLS_GUARD, set by run.py). Without
       * it every TLV access in a daemon is a TPIDRRO_EL0 fault and an emulation (MEASURED lab 2 turn 8: ~1,000/s per busy daemon).
       * The guard checks the pinned libdyld itself and leaves a daemon whose image differs on the emulation. */
      const char *tlsg=denv_get(&e,"LINUX_DISPLAY_DAEMON_TLS_GUARD");
      if(tlsg && strcmp(tlsg,"/usr/lib/libFrostlineTLS19.dylib")){goto env_fail;}
      /* lab 2 C56: the UIKit marker (display.c uis_process_maps_uikit) in every provider-spawned job */
      const char *ukm=denv_get(&e,"LINUX_DISPLAY_DAEMON_UIKIT_MARK");
      if(ukm && strcmp(ukm,"/bin/LinuxUIKitMark.dylib")){goto env_fail;}
      /* lab 2 C68: the WebKit bridge (canon L4-0003) in a view-service job when the launch has it for the app child: an
       * app-based view service such as SafariViewService is the WKWebView's UI process, so its WebKit helpers launch through the
       * bridge's BrowserEngineKit factories as the app's do (LINUX_DISPLAY_VIEW_SERVICE_WEBKIT_BRIDGE, run.py). */
      /* lab 3 v74 L3-0383: and in a top-level UIKitApplication job (a UI test's app under test, launchd label
       * UIKitApplication:<bundle id> = its XPC_SERVICE_NAME above) when the launch has it for that job
       * (LINUX_DISPLAY_UITARGET_WEBKIT_BRIDGE, run.py): that app is its WKWebView's UI process, as the app child is. */
      const char *wkjob=denv_get(&e,"XPC_SERVICE_NAME");
      const char *vwk=sp->ext?NULL:!strncmp(tag,"vs_",3)?denv_get(&e,"LINUX_DISPLAY_VIEW_SERVICE_WEBKIT_BRIDGE"):   /* lab 2 C95: not in an extension job (its XPC-service role is FrostlineXPCServiceRole's) */
                      wkjob&&!strncmp(wkjob,"UIKitApplication:",17)?denv_get(&e,"LINUX_DISPLAY_UITARGET_WEBKIT_BRIDGE"):NULL;
      if(vwk && strcmp(vwk,"/bin/FrostlineWebKitBridge.dylib")){goto env_fail;}
      /* lab 2 t125: the status bar in the UI test's app under test. Frostline's status bar is LinuxUIObserver's window in the app
       * child (status_bar.m); the uitarget job (a top-level UIKitApplication job) gets no observer, so XCTest screenshots had no status
       * bar while `frostline screenshot` had one (t123, Ice Cubes). The status-bar module alone (FrostlineStatusBar.dylib, run.py
       * LINUX_DISPLAY_UITARGET_STATUS_BAR) goes into that job: no second ui-tree observer. */
      const char *usb=(!sp->ext&&strncmp(tag,"vs_",3)&&wkjob&&!strncmp(wkjob,"UIKitApplication:",17))?denv_get(&e,"LINUX_DISPLAY_UITARGET_STATUS_BAR"):NULL;
      if(usb&&!*usb)usb=NULL;
      if(usb&&strcmp(usb,"/bin/FrostlineStatusBar.dylib")){goto env_fail;}
      /* and with it what the observer does for an app that declares the calendar or Health (early_calendar.h, early_services.h) */
      if(usb&&(denv_set(&e,"LINUX_UI_OBSERVER_STATUS_BAR","1")||denv_set(&e,"LINUX_UI_OBSERVER_EARLY_SERVICES","1"))){goto env_fail;}
      /* lab 2 t151: app group containers (app_groups.m, $HOME/Library/Group Containers/<id>) in the same job, which runs no observer
       * (FrostlineAppGroups.dylib, run.py LINUX_DISPLAY_UITARGET_APP_GROUPS): without it Wikipedia and NetNewsWire died at launch
       * under XCUITest (nil group container URL) */
      const char *uag=(!sp->ext&&strncmp(tag,"vs_",3)&&wkjob&&!strncmp(wkjob,"UIKitApplication:",17))?denv_get(&e,"LINUX_DISPLAY_UITARGET_APP_GROUPS"):NULL;
      if(uag&&!*uag)uag=NULL;
      if(uag&&strcmp(uag,"/bin/FrostlineAppGroups.dylib")){goto env_fail;}
      /* w3-fixes (DESIGN-w3-share-sheet.md): the share sheet in the UI test's app under test. The app child gets share_sheet.o and
       * extension_registry.o inside LinuxUIObserver; this job runs no observer, so the same two objects come alone
       * (FrostlineShareSheet.dylib, run.py LINUX_DISPLAY_UITARGET_SHARE_SHEET) with the same two switches the observer reads. Without
       * it ShareSheet's in-process presenter reached a selector only its remote presenter has and the app died (MEASURED w3f-ss1).
       * Only a top-level UIKitApplication job: not a view service, not an extension. FROSTLINE_UITARGET_SHARE_SHEET=0 = off. */
      const char *uss=(!sp->ext&&strncmp(tag,"vs_",3)&&wkjob&&!strncmp(wkjob,"UIKitApplication:",17))?denv_get(&e,"LINUX_DISPLAY_UITARGET_SHARE_SHEET"):NULL;
      if(uss&&!*uss)uss=NULL;
      if(uss&&strcmp(uss,"/bin/FrostlineShareSheet.dylib")){goto env_fail;}
      if(uss&&(denv_set(&e,"LINUX_UI_OBSERVER_SHARE_SHEET","1")||denv_set(&e,"LINUX_UI_OBSERVER_EXTENSION_REGISTRY","1"))){goto env_fail;}
      /* lab 2 C180: the Indium Metal layer (lab 3 0249) in a top-level UIKitApplication job (a UI test's app under test) when the
       * launch has it for that job (LINUX_DISPLAY_UITARGET_INDIUM_METAL, run.py --uitarget-indium-metal; launch.py applies the layer
       * rule to the target's own images). The app child's FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES reaches the XCTest runner only,
       * so the target drew with no MTLDevice while the same app launched normally had one (MEASURED lab 2 t69: Wikipedia, 0 Indium
       * lines under XCUITest vs 7 in a normal launch). The layer goes first, as in the app child, and the job takes the app child's
       * FROSTLINE_INDIUM_* settings (Vulkan dir, shader caches) from their FROSTLINE_CHILD_ENV_ form. Not in view services or
       * extension jobs. FROSTLINE_UITEST_INDIUM=0 (launch.py) = off. */
      const char *uind=(!sp->ext&&strncmp(tag,"vs_",3)&&wkjob&&!strncmp(wkjob,"UIKitApplication:",17))?denv_get(&e,"LINUX_DISPLAY_UITARGET_INDIUM_METAL"):NULL;
      if(uind&&!*uind)uind=NULL;
      /* A hosted daemon named in LINUX_DISPLAY_DAEMON_INDIUM_METAL (run.py --daemon-indium-metal; launch.py's Metal rule names
       * the runtime daemons that draw with Metal) takes the same layer, for the runtime's own frameworks (spawn_env.h). Not an
       * extension or a view service. */
      int dind=!uind&&denv_daemon_indium(&e,tag,sp->ext);
      sp->idle_exit_s=dind?JIDLE_S:0;   /* job_idle.h */
      if(dind)uind=DENV_INDIUM_LAYER;
      { int ni=0; if(denv_add_indium(&e,uind,dind,&ni))goto env_fail;   /* a refused value or a full vector: no spawn */
        if(dind&&denv_daemon_gpu_family(&e,tag))goto env_fail;
        if(uind)fprintf(stderr,"linux-display %s-indium tag=%s env=%d\n",dind?"daemon":"uitarget",tag,ni); }
      /* lab 4 L4-0139: the AX negative connect cache in every provider-spawned job (MEASURED turn 40: with the app and its
       * WebKit helpers covered, iMessageAppsViewService still made 10-99 AXBackBoardServer lookups per iSH launch). It does
       * nothing in a job that never loads AccessibilityUtilities. */
      const char *axc=denv_get(&e,"LINUX_DISPLAY_DAEMON_AX_LOOKUP_CACHE");
      if(axc && strcmp(axc,"/bin/LinuxAXLookupCache.dylib")){goto env_fail;}
      /* lab 2 C96 (W4-16): the hosted tree channel (text_input.m, per pid) in every view-service job */
      const char *uirole=denv_get(&e,"XPC_SERVICE_NAME"),*uiopt=denv_get(&e,"LINUX_DISPLAY_UITEST_APP_UI");
      int top_ui=uiopt&&!strcmp(uiopt,"1")&&uirole&&!strncmp(uirole,"UIKitApplication:",17);
      /* lab 2 t152 point 3: this job (the UI test's app under test) is the only process the scene-client shim may act
       * in; it carries the marker and nothing else does. FROSTLINE_SCENE_CLIENT=0 (device env, from the caller's child
       * env form) keeps the switch off. */
      if(top_ui&&!strcmp(tag,"uitarget")){ const char *off=denv_get(&e,"FROSTLINE_SCENE_CLIENT");
        if((!off||strcmp(off,"0"))&&denv_set(&e,"FROSTLINE_SCENE_CLIENT_UITARGET","1")){goto env_fail;} }
      const char *vtree=(!strncmp(tag,"vs_",3)||top_ui)?denv_get(&e,"LINUX_DISPLAY_VIEW_SERVICE_TREE"):NULL;
      if(vtree && strcmp(vtree,"/bin/FrostlineHostedTree.dylib")){goto env_fail;}
      /* An app without a scene manifest ends its launch when its first scene comes (-[_UISceneLifecycleMultiplexer
       * lifecycleWantsUnnecessaryDelayForSceneDelivery]). SpringBoard's launch gives a view service of that kind one; here only the app that
       * asks could, and it waits for the service's listener, which starts at the end of the launch: Health's permission sheet never came.
       * UIKit's own flag for view services ends the launch at once. The ones with a scene manifest never waited. */
      if(!strncmp(tag,"vs_",3)&&denv_set(&e,"FEATUREFLAGS_ENABLED","UIKit/app_viewservices_independence")){goto env_fail;}
      /* lab 2 t122: and a UI test's app under test (top_ui), unless LINUX_DISPLAY_UITEST_GLASS=0 (run.py FROSTLINE_UITEST_GLASS=0). That app
       * is the app: its glass hints are what the app child's observer writes in a normal launch. Without them DisplayHost drew no glass
       * for it: no keyboard backdrop or key caps, no glass buttons (MEASURED lab 4 t93 preview 41d68afd + lab 2 t121a, Ice Cubes: the
       * target pid never installed the hinter, its keyboard was see-through). */
      { const char *ug=denv_get(&e,"LINUX_DISPLAY_UITEST_GLASS"); int tg=top_ui&&!(ug&&!strcmp(ug,"0"));
        if(((!strncmp(tag,"vs_",3)&&!top_ui)||tg)&&denv_set(&e,"FROSTLINE_GLASS_VS_TOKEN",cv_glass_vs_token())){goto env_fail;}   /* lab 2 t65 */
        /* lab 2 t128: the token alone does not say "app under test": view services launched as UIKitApplication jobs (SafariViewService's
         * Save Password sheet) hold it too, and with t122's hinter change they started running the hinter, which left that sheet
         * undrawn while it still took the next tap (Streamyfin 8/29 vs 8/8). glass_hint.m runs in a UIKitApplication job only with this. */
        if(tg&&denv_set(&e,"FROSTLINE_GLASS_UITEST_TARGET","1")){goto env_fail;} }
      /* lab 2 C105: launchd's UserName. A job listed in LINUX_DISPLAY_JOB_USERS=<tag>=<uid>,... (run.py: plist UserName other
       * than root) sees that uid/gid from getuid/geteuid/getgid/getegid (FrostlineJobIdentity.dylib, FROSTLINE_JOB_UID). */
      const char *jid=NULL; { const char *ju=denv_get(&e,"LINUX_DISPLAY_JOB_USERS"); size_t tl=strlen(tag); char uidv[64]={0};   /* <uid>, or <uid>:<account name> (job_identity.c) */
        for(const char *q=ju;q&&*q;){ const char *qe=strchr(q,','); size_t n=qe?(size_t)(qe-q):strlen(q); const char *eq=memchr(q,'=',n);
          if(eq&&(size_t)(eq-q)==tl&&!strncmp(q,tag,tl)&&n-tl-1<sizeof(uidv)){ memcpy(uidv,eq+1,n-tl-1); uidv[n-tl-1]=0; }
          q=qe?qe+1:NULL; }
        if(uidv[0]){ jid=denv_get(&e,"LINUX_DISPLAY_DAEMON_IDENTITY");
          if(!jid||strcmp(jid,"/bin/FrostlineJobIdentity.dylib")||denv_set(&e,"FROSTLINE_JOB_UID",uidv)){goto env_fail;}
          /* lab 2 C111: the data volume presented as APFS in the same jobs (job_identity.c); LINUX_DISPLAY_JOB_VOLUME_APFS=0 = off */
          { const char *va=denv_get(&e,"LINUX_DISPLAY_JOB_VOLUME_APFS"); if(va&&denv_set(&e,"FROSTLINE_JOB_VOLUME_APFS",va)){goto env_fail;} } } }
      /* lab 2 t60 C163 (DIAGNOSTIC, lab only, off by default): LINUX_DISPLAY_UITEST_TARGET_INSERT=<host path .dylib> (run.py
       * FROSTLINE_UITEST_TARGET_INSERT, or FROSTLINE_CHILD_ENV_ of it) loads one diagnostic library into the UI test's app
       * under test (the top-level UIKitApplication job), after the runtime's own inserts. The app child's
       * FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES reaches the XCTest runner only. A host path under the device's
       * /Volumes/SystemRoot ending in .dylib, no ':'; anything else refuses the spawn rather than loading nothing silently. */
      const char *tdiag=top_ui?denv_get(&e,"LINUX_DISPLAY_UITEST_TARGET_INSERT"):NULL;
      if(tdiag&&!*tdiag)tdiag=NULL;
      if(tdiag){ size_t tdl=strlen(tdiag);
        if(strncmp(tdiag,"/Volumes/SystemRoot/",20)||tdl<26||strcmp(tdiag+tdl-6,".dylib")||strchr(tdiag,':')){goto env_fail;}
        fprintf(stderr,"linux-display uitest-target-insert tag=%s path=%s\n",tag,tdiag); }
      /* lab 2 t143: the Linux host's network state (run.py --network-state, network_state.c) in configd_sim only */
      const char *nst=!strcmp(tag,"configd_sim")?denv_get(&e,"LINUX_DISPLAY_CONFIGD_INSERT"):NULL;
      if(nst&&!*nst)nst=NULL;
      if(nst&&strcmp(nst,"/bin/FrostlineNetState.dylib")){goto env_fail;}
      if(uind||add_insert||diag||extreg||xsrole||tlsg||ukm||vwk||axc||vtree||jid||tdiag||usb||uag||uss||nst){ char ins[1024]; const char *parts[16]={uind,add_insert?insert:NULL,diag,extreg,xsrole,tlsg,ukm,vwk,axc,vtree,jid,tdiag,usb,uag,uss,nst};
        size_t used=0; ins[0]=0;
        for(int k=0;k<16;k++){ if(!parts[k])continue;
          int w=snprintf(ins+used,sizeof(ins)-used,"%s%s",used?":":"",parts[k]);
          if(w<0||(size_t)w>=sizeof(ins)-used){goto env_fail;} used+=(size_t)w; }
        if(denv_set(&e,"DYLD_INSERT_LIBRARIES",ins)){goto env_fail;} }
      denv_unset(&e,"FROSTLINE_JOB_IDLE_END");
      { int ends=ukm&&!sp->ext?daemon_idle_end_s(denv_get(&e,"LINUX_DISPLAY_JOB_IDLE_END"),sp->service?(sp->may_end?tag:NULL):denv_get(&e,"LINUX_DISPLAY_JOB_IDLE_END_TAGS"),tag,sp->relaunches):0; char es[16];
        if(ends&&sp->declared&&ends<SERVICE_DECLARED_IDLE_S)ends=SERVICE_DECLARED_IDLE_S;
        snprintf(es,sizeof(es),"%d",ends); if(ends&&denv_set(&e,"FROSTLINE_JOB_IDLE_END",es)){goto env_fail;} }
      /* os_log of every job: no stream unless the job is a diagnostic DAEMON_LOGS one (spawn_env.h denv_set_os_log_mode). */
      if(denv_set_os_log_mode(&e,tag)){goto env_fail;}
      /* lab 2 C95: an extension job gets its launch request's environment (RBSLaunchContext environment, e.g. ExtensionKit's
       * EXTENSION_KIT_EXTENSION_TYPE and BoardServices' BSServiceDomains), as runningboardd puts it in the launchd job */
      if(sp->ext) for(char *q=sp->extenv;q&&*q;){ char *nl=strchr(q,'\n'); size_t n=nl?(size_t)(nl-q):strlen(q); char kv[1024];
        if(n&&n<sizeof(kv)){ memcpy(kv,q,n); kv[n]=0; char *eq=strchr(kv,'='); if(eq&&eq!=kv){ *eq=0; denv_set(&e,kv,eq+1); } }
        q=nl?nl+1:NULL; }
      /* lab 2 C71 (EXPERIMENT, viewsvc): dyld_sim resolves cryptex frameworks (SafariServices, SafariCore, AuthenticationServices,
       * WebKit ...) under its fixed cryptex prefix in the derived binary tree, whose framework directories hold only Info.plist and
       * the binary. Their CFBundles then have no localizations and every lookup returns SafariCore's "localized string not found"
       * (MEASURED t26 strtrace: SafariServices/AuthenticationServices bundle = derived .../Cryptexes/OS/..., 1 localization; the
       * resource view's copy of the same directory, same hard-linked binary: 53-55). The view's cryptex framework directories
       * are searched first for a view-service job, so the image and its bundle are the resource view's. */
      if(!strncmp(tag,"vs_",3) && !denv_get(&e,"DYLD_FRAMEWORK_PATH")){ const char *vr=denv_get(&e,"DYLD_ROOT_PATH");
        if(!vr) vr=getenv("DYLD_ROOT_PATH");
        char fp[8192]; if(vr && *vr && snprintf(fp,sizeof(fp),"%s/System/Cryptexes/OS/System/Library/Frameworks:%s/System/Cryptexes/OS/System/Library/PrivateFrameworks",vr,vr)<(int)sizeof(fp))
          denv_set(&e,"DYLD_FRAMEWORK_PATH",fp); }
      /* lab 2 L2-LS-0009: runtime launchd jobs (LINUX_DISPLAY_JOB_ROOT_TAGS) see the genuine RuntimeRoot as their simulator root
       * (LINUX_DISPLAY_JOB_SIMULATOR_ROOT, the sealed base layer), as CoreSimulator gives every simulator process; dyld keeps the
       * resource view (DYLD_ROOT_PATH). MEASURED ls10: the view's merged directories are links, and lsd's MobileInstallation
       * scanner refuses them ("Failed to open .../runtime-resources/Applications/ ... 20", MobileCoreTypes.bundle -43). */
      { const char *jr=denv_get(&e,"LINUX_DISPLAY_JOB_SIMULATOR_ROOT"),*jt=denv_get(&e,"LINUX_DISPLAY_JOB_ROOT_TAGS"); size_t tl=strlen(tag); int job_root=0;
        for(const char *q=jt;jr&&*jr&&q&&*q;){ const char *qe=strchr(q,','); size_t n=qe?(size_t)(qe-q):strlen(q);
          if(n==tl&&!strncmp(q,tag,n))job_root=1; q=qe?qe+1:NULL; }
        if(job_root){ char jrb[4096]; snprintf(jrb,sizeof(jrb),"%s",jr); denv_set(&e,"SIMULATOR_ROOT",jrb); denv_set(&e,"IPHONE_SIMULATOR_ROOT",jrb); } }
      /* lab 4 L4-0074 (canon P150): with LINUX_DAEMON_DYLD_CACHE=1 the provider's daemons map the same admitted simulator shared
       * cache as the app child; set in this daemon's envp only (also a relaunch or demand start). */
      const char *dcache=denv_get(&e,"LINUX_CHILD_DYLD_CACHE_DIR"),*don=denv_get(&e,"LINUX_DAEMON_DYLD_CACHE");
      int add_cache=dcache && *dcache && don && !strcmp(don,"1");
      char dcbuf[4096]={0}; if(add_cache)snprintf(dcbuf,sizeof(dcbuf),"%s",dcache);
      if(add_cache && (strncmp(dcbuf,"/Volumes/SystemRoot/",20) || denv_set(&e,"DYLD_SHARED_CACHE_DIR",dcbuf) ||
         denv_set(&e,"DYLD_SHARED_REGION","private"))){goto env_fail;}
      /* lab 2 t176: DisplayHost itself maps the cache (LINUX_DISPLAYHOST_DYLD_CACHE=1, run.py's pin self-check passed), so the
       * snapshot carries its two dyld variables; a daemon still maps the cache only with LINUX_DAEMON_DYLD_CACHE=1. */
      if(!add_cache){ const char *dh=denv_get(&e,"LINUX_DISPLAYHOST_DYLD_CACHE");
        if(dh&&!strcmp(dh,"1")){ denv_unset(&e,"DYLD_SHARED_CACHE_DIR"); denv_unset(&e,"DYLD_SHARED_REGION"); } }   /* never for "required" */
      denv_unset(&e,"LINUX_DISPLAYHOST_DYLD_CACHE");
      denv_unset(&e,"LINUX_DISPLAYHOST_ISLANDS");   /* fix-1215: DisplayHost's own island reservations, never a daemon's */
      /* lab 2 C153: the open request's arguments (XCUIApplication.launchArguments) after the job's own program arguments */
      char *opt_argv[12+DAEMON_OPT_ARGS_MAX+1]; char *opt_copy=NULL; int opt_argc=0, base_argc=0;
      while(base_argc<12&&sp->dargv[base_argc]){ opt_argv[base_argc]=sp->dargv[base_argc]; base_argc++; }
      if(sp->optargs&&sp->optargc>0&&(sp->ext||daemon_tag_is_top_app(tag))){ pthread_mutex_lock(&daemon_opt_lock);
        opt_copy=malloc(sp->optargs_len); if(opt_copy){ memcpy(opt_copy,sp->optargs,sp->optargs_len);
          for(char *q=opt_copy;q<opt_copy+sp->optargs_len&&opt_argc<DAEMON_OPT_ARGS_MAX;q+=strlen(q)+1)opt_argv[base_argc+opt_argc++]=q; }
        pthread_mutex_unlock(&daemon_opt_lock); }
      opt_argv[base_argc+opt_argc]=NULL;
      if(opt_argc||opt_env_n||opt_env_refused)fprintf(stderr,"linux-display job-launch-options tag=%s arguments=%d environment=%d refused=%d\n",tag,opt_argc,opt_env_n,opt_env_refused);
      long prev_owner=daemon_pids[idx];
      pid=linux_display_clone_image_redirect_envp(daemon_image,opt_argc?opt_argv:sp->dargv,d_out,d_err,e.v);
      /* lab 3 v160: a job whose confinement setup failed never runs. Fail its names for the rest of the launch, as for a
       * crash loop: messages already queued for it are destroyed (their callers get the error at once) and every later
       * lookup answers 124, so no caller waits on a job that will not start. linux_child.c names it in a limit line. */
      if(pid==-96){ int k=prev_owner>0?linux_display_job_fail(prev_owner,-1):0;
        fprintf(stderr,"linux-display job-setup-failed tag=%s idx=%d previous_owner=%ld names_failed=%d\n",tag,idx,prev_owner,k); }
      free(opt_copy);
      if(add_cache)fprintf(stderr,"linux-display daemon-dyld-cache tag=%s dir=%s\n",tag,dcbuf);
      denv_release(&e);
      pthread_mutex_unlock(&daemon_env_lock);
      daemon_pids[idx]=pid; sp->started=daemon_mono_s(); sp->started_ms=daemon_mono_ms();
      if(pid>0){ __atomic_store_n(&sp->top_app,daemon_tag_is_top_app(tag),__ATOMIC_RELEASE);
        sp->instance=__atomic_add_fetch(&daemon_instance_seq,1,__ATOMIC_ACQ_REL); __atomic_store_n(&sp->live,1,__ATOMIC_RELEASE); } }
    if(0){ env_fail:   /* lab 2 t70 (review 4.36 #452): one exit for every refused or failed environment */
      denv_release(&e); pthread_mutex_unlock(&daemon_env_lock); return -15; }
    fprintf(stderr,"linux-display daemon-spawn tag=%s pid=%ld program=%s host=%s\n",tag,pid,sp->prog,sp->ppath);
    /* lab 2 C50: companions. LINUX_DISPLAY_JOB_COMPANIONS=<job tag>=<helper tag>,... starts the helper (a demand-armed
     * provider helper with no names) each time that job is spawned, through the demand path (as a prewarm), so the helper
     * runs only when, and every time, the job runs: the simulated-location helper follows locationd. */
    if(pid>0){ const char *ct=getenv("LINUX_DISPLAY_JOB_COMPANIONS"); size_t tl=strlen(tag);
      for(const char *q=ct;q&&*q;){ const char *qe=strchr(q,','); size_t n=qe?(size_t)(qe-q):strlen(q); const char *eq=memchr(q,'=',n);
        if(eq&&(size_t)(eq-q)==tl&&!strncmp(q,tag,tl)){ size_t cl=n-tl-1;
          for(int j=0;j<daemon_count;j++) if(j!=idx&&strlen(daemon_specs[j].tag)==cl&&!strncmp(daemon_specs[j].tag,eq+1,cl)) {
            int before=daemon_specs[j].state; if(before==1&&!daemons_stopping)daemon_demand(daemon_pids[j]);
            fprintf(stderr,"linux-display job-companion job=%s helper=%s state_before=%d\n",tag,daemon_specs[j].tag,before); } }
        q=qe?qe+1:NULL; } }
    if(pid>0){ char plbuf2[4096]; const char *pl=NULL;
      if(plist[0]&&snprintf(plbuf2,sizeof(plbuf2),"/Volumes/SystemRoot%s/runtime-resources%s",daemon_prefix,plist)<(int)sizeof(plbuf2))pl=plbuf2;
      if(plist[0]=='=')reserve_names(plist+1,pid); else if(pl)reserve_plist_impl(pl,pid); }
    if(pid>0){pthread_t th;int pr=pthread_create(&th,NULL,daemon_reaper,(void *)(long)idx);
      fprintf(stderr,"linux-display daemon-reaper tag=%s pthread_create=%d out=%s err=%s status=%s\n",tag,pr,d_out,d_err,daemon_status_paths[idx]);
      if(!pr)pthread_detach(th);}
    if(pid>0&&sp->relaunch)linux_display_job_watch_owner(pid);
    if(pid>0&&sp->relaunch&&sp->idle_exit_s)daemon_idle_start();
    return pid;
}
#define DAEMON_RELAUNCH_MAX 5          /* lab 2 C74: consecutive crashes before the job counts as crash-looping (was: per launch) */
#define DAEMON_RELAUNCH_THROTTLE_S 1   /* launchd's ThrottleInterval is 10 s; a launch here lasts minutes */
/* lab 3 v196: launchd's ThrottleInterval spaces a job's spawns, it is not a pause after every exit: a job that ran longer than the
 * interval is spawned again at once, one that died sooner waits out the rest of it. MEASURED (lab 3 v195): a warm claim's three
 * home-holding jobs, up for ~10 s, each slept the full second after the claim stopped them. Returns the ms slept. */
static unsigned daemon_relaunch_throttle(const struct daemon_spec *sp) {
 unsigned long long now=daemon_mono_ms(),until=sp->started_ms+DAEMON_RELAUNCH_THROTTLE_S*1000ULL;
 if(!sp->started_ms||now>=until)return 0;
 unsigned left=(unsigned)(until-now);
 usleep(left*1000U);
 return left;
}
#define DAEMON_CRASH_RESET_S 30        /* lab 2 C74: a job that stayed up this long starts a fresh crash count */
#define DAEMON_LATE_CRASHES_MAX 10     /* crashes of an on-demand job after that long, in one launch, before they count as a crash loop too */
/* What the end of a hosted job means for its next start. launchd starts a job on demand again only when somebody asks it: one that crashes
 * after a while (DAEMON_CRASH_RESET_S) waits for its next message, as after a clean end; before, it was started again at once each time,
 * whether anybody wanted it or not, for as long as the phone ran. One that dies soon after each start is started again at once, up to
 * DAEMON_RELAUNCH_MAX times (callers already wait for it). Either way too many crashes are a loop, and its names are refused for a while. */
struct daemon_end { int demand, loop; };
static struct daemon_end daemon_end_of(int crashed,long up_s,int on_demand,int *crashes,int *late_crashes) {
 struct daemon_end end={!crashed,0};
 if(!crashed||up_s>=DAEMON_CRASH_RESET_S)*crashes=0;
 if(!crashed)return end;
 ++*crashes;
 if(on_demand&&up_s>=DAEMON_CRASH_RESET_S){ end.demand=1; end.loop=++*late_crashes>=DAEMON_LATE_CRASHES_MAX; }
 else end.loop=*crashes>=DAEMON_RELAUNCH_MAX;
 if(end.loop){ end.demand=1; *late_crashes=0; }
 return end;
}
#define DAEMON_UNSERVED_MAX 3
/* A job on demand that ends well and leaves the message it was started for has nothing to say to it, and the message starts it again: MEASURED on
 * iOS 26.5, managedappdistributiond 1,614 times in 190 s, and the app that asked waited all the while. launchd starts a job once in 10 s and lets
 * the app wait for ever. Here it gets three starts, a second apart, and then the callers get their error (linux_display_job_fail). 1: enough. */
static int daemon_left_it(int waiting,int *unserved) {
 *unserved=waiting?*unserved+1:0;
 if(*unserved<DAEMON_UNSERVED_MAX)return 0;
 *unserved=0; return 1;
}
#define DAEMON_CRASH_COOLDOWN_S 10     /* lab 2 C74: after a crash loop its names answer 124 this long, then demand-start again */
#define DAEMON_CRASH_LOOPS_MAX 3       /* lab 2 C74: after this many crash loops its names answer 124 for the rest of the launch */
/* A service of iOS that the app asked for and that keeps ending, or cannot be started: said once in the app's own log, for whoever reads `frostline logs --native`
 * (as linux_display_service_missing says what never starts). One that only another service asked for is in the runtime's own lines alone. */
static void service_given_up(struct daemon_spec *sp,const char *what) {
 if(!sp->service||!__atomic_load_n(&sp->by_app,__ATOMIC_ACQUIRE)||__atomic_exchange_n(&sp->given_up,1,__ATOMIC_ACQ_REL))return;
 fprintf(stderr,"Frostline: the app asked iOS for the service %s, which %s. What needs it ends with the framework's own error; a later question may start it again.\n",sp->label,what);
}
/* A job that somebody waits for could not be started: the machine has no thread or process left. The message lies in our port, nobody would ever take
 * it, and the asker would wait for good. So the job's names are refused for a while, as after a crash loop, and the first question after that tries again.
 * BEFORE: whom the names belong to, by which the next question finds the job. */
static void daemon_not_started(int idx,long before,long error,const char *what) {
 struct daemon_spec *sp=&daemon_specs[idx]; int k=before>0?linux_display_job_fail(before,DAEMON_CRASH_COOLDOWN_S):0;
 __atomic_store_n(&daemon_pids[idx],before,__ATOMIC_RELEASE);
 __atomic_store_n(&sp->state,1,__ATOMIC_RELEASE);
 fprintf(stderr,"linux-display job-not-started tag=%s idx=%d error=%ld names_failed=%d cooldown_s=%d\n",sp->tag,idx,error,k,DAEMON_CRASH_COOLDOWN_S);
 service_given_up(sp,what);
}
/* A phone may have a number of threads and processes, all its programs together (its unit's TasksMax). An app that asks for a hundred services in
 * one moment brought it there (MEASURED, iOS 26.5: some 50 threads for each while they start, 4,096 of 4,096 after seven seconds), and from then on
 * the kernel refuses a new thread to whoever asks, the app too. So a service of iOS, and nothing else, starts only while three quarters are not
 * reached. All of a burst have started before their threads are there, so each that was let in within the last half minute counts as SERVICE_THREADS
 * more. The count is read at a start and at no other time. Five services that an app asks at once end up under 1,400. */
#define SERVICE_THREADS 40
#define SERVICE_YOUNG_MS 30000
#ifndef SERVICE_FILES
#define SERVICE_FILES "/Volumes/SystemRoot"   /* the machine's own files as this program sees them */
#endif
static int small_file(const char *path,char *to,size_t size) {
 int fd=open(path,O_RDONLY|O_CLOEXEC); if(fd<0)return 0;
 ssize_t n=read(fd,to,size-1); close(fd);
 to[n>0?n:0]=0; return n>0;
}
/* 1: there is room, or nobody can say (no such files, no limit). *NOW and *MOST: the threads and processes there are and may be */
static int service_has_room(int idx,long *now,long *most) {
 static pthread_mutex_t one=PTHREAD_MUTEX_INITIALIZER;   /* two starts at the same moment count each other */
 char group[512],path[640],text[32]; struct daemon_spec *sp=&daemon_specs[idx]; int young=1; *now=*most=0;
 if(!sp->service)return 1;
 snprintf(path,sizeof(path),SERVICE_FILES "/proc/%ld/cgroup",(long)getpid());
 if(!small_file(path,group,sizeof(group))||strncmp(group,"0::/",4))return 1;
 group[strcspn(group,"\n")]=0;
 snprintf(path,sizeof(path),SERVICE_FILES "/sys/fs/cgroup%s/pids.max",group+3); if(small_file(path,text,sizeof(text)))*most=atol(text);   /* "max": 0 */
 pthread_mutex_lock(&one);
 snprintf(path,sizeof(path),SERVICE_FILES "/sys/fs/cgroup%s/pids.current",group+3); if(small_file(path,text,sizeof(text)))*now=atol(text);
 unsigned long long ms=daemon_mono_ms();
 for(int i=0;i<daemon_count;i++)young+=i!=idx&&daemon_specs[i].let_in_ms&&ms-daemon_specs[i].let_in_ms<SERVICE_YOUNG_MS;
 int room=*most<=0||*now+(long)young*SERVICE_THREADS<=*most/4*3;
 sp->let_in_ms=room?ms:0;
 pthread_mutex_unlock(&one);
 if(!room)fprintf(stderr,"linux-display service-no-room label=%s tasks=%ld started_lately=%d limit=%ld\n",sp->label,*now,young-1,*most);
 return room;
}
static long daemon_start(int idx) {
 long before=daemon_pids[idx],pid,now,most;
 if(!service_has_room(idx,&now,&most)){ char what[160];
  snprintf(what,sizeof(what),"was not started: too many run at once, and this phone has %ld of the %ld threads and processes it may have",now,most);
  daemon_not_started(idx,before,-95,what); return -95; }
 pid=daemon_spawn(idx);
 if(pid<=0&&pid!=-96)daemon_not_started(idx,before,pid,"could not be started");   /* -96: daemon_spawn has failed the names itself */
 return pid;
}
static void *daemon_relaunch_main(void *arg) {
 long idx=(long)arg; struct daemon_spec *sp=&daemon_specs[idx];
 int first=daemon_pids[idx]>=DAEMON_DEMAND_PLACEHOLDER;   /* lab 2 C16: first on-demand start */
 long pid=daemon_start((int)idx);
 fprintf(stderr,"linux-display job-relaunch tag=%s idx=%ld pid=%ld relaunches=%d reason=%s\n",sp->tag,idx,pid,sp->relaunches,first?"first-demand":"demand");
 int starting=2; __atomic_compare_exchange_n(&sp->state,&starting,0,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE);   /* one that has ended already is idle again (daemon_reaper), and stays so */
 return NULL;
}
static void daemon_demand(long old_owner) {
 /* lab 2 C74: no per-launch cap here any more. It left a capped job's names reserved with nobody to start it (callers blocked);
  * crash loops are now bounded in daemon_reaper, which fails the names instead (linux_display_job_fail). */
 for(int i=0;i<daemon_count;i++) if(daemon_specs[i].relaunch&&daemon_pids[i]==old_owner) {
  /* lab 2 C44: atomic 1 -> 2, so a prewarm start and a real first lookup cannot both launch the job */
  int idle=1; if(!__atomic_compare_exchange_n(&daemon_specs[i].state,&idle,2,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE))continue;
  daemon_specs[i].relaunches++;
  pthread_t th; if(!pthread_create(&th,NULL,daemon_relaunch_main,(void *)(long)i))pthread_detach(th); else daemon_not_started(i,old_owner,-1,"could not be started");
 }
}
/* device media add: host_scene.m's media follower starts the import helper (run.py: the demand-armed job "mediaimport" with no
 * names, so no lookup reaches it and nothing else starts it). 1 started, 0 already running (it carries out a request that came
 * while it ran before it exits), -1 this launch has no such job. */
__attribute__((visibility("default"))) int cv_media_import_start(void) {
 for(int i=0;i<daemon_count;i++) if(!strcmp(daemon_specs[i].tag,"mediaimport")) {
  if(daemons_stopping||__atomic_load_n(&daemon_specs[i].state,__ATOMIC_ACQUIRE)!=1)return 0;
  daemon_demand(daemon_pids[i]); return 1; }
 return -1;
}
/* The TCC services each kit helper job uses: exactly the com.apple.private.tcc.allow of its own entitlements file
 * (runtime/linux-media-import/media_import.entitlements; canon/stack/runner/tests/test_media_import_grant.py keeps the two equal).
 * tccd_stub.c asks cv_job_tcc_allows, so the stub lets the kit's own helpers in as the genuine tccd lets in their entitlement; an
 * app, or any process it starts, is never a job of this table. */
static const struct { const char *tag; const char *services[4]; } job_tcc_allow[]={
 {"mediaimport",{"kTCCServicePhotos","kTCCServiceAddressBook",NULL}},
};
/* The runtime's own daemons that ask TCC about their client (credential type 1, the client's audit token) before they serve it:
 * PhotoKit's assetsd and Contacts' contactsd (MEASURED 12-15, lab 7: each asks again for the import helper it serves). Only such a
 * job, run from the sealed runtime (the store's RuntimeRoot) and neither an app nor an app's extension, is believed about another
 * process. */
static const struct { const char *tag; const char *services[4]; } tcc_checkers[]={
 {"assetsd",{"kTCCServicePhotos","kTCCServicePhotosAdd",NULL}},
 {"contactsd",{"kTCCServiceAddressBook",NULL}},
};
/* The system's photo picker (PHPickerViewController, SwiftUI's PhotosPicker): the runtime's own extension, which shows the library in the
 * app's place, and the file provider that hands over what was picked. The app gets that and no right to the library, as on iOS. The
 * services are those their entitlements name (com.apple.private.tcc.allow in 26.5, without Face ID). By their programs in the resource
 * view, which no app can write; an app may bring an extension of any name, and the tag is made of the name. */
static const struct { const char *tag; const char *program; const char *services[4]; } tcc_runtime_ext[]={
 {"vs_x_photospicker","/System/Library/ExtensionKit/Extensions/PhotosPicker.appex/PhotosPicker",{"kTCCServicePhotos","kTCCServiceAddressBook",NULL}},
 {"vs_x_photosfileprovider","/System/Library/ExtensionKit/Extensions/PhotosFileProvider.appex/PhotosFileProvider",{"kTCCServicePhotos",NULL}},
};
/* whether prog (a daemon_spec's, "//..." form) is program in this phone's resource view: its own, or the one phones share (sr-<hex>) */
static int tcc_view_program(const char *prog, const char *program) {
 static const char shared[]="/var/lib/frostline/sr-", view[]="/runtime-resources";
 const char *rest=NULL; size_t own=daemon_prefix?strlen(daemon_prefix):0;
 if(prog[0]=='/'&&prog[1]=='/')prog++;
 if(own&&!strncmp(prog,daemon_prefix,own))rest=prog+own;
 else if(!strncmp(prog,shared,sizeof(shared)-1)){ rest=prog+sizeof(shared)-1; rest+=strspn(rest,"0123456789abcdef"); if(strncmp(rest,"/p/",3))return 0; rest+=2; }
 return rest&&!strncmp(rest,view,sizeof(view)-1)&&!strcmp(rest+sizeof(view)-1,program);
}
static int tcc_listed(const char *const *services, const char *service) {
 for(int m=0;services[m];m++) if(!strcmp(services[m],service))return 1;
 return 0;
}
/* the live job slot of pid, or -1 */
static int tcc_job_of(long pid) {
 if(pid<=0)return -1;
 for(int i=0;i<daemon_count;i++) if(daemon_pids[i]==pid&&__atomic_load_n(&daemon_specs[i].live,__ATOMIC_ACQUIRE))return i;
 return -1;
}
/* 1 when job slot i runs a program of the sealed runtime's folder (never one from an app's folder) and is neither an app nor an app's extension */
static int tcc_sealed_job(int i, const char *folder) {
 if(i<0||daemon_specs[i].ext||daemon_specs[i].top_app)return 0;
 const char *prog=daemon_specs[i].prog;
 return strstr(prog,"/cache/runtimes/")&&strstr(prog,folder)&&!strstr(prog,"..");
}
/* 1 when job slot i is a runtime checker of service: a tcc_checkers job run from the sealed runtime (never a program from an
 * app's folder), neither an app nor an app's extension */
static int tcc_checker_of(int i, const char *service) {
 if(!tcc_sealed_job(i,"/RuntimeRoot/System/"))return 0;
 for(size_t k=0;k<sizeof(tcc_checkers)/sizeof(tcc_checkers[0]);k++)
  if(!strcmp(tcc_checkers[k].tag,daemon_specs[i].tag)&&tcc_listed(tcc_checkers[k].services,service))return 1;
 return 0;
}
/* whether sp is a job of the extension tag: its first process, or a further one, whose tag has the place behind it (<tag>-2) */
static int ext_of_tag(const struct daemon_spec *sp, const char *tag) {
 size_t n=strlen(tag);
 return sp->ext&&!strncmp(sp->tag,tag,n)&&(!sp->tag[n]||(sp->ext_slot>1&&sp->tag[n]=='-'&&atoi(sp->tag+n+1)==sp->ext_slot));
}
/* 1 when one of, else 0:
 * - subject (a pid) is a live process of a job in job_tcc_allow (or tcc_runtime_ext) allowed service, and asks itself (asker == subject) or is asked
 *   about by a runtime checker of that service. Full Photos access covers add-only (kTCCServicePhotosAdd), as on iOS;
 * - a runtime checker asks for itself, for its own services: the genuine tccd gives it those from its own entitlements
 *   (MEASURED 12-15, lab 7: contactsd asks for AddressBook for itself while it serves the helper). */
__attribute__((visibility("default"))) int cv_job_tcc_allows(long asker, long subject, const char *service) {
 if(!service||!*service)return 0;
 int job=tcc_job_of(subject);
 if(job<0)return 0;
 if(asker==subject&&tcc_checker_of(job,service))return 1;
 const char *want=!strcmp(service,"kTCCServicePhotosAdd")?"kTCCServicePhotos":service;
 int allowed=0;
 for(size_t k=0;k<sizeof(job_tcc_allow)/sizeof(job_tcc_allow[0]);k++)
  if(!strcmp(job_tcc_allow[k].tag,daemon_specs[job].tag)&&(tcc_listed(job_tcc_allow[k].services,service)||tcc_listed(job_tcc_allow[k].services,want)))allowed=1;
 for(size_t k=0;k<sizeof(tcc_runtime_ext)/sizeof(tcc_runtime_ext[0]);k++)
  if(ext_of_tag(&daemon_specs[job],tcc_runtime_ext[k].tag)&&tcc_view_program(daemon_specs[job].prog,tcc_runtime_ext[k].program)&&
     (tcc_listed(tcc_runtime_ext[k].services,service)||tcc_listed(tcc_runtime_ext[k].services,want)))allowed=1;
 if(!allowed)return 0;
 return asker==subject||tcc_checker_of(tcc_job_of(asker),service);
}
/* 1 when pid is XCTest's daemon: a UI test's XCUIApplication.resetAuthorizationStatus(for:) has it ask TCC to forget an answer. The genuine
 * tccd lets it by its entitlement (com.apple.private.tcc.manager). */
__attribute__((visibility("default"))) int cv_job_tcc_resets(long pid) {
 int job=tcc_job_of(pid);
 return job>=0&&!strcmp(daemon_specs[job].tag,"testmanagerd")&&tcc_sealed_job(job,"/RuntimeRoot/usr/libexec/testmanagerd");
}
/* 1 when this launch hosts the genuine tccd (run.py's launchd job com.apple.tccd: its tag is its program's name) */
__attribute__((visibility("default"))) int cv_tccd_job_hosted(void) {
 for(int i=0;i<daemon_count;i++) if(!strcmp(daemon_specs[i].tag,"tccd"))return 1;
 return 0;
}
/* lab 2 C44 (prewarm): LINUX_DISPLAY_JOB_PREWARM="tag@0,tag@+N,...". A demand job (C16) listed here is started without
 * waiting for its first lookup: "@0" when the jobs are armed (in parallel with launch preparation; for a job the app's
 * launch path itself waits on, e.g. lsd before the LaunchServices registration), "@+N" N ms after the app launch begins
 * (warm before the app first uses it, after its own critical start: filecoordinationd's ~600 ms start otherwise lands on
 * the first coordinated read). The start goes through daemon_demand, as a lookup would, so launchd semantics (relaunch,
 * idle-on-clean-exit, the placeholder's queued messages) are unchanged; a lookup that comes first simply wins. */
struct daemon_prewarm { int idx; int delay_ms; };
static struct daemon_prewarm daemon_prewarm_after[MAX_DAEMONS]; static int daemon_prewarm_after_n;
/* review of #1137: the start budget used to be a static array of MAX_DAEMONS entries that every call consumed, even for a job that was
 * already running, so a caller that asks to open a job repeatedly spent it within a run and later opens were accepted although no
 * start was queued. Now: one in-flight immediate start per job (a repeat request coalesces into it and costs nothing), and the
 * timed starts armed at launch get their own bounded array. */
static struct daemon_prewarm daemon_prewarm_slot[MAX_DAEMONS]; static int daemon_prewarm_busy[MAX_DAEMONS];
static struct daemon_prewarm daemon_prewarm_later[MAX_DAEMONS]; static int daemon_prewarm_later_n;
static void *daemon_prewarm_main(void *arg) {
 struct daemon_prewarm *pw=arg; int idx=pw->idx, delay_ms=pw->delay_ms;
 if(delay_ms>0)usleep((useconds_t)delay_ms*1000);
 struct daemon_spec *sp=&daemon_specs[idx]; long owner=daemon_pids[idx];
 int before=__atomic_load_n(&sp->state,__ATOMIC_ACQUIRE);
 if(before==1&&!daemons_stopping)daemon_demand(owner);
 fprintf(stderr,"linux-display job-prewarm tag=%s idx=%d delay_ms=%d state_before=%d %s\n",sp->tag,idx,delay_ms,before,
         before==1?"started":"already-running");
 if(delay_ms<=0)__atomic_store_n(&daemon_prewarm_busy[idx],0,__ATOMIC_RELEASE);   /* the slot may be reused from here */
 return NULL;
}
/* 1 started, 0 coalesced into the start already in flight for this job, -1 not started */
static int daemon_prewarm_start(int idx,int delay_ms) {
 if(idx<0||idx>=MAX_DAEMONS)return -1;
 struct daemon_prewarm *slot;
 if(delay_ms>0){ int n=__atomic_fetch_add(&daemon_prewarm_later_n,1,__ATOMIC_ACQ_REL); if(n>=MAX_DAEMONS)return -1; slot=&daemon_prewarm_later[n]; }
 else { if(__atomic_exchange_n(&daemon_prewarm_busy[idx],1,__ATOMIC_ACQ_REL))return 0; slot=&daemon_prewarm_slot[idx]; }
 *slot=(struct daemon_prewarm){idx,delay_ms};
 pthread_t th;
 if(pthread_create(&th,NULL,daemon_prewarm_main,slot)){ if(delay_ms<=0)__atomic_store_n(&daemon_prewarm_busy[idx],0,__ATOMIC_RELEASE); return -1; }
 pthread_detach(th); return 1;
}
/* lab 2 C59b: start a demand job by its tag through the demand path (FrontBoard opening a view service for its host).
 * Returns the job index, or -1 when no such job is hosted here. */
/* lab 2 C59c: the live pid of hosted job <idx> (0 while it is not running) */
long linux_display_job_pid(int idx) { return (idx>=0&&idx<daemon_count)?daemon_pids[idx]:0; }
/* lab 2 C64: whether pid is a running hosted view-service job (run.py --view-services: tags vs_<executable>) */
int linux_display_job_is_view_service(long pid) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return 0;
 for(int i=0;i<daemon_count;i++) if(daemon_pids[i]==pid&&!strncmp(daemon_specs[i].tag,"vs_",3))return 1;
 return 0;
}
/* whether pid is a running hosted daemon: a job of the table that is neither a view service nor an extension (vs_*) */
int linux_display_job_is_daemon(long pid) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return 0;
 for(int i=0;i<daemon_count;i++) if(daemon_pids[i]==pid)return strncmp(daemon_specs[i].tag,"vs_",3)!=0;
 return 0;
}
/* whether pid is a running job of this phone whose tag is in LIST (tags with commas between them; NULL = none) */
static int daemon_pid_listed(long pid,const char *list) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return 0;
 for(int i=0;i<daemon_count;i++){ if(daemon_pids[i]!=pid)continue;
  const char *tag=daemon_specs[i].tag; size_t n=strlen(tag);
  for(const char *q=list;q&&*q;){ const char *e=strchr(q,','); size_t k=e?(size_t)(e-q):strlen(q);
   if(k==n&&!strncmp(q,tag,n))return 1;
   q=e?e+1:NULL; } }
 return 0;
}
/* whether pid is one of iOS's own sheets (run.py --system-sheet: LINUX_DISPLAY_SHEET_TAGS), the only programs that get a place above the
 * app (system_sheet.h) */
int linux_display_job_is_sheet(long pid) { return daemon_pid_listed(pid,getenv("LINUX_DISPLAY_SHEET_TAGS")); }
/* whether pid is a service of iOS's that may ask for such a sheet and draws nothing itself (LINUX_DISPLAY_SHEET_ASKERS: tccd, iOS 27) */
int linux_display_job_asks_for_sheets(long pid) { return daemon_pid_listed(pid,getenv("LINUX_DISPLAY_SHEET_ASKERS")); }
/* lab 2 C184: the host program path of the running hosted job tagged <tag> that pid is, or NULL (a read of the job table, as the
 * view-service check; a job's spec is written once, before its first spawn). */
const char *linux_display_job_program(long pid,const char *tag) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER||!tag||!*tag)return NULL;
 for(int i=0;i<daemon_count;i++) if(daemon_pids[i]==pid&&!strcmp(daemon_specs[i].tag,tag))return daemon_specs[i].ppath;
 return NULL;
}
/* C122: a top-level UIKitApplication job needs the same process-local UIS/HID services as a view service.
 * Opt-in until its separate FrontBoard scene and foreground compositor are implemented. */
int linux_display_job_is_ui_application(long pid) {
 if(linux_display_job_is_view_service(pid))return 1;
 const char *enable=getenv("LINUX_DISPLAY_UITEST_APP_UI");
 if(!enable||strcmp(enable,"1")||pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return 0;
 for(int i=0;i<daemon_count;i++)if(daemon_pids[i]==pid){
  const char *tag=daemon_specs[i].tag;size_t tl=strlen(tag);
  for(const char *q=getenv("LINUX_DISPLAY_JOB_LABELS");q&&*q;){
   const char *end=strchr(q,',');size_t n=end?(size_t)(end-q):strlen(q);const char *eq=memchr(q,'=',n);
   if(eq&&(size_t)(eq-q)==tl&&!strncmp(q,tag,tl)&&n-tl-1>17&&!strncmp(eq+1,"UIKitApplication:",17))return 1;
   q=end?end+1:NULL;
  }
 }
 return 0;
}
int linux_display_job_start_tag(const char *tag) {
 if(!tag||!*tag)return -1;
 for(int i=0;i<daemon_count;i++) if(!strcmp(daemon_specs[i].tag,tag)){ int started=daemon_prewarm_start(i,0);
   fprintf(stderr,"linux-display job-open tag=%s idx=%d state=%d start=%d\n",tag,i,daemon_specs[i].state,started); return started<0?-1:i; }
 return -1;
}
/* review of #1137: the running instance of the hosted job whose process is <pid>, or 0 when no running job has that pid. Every spawn
 * of a job gets a new number, and the number is gone as soon as the process is reaped, so (pid, instance) names one process: a pid
 * the kernel recycled, or the next spawn of the same job, never matches an earlier grant. */
unsigned long long linux_display_job_instance(long pid) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return 0;
 for(int i=0;i<daemon_count;i++){
  if(__atomic_load_n(&daemon_pids[i],__ATOMIC_ACQUIRE)!=pid||!__atomic_load_n(&daemon_specs[i].live,__ATOMIC_ACQUIRE))continue;
  unsigned long long n=__atomic_load_n(&daemon_specs[i].instance,__ATOMIC_ACQUIRE);
  if(__atomic_load_n(&daemon_pids[i],__ATOMIC_ACQUIRE)==pid&&__atomic_load_n(&daemon_specs[i].live,__ATOMIC_ACQUIRE))return n;   /* unchanged underneath us */
 }
 return 0;
}
static int tag_listed(const char *list,const char *s) {
 size_t sl=strlen(s);
 for(const char *q=list;q&&*q;){ const char *e=strchr(q,','); size_t n=e?(size_t)(e-q):strlen(q);
  if(n==sl&&!strncmp(q,s,n))return 1;
  q=e?e+1:NULL; }
 return 0;
}
/* Whether this phone's app gets iOS's services on demand. LINUX_DISPLAY_SERVICE_NOT_FOR lists the apps (bundle ids) that get none: iOS's own
 * Settings, which asks five at every start for rows of its first list. Its own phone has no table (launch.py is_settings); a warm phone has it for
 * whatever app claims it, and Settings on it started four services while its first picture was drawn: 0.2 s of each start (MEASURED, iOS 26.5). */
static int services_for_app(void) {
 const char *app=getenv("LINUX_DISPLAY_APP_BUNDLE_ID");
 return !app||!*app||!tag_listed(getenv("LINUX_DISPLAY_SERVICE_NOT_FOR"),app);
}
/* The job that SENDER or one of its parents is; -1: none of ours (the app and its programs), -2: DisplayHost itself, or a process that is gone. */
static int job_of(long sender,int (*chain)(long,long *,int)) {
 long up[8]; int n=sender==(long)getpid()?0:chain(sender,up,8);
 for(int i=0;n&&i<daemon_count;i++){ long p=daemon_pids[i];
  if(p<=0||p>=DAEMON_DEMAND_PLACEHOLDER||!__atomic_load_n(&daemon_specs[i].live,__ATOMIC_ACQUIRE))continue;
  for(int k=0;k<n;k++)if(up[k]==p)return i; }
 return n?-1:-2;
}
/* Whether SENDER asks for the app: 1 for the app itself, its extensions and a view service that draws for it, 2 for a service of iOS that one of
 * these started before, 3 for one of those that does without the services that start for an app alone (service_table.py DOES_WITHOUT); 0 for DisplayHost and the phone's own background jobs. Those ask for services too, whatever app runs (MEASURED on iOS 26.5: securityd
 * asks for ten in every start), and get the answer they had without the service, so an app that uses none of them runs none. CHAIN writes a
 * process and its parents (display.c pid_chain). */
static int asked_for_app(long sender,int (*chain)(long,long *,int)) {
 int job=job_of(sender,chain); const struct daemon_spec *sp=job<0?NULL:&daemon_specs[job];
 return !sp?job==-1:sp->service?sp->without?3:2:sp->ext||!strncmp(sp->tag,"vs_",3)||daemon_tag_is_top_app(sp->tag);
}
/* nsurlsessiond fetches under its own name for whoever asks it. A service that finds no server's name itself (service_table.py ONLINE) would have it asked
 * there: MEASURED on iOS 26.5, the service behind an app's iCloud folder has a file of Apple's servers fetched that way. For it the name does not exist. */
int linux_display_service_kept_in(const char *name,long sender,int (*chain)(long,long *,int)) {
 if(strncmp(name,"com.apple.nsurlsessiond",23))return 0;
 int job=job_of(sender,chain); return job>=0&&daemon_specs[job].service&&!daemon_specs[job].online;
}
/* Whether a lookup of NAME, whose job (owner: its pid or placeholder) is not running, starts that job: 1 yes, 0 no, -1 no, because this phone's
 * app gets none of these services: for it the name does not exist, and each refusal is answered at once (Settings asks for the Apple Account over
 * and over until it gives up, so an answer that waits, display.c ld_refusal_held, would hold its first picture for 3 s, MEASURED on iOS 26.5).
 * The phone's own jobs start for whoever asks, a service of iOS that joined for an app starts for an app alone, and not by a name that starts nothing. */
int linux_display_job_start_wanted(const char *name,long owner,long sender,int (*chain)(long,long *,int)) {
 int job=-1;
 for(int i=0;i<daemon_count&&job<0;i++)if(daemon_pids[i]==owner)job=i;
 if(job<0||!daemon_specs[job].service)return 1;
 if(!services_for_app())return -1;
 int who=tag_listed(daemon_specs[job].quiet,name)?0:asked_for_app(sender,chain);
 if(who==1)__atomic_store_n(&daemon_specs[job].by_app,1,__ATOMIC_RELEASE);
 return who&&(who!=3||!daemon_specs[job].for_app);
}
/* review of #1137: open a hosted VIEW SERVICE on behalf of a restricted caller (the XCTest target's view-service-only open). The
 * job is resolved once, from the bundle id, to its registered record and accepted by that record's kind, not by a label prefix
 * alone: an extension (`vs_x_*` or the launcher's ext flag) or a top-level application is refused even if its label looks right.
 * The start is coalesced (daemon_prewarm_start) and the answer is typed. Returns the live pid (> 0), or
 *   -1 no registered job for that bundle id, -2 the job is not a view service, -3 no live process within wait_ms, -4 not started. */
long linux_display_job_open_view_service(const char *bundle_id,int wait_ms) {
 if(!bundle_id||!*bundle_id||strlen(bundle_id)>200)return -1;
 char want[256]; snprintf(want,sizeof(want),"UIKitApplication:%s",bundle_id); size_t wl=strlen(want);
 int idx=-1;
 for(const char *q=getenv("LINUX_DISPLAY_JOB_LABELS");q&&*q&&idx<0;){
  const char *end=strchr(q,','); size_t n=end?(size_t)(end-q):strlen(q); const char *eq=memchr(q,'=',n);
  if(eq&&n-(size_t)(eq-q)-1==wl&&!strncmp(eq+1,want,wl)){ size_t tl=(size_t)(eq-q);
   for(int i=0;i<daemon_count;i++) if(strlen(daemon_specs[i].tag)==tl&&!strncmp(daemon_specs[i].tag,q,tl)){ idx=i; break; } }
  q=end?end+1:NULL;
 }
 if(idx<0)return -1;
 struct daemon_spec *sp=&daemon_specs[idx];
 if(!fl_job_is_view_service_kind(sp->tag,sp->ext,daemon_tag_is_top_app(sp->tag)))return -2;
 if(daemon_prewarm_start(idx,0)<0)return -4;
 fprintf(stderr,"linux-display job-open-view-service tag=%s idx=%d state=%d\n",sp->tag,idx,sp->state);
 for(int waited=0;;waited+=50){
  long pid=__atomic_load_n(&daemon_pids[idx],__ATOMIC_ACQUIRE);
  if(pid>0&&pid<DAEMON_DEMAND_PLACEHOLDER&&__atomic_load_n(&sp->live,__ATOMIC_ACQUIRE)&&!kill((pid_t)pid,0))return pid;
  if(waited>=wait_ms)return -3;
  usleep(50000);
 }
}
/* job options (begin): what a job's next start gets behind its own arguments, NUL-terminated strings back to back, and in its
 * environment, K=V\n lines; it replaces what was there. -2 = over the bounds or not of that form, and what was there stays. */
static int daemon_store_options(struct daemon_spec *sp,const char *args,size_t args_len,int argc,const char *env) {
 size_t el=env?strlen(env):0;
 if(argc<0||argc>DAEMON_OPT_ARGS_MAX||args_len>DAEMON_OPT_BYTES||el>DAEMON_OPT_BYTES||(argc&&(!args||!args_len||args[args_len-1])))return -2;
 char *na=argc?malloc(args_len):NULL, *ne=el?strdup(env):NULL;
 if((argc&&!na)||(el&&!ne)){ free(na); free(ne); return -2; }
 if(na)memcpy(na,args,args_len);
 pthread_mutex_lock(&daemon_opt_lock);
 free(sp->optargs); free(sp->optenv); sp->optargs=na; sp->optargs_len=argc?args_len:0; sp->optargc=argc; sp->optenv=ne;
 pthread_mutex_unlock(&daemon_opt_lock);
 return 0;
}
/* job options (end) */
/* lab 2 C153: set the launch options of top-level application job <tag> for its next spawn (listener.m, FrontBoard open request).
 * args: argc NUL-terminated strings back to back (args_len bytes); env: K=V\n lines. Replaces earlier options (none = cleared).
 * Returns 0, -1 (no such application job), -2 (over the bounds: the request is refused rather than run without its options). */
int linux_display_job_set_launch_options(const char *tag,const char *args,size_t args_len,int argc,const char *env) {
 if(!tag||!daemon_tag_is_top_app(tag))return -1;
 for(int i=0;i<daemon_count;i++) if(!strcmp(daemon_specs[i].tag,tag))return daemon_store_options(&daemon_specs[i],args,args_len,argc,env);
 return -1;
}
/* lab 2 C154: RunningBoard terminate (runningboard_stub.m executeTerminateRequest) of a running top-level application job:
 * SIGKILL as runningboardd's terminate does, marked so the reaper idles the job instead of treating it as a crash; waits up to
 * wait_ms for the reaper. Returns 0 (terminated), 1 (killed, reaper still pending), -1 (not such a job), or errno. */
int linux_display_job_terminate(long pid,int wait_ms) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return -1;
 for(int i=0;i<daemon_count;i++) if(daemon_pids[i]==pid&&daemon_tag_is_top_app(daemon_specs[i].tag)){ struct daemon_spec *sp=&daemon_specs[i];
   __atomic_store_n(&sp->terminating,1,__ATOMIC_RELEASE);
   if(kill((pid_t)pid,SIGKILL)){ int e=errno; __atomic_store_n(&sp->terminating,0,__ATOMIC_RELEASE); return e; }
   for(int t=0;t<wait_ms&&__atomic_load_n(&sp->terminating,__ATOMIC_ACQUIRE);t+=20)usleep(20000);
   int pending=__atomic_load_n(&sp->terminating,__ATOMIC_ACQUIRE);
   fprintf(stderr,"linux-display job-terminate tag=%s idx=%d pid=%ld reaped=%d\n",sp->tag,i,pid,!pending);
   return pending?1:0; }
 return -1;
}
/* p-crashes (AUDIT-1207; 4.38.32 board, MEASURED): the app under test dies before its provider, as on a Mac, where the end of the
 * test SIGKILLs it. An application job runs in its own session (daemon_spawn: setsid), so neither the end of the device's
 * child (the XCTest runner) nor run.py's killpg of this provider's group reached it: the provider closed its HID delivery,
 * observer and BackBoard connections first, and BackBoardServices' invalidation handler ("backboardd must have unloaded,
 * exiting") called exit() in the app. 133 of 153 board app runs ended in that exit(), and exit() with the app's threads still
 * running crashed 16 of them (C++ statics: "mutex lock failed: Invalid argument"; Darling's native exit: native-fault pc ..F158).
 * SIGKILL every running application job, marked terminating (an orderly stop for the reaper, as linux_display_job_terminate),
 * then wait up to wait_ms for the reaper to see each one gone. Async-signal-safe (atomics, kill, nanosleep): the SIGTERM
 * handler below runs it. Returns how many are still not reaped. */
static int apps_first_kill(int wait_ms) {
 long pids[MAX_DAEMONS]; int idx[MAX_DAEMONS], n=0;
 int count=__atomic_load_n(&daemon_count,__ATOMIC_ACQUIRE);
 for(int i=0;i<count&&i<MAX_DAEMONS;i++){ struct daemon_spec *sp=&daemon_specs[i];
  long pid=__atomic_load_n(&daemon_pids[i],__ATOMIC_ACQUIRE);
  if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER||!__atomic_load_n(&sp->top_app,__ATOMIC_ACQUIRE)||!__atomic_load_n(&sp->live,__ATOMIC_ACQUIRE))continue;
  __atomic_store_n(&sp->terminating,1,__ATOMIC_RELEASE);
  if(kill((pid_t)pid,SIGKILL)){ __atomic_store_n(&sp->terminating,0,__ATOMIC_RELEASE); continue; }
  pids[n]=pid; idx[n]=i; n++;
 }
 for(int waited=0;;waited+=10){ int left=0;
  for(int k=0;k<n;k++) if(__atomic_load_n(&daemon_pids[idx[k]],__ATOMIC_ACQUIRE)==pids[k]&&__atomic_load_n(&daemon_specs[idx[k]].live,__ATOMIC_ACQUIRE))left++;
  if(!left||waited>=wait_ms)return left;
  struct timespec ts={0,10*1000000L}; nanosleep(&ts,NULL);
 }
}
/* the end of the device's child (linux_child.c linux_display_wait_child, app_child_wait_loop): before the provider's leases and
 * connections close (linux_display_child_exited) */
void linux_display_apps_first(const char *why) {
 int count=__atomic_load_n(&daemon_count,__ATOMIC_ACQUIRE), apps=0;
 for(int i=0;i<count&&i<MAX_DAEMONS;i++) if(__atomic_load_n(&daemon_specs[i].top_app,__ATOMIC_ACQUIRE)&&__atomic_load_n(&daemon_specs[i].live,__ATOMIC_ACQUIRE))apps++;
 if(!apps)return;
 int left=apps_first_kill(2000);
 fprintf(stderr,"linux-display apps-first why=%s apps=%d unreaped=%d\n",why,apps,left);
}
/* run.py ends a test generation with killpg(SIGTERM) on this provider's group (end_generation); SIGTERM's default action ended the
 * provider without its atexit(daemons_stop), and the application job, in its own session, outlived it. Kill it first, then end
 * as SIGTERM would have. */
static void apps_first_sigterm(int sig) {
 static const char m[]="linux-display apps-first why=sigterm\n";
 apps_first_kill(1500);
 ssize_t w=write(2,m,sizeof m-1); (void)w;
 signal(sig,SIG_DFL); raise(sig);
}
static void apps_first_sigterm_arm(void) {
 struct sigaction sa; memset(&sa,0,sizeof(sa)); sa.sa_handler=apps_first_sigterm; sigemptyset(&sa.sa_mask);
 int r=sigaction(SIGTERM,&sa,NULL); fprintf(stderr,"linux-display apps-first sigterm armed rc=%d\n",r);
}
/* lab 2 C95: RunningBoard extension launch (runningboard_stub.m). runningboardd launches an extension (an xpcservice identity:
 * PlugInKit/ExtensionKit hosts, the document picker's DocumentManagerUICore.Service, PHPicker, QuickLook) as a launchd job
 * with the request's environment and Mach services. Here the job is a hosted job like the view services (tag vs_x_*, so it
 * gets a view service's UIS endpoint, HID transport and process environment), started from its host path with the
 * XPC-service role library (FROSTLINE_XPC_SERVICE = the extension's service name, which xpc_main listens on) and the given
 * names reserved for it. One job per tag: a running one is returned as it is; one that exited is started again.
 * host_path is the executable's host path (the launcher's "//" form). Returns the pid, or <= 0. */
pthread_mutex_t linux_display_ext_spawn_lock=PTHREAD_MUTEX_INITIALIZER;
#define ext_spawn_lock linux_display_ext_spawn_lock
/* extension per host (begin)
 * iOS starts an extension once for each process that asks for it: RunningBoard's identity names the host
 * (xpcservice<com.apple.ax.MauiTTSSupport.MauiAUSP([osservice<axassetsd>:208560])>). One process for all of them dies when two begin
 * at once (MEASURED iOS 26.5, a new phone: the voice daemon listed the voices while the app spoke its first sentence, "-[_NSXPCDistantObject
 * ___nsx_pingHost:]: unrecognized selector", ten times in a row, and the app stayed silent). So an extension that draws nothing gets a
 * process for each host, up to EXT_HOSTS; what comes after that shares the first. The further ones have the tag <tag>-N, and their
 * service names carry #N in this bootstrap: who asks for a name decides which one it is, the extension itself or its host.
 * On iOS 27 one host asks for several instances of an extension, each with a number of its own: fileproviderd wants one for each domain,
 * and one that hears of another's domain ends with "Sent to wrong instance" (MEASURED 27.2, the photos a person picked). Such a process
 * serves nobody once its host has ended, and does not end by itself: the next life of fileproviderd brings new numbers, and four that
 * were left would hold every place for good. So the first of them ends when a place is needed and none is free. */
#define EXT_HOSTS 4
static int ext_slot_named(const char *name) { const char *h=strrchr(name,'#'); int k=h?atoi(h+1):1; return k>1?k:1; }
static int ext_host_ended(const struct daemon_spec *sp) { return sp->ext_host<=0||kill((pid_t)sp->ext_host,0); }
/* the place of host's own process of tag: the one it has, else the first that is free or whose host has ended (another instance stays
 * what it is), else the first whose host has ended whichever instance it is (ext_left), else the first */
static int ext_slot_for(const char *tag,long host,unsigned long long instance) {
 int at[EXT_HOSTS+1], left=0; for(int k=0;k<=EXT_HOSTS;k++)at[k]=-1;
 for(int i=0;i<daemon_count;i++) { struct daemon_spec *sp=&daemon_specs[i];
  if(ext_of_tag(sp,tag)&&sp->ext_slot>0&&sp->ext_slot<=EXT_HOSTS) {
   if(sp->ext_host==host&&sp->ext_instance==instance)return sp->ext_slot;
   at[sp->ext_slot]=i; } }
 for(int k=1;k<=EXT_HOSTS;k++) { if(at[k]<0)return k; long pid=daemon_pids[at[k]]; int ended=ext_host_ended(&daemon_specs[at[k]]);
  if(pid<=0||kill((pid_t)pid,0)||(ended&&daemon_specs[at[k]].ext_instance==instance))return k;
  if(ended&&!left)left=k; }
 return left?left:1;
}
/* whether the running process of sp is one that its ended host left and that cannot serve this instance: it ends, and a new one takes its place */
static int ext_left(const struct daemon_spec *sp,int slot,unsigned long long instance) { return slot&&ext_host_ended(sp)&&sp->ext_instance!=instance; }
/* sp's process is host's now, and that instance of it */
static void ext_take(struct daemon_spec *sp,int slot,long host,unsigned long long instance) { sp->ext_slot=slot; sp->ext_host=host; sp->ext_instance=instance; }
/* a process that runs goes on for the next host when its own has ended */
static void ext_goes_on(struct daemon_spec *sp,int slot,long host) { if(slot&&ext_host_ended(sp))ext_take(sp,slot,host,sp->ext_instance); }
/* the name asker means: with #N when it is the N-th process of an extension, or that one's host, and the name is the extension's. A host
 * of several has the endpoints of each from the answer to its launch, and a name alone says none of them. Of two extensions whose names
 * both begin it (x.preview and x.preview.nonui) it is the longer one's. */
void linux_display_job_extension_name(long asker,char *name,size_t size) {
 if(asker<=0||!name||strchr(name,'#'))return;
 int slot=0, hosted=0; size_t have=strlen(name), longest=0;
 for(int i=0;i<daemon_count;i++) { struct daemon_spec *sp=&daemon_specs[i]; size_t n=strlen(sp->xpcname);
  if(!sp->ext||!sp->ext_slot||!n||n<longest||(daemon_pids[i]!=asker&&sp->ext_host!=asker)||strncmp(name,sp->xpcname,n)||(name[n]&&name[n]!='.'))continue;
  if(n>longest) { longest=n; hosted=0; slot=0; }
  if(daemon_pids[i]==asker) { slot=sp->ext_slot; hosted=-1; }
  else if(hosted>=0) { slot=sp->ext_slot; hosted++; } }
 if(hosted<0)hosted=1;   /* its own process, whatever others that host has */
 if(hosted==1&&slot>1&&have+3<=size)snprintf(name+have,size-have,"#%d",slot);
}
int linux_display_job_extension_slot(long pid) {
 for(int i=0;i<daemon_count;i++) if(pid>0&&daemon_specs[i].ext&&daemon_pids[i]==pid)return daemon_specs[i].ext_slot;
 return 0;
}
/* extension per host (end) */
/* host: the process that asks, for an extension that gets a process of its own per host; 0 for one that keeps a single process.
 * instance: which of that host's it is, 0 for the only one. args: argc strings back to back, the extension's own arguments (iOS 27:
 * what it is; runningboard_stub.m) */
long linux_display_job_spawn_extension(const char *tag,const char *host_path,const char *names_csv,const char *xpc_name,const char *env_lines,
                                       const char *args,size_t args_len,int argc,long host,unsigned long long instance,int *reused) {
 char slot_tag[sizeof(daemon_specs[0].tag)], slot_names[2048]; int slot=0;
 if(reused)*reused=0;
 if(!tag||!*tag||!host_path||host_path[0]!='/'||!daemon_image||!daemon_prefix||daemons_stopping||strlen(tag)+4>=sizeof(daemon_specs[0].tag))return -1;
 char guest[4200]; if(snprintf(guest,sizeof(guest),"/Volumes/SystemRoot%s",host_path)>=(int)sizeof(guest)||access(guest,X_OK))return -2;
 pthread_mutex_lock(&ext_spawn_lock);
 if(host>0)slot=ext_slot_for(tag,host,instance);
 if(slot>1) {
  snprintf(slot_tag,sizeof(slot_tag),"%s-%d",tag,slot); tag=slot_tag;
  char nb[2048], *save=NULL; size_t used=0; slot_names[0]=0; snprintf(nb,sizeof(nb),"%s",names_csv?names_csv:"");
  for(char *nm=strtok_r(nb,",",&save);nm&&used<sizeof(slot_names);nm=strtok_r(NULL,",",&save))
   used+=(size_t)snprintf(slot_names+used,sizeof(slot_names)-used,"%s%s#%d",used?",":"",nm,slot);
  if(used>=sizeof(slot_names)){ pthread_mutex_unlock(&ext_spawn_lock); return -4; }
  names_csv=slot_names;
 }
 int idx=-1; for(int i=0;i<daemon_count;i++) if(daemon_specs[i].ext&&!strcmp(daemon_specs[i].tag,tag)){ idx=i; break; }
 if(idx>=0){ long cur=__atomic_load_n(&daemon_pids[idx],__ATOMIC_ACQUIRE);
   struct daemon_spec *sp=&daemon_specs[idx]; int runs=cur>0&&cur<DAEMON_DEMAND_PLACEHOLDER&&!kill((pid_t)cur,0);
   if(runs&&ext_left(sp,slot,instance)){
    fprintf(stderr,"linux-display extension-left tag=%s pid=%ld host=%ld ended\n",tag,cur,sp->ext_host);
    kill((pid_t)cur,SIGKILL); runs=0;
    for(int waited=0;waited<2000&&__atomic_load_n(&sp->live,__ATOMIC_ACQUIRE);waited+=5){ struct timespec ts={0,5*1000000L}; nanosleep(&ts,NULL); }   /* daemon_reaper */
   }
   if(runs){ ext_goes_on(sp,slot,host); pthread_mutex_unlock(&ext_spawn_lock); if(reused)*reused=1; return cur; } }
 if(idx<0){
  if(daemon_count>=MAX_DAEMONS){ pthread_mutex_unlock(&ext_spawn_lock); fprintf(stderr,"linux-display extension-spawn tag=%s refused=full\n",tag); return -3; }
  idx=daemon_count; struct daemon_spec *sp=&daemon_specs[idx]; memset(sp,0,sizeof(*sp));
  snprintf(sp->tag,sizeof(sp->tag),"%s",tag);
  if(daemon_text(&sp->prog,"/%s",host_path)||daemon_text(&sp->ppath,"%s",host_path)||daemon_text(&sp->plist,"=%s",names_csv?names_csv:"")||
     daemon_text(&sp->d_out,"%s/frames/%s.stdout",daemon_prefix,tag)||daemon_text(&sp->d_err,"%s/frames/%s.stderr",daemon_prefix,tag)||
     daemon_text(&daemon_status_paths[idx],"%s/frames/%s-status.txt",daemon_prefix,tag)){
   pthread_mutex_unlock(&ext_spawn_lock); return -4; }
  sp->dargv[0]=(char *)daemon_image; sp->dargv[1]=(char *)sp->ppath; sp->dargv[2]=NULL;
  sp->ext=1; snprintf(sp->xpcname,sizeof(sp->xpcname),"%s",xpc_name?xpc_name:"");
  daemon_pids[idx]=0; __atomic_store_n(&daemon_count,daemon_count+1,__ATOMIC_RELEASE);
 }
 struct daemon_spec *sp=&daemon_specs[idx];
 ext_take(sp,slot,host,instance);
 long old=__atomic_load_n(&daemon_pids[idx],__ATOMIC_ACQUIRE);
 if(old>0&&old<DAEMON_DEMAND_PLACEHOLDER){ linux_display_job_reclaim(old,0,0); __atomic_store_n(&daemon_pids[idx],0,__ATOMIC_RELEASE); } else old=sp->prev_pid;   /* reaped already: its names were reclaimed */
 /* each start writes its own output (the reaper of the previous one may still be running) */
 sp->relaunches++;
 if(daemon_text(&sp->d_out,"%s/frames/%s.%d.stdout",daemon_prefix,tag,sp->relaunches)||daemon_text(&sp->d_err,"%s/frames/%s.%d.stderr",daemon_prefix,tag,sp->relaunches)||
    daemon_text(&daemon_status_paths[idx],"%s/frames/%s.%d-status.txt",daemon_prefix,tag,sp->relaunches)){
   pthread_mutex_unlock(&ext_spawn_lock); return -4; }
 snprintf(sp->extenv,sizeof(sp->extenv),"%s",env_lines?env_lines:"");
 if(daemon_store_options(sp,args,args_len,argc,NULL)){ daemon_store_options(sp,NULL,0,0,NULL); fprintf(stderr,"linux-display extension-arguments tag=%s refused=%d bytes=%zu\n",tag,argc,args_len); }
 if(names_csv&&*names_csv)fprintf(stderr,"linux-display extension-names tag=%s names=%s count=%d\n",tag,names_csv,reserve_names(names_csv,0));
 sp->state=0;
 long pid=daemon_spawn(idx);
 { extern int linux_display_job_transfer(long,long); if(pid>0&&old>0)linux_display_job_transfer(old,pid); }
 pthread_mutex_unlock(&ext_spawn_lock);
 fprintf(stderr,"linux-display extension-spawn tag=%s idx=%d pid=%ld service=%s\n",tag,idx,pid,sp->xpcname);
 return pid;
}
/* Services of iOS, by name.
 * An app may ask for any of the runtime's own services. DisplayHost knows them from a table on the disk (service_table.h) that it opens when a
 * name is asked for that nobody here serves. The job that has the name joins the phone's jobs then, as launchd would have it from the start: its
 * names are reserved, the first message to one starts the program, a crash has the bound of every other job and a service with nothing to do ends.
 * What must not start is in the table too, with the reason, and the app's question is told in one line of the log (linux_display_service_missing).
 * LINUX_DISPLAY_SERVICE_TABLE=<file, as the guest sees it>, LINUX_DISPLAY_SERVICE_ROOT=<the runtime's root folder on the host>,
 * LINUX_DISPLAY_SERVICE_TRY=<label,...|all>: those start although the table says no (a trial). Only the process that serves the app has them. */
#include <sys/mman.h>
#include <sys/stat.h>
#include "service_table.h"
extern int linux_display_name_served(const char *);   /* display.c */
static struct service_table services;
static int service_table_load(void) {
 const char *path=getenv("LINUX_DISPLAY_SERVICE_TABLE"); struct stat st; int open_ok=0,fd=!device_host&&path&&*path?open(path,O_RDONLY|O_CLOEXEC):-1;
 if(fd<0){ if(!device_host&&path&&*path)fprintf(stderr,"linux-display service-table refused=open errno=%d path=%s\n",errno,path); return 0; }
 void *text=!fstat(fd,&st)&&st.st_size>0&&st.st_size<16*1024*1024?mmap(NULL,(size_t)st.st_size,PROT_READ,MAP_PRIVATE,fd,0):MAP_FAILED;
 close(fd);
 if(text!=MAP_FAILED&&!service_table_open(&services,text,(size_t)st.st_size))open_ok=1;
 fprintf(stderr,"linux-display service-table open=%d bytes=%lld\n",open_ok,(long long)st.st_size);
 return open_ok;
}
static int services_open(void) {
 /* the registry thread comes here, and the threads that ask the device host for a name (display.c registry_forward_main).
  * 0: not looked at yet, 1: open, -1: this phone has no table */
 static int state; static pthread_mutex_t once=PTHREAD_MUTEX_INITIALIZER;
 int known=__atomic_load_n(&state,__ATOMIC_ACQUIRE); if(known)return known>0;
 pthread_mutex_lock(&once);
 if(!state)__atomic_store_n(&state,service_table_load()?1:-1,__ATOMIC_RELEASE);
 known=state; pthread_mutex_unlock(&once);
 return known>0;
}
/* this launch hosts the job already, here or in the device host: by its label, or by its tag (trustd, securityd and others came without a label) */
static int service_hosted(const char *label,const char *tag) {
 size_t ll=strlen(label),tl=strlen(tag);
 for(const char *q=getenv("LINUX_DISPLAY_JOB_LABELS");q&&*q;){ const char *e=strchr(q,','); size_t n=e?(size_t)(e-q):strlen(q); const char *eq=memchr(q,'=',n);
  if(eq&&n-(size_t)(eq-q)-1==ll&&!strncmp(eq+1,label,ll))return 1;
  q=e?e+1:NULL; }
 for(const char *q=getenv("LINUX_DISPLAY_DAEMONS");q&&*q;){ const char *e=strchr(q,':'),*end=e?e:q+strlen(q),*a=memchr(q,'|',(size_t)(end-q)),*b=a?memchr(a+1,'|',(size_t)(end-a-1)):NULL;
  if(b&&(size_t)(end-b-1)>=tl&&!strncmp(b+1,tag,tl)&&(b+1+tl==end||b[1+tl]=='|'))return 1;
  q=e?e+1:NULL; }
 return 0;
}
/* 1: this job of the table starts for WHO (asked_for_app); 0: it does not, and why is in its line (a: not for a service that does without it; o: the
 * launch decides about it; m: no program) */
static int service_starts(const struct service_job *job,const char *label,int who) {
 const char *tries=getenv("LINUX_DISPLAY_SERVICE_TRY"); char state=job->field[SVC_KIND][1];
 return state=='s'||(state=='a'&&who!=3)||(state!='m'&&(tag_listed(tries,label)||(state!='o'&&tag_listed(tries,"all"))));
}
/* The app asked for NAME and nobody answers to it, here or in the device host: said once, at its first question, for look and for logs. What a
 * service of iOS asks that the app started is said in the runtime's own lines alone: nobody who wrote the app can do anything with it.
 * Nothing for a name that starts nothing (every app asks for some of them) and for what the phone's own programs ask. */
void linux_display_service_missing(const char *name,long sender,int (*chain)(long,long *,int)) {
 static unsigned long long said[256]; static int said_n; static pthread_mutex_t telling=PTHREAD_MUTEX_INITIALIZER; unsigned long long h=1469598103934665603ULL;
 struct service_job job; int quiet=0; char label[256]="-",reached[160]="-",why[256]="-";
 if(!services_for_app()||!services_open())return;
 const char *line=service_table_find(&services,name,&quiet);
 if(quiet)return;   /* before the asker's parents are read: every program asks for one of these with each line it logs */
 for(const char *p=name;*p;p++)h=(h^(unsigned char)*p)*1099511628211ULL;
 int who=asked_for_app(sender,chain); if(!who)return;
 h^=(unsigned)who; pthread_mutex_lock(&telling);
 int told=0; for(int i=0;i<said_n&&!told;i++)told=said[i]==h;
 /* A program that makes its names up (a new number behind each) would fill the log, which `look` reads: after 256 nothing more is told. What services
  * ask takes at most half of them, so that the app's own names are heard. */
 if(!told&&!(told=said_n>=(who==1?256:128)))said[said_n++]=h;
 int full=!told&&said_n==256; pthread_mutex_unlock(&telling);
 if(told)return;
 if(full)fprintf(stderr,"linux-display service-missing-full names=256 (what is asked for in vain from here on is not told)\n");
 /* a name with an app's own behind it (com.apple.metal.simulator.<app>): what the table says of the part before, if that is nothing to tell */
 if(!line&&strlen(name)<sizeof(label)){ snprintf(label,sizeof(label),"%s",name);
  for(char *dot=strrchr(label,'.');dot&&!quiet;dot=strrchr(label,'.')){ *dot=0; service_table_find(&services,label,&quiet); }
  if(quiet)return;
  snprintf(label,sizeof(label),"-"); }
 if(line&&(service_job_read(&services,line,&job)||service_field(&job,SVC_LABEL,label,sizeof(label))))return;
 if(line&&job.field[SVC_KIND][1]!='m'&&(strchr("eo",job.field[SVC_KIND][1])||service_starts(&job,label,who)))return;
 if(line&&job.bytes[SVC_REACHED])service_field(&job,SVC_REACHED,reached,sizeof(reached));
 if(line&&job.bytes[SVC_WHY])service_field(&job,SVC_WHY,why,sizeof(why));
 fprintf(stderr,"linux-display service-%s name=%s sender=%ld asker=%s label=%s reached=\"%s\" why=\"%s\"\n",line?"refused":"unknown",name,sender,who==1?"app":"service",label,reached,why);
 if(who!=1||strncmp(name,"com.apple.",10))return;   /* a name of the app's own: whoever wrote it knows it */
 /* the same for whoever reads the app's log: `frostline logs --native` shows a line that does not begin like the runtime's own */
 if(line)fprintf(stderr,"Frostline: the app asked iOS for %s%s%s%s, which does not run on this phone: %s. What needs it ends with the framework's own error.\n",
                 name,job.bytes[SVC_REACHED]?" (":"",job.bytes[SVC_REACHED]?reached:"",job.bytes[SVC_REACHED]?")":"",why);
 else fprintf(stderr,"Frostline: the app asked iOS for %s, and this iOS has no service of that name. What needs it ends with the framework's own error.\n",name);
}
/* a service that should have joined and could not. Its name stays one that nobody has, so whoever asks without a pause comes here each time: 64 are told */
static int service_failed(const char *name,const char *label,const char *reason,int number) {
 static int told; if(told<64){ told++; fprintf(stderr,"linux-display service-failed name=%s label=%s reason=%s number=%d\n",name,label,reason,number); }
 return 0;
}
/* NAME was looked up and nobody has it. 1: the service of iOS that has it is one of the phone's jobs from now on, and waits for its first message. */
int linux_display_service_take_in(const char *name,long sender,int (*chain)(long,long *,int)) {
 struct service_job job; int quiet=0,who; char label[256],tag[128],program[1024],names[JOB_NAMES_BYTES],arguments[2048],envs[2048],guest[4200];
 const char *root=getenv("LINUX_DISPLAY_SERVICE_ROOT");
 if(!root||!*root||!daemon_image||!daemon_prefix||daemons_stopping||!services_for_app()||!services_open())return 0;
 const char *line=service_table_find(&services,name,&quiet);
 if(!line||service_job_read(&services,line,&job)||service_field(&job,SVC_LABEL,label,sizeof(label))||service_field(&job,SVC_TAG,tag,sizeof(tag)-4)||service_hosted(label,tag))return 0;
 for(int i=0;i<daemon_count;i++)if(daemon_specs[i].service&&!strcmp(daemon_specs[i].label,label))return 0;   /* it is here, and this name of its list belongs to somebody else */
 if(quiet||!(who=asked_for_app(sender,chain))||!service_starts(&job,label,who))return 0;
 if(service_field(&job,SVC_PROGRAM,program,sizeof(program))||service_field(&job,SVC_NAMES,names,sizeof(names))||service_field(&job,SVC_ARGUMENTS,arguments,sizeof(arguments))||
    service_field(&job,SVC_ENV,envs,sizeof(envs))||snprintf(guest,sizeof(guest),"/Volumes/SystemRoot%s%s",root,program)>=(int)sizeof(guest)||access(guest,X_OK)){
  return service_failed(name,label,"program",errno); }
 pthread_mutex_lock(&ext_spawn_lock);   /* an extension may join the table at the same moment */
 int idx=daemon_count; struct daemon_spec *sp=&daemon_specs[idx];
 if(idx>=MAX_DAEMONS){ pthread_mutex_unlock(&ext_spawn_lock); return service_failed(name,label,"full",MAX_DAEMONS); }
 for(int more=2,again=1;again&&more<100;more++){ again=0; for(int i=0;i<idx&&!again;i++)again=!strcmp(daemon_specs[i].tag,tag);
  if(again){ service_field(&job,SVC_TAG,tag,sizeof(tag)-4); size_t n=strlen(tag); snprintf(tag+n,sizeof(tag)-n,"_%d",more); } }
 memset(sp,0,sizeof(*sp)); snprintf(sp->tag,sizeof(sp->tag),"%s",tag);
 char mine[JOB_NAMES_BYTES+1]="=",still[JOB_NAMES_BYTES]="",*save=NULL; size_t used=1,su=0; int kept=0; long placeholder=DAEMON_DEMAND_PLACEHOLDER+idx;
 for(char *nm=strtok_r(names,",",&save);nm;nm=strtok_r(NULL,",",&save)) {   /* a name that somebody serves stays his */
  int q=0; if(linux_display_name_served(nm)||linux_display_reserve_service(nm))continue;
  linux_display_reserve_owner(nm,placeholder);
  used+=(size_t)snprintf(mine+used,sizeof(mine)-used,"%s%s",kept++?",":"",nm);
  if(service_table_find(&services,nm,&q)&&q)su+=(size_t)snprintf(still+su,sizeof(still)-su,"%s%s",su?",":"",nm); }
 char *args=strdup(arguments); int dn=2;
 if(!kept||!args||daemon_text(&sp->label,"%s",label)||daemon_text(&sp->jobenv,"%s",envs)||daemon_text(&sp->quiet,"%s",still)||daemon_text(&sp->prog,"/%s%s",root,program)||
    daemon_text(&sp->ppath,"%s%s",root,program)||daemon_text(&sp->plist,"%s",mine)||daemon_text(&sp->d_out,"%s/frames/%s.stdout",daemon_prefix,tag)||
    daemon_text(&sp->d_err,"%s/frames/%s.stderr",daemon_prefix,tag)||daemon_text(&daemon_status_paths[idx],"%s/frames/%s-status.txt",daemon_prefix,tag)){
  pthread_mutex_unlock(&ext_spawn_lock); free(args); return service_failed(name,label,"names-or-memory",kept); }
 sp->dargv[0]=(char *)daemon_image; sp->dargv[1]=(char *)sp->ppath;
 for(char *a=*args?args:NULL;a&&dn<11;){ char *next=strchr(a,'|'); if(next)*next++=0; sp->dargv[dn++]=a; a=next; }
 sp->service=job.field[SVC_KIND][0]; sp->may_end=job.field[SVC_KIND][2]=='i'; sp->for_app=job.field[SVC_KIND][1]=='a'; sp->online=job.field[SVC_KIND][3]=='w'; sp->without=job.field[SVC_KIND][4]=='o'; sp->by_app=who==1; sp->relaunch=1; sp->on_demand=1; sp->state=1;
 daemon_pids[idx]=placeholder; __atomic_store_n(&daemon_count,idx+1,__ATOMIC_RELEASE);
 linux_display_job_reclaim(placeholder,0,1);   /* its names are marked: the first message starts it */
 pthread_mutex_unlock(&ext_spawn_lock);
 fprintf(stderr,"linux-display service-joined name=%s sender=%ld label=%s tag=%s names=%d idx=%d\n",name,sender,label,tag,kept,idx);
 return 1;
}
/* The app said by its Info.plist that it uses the service of iOS that has a name, and its first picture is up (linux-ui-observer/early_services.h): it
 * looks "dev.frostline.declared.<name>" up. The service starts now, so that the app's first question finds it running as on an iPhone, and stays
 * for five minutes without a question instead of half a minute: a person reads the app's first pages before the app comes to it. 1: NAME was
 * such a word, and nobody has it for whoever asks. */
int linux_display_service_declared(const char *name,long sender,int (*chain)(long,long *,int)) {
 static const char word[]="dev.frostline.declared."; int idx=-1;
 if(strncmp(name,word,sizeof(word)-1))return 0;
 name+=sizeof(word)-1;
 if(!services_for_app()||asked_for_app(sender,chain)!=1)return 1;
 linux_display_service_take_in(name,sender,chain);
 for(int i=0;i<daemon_count&&idx<0;i++){ const struct daemon_spec *sp=&daemon_specs[i]; if(sp->service&&sp->plist&&sp->plist[0]=='='&&tag_listed(sp->plist+1,name))idx=i; }
 if(idx>=0){ daemon_specs[idx].declared=1; daemon_prewarm_start(idx,0); }
 fprintf(stderr,"linux-display service-declared name=%s sender=%ld label=%s\n",name,sender,idx<0?"-":daemon_specs[idx].label);
 return 1;
}
/* whether pid is a running service that an app's question brought (display.c: one that asks a refused name without a pause waits for its answers) */
int linux_display_job_is_service(long pid) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return 0;
 for(int i=0;i<daemon_count;i++)if(daemon_pids[i]==pid)return daemon_specs[i].service!=0;
 return 0;
}
/* lab 2 C95: the running extension job whose service name is a dotted prefix of name (its sub-services: <service>.viewservice,
 * <service>.apple-extension-service ...), or 0. launchd registers a job's Mach services before it runs, so a client's lookup that
 * comes before the job's check-in queues on the name instead of failing. */
long linux_display_job_extension_for_name(const char *name) {
 if(!name)return 0;
 int slot=ext_slot_named(name);
 for(int i=0;i<daemon_count;i++){ struct daemon_spec *sp=&daemon_specs[i]; size_t n=strlen(sp->xpcname);
  if(sp->ext&&n&&(sp->ext_slot>1?sp->ext_slot:1)==slot&&!strncmp(name,sp->xpcname,n)&&name[n]=='.'&&daemon_pids[i]>0&&daemon_pids[i]<DAEMON_DEMAND_PLACEHOLDER)return daemon_pids[i]; }
 return 0;
}
/* lab 2 C95: whether pid is a running extension job */
int linux_display_job_is_extension(long pid) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return 0;
 for(int i=0;i<daemon_count;i++) if(daemon_specs[i].ext&&daemon_pids[i]==pid)return 1;
 return 0;
}
/* A keyboard extension job: the runningboard stub marks it from its bundle's extension point, the view-service HID router reads
 * it (another thread, so the flag is atomic). The slot is the executable's (its tag), so a respawn keeps the mark. */
void linux_display_job_set_keyboard(long pid) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return;
 for(int i=0;i<daemon_count;i++) if(daemon_specs[i].ext&&daemon_pids[i]==pid)__atomic_store_n(&daemon_specs[i].keyboard,1,__ATOMIC_RELEASE);
}
int linux_display_job_is_keyboard(long pid) {
 if(pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER)return 0;
 for(int i=0;i<daemon_count;i++) if(daemon_specs[i].ext&&daemon_pids[i]==pid)return __atomic_load_n(&daemon_specs[i].keyboard,__ATOMIC_ACQUIRE);
 return 0;
}
/* lab 2 C73: "tag@ui" entries start once the app's first UI is up (the UI observer touches /frames/frostline-ui-ready at its
 * ui-ready milestone; 60 s at most). Daemons that a device keeps running (sharingd, lsd) are warm for the app's first share or
 * LaunchServices call without competing with its launch. */
static struct daemon_prewarm daemon_prewarm_ui[MAX_DAEMONS]; static int daemon_prewarm_ui_n;
static void *daemon_prewarm_ui_main(void *unused) {
 (void)unused;
 int waited=0; while(waited<60000&&access("/frames/frostline-ui-ready",F_OK)&&!daemons_stopping){ usleep(100000); waited+=100; }
 fprintf(stderr,"linux-display job-prewarm-ui waited_ms=%d ready=%d jobs=%d\n",waited,!access("/frames/frostline-ui-ready",F_OK),daemon_prewarm_ui_n);
 for(int i=0;i<daemon_prewarm_ui_n&&!daemons_stopping;i++)daemon_prewarm_start(daemon_prewarm_ui[i].idx,0);
 return NULL;
}
/* Parse once, after the jobs are armed: "@0" entries start now, "@+N" entries wait for daemon_prewarm_app_launch(). */
static void daemon_prewarm_arm(void) {
 const char *pw=getenv("LINUX_DISPLAY_JOB_PREWARM"); if(!pw||!*pw)return;
 for(const char *q=pw;q&&*q;){ const char *e=strchr(q,','); size_t n=e?(size_t)(e-q):strlen(q); char ent[96];
  if(n&&n<sizeof(ent)){ memcpy(ent,q,n); ent[n]=0; char *at=strchr(ent,'@'); int after=0,ms=0;
   if(at){ *at++=0; if(!strcmp(at,"ui"))after=2; else { if(*at=='+'){after=1;at++;} ms=atoi(at); if(ms<0||ms>600000)ms=0; } }
   int found=0;
   for(int i=0;i<daemon_count;i++) if(!strcmp(daemon_specs[i].tag,ent)&&daemon_pids[i]>=DAEMON_DEMAND_PLACEHOLDER) {
    found=1;
    if(after==2){ if(daemon_prewarm_ui_n<MAX_DAEMONS)daemon_prewarm_ui[daemon_prewarm_ui_n++]=(struct daemon_prewarm){i,0}; }   /* lab 2 C73 */
    else if(after){ if(daemon_prewarm_after_n<MAX_DAEMONS)daemon_prewarm_after[daemon_prewarm_after_n++]=(struct daemon_prewarm){i,ms}; }
    else daemon_prewarm_start(i,ms); }
   fprintf(stderr,"linux-display job-prewarm-armed tag=%s when=%s%d found=%d\n",ent,after==2?"ui+":after?"app+":"arm+",ms,found); }
  q=e?e+1:NULL; }
 if(daemon_prewarm_ui_n){ pthread_t th; if(!pthread_create(&th,NULL,daemon_prewarm_ui_main,NULL))pthread_detach(th); }   /* lab 2 C73 */
}
static void daemon_prewarm_app_launch(void) {
 for(int i=0;i<daemon_prewarm_after_n;i++)daemon_prewarm_start(daemon_prewarm_after[i].idx,daemon_prewarm_after[i].delay_ms);
}
/* job_idle.h: launchd's idle exit for the Metal daemons. Every JIDLE_POLL_S this samples the CPU time of each running job that
 * has an idle time (a hosted daemon with the Indium layer, relaunched on demand); one whose CPU time stood still that long is
 * stopped as a RunningBoard terminate stops an application (marked terminating, SIGKILL), so the reaper idles it (state 1)
 * and returns its names to the demand path: the next lookup starts it again. Nothing runs while no such job was spawned. */
static void *daemon_idle_main(void *arg) {
 (void)arg; static struct jidle st[MAX_DAEMONS];
 while(!daemons_stopping) {
  sleep(JIDLE_POLL_S);
  unsigned long long now=daemon_mono_ms();
  for(int i=0;i<daemon_count&&!daemons_stopping;i++) {
   struct daemon_spec *sp=&daemon_specs[i]; long pid=__atomic_load_n(&daemon_pids[i],__ATOMIC_ACQUIRE);
   unsigned long long inst=__atomic_load_n(&sp->instance,__ATOMIC_ACQUIRE), ticks=0;
   if(!sp->idle_exit_s||!sp->relaunch||pid<=0||pid>=DAEMON_DEMAND_PLACEHOLDER||!__atomic_load_n(&sp->live,__ATOMIC_ACQUIRE)
      ||__atomic_load_n(&sp->state,__ATOMIC_ACQUIRE)!=0||__atomic_load_n(&sp->terminating,__ATOMIC_ACQUIRE)
      ||st[i].instance!=inst||jidle_ticks("/Volumes/SystemRoot/proc",pid,&ticks)){ st[i].instance=inst; st[i].since_ms=0; continue; }
   if(!jidle_step(&st[i],ticks,now,sp->idle_exit_s))continue;
   st[i].since_ms=0;
   __atomic_store_n(&sp->terminating,1,__ATOMIC_RELEASE);
   if(__atomic_load_n(&sp->instance,__ATOMIC_ACQUIRE)!=inst||!__atomic_load_n(&sp->live,__ATOMIC_ACQUIRE)||kill((pid_t)pid,SIGKILL)){
    __atomic_store_n(&sp->terminating,0,__ATOMIC_RELEASE); continue; }
   fprintf(stderr,"linux-display job-idle-exit tag=%s idx=%d pid=%ld idle_s=%d\n",sp->tag,i,pid,sp->idle_exit_s); }
 }
 return NULL;
}
static void daemon_idle_start(void) {
 static int started;
 if(__atomic_exchange_n(&started,1,__ATOMIC_ACQ_REL))return;
 pthread_t th; int pr=pthread_create(&th,NULL,daemon_idle_main,NULL);
 if(!pr)pthread_detach(th); else __atomic_store_n(&started,0,__ATOMIC_RELEASE);
 fprintf(stderr,"linux-display job-idle-watch pthread_create=%d poll_s=%d\n",pr,JIDLE_POLL_S);
}
static void *daemon_reaper(void *arg) {
 long idx=(long)arg; pid_t pid=(pid_t)daemon_pids[idx];
 unsigned long long reaped_instance=__atomic_load_n(&daemon_specs[idx].instance,__ATOMIC_ACQUIRE);   /* review of #1137 */
 int status=0;
 pid_t w=waitpid(pid,&status,0);
 if(__atomic_load_n(&daemon_specs[idx].instance,__ATOMIC_ACQUIRE)==reaped_instance)__atomic_store_n(&daemon_specs[idx].live,0,__ATOMIC_RELEASE);   /* gone: its pid names nothing */
 const char *said=__atomic_load_n(&daemon_status_paths[idx],__ATOMIC_ACQUIRE);
 int fd=said?open(said,O_WRONLY|O_CREAT|O_EXCL,0600):-1;
 if(fd<0&&said){ char alt[4200]; snprintf(alt,sizeof(alt),"%s.%d",said,(int)pid); fd=open(alt,O_WRONLY|O_CREAT|O_EXCL,0600); }
 if(fd>=0){dprintf(fd,"pid=%d waited=%d exit=%d signaled=%d signal=%d code=%d\n",(int)pid,(int)w,
  WIFEXITED(status)?WEXITSTATUS(status):-1,WIFSIGNALED(status),WIFSIGNALED(status)?WTERMSIG(status):0,
  WIFEXITED(status)?WEXITSTATUS(status):-1);close(fd);}
 fprintf(stderr,"linux-display daemon-reaped idx=%ld waited=%d status=%x\n",idx,(int)w,status);
 /* lab 2 C154: runningboardd tells its observers when a process dies (XCTest waits for the target's not-running state) */
 /* canon4.33: looked up at run time, not linked: the norbstub variant links DisplayHost without runningboard_stub.m, and ld64
  * refuses an undefined weak reference that no linked image defines (MEASURED #274 PR gate: norbstub display-link failed) */
 { static int (*rb_exited)(long); static int rb_looked;
   if(!__atomic_load_n(&rb_looked,__ATOMIC_ACQUIRE)){rb_exited=(int(*)(long))dlsym(RTLD_DEFAULT,"cv_runningboard_process_exited");__atomic_store_n(&rb_looked,1,__ATOMIC_RELEASE);}
   if(w==pid&&rb_exited&&daemon_tag_is_top_app(daemon_specs[idx].tag))rb_exited((long)pid); }
 struct daemon_spec *sp=&daemon_specs[idx];
 if(sp->relaunch&&!daemons_stopping&&w==pid) {
  int crashed=!WIFEXITED(status)||WEXITSTATUS(status)!=0;
  /* lab 2 C154: killed by a RunningBoard terminate request (XCUIApplication.terminate): an orderly stop, never relaunched by
   * the crash path; the job idles until its next open request */
  int terminated=__atomic_load_n(&sp->terminating,__ATOMIC_ACQUIRE);
  if(terminated)crashed=0;
  /* lab 2 C74: launchd-like crash-loop bound. A crash relaunches the job (throttled) up to DAEMON_RELAUNCH_MAX consecutive
   * crashes; a job that stayed up DAEMON_CRASH_RESET_S, or exited cleanly, starts over. A crash loop fails the job's names
   * (queued callers get their error), then they answer 124 for DAEMON_CRASH_COOLDOWN_S and the next lookup starts the job
   * again; after DAEMON_CRASH_LOOPS_MAX loops they answer 124 for the rest of the launch. */
  struct daemon_end end=daemon_end_of(crashed,daemon_mono_s()-sp->started,sp->on_demand&&!daemon_tag_is_top_app(sp->tag),&sp->crashes,&sp->late_crashes);
  int loop=end.loop,demand=end.demand;
  if(crashed&&!loop)linux_display_job_drain_orphans((long)pid);   /* callers waiting on a name it never checked in */
  linux_display_job_reclaim((long)pid,2000,demand);
  int left=!crashed&&!terminated&&sp->on_demand?linux_display_job_waiting((long)pid):0;
  if(!crashed&&daemon_left_it(left,&sp->unserved))loop=1;
  if(loop) {
   sp->loops++; sp->crashes=0;
   int cool=sp->loops>=DAEMON_CRASH_LOOPS_MAX?-1:DAEMON_CRASH_COOLDOWN_S;
   sp->state=1;
   int k=linux_display_job_fail((long)pid,cool);
   fprintf(stderr,"linux-display job-crash-loop tag=%s idx=%ld loops=%d names_failed=%d cooldown_s=%d status=%x\n",sp->tag,idx,sp->loops,k,cool,status);
   service_given_up(sp,crashed?"ended with an error again and again":"ended again and again without an answer");
  } else if(!demand) {
   unsigned throttled=daemon_relaunch_throttle(sp);
   if(!daemons_stopping&&daemon_tag_is_top_app(sp->tag)){ sp->state=1;   /* lab 2 C154: an application is started by its next open request, never behind the test's back */
    fprintf(stderr,"linux-display job-idle tag=%s idx=%ld reason=application-crash status=%x\n",sp->tag,idx,status); }
   else if(!daemons_stopping){ sp->relaunches++; long np=daemon_start((int)idx);
    fprintf(stderr,"linux-display job-relaunch tag=%s idx=%ld pid=%ld relaunches=%d reason=crash status=%x throttled_ms=%u\n",sp->tag,idx,np,sp->relaunches,status,throttled); }
  } else { if(left)daemon_relaunch_throttle(sp);
   sp->state=1; fprintf(stderr,"linux-display job-idle tag=%s idx=%ld relaunches=%d status=%x left=%d (next message launches it)\n",sp->tag,idx,sp->relaunches,status,left);
   linux_display_job_demand_arm((long)pid); }   /* idle first: a message already queued starts it at once */
  if(terminated)__atomic_store_n(&sp->terminating,0,__ATOMIC_RELEASE);   /* lab 2 C154: idle (state 1) before the terminate returns */
 } else if(!sp->relaunch&&!daemons_stopping&&w==pid) {
  /* lab 2 C74: a daemon without launchd semantics is never started again: its names fail for the rest of the launch instead of
   * staying reserved for nobody (a name it never checked in kept every caller waiting). */
  if(sp->ext) {   /* lab 2 C95: an extension is launched again by its next launch request (its names stay, with fresh rights) */
   extern pthread_mutex_t linux_display_ext_spawn_lock;
   pthread_mutex_lock(&linux_display_ext_spawn_lock);
   int current=__atomic_load_n(&daemon_pids[idx],__ATOMIC_ACQUIRE)==(long)pid;
   if(current){ linux_display_job_reclaim((long)pid,0,0); sp->prev_pid=(long)pid; __atomic_store_n(&daemon_pids[idx],0,__ATOMIC_RELEASE); sp->state=1; }
   pthread_mutex_unlock(&linux_display_ext_spawn_lock);
   fprintf(stderr,"linux-display extension-gone tag=%s idx=%ld pid=%d current=%d status=%x\n",sp->tag,idx,(int)pid,current,status);
  } else {
  int k=linux_display_job_fail((long)pid,-1);
  fprintf(stderr,"linux-display job-gone tag=%s idx=%ld names_failed=%d status=%x\n",sp->tag,idx,k,status);
  }
 }
 return NULL;
}
/* canon4.7 (P72): every complete stderr line this process writes through stdio that starts with "linux-display "
 * gets " mono_us=N" (CLOCK_MONOTONIC) before its newline, so the doctor can time DisplayHost/FrontBoard host lines.
 * Lines are assembled under a lock and written with one write(2); a writer that cannot take the lock quickly (a
 * raw clone child, a signal path) writes its bytes through unchanged. FROSTLINE_LD_MONO=0 keeps the old stream.
 * A lone "\n" waits for the line after it, so a receipt's leading newline (linux_child.c) and the receipt go out in one
 * write(2) and no guest write lands between them; the stamp then looks past that newline. */
static int ld_stamp_lock;
static char ld_stamp_line[4096];
static size_t ld_stamp_len;
static unsigned long long ld_mono_us(void) {
 struct timespec ts;clock_gettime(CLOCK_MONOTONIC,&ts);
 return (unsigned long long)ts.tv_sec*1000000ull+(unsigned long long)ts.tv_nsec/1000ull;
}
static void ld_stamp_flush(void) {
 if(!ld_stamp_len)return;
 size_t at=ld_stamp_len>1&&ld_stamp_line[0]=='\n';
 if(ld_stamp_line[ld_stamp_len-1]=='\n'&&ld_stamp_len>=at+14&&!memcmp(ld_stamp_line+at,"linux-display ",14)&&ld_stamp_len+40<sizeof(ld_stamp_line)) {
  ld_stamp_len--;
  ld_stamp_len+=(size_t)snprintf(ld_stamp_line+ld_stamp_len,sizeof(ld_stamp_line)-ld_stamp_len," mono_us=%llu\n",ld_mono_us());
 }
 (void)write(2,ld_stamp_line,ld_stamp_len);ld_stamp_len=0;
}
static int ld_stamp_write(void *cookie,const char *buf,int n) {
 (void)cookie;
 int spins=0;
 while(__atomic_exchange_n(&ld_stamp_lock,1,__ATOMIC_ACQUIRE)) {
  if(++spins>100000) {(void)write(2,buf,(size_t)n);return n;}
 }
 for(int i=0;i<n;i++) {
  ld_stamp_line[ld_stamp_len++]=buf[i];
  if((buf[i]=='\n'&&ld_stamp_len>1)||ld_stamp_len==sizeof(ld_stamp_line)-48)ld_stamp_flush();
 }
 __atomic_store_n(&ld_stamp_lock,0,__ATOMIC_RELEASE);
 return n;
}
static void ld_stamp_atexit(void) {
 while(__atomic_exchange_n(&ld_stamp_lock,1,__ATOMIC_ACQUIRE));
 ld_stamp_flush();
 __atomic_store_n(&ld_stamp_lock,0,__ATOMIC_RELEASE);
}
static void ld_stamp_init(void) {
 const char *v=getenv("FROSTLINE_LD_MONO");
 if(v&&v[0]=='0')return;
 FILE *f=funopen(NULL,NULL,ld_stamp_write,NULL,NULL);
 if(!f)return;
 setvbuf(f,NULL,_IONBF,0);
 stderr=f;
 atexit(ld_stamp_atexit);
}

/* lab 4 L4-0056: the child-preparation steps of main(), unchanged, as functions so the early-children flow below can
 * run them before linux_display_start(). Each returns main()'s exit code for its failure, or 0. */

static int child_service_environment(void) {
#ifdef ARM_UIS_INITIALIZATION
 /* This is the real child's bundle/service name, not a provider identity.
  * BoardServices' owned anonymous domain is initialized before installing the
  * unchanged app input for its ordinary exec. Remove the provider-only key. */
 const char *child_service=device_host?NULL:getenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME");   /* lab 2 C55: the generation sets it */
 if(child_service) {
  if(!*child_service||strlen(child_service)>255||setenv("XPC_SERVICE_NAME",child_service,1)||
     unsetenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME"))return 7;
 }
#endif
 return 0;
}
static int mldr_environment(char **argv) {
 if(setenv("__mldr_sockpath",argv[3],1)||setenv("__mldr_vchroot",argv[4],1)||
    setenv("__mldr_host_profile","experimental-darwin23",1)||
    setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1))return 4;
 return 0;
}
static int spawn_daemons(char **argv) {
 {
  const char *list=getenv("LINUX_DISPLAY_DAEMONS");
  /* lab 2 C104: launchd's SecureSocketWithKey exports each declared socket's path in the named variable to the jobs it starts
   * (display.c launchd_socket_fd binds it on the job's first launch_activate_socket).
   * The folder's name is short: the kernel binds the path on the host, below the device's prefix, in 107 bytes, and the longest name of
   * testmanagerd's sockets has 44. With 20 bytes here that one was refused (ENAMETOOLONG): iOS 26.5's testmanagerd never
   * asks for it, iOS 27.2's does and ends at once, so no UI test began there (MEASURED). */
  { const char *sl=getenv("LINUX_DISPLAY_JOB_SOCKETS"); char sdir[256]="";
    if(sl&&*sl){ static const char *bases[]={"/private/tmp","/tmp","/Users/runner/tmp"}; mkdir("/private",0755); mkdir("/private/tmp",01777);
      for(unsigned b=0;b<sizeof(bases)/sizeof(bases[0])&&!sdir[0];b++){ char d[256]; snprintf(d,sizeof(d),"%s/launchd",bases[b]);
        if(!mkdir(d,0700)||errno==EEXIST)snprintf(sdir,sizeof(sdir),"%s",d);
        else fprintf(stderr,"linux-display launchd-socket-dir-failed dir=%s errno=%d\n",d,errno); }
      if(sdir[0])setenv("LINUX_DISPLAY_JOB_SOCKET_DIR",sdir,1); }
    for(const char *q=sdir[0]?sl:NULL;q&&*q;){ const char *e=strchr(q,','); size_t n=e?(size_t)(e-q):strlen(q); const char *eq=memchr(q,'=',n);
      if(eq&&(size_t)(eq-q)<128&&n-(size_t)(eq-q)-1<128&&n-(size_t)(eq-q)>1){ char nm[128],key[128],path[256];
        memcpy(nm,q,(size_t)(eq-q)); nm[eq-q]=0; memcpy(key,eq+1,n-(size_t)(eq-q)-1); key[n-(size_t)(eq-q)-1]=0;
        if(snprintf(path,sizeof(path),"%s/%s",sdir,nm)<(int)sizeof(path)&&!getenv(key))setenv(key,path,1);
        fprintf(stderr,"linux-display launchd-socket-env key=%s path=%s\n",key,path); }
      q=e?e+1:NULL; } }
  if(list&&*list) {
   static char lbuf[65536];   /* lab 2 L2-LS-0018: relaunch specs point into it; lab 2 C59: was 8192 (the view services) */
   if(snprintf(lbuf,sizeof(lbuf),"%s",list)>=(int)sizeof(lbuf)){ fprintf(stderr,"linux-display daemon-list refused=too-long bytes=%zu max=%zu\n",strlen(list),sizeof(lbuf)-1); return 13; }
   daemon_image=argv[1]; daemon_prefix=argv[4]; linux_display_job_demand_hook=daemon_demand;
   char *save=NULL;
   for(char *ent=strtok_r(lbuf,":",&save);ent;ent=strtok_r(NULL,":",&save)) {
    if(daemon_count>=MAX_DAEMONS){ fprintf(stderr,"linux-display daemon-list refused=full max=%d next=%.120s (lab 2 t149: raise MAX_DAEMONS)\n",MAX_DAEMONS,ent); return 13; }
    char *prog=ent; char *plist=strchr(ent,'|'); if(!plist)continue; *plist++=0;
    char *tag=strchr(plist,'|'); if(tag)*tag++=0; else tag="daemon";
    char *darg=strchr(tag,'|'); if(darg)*darg++=0;
    /* lab 2 C55: device jobs run in the device host only; a device generation looks their names up there */
    if(device_host||device_child){ const char *dt=getenv("LINUX_DISPLAY_DEVICE_TAGS"); size_t tl=strlen(tag); int dev=0;
      for(const char *q=dt;q&&*q;){ const char *qe=strchr(q,','); size_t n=qe?(size_t)(qe-q):strlen(q);
        if(n==tl&&!strncmp(q,tag,n))dev=1; q=qe?qe+1:NULL; }
      if(dev!=device_host){ fprintf(stderr,"linux-display device-split tag=%s here=0 (%s)\n",tag,dev?"device host":"generation"); continue; } }
    char ppath[4096];
    /* lab 2 L2-SS-0011: "//<host path>" names a job program by its resolved host path (a launchd job whose program lies
     * inside a resource-view bundle reached through a Darling host-escape link, which only the guest can follow). */
    if(prog[0]=='/'&&prog[1]=='/'){ char guest[4200];   /* this provider runs in the vchroot: the host path is /Volumes/SystemRoot<path> */
      if(snprintf(ppath,sizeof(ppath),"%s",prog+1)>=(int)sizeof(ppath)||
         snprintf(guest,sizeof(guest),"/Volumes/SystemRoot%s",ppath)>=(int)sizeof(guest)||access(guest,X_OK))return 13; }
    else if(snprintf(ppath,sizeof(ppath),"%s/runtime-resources%s",argv[4],prog)>=(int)sizeof(ppath))return 13;
    /* lab 2 L2-LS-0002: a launchd job's further ProgramArguments follow as more '|' fields (run.py --launchd-job). */
    char *dargv[12]; int dn=0; dargv[dn++]=argv[1]; dargv[dn++]=ppath;
    for(char *a=darg;a&&*a&&dn<11;){ char *nx=strchr(a,'|'); if(nx)*nx++=0; dargv[dn++]=a; a=nx; }
    dargv[dn]=NULL;
    char d_out[4096],d_err[4096];
    if(snprintf(d_out,sizeof(d_out),"%s/frames/%s.stdout",argv[4],tag)>=(int)sizeof(d_out)||
       snprintf(d_err,sizeof(d_err),"%s/frames/%s.stderr",argv[4],tag)>=(int)sizeof(d_err)||
       daemon_text(&daemon_status_paths[daemon_count],"%s/frames/%s-status.txt",argv[4],tag))return 13;
    { char plbuf[4096]; const char *pl=NULL;
      if(plist[0]=='=') { int rn=reserve_names(plist+1,0);
       fprintf(stderr,"linux-display reserve-names tag=%s names=%s count=%d\n",tag,plist+1,rn);
       /* a phone that lacks a service it was asked for ends here with the reason, it does not come up without it */
       if(rn<0){ fprintf(stderr,"linux-display daemon-list refused=names tag=%s (the reserve-refused lines above say why; the table: bootstrap_wire.h BOOTSTRAP_RESERVED_MAX)\n",tag); return 13; } }
      else {
      if(plist[0]&&snprintf(plbuf,sizeof(plbuf),"/Volumes/SystemRoot%s/runtime-resources%s",argv[4],plist)<(int)sizeof(plbuf))pl=plbuf;
      fprintf(stderr,"linux-display reserve-plist tag=%s path=%s count=%d\n",tag,pl?pl:"(null)",pl?reserve_plist(pl):-2); } }
    { char rr[4096]; snprintf(rr,sizeof(rr),"/Volumes/SystemRoot%s/runtime-resources",argv[4]);
      if(!getenv("SIMULATOR_SHARED_RESOURCES_DIRECTORY"))setenv("SIMULATOR_SHARED_RESOURCES_DIRECTORY","/shared-resources",1);
      if(!getenv("SIMULATOR_ROOT"))setenv("SIMULATOR_ROOT",rr,1);
      if(!getenv("IPHONE_SIMULATOR_ROOT"))setenv("IPHONE_SIMULATOR_ROOT",rr,1);
      if(!getenv("DYLD_ROOT_PATH"))setenv("DYLD_ROOT_PATH",rr,1); }
    { struct daemon_spec *sp=&daemon_specs[daemon_count];
      snprintf(sp->tag,sizeof(sp->tag),"%s",tag);
      if(daemon_text(&sp->prog,"%s",prog)||daemon_text(&sp->ppath,"%s",ppath)||daemon_text(&sp->plist,"%s",plist)||
         daemon_text(&sp->d_out,"%s",d_out)||daemon_text(&sp->d_err,"%s",d_err))return 13;
      for(int k=0;k<12;k++){ sp->dargv[k]=dargv[k]; if(!dargv[k])break; } sp->dargv[1]=(char *)sp->ppath;
      /* lab 2 L2-LS-0018: LINUX_DISPLAY_JOB_RELAUNCH_TAGS lists the hosted launchd jobs that get launchd's relaunch semantics. */
      { const char *rt=getenv("LINUX_DISPLAY_JOB_RELAUNCH_TAGS"); size_t tl=strlen(tag);
        for(const char *q=rt;q&&*q;){ const char *e=strchr(q,','); size_t n=e?(size_t)(e-q):strlen(q);
          if(n==tl&&!strncmp(q,tag,n))sp->relaunch=1; q=e?e+1:NULL; } }
      /* lab 2 C16: launchd's on-demand start. LINUX_DISPLAY_JOB_DEMAND_TAGS lists hosted jobs whose plist asks for neither
       * RunAtLoad nor KeepAlive (run.py decides from the job's own plist). launchd reserves such a job's MachServices and
       * starts it on the first lookup of one of them; nothing runs until a client asks. The names are reserved under a
       * placeholder owner above any Linux pid (pid_max <= 2^22) and marked demand-launched (owner < 0), so the first
       * lookup goes through the L2-LS-0018 demand path; the lookup is answered at once with the provider-held send right
       * and messages queue on the receive right until the job checks in. Demand jobs always get relaunch semantics. */
      int demand_start=0;
      { const char *dt=getenv("LINUX_DISPLAY_JOB_DEMAND_TAGS"); size_t tl=strlen(tag);
        for(const char *q=dt;q&&*q;){ const char *e=strchr(q,','); size_t n=e?(size_t)(e-q):strlen(q);
          if(n==tl&&!strncmp(q,tag,n))demand_start=1; q=e?e+1:NULL; } }
      if(demand_start) {
        long placeholder=DAEMON_DEMAND_PLACEHOLDER+daemon_count; char plbuf3[4096]; const char *pl3=NULL;
        sp->relaunch=1; sp->on_demand=1; sp->state=1; daemon_pids[daemon_count]=placeholder;
        if(plist[0]&&plist[0]!='='&&snprintf(plbuf3,sizeof(plbuf3),"/Volumes/SystemRoot%s/runtime-resources%s",argv[4],plist)<(int)sizeof(plbuf3))pl3=plbuf3;
        int reserved=plist[0]=='='?reserve_names(plist+1,placeholder):pl3?reserve_plist_impl(pl3,placeholder):0;
        linux_display_job_reclaim(placeholder,0,1);
        fprintf(stderr,"linux-display job-demand-armed tag=%s idx=%d names=%d (first message launches it)\n",tag,daemon_count,reserved);
      } else {
        long pid=daemon_spawn(daemon_count);
        if(pid==-15||pid==-96)return (int)-pid;
      } }
    daemon_count++;
   }
   if(daemon_count>0)apps_first_sigterm_arm();   /* p-crashes: on SIGTERM the application jobs die before this provider */
   daemon_env_capture();   /* lab 2 C16: before any child-only environment; metal-16: whatever daemon_count is */
   if(daemon_count>0)atexit(daemons_stop);
   if(daemon_count>0)daemon_prewarm_arm();   /* lab 2 C44 */
  }
 }
 pthread_mutex_lock(&daemon_env_lock); daemon_env_sealed=1; pthread_mutex_unlock(&daemon_env_lock);   /* metal-16 */
 return 0;
}
static char *secret_argv_keep;   /* metal-16: the app child's __mldr_secret_argv value, for an app-only respawn */
 /* lab 2 L2-LS-0024: install before launch. LINUX_DISPLAY_WAIT_READY=<guest path>:<seconds>: the app starts once a provider
  * install helper (the LaunchServices registration helper, as installd finishes an install before a launch) wrote that file,
  * or after the bound. */
static void wait_ready(const char *w) {
     char wp[512]; int secs=30; const char *c=strchr(w+1,':');   /* lab 2 C57: path:secs[:tag] (guest paths have no ':') */ size_t n=c?(size_t)(c-w):strlen(w); if(c)secs=atoi(c+1);
     if(secs<1||secs>120)secs=30;
     if(n<sizeof(wp)){ memcpy(wp,w,n); wp[n]=0; int t=0; for(;t<secs*100&&access(wp,F_OK);t++)usleep(10000);
       fprintf(stderr,"linux-display wait-ready path=%s ready=%d waited_ms=%d\n",wp,!access(wp,F_OK),t*10);
       /* lab 2 C57: <path>:<seconds>:<job tag>: when the install helper has not finished at the bound, restart it once (and a
        * local lsd, whose boot it waits on) and wait again, instead of launching an unregistered app. An unregistered app has
        * no LaunchServices identity: pasted then treats the app's own copy as a paste from another app and puts up the paste
        * permission alert, which blocks the app's main thread until answered (canon4.15 services CompatProbe, 1 in 3-6 runs;
        * lab 2 t19 pbS1 reproduced it with the helper stalled). */
       const char *rt=c?strchr(c+1,':'):NULL;
       if(rt&&rt[1]&&access(wp,F_OK)) {
         int hi=-1; for(int i=0;i<daemon_count;i++) if(!strcmp(daemon_specs[i].tag,rt+1)) hi=i;
         long hp=hi>=0?daemon_pids[hi]:0, lp=0;
         for(int i=0;i<daemon_count;i++) if(!strcmp(daemon_specs[i].tag,"lsd")&&daemon_pids[i]>0&&daemon_pids[i]<DAEMON_DEMAND_PLACEHOLDER){ lp=daemon_pids[i]; kill((pid_t)lp,SIGKILL); }
         if(hi>=0&&hp>0&&hp<DAEMON_DEMAND_PLACEHOLDER){ kill((pid_t)hp,SIGKILL); usleep(300000); long np=daemon_spawn(hi);
           fprintf(stderr,"linux-display wait-ready-retry tag=%s killed=%ld lsd_killed=%ld new=%ld\n",rt+1,hp,lp,np);
           for(t=0;t<secs*100&&access(wp,F_OK);t++)usleep(10000);
           fprintf(stderr,"linux-display wait-ready path=%s ready=%d waited_ms=%d retry=1\n",wp,!access(wp,F_OK),t*10); }
         else fprintf(stderr,"linux-display wait-ready-retry tag=%s skipped (no running job, idx=%d pid=%ld)\n",rt+1,hi,hp);
       } }
}
/* An app whose observer stands at the gate (app_gate.h) is started beside its registration: this thread waits in the launcher's place and opens
 * the gate when the wait has ended, however it did. */
#define APP_GATE "/frames/frostline-app-gate"
static void app_gate_open(void) {
 int fd=open(APP_GATE,O_WRONLY|O_CREAT|O_TRUNC,0644); if(fd>=0)close(fd);
 fprintf(stderr,"linux-display app-gate opened=%d\n",fd>=0);
}
static void *app_gate_main(void *arg) { wait_ready(arg); app_gate_open(); free(arg); return NULL; }
/* whether the app may start now: its registration has ended, or it waits for it itself */
static void app_registered(const char *w) {
 const char *may=getenv("LINUX_DISPLAY_APP_GATE"),*colon=strchr(w+1,':'); char said[300]; pthread_t th;
 int secs=colon?atoi(colon+1):30; if(secs<1||secs>120)secs=30;
 char *mine=may&&!strcmp(may,"1")&&access(APP_GATE,F_OK)?strdup(w):NULL;
 if(mine){
  snprintf(said,sizeof(said),"%s:%d",APP_GATE,2*secs+10);   /* the wait, its one repetition and what lies between */
  if(!setenv("LINUX_UI_OBSERVER_GATE",said,1)&&!pthread_create(&th,NULL,app_gate_main,mine)){ pthread_detach(th); return; }
  unsetenv("LINUX_UI_OBSERVER_GATE"); free(mine);
 }
 wait_ready(w);
}
static int app_child_environment(void) {
 { const char *w=getenv("LINUX_DISPLAY_WAIT_READY"); if(w&&*w){ app_registered(w); unsetenv("LINUX_DISPLAY_WAIT_READY"); } }
 unsetenv("LINUX_DISPLAY_APP_GATE");
 daemon_prewarm_app_launch();   /* lab 2 C44: the app launch begins now */
 { const char *d=getenv("LINUX_DISPLAY_APP_DELAY");
   if(d&&*d){ int sec=atoi(d); if(sec>0&&sec<300) sleep(sec); } }
 /* lab 4 L4-0066: the runner admitted a locally generated simulator shared cache for this launch (every image
  * identity matched the view). The app child, and processes it starts, map it privately; the provider and its
  * daemons, spawned above, keep their pinned on-disk images. Absent: no change. */
 { const char *cache=getenv("LINUX_CHILD_DYLD_CACHE_DIR");
   if(cache&&*cache){
    if(strncmp(cache,"/Volumes/SystemRoot/",20)||setenv("DYLD_SHARED_CACHE_DIR",cache,1)||setenv("DYLD_SHARED_REGION","private",1))return 6;
    fprintf(stderr,"linux-display app-child dyld-cache=%s\n",cache);
   }
   unsetenv("LINUX_CHILD_DYLD_CACHE_DIR");
   unsetenv("LINUX_DISPLAYHOST_DYLD_CACHE");   /* lab 2 t176: DisplayHost's own marker, never the app's */
   unsetenv("LINUX_DISPLAYHOST_ISLANDS"); }   /* fix-1215: nor its island reservations */
 /* This is set only after the provider has initialized, and takes effect in
  * the child's ordinary dyld launch. Never inject UIKit into the provider. */
 const char *observer=getenv("LINUX_CHILD_UI_OBSERVER");
 if(observer) {
  if(strcmp(observer,"/bin/LinuxUIObserver.dylib")||
     setenv("DYLD_INSERT_LIBRARIES",observer,1))return 6;
  /* canon4.3 (lab 3 0145): the receipt-provisioned nil-Metal MapLibre gate, app child only. */
  const char *map_guard=getenv("LINUX_CHILD_MAP_GUARD");
  if(map_guard){
   if(strcmp(map_guard,"/usr/lib/libFrostlineNoMetalMap.dylib") ||
      setenv("DYLD_INSERT_LIBRARIES","/bin/LinuxUIObserver.dylib:/usr/lib/libFrostlineNoMetalMap.dylib",1))return 6;
  }
  unsetenv("LINUX_CHILD_MAP_GUARD");
  /* canon4.4 (lab 3 verdict19 0149): the receipt-provisioned native-TSD bridge for dyld's TLV getter, app child only. */
  const char *tls_guard=getenv("LINUX_CHILD_TLS_GUARD");
  char inserts[1024];
  if(snprintf(inserts,sizeof(inserts),"%s",getenv("DYLD_INSERT_LIBRARIES"))>=(int)sizeof(inserts))return 6;
  if(tls_guard){
   if(strcmp(tls_guard,"/usr/lib/libFrostlineTLS19.dylib"))return 6;
   strcat(inserts,":/usr/lib/libFrostlineTLS19.dylib");
  }

  /* lab 4 L4-0002/L4-0003: the receipt-provisioned WKWebView extension-launch bridge, app child only. */
  const char *wk_bridge=getenv("LINUX_CHILD_WEBKIT_BRIDGE");
  if(wk_bridge){
   if(strcmp(wk_bridge,"/bin/FrostlineWebKitBridge.dylib")||strlen(inserts)+strlen(wk_bridge)+2>sizeof(inserts))return 6;
   strcat(inserts,":"); strcat(inserts,wk_bridge);
  }
  unsetenv("LINUX_CHILD_WEBKIT_BRIDGE");
  /* lab 4 L4-0139: the AX negative connect cache, app child (the WebKit bridge keeps it for its helpers). */
  const char *ax_cache=getenv("LINUX_CHILD_AX_LOOKUP_CACHE");
  if(ax_cache){
   if(strcmp(ax_cache,"/bin/LinuxAXLookupCache.dylib")||strlen(inserts)+strlen(ax_cache)+2>sizeof(inserts))return 6;
   strcat(inserts,":"); strcat(inserts,ax_cache);
  }
  unsetenv("LINUX_CHILD_AX_LOOKUP_CACHE");
  if(setenv("DYLD_INSERT_LIBRARIES",inserts,1))return 6;
  unsetenv("LINUX_CHILD_TLS_GUARD");

 }
 /* lab 4 L4-0005: with the genuine cfprefsd daemon, the app child (and the WebKit helpers it spawns) use it instead of
  * CoreFoundation's in-process direct mode. The provider and its daemons above keep direct mode. */
 { const char *cp=getenv("LINUX_CHILD_CFPREFS_DAEMON");
   if(cp&&!strcmp(cp,"1")){unsetenv("__CFPREFERENCES_AVOID_DAEMON");fprintf(stderr,"linux-display app-child cfprefs=daemon\n");}
   unsetenv("LINUX_CHILD_CFPREFS_DAEMON"); }
 /* lab 3 verdict23 (0166): child-only environment for hosted XCTest runs (xcodebuild test-without-building's
  * TestingEnvironmentVariables). FROSTLINE_CHILD_ENV_<NAME>=<value> becomes <NAME>=<value> in the app child only, after
  * the provider and its daemons have started; DYLD_INSERT_LIBRARIES is prepended to the child's inserts above
  * (libXCTestBundleInject first, as xcodebuild orders it). Absent variables: no change. */
 { extern char **environ; char *pending[64]; int n=0;
   for(char **e=environ;*e&&n<64;e++) if(!strncmp(*e,"FROSTLINE_CHILD_ENV_",20)) pending[n++]=strdup(*e);
   for(int i=0;i<n;i++){
     if(!pending[i])return 16;
     char *kv=pending[i]+20,*eq=strchr(kv,'='); if(!eq||eq==kv){free(pending[i]);continue;} *eq=0;
     char full[512]; if(snprintf(full,sizeof(full),"FROSTLINE_CHILD_ENV_%s",kv)>=(int)sizeof(full))return 16;
     unsetenv(full);
     if(!strcmp(kv,"DYLD_INSERT_LIBRARIES")){ const char *cur=getenv("DYLD_INSERT_LIBRARIES"); char buf[4096];
       if(snprintf(buf,sizeof(buf),cur&&*cur?"%s:%s":"%s",eq+1,cur)>=(int)sizeof(buf))return 16;
       if(setenv(kv,buf,1))return 16; }
     else if(setenv(kv,eq+1,1))return 16;
     fprintf(stderr,"frostline-child-env %s\n",kv);
     free(pending[i]); } }
 /* canon4.26: up --secret-env values come from a 0600 file in the prefix (run.py), never through this process's own
  * environment, which the hosted daemons inherit and dump to frames/<job>-spawn-env.txt. NAME<TAB>value lines; set in the
  * app child only, then the file is removed. The values are never printed. A file that is missing, or not the runner's own plain
 * private one (secret_env_file.h), ends the launch: the app never runs without them. (Not FROSTLINE_CHILD_ENV_*: the loop above would
  * take the variable itself as a child variable; MEASURED r4: FILE=/frames/... in the app, the values never set.) */
 { const char *cf=getenv("FROSTLINE_SECRET_ENV_FILE");
   if(cf&&*cf){ int k=0; const char *why="";
     if(fl_secret_env_load(cf,&k,&why)){ fprintf(stderr,"frostline-child-env-file refused reason=%s\n",why); return 16; }
     fprintf(stderr,"frostline-child-env-file vars=%d\n",k); }
   unsetenv("FROSTLINE_SECRET_ENV_FILE"); }
 /* metal-16: up --secret-arg. Every Linux command line of the launch carries @fl-secret:<nonce>:<n> in place of each value
  * (/proc/<pid>/cmdline is readable by every account); run.py writes the values to a 0600 file. They go to the app child's exec
  * only, as __mldr_secret_argv: its mldr points the guest argv at them and removes the variable before the app runs (Darling
  * D320). This process drops it right after that exec (secret_argv_spawned), so no daemon or later child inherits it. A missing
  * or malformed file fails the launch: the app never runs with a placeholder for a value. Never printed. */
 { const char *af=getenv("FROSTLINE_SECRET_ARGS_FILE");
   if(af&&*af){ int k=0; const char *why="setenv"; char *v=fl_secret_args_load(af,&k,&why);
     if(!v||setenv("__mldr_secret_argv",v,1)){
       fprintf(stderr,"frostline-child-args-file refused reason=%s\n",why);
       if(v){fl_secret_wipe(v,strlen(v));free(v);}
       return 16; }
     secret_argv_keep=v;
     fprintf(stderr,"frostline-child-args-file values=%d\n",k); }
   unsetenv("FROSTLINE_SECRET_ARGS_FILE"); }
 return 0;
}
/* metal-16: the app child's exec has its copy of __mldr_secret_argv; this process drops its own. KEEP: an app-only generation
 * respawns the same argv (app_child_wait_loop sets it again for that exec only); otherwise the copy is wiped too. */
static void secret_argv_spawned(int keep) {
 unsetenv("__mldr_secret_argv");
 if(!keep&&secret_argv_keep){fl_secret_wipe(secret_argv_keep,strlen(secret_argv_keep));free(secret_argv_keep);secret_argv_keep=NULL;}
}
static char **app_child_argv(int argc,char **argv) {
 char **child=calloc((size_t)argc+1,sizeof(char *));if(!child)return NULL;
 child[0]=argv[1];child[1]=argv[2];
 for(int i=5;i<argc;i++)child[i-3]=argv[i];
 return child;
}
#ifdef ARM_UIS_INITIALIZATION
/* This process's own environment, saved before the child steps change it and put back before linux_display_start():
 * the provider initializes exactly as it did when the children came after it (XPC_SERVICE_NAME, the cfprefs mode and
 * the simulator roots are child inputs, set only after its frameworks initialized). */
extern char **environ;
static char **env_snapshot(void) {
 size_t n=0;while(environ[n])n++;
 char **copy=calloc(n+1,sizeof(char *));if(!copy)return NULL;
 for(size_t i=0;i<n;i++)if(!(copy[i]=strdup(environ[i])))return NULL;
 return copy;
}
static int env_restore(char **snapshot) {
 for(;;) {   /* drop every current variable, then set the saved ones in their saved order */
  if(!environ[0])break;
  char key[1024];const char *eq=strchr(environ[0],'=');size_t k=eq?(size_t)(eq-environ[0]):strlen(environ[0]);
  if(!k||k>=sizeof(key))return EINVAL;
  memcpy(key,environ[0],k);key[k]=0;if(unsetenv(key))return errno;
 }
 for(size_t i=0;snapshot[i];i++) {
  char *eq=strchr(snapshot[i],'=');if(!eq)continue;
  *eq=0;int rc=setenv(snapshot[i],eq+1,1);*eq='=';if(rc)return errno;
 }
 return 0;
}
extern void linux_display_gate_hold(void);
extern void linux_display_gate_release(void);
extern int linux_display_early_child_environment(void);
extern void linux_display_publish_child(long);
extern long linux_display_spawn_child(const char *,char *const *,const char *,int);
extern int linux_display_wait_child(long);
/* lab 4 L4-0056 early children: daemons and app start now; their bootstrap requests are held by the registry gate
 * (display.c) until this provider has initialized and published the child, then answered in arrival order. */
static int early_children_main(int argc,char **argv) {
 char **own=env_snapshot();if(!own)return 5;
 linux_display_gate_hold();
 const char *ds=getenv("LINUX_DISPLAY_DIAGNOSTICD_STUB");int stub=ds&&!strcmp(ds,"1");
 if(stub&&unsetenv("LINUX_DISPLAY_DIAGNOSTICD_STUB"))return 14;   /* the late flow removes it before any child */
 int rc=linux_display_early_child_environment();
 if(rc){fprintf(stderr,"linux-display early-children environment failed %d\n",rc);return 3;}
 if((rc=child_service_environment())||(rc=mldr_environment(argv))||(rc=spawn_daemons(argv))||(rc=app_child_environment()))return rc;
 char **child_argv=app_child_argv(argc,argv);if(!child_argv)return 5;
 long child=linux_display_spawn_child(argv[1],child_argv,"/frames/client-pid.txt",0);
 free(child_argv);
 secret_argv_spawned(0);   /* metal-16: before the snapshot that becomes this process's environment again */
 if(child<0)return (int)-child;
 char **children=env_snapshot();
 if(!children||(rc=env_restore(own))){fprintf(stderr,"linux-display early-children restore failed %d\n",rc);kill((pid_t)child,SIGKILL);return 3;}
 fprintf(stderr,"linux-display early-children spawned app=%ld daemons=%d before-start=1\n",child,daemon_count);
 rc=linux_display_start("/frames/display.rgba");
 if(rc){fprintf(stderr,"linux-display startup failed %d\n",rc);kill((pid_t)child,SIGKILL);return 3;}
 if(stub){ extern int linux_display_start_diagnosticd_stub(void);
   int dr=linux_display_start_diagnosticd_stub(); unsetenv("LINUX_DISPLAY_DIAGNOSTICD_STUB");
   if(dr){kill((pid_t)child,SIGKILL);return 14;} }
 if((rc=env_restore(children))){kill((pid_t)child,SIGKILL);return 3;}   /* as after the late flow's child steps */
 linux_display_publish_child(child);
 linux_display_gate_release();
 rc=linux_display_wait_child(child);
 linux_display_finish();
 return rc;
}
#endif

#ifdef ARM_UIS_INITIALIZATION
/* lab 4 L4-0141 (`frostline relaunch --app PATH --app-only`): a device generation keeps DisplayHost, the FrontBoard host and its
 * per-generation jobs and restarts only the app process. The runner writes /frames/app-only.req and then kills the app child by
 * its exact PID; when the child's wait returns and that request can be taken (renamed to .taken), this provider retires the old
 * child's scene, leases and evidence (display.c linux_display_child_replaced) instead of ending the generation, and spawns the
 * same argv and environment again: a new scene client for the same bundle id. An exit without a request ends the generation as
 * before, so a crash still reaches the runner. /frames/app-only.ready tells the CLI this provider can do it. */
extern int linux_display_wait_child_status(long,long *);
extern void linux_display_child_exited(long);
extern int linux_display_child_replaced(long,unsigned);
extern long linux_display_spawn_child(const char *,char *const *,const char *,int);
static int app_only_capable;
static void app_only_mark_ready(void) {
 int fd=open("/frames/.app-only.ready.tmp",O_WRONLY|O_CREAT|O_TRUNC,0600);
 if(fd<0)return;
 dprintf(fd,"{\"provider_pid\":%d,\"schema\":\"app-only/1\"}\n",(int)getpid());close(fd);
 if(!rename("/frames/.app-only.ready.tmp","/frames/app-only.ready"))app_only_capable=1;
}
static int app_child_wait_loop(const char *mldr,char **child_argv,long child) {
 for(unsigned cycle=1;;cycle++) {
  long waited=0;int rc=linux_display_wait_child_status(child,&waited);
  int respawn=app_only_capable&&waited==child&&!rename("/frames/app-only.req","/frames/app-only.taken");
  if(!respawn){linux_display_apps_first("child-exit");linux_display_child_exited(child);return rc;}
  struct timespec t0,t1;clock_gettime(CLOCK_MONOTONIC,&t0);
  int e=linux_display_child_replaced(child,cycle);
  if(e){fprintf(stderr,"linux-display app-only cycle=%u replace-failed=%d (generation ends)\n",cycle,e);
   linux_display_apps_first("child-exit");linux_display_child_exited(child);return rc;}
  unlink("/frames/client-pid.txt");
  if(secret_argv_keep&&setenv("__mldr_secret_argv",secret_argv_keep,1)){   /* metal-16: the same arguments as the first exec */
   fprintf(stderr,"linux-display app-only cycle=%u secret-args setenv failed (generation ends)\n",cycle);
   linux_display_apps_first("child-exit");linux_display_child_exited(child);return 16;}
  long next=linux_display_spawn_child(mldr,child_argv,"/frames/client-pid.txt",1);
  secret_argv_spawned(1);
  clock_gettime(CLOCK_MONOTONIC,&t1);
  long us=(t1.tv_sec-t0.tv_sec)*1000000L+(t1.tv_nsec-t0.tv_nsec)/1000;
  fprintf(stderr,"linux-display app-only cycle=%u old=%ld new=%ld exit-code=%d replace_us=%ld\n",cycle,child,next,rc,us);
  { int fd=open("/frames/.app-only.done.tmp",O_WRONLY|O_CREAT|O_TRUNC,0600);
    if(fd>=0){dprintf(fd,"{\"cycle\":%u,\"old\":%ld,\"new\":%ld,\"replace_us\":%ld}\n",cycle,child,next,us);close(fd);
      rename("/frames/.app-only.done.tmp","/frames/app-only.done");} }
  if(next<0)return (int)-next;
  child=next;
 }
}
#endif

/* lab 2 C55: the device host. With LINUX_DISPLAY_DEVICE_HOST=1 this provider image serves only the bootstrap registry and the
 * hosted jobs named in LINUX_DISPLAY_DEVICE_TAGS (lsd, the container managers, pkd, ...: the daemons a simulator keeps
 * running while apps come and go). It has no display, scene host or app. Each app generation is a fresh DisplayHost chain
 * that it starts as its own child; the chain inherits this registry as its parent, serves its own per-app names (display,
 * FrontBoard host, per-app jobs) and looks every other name up here.
 * lab 3 v160: requests come only from the runner, over the private generation channel (linux_child.c). The device can write
 * every file under the prefix, so no file decides a generation's program, arguments, environment or confinement. One message
 * per generation: "gen <n>\n" and request lines "env\tK=V", "unset\tK", "argv\t<i>\t<value>", "argc\t<n>" (applied to this
 * image's own argv/environment). Lines naming the confinement or channel keys are refused: the device host sets those itself.
 * Replies: "S <n> <pid> <start ticks>" once the generation runs, "E <n> <wait status> 0 [reap ...]" when it ends; the runner checks the
 * identity with the kernel and signals it through a pidfd. End of stream ends the device host. */
extern long linux_display_clone_generation_fd(const char *,char *const *,char *const *,int,int);   /* lab 3 v194, SEC-2571 N2 */
extern int linux_display_stage_reap_pipe(int[2]);
extern long linux_display_stage_reap_drain(int,char *,unsigned long);
extern int linux_display_stage_reap_parse(const char *,long,long *,long *,unsigned *,int *);
extern void linux_display_stage_reap_close(int);
extern int linux_display_bind_channel(void);
extern void linux_display_bind_channel_close(void);
extern void linux_display_device_set_generation(long);
extern int linux_display_wait_image(long,int);
extern int linux_display_generation_channel(void);
extern const char *linux_display_protected_image(void);
extern unsigned long long linux_display_start_ticks(long);
extern long linux_display_channel_recv(int,char *,unsigned long);
extern long linux_display_channel_send(int,const char *,unsigned long);
static int env_is(const char *k,const char *v){ const char *e=getenv(k); return e&&!strcmp(e,v); }
static int device_key_reserved(const char *k){
 return !strncmp(k,"LINUX_DISPLAY_GUEST_POLICY_FD",29)||!strncmp(k,"LINUX_DISPLAY_PROTECTED_BOOTSTRAP",33)||
        !strncmp(k,"LINUX_DISPLAY_GENERATION_CHANNEL",32)||!strncmp(k,"LINUX_DISPLAY_NATIVE_RING_CHANNEL",33)||
        !strcmp(k,"LINUX_DISPLAY_DEVICE_HOST")||!strcmp(k,"LINUX_DISPLAY_DEVICE_CHILD")||!strcmp(k,"LINUX_DISPLAY_DEVICE_HOST_PID")||
        !strncmp(k,"LINUX_DISPLAY_BIND_CHANNEL",26)||   /* lab 3 v194 */
        !strncmp(k,"LINUX_DISPLAY_STAGE_REAP_FD",27);   /* SEC-2571 N2 */
}
static void device_reply(int ch,const char *fmt,unsigned gen,long a,unsigned long long b){
 char m[96]; int n=snprintf(m,sizeof(m),fmt,gen,a,b);
 if(n>0&&linux_display_channel_send(ch,m,(unsigned long)n)!=n)fprintf(stderr,"linux-display device-reply-failed gen=%u\n",gen);
}
/* "E <n> <wait status> 0", and when the generation's stage one wrote its stage image's reap to the pipe (all of it is there once
 * stage one is reaped), " reap <pid> <waited> <status hex> <killed>": read here, checked, forwarded; never from a file. SEC-2595 F3:
 * the whole pipe is read, and only one canonical line with nothing after it is a reap (linux_display_stage_reap_parse). */
static void device_end_reply(int ch,unsigned gen,int st,int reap_fd){
 char rec[513], m[160];
 long got=linux_display_stage_reap_drain(reap_fd,rec,sizeof(rec));
 long pid=0,waited=0; unsigned status=0; int killed=0;
 int n=got>0&&got<(long)sizeof(rec)&&!linux_display_stage_reap_parse(rec,got,&pid,&waited,&status,&killed)
  ? snprintf(m,sizeof(m),"E %u %d 0 reap %ld %ld %x %d\n",gen,st,pid,waited,status,killed)
  : snprintf(m,sizeof(m),"E %u %d 0\n",gen,st);
 if(n>0&&n<(int)sizeof(m)&&linux_display_channel_send(ch,m,(unsigned long)n)!=n)fprintf(stderr,"linux-display device-reply-failed gen=%u\n",gen);
}
static int device_host_loop(int argc,char **argv) {
 extern char **environ;
 int ch=linux_display_generation_channel();
 const char *image=linux_display_protected_image();
 extern int linux_display_guest_policy_held(void);
 if(ch<0||!image||!linux_display_guest_policy_held()){
  fprintf(stderr,"linux-display device-host refused channel=%d image=%d policy=%d\n",ch>=0,image!=NULL,linux_display_guest_policy_held());
  return 21;
 }
 char self[4096]; snprintf(self,sizeof(self),"%s",image);
 char hostpid[32]; snprintf(hostpid,sizeof(hostpid),"%d",(int)getpid());
 static char lines[65536];
 for(unsigned gen=1;;gen++) {
  long got=linux_display_channel_recv(ch,lines,sizeof(lines)-1);
  if(got==0){fprintf(stderr,"linux-display device-host channel-closed gen=%u\n",gen);return 0;}
  unsigned asked=0; int head=0;
  if(got<0||got>=(long)sizeof(lines)||(lines[got]=0,sscanf(lines,"gen %u\n%n",&asked,&head)!=1)||!head||asked!=gen){
   fprintf(stderr,"linux-display device-request-refused gen=%u bytes=%ld\n",gen,got);
   device_reply(ch,"E %u %ld %llu\n",gen,-1,0); gen--; continue;
  }
  int n=0; while(environ[n])n++;
  struct denv e; if(denv_init(&e,environ,n,63))return 22;   /* environ borrowed; the request's values owned (lab 2 t70) */
  denv_unset(&e,"LINUX_DISPLAY_DEVICE_HOST"); denv_set(&e,"LINUX_DISPLAY_DEVICE_CHILD","1");
  denv_set(&e,"LINUX_DISPLAY_DEVICE_HOST_PID",hostpid);
  char *av[64]; int ac=0; av[ac++]=argv[1]; av[ac++]=self; for(int i=1;i<argc&&ac<62;i++)av[ac++]=argv[i]; av[ac]=NULL;
  int napplied=0,refused=0,standby=0;
  for(char *save=NULL,*l=strtok_r(lines+head,"\n",&save);l;l=strtok_r(NULL,"\n",&save)) {
   char *t=strchr(l,'\t'); if(!t)continue; *t++=0;
   /* lab 3 v194 (Wave 2C r2): "standby\t1" = generation 1 of a warm-pool standby: it gets the bind channel (below) */
   if(!strcmp(l,"standby")){ if(gen==1&&!strcmp(t,"1")&&linux_display_bind_channel()>=0)standby=1; else refused++; continue; }
   if(!strcmp(l,"env")){ char *eq=strchr(t,'='); if(!eq)continue; *eq=0; if(device_key_reserved(t)){refused++;continue;} denv_set(&e,t,eq+1); napplied++; }
   else if(!strcmp(l,"unset")){ if(device_key_reserved(t)){refused++;continue;} denv_unset(&e,t); napplied++; }
   else if(!strcmp(l,"argv")){ char *t2=strchr(t,'\t'); if(!t2)continue; *t2++=0; int i=atoi(t); if(i>=1&&i<61){ while(ac<=i+1)av[ac++]=(char *)""; av[i+1]=strdup(t2); av[ac]=NULL; napplied++; } }
   else if(!strcmp(l,"argc")){ int c=atoi(t); if(c>=5&&c+1<ac){ ac=c+1; av[ac]=NULL; napplied++; } }
  }
  /* The generation's own stage images nest its guests: the inherited ruleset and the verified image, set here, never by a request. */
  { extern int linux_display_guest_policy_number(void); char fdtext[16]; snprintf(fdtext,sizeof(fdtext),"%d",linux_display_guest_policy_number());
    if(denv_set(&e,"LINUX_DISPLAY_GUEST_POLICY_FD",fdtext)||denv_set(&e,"LINUX_DISPLAY_PROTECTED_BOOTSTRAP",self))return 22; }
  /* lab 3 v194: the standby generation inherits the bind channel; this host closes its own copy after the clone, so the
   * channel reaches one generation once. A request without the line, or any later generation, never sees it. */
  int bfd=standby?linux_display_bind_channel():-1;
  if(bfd>=0){ char btext[16]; snprintf(btext,sizeof(btext),"%d",bfd); if(denv_set(&e,"LINUX_DISPLAY_BIND_CHANNEL",btext))return 22; }
  /* SEC-2571 N2: the generation's stage-reap pipe. Stage one writes its stage image's reap to it (linux_child.c); this host
   * forwards the record in the E reply, the runner's only source for "the render watchdog killed DisplayHost". */
  int reap[2]={-1,-1};
  linux_display_stage_reap_pipe(reap);
  if(reap[1]>=0){ char rtext[16]; snprintf(rtext,sizeof(rtext),"%d",reap[1]); if(denv_set(&e,"LINUX_DISPLAY_STAGE_REAP_FD",rtext))return 22; }
  long child=linux_display_clone_generation_fd(argv[1],av,e.v,bfd,reap[1]);
  linux_display_stage_reap_close(reap[1]);
  if(gen==1)linux_display_bind_channel_close();
  if(bfd>=0)fprintf(stderr,"linux-display device-generation gen=%u standby=1 bind-channel=handed pid=%ld\n",gen,child);
  linux_display_device_set_generation(child);
  device_reply(ch,"S %u %ld %llu\n",gen,child,child>0?linux_display_start_ticks(child):0);
  fprintf(stderr,"linux-display device-generation gen=%u pid=%ld request-lines=%d refused-lines=%d\n",gen,child,napplied,refused);
  int st=child>0?linux_display_wait_image(child,0):-1;
  linux_display_device_set_generation(0);
  device_end_reply(ch,gen,st,reap[0]);
  linux_display_stage_reap_close(reap[0]);
  fprintf(stderr,"linux-display device-generation-exit gen=%u pid=%ld status=%d\n",gen,child,st);
  denv_release(&e);
 }
}

/* lab 3 v194 (Wave 2C r2): a warm-pool standby generation. DisplayHost, its display, render server and FrontBoard host are
 * up; nothing that names the app has run (its identity keys are unset and argv[2] is a missing path). Tell the runner, then
 * block on the bind channel for the claimed app: one message "bind 1\n" + request lines in the device request grammar
 * (env/unset/argv; the same reserved keys refused), applied to this image's own environment and argv: 2 is the app's program, 5 and
 * up its arguments, named in order and all of them, since they take the place of the ones it was started with; the file of its
 * --secret-env values by its one fixed name (app_child_environment reads it). The rest of main()
 * then runs exactly as in any device generation. Returns 0 (no channel, or bound), -1 (the runner closed it: no claim, end
 * without an app), or an exit code. */
enum { BIND_ARGS_MAX=56 };   /* argv 5 to 60, what a generation's request carries too (device_host_loop) */
static int standby_bind(int *argcp,char ***argvp) {
 int argc=*argcp; char **argv=*argvp;
 int ch=linux_display_bind_channel();
 if(ch<0)return 0;
 char m[96]; int n=snprintf(m,sizeof(m),"R %d\n",(int)getpid());
 if(linux_display_channel_send(ch,m,(unsigned long)n)!=n){fprintf(stderr,"linux-display standby-bind ready-send failed\n");linux_display_bind_channel_close();return 23;}
 fprintf(stderr,"linux-display standby-bind waiting pid=%d\n",(int)getpid());
 static char lines[65536];
 long got=linux_display_channel_recv(ch,lines,sizeof(lines)-1);
 if(got==0){fprintf(stderr,"linux-display standby-bind channel-closed (no claim)\n");linux_display_bind_channel_close();return -1;}
 int head=0; unsigned asked=0;
 if(got<0||got>=(long)sizeof(lines)||(lines[got]=0,sscanf(lines,"bind %u\n%n",&asked,&head)!=1)||!head||asked!=1){
  fprintf(stderr,"linux-display standby-bind refused bytes=%ld\n",got);linux_display_bind_channel_close();return 24; }
 int napplied=0,refused=0,nargs=0;
 char *program=NULL,*args[BIND_ARGS_MAX];
 for(char *save=NULL,*l=strtok_r(lines+head,"\n",&save);l;l=strtok_r(NULL,"\n",&save)) {
  char *t=strchr(l,'\t');
  if(!t){refused++;continue;}
  *t++=0;
  if(!strcmp(l,"argv")){
   char *value=strchr(t,'\t'),*end=NULL; long at=strtol(t,&end,10);
   if(argc<5||!value||end!=value){refused++;continue;}
   value++;
   if(at==2){ if(program||value[0]!='/'||!value[1]||!(program=strdup(value))){refused++;continue;} }
   else if(at!=5+nargs||nargs>=BIND_ARGS_MAX||!(args[nargs]=strdup(value))){refused++;continue;}
   else nargs++;
  } else if(!strcmp(l,"env")||!strcmp(l,"unset")){
   int unset=!strcmp(l,"unset");
   char *eq=unset?NULL:strchr(t,'=');
   if(!unset&&!eq){refused++;continue;}
   if(eq)*eq++=0;
   int wait=!strcmp(t,"LINUX_DISPLAY_WAIT_READY"),secret=!unset&&!strcmp(t,"FROSTLINE_SECRET_ENV_FILE")&&!strcmp(eq,SECRET_ENV_FILE);
   if(device_key_reserved(t)||(unset&&!wait)||(!wait&&!secret&&strcmp(t,"LINUX_DISPLAY_DAEMONS")&&strcmp(t,"LINUX_DISPLAY_JOB_PREWARM")&&
      strcmp(t,"LINUX_DISPLAY_APP_BUNDLE_ID")&&strcmp(t,"LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME")&&
      strcmp(t,"LINUX_UI_OBSERVER_BUNDLE"))||(unset?unsetenv(t):setenv(t,eq,1))){refused++;continue;}
  } else {refused++;continue;}
  napplied++;
 }
 const char *bid=getenv("LINUX_DISPLAY_APP_BUNDLE_ID");
 const char *service=getenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME");
 const char *observer=getenv("LINUX_UI_OBSERVER_BUNDLE");
 if(!program||!bid||!*bid||(service&&strcmp(service,bid))||(observer&&strcmp(observer,bid)))refused++;
 char **bound=nargs&&!refused?calloc((size_t)nargs+6,sizeof(char *)):NULL;
 if(nargs&&!refused&&!bound)refused++;
 if(!refused){
  /* The claimed home has been restored. Re-read state DisplayHost loaded from the standby home. */
  extern void cv_notification_settings_reload(void) __attribute__((weak_import));
  if(cv_notification_settings_reload)cv_notification_settings_reload();
 }
 n=snprintf(m,sizeof(m),"B %d %d\n",napplied,refused);
 long sent=linux_display_channel_send(ch,m,(unsigned long)n);
 linux_display_bind_channel_close();
 if(refused||sent!=n){
  fprintf(stderr,"linux-display standby-bind failed lines=%d refused=%d ack=%d\n",napplied,refused,sent==n);
  free(program); free(bound);
  while(nargs)free(args[--nargs]);
  return 24;
 }
 argv[2]=program;
 if(bound){
  memcpy(bound,argv,5*sizeof(char *)); memcpy(bound+5,args,(size_t)nargs*sizeof(char *));
  *argcp=5+nargs; *argvp=bound;
 }
 fprintf(stderr,"linux-display standby-bind bound lines=%d arguments=%d program=%s\n",napplied,*argcp-5,program);
 return 0;
}

/* This process is up before the phone's notifyd, and iOS's libnotify looks its server up once for a process (a dispatch_once around
 * bootstrap_look_up2, READ in iOS 26.5): os_log's setup asks in our first tenths of a second, gets "no such service", and from then on
 * every notify_ call here failed with 9. So the library is off (its own switch, NOTIFY_OPT_DISABLE) until somebody here needs it. */
void linux_display_notify_client(int on) {
 uint32_t (*options)(uint32_t)=(uint32_t (*)(uint32_t))dlsym(RTLD_DEFAULT,"notify_set_options");
 static int was_on; if(on&&__atomic_exchange_n(&was_on,1,__ATOMIC_SEQ_CST))return;
 if(options)options(on?0x04000000u:0x08000000u);
}
int main(int argc,char **argv) {
 linux_display_notify_client(0);
 setbuf(stdout,NULL);setbuf(stderr,NULL);
 ld_stamp_init();
 /* fix-1215: an image this launcher re-executed (the uncached retry below) starts with an unnamed environment entry under
  * Darling (MEASURED on a lab: one "" entry in both DisplayHost images after the execv), and env_restore refuses that entry
  * (EINVAL: "early-children restore failed 22"). getenv can never see such an entry and nothing should pass it on: drop it. */
 { size_t w=0,dropped=0;
   for(size_t r=0;environ[r];r++){ if(environ[r][0]&&environ[r][0]!='=')environ[w++]=environ[r]; else dropped++; }
   environ[w]=NULL;
   if(dropped)fprintf(stderr,"frostline-env dropped %zu unnamed entries pid=%d\n",dropped,getpid()); }
 /* fix-1215 (review P1 "island writes"): DisplayHost maps the shared cache (LINUX_DISPLAYHOST_DYLD_CACHE=1: the runner's pin
  * self-check passed and gave the island reservations it proved). Before any hook, the reservations must be usable in this
  * process (dh_islands_ready: host loaded and cached, past its __TEXT on its last page, no loaded segment over it, zero, an
  * RWX/RX probe of the page). If not, this image runs again uncached (the cache variables removed, so no loop): a reservation
  * that fails at run time costs one exec, never a refused hook or a failed start after the runner recorded the cache.
 * "required": the runtime's libraries are in this cache only, so there is nothing to run again without: the start ends here. */
 { const char *dh=getenv("LINUX_DISPLAYHOST_DYLD_CACHE"); int required=dh&&!strcmp(dh,"required");
   if(dh&&(required||!strcmp(dh,"1"))){
    char why[200]="";
    if(!dh_islands_ready(why,sizeof(why)))fprintf(stderr,"frostline-dhcache islands ready pid=%d\n",getpid());
    else if(required){fprintf(stderr,"frostline-dhcache refused pid=%d: %s\n",getpid(),why);return 7;}
    else{
     fprintf(stderr,"frostline-dhcache uncached retry pid=%d: %s\n",getpid(),why);
     if(unsetenv("DYLD_SHARED_CACHE_DIR")||unsetenv("DYLD_SHARED_REGION")||unsetenv("LINUX_DISPLAYHOST_DYLD_CACHE")||
        unsetenv("LINUX_DISPLAYHOST_ISLANDS"))return 7;   /* nothing new reaches the app or a daemon */
     char self[4096];uint32_t n=sizeof(self);
     if(!_NSGetExecutablePath(self,&n))execv(self,argv);
     fprintf(stderr,"frostline-dhcache uncached retry exec failed errno=%d\n",errno);return 7;
    } } }
 /* Frostline reliability: the provider never dies of SIGPIPE; a write to a peer-closed pipe or
  * socket returns EPIPE to its caller. linux_child.c restores SIG_DFL in every raw clone child
  * before execve (SIG_IGN would otherwise survive the exec into the app or a daemon). */
 {struct sigaction ign;memset(&ign,0,sizeof(ign));ign.sa_handler=SIG_IGN;sigemptyset(&ign.sa_mask);
  int sr=sigaction(SIGPIPE,&ign,NULL);fprintf(stderr,"linux-display sigpipe ignored rc=%d\n",sr);}
 /* mldr, program, exact private socket, exact prefix, optional app arguments */
 if(argc<5)return 2;
 /* The guest ruleset stays with the trusted images: stage one hands it to stage two and releases its own copy after
  * the clone; the serving image keeps it for guest clones and removes its keys before any guest environment exists. */
 {int stage_one=0;
#ifdef ARM_UIS_INITIALIZATION
  const char *uis=getenv("LINUX_DISPLAY_UIS_INITIALIZATION");
  stage_one=uis&&!strcmp(uis,"1")&&!getenv("LINUX_DISPLAY_BOOTSTRAP_STAGE");
#endif
  if(!stage_one){ extern void linux_display_stage_reap_drop(void); linux_display_stage_reap_drop(); }   /* SEC-2571 N2 */
  int policy=stage_one?0:linux_display_guest_policy(1);if(policy)return policy;}
#ifdef ARM_UIS_INITIALIZATION
 {
  const char *uis=getenv("LINUX_DISPLAY_UIS_INITIALIZATION"),*stage=getenv("LINUX_DISPLAY_BOOTSTRAP_STAGE");
  if(uis&&!strcmp(uis,"1")) {
   if(!stage)return bootstrap_stage_one(argc,argv);
   if(strcmp(stage,"2"))return 19;
   int rc=bootstrap_stage_two();
   if(rc){fprintf(stderr,"linux-display bootstrap-stage two failed %d\n",rc);return 20;}
  }
 }
#endif
#ifdef ARM_UIS_INITIALIZATION
 {
  /* lab 4 L4-0056: the runner asks for early children (LINUX_DISPLAY_EARLY_CHILDREN=1) only on this stage-two path,
   * where the registry this image serves already exists. The switch never reaches a child. */
  const char *early=getenv("LINUX_DISPLAY_EARLY_CHILDREN");int want=early&&!strcmp(early,"1");
  if(early&&unsetenv("LINUX_DISPLAY_EARLY_CHILDREN"))return 2;
  const char *uis=getenv("LINUX_DISPLAY_UIS_INITIALIZATION");
  if(want&&uis&&!strcmp(uis,"1"))return early_children_main(argc,argv);
 }
#endif
 /* lab 2 C55: the device host serves the registry and its jobs only; a device generation registers its registry with it */
 device_host=env_is("LINUX_DISPLAY_DEVICE_HOST","1"); device_child=env_is("LINUX_DISPLAY_DEVICE_CHILD","1");
 extern int linux_display_start_registry_only(void); extern void linux_display_device_register_child(void);
 int rc=device_host?linux_display_start_registry_only():linux_display_start("/frames/display.rgba");
 if(rc){fprintf(stderr,"linux-display startup failed %d\n",rc);return 3;}
 if(device_child)linux_display_device_register_child();
 { extern int linux_display_start_diagnosticd_stub(void);
   const char *ds=getenv("LINUX_DISPLAY_DIAGNOSTICD_STUB");
   if(ds&&!strcmp(ds,"1")){ int dr=linux_display_start_diagnosticd_stub(); unsetenv("LINUX_DISPLAY_DIAGNOSTICD_STUB"); if(dr)return 14; } }
 if(device_child){ int b=standby_bind(&argc,&argv);   /* lab 3 v194: a standby generation waits here for its app */
   if(b<0){
#ifdef ARM_UIS_INITIALIZATION
    linux_display_finish();
#endif
    return 0; }
   if(b)return b; }
 if((rc=child_service_environment())||(rc=mldr_environment(argv))||(rc=spawn_daemons(argv)))return rc;
 if(device_host)return device_host_loop(argc,argv);   /* lab 2 C55: the device host serves its registry and jobs from here on */
 if((rc=app_child_environment()))return rc;
 char **child=app_child_argv(argc,argv);if(!child)return 5;
#ifdef ARM_UIS_INITIALIZATION
 /* lab 4 L4-0141: a device generation's app may be replaced in place (app-only); every other launch is unchanged */
 extern int linux_display_app_only_capable(void);
 if(device_child&&linux_display_app_only_capable()){
  long pid=linux_display_spawn_child(argv[1],child,"/frames/client-pid.txt",1);
  secret_argv_spawned(1);   /* metal-16 */
  if(pid<0)rc=(int)-pid;
  else{app_only_mark_ready();rc=app_child_wait_loop(argv[1],child,pid);}
 } else
#endif
 { /* linux_display_argv, with this process's __mldr_secret_argv dropped between the exec and the wait (metal-16) */
  long pid=linux_display_spawn_child(argv[1],child,"/frames/client-pid.txt",1);
  secret_argv_spawned(0);
  rc=pid<0?(int)-pid:linux_display_wait_child(pid); }
#ifdef ARM_UIS_INITIALIZATION
 linux_display_finish();
#endif
 free(child);return rc;
}
