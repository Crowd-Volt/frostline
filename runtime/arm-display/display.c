/* Process-local experimental software-display provider. It is not backboardd
 * and it is not the CARenderServer. Real XPC bootstrap lookup transfers real
 * Mach send rights: one for the bounded BKS screen-info endpoint describing
 * the actually allocated RGBA framebuffer below, and a separate one for the
 * bounded com.apple.CARenderServer responder. Unknown services and CA
 * operations return genuine errors; no Apple code is rewritten. An explicit
 * diagnostic switch can add a capture-only FrontBoard endpoint or a genuine
 * XPC transport listener. A separate opt-in serves an owned child's bounded
 * UIS initialization configuration through the genuine BS protocol; it creates
 * no foreground assertion, scene or input and is not a full FrontBoard host.
 */
#include <mach/mach.h>
#include <mach/ndr.h>
#include <xpc/xpc.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <math.h>
#include <pthread.h>
#ifdef ARM_HID_DELIVERY_REFUSAL
#include <CoreFoundation/CoreFoundation.h>
#endif
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <dirent.h>   /* lab 4 L4-0141: app-only evidence archive */
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include "bootstrap_wire.h"
#include "bootstrap_evidence.h"
#include "held_refusal.h"
#include "touch_asker.h"

/* The reserved MachService's owner is the spawned job; the process that actually
 * checks in is that job or a descendant of it (mldr execs the real binary), so
 * walk the parent chain through the vchroot /proc, bounded, and cache a hit. */
static int pid_owner_match(long pid,long owner) {
	static long cached_pid, cached_owner;
	static int cached_ok;
	char path[160], buf[512];
	if(cached_ok&&cached_owner==owner&&cached_pid==pid) return 1;
	for(int depth=0; depth<8 && pid>1; depth++) {
		if(pid==owner) { cached_ok=1; cached_owner=owner; cached_pid=pid; return 1; }
		snprintf(path,sizeof(path),"/Volumes/SystemRoot/proc/%ld/stat",pid);
		FILE *f=fopen(path,"r");
		if(!f) { fprintf(stderr,"linux-display pidmatch-fail pid=%ld depth=%d errno=%d path=%s\n",pid,depth,errno,path); return 0; }
		if(!fgets(buf,sizeof(buf),f)) { fclose(f); return 0; }
		fclose(f);
		char *p=strrchr(buf,')');
		if(!p) return 0;
		long ppid=0;
		if(sscanf(p+2,"%*c %ld",&ppid)!=1) { fprintf(stderr,"linux-display pidmatch-parse-fail pid=%ld buf=%.40s\n",pid,buf); return 0; }
		pid=ppid;
	}
	/* lab 2 t61 C168: bounded; the walk runs once per reserved name per request (MEASURED t61: 9.4M lines in one session) */
	{ static unsigned long ended; if(ended++<64||ended%100000==0)fprintf(stderr,"linux-display pidmatch-chain-ended pid=%ld owner=%ld n=%lu\n",pid,owner,ended); }
	return 0;
}

/* PID and its parents, nearest first, into OUT: how many, at most MAX. 0: the process is gone. */
static int pid_chain(long pid,long *out,int max) {
	int n=0; char path[160], buf[512];
	while(n<max&&pid>1) {
		snprintf(path,sizeof(path),"/Volumes/SystemRoot/proc/%ld/stat",pid);
		FILE *f=fopen(path,"r"); char *p=NULL; long up=0;
		if(f){ p=fgets(buf,sizeof(buf),f)?strrchr(buf,')'):NULL; fclose(f); }
		if(!p||sscanf(p+2,"%*c %ld",&up)!=1)break;
		out[n++]=pid; pid=up;
	}
	return n;
}

/* lab 2 C104: launchd socket activation. A hosted job whose plist declares Sockets calls launch_activate_socket(name), which
 * libxpc sends as a routine-805 check-in with flags 0x20; launchd answers {error 0, "port": array of the socket's fds}
 * (23F77 libxpc launch_activate_socket reads "port" as an XPC array and dups each fd). run.py passes the declared sockets as
 * LINUX_DISPLAY_JOB_SOCKETS=<name>=<SecureSocketWithKey>,... (Unix sockets only). Each socket is created once, on the job's
 * first activation (bound and listening at launchd_socket_path(), the same path launcher.c exports in the key's variable),
 * and kept open here, so a relaunched job gets the same listener, as launchd keeps it across job exits. Only a hosted job's
 * process (the owner of a reserved name) is answered; any other sender keeps the 124 below. */
#include <sys/socket.h>
#include <sys/un.h>
#include <signal.h>   /* lab 2 C105: kill(pid,0) liveness of per-pid service owners */
#include <time.h>
/* lab 2 t139 (census of fixed limits, 11-18, "Make them loud"): one line per refusal of a fixed bound, at the first hit and every
 * power of two after (n = total), and once with action=high-water at 75 % of the bound. Shared format across lanes. */
static void fl_limit_line(const char *name,long value,long limit,const char *action,unsigned n){
 struct timespec ts;clock_gettime(CLOCK_MONOTONIC,&ts);
 fprintf(stderr,"frostline-limit-hit name=%s lane=lab2 pid=%d proc=%s value=%ld limit=%ld real=unbounded action=%s n=%u t_us=%llu\n",
         name,(int)getpid(),getprogname(),value,limit,action,n,(unsigned long long)ts.tv_sec*1000000ull+(unsigned long long)ts.tv_nsec/1000ull);
}
static void fl_limit_hit(const char *name,long value,long limit,const char *action,unsigned *n){
 unsigned k=__atomic_add_fetch(n,1,__ATOMIC_RELAXED);if(!(k&(k-1)))fl_limit_line(name,value,limit,action,k);
}
static void fl_limit_level(const char *name,long value,long limit,int *hw){
 if(value*4>=limit*3&&!__atomic_exchange_n(hw,1,__ATOMIC_RELAXED))fl_limit_line(name,value,limit,"high-water",1);
}
static struct { char name[129]; int fd; } launchd_sockets[16];
static int launchd_sockets_n;
static int launchd_socket_path(const char *name,char *out,size_t n) {
 const char *d=getenv("LINUX_DISPLAY_JOB_SOCKET_DIR");   /* launcher.c made it */
 return d&&*d&&snprintf(out,n,"%s/%s",d,name)<(int)n&&strlen(out)<sizeof(((struct sockaddr_un *)0)->sun_path)?0:-1;
}
static int launchd_socket_declared(const char *name) {
 const char *list=getenv("LINUX_DISPLAY_JOB_SOCKETS"); size_t nl=strlen(name);
 for(const char *q=list;q&&*q;){ const char *e=strchr(q,','); size_t n=e?(size_t)(e-q):strlen(q); const char *eq=memchr(q,'=',n);
   size_t k=eq?(size_t)(eq-q):n; if(k==nl&&!strncmp(q,name,nl))return 1; q=e?e+1:NULL; }
 return 0;
}
/* Whether PID or one of its parents is a job that has a name here. Its parents are read once for all the names: read anew for each, as it was, one
 * question of an app with a hundred services of iOS beside it held the registry for 40 ms, and the log got a line for each name (MEASURED). */
static int pid_owns_a_name(long pid) {
 long up[9]={pid}; int rn=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),n=pid>1?1+pid_chain(pid,up+1,8):0;
 for(int i=0;i<rn;i++)for(int k=0;k<n;k++)if(bootstrap_reserved[i].owner>0&&bootstrap_reserved[i].owner==up[k])return 1;
 return 0;
}
static int launchd_socket_sender_hosted(long pid) {
 if(bootstrap_webkit_is_helper(pid))return 1;
 return pid_owns_a_name(pid);
}
static int launchd_socket_fd(const char *name,int *err) {
 for(int i=0;i<launchd_sockets_n;i++)if(!strcmp(launchd_sockets[i].name,name))return launchd_sockets[i].fd;
 if(launchd_sockets_n>=(int)(sizeof(launchd_sockets)/sizeof(launchd_sockets[0]))){ *err=ENOSPC; return -1; }
 struct sockaddr_un a; memset(&a,0,sizeof(a)); a.sun_family=AF_UNIX; a.sun_len=sizeof(a);
 if(launchd_socket_path(name,a.sun_path,sizeof(a.sun_path))){ *err=ENAMETOOLONG; return -1; }
 unlink(a.sun_path);
 int fd=socket(AF_UNIX,SOCK_STREAM,0); if(fd<0){ *err=errno; return -1; }
 if(bind(fd,(struct sockaddr *)&a,sizeof(a))||listen(fd,SOMAXCONN)){ *err=errno; close(fd); return -1; }
 snprintf(launchd_sockets[launchd_sockets_n].name,sizeof(launchd_sockets[0].name),"%s",name);
 launchd_sockets[launchd_sockets_n++].fd=fd;
 fprintf(stderr,"linux-display launchd-socket-created name=%s path=%s fd=%d\n",name,a.sun_path,fd);
 return fd;
}

/* lab 2 C105: launchd per-pid Mach services (bootstrap_check_in2 / bootstrap_look_up2 with a target pid). AXRuntime registers
 * each process's accessibility server under com.apple.iphone.axserver in its own per-pid namespace
 * (_AXUIElementRegisterServerWithRunLoopInternal -> _AXUIElementCreateMachPort: check-in, else register), and its clients find a
 * process's server with a lookup of that name plus the target pid (testmanagerd: "AX Lookup problem ... PID:<pid>"). Names in
 * LINUX_DISPLAY_PERPID_SERVICES (comma list; run.py sets com.apple.iphone.axserver for UI test runs) are kept per sender pid:
 * a check-in of such a name gets a fresh receive right (the sender's own), a lookup with targetpid P gets P's send right, and
 * a lookup of P with none answers 124 (BOOTSTRAP_UNKNOWN_SERVICE to the caller), as launchd. A pid that checks in
 * com.apple.iphone.axserver is appended to LINUX_DISPLAY_AX_APPS (the system-wide AX server's application list).
 * FROSTLINE_PERPID_SERVICES=0 (run.py) = off. */
static struct { char name[96]; long pid; mach_port_t send; } perpid_services[128];
static int perpid_services_n;
static int perpid_service_declared(const char *name) {
 const char *list=getenv("LINUX_DISPLAY_PERPID_SERVICES"); size_t nl=strlen(name);
 for(const char *q=list;q&&*q;){ const char *e=strchr(q,','); size_t n=e?(size_t)(e-q):strlen(q);
   if(n==nl&&!strncmp(q,name,nl))return 1; q=e?e+1:NULL; }
 return 0;
}
/* lab 3 v134: a process an application spawns itself is not an application. WebKit's WebContent and Networking processes
 * (the WebKit bridge starts them from the app) register their own com.apple.iphone.axserver like any UIKit process, and every
 * one was appended to LINUX_DISPLAY_AX_APPS, so the system-wide AX server answered the newest WebContent helper as the
 * frontmost application. testmanagerd then asked those helpers for their main window and waited ~60 s per request: S18-CodeApp
 * (VS Code with web views) hung in "Find the Target Application" (MEASURED lab 3 v134: app main thread idle, testmanagerd in
 * AXUIElementCopyAttributeValue for mainWindowForElement; the file listed the app then six WebKit helpers). On a device
 * backboardd's focused applications are scene owners. A pid whose parent chain (up to 4 levels, /proc stat) reaches a pid
 * already in the file is skipped; returns that listed pid, or 0. FROSTLINE_AX_APPS_ALL_PIDS=1 (run.py env) = old behaviour. */
static long ax_apps_listed_ancestor(const char *file,long pid) {
 const char *all=getenv("FROSTLINE_AX_APPS_ALL_PIDS"); if(all&&!strcmp(all,"1"))return 0;
 long listed[64];int n=0;char line[64];
 FILE *f=fopen(file,"r"); if(!f)return 0;
 while(n<64&&fgets(line,sizeof(line),f)){ long v=strtol(line,NULL,10); if(v>0)listed[n++]=v; }
 fclose(f);
 if(!n)return 0;
 long p=pid;
 for(int depth=0;depth<4&&p>1;depth++){
  char path[96],buf[512];snprintf(path,sizeof(path),"/Volumes/SystemRoot/proc/%ld/stat",p);
  FILE *sf=fopen(path,"r"); if(!sf)return 0;
  char *ok=fgets(buf,sizeof(buf),sf); fclose(sf); if(!ok)return 0;
  char *q=strrchr(buf,')'); long ppid=0; if(!q||sscanf(q+2,"%*c %ld",&ppid)!=1)return 0;
  for(int i=0;i<n;i++)if(listed[i]==ppid)return ppid;
  p=ppid;
 }
 return 0;
}
static mach_port_t perpid_service_find(const char *name,long pid) {
 for(int i=perpid_services_n-1;i>=0;i--)if(perpid_services[i].pid==pid&&!strcmp(perpid_services[i].name,name))return perpid_services[i].send;
 return MACH_PORT_NULL;
}
/* returns the new receive right (the caller moves it in the reply), or MACH_PORT_NULL */
/* C126: the system-wide host AX server also owns an application element at its real pid. Alias its send
 * right into that pid's namespace; the receive right still moves only to the authenticated owning job. */
static int perpid_service_alias(const char *name,long pid,mach_port_t port){
 if(!perpid_service_declared(name)||!MACH_PORT_VALID(port)||pid<=0)return EINVAL;
 int slot=-1;for(int i=0;i<perpid_services_n;i++)if(perpid_services[i].pid==pid&&!strcmp(perpid_services[i].name,name)){slot=i;break;}
 if(slot<0){if(perpid_services_n>=128)return ENOSPC;slot=perpid_services_n++;}
 if(mach_port_mod_refs(mach_task_self(),port,MACH_PORT_RIGHT_SEND,1))return EIO;
 if(perpid_services[slot].send)mach_port_deallocate(mach_task_self(),perpid_services[slot].send);
 snprintf(perpid_services[slot].name,sizeof(perpid_services[slot].name),"%s",name);
 perpid_services[slot].pid=pid;perpid_services[slot].send=port;return 0;
}
static mach_port_t perpid_service_checkin(const char *name,long pid) {
 if(strlen(name)>=sizeof(perpid_services[0].name))return MACH_PORT_NULL;
 mach_port_t port=MACH_PORT_NULL;
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port))return MACH_PORT_NULL;
 if(mach_port_insert_right(mach_task_self(),port,port,MACH_MSG_TYPE_MAKE_SEND)){ mach_port_mod_refs(mach_task_self(),port,MACH_PORT_RIGHT_RECEIVE,-1); return MACH_PORT_NULL; }
 int slot=-1;
 for(int i=0;i<perpid_services_n;i++)if(perpid_services[i].pid==pid&&!strcmp(perpid_services[i].name,name))slot=i;
 if(slot<0){
  if(perpid_services_n>=(int)(sizeof(perpid_services)/sizeof(perpid_services[0]))){   /* bound: reuse the oldest dead pid's slot */
   for(int i=0;i<perpid_services_n&&slot<0;i++)if(kill((pid_t)perpid_services[i].pid,0)&&errno==ESRCH)slot=i;
   if(slot<0){ mach_port_mod_refs(mach_task_self(),port,MACH_PORT_RIGHT_RECEIVE,-1); mach_port_deallocate(mach_task_self(),port); return MACH_PORT_NULL; }
  } else slot=perpid_services_n++;
 }
 if(perpid_services[slot].send)mach_port_deallocate(mach_task_self(),perpid_services[slot].send);
 snprintf(perpid_services[slot].name,sizeof(perpid_services[0].name),"%s",name);
 perpid_services[slot].pid=pid; perpid_services[slot].send=port;
 if(!strcmp(name,"com.apple.iphone.axserver")){ const char *f=getenv("LINUX_DISPLAY_AX_APPS");
  long listed=f&&*f?ax_apps_listed_ancestor(f,pid):0;   /* lab 3 v134 */
  if(listed>0)fprintf(stderr,"linux-display ax-apps skip-helper pid=%ld listed-ancestor=%ld\n",pid,listed);
  else { FILE *af=f&&*f?fopen(f,"a"):NULL; if(af){ fprintf(af,"%ld\n",pid); fclose(af); } } }
 return port;
}

/* lab 2 C55: device host state (see linux_display_start_registry_only). A device generation keeps a send right to the device
 * registry (registry_parent) and the device host's pid; the device host keeps the current generation's registry
 * (registry_child, registered by that generation's DisplayHost) and the generation's pid. */
static mach_port_t registry_parent=MACH_PORT_NULL, registry_child=MACH_PORT_NULL;
static long device_host_pid, device_gen_pid, registry_child_pid;
static int device_host_mode;
static pthread_mutex_t device_lock=PTHREAD_MUTEX_INITIALIZER;
#define CA_DISPLAY_WIRE_MACH
#include "ca_display_wire.h"
#include "ca_display_info.h"
#include "screen_geometry.h"
#include "secondary_open_auth.h"
#ifdef ARM_UIS_INITIALIZATION
#include "../arm-uis-initialization/listener.h"
#ifdef ARM_FRONTBOARD_PROVIDER
#include "../arm-frontboard-provider/provider_bridge.h"
#ifdef ARM_HID_DELIVERY_REFUSAL
#include "../arm-hid-delivery/hid_delivery.h"
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
#ifndef ARM_HID_DELIVERY_REFUSAL
#error "BKKeyboardService requires the existing HID domain"
#endif
#include "../arm-keyboard-service/keyboard_service.h"
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
#ifndef ARM_HID_DELIVERY_REFUSAL
#error "the HID Observer service shares the HID delivery domain"
#endif
#include "../arm-hid-delivery/hid_observer.h"
#endif
#ifdef ARM_GENUINE_CA
#include "../arm-genuine-ca/genuine_ca_startup.h"
#endif
#ifdef ARM_IOHID_TRANSPORT
#include "../arm-iohid-transport/iohid_transport.h"
#ifdef ARM_IOHID_TRANSPORT_PUBLISH
#include "../arm-iohid-transport/iohid_scratch_serializer.h"
#include "../arm-iohid-transport/iohid_touch_injector.h"
#endif
#endif
#endif
#endif
#ifdef ARM_IOHID_TRANSPORT
#if !defined(ARM_GENUINE_CA) || !defined(ARM_FRONTBOARD_PROVIDER) || !defined(ARM_UIS_INITIALIZATION)
#error "the IOHID transport lease needs the genuine CA server, the host scene and the full child audit"
#endif
/* Opt-in owned com.apple.iohideventsystem transport. Separate from the BS HID
 * policy domain: own service right, own admission, own retirement. */
static struct cv_iohid_transport *iohid_transport;
static int iohid_transport_enabled;
static mach_port_t vs_hid_port_for(const audit_token_t *audit);   /* lab 2 C69 */
static _Atomic unsigned iohid_record_count;
static mach_port_t iohid_injector_port;   /* lab 2 C106: event-injector clients (testmanagerd), LINUX_DISPLAY_IOHID_INJECTOR=1 */
#endif
/* The IOHID commit holds this owner gate after private serialization.
 * Owner state stores/admission withdrawal use the same gate. Lock order is
 * transport -> owner; retirement releases owner before entering transport. */
#ifdef ARM_IOHID_TRANSPORT
static pthread_mutex_t iohid_owner_lease_lock=PTHREAD_MUTEX_INITIALIZER;
#define IOHID_LEASE_STORE(field,value,order) do { \
 pthread_mutex_lock(&iohid_owner_lease_lock); \
 atomic_store_explicit(&(field),(value),(order)); \
 pthread_mutex_unlock(&iohid_owner_lease_lock); \
} while(0)
#else
#define IOHID_LEASE_STORE(field,value,order) atomic_store_explicit(&(field),(value),(order))
#endif
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* All admission revocation and owned final-copy eligibility share this outer
 * lock. IOHID's owner lock is nested after it, never the reverse. */
static pthread_mutex_t frontboard_lease_lock=PTHREAD_MUTEX_INITIALIZER;
#endif
static inline void frontboard_admit_service(mach_port_t port) {
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
 pthread_mutex_lock(&frontboard_lease_lock);
#endif
#ifdef ARM_IOHID_TRANSPORT
 pthread_mutex_lock(&iohid_owner_lease_lock);
#endif
 bootstrap_admit_frontboard_observer(port);
#ifdef ARM_IOHID_TRANSPORT
 pthread_mutex_unlock(&iohid_owner_lease_lock);
#endif
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
 pthread_mutex_unlock(&frontboard_lease_lock);
#endif
}
#ifdef ARM_GENUINE_CA_FIRST_FRAME
#if !defined(ARM_GENUINE_CA) || !defined(ARM_FRONTBOARD_PROVIDER) || !defined(ARM_UIS_INITIALIZATION)
#error "the first-frame lease needs the genuine CA server, the host scene and the full child audit"
#endif
#endif
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
#ifndef ARM_GENUINE_CA_FOLLOW_SCENE
#error "the owned portrait compositor requires the follow-scene build"
#endif
#endif
extern mach_port_t bootstrap_port;
extern xpc_object_t xpc_pipe_create_reply_from_port(mach_port_t);
extern int xpc_pipe_routine_reply(xpc_object_t);
extern void xpc_dictionary_set_mach_send(xpc_object_t, const char *, mach_port_t);
static mach_port_t registry, display, ca, frontboard_observer;
static void *framebuffer;
/* canon4.2: the owned screen is screen_geometry.h, at 1x. device-sizes step 1: its size is the device profile's
 * (FROSTLINE_SCREEN_PT; default 402x874), read once by screen_geometry_init before anything is sized from it. */
static uint32_t width, height;
static const uint32_t scale=FL_SCREEN_SCALE;
/* 0, or EINVAL for a malformed FROSTLINE_SCREEN_PT / FROSTLINE_SCREEN_SAFE (the device does not start) */
static int screen_geometry_init(void) {
 if(!fl_screen_geometry_valid()){
  fprintf(stderr,"linux-display screen-size refused FROSTLINE_SCREEN_PT=%s FROSTLINE_SCREEN_SAFE=%s\n",
   getenv("FROSTLINE_SCREEN_PT")?getenv("FROSTLINE_SCREEN_PT"):"(unset)",getenv("FROSTLINE_SCREEN_SAFE")?getenv("FROSTLINE_SCREEN_SAFE"):"(unset)");
  return EINVAL;}
 width=(uint32_t)FL_FRAMEBUFFER_W;height=(uint32_t)FL_FRAMEBUFFER_H;
 static int asked;   /* a phone with two screens starts as its posture says: one that is folded lights the outer screen from the first picture */
 fl_posture p;
 if(!asked++&&fl_screens(NULL)&&fl_posture_read(open(FL_POSTURE_FILE,FL_POSTURE_OPEN),&p))fl_screen_light(p.screen->w,p.screen->h);
 return 0;
}
static pthread_t registry_thread, display_thread, ca_thread, frontboard_observer_thread;
enum { FRONTBOARD_XPC_MAX_PEERS=4, FRONTBOARD_XPC_MAX_MESSAGES=8 };
static dispatch_queue_t frontboard_xpc_queue;
static xpc_connection_t frontboard_xpc_listener, frontboard_xpc_peers[FRONTBOARD_XPC_MAX_PEERS];
static xpc_endpoint_t frontboard_xpc_endpoint;
static mach_port_t frontboard_xpc_port;
static xpc_object_t frontboard_xpc_messages[FRONTBOARD_XPC_MAX_MESSAGES];
static unsigned frontboard_xpc_peer_count, frontboard_xpc_message_count;
static unsigned frontboard_xpc_listener_errors, frontboard_xpc_peer_overflows;
static unsigned frontboard_xpc_peer_errors[FRONTBOARD_XPC_MAX_PEERS];
static int frontboard_xpc_peer_cancelled[FRONTBOARD_XPC_MAX_PEERS];
#ifdef ARM_UIS_INITIALIZATION
static int uis_initialization;
static void *uis_listener_owner;
static _Atomic long uis_actual_child;
static void touch_word_new_app(void);
static _Atomic int uis_child_alive,uis_audit_state;
static audit_token_t uis_expected_audit; /* immutable after release publication */
static _Atomic unsigned uis_record_count;
#ifdef ARM_FRONTBOARD_PROVIDER
static int frontboard_provider_enabled, frontboard_framebuffer_fd=-1;
static void *frontboard_provider_owner;
/* lab 2 C51: scene actions for the hosted app (notification_settings.m: willPresent / notification responses). */
__attribute__((visibility("default"))) int cv_display_send_scene_actions(void *actions) {
#ifdef ARM_FRONTBOARD_PROVIDER
 void *owner=frontboard_provider_owner;
 return owner?cv_provider_bridge_send_actions(owner,actions):EAGAIN;
#else
 (void)actions;return ENOSYS;
#endif
}
#ifdef ARM_HID_DELIVERY_REFUSAL
static void *hid_delivery_owner;
static int hid_delivery_enabled;
#ifdef ARM_BKS_KEYBOARD_SERVICE
static void *keyboard_service_owner;
static int keyboard_service_enabled;
#endif
/* Snapshot readers and final release share this handle-lifetime guard. */
static pthread_mutex_t hid_policy_owner_lock=PTHREAD_MUTEX_INITIALIZER;
/* +1 genuine workspace listener endpoint for the HID scene-token binding;
 * guarded so final release cannot race a binding read. */
static pthread_mutex_t hid_binding_lock=PTHREAD_MUTEX_INITIALIZER;
static void *hid_scene_endpoint;
static void hid_release_delivery_owner(void);
static int hid_read_live_lease(void *unused,const audit_token_t *child,uint64_t *generation);
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
static void *hid_observer_owner;
#endif
#ifdef ARM_GENUINE_CA
/* Opt-in genuine QuartzCore render server: its returned right is the published
 * com.apple.CARenderServer and the owner stays retained until process exit. */
static int genuine_ca_enabled;
static void *genuine_ca_owner;
static struct cv_gca_startup_result genuine_ca;
#endif
static _Atomic uint64_t frontboard_resource_generation;
/* lab 3 v177 (whole-stack review of #1104): every lease generation move (a re-publish or a retirement) wakes the genuine CA clock
 * and ends its rest beat (genuine_ca_output.m cv_gca_pacing_rest_break), so the bridge's lease check runs at once instead of at
 * the next 5 s beat. Called after the lease lock is released; the wake only queues kicks. NULL in images without the clock. */
static void frontboard_generation_moved(void){
 static void (*_Atomic brk)(int); static _Atomic int looked;
 if(!atomic_exchange(&looked,1))atomic_store(&brk,(void (*)(int))dlsym(RTLD_MAIN_ONLY,"cv_gca_pacing_rest_break"));
 void (*b)(int)=atomic_load(&brk);if(b)b(0);
}
static _Atomic int frontboard_resource_live, frontboard_self_init_refused;
#ifdef ARM_GENUINE_CA_FIRST_FRAME
/* Lease and retirement share this lock: a copy into the framebuffer and the
 * retirement of its generation never overlap. File identity is captured at
 * mmap time; the mapping and fd are never unmapped/closed before exit. */
#ifndef ARM_GENUINE_CA_OWNED_PORTRAIT
static pthread_mutex_t frontboard_lease_lock=PTHREAD_MUTEX_INITIALIZER;
#endif
static dev_t frontboard_framebuffer_dev;
static ino_t frontboard_framebuffer_ino;
static int frontboard_with_lease(void *unused,const struct cv_provider_resource *expected,const audit_token_t *child,
 int (*copy)(void *,const struct cv_provider_resource *),void *context);
#endif
/* Exactly one allocation in this provider process. Generation 1 is assigned
 * at registration; retirement makes it permanently unavailable, never reused. */
static int frontboard_read_resource(void *unused,struct cv_provider_resource *out);
#endif
#endif
/* The provider-owned out-of-line page: page-aligned vm_allocate region kept
 * by the sender (deallocate false on send), holding the verified binary
 * plist enumeration blob and a canonical copy for post-send comparison. */
static vm_address_t ca_ool_page;
static unsigned char ca_ool_canonical[CA_BPLIST_MAX];
static mach_msg_size_t ca_ool_len;
static struct ca_display_info_resource ca_mode_resource;
static char ca_display_uuid[37];
static void die(const char *name, int rc) {
 fprintf(stderr,"linux-display fatal %s=%d\n",name,rc);fflush(stderr);_exit(90);
}
/* Active density r2: the raw bootstrap request files go to /frames/bootstrap/, not /frames itself. Under Darling every
 * missed path lookup re-reads the whole parent directory, and /frames is probed many times a second (the app ~38/s and a
 * DocumentManager plug-in ~40/s, MEASURED r1 strace); the up to 512 request files were ~490 of /frames' ~730 entries
 * (MEASURED r2, Bark after 3 taps). LINUX_DISPLAY_BOOTSTRAP_FLAT=1 (runner: FROSTLINE_BOOTSTRAP_EVIDENCE_DIR=0) keeps the
 * flat names; so does a directory the guest made unusable. The device-host mode keeps /device/bootstrap-<n>.msg. The layout,
 * the pinned directory and the advisory failure handling are bootstrap_evidence.h's (bootstrap_evidence_store; review of #1179):
 * a failure to keep evidence is reported here and the request is answered all the same. Only the bootstrap thread calls this. */
static void bootstrap_evidence_keep(unsigned index,const void *bytes,size_t length) {
 static struct bootstrap_evidence ev;static int ready,reported;
 if(!ready){const char *flat=getenv("LINUX_DISPLAY_BOOTSTRAP_FLAT");
  bootstrap_evidence_init(&ev,"/frames",device_host_mode?"/device":NULL,flat&&!strcmp(flat,"1"));ready=1;}
 int err=bootstrap_evidence_store(&ev,index,bytes,length);
 if(ev.state==2&&ev.pin_errno&&reported<1){reported=1;fprintf(stderr,"linux-display bootstrap-evidence-dir-unusable errno=%d flat=1\n",ev.pin_errno);}
 if(err){static unsigned failed;if(failed++<8)fprintf(stderr,"linux-display bootstrap-evidence-unavailable index=%u errno=%d\n",index,err);}
}
#ifdef ARM_UIS_INITIALIZATION
/* Frostline reliability: per-kind evidence cap. Each distinct "event" kind keeps its first
 * UIS_KIND_FILES rows as files; later rows of that kind are count-only (frostline-uis-counts.json
 * plus one stderr echo), so routine per-gesture rows cannot exhaust the finite bound. The
 * injector's plan control rows (frostline-plan-start/-done) keep UIS_PLAN_KIND_FILES each: the
 * driver also reads /frames/frostline-plan-result-<n>.json, so a long session degrades to
 * result files instead of ending at the bound (2*256 + 96*4 = 896 < 1024 rows). */
enum { UIS_KIND_FILES=4, UIS_PLAN_KIND_FILES=256, UIS_KIND_SLOTS=96, UIS_KIND_NAME=48 };
static struct { char kind[UIS_KIND_NAME]; unsigned files; unsigned long long counted; } uis_kinds[UIS_KIND_SLOTS];
static unsigned uis_kind_used;
static unsigned long long uis_counted_total;
static pthread_mutex_t uis_kind_lock=PTHREAD_MUTEX_INITIALIZER;
static void uis_kind_of(const char *bytes,size_t length,char *out) {
 static const char key[]="\"event\":\"";const size_t klen=sizeof(key)-1;
 snprintf(out,UIS_KIND_NAME,"(no-event)");
 for(size_t i=0;i+klen<length;i++){
  if(memcmp(bytes+i,key,klen))continue;
  size_t j=i+klen,n=0;while(j<length&&bytes[j]!='"'&&n<UIS_KIND_NAME-1)out[n++]=bytes[j++];
  out[n]=0;return;
 }
}
/* Returns 1 when the row should be written as an evidence file, 0 when it was counted. */
static int uis_kind_admit(const char *bytes,size_t length) {
 char kind[UIS_KIND_NAME];uis_kind_of(bytes,length,kind);
 unsigned cap=strncmp(kind,"frostline-plan-",15)?UIS_KIND_FILES:UIS_PLAN_KIND_FILES;
 pthread_mutex_lock(&uis_kind_lock);
 unsigned k=0;while(k<uis_kind_used&&strcmp(uis_kinds[k].kind,kind))k++;
 if(k==uis_kind_used){
  if(uis_kind_used==UIS_KIND_SLOTS){pthread_mutex_unlock(&uis_kind_lock);return 1;}
  snprintf(uis_kinds[k].kind,UIS_KIND_NAME,"%s",kind);uis_kind_used++;
 }
 if(uis_kinds[k].files<cap){uis_kinds[k].files++;pthread_mutex_unlock(&uis_kind_lock);return 1;}
 unsigned long long n=++uis_kinds[k].counted;uis_counted_total++;
 char summary[8192];size_t off=0;
 off+=(size_t)snprintf(summary+off,sizeof(summary)-off,"{\"event\":\"frostline-uis-counts\",\"files_per_kind\":%d,\"counted_total\":%llu,\"kinds\":{",UIS_KIND_FILES,uis_counted_total);
 for(unsigned q=0;q<uis_kind_used&&off<sizeof(summary)-128;q++)
  off+=(size_t)snprintf(summary+off,sizeof(summary)-off,"%s\"%s\":[%u,%llu]",q?",":"",uis_kinds[q].kind,uis_kinds[q].files,uis_kinds[q].counted);
 if(off<sizeof(summary)-4)off+=(size_t)snprintf(summary+off,sizeof(summary)-off,"}}\n");
 pthread_mutex_unlock(&uis_kind_lock);
 int fd=open("/frames/.frostline-uis-counts.tmp",O_WRONLY|O_CREAT|O_TRUNC,0600);
 if(fd>=0){if(write(fd,summary,off)!=(ssize_t)off){}close(fd);rename("/frames/.frostline-uis-counts.tmp","/frames/frostline-uis-counts.json");}
 fprintf(stderr,"linux-display uis-row-counted kind=%s n=%llu %.*s\n",kind,n,(int)(length>512?512:length),bytes);
 return 0;
}
static _Atomic unsigned uis_record_base;   /* lab 4 L4-0141: the first row index of the current app child */
static void uis_record_json(void *unused,const char *bytes,size_t length) {
 (void)unused;
#ifdef ARM_GENUINE_CA_FOLLOW_SCENE
 const size_t evidence_limit=65536;
#else
 const size_t evidence_limit=8192;
#endif
 if(!bytes||!length||length>evidence_limit)die("uis-evidence-size",EINVAL);
 if(!uis_kind_admit(bytes,length))return;
 unsigned index=atomic_fetch_add_explicit(&uis_record_count,1,memory_order_relaxed);
 unsigned bound=64;
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled)bound=160;
#endif
#ifdef ARM_UIS_EVIDENCE_BOUND
 /* Text-field focus churn writes 4 rows per keyboard change; 160 rows ended text-input
  * runs (lab 3 flow32). The UI recipe raises the bound (runner: ARM_UIS_EVIDENCE_BOUND=1024). */
 bound=ARM_UIS_EVIDENCE_BOUND;
#endif
 /* lab 4 L4-0141: the bound counts this app child's rows (an app-only replacement moves the base); file indexes stay unique */
 { unsigned base=atomic_load_explicit(&uis_record_base,memory_order_acquire);
   if(index>=base&&index-base>=bound)die("uis-evidence-bound",ENOSPC); }
 char path[96];snprintf(path,sizeof(path),"/frames/uis-initialization-%u.json",index);
 FILE *file=fopen(path,"wbx");if(!file)die("uis-evidence-open",errno);
 if(fwrite(bytes,1,length,file)!=length||fputc('\n',file)==EOF||fclose(file))die("uis-evidence-write",EIO);
}



/* lab 2 L2-LS-0018: launchd semantics for hosted jobs (relaunch on crash, demand launch after a clean exit).
 * launchd keeps every MachServices receive right across the job's lifetime: before a job checks in, it asks the
 * kernel for a port-destroyed notification on each right, so when the job dies its receive rights (with the messages
 * queued on them) come back to launchd, and clients' send rights stay valid. Then it launches the job again: at
 * once for a crash (throttled), or on the next demand for a job that exited by itself. MEASURED (lab 2 ls19): the
 * genuine lsd asked containermanagerd for its system container during containermanagerd's own startup, aborted, and
 * was never started again, so LaunchServices stayed down for the whole launch. Opt-in per job (the launcher arms only
 * the tags it is told to relaunch); every other reserved name is unchanged. */
#include <mach/notify.h>
#include <limits.h>
#include "../arm-genuine-ca/dh_image.h"   /* lab 2 t176: dh_code_same (pinned code bytes with a cached image) */
#include "../arm-genuine-ca/file_digest.h"   /* fl_files_checked: the frameworks the runner has checked */
static mach_port_t job_notify_port;
static pthread_once_t job_notify_once=PTHREAD_ONCE_INIT;
_Static_assert(offsetof(mach_port_destroyed_notification_t,trailer)==40,"port-destroyed notification: header, body, one descriptor");
void (*linux_display_job_demand_hook)(long old_owner);
extern int linux_display_job_start_wanted(const char *name,long owner,long sender,int (*chain)(long,long *,int));   /* launcher.c */
extern int linux_display_service_kept_in(const char *name,long sender,int (*chain)(long,long *,int));
extern int linux_display_service_take_in(const char *name,long sender,int (*chain)(long,long *,int));
extern int linux_display_service_declared(const char *name,long sender,int (*chain)(long,long *,int));
extern void linux_display_service_missing(const char *name,long sender,int (*chain)(long,long *,int));
extern int linux_display_job_is_service(long pid);
/* launchd starts an on-demand job from the first message on one of its rights, not only from a lookup: a client that kept
 * its connection (its send right) sends again and never looks the name up. Each returned right of a job whose names are
 * demand-armed (owner -pid) joins job_demand_set; the first message on it (left queued, MACH_RCV_LARGE) takes the right out
 * of the set and starts the job, whose check-in then moves the right, with that message, to it. The launcher arms a job's
 * rights (linux_display_job_demand_arm) once the job is idle (state 1), so the start it asks for is never refused as busy. */
static mach_port_t job_demand_set;
static pthread_once_t job_demand_once=PTHREAD_ONCE_INIT;
/* the reserved entry whose demand-armed right p is, or -1 */
static int job_demand_entry(mach_port_t p) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire);
 for(int i=0;i<n;i++) if(bootstrap_reserved[i].recv_port==p&&!bootstrap_reserved[i].moved)return i;
 return -1;
}
/* The names that were watched once. A phone reserves 409 names and watches some twenty; asking the kernel about each of the 409 for every
 * waiting message took 0.05 to 0.2 s while an app starts, and the services that its launch needs waited for it (MEASURED). */
static unsigned char job_demand_watched[BOOTSTRAP_RESERVED_MAX];
static void job_demand_fire(mach_port_t p) {
 mach_port_move_member(mach_task_self(),p,MACH_PORT_NULL);   /* out of the set first: the message stays queued for the job */
 int i=job_demand_entry(p);
 long owner=i<0?0:bootstrap_reserved[i].owner;
 fprintf(stderr,"linux-display job-demand-message name=%s old_owner=%ld\n",i<0?"?":bootstrap_reserved[i].name,owner<0?-owner:owner);
 if(owner<0&&linux_display_job_demand_hook)linux_display_job_demand_hook(-owner);
}
static void *job_demand_main(void *unused) {
 (void)unused;
 for(;;) {
  mach_msg_header_t h; memset(&h,0,sizeof(h));
  /* a buffer short of any message (no room for msgh_id): never taken, the kernel reports its size and port and leaves it queued */
  kern_return_t kr=mach_msg(&h,MACH_RCV_MSG|MACH_RCV_LARGE,0,(mach_msg_size_t)offsetof(mach_msg_header_t,msgh_id),job_demand_set,
                            MACH_MSG_TIMEOUT_NONE,MACH_PORT_NULL);
  if(kr==MACH_RCV_INTERRUPTED)continue;
  if(kr!=MACH_RCV_TOO_LARGE){ fprintf(stderr,"linux-display job-demand receive kr=%#x\n",kr); usleep(200000); continue; }
  if(h.msgh_local_port&&job_demand_entry(h.msgh_local_port)>=0){ job_demand_fire(h.msgh_local_port); continue; }
  /* No name reported (MEASURED lab 5: Darling leaves msgh_local_port 0 on MACH_RCV_TOO_LARGE): the set's members with a queued
   * message. mps_pset counts the sets a right is in (MEASURED: 1, not the set's name). A member that is no longer demand-armed
   * (a lookup started its job first) leaves the set as well, so its queued message cannot wake this loop again. */
  int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),fired=0;
  for(int all=0;all<2&&!fired;all++) for(int i=0;i<n;i++) if((all||__atomic_load_n(&job_demand_watched[i],__ATOMIC_ACQUIRE))&&!bootstrap_reserved[i].moved&&bootstrap_reserved[i].recv_port) {
   mach_port_status_t st; mach_msg_type_number_t cnt=MACH_PORT_RECEIVE_STATUS_COUNT; memset(&st,0,sizeof(st));
   if(mach_port_get_attributes(mach_task_self(),bootstrap_reserved[i].recv_port,MACH_PORT_RECEIVE_STATUS,(mach_port_info_t)&st,&cnt)||
      !st.mps_pset||!st.mps_msgcount)continue;
   if(bootstrap_reserved[i].owner<0)job_demand_fire(bootstrap_reserved[i].recv_port);
   else mach_port_move_member(mach_task_self(),bootstrap_reserved[i].recv_port,MACH_PORT_NULL);
   fired++;
  }
  if(!fired)usleep(50000);
 }
 return NULL;
}
static void job_demand_init(void) {
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_PORT_SET,&job_demand_set)){ job_demand_set=MACH_PORT_NULL; return; }
 pthread_t th; if(pthread_create(&th,NULL,job_demand_main,NULL)){ job_demand_set=MACH_PORT_NULL; return; }
 pthread_detach(th);
}
/* 1 when the first message on p, the right of name i, starts its job from now on (one that is queued already does at once), else 0 */
static int job_demand_watch(long i,mach_port_t p) {
 pthread_once(&job_demand_once,job_demand_init);
 __atomic_store_n(&job_demand_watched[i],1,__ATOMIC_RELEASE);   /* before the right can wake the loop above; it stays */
 if(!job_demand_set||!p)return 0;
 kern_return_t kr=mach_port_move_member(mach_task_self(),p,job_demand_set);
 if(kr)fprintf(stderr,"linux-display job-demand-watch-refused port=%u kr=%#x\n",p,kr);
 return !kr;
}
/* Watch the rights job <pid> left behind (owner -pid, back with this provider) for a message. Returns how many. */
int linux_display_job_demand_arm(long pid) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),armed=0;
 for(int i=0;i<n;i++) if(pid>0&&bootstrap_reserved[i].owner==-pid&&!bootstrap_reserved[i].moved&&bootstrap_reserved[i].recv_port) {
  job_demand_watch(i,bootstrap_reserved[i].recv_port); armed++; }
 fprintf(stderr,"linux-display job-demand-arm owner=%ld rights=%d\n",pid,armed);
 return armed;
}
static void *job_notify_main(void *unused) {
 (void)unused;
 for(;;) {
  union { mach_msg_header_t h; unsigned char b[1024]; } m;
  memset(&m.h,0,sizeof(m.h));
  kern_return_t kr=mach_msg(&m.h,MACH_RCV_MSG,0,(mach_msg_size_t)sizeof(m),job_notify_port,MACH_MSG_TIMEOUT_NONE,MACH_PORT_NULL);
  if(kr==MACH_RCV_INTERRUPTED)continue;
  if(kr){ fprintf(stderr,"linux-display job-notify receive kr=%#x\n",kr); usleep(200000); continue; }
  /* The kernel's notification is the header, the body and the one port descriptor: offsetof(..., trailer), 40 bytes. The
   * type ends in the 20-byte format-0 trailer, so sizeof minus the 8-byte mach_msg_trailer_t asked for 52, and every
   * notification fell to mach_msg_destroy below, which destroyed the returned right: each client's send right turned into a
   * dead name (MEASURED lab 5 pd-diag: notify-msg id=69 size=40, then job-reclaim dead=1). */
  if(m.h.msgh_id==MACH_NOTIFY_PORT_DESTROYED&&(m.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)&&m.h.msgh_size>=offsetof(mach_port_destroyed_notification_t,trailer)) {
   mach_port_t p=((mach_port_destroyed_notification_t *)(void *)&m)->not_port.name;
   int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),found=0;
   for(int i=0;i<n;i++) if(bootstrap_reserved[i].recv_port==p||bootstrap_reserved[i].send_port==p) {
    bootstrap_reserved[i].recv_port=p; bootstrap_reserved[i].moved=0; found=1;
    fprintf(stderr,"linux-display job-port-returned name=%s owner=%ld\n",bootstrap_reserved[i].name,bootstrap_reserved[i].owner);
    if(bootstrap_reserved[i].owner<0)job_demand_watch(i,p);   /* came back after the job's names were marked demand */
    break;
   }
   if(!found){ fprintf(stderr,"linux-display job-port-returned unknown port=%u\n",p); mach_port_mod_refs(mach_task_self(),p,MACH_PORT_RIGHT_RECEIVE,-1); }
  } else mach_msg_destroy(&m.h);
 }
 return NULL;
}
static void job_notify_init(void) {
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&job_notify_port)){ job_notify_port=MACH_PORT_NULL; return; }
 pthread_t th; if(pthread_create(&th,NULL,job_notify_main,NULL)){ job_notify_port=MACH_PORT_NULL; return; }
 pthread_detach(th);
}
/* Arm every reserved right of this job (owner pid) that the provider still holds. Returns how many were armed. */
int linux_display_job_watch_owner(long pid) {
 pthread_once(&job_notify_once,job_notify_init);
 if(!job_notify_port)return -1;
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),armed=0;
 for(int i=0;i<n;i++) if(bootstrap_reserved[i].owner==pid&&!bootstrap_reserved[i].moved&&bootstrap_reserved_right(&bootstrap_reserved[i])) {
  mach_port_t prev=MACH_PORT_NULL;
  kern_return_t kr=mach_port_request_notification(mach_task_self(),bootstrap_reserved[i].recv_port,MACH_NOTIFY_PORT_DESTROYED,0,
                                                  job_notify_port,MACH_MSG_TYPE_MAKE_SEND_ONCE,&prev);
  if(prev)mach_port_deallocate(mach_task_self(),prev);
  if(!kr)armed++;
  else fprintf(stderr,"linux-display job-watch-refused name=%s kr=%#x\n",bootstrap_reserved[i].name,kr);
 }
 fprintf(stderr,"linux-display job-watch owner=%ld armed=%d\n",pid,armed);
 return armed;
}
/* After the job (owner pid) died: wait up to wait_ms for its receive rights to come back; a right that did not
 * (no notification) is replaced by a fresh one, so later lookups still name a live service. demand>0 marks the
 * job's names as demand-launched (owner = -pid) until the launcher starts it again. Returns rights recovered. */
int linux_display_job_reclaim(long pid,int wait_ms,int demand) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),back=0,fresh=0,dead=0,waited=0;
 /* lab 3 v196: wait only for rights that can still come back. MEASURED (lab 3 v195, 479 runs): no port-destroyed notification
  * ever returned a right on this Darling; each of a warm claim's three stopped jobs waited the full 2000 ms for nothing. */
 for(int t=0;t<=wait_ms;t+=50) {
  int pending=0; dead=0;
  for(int i=0;i<n;i++) if(bootstrap_reserved[i].owner==pid&&bootstrap_reserved[i].moved){ pending++; dead+=reserved_port_dead(bootstrap_reserved[i].send_port); }
  if(pending==dead)break;
  if(t+50>wait_ms)break;
  usleep(50000); waited=t+50;
 }
 for(int i=0;i<n;i++) if(bootstrap_reserved[i].owner==pid) {
  if(bootstrap_reserved[i].moved) {
   uint32_t port=0;
   if(!mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port)&&!mach_port_insert_right(mach_task_self(),port,port,MACH_MSG_TYPE_MAKE_SEND)) {
    mach_port_deallocate(mach_task_self(),bootstrap_reserved[i].send_port);
    bootstrap_reserved[i].recv_port=port; bootstrap_reserved[i].send_port=port; bootstrap_reserved[i].moved=0; fresh++;
   }
  } else back++;
  if(demand)bootstrap_reserved[i].owner=-pid;
 }
 fprintf(stderr,"linux-display job-reclaim owner=%ld returned=%d fresh=%d demand=%d dead=%d waited_ms=%d\n",pid,back,fresh,demand,dead,waited);
 return back;
}
/* lab 2 C74: launchd's answer when a job cannot serve its names. Without it, a job that died before checking in left its
 * names reserved here forever: lookups still returned the provider-held send right, messages queued on a receive right nobody
 * would take, and synchronous callers (ShareSheet's NSXPC call to com.apple.sharing.sharesheet, lab 2 t26) blocked for the rest
 * of the launch. For every name of job <pid> (owner pid, or -pid once demand-launched): the receive right the provider still
 * holds is destroyed, so the messages queued on it are destroyed and their reply rights die (the callers' XPC connections get
 * their error at once); a right the job had taken died with it. Each name gets a fresh right and answers 124 (no such service)
 * until cooldown_s seconds from now (cooldown_s < 0: for the rest of the launch); after that the next lookup demand-starts the
 * job again (owner -pid, the L2-LS-0018 demand path). Returns how many names were failed. */
int linux_display_job_fail(long pid,int cooldown_s) {
 struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
 long until=cooldown_s<0?LONG_MAX:(long)ts.tv_sec+(cooldown_s>0?cooldown_s:1);
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),failed=0; unsigned queued=0;
 for(int i=0;i<n;i++) if(pid>0&&(bootstrap_reserved[i].owner==pid||bootstrap_reserved[i].owner==-pid)) {
  struct bootstrap_reserved_entry *e=&bootstrap_reserved[i];
  __atomic_store_n(&e->failed_until,until,__ATOMIC_RELEASE);   /* first, so no lookup hands out the right being destroyed */
  pthread_mutex_lock(&bootstrap_right_lock); int none=!e->send_port; if(none)e->owner=-pid; pthread_mutex_unlock(&bootstrap_right_lock);
  if(none){ failed++; continue; }   /* nobody asked for it yet: no right, no message */
  uint32_t port=0;
  if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port)||mach_port_insert_right(mach_task_self(),port,port,MACH_MSG_TYPE_MAKE_SEND)) {
   fprintf(stderr,"linux-display job-fail-refused name=%s\n",e->name); continue; }
  uint32_t old_recv=e->recv_port,old_send=e->send_port; int held=!e->moved;
  e->recv_port=port; e->send_port=port; e->moved=0; e->owner=-pid;
  if(held) {
   mach_port_status_t st; mach_msg_type_number_t cnt=MACH_PORT_RECEIVE_STATUS_COUNT;
   if(!mach_port_get_attributes(mach_task_self(),old_recv,MACH_PORT_RECEIVE_STATUS,(mach_port_info_t)&st,&cnt))queued+=st.mps_msgcount;
   mach_port_mod_refs(mach_task_self(),old_recv,MACH_PORT_RIGHT_RECEIVE,-1);
  }
  if(old_send)mach_port_deallocate(mach_task_self(),old_send);   /* now a dead name (same name as the old receive right) */
  failed++;
 }
 fprintf(stderr,"linux-display job-fail owner=%ld names=%d queued_destroyed=%u cooldown_s=%d\n",pid,failed,queued,cooldown_s);
 return failed;
}
/* how many messages wait on the names of the job whose process PID has just ended: those it never took from us */
int linux_display_job_waiting(long pid) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire); unsigned queued=0;
 for(int i=0;i<n;i++) if(pid>0&&(bootstrap_reserved[i].owner==pid||bootstrap_reserved[i].owner==-pid)&&!bootstrap_reserved[i].moved&&bootstrap_reserved[i].recv_port) {
  mach_port_status_t st; mach_msg_type_number_t cnt=MACH_PORT_RECEIVE_STATUS_COUNT; memset(&st,0,sizeof(st));
  if(!mach_port_get_attributes(mach_task_self(),bootstrap_reserved[i].recv_port,MACH_PORT_RECEIVE_STATUS,(mach_port_info_t)&st,&cnt))queued+=st.mps_msgcount; }
 return (int)queued;
}
/* lab 2 C74: callers waiting on a name the job never serves. After job <pid> died (before linux_display_job_reclaim marks its
 * names), a name the provider still holds with messages queued, that this job never checked in, counts one orphan death; at
 * ORPHAN_DEATHS_MAX the queued messages are destroyed (their reply rights die, so each waiting caller gets its error now)
 * and the name keeps serving a fresh right, so the next lookup still reaches the relaunched job. MEASURED lab 2 t27 n1:
 * sharingd aborted ~6 s into each start without checking in com.apple.sharing.sharesheet; with the crash-loop bound alone
 * the app's synchronous ShareSheet call waited 5 starts (~30 s). Returns how many names were drained. */
#define ORPHAN_DEATHS_MAX 2
int linux_display_job_drain_orphans(long pid) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),drained=0; unsigned queued=0;
 for(int i=0;i<n;i++) if(pid>0&&(bootstrap_reserved[i].owner==pid||bootstrap_reserved[i].owner==-pid)&&!bootstrap_reserved[i].moved) {
  struct bootstrap_reserved_entry *e=&bootstrap_reserved[i];
  mach_port_status_t st; mach_msg_type_number_t cnt=MACH_PORT_RECEIVE_STATUS_COUNT;
  if(!e->recv_port||mach_port_get_attributes(mach_task_self(),e->recv_port,MACH_PORT_RECEIVE_STATUS,(mach_port_info_t)&st,&cnt)||!st.mps_msgcount){ e->orphan_deaths=0; continue; }
  if(++e->orphan_deaths<ORPHAN_DEATHS_MAX)continue;
  uint32_t port=0;
  if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port)||mach_port_insert_right(mach_task_self(),port,port,MACH_MSG_TYPE_MAKE_SEND))continue;
  uint32_t old=e->recv_port; e->recv_port=port; e->send_port=port; e->orphan_deaths=0;
  mach_port_mod_refs(mach_task_self(),old,MACH_PORT_RIGHT_RECEIVE,-1);
  mach_port_deallocate(mach_task_self(),old);
  queued+=st.mps_msgcount; drained++;
  fprintf(stderr,"linux-display job-orphan-drain name=%s owner=%ld queued_destroyed=%u\n",e->name,pid,st.mps_msgcount);
 }
 return drained;
}
static int display_reserve_name(const char *name) {
 int rc=bootstrap_reserve_name(name);
 if(rc)fprintf(stderr,"linux-display reserve-refused name=%s reason=%s rc=%d reserved=%d max=%d\n",name?name:"(null)",bootstrap_reserve_reason(rc),rc,
  atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),BOOTSTRAP_RESERVED_MAX);
 return rc;
}
/* whether somebody answers to NAME already: a job's reserved name, one of this provider's own services, or a name that each app has for itself */
int linux_display_name_served(const char *name) {
 return bootstrap_reserved_find(name)||bootstrap_registry_lookup(name)||perpid_service_declared(name);
}
/* Called by the launcher (same image) before a job is spawned. */
int linux_display_reserve_service(const char *name) {
 int rc=display_reserve_name(name);
 if(!rc)fprintf(stderr,"linux-display reserved-service name=%s\n",name);
 return rc;
}
/* canon4.2 (lab 3 verdict15 0124) diagnosticd stub (LINUX_DISPLAY_DIAGNOSTICD_STUB=1, launcher.c). No diagnosticd
 * runs under Frostline. The simulator's libsystem_trace streams every os_log of a process that has OS_ACTIVITY_MODE unset
 * (since parity-mapkit only a diagnostic DAEMON_LOGS job: spawn_env.h denv_set_os_log_mode) through _os_trace_diagnosticd_pipe: xpc_pipe_create("com.apple.diagnosticd") and one-way
 * xpc_pipe_simpleroutine sends. A failed lookup is not cached, so every log line repeated the bootstrap lookup
 * (about 2,000/s from securityd, lab 3 run 64). The provider reserves the name (it owns the receive right, exactly
 * like a reserved job name before check-in) and this thread receives and destroys each message: libtrace keeps its
 * pipe and stops looking the name up. Messages are dropped unread (no os_log stream consumer exists); one that
 * does not fit the buffer is dequeued and destroyed by the kernel (MACH_RCV_TOO_LARGE). Counts go to stderr. */
/* lab 2 C34: libxpc's pipe checks in on first use with a complex message whose port descriptors carry a fresh receive
 * right (MOVE_RECEIVE, with a port-destroyed notification armed) and a send right made from the pipe's own port; the
 * pipe's later sends go to that receive right. mach_msg_destroy() of the check-in handed the receive right back to the
 * client, libxpc marked the pipe dead, the next os_log send failed with EPIPE and libtrace looked the name up, checked in
 * again and resent: every log line of a daemon cost a bootstrap lookup, a check-in and two sends (MEASURED lab 2 turn 9
 * st9-sn2: pkd 92k, lsd 78k, DisplayHost 136k darlingserver calls in the first 40 s, all on this path). A service keeps a
 * checked-in peer's rights for the connection's life, so the stub keeps them: receive rights join the stub's port set
 * (their messages are drained like the service port's), send rights are held. Bounded: one pair per pipe, at most
 * DIAGNOSTICD_STUB_PEERS; past that a check-in is destroyed as before. */
#define DIAGNOSTICD_STUB_PEERS 4096
static int diagnosticd_stub_keep_checkin(mach_msg_header_t *h, mach_port_t set, unsigned *peers) {
 if(!(h->msgh_bits&MACH_MSGH_BITS_COMPLEX)) return 0;
 mach_msg_body_t *body=(mach_msg_body_t *)(h+1);
 unsigned char *p=(unsigned char *)(body+1), *end=(unsigned char *)h+h->msgh_size;
 unsigned n=body->msgh_descriptor_count, receives=0;
 if(n>8) return 0;
 unsigned char *walk=p;
 for(unsigned i=0;i<n;i++){
  if(walk+12>end) return 0;
  unsigned type=walk[11];
  if(type==MACH_MSG_PORT_DESCRIPTOR){ if(((mach_msg_port_descriptor_t *)walk)->disposition==MACH_MSG_TYPE_PORT_RECEIVE) receives++; walk+=sizeof(mach_msg_port_descriptor_t); }
  else return 0;   /* a check-in carries port descriptors only */
 }
 if(!receives||*peers>=DIAGNOSTICD_STUB_PEERS) return 0;
 for(unsigned i=0;i<n;i++,p+=sizeof(mach_msg_port_descriptor_t)){
  mach_msg_port_descriptor_t *d=(mach_msg_port_descriptor_t *)p;
  if(d->name==MACH_PORT_NULL||d->name==MACH_PORT_DEAD) continue;
  if(d->disposition==MACH_MSG_TYPE_PORT_RECEIVE){
   mach_port_limits_t lim={.mpl_qlimit=MACH_PORT_QLIMIT_LARGE};
   mach_port_set_attributes(mach_task_self(),d->name,MACH_PORT_LIMITS_INFO,(mach_port_info_t)&lim,MACH_PORT_LIMITS_INFO_COUNT);
   if(mach_port_move_member(mach_task_self(),d->name,set)!=KERN_SUCCESS) continue;   /* left in the message: destroyed below */
  }
  d->name=MACH_PORT_NULL;   /* kept: not destroyed with the message */
 }
 (*peers)++;
 return 1;
}
static void *diagnosticd_stub_main(void *arg) {
 mach_port_t port=(mach_port_t)(uintptr_t)arg, set=MACH_PORT_NULL;
 static union { mach_msg_header_t h; unsigned char bytes[65536+256]; } m;
 unsigned long long received=0,too_large=0,failed=0,bytes=0,next_report=1;
 unsigned peers=0;
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_PORT_SET,&set)!=KERN_SUCCESS||
    mach_port_move_member(mach_task_self(),port,set)!=KERN_SUCCESS){
  fprintf(stderr,"linux-display diagnosticd-stub port-set unavailable: check-ins are destroyed\n"); set=MACH_PORT_NULL;
 }
 for(;;) {
  memset(&m.h,0,sizeof(m.h));
  kern_return_t kr=mach_msg(&m.h,MACH_RCV_MSG,0,(mach_msg_size_t)sizeof(m),set?set:port,MACH_MSG_TIMEOUT_NONE,MACH_PORT_NULL);
  if(kr==MACH_MSG_SUCCESS){ received++; bytes+=m.h.msgh_size; if(set) diagnosticd_stub_keep_checkin(&m.h,set,&peers); mach_msg_destroy(&m.h); }
  else if(kr==MACH_RCV_TOO_LARGE) too_large++;
  else if(kr==MACH_RCV_INTERRUPTED) continue;
  else { failed++; if(failed>64){ fprintf(stderr,"linux-display diagnosticd-stub stop kr=%#x\n",kr); return NULL; } continue; }
  unsigned long long total=received+too_large;
  if(total>=next_report){
   fprintf(stderr,"linux-display diagnosticd-stub received=%llu too_large=%llu bytes=%llu failed=%llu peers=%u\n",received,too_large,bytes,failed,peers);
   next_report=next_report<4096?next_report*2:next_report+65536;
  }
 }
}
int linux_display_start_diagnosticd_stub(void) {
 if(display_reserve_name("com.apple.diagnosticd"))return -1;
 struct bootstrap_reserved_entry *e=bootstrap_reserved_find("com.apple.diagnosticd");
 if(!e||e->owner||!bootstrap_reserved_right(e))return -2;
 mach_port_limits_t lim={.mpl_qlimit=MACH_PORT_QLIMIT_LARGE};
 kern_return_t kq=mach_port_set_attributes(mach_task_self(),e->recv_port,MACH_PORT_LIMITS_INFO,(mach_port_info_t)&lim,MACH_PORT_LIMITS_INFO_COUNT);
 pthread_t th; int rc=pthread_create(&th,NULL,diagnosticd_stub_main,(void *)(uintptr_t)e->recv_port);
 if(!rc)pthread_detach(th);
 fprintf(stderr,"linux-display diagnosticd-stub reserved port=%u qlimit_kr=%#x thread=%d\n",e->recv_port,kq,rc);
 return rc;
}
/* lab 2 C95: extension jobs (launcher.c linux_display_job_spawn_extension) */
/* canon4.25 r3: the RunningBoard stub (runningboard_stub.m) defines this when it is linked; the variant norbstub links
 * DisplayHost without it, and Mach-O ld refuses an undefined weak reference (MEASURED: kit record "display-link failed",
 * _cv_runningboard_extension_attrs). This weak default answers "not an extension the stub launched". */
__attribute__((weak)) xpc_object_t cv_runningboard_extension_attrs(long pid) { (void)pid; return NULL; }
extern int linux_display_job_is_extension(long pid) __attribute__((weak));
static int bootstrap_extension_name(const char *name) {
 struct bootstrap_reserved_entry *e=bootstrap_reserved_find(name);
 long o=e?(e->owner<0?-e->owner:e->owner):0;
 return o>0&&linux_display_job_is_extension&&linux_display_job_is_extension(o);
}
/* lab 2 C95: a restarted extension job takes over every name its previous process held (also those it reserved at check-in) */
int linux_display_job_transfer(long old_owner,long new_owner) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire),moved=0;
 for(int i=0;i<n;i++) if(old_owner>0&&new_owner>0&&(bootstrap_reserved[i].owner==old_owner||bootstrap_reserved[i].owner==-old_owner)){ bootstrap_reserved[i].owner=new_owner; moved++; }
 if(moved)fprintf(stderr,"linux-display job-transfer old=%ld new=%ld names=%d\n",old_owner,new_owner,moved);
 return moved;
}
/* lab 2 C67: one more send right to a reserved service name (a view service's domain, before or after its job checks in:
 * DisplayHost keeps the send right of every reserved name). The RunningBoard stub hands it to a view service's host as the
 * launch's managed endpoint. 0 = a right in *port the caller owns. */
int linux_display_reserved_send_right(const char *name,uint32_t *port) {
 struct bootstrap_reserved_entry *e=name?bootstrap_reserved_find(name):NULL;
 if(!e||!port||!MACH_PORT_VALID(bootstrap_reserved_right(e)))return -1;
 if(mach_port_mod_refs(mach_task_self(),e->send_port,MACH_PORT_RIGHT_SEND,1)!=KERN_SUCCESS)return -2;
 *port=e->send_port;
 return 0;
}
void linux_display_reserve_owner(const char *name,long pid) {
 bootstrap_reserve_owner(name,pid);
 fprintf(stderr,"linux-display reserved-owner name=%s pid=%ld\n",name,pid);
}

void linux_display_publish_child(long child) {
 if(!uis_initialization)return;
 if(child<=0||child>INT32_MAX||atomic_load_explicit(&uis_actual_child,memory_order_relaxed))
  die("uis-child-publication",EINVAL);
 touch_word_new_app();
 atomic_store_explicit(&uis_actual_child,child,memory_order_relaxed);
 IOHID_LEASE_STORE(uis_child_alive,1,memory_order_release);
 char record[256];int n=snprintf(record,sizeof(record),
  "{\"event\":\"actual-linux-child-published\",\"pid\":%ld,\"source\":\"parent-clone-return\",\"ui_passed\":false,\"actual_input\":false}",child);
 uis_record_json(NULL,record,(size_t)n);
}
void linux_display_child_exited(long child) {
 if(!uis_initialization)return;
 if(child!=atomic_load_explicit(&uis_actual_child,memory_order_acquire))die("uis-child-exit-owner",EINVAL);
 bootstrap_admit_hid_delivery(0);
#ifdef ARM_IOHID_TRANSPORT
 bootstrap_admit_iohid_event_system(0);
#endif
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
 /* Owned compositor: child/audit AND resource authority retire in ONE outer
  * framebuffer-lease section, so no gated owned copy (which nests the C
  * snapshot mutex inside this lock) can overlap child death. Same lock order
  * as before (framebuffer -> IOHID owner); each field is written once. */
 if(frontboard_provider_enabled){
  pthread_mutex_lock(&frontboard_lease_lock);
  IOHID_LEASE_STORE(uis_child_alive,0,memory_order_release);
  IOHID_LEASE_STORE(uis_audit_state,2,memory_order_release);
  IOHID_LEASE_STORE(frontboard_resource_live,0,memory_order_release);
  IOHID_LEASE_STORE(frontboard_resource_generation,0,memory_order_release);
  pthread_mutex_unlock(&frontboard_lease_lock);
  frontboard_generation_moved();
 } else {
  IOHID_LEASE_STORE(uis_child_alive,0,memory_order_release);
  IOHID_LEASE_STORE(uis_audit_state,2,memory_order_release);
 }
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_close(hid_observer_owner);
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
 cv_keyboard_service_close(keyboard_service_owner);
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
 cv_hid_delivery_close(hid_delivery_owner);
#endif
 if(frontboard_provider_enabled)frontboard_admit_service(0);
#else
 IOHID_LEASE_STORE(uis_child_alive,0,memory_order_release);
 IOHID_LEASE_STORE(uis_audit_state,2,memory_order_release);
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_close(hid_observer_owner);
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
 cv_keyboard_service_close(keyboard_service_owner);
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
 cv_hid_delivery_close(hid_delivery_owner);
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled){
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  pthread_mutex_lock(&frontboard_lease_lock);
#endif
  IOHID_LEASE_STORE(frontboard_resource_live,0,memory_order_release);
  IOHID_LEASE_STORE(frontboard_resource_generation,0,memory_order_release);
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  pthread_mutex_unlock(&frontboard_lease_lock);
#endif
  frontboard_generation_moved();
  frontboard_admit_service(0);
 }
#endif
#endif
#ifdef ARM_IOHID_TRANSPORT
 /* After the generation retired above; destroys the service and connection. */
 cv_iohid_transport_retire(iohid_transport,"child-exited");
#endif
}
/* lab 4 L4-0141 (app-only): the app child exited on the runner's request and the launcher spawns the same app again in this
 * generation. Retire everything the old child held, as linux_display_child_exited does for its leases, but leave the services
 * open: each owner drops the old child's connection and reservation and takes the next child's (the same audit and lease checks
 * run for it). The resource generation moves on, so a lease, scene or frame of the old child can never match the new one, and
 * the scene gets a new identifier. The old child's evidence rows, audit file and observer channels move to
 * /frames/app-only.<cycle>/, so the bounded evidence and the per-kind caps start again and the new observer's text channel
 * starts at 1 as it does in a fresh generation. The listener's bootstrap admission is restored if anything revoked it. */
static mach_port_t uis_listener_port;   /* L4-0141: the port linux_display_start admitted for the app's FrontBoard lookups */
/* L4-0141: the owners' reopen entry points (declared here: the HID and keyboard headers are pinned by the runner) */
extern int cv_provider_bridge_reopen(void *);
extern int cv_hid_delivery_reopen(void *);
extern int cv_hid_observer_reopen(void *);
extern int cv_keyboard_service_reopen(void *);
extern int arm_uis_listener_reopen(void *);
#ifdef ARM_GENUINE_CA
extern int cv_gca_reset_for_next_child(void *);
#endif
#ifdef ARM_IOHID_TRANSPORT
extern int cv_iohid_transport_rearm(struct cv_iohid_transport *);
#endif
static void app_only_archive(unsigned cycle) {
 char dir[64];snprintf(dir,sizeof(dir),"/frames/app-only.%u",cycle);
 if(mkdir(dir,0700)&&errno!=EEXIST)return;
 DIR *d=opendir("/frames");if(!d)return;
 struct dirent *e;unsigned moved=0;
 while((e=readdir(d))) {
  const char *n=e->d_name;
  if(strncmp(n,"uis-initialization-",19)&&strcmp(n,"uis-independent-audit.msg")&&strcmp(n,"frostline-uis-counts.json")&&
     strncmp(n,"frostline-text-cmd-",19)&&strncmp(n,"frostline-text-result-",22)&&strcmp(n,"frostline-ui-ready")&&
     strcmp(n,"render-pending"))continue;   /* the app's own Metal record: `wait --still` would wait for the old app's work */
  char from[320],to[384];snprintf(from,sizeof(from),"/frames/%s",n);snprintf(to,sizeof(to),"%s/%s",dir,n);
  if(!rename(from,to))moved++;
 }
 closedir(d);
 fprintf(stderr,"linux-display app-only cycle=%u archived=%u dir=%s\n",cycle,moved,dir);
}
int linux_display_app_only_capable(void) { return uis_initialization; }   /* L4-0141: the launcher's gate */
int linux_display_child_replaced(long child,unsigned cycle) {
 if(!uis_initialization)return ENOTSUP;
 if(child!=atomic_load_explicit(&uis_actual_child,memory_order_acquire))return EINVAL;
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled&&!frontboard_provider_owner)return ENODEV;
#endif
 /* 1. the old child's authority ends first (same lock order as linux_display_child_exited) */
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
 if(frontboard_provider_enabled)pthread_mutex_lock(&frontboard_lease_lock);
#endif
 IOHID_LEASE_STORE(uis_child_alive,0,memory_order_release);
 IOHID_LEASE_STORE(uis_audit_state,2,memory_order_release);
#ifdef ARM_FRONTBOARD_PROVIDER
 IOHID_LEASE_STORE(frontboard_resource_live,0,memory_order_release);
#endif
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
 if(frontboard_provider_enabled)pthread_mutex_unlock(&frontboard_lease_lock);
#endif
 /* 2. every owner drops the old child's connection and reservation */
 int e=0;
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled&&(e=cv_provider_bridge_reopen(frontboard_provider_owner)))return e;
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
 if(hid_delivery_owner&&(e=cv_hid_delivery_reopen(hid_delivery_owner)))return e;
#ifdef ARM_HID_OBSERVER_REFUSAL
 if(hid_observer_owner&&(e=cv_hid_observer_reopen(hid_observer_owner)))return e;
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
 if(keyboard_service_owner&&(e=cv_keyboard_service_reopen(keyboard_service_owner)))return e;
#endif
#endif
 if(uis_listener_owner&&(e=arm_uis_listener_reopen(uis_listener_owner)))return e;
#ifdef ARM_GENUINE_CA
 /* the compositor's lanes were bound to the old child's scene, generation and damage baseline */
 if(genuine_ca_enabled&&genuine_ca_owner){
  for(int i=0;i<100&&(e=cv_gca_reset_for_next_child(genuine_ca_owner))==EBUSY;i++)usleep(10000);
  if(e)return e;
 }
#endif
 /* 3. evidence and channels of the old child */
 app_only_archive(cycle);
 pthread_mutex_lock(&uis_kind_lock);
 memset(uis_kinds,0,sizeof(uis_kinds));uis_kind_used=0;uis_counted_total=0;
 pthread_mutex_unlock(&uis_kind_lock);
 /* the evidence bound starts again for the new child; indexes go on (a row the old child's threads still write gets its own) */
 atomic_store_explicit(&uis_record_base,atomic_load_explicit(&uis_record_count,memory_order_acquire),memory_order_release);
 /* 4. a fresh audit and the next resource generation, then the admissions the old child's end may have revoked */
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
 if(frontboard_provider_enabled)pthread_mutex_lock(&frontboard_lease_lock);
#endif
 memset(&uis_expected_audit,0,sizeof(uis_expected_audit));
 atomic_store_explicit(&uis_actual_child,0,memory_order_release);
 /* The owned screen keeps the old child's last frame: the compositor renders the new scene against its own last output, so
  * only what changed is copied (clearing the screen here left it blank: MEASURED "Damage empty; framebuffer untouched"). */
 IOHID_LEASE_STORE(uis_audit_state,0,memory_order_release);
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled){
  uint64_t g=atomic_load_explicit(&frontboard_resource_generation,memory_order_acquire)+1;
  IOHID_LEASE_STORE(frontboard_resource_generation,g,memory_order_release);
  IOHID_LEASE_STORE(frontboard_resource_live,1,memory_order_release);
 }
#endif
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
 if(frontboard_provider_enabled)pthread_mutex_unlock(&frontboard_lease_lock);
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled)frontboard_generation_moved();
#endif
 if(MACH_PORT_VALID(uis_listener_port))frontboard_admit_service(uis_listener_port);
#ifdef ARM_HID_DELIVERY_REFUSAL
 /* the old child's HID connection closing retired the HID delivery admission (non-tolerant builds): admit the same port again */
 if(hid_delivery_enabled&&uis_listener_owner){mach_port_t hp=arm_uis_listener_hid_port(uis_listener_owner);
  if(MACH_PORT_VALID(hp))bootstrap_admit_hid_delivery(hp);}
#endif
#ifdef ARM_IOHID_TRANSPORT
 /* the IOHID transport retired at the old client's death (no senders): rearm it for the next child and admit its new port */
 if(iohid_transport){
  if((e=cv_iohid_transport_rearm(iohid_transport)))return e;
  bootstrap_admit_iohid_event_system(cv_iohid_transport_service_port(iohid_transport));   /* as linux_display_start does */
 }
#endif
 fprintf(stderr,"linux-display app-only cycle=%u replaced child=%ld generation=%llu\n",cycle,child,
  (unsigned long long)atomic_load_explicit(&frontboard_resource_generation,memory_order_acquire));
 return 0;
}
static int uis_read_owned_child_audit(void *unused,audit_token_t *out) {
 (void)unused;
 if(!out||!atomic_load_explicit(&uis_child_alive,memory_order_acquire)||
    atomic_load_explicit(&uis_audit_state,memory_order_acquire)!=1)return EACCES;
 memcpy(out,&uis_expected_audit,sizeof(*out));
 if(atomic_load_explicit(&uis_audit_state,memory_order_acquire)!=1||
    !atomic_load_explicit(&uis_child_alive,memory_order_acquire))return EACCES;
 return 0;
}
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
static void frontboard_refuse_self_initialization(void) {
 pthread_mutex_lock(&frontboard_lease_lock);
 IOHID_LEASE_STORE(frontboard_self_init_refused,1,memory_order_release);
 pthread_mutex_unlock(&frontboard_lease_lock);
}
static void frontboard_revoke_child_audit(void) {
 pthread_mutex_lock(&frontboard_lease_lock);
 IOHID_LEASE_STORE(uis_audit_state,2,memory_order_release);
 pthread_mutex_unlock(&frontboard_lease_lock);
}
#endif
/* lab 2 L2-SS-0009: the audit pid of a routine-804 request (its format-0 audit trailer), or -1. */
#define UIS_FOREIGN_PEER (-1)
static long uis_bootstrap_sender_pid(const void *bytes,size_t length) {
 mach_msg_header_t header;
 if(!bytes||length<sizeof(header))return -1;
 memcpy(&header,bytes,sizeof(header));
 size_t off=((size_t)header.msgh_size+3)&~(size_t)3;
 if(header.msgh_size<sizeof(header)||off>length||length-off<sizeof(mach_msg_audit_trailer_t))return -1;
 mach_msg_audit_trailer_t trailer;memcpy(&trailer,(const unsigned char *)bytes+off,sizeof(trailer));
 if(trailer.msgh_trailer_type!=MACH_MSG_TRAILER_FORMAT_0||trailer.msgh_trailer_size<sizeof(trailer))return -1;
 return (long)trailer.msgh_audit.val[5];
}
/* lab 2 C18: a process of the launch's hosted jobs (it or an ancestor owns a reserved job name). */
static int uis_sender_is_hosted_job(long pid) {
 if(pid<=1)return 0;
 if(device_host_pid>0&&pid==device_host_pid)return 1;   /* lab 2 C55: a lookup the device host forwards for one of its jobs */
 if(bootstrap_webkit_is_helper(pid))return 1;
 return pid_owns_a_name(pid);
}
/* lab 2 C18: whether a process has UIKitCore mapped (its /proc maps through the host escape). Such a daemon's UIKit asks the
 * systemappservices endpoint for the app-scene services (UIS application support); the open-application endpoint cannot serve
 * them, and UIKit then blocked in _UIApplicationConfigurationLoader (MEASURED fh1/fh2: sharingd, the app's share sheet waiting
 * on it), so it keeps the unserved-name answer (124) it had before (L2-SS-0009). */
extern int linux_display_job_is_ui_application(long pid) __attribute__((weak));   /* lab 2 C64 (launcher.c) */
/* C123: independently captured kernel bootstrap audits, bounded to hosted top-level application jobs. */
extern int linux_display_job_is_view_service(long) __attribute__((weak));
extern const char *linux_display_job_program(long,const char *) __attribute__((weak));   /* lab 2 C184 (launcher.c) */
extern unsigned long long linux_display_job_instance(long) __attribute__((weak));   /* review of #1137 (launcher.c): (pid, instance) names one process */
static struct { long pid; unsigned long long instance; audit_token_t audit; } scene_job_audits[16];
static pthread_mutex_t scene_job_audit_lock=PTHREAD_MUTEX_INITIALIZER;
static _Atomic long scene_foreground_pid;
/* review of #1137: the foreground lease (secondary_open_auth.h): the XCTest target instance granted the scene, committed only after
 * the scene was configured. Guarded by frontboard_lease_lock. scene_foreground_pid above still gates presentation while the scene
 * is being configured; the lease alone gates com.apple.frontboard.open. */
static struct fl_open_lease scene_lease;
/* Scene owners stay retained for the provider lifetime, even after close. */
static _Atomic(void *) scene_foreground_owner;
static int scene_experiment(void){const char *v=getenv("LINUX_DISPLAY_UITEST_APP_SCENE");return v&&!strcmp(v,"1");}
static void scene_capture_job_audit(audit_token_t token){
 long pid=token.val[5];if(!scene_experiment()||!token.val[7]||!linux_display_job_is_ui_application||
    !linux_display_job_is_ui_application(pid)||!linux_display_job_is_view_service||linux_display_job_is_view_service(pid))return;
 /* review of #1137: the capture belongs to the instance of the job that is running now; none running = nothing to record */
 unsigned long long instance=linux_display_job_instance?linux_display_job_instance(pid):0;if(!instance)return;
 pthread_mutex_lock(&scene_job_audit_lock);int slot=-1;
 for(int i=0;i<16;i++){if(scene_job_audits[i].pid==pid){slot=i;break;}
  if(slot<0&&(!scene_job_audits[i].pid||!scene_job_audits[i].instance||
     !linux_display_job_instance||linux_display_job_instance(scene_job_audits[i].pid)!=scene_job_audits[i].instance))slot=i;}
 if(slot>=0){scene_job_audits[slot].pid=pid;scene_job_audits[slot].instance=instance;scene_job_audits[slot].audit=token;}
 pthread_mutex_unlock(&scene_job_audit_lock);
}
static int scene_read_child_audit(void *unused,long pid,audit_token_t *out){
 (void)unused;if(!out)return EINVAL;
 if(pid==atomic_load(&uis_actual_child))return uis_read_owned_child_audit(NULL,out);
 if(!scene_experiment()||!linux_display_job_is_ui_application||!linux_display_job_is_ui_application(pid))return EACCES;
 /* review of #1137: an audit recorded for an earlier process (a recycled pid, the job's previous spawn) is not this process's */
 unsigned long long instance=linux_display_job_instance?linux_display_job_instance(pid):0;if(!instance)return EACCES;
 int e=EACCES;pthread_mutex_lock(&scene_job_audit_lock);
 for(int i=0;i<16;i++)if(scene_job_audits[i].pid==pid&&scene_job_audits[i].instance==instance){*out=scene_job_audits[i].audit;e=0;break;}
 pthread_mutex_unlock(&scene_job_audit_lock);return e;
}
/* Wave 3 P0 (#1204 review): the pid of the selected foreground scene (the one a live rotation turns), else the app child; the
 * touch injector delivers only that pid's hit contexts in the rotated scene's space. */
__attribute__((visibility("default"))) long cv_display_scene_foreground_pid(void){
 long selected=atomic_load(&scene_foreground_pid);
 return selected?selected:atomic_load_explicit(&uis_actual_child,memory_order_acquire);
}
static int scene_may_present(void *unused,long pid){
 (void)unused;long selected=atomic_load(&scene_foreground_pid);
 return pid==(selected?selected:atomic_load(&uis_actual_child));
}
static int uis_process_maps_uikit(long pid) {
 char path[96];
 /* lab 2 C56: the process's own dyld add-image callback (/bin/LinuxUIKitMark.dylib, inserted into every hosted job) marks
  * /.frostline-uikit/<pid> when UIKitCore is added: it sees shared-cache images and dlopen()ed bundles, which the maps test
  * below cannot once the shared dyld cache is admitted (lab 4 L4-0110). The marker is per pid; the job pid or its exec'd
  * image (same pid) is what reaches here. LINUX_DISPLAY_UIKIT_TEST=mark (DIAGNOSTIC) skips the maps and .appex tests, so a
  * tree without the cache can be checked the way a cache-admitted one sees processes. */
 snprintf(path,sizeof(path),"/.frostline-uikit/%ld",pid);
 if(!access(path,F_OK))return 1;
 { static int mark_only=-1; if(mark_only<0){ const char *t=getenv("LINUX_DISPLAY_UIKIT_TEST"); mark_only=t&&!strcmp(t,"mark"); }
   if(mark_only)return 0; }
 snprintf(path,sizeof(path),"/Volumes/SystemRoot/proc/%ld/maps",pid);
 FILE *f=fopen(path,"r"); if(!f)return 0;
 char line[1024]; int found=0;
 while(!found&&fgets(line,sizeof(line),f)) if(strstr(line,"/UIKitCore.framework/UIKitCore"))found=1;
 fclose(f);
 /* lab 4 L4-0110: with the shared dyld cache admitted, UIKitCore is a range of the cache file, not a mapped path of its own,
  * so the line above finds nothing for any process. An app extension (its executable inside an .appex: WebKit's WebContent,
  * Networking and GPU helpers, share and other ExtensionKit extensions) is always a UIKit process. MEASURED (lab 4 turn 26,
  * DuckDuckGo with the AX runtime): WebContent's accessibility bundles initialized UIScreen, UIKit's application-support
  * client got the open-application endpoint, could not use it and looked the name up again 73,505 times inside
  * _UIApplicationConfigurationLoader's dispatch_once while the main thread waited on that once: no script, no new paint. */
 if(!found){
  snprintf(path,sizeof(path),"/Volumes/SystemRoot/proc/%ld/cmdline",pid);
  FILE *c=fopen(path,"r");
  if(c){ char cmd[1024]; size_t n=fread(cmd,1,sizeof(cmd)-1,c); fclose(c); cmd[n]=0; if(strstr(cmd,".appex/"))found=1; }
 }
 return found;
}
static int uis_capture_child_audit(const void *bytes,size_t length,const struct bootstrap_lookup *request,
                                  uint32_t routine,unsigned bootstrap_index) {
 if(!uis_initialization||routine!=804||strcmp(request->name,"com.apple.frontboard.systemappservices"))return 0;
 /* lab 2 C18: a hosted job's lookup is a foreign peer whether or not the app child is published yet. MEASURED fs2 (fresh
  * LaunchServices seed: the app waits up to 30 s for its install): sharingd looked the name up before the child existed, the
  * 1 s publication wait below expired, the refusal path (EACCES -> error 45, frontboard_admit_service(0)) revoked the service,
  * and the app's own lookup then failed ("Failed to resolve default shell endpoint"): no scene, no first frame in 300 s. */
 if(uis_sender_is_hosted_job(uis_bootstrap_sender_pid(bytes,length)))return UIS_FOREIGN_PEER;
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled){
  audit_token_t self;
  if(!arm_uis_capture_bootstrap_audit(bytes,length,routine,request->name,getpid(),&self)){
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
   frontboard_refuse_self_initialization();
#else
   IOHID_LEASE_STORE(frontboard_self_init_refused,1,memory_order_release);
#endif
   return EACCES; /* Provider is never admitted as its own application. */
  }
 }
#endif
 /* The raw child can reach exec before its parent gets scheduled. Wait only
  * for the real parent publication; never infer a PID or substitute a token. */
 for(unsigned i=0;i<1000&&!atomic_load_explicit(&uis_child_alive,memory_order_acquire);i++)usleep(1000);
 long child=atomic_load_explicit(&uis_actual_child,memory_order_acquire);
 if(!atomic_load_explicit(&uis_child_alive,memory_order_acquire)||child<=0)return EACCES;
 /* lab 2 L2-SS-0009: the app child is this service's only client, but another process of the prefix may look the name up too
  * (MEASURED: the genuine sharingd's FrontBoardServices, before or after the app; runs sd16-sd18). Its request is answered as an
  * unserved name and changes nothing: before, it froze/refused the audit and revoked the service for the app, which then never
  * got its scene (no first UI in 300 s, cv5/sd12/sd16-sd18; the app won the race in sd14). */
 { long sender=uis_bootstrap_sender_pid(bytes,length);
   if(sender>0&&sender!=child&&sender!=(long)getpid())return UIS_FOREIGN_PEER; }
 audit_token_t token;
 int rc=arm_uis_capture_bootstrap_audit(bytes,length,routine,request->name,(pid_t)child,&token);
 if(rc)return rc;
 int state=atomic_load_explicit(&uis_audit_state,memory_order_acquire);
 if(state==2)return EACCES;
 if(state==1) {
  if(memcmp(&token,&uis_expected_audit,sizeof(token))) {
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
   frontboard_revoke_child_audit();
#else
   IOHID_LEASE_STORE(uis_audit_state,2,memory_order_release);
#endif
   return EACCES;
  }
  return 0;
 }
 char path[96];snprintf(path,sizeof(path),"/frames/uis-independent-audit.msg");
 FILE *file=fopen(path,"wbx");if(!file)die("uis-audit-open",errno);
 if(length>8192||fwrite(bytes,1,length,file)!=length||fclose(file))die("uis-audit-write",EIO);
 memcpy(&uis_expected_audit,&token,sizeof(token));
 char record[768];int n=snprintf(record,sizeof(record),
  "{\"event\":\"independent-kernel-audit-frozen\",\"source\":\"exact-routine804-bootstrap-audit-trailer\",\"bootstrap_index\":%u,\"raw_file\":\"uis-independent-audit.msg\",\"actual_child_pid\":%ld,\"audit_words\":[%u,%u,%u,%u,%u,%u,%u,%u],\"ui_passed\":false,\"actual_input\":false}",
  bootstrap_index,child,token.val[0],token.val[1],token.val[2],token.val[3],token.val[4],token.val[5],token.val[6],token.val[7]);
 uis_record_json(NULL,record,(size_t)n);
 /* Publish only after both independent raw evidence and all immutable token
  * words exist, before the successful port reply allows library adoption. */
 IOHID_LEASE_STORE(uis_audit_state,1,memory_order_release);
 return 0;
}
/* xpc_endpoint_copy_listener_port_4sim per libxpc LC_UUID: canon/stack/runtimes/<runtime>.json patch anchor
 * libxpc.copy-listener-port-4sim (its export offset and its first 8 instruction words). */
/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */
#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif
/* libxpc.copy-listener-port-4sim: xpc_endpoint_copy_listener_port_4sim in /usr/lib/system/libxpc.dylib */
enum { fl_anchor_uis_listener_port_23F77 = 0x22e04 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_uis_listener_port_24B8117 = 0x26ad0 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_uis_listener_port_24B91016s = 0x26ad0 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_uis_listener_port[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0xff,0x60,0x3b,0x08,0x46,0x1e,0x35,0xc4,0x82,0xe6,0x3a,0xd8,0xe5,0xd1,0x28,0x48}, 0x22e04, 8, {0x17fffec1,0x17ff8d71,0xf9400c08,0xf9400c29,0xeb09011f,0x1a9f17e0,0xd65f03c0,0x91006000}, 0, {0}},
    {"ios-27.2-24B8117", {0x45,0x1b,0xc6,0x23,0x29,0x79,0x35,0x3a,0x83,0x5b,0x43,0xe5,0x78,0x06,0xe2,0xab}, 0x26ad0, 8, {0xb9401800,0x17fffe72,0x17ff7e8c,0xf9400c08,0xf9400c29,0xeb09011f,0x1a9f17e0,0xd65f03c0}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0xad,0x0a,0xfe,0x4e,0x85,0xc1,0x37,0x6a,0x95,0x28,0xb1,0x7c,0xcd,0x75,0x69,0xb6}, 0x26ad0, 8, {0xb9401800,0x17fffe72,0x17ff7e8c,0xf9400c08,0xf9400c29,0xeb09011f,0x1a9f17e0,0xd65f03c0}, 0, {0}},
};
/* END GENERATED runtime anchors */
static mach_port_t uis_copy_listener_port(xpc_endpoint_t endpoint) {
 typedef mach_port_t (*copy_fn)(xpc_endpoint_t);
 void *symbol=dlsym(RTLD_DEFAULT,"xpc_endpoint_copy_listener_port_4sim");
 Dl_info binding={0},anchor={0};
 const fl_anchor_row *site=NULL;
 if(!symbol||!dladdr(symbol,&binding)||!dladdr((const void *)xpc_endpoint_create,&anchor)||
    !binding.dli_fname||binding.dli_fbase!=anchor.dli_fbase||!(site=FL_ANCHOR(uis_listener_port,binding.dli_fbase))||
    (uintptr_t)symbol-(uintptr_t)binding.dli_fbase!=site->offset||memcmp(symbol,site->words,4*site->nwords))return MACH_PORT_NULL;
 const char *suffix="/usr/lib/system/libxpc.dylib";
 size_t length=strlen(binding.dli_fname),suffix_length=strlen(suffix);
 if(length<suffix_length||strcmp(binding.dli_fname+length-suffix_length,suffix))return MACH_PORT_NULL;
 mach_port_t port=((copy_fn)symbol)(endpoint);
 char record[384];int n=snprintf(record,sizeof(record),
  "{\"event\":\"listener-port-export\",\"anchor_runtime\":\"%s\",\"export_offset\":\"0x%x\",\"live_code32_matched\":true,\"port\":%u,\"ui_passed\":false,\"actual_input\":false}",site->runtime,(unsigned)site->offset,port);
 uis_record_json(NULL,record,(size_t)n);return port;
}
void linux_display_finish(void) {
 bootstrap_admit_hid_delivery(0);
#ifdef ARM_IOHID_TRANSPORT
 bootstrap_admit_iohid_event_system(0);
 cv_iohid_transport_retire(iohid_transport,"provider-finish");
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_close(hid_observer_owner);
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
 cv_keyboard_service_close(keyboard_service_owner);
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
 cv_hid_delivery_close(hid_delivery_owner);
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
 if(frontboard_provider_enabled){
  frontboard_admit_service(0);
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  pthread_mutex_lock(&frontboard_lease_lock);
#endif
  IOHID_LEASE_STORE(frontboard_resource_live,0,memory_order_release);
  IOHID_LEASE_STORE(frontboard_resource_generation,0,memory_order_release);
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  pthread_mutex_unlock(&frontboard_lease_lock);
#endif
  frontboard_generation_moved();
 }
#endif
 if(!uis_listener_owner){
#ifdef ARM_HID_DELIVERY_REFUSAL
  hid_release_delivery_owner();
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_release(hid_observer_owner);hid_observer_owner=NULL;
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
 cv_keyboard_service_release(keyboard_service_owner);keyboard_service_owner=NULL;
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
  cv_provider_bridge_release(frontboard_provider_owner);frontboard_provider_owner=NULL;
#endif
  return;
 }
 frontboard_admit_service(0);
 IOHID_LEASE_STORE(uis_child_alive,0,memory_order_release);
 IOHID_LEASE_STORE(uis_audit_state,2,memory_order_release);
 arm_uis_listener_stop(uis_listener_owner);uis_listener_owner=NULL;
#ifdef ARM_HID_DELIVERY_REFUSAL
 hid_release_delivery_owner();
#endif
#ifdef ARM_HID_OBSERVER_REFUSAL
 cv_hid_observer_release(hid_observer_owner);hid_observer_owner=NULL;
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
 cv_keyboard_service_release(keyboard_service_owner);keyboard_service_owner=NULL;
#endif
#ifdef ARM_FRONTBOARD_PROVIDER
 cv_provider_bridge_release(frontboard_provider_owner);frontboard_provider_owner=NULL;
 /* Mapping and original fd intentionally retained until finite process exit,
  * so an already executing resource check can never touch unmapped storage. */
#endif
}
#endif
/* The sim variant of MobileGestalt reads its geometry from these ordinary
 * CoreSimulator inputs. Derive them from this actual allocated display;
 * UIKit/GraphicsServices then compute their own screen and window bounds.
 * On a phone with two screens they are the first screen's, whichever is lit: the phone's own answers do not change as it is folded.
 * A conflicting inherited device configuration is refused, not overwritten. */
static int configure_simulator_screen(void) {
 if(screen_geometry_init())return EINVAL;
 const char *names[]={"SIMULATOR_MAINSCREEN_WIDTH","SIMULATOR_MAINSCREEN_HEIGHT","SIMULATOR_MAINSCREEN_SCALE"};
 /* lab 3 v126: the app-visible screen is the virtual display, WN x HN px at scale N (screen_geometry.h fl_screen_app_scale) */
 uint32_t n=fl_screen_app_scale();if(!n)return EINVAL;
 const fl_screen_row *first;uint32_t w=width,h=height;if(fl_screens(&first)){w=(uint32_t)first->w;h=(uint32_t)first->h;}
 uint32_t dimensions[]={w*n,h*n,scale*n};char values[3][16];
 if(!width||!height||width*n>=65536||height*n>=65536||!scale||scale*n>255)return EINVAL;
 for(unsigned i=0;i<3;i++) {
  snprintf(values[i],sizeof(values[i]),"%u",dimensions[i]);
  const char *inherited=getenv(names[i]);
  if(inherited&&strcmp(inherited,values[i]))return EINVAL;
 }
 for(unsigned i=0;i<3;i++)if(setenv(names[i],values[i],1))return errno;
 fprintf(stderr,"linux-display simulator-screen width=%u height=%u scale=%u framebuffer=%ux%u source=allocated-framebuffer app-scale=%u\n",
  dimensions[0],dimensions[1],dimensions[2],width,height,n);
 return 0;
}
/* canon4.7 (P72): bootstrap replies were one stderr line each (c4.1-4: 727k identical lines, 84 MB). Now one line per
 * (routine, service, error) at its 1st, 10th, 100th, ... reply, with the running count n= and the requesting pid
 * (audit trailer) of that reply; the line keeps its old fields first. 1024 distinct keys, then a shared counter. */
#define LD_REPLY_KEYS 1024
static struct { unsigned long long routine; int error; unsigned long long n; char name[128]; } ld_replies[LD_REPLY_KEYS];
static unsigned long long ld_reply_overflow;
static int ld_reply_lock;
static unsigned long long ld_reply_count(unsigned long long routine,const char *name,int error) {
 unsigned long long h=1469598103934665603ull^routine^((unsigned long long)(unsigned)error<<32);
 for(const char *p=name?name:"";*p;p++)h=(h^(unsigned char)*p)*1099511628211ull;
 unsigned long long n=0;
 while(__atomic_exchange_n(&ld_reply_lock,1,__ATOMIC_ACQUIRE));
 for(unsigned i=0;i<LD_REPLY_KEYS;i++) {
  unsigned k=(unsigned)((h+i)%LD_REPLY_KEYS);
  if(!ld_replies[k].n) {
   ld_replies[k].routine=routine;ld_replies[k].error=error;
   snprintf(ld_replies[k].name,sizeof(ld_replies[k].name),"%s",name?name:"");
  }
  if(ld_replies[k].routine==routine&&ld_replies[k].error==error&&!strncmp(ld_replies[k].name,name?name:"",sizeof(ld_replies[k].name)-1)) {
   n=++ld_replies[k].n;break;
  }
 }
 if(!n)n=++ld_reply_overflow;
 __atomic_store_n(&ld_reply_lock,0,__ATOMIC_RELEASE);
 return n;
}
static int ld_reply_due(unsigned long long n) {
 while(n>=10&&n%10==0)n/=10;
 return n==1;
}

/* lab 4 L4-0029: libxpc's _xpc_init_pid_domain (23F77 libxpc +0x1d2fc) registers the process's XPC service bundles (main
 * bundle and the XPCServices of its loaded frameworks, e.g. ExtensionFoundation's extensionkitservice) with launchd before the
 * first connection to a bundled service name: interface routine 802 carrying the serialized dictionary out of line plus one
 * send right ("simhack"). launchd records the pid domain and answers error 0. The provider answered nothing and ended the
 * display ("unsupported-bootstrap-framing"): every app whose code touches a framework XPC service lost DisplayHost (MEASURED:
 * ExtensionKit discovery, then the client's cast abort). The caller tolerates any reply but error 32 (libxpc +0x1d458).
 * Returns 1 when the frame was this routine and has been answered and destroyed. */
extern xpc_object_t xpc_create_from_serialization(const void *data, size_t length);
/* lab 2 C18: launchd routine 712, the job attributes of a process (libxpc _xpc_connection_copy_attrs: request {"pid" or
 * "token.pid", ...}, reply {"attrs": {...}}), read by xpc_connection_copy_bundle_id / xpc_connection_is_extension /
 * launch_copy_extension_properties. It fell through to the unknown-routine reply (45), so every service saw its peers with no
 * bundle id (MEASURED fq4: extensionkitservice "Could not get attrs using token.pid ... 45: Operation not supported", and
 * ExtensionKit discovery for the app then matched nothing: QLPreviewController "No extensions could be found"). launchd_sim
 * answers the app's job attributes with its bundle identifier; here the app child is answered with the launch's receipt bundle
 * id, any other process with empty attributes (as for a plain daemon). Returns 1 when answered. */
static int bootstrap_answer_job_attrs(unsigned char *bytes,size_t length) {
 mach_msg_header_t *h=(mach_msg_header_t *)bytes;
 if(((uint32_t)h->msgh_id&0xffffU)!=712||(h->msgh_bits&MACH_MSGH_BITS_COMPLEX)||h->msgh_size<=24||h->msgh_size>length||
    MACH_MSGH_BITS_REMOTE(h->msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE||!h->msgh_remote_port)return 0;
 /* The xpc wire dictionary ("?cpx", version 5, type 0xf000, length, count, then NUL-terminated keys padded to 4 bytes, each
  * followed by a typed value; int64 = 0x3000 + 8 bytes). Only the int64 "token.pid" / "pid" are read. */
 const unsigned char *w=bytes+24; size_t n=h->msgh_size-24;
 if(n<20||memcmp(w,"?cpx",4)||*(const uint32_t *)(w+8)!=0xf000)return 0;
 int64_t pid=-1,tpid=-1;
 for(size_t off=20;off+4<=n;){
  const char *key=(const char *)w+off; size_t kl=strnlen(key,n-off); if(kl>=n-off)break;
  size_t voff=(off+kl+1+3)&~(size_t)3; if(voff+4>n)break;
  uint32_t type=*(const uint32_t *)(w+voff);
  if(type!=0x3000)break;   /* any other value type ends the scan (the request carries ints only in what is read) */
  if(voff+12>n)break;
  int64_t v; memcpy(&v,w+voff+4,8);
  if(!strcmp(key,"pid"))pid=v; else if(!strcmp(key,"token.pid"))tpid=v;
  off=voff+12;
 }
 if(tpid>0)pid=tpid;
 long child=0;
#ifdef ARM_UIS_INITIALIZATION
 child=atomic_load_explicit(&uis_actual_child,memory_order_acquire);
#endif
 static char bid[256];
 if(!bid[0]){ const char *b=getenv("LINUX_DISPLAY_APP_BUNDLE_ID"); if(!b)b=getenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME");
  if(b&&strlen(b)<sizeof(bid))snprintf(bid,sizeof(bid),"%s",b); }
 int app=child>0&&pid==child&&bid[0];
 /* lab 2 C95: an extension job's attributes (the RunningBoard stub's record of what it launched): launchd's answer to
  * launch_copy_extension_properties_for_pid (this routine, pid = the extension). ExtensionFoundation's
  * +[EXXPCUtil assertIsExtensionProcess] aborts the extension's first NSExtensionContext connection unless "extension" is
  * true ("NSExtensionContext cannot accept connections in non-extension processes", MEASURED t40 e8). Routine 711
  * (xpc_copy_bootstrap) keeps its 45: a reply without its "creator" audit token traps libxpc (MEASURED t40 e9). */
 extern xpc_object_t cv_runningboard_extension_attrs(long) __attribute__((weak));
 xpc_object_t attrs=(!app&&pid>0&&cv_runningboard_extension_attrs)?cv_runningboard_extension_attrs((long)pid):NULL;
 if(!attrs)attrs=xpc_dictionary_create(NULL,NULL,0);
 if(app)xpc_dictionary_set_string(attrs,"bundle-id",bid);
 xpc_object_t reply=xpc_pipe_create_reply_from_port(h->msgh_remote_port);
 if(!reply){ xpc_release(attrs); return 0; }
 h->msgh_remote_port=MACH_PORT_NULL;
 xpc_dictionary_set_int64(reply,"error",0);
 xpc_dictionary_set_value(reply,"attrs",attrs);
 int rc=xpc_pipe_routine_reply(reply);
 xpc_release(reply); xpc_release(attrs);
 { static unsigned seen; if(seen<64){ seen++; fprintf(stderr,"linux-display job-attrs pid=%lld app=%d bundle=%s rc=%d\n",(long long)pid,app,app?bid:"-",rc); } }
 mach_msg_destroy(h);
 return 1;
}
/* lab 2 C34: launchd's event-stream routines for an xpc_event_publisher (libxpc _xpc_event_publisher_fetch_subscriptions /
 * _xpc_event_publisher_arm_poll). 403 {"stream": name} asks for the stream's current subscriptions: launchd answers
 * {"error": 0, "events": [token, descriptor, ...], "initial-load-completed": true}. 406 arms a poll: launchd keeps the
 * request and answers only when a subscription changes. No LaunchEvents subscriber exists under the provider, so 403 gets an
 * empty "events" array and each 406 is held, unanswered (its rights kept). Both fell through to the unknown-routine reply (45)
 * and libxpc's publisher error handler trapped ("BUG IN LIBNOTIFY: Event publisher error", MEASURED lab 2 turn 9 vm9-sn6n:
 * the runtime's notifyd, the only provider of com.apple.system.notification_center). Returns 1 when answered or held. */
static int bootstrap_answer_event_stream(unsigned char *bytes,size_t length) {
 mach_msg_header_t *h=(mach_msg_header_t *)bytes;
 uint32_t routine=(uint32_t)h->msgh_id&0xffffU;
 if((routine!=403&&routine!=406)||((uint32_t)h->msgh_id&0xffff0000U)!=0x40000000U||(h->msgh_bits&MACH_MSGH_BITS_COMPLEX)||
    h->msgh_size<=24||h->msgh_size>length||!h->msgh_remote_port)return 0;
 const unsigned char *w=bytes+24; size_t n=h->msgh_size-24;
 if(n<20||memcmp(w,"?cpx",4)||*(const uint32_t *)(w+8)!=0xf000)return 0;
 if(routine==406){
  static mach_port_t held[256]; static unsigned nheld;
  if(nheld>=sizeof(held)/sizeof(*held))return 0;   /* bound reached: the unknown-routine path answers it */
  held[nheld++]=h->msgh_remote_port; h->msgh_remote_port=MACH_PORT_NULL;   /* kept: the poll stays armed */
  fprintf(stderr,"linux-display event-stream-poll-held n=%u bits=%x\n",nheld,h->msgh_bits);
  mach_msg_destroy(h);
  return 1;
 }
 if(MACH_MSGH_BITS_REMOTE(h->msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE)return 0;
 xpc_object_t reply=xpc_pipe_create_reply_from_port(h->msgh_remote_port);
 if(!reply)return 0;
 h->msgh_remote_port=MACH_PORT_NULL;
 xpc_object_t events=xpc_array_create(NULL,0);
 xpc_dictionary_set_int64(reply,"error",0);
 xpc_dictionary_set_value(reply,"events",events);
 xpc_dictionary_set_bool(reply,"initial-load-completed",true);
 int rc=xpc_pipe_routine_reply(reply);
 xpc_release(events); xpc_release(reply);
 { static unsigned seen; if(seen<64){ seen++; fprintf(stderr,"linux-display event-stream-subscriptions events=0 rc=%d\n",rc); } }
 mach_msg_destroy(h);
 return 1;
}
static int bootstrap_pid_domain_init(unsigned char *bytes,size_t cap) {
 mach_msg_header_t *h=(mach_msg_header_t *)(void *)bytes;
 if((uint32_t)h->msgh_id!=0x40000322U||!(h->msgh_bits&MACH_MSGH_BITS_COMPLEX)||h->msgh_voucher_port||
    MACH_MSGH_BITS_REMOTE(h->msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE||!h->msgh_remote_port||h->msgh_size<28||
    h->msgh_size>cap-52)return 0;
 uint32_t nd=*(uint32_t *)(bytes+24),off=28;const void *ool=NULL;uint32_t ool_size=0;unsigned ports=0;
 for(uint32_t i=0;i<nd&&i<8;i++) {
  if(off+12>h->msgh_size)return 0;
  uint8_t type=bytes[off+11];
  if(type==MACH_MSG_PORT_DESCRIPTOR){ports++;off+=12;continue;}
  if(type==MACH_MSG_OOL_DESCRIPTOR||type==MACH_MSG_OOL_VOLATILE_DESCRIPTOR) {
   if(off+16>h->msgh_size)return 0;
   uint64_t a;memcpy(&a,bytes+off,8);memcpy(&ool_size,bytes+off+12,4);ool=(const void *)(uintptr_t)a;off+=16;continue;
  }
  return 0;   /* any other descriptor: not this routine's shape */
 }
 mach_msg_audit_trailer_t tr;memset(&tr,0,sizeof(tr));
 memcpy(&tr,bytes+(((size_t)h->msgh_size+3)&~(size_t)3),sizeof(tr));
 /* evidence only: the dictionary's top-level keys and the XPC service names it lists (ports are not unpacked here) */
 char keys[512]="";char *kp=keys;__block size_t kn=0;__block unsigned services=0;
 xpc_object_t d=ool&&ool_size&&ool_size<(32u<<20)?xpc_create_from_serialization(ool,ool_size):NULL;
 if(d&&xpc_get_type(d)==XPC_TYPE_DICTIONARY) {
  xpc_dictionary_apply(d,^bool(const char *k,xpc_object_t v){
   int w=snprintf(kp+kn,512-kn,"%s%s",kn?",":"",k);if(w>0&&(size_t)w<512-kn)kn+=(size_t)w;
   if(xpc_get_type(v)==XPC_TYPE_DICTIONARY)services+=(unsigned)xpc_dictionary_get_count(v);
   return true;});
 }
 if(d)xpc_release(d);
 xpc_object_t reply=xpc_pipe_create_reply_from_port(h->msgh_remote_port);
 int rc=-1;
 if(reply){h->msgh_remote_port=MACH_PORT_NULL;xpc_dictionary_set_int64(reply,"error",0);rc=xpc_pipe_routine_reply(reply);xpc_release(reply);}
 { static unsigned logged; if(logged++<32)
   fprintf(stderr,"linux-display pid-domain-init pid=%u ool=%u ports=%u parsed=%d keys=%s nested_entries=%u reply_rc=%d\n",
    tr.msgh_audit.val[5],ool_size,ports,d!=NULL,keys,services,rc); }
 mach_msg_destroy(h);   /* frees the out-of-line region and the send right */
 return 1;
}

/* lab 4 L4-0056: early children. launcher.c may start the provider's daemons and the app child as soon as this
 * stage-two image owns the registry, before linux_display_start(), so their dyld work (no shared cache: dependency
 * matching, binding, ObjC/Swift registration, 2-3 CPU s) overlaps this provider's own initialization. Until the
 * launcher releases the gate, every bootstrap request whose audit PID is not this process is held exactly as
 * received (bytes, trailer and reply right) and answered in arrival order after initialization, so a child can
 * never observe a partly initialized registry. This process's own requests are served at once, as before. */
static _Atomic int bootstrap_gate_closed;
static _Atomic unsigned bootstrap_gate_held;
struct bootstrap_gate_item { struct bootstrap_gate_item *next; unsigned char *bytes; size_t length; int large; };
static struct bootstrap_gate_item *bootstrap_gate_head, **bootstrap_gate_tail=&bootstrap_gate_head;   /* registry thread only */
enum { BOOTSTRAP_GATE_WAKE_ID=0x46474154, BOOTSTRAP_GATE_HELD_MAX=4096 };
static int bootstrap_gate_sender(const unsigned char *bytes,size_t length,uint32_t *pid) {
 const mach_msg_header_t *h=(const mach_msg_header_t *)(const void *)bytes;
 size_t offset=((size_t)h->msgh_size+3)&~(size_t)3;mach_msg_audit_trailer_t tr;
 if(h->msgh_size<sizeof(*h)||offset+sizeof(tr)>length)return 0;
 memcpy(&tr,bytes+offset,sizeof(tr));
 if(tr.msgh_trailer_type!=MACH_MSG_TRAILER_FORMAT_0||tr.msgh_trailer_size<sizeof(tr))return 0;
 *pid=tr.msgh_audit.val[5];return 1;
}
/* Takes ownership of a large buffer when it holds it; copies an inline one. */
static int bootstrap_gate_defer(unsigned char *bytes,size_t length,int large) {
 uint32_t pid=0;
 if(!atomic_load_explicit(&bootstrap_gate_closed,memory_order_acquire))return 0;
 if(!bootstrap_gate_sender(bytes,length,&pid)||pid==(uint32_t)getpid())return 0;
 unsigned held=atomic_load_explicit(&bootstrap_gate_held,memory_order_relaxed);
 if(held>=BOOTSTRAP_GATE_HELD_MAX)die("bootstrap-gate-held-bound",(int)held);
 struct bootstrap_gate_item *item=calloc(1,sizeof(*item));if(!item)die("bootstrap-gate-alloc",ENOMEM);
 if(large)item->bytes=bytes; else {item->bytes=malloc(length);if(!item->bytes)die("bootstrap-gate-alloc",ENOMEM);memcpy(item->bytes,bytes,length);}
 item->length=length;item->large=large;*bootstrap_gate_tail=item;bootstrap_gate_tail=&item->next;
 atomic_store_explicit(&bootstrap_gate_held,held+1,memory_order_relaxed);
 if(held<8)fprintf(stderr,"linux-display early-children held pid=%u id=%x size=%u n=%u\n",pid,
  (unsigned)((const mach_msg_header_t *)(const void *)bytes)->msgh_id,((const mach_msg_header_t *)(const void *)bytes)->msgh_size,held+1);
 return 1;
}
static struct bootstrap_gate_item *bootstrap_gate_next(void) {
 if(atomic_load_explicit(&bootstrap_gate_closed,memory_order_acquire)||!bootstrap_gate_head)return NULL;
 struct bootstrap_gate_item *item=bootstrap_gate_head;bootstrap_gate_head=item->next;
 if(!bootstrap_gate_head)bootstrap_gate_tail=&bootstrap_gate_head;
 return item;
}
void linux_display_gate_hold(void) {atomic_store_explicit(&bootstrap_gate_closed,1,memory_order_release);}
void linux_display_gate_release(void) {
 atomic_store_explicit(&bootstrap_gate_closed,0,memory_order_release);
 /* Wake the registry thread so it answers the held requests before any later one. */
 mach_msg_header_t wake={0};
 wake.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0);wake.msgh_size=sizeof(wake);
 wake.msgh_remote_port=registry;wake.msgh_id=BOOTSTRAP_GATE_WAKE_ID;
 kern_return_t kr=mach_msg(&wake,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(wake),0,MACH_PORT_NULL,1000,MACH_PORT_NULL);
 fprintf(stderr,"linux-display early-children gate-released held=%u wake-kr=%d\n",
  atomic_load_explicit(&bootstrap_gate_held,memory_order_relaxed),kr);
}
/* The provider-only switches linux_display_start() removes before any child exists, under the same conditions, and
 * the screen inputs it exports, so an early child's environment equals a late child's (launcher.c restores this
 * process's own environment before linux_display_start()). */
static const char *const provider_only_names[]={"LINUX_DISPLAY_CHECKED_FILES","LINUX_DISPLAY_HID_DELIVERY_REFUSAL","LINUX_DISPLAY_BKS_KEYBOARD_SERVICE",
 "LINUX_DISPLAY_GENUINE_CA","LINUX_DISPLAY_IOHID_TRANSPORT","LINUX_DISPLAY_OBSERVE_FRONTBOARD","LINUX_DISPLAY_FRONTBOARD_LISTENER",
 "LINUX_DISPLAY_UIS_INITIALIZATION","LINUX_DISPLAY_FRONTBOARD_HOST_SCENE","LINUX_DISPLAY_HID_BACKBOARDSERVICES",
 "LINUX_DISPLAY_UIS_BOARD_SERVICES","LINUX_DISPLAY_UIS_UIKIT_SERVICES","LINUX_DISPLAY_FB_BASEBOARD",
 "LINUX_DISPLAY_FB_FRONTBOARDSERVICES","LINUX_DISPLAY_FB_QUARTZCORE","LINUX_DISPLAY_FB_UIKITCORE"};
enum { PROVIDER_ONLY_COUNT=sizeof(provider_only_names)/sizeof(provider_only_names[0]) };
int linux_display_early_child_environment(void) {
 int uis=getenv("LINUX_DISPLAY_UIS_INITIALIZATION")!=NULL,scene=getenv("LINUX_DISPLAY_FRONTBOARD_HOST_SCENE")!=NULL;
 int hid=getenv("LINUX_DISPLAY_HID_DELIVERY_REFUSAL")!=NULL,removed[PROVIDER_ONLY_COUNT];
 for(unsigned i=0;i<PROVIDER_ONLY_COUNT;i++)
  removed[i]=i<9 ? 1 :            /* each is removed whenever present (start fails otherwise) */
             i==9 ? uis&&hid :    /* LINUX_DISPLAY_HID_BACKBOARDSERVICES */
             i<12 ? uis :         /* the UIS listener inputs */
             uis&&scene;          /* the four FrontBoard provider image inputs */
 for(unsigned i=0;i<PROVIDER_ONLY_COUNT;i++)
  if(removed[i]&&getenv(provider_only_names[i])&&unsetenv(provider_only_names[i]))return errno;
 return configure_simulator_screen();   /* start() sets the same values again; an equal inherited value is accepted */
}

/* lab 2 C55: forwarded lookups. A name this registry does not serve (124) is looked up in the other registry of the device:
 * a generation asks the device host (its parent), the device host asks the current generation (a hosted daemon looking up a
 * per-app name, e.g. lsd and com.apple.frontboard.open). Never back to the forwarder (no loops). The lookup runs on its own
 * thread and answers the client's reply right from there, so neither registry thread ever waits on the other. */
#define DEVICE_CHILD_REGISTER_ID 0x4c445332
struct registry_forward { mach_port_t target, reply; uint32_t routine; long sender; int down; char name[128]; uint32_t size; unsigned char msg[8192+sizeof(mach_msg_max_trailer_t)]; };
static unsigned long long registry_forwarded[2], registry_forward_failed[2];
/* Names the other registry does not serve are remembered (under device_lock): the device host's names are fixed when its jobs
 * are armed, a generation's when its DisplayHost has started, so a miss stays a miss (down entries are dropped with the
 * generation). Without it every os_log line of a process retried com.apple.logd through a forward (MEASURED t18d2: 8k+
 * forwards in 200 s, DisplayHost startup stalled). At most REGISTRY_FORWARD_MAX forwards run at once; past that, 124. */
#define REGISTRY_NEG_MAX 512
#define REGISTRY_FORWARD_MAX 64
static struct { char name[128]; int down; } registry_neg[REGISTRY_NEG_MAX];
static int registry_neg_n, registry_forward_live;
static int registry_neg_find_locked(const char *name,int down) {
 for(int i=0;i<registry_neg_n;i++) if(registry_neg[i].down==down&&!strcmp(registry_neg[i].name,name))return 1;
 return 0;
}
/* The client's own request bytes go to the other registry unchanged (a private reply right), and that registry's reply message,
 * with its port descriptor, is moved to the client's reply right: the client gets exactly what the serving registry answers.
 * (libxpc's bootstrap_look_up() cannot be used: it sends to the caller's own bootstrap pipe, MEASURED t18d3/t18d5.) */
static void *registry_forward_main(void *arg) {
 struct registry_forward *f=arg; mach_port_t rp=MACH_PORT_NULL; kern_return_t kr;
 mach_msg_header_t *q=(mach_msg_header_t *)(void *)f->msg; int served=0, relayed=0;
 kr=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&rp);
 if(!kr) {
  q->msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE);
  q->msgh_remote_port=f->target; q->msgh_local_port=rp; q->msgh_voucher_port=MACH_PORT_NULL; q->msgh_size=f->size;
  /* one buffer: the combined send/receive receives the reply into the request it sent */
  kr=mach_msg(q,MACH_SEND_MSG|MACH_RCV_MSG|MACH_SEND_TIMEOUT|MACH_RCV_TIMEOUT,f->size,(mach_msg_size_t)sizeof(f->msg),rp,10000,MACH_PORT_NULL);
  if(!kr) {
   served=(q->msgh_bits&MACH_MSGH_BITS_COMPLEX)!=0;
   /* told now, while the asker waits for the answer and can be looked at: from here on the answer goes straight to it, and most names are asked once */
   if(!served&&!f->down)linux_display_service_missing(f->name,f->sender,pid_chain);
   q->msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0)|(q->msgh_bits&MACH_MSGH_BITS_COMPLEX);
   q->msgh_remote_port=f->reply; q->msgh_local_port=MACH_PORT_NULL; q->msgh_voucher_port=MACH_PORT_NULL;
   kern_return_t sk=mach_msg(q,MACH_SEND_MSG|MACH_SEND_TIMEOUT,q->msgh_size,0,MACH_PORT_NULL,5000,MACH_PORT_NULL);
   if(!sk)relayed=1; else { mach_msg_destroy(q); kr=sk; }
  }
  mach_port_mod_refs(mach_task_self(),rp,MACH_PORT_RIGHT_RECEIVE,-1);
 }
 mach_port_deallocate(mach_task_self(),f->target);
 if(!relayed) {   /* answer the client ourselves: unknown */
  xpc_object_t reply=xpc_pipe_create_reply_from_port(f->reply);
  if(reply){ xpc_dictionary_set_int64(reply,"error",124); xpc_pipe_routine_reply(reply); xpc_release(reply); }
  else mach_port_deallocate(mach_task_self(),f->reply);
 }
 pthread_mutex_lock(&device_lock);
 registry_forward_live--;
 if(!served&&!kr&&registry_neg_n<REGISTRY_NEG_MAX&&!registry_neg_find_locked(f->name,f->down)){
  snprintf(registry_neg[registry_neg_n].name,sizeof(registry_neg[0].name),"%s",f->name); registry_neg[registry_neg_n++].down=f->down; }
 pthread_mutex_unlock(&device_lock);
 unsigned long long n=__atomic_add_fetch(served?&registry_forwarded[f->down]:&registry_forward_failed[f->down],1,__ATOMIC_RELAXED);
 if(n<=64||!(n&(n-1)))fprintf(stderr,"linux-display device-forward %s name=%s routine=%u sender=%ld served=%d kr=%#x relayed=%d n=%llu\n",
  f->down?"down":"up",f->name,f->routine,f->sender,served,kr,relayed,n);
 free(f); return NULL;
}
static int registry_try_forward(mach_msg_header_t *h,const char *name,uint32_t routine,long sender) {
 mach_port_t target=MACH_PORT_NULL; int down=0;
 if(strlen(name)>=sizeof(((struct registry_forward *)0)->name)||(h->msgh_bits&MACH_MSGH_BITS_COMPLEX)||h->msgh_size>8192)return 0;
 pthread_mutex_lock(&device_lock);
 if(MACH_PORT_VALID(registry_parent)&&sender!=device_host_pid)target=registry_parent;
 else if(device_host_mode&&MACH_PORT_VALID(registry_child)&&sender!=registry_child_pid){target=registry_child;down=1;}
 if(target&&(registry_neg_find_locked(name,down)||registry_forward_live>=REGISTRY_FORWARD_MAX))target=MACH_PORT_NULL;
#ifdef ARM_UIS_INITIALIZATION
 /* C18 / L2-SS-0009 kept across the relay: a device job with UIKit mapped never gets a FrontBoard name from the generation (the
  * generation only sees the device host as the sender, so the rule is applied here, where the real sender is known) */
 if(target&&down&&!strncmp(name,"com.apple.frontboard.",21)&&uis_process_maps_uikit(sender))target=MACH_PORT_NULL;
#endif
 if(target&&mach_port_mod_refs(mach_task_self(),target,MACH_PORT_RIGHT_SEND,1))target=MACH_PORT_NULL;
 if(target)registry_forward_live++;
 pthread_mutex_unlock(&device_lock);
 if(!target)return 0;
 struct registry_forward *f=calloc(1,sizeof(*f));
 if(!f){mach_port_deallocate(mach_task_self(),target);pthread_mutex_lock(&device_lock);registry_forward_live--;pthread_mutex_unlock(&device_lock);return 0;}
 f->target=target;f->reply=h->msgh_remote_port;f->routine=routine;f->sender=sender;f->down=down;snprintf(f->name,sizeof(f->name),"%s",name);
 f->size=h->msgh_size; memcpy(f->msg,h,h->msgh_size);
 pthread_t th; if(pthread_create(&th,NULL,registry_forward_main,f)){mach_port_deallocate(mach_task_self(),target);free(f);
  pthread_mutex_lock(&device_lock);registry_forward_live--;pthread_mutex_unlock(&device_lock);return 0;}
 pthread_detach(th); h->msgh_remote_port=MACH_PORT_NULL;   /* the forward thread owns the reply right now */
 return 1;
}
/* The device host: a generation's DisplayHost registers its registry (one COPY_SEND descriptor). Only a process of the
 * current generation (a descendant of the generation pid) is accepted; the previous generation's right is dropped. */
static void device_child_register(unsigned char *bytes,size_t cap) {
 mach_msg_header_t *h=(mach_msg_header_t *)(void *)bytes;
 struct { mach_msg_header_t h; mach_msg_body_t b; mach_msg_port_descriptor_t p; } m;
 if(h->msgh_size!=sizeof(m)||!(h->msgh_bits&MACH_MSGH_BITS_COMPLEX)||((size_t)h->msgh_size+sizeof(mach_msg_audit_trailer_t))>cap){mach_msg_destroy(h);return;}
 memcpy(&m,bytes,sizeof(m)); mach_msg_audit_trailer_t tr; memcpy(&tr,bytes+(((size_t)h->msgh_size+3)&~(size_t)3),sizeof(tr));
 long sender=(long)tr.msgh_audit.val[5];
 pthread_mutex_lock(&device_lock);
 int ok=m.b.msgh_descriptor_count==1&&m.p.type==MACH_MSG_PORT_DESCRIPTOR&&m.p.disposition==MACH_MSG_TYPE_PORT_SEND&&MACH_PORT_VALID(m.p.name)&&
        device_gen_pid>0&&pid_owner_match(sender,device_gen_pid);
 if(ok){ if(MACH_PORT_VALID(registry_child))mach_port_deallocate(mach_task_self(),registry_child); registry_child=m.p.name; registry_child_pid=sender; }
 pthread_mutex_unlock(&device_lock);
 fprintf(stderr,"linux-display device-child-registry sender=%ld generation=%ld accepted=%d port=%u\n",sender,device_gen_pid,ok,ok?m.p.name:0);
 if(!ok)mach_msg_destroy(h);
}
void linux_display_set_parent_registry(mach_port_t parent) {
 const char *hp=getenv("LINUX_DISPLAY_DEVICE_HOST_PID");
 pthread_mutex_lock(&device_lock); registry_parent=parent; device_host_pid=hp?atol(hp):0; pthread_mutex_unlock(&device_lock);
 fprintf(stderr,"linux-display device-parent-registry port=%u device-host=%ld\n",parent,device_host_pid);
}
void linux_display_device_set_generation(long pid) {
 pthread_mutex_lock(&device_lock);
 device_gen_pid=pid;
 if(!pid&&MACH_PORT_VALID(registry_child)){ mach_port_deallocate(mach_task_self(),registry_child); registry_child=MACH_PORT_NULL; registry_child_pid=0; }
 { int k=0; for(int i=0;i<registry_neg_n;i++) if(!registry_neg[i].down)registry_neg[k++]=registry_neg[i]; registry_neg_n=k; }
 pthread_mutex_unlock(&device_lock);
}
void linux_display_device_register_child(void) {
 if(!MACH_PORT_VALID(registry_parent))return;
 struct { mach_msg_header_t h; mach_msg_body_t b; mach_msg_port_descriptor_t p; } m; memset(&m,0,sizeof(m));
 m.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0)|MACH_MSGH_BITS_COMPLEX; m.h.msgh_size=sizeof(m);
 m.h.msgh_remote_port=registry_parent; m.h.msgh_id=DEVICE_CHILD_REGISTER_ID; m.b.msgh_descriptor_count=1;
 m.p.name=registry; m.p.disposition=MACH_MSG_TYPE_MAKE_SEND; m.p.type=MACH_MSG_PORT_DESCRIPTOR;
 kern_return_t kr=mach_msg(&m.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(m),0,MACH_PORT_NULL,5000,MACH_PORT_NULL);
 fprintf(stderr,"linux-display device-register-child registry=%u parent=%u kr=%#x\n",registry,registry_parent,kr);
}
/* A bootstrap client can exit before it is answered; its reply right is then gone, so no reply can be made or sent. Only
 * that client was waiting: its request is dropped. This was fatal, and one short-lived client ended the app's whole
 * generation (MEASURED 4.38: WebKit's content extension looked a name up and exited while a share sheet closed;
 * "fatal bootstrap-reply-context=1"). */
static void bootstrap_reply_lost(const char *why, const char *name, unsigned sender, int rc) {
 static unsigned logged;
 if(logged++<64)fprintf(stderr,"linux-display bootstrap-reply-lost why=%s service=%s sender=%u rc=%d\n",why,name,sender,rc);
}
/* Answers "nobody serves this name" that wait (held_refusal.h). One thread sends them, started with the first. */
static struct held_refusals ld_held; static struct refusals ld_refusals[BOOTSTRAP_RESERVED_MAX];
static pthread_mutex_t ld_held_lock=PTHREAD_MUTEX_INITIALIZER; static pthread_cond_t ld_held_more=PTHREAD_COND_INITIALIZER;
static unsigned long long ld_now_ms(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts); return (unsigned long long)ts.tv_sec*1000ULL+(unsigned long long)ts.tv_nsec/1000000ULL; }
static void *ld_held_main(void *unused) {
 (void)unused; pthread_mutex_lock(&ld_held_lock);
 for(;;) {
  unsigned long long wait=0; mach_port_t to=held_refusal_due(&ld_held,ld_now_ms(),&wait);
  if(!to&&!wait){ pthread_cond_wait(&ld_held_more,&ld_held_lock); continue; }
  pthread_mutex_unlock(&ld_held_lock);
  if(!to)usleep((useconds_t)wait*1000U);
  else { xpc_object_t reply=xpc_pipe_create_reply_from_port(to);
   if(!reply)mach_port_deallocate(mach_task_self(),to);
   else { xpc_dictionary_set_int64(reply,"error",124); xpc_pipe_routine_reply(reply); xpc_release(reply); } }
  pthread_mutex_lock(&ld_held_lock);
 }
 return NULL;
}
/* 1 when the refusal of reserved name e is sent later to REPLY, which is the queue's from then on. The bootstrap thread alone calls it. */
static int ld_answer_held(struct refusals *r,const char *name,mach_port_t reply,unsigned sender) {
 unsigned long long now=ld_now_ms(); unsigned wait=refusal_wait_ms(r,now);
 static int started; static unsigned long long held; pthread_t th;
 if(!wait||(!started&&pthread_create(&th,NULL,ld_held_main,NULL)))return 0;
 if(!started){ started=1; pthread_detach(th); }
 pthread_mutex_lock(&ld_held_lock); int kept=held_refusal_add(&ld_held,reply,now+wait); pthread_cond_signal(&ld_held_more); pthread_mutex_unlock(&ld_held_lock);
 if(kept&&ld_reply_due(++held))fprintf(stderr,"linux-display held-refusal name=%s sender=%u wait_ms=%u n=%llu\n",name,sender,wait,held);
 return kept;
}
static int ld_refusal_held(struct bootstrap_reserved_entry *e,mach_port_t reply,unsigned sender) {
 long i=e-bootstrap_reserved; if(i<0||i>=BOOTSTRAP_RESERVED_MAX||!reply)return 0;
 return ld_answer_held(&ld_refusals[i],e->name,reply,sender);
}
/* The same for a name that nobody has, when a service asks for it that an app's question brought: its partner is one of those that never start
 * here, and some of iOS's services ask again at once. Only for those services: an app and the phone's own jobs get their answer as before. */
static int ld_unknown_held(const char *name,mach_port_t reply,unsigned sender) {
 static struct { char name[128]; struct refusals r; } asked[64]; int at=0;
 for(int i=0;i<64;i++){ if(!strcmp(asked[i].name,name)){ at=i; break; } if(asked[i].r.since_ms<asked[at].r.since_ms)at=i; }
 if(strcmp(asked[at].name,name)){ memset(&asked[at],0,sizeof(asked[at])); snprintf(asked[at].name,sizeof(asked[at].name),"%s",name); }
 return ld_answer_held(&asked[at].r,name,reply,sender);
}
#ifdef ARM_UIS_INITIALIZATION
/* The number of an app that asked for touch and got no: its start has failed (frostline_runs.py deaf_app). One yes is enough and takes the word
 * away for good, whichever question gets it and in whatever order the two answers go out. A new app begins without either. */
#define TOUCH_REFUSED "/frames/touch-refused.txt"
static pthread_mutex_t touch_word_lock=PTHREAD_MUTEX_INITIALIZER; static long touch_given;
static void touch_word_new_app(void) { pthread_mutex_lock(&touch_word_lock); touch_given=0; unlink(TOUCH_REFUSED); pthread_mutex_unlock(&touch_word_lock); }
#endif
#ifdef ARM_IOHID_TRANSPORT
static void touch_word(long pid,int yes) {
 pthread_mutex_lock(&touch_word_lock);
 if(pid==atomic_load_explicit(&uis_actual_child,memory_order_acquire)&&touch_given!=pid) {
  if(yes){ touch_given=pid; unlink(TOUCH_REFUSED); }
  else { int fd=open(TOUCH_REFUSED,O_WRONLY|O_CREAT|O_TRUNC|O_NOFOLLOW,0644);
   if(fd<0)fprintf(stderr,"linux-display touch-refused file errno=%d\n",errno); else { dprintf(fd,"%ld\n",pid); close(fd); } }
 }
 pthread_mutex_unlock(&touch_word_lock);
}
/* Questions for the touch service that came before the host knew the app (touch_asker.h). One thread looks at them while any waits; the
 * bootstrap thread cannot wait itself, since the question that tells who the app is comes through it as well. */
static struct touch_askers touch_waiting;
static pthread_mutex_t touch_lock=PTHREAD_MUTEX_INITIALIZER; static pthread_cond_t touch_more=PTHREAD_COND_INITIALIZER;
static void touch_host_now(struct touch_host *h) {
 audit_token_t known; memset(h,0,sizeof(*h)); h->self=(long)getpid();
 h->app=atomic_load_explicit(&uis_actual_child,memory_order_acquire);
 h->ended=atomic_load_explicit(&uis_audit_state,memory_order_acquire)==2;
 if(!uis_read_owned_child_audit(NULL,&known)){ h->is_known=1; memcpy(h->known,known.val,sizeof(h->known)); }
}
/* Whether PID can be an app whose number is not noted yet: this host's own child, and none of the jobs it started. */
static int touch_own_child(long pid) {
 long up[2]; return pid_chain(pid,up,2)==2&&up[1]==(long)getpid()&&!uis_sender_is_hosted_job(pid);
}
static void *touch_main(void *unused) {
 (void)unused; pthread_mutex_lock(&touch_lock);
 for(;;) {
  if(!touch_waiting.n){ pthread_cond_wait(&touch_more,&touch_lock); continue; }
  struct touch_host h; struct touch_asker a; touch_host_now(&h); enum touch_answer said=touch_asker_next(&touch_waiting,&h,ld_now_ms(),&a);
  pthread_mutex_unlock(&touch_lock);
  if(said==TOUCH_WAIT)usleep(1000);
  else {
   mach_port_t service=said==TOUCH_YES?cv_iohid_transport_service_port(iohid_transport):MACH_PORT_NULL; int error=service?0:45;
   touch_word((long)a.words[5],!error);   /* before the answer goes out */
   xpc_object_t reply=xpc_pipe_create_reply_from_port(a.reply); int rc=-1;
   if(!reply)mach_port_deallocate(mach_task_self(),a.reply);
   else { xpc_dictionary_set_int64(reply,"error",error); if(service)xpc_dictionary_set_mach_send(reply,"port",service); rc=xpc_pipe_routine_reply(reply); xpc_release(reply); }
   fprintf(stderr,"linux-display iohid-lookup-waited audit-pid=%u waited_ms=%llu error=%d rc=%d\n",a.words[5],ld_now_ms()-a.since_ms,error,rc);
  }
  pthread_mutex_lock(&touch_lock);
 }
 return NULL;
}
/* What this question gets now; when it waits, REPLY is the list's from then on. The bootstrap thread alone calls it. */
static enum touch_answer touch_asked(const audit_token_t *asker,mach_port_t reply) {
 struct touch_host h; touch_host_now(&h); enum touch_answer said=touch_answer(asker->val,h.app>0||touch_own_child((long)asker->val[5]),&h,0);
 if(said!=TOUCH_WAIT)return said;
 static int started; pthread_t th;
 if(!reply||(!started&&pthread_create(&th,NULL,touch_main,NULL)))return TOUCH_NO;
 if(!started){ started=1; pthread_detach(th); }
 pthread_mutex_lock(&touch_lock); int kept=touch_asker_add(&touch_waiting,reply,asker->val,ld_now_ms()); pthread_cond_signal(&touch_more); pthread_mutex_unlock(&touch_lock);
 return kept?TOUCH_WAIT:TOUCH_NO;
}
#endif
static void *registry_main(void *unused) {
 (void)unused;unsigned request_index=0;
 for (;;) {
  union {mach_msg_header_t h;unsigned char bytes[8192];} raw={0};
  struct bootstrap_gate_item *replay=bootstrap_gate_next();   /* lab 4 L4-0056 */
  /* Exact receive options observed at the genuine xpc_pipe_receive boundary:
   * message/large/interrupt/voucher plus the format-0 audit trailer. Bootstrap
   * interface messages have ID 0x40000000|routine; the ordinary XPC receive
   * helper intentionally refuses that framing. Decode the untouched inline
   * serialization with the bounded measured-interface decoder below.
   */
  int rc;
  if(replay&&!replay->large){memcpy(raw.bytes,replay->bytes,replay->length<sizeof(raw)?replay->length:sizeof(raw));rc=0;}
  else if(replay)rc=MACH_RCV_TOO_LARGE;
  else rc=mach_msg(&raw.h,0x03000a06U,0,sizeof(raw),registry,0,0);
  if(rc==MACH_RCV_INTERRUPTED)continue;
  if(rc==MACH_RCV_TOO_LARGE&&replay) {
   /* lab 4 L4-0056: a held large request, answered as the receive path below answers it. */
   unsigned char *big=replay->bytes;size_t need=replay->length;free(replay);replay=NULL;
   mach_msg_header_t *bh=(mach_msg_header_t *)(void *)big;
   if(!bootstrap_pid_domain_init(big,need)) {
    int replied=-1;
    if(MACH_MSGH_BITS_REMOTE(bh->msgh_bits)==MACH_MSG_TYPE_MOVE_SEND_ONCE&&bh->msgh_remote_port&&
       ((uint32_t)bh->msgh_id&0xffff0000U)==0x40000000U) {
     xpc_object_t r=xpc_pipe_create_reply_from_port(bh->msgh_remote_port);
     if(r){bh->msgh_remote_port=MACH_PORT_NULL;xpc_dictionary_set_int64(r,"error",45);replied=xpc_pipe_routine_reply(r);xpc_release(r);}
    }
    fprintf(stderr,"linux-display bootstrap-large-request held=1 id=%x size=%u replied=%d error=45\n",(unsigned)bh->msgh_id,bh->msgh_size,replied);
    mach_msg_destroy(bh);
   }
   free(big);continue;
  }
  if(replay){free(replay->bytes);free(replay);replay=NULL;}
  else if(!rc&&bootstrap_gate_defer(raw.bytes,sizeof(raw),0))continue;
  if(!rc&&(uint32_t)raw.h.msgh_id==BOOTSTRAP_GATE_WAKE_ID) {
   uint32_t wpid=0;
   if(bootstrap_gate_sender(raw.bytes,sizeof(raw),&wpid)&&wpid==(uint32_t)getpid()&&!(raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX))continue;
  }
  if(rc==MACH_RCV_TOO_LARGE) {
   /* lab 4 L4-0029: a request larger than this buffer stays queued (MACH_RCV_LARGE); launchd answers what it does not
    * implement with an error reply. Take it into a buffer of the reported size, answer error 45 (an interface routine:
    * the 802 pid-domain registration is handled as above) and keep serving. Ending the display here took every app down. */
   size_t need=(size_t)raw.h.msgh_size+64;
   if(need<sizeof(raw)||need>(64u<<20))die("bootstrap-mach-receive-size",rc);
   unsigned char *big=calloc(1,need);if(!big)die("bootstrap-large-alloc",ENOMEM);
   int brc=mach_msg((mach_msg_header_t *)(void *)big,0x03000a06U,0,(mach_msg_size_t)need,registry,0,0);
   if(brc){free(big);if(brc==MACH_RCV_INTERRUPTED)continue;die("bootstrap-mach-receive-large",brc);}
   if(bootstrap_gate_defer(big,need,1))continue;   /* lab 4 L4-0056: held, owned by the gate queue */
   mach_msg_header_t *bh=(mach_msg_header_t *)(void *)big;
   if(!bootstrap_pid_domain_init(big,need)) {
    int replied=-1;
    if(MACH_MSGH_BITS_REMOTE(bh->msgh_bits)==MACH_MSG_TYPE_MOVE_SEND_ONCE&&bh->msgh_remote_port&&
       ((uint32_t)bh->msgh_id&0xffff0000U)==0x40000000U) {
     xpc_object_t r=xpc_pipe_create_reply_from_port(bh->msgh_remote_port);
     if(r){bh->msgh_remote_port=MACH_PORT_NULL;xpc_dictionary_set_int64(r,"error",45);replied=xpc_pipe_routine_reply(r);xpc_release(r);}
    }
    mach_msg_audit_trailer_t btr;memset(&btr,0,sizeof(btr));
    memcpy(&btr,big+(((size_t)bh->msgh_size+3)&~(size_t)3),sizeof(btr));
    { static unsigned logged; if(logged++<32)
      fprintf(stderr,"linux-display bootstrap-large-request pid=%u id=%x size=%u bits=%x replied=%d error=45\n",
       btr.msgh_audit.val[5],(unsigned)bh->msgh_id,bh->msgh_size,bh->msgh_bits,replied); }
    mach_msg_destroy(bh);
   }
   free(big);continue;
  }
  if(rc)die("bootstrap-mach-receive",rc);
  if(device_host_mode&&(uint32_t)raw.h.msgh_id==DEVICE_CHILD_REGISTER_ID){device_child_register(raw.bytes,sizeof(raw));continue;}   /* lab 2 C55 */
  if(bootstrap_pid_domain_init(raw.bytes,sizeof(raw)))continue;   /* lab 4 L4-0029 */
  if(bootstrap_answer_event_stream(raw.bytes,sizeof(raw)))continue;   /* lab 2 C34 */
  if(bootstrap_answer_job_attrs(raw.bytes,sizeof(raw)))continue;   /* lab 2 C18 */
  if(raw.h.msgh_size<32||raw.h.msgh_size>sizeof(raw)-52||
     ((raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)&&!bootstrap_complex_refusal(raw.bytes,raw.h.msgh_size))||raw.h.msgh_voucher_port||
     MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE||
     ((uint32_t)raw.h.msgh_id&0xffff0000U)!=0x40000000U) {
   /* A provider-spawned daemon (LINUX_DISPLAY_DAEMONS) may send launchd routines
    * this provider does not implement, e.g. securityd's routine 802 with an
    * out-of-line dictionary. launchd answers an unknown routine with an error
    * reply; do the same for a daemon instead of ending the app's display. Frames
    * from any other sender keep the fatal policy below. */
   if(raw.h.msgh_size>=24&&raw.h.msgh_size<=sizeof(raw)-52) {
    mach_msg_audit_trailer_t dtr; memset(&dtr,0,sizeof(dtr));
    memcpy(&dtr,raw.bytes+(((size_t)raw.h.msgh_size+3)&~(size_t)3),sizeof(dtr));
    long dpid=(long)dtr.msgh_audit.val[5]; int is_daemon=bootstrap_webkit_is_helper(dpid)||pid_owns_a_name(dpid);
#ifdef ARM_BOOTSTRAP_UNKNOWN_ROUTINE_REPLY
    /* lab 3 0181: launchd answers an unknown routine from ANY client with an error reply; it does not end the
     * session. A well-formed xpc pipe request (MOVE_SEND_ONCE reply right, 0x4000xxxx id) from the app or another
     * child gets the same error-45 reply as a daemon (descriptors destroyed, nothing admitted). Other framings
     * keep the fatal policy below. Measured: DuckDuckGo/NetNewsWire send routine 802 (complex, OOL dictionary)
     * and DisplayHost ended, invalidating every BS connection it serves (BKS then exit()s). */
    if(!is_daemon&&MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)==MACH_MSG_TYPE_MOVE_SEND_ONCE&&raw.h.msgh_remote_port&&
       ((uint32_t)raw.h.msgh_id&0xffff0000U)==0x40000000U&&!raw.h.msgh_voucher_port)is_daemon=2;
#endif
    if(is_daemon) {
     int replied=-1;
     if(MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)==MACH_MSG_TYPE_MOVE_SEND_ONCE&&raw.h.msgh_remote_port&&
        ((uint32_t)raw.h.msgh_id&0xffff0000U)==0x40000000U) {
      xpc_object_t dreply=xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
      if(dreply) { raw.h.msgh_remote_port=MACH_PORT_NULL; xpc_dictionary_set_int64(dreply,"error",45);
       replied=xpc_pipe_routine_reply(dreply); xpc_release(dreply); }
     }
     fprintf(stderr,"linux-display %s-unsupported-bootstrap pid=%ld routine=%u size=%u bits=%x replied=%d error=45\n",
      is_daemon==2?"client":"daemon",dpid,(unsigned)raw.h.msgh_id&0xffffU,raw.h.msgh_size,raw.h.msgh_bits,replied);
     mach_msg_destroy(&raw.h);
     continue;
    }
   }
   /* Preserve the receive buffer before refusing an unknown frame. It was
    * zero-initialized above; no descriptor address is followed or admitted. */
   FILE *unknown=fopen("/frames/bootstrap-unsupported.msg","wbx");
   if(!unknown)die("unsupported-bootstrap-evidence-open",errno);
   if(fwrite(raw.bytes,1,sizeof(raw),unknown)!=sizeof(raw)||fclose(unknown))
    die("unsupported-bootstrap-evidence-write",EIO);
   fprintf(stderr,"linux-display unsupported-bootstrap id=%u size=%u bits=%x remote=%u local=%u voucher=%u buffer=%zu\n",
    (unsigned)raw.h.msgh_id,raw.h.msgh_size,raw.h.msgh_bits,raw.h.msgh_remote_port,
    raw.h.msgh_local_port,raw.h.msgh_voucher_port,sizeof(raw));
   die("unsupported-bootstrap-framing",1);
  }
  unsigned evidence_index=request_index++;   /* lab 2 C55 */
  /* The measured preferences read completes despite hundreds of diagnostic
   * lookups; the full app exceeds 1024 during startup and its repeated
   * diagnosticd lookups reached 16384 after 122s on h71. Retain the raw bytes
   * of the first 16384 requests; later requests are still decoded, answered
   * and logged below, only without a per-request evidence file. The harness
   * limits runtime and the request count stays finite.
   * This changes storage/work accounting, not service admission or replies. */
  /* P33: securityd, then run with OS_ACTIVITY_MODE unset, looked up the absent com.apple.diagnosticd about 900 times a
   * second, about 1.05M requests in a 20-minute session (every job now runs it disabled: spawn_env.h). The bound only
   * keeps the count finite (evidence files stop at 16384 above), so it is raised past any harness session. */
  if(request_index>8388608)die("bootstrap-request-bound",1);
  size_t length=raw.h.msgh_size+52;
#ifndef ARM_BOOTSTRAP_EVIDENCE_MAX_FILES
  if(request_index<=16384) {
   bootstrap_evidence_keep(evidence_index,raw.bytes,length);   /* advisory: never ends the service */
  } else if(request_index==16385) {
   fprintf(stderr,"linux-display bootstrap-evidence-retention-complete files=16384 later-requests-logged-only=1\n");
  }
#else
  /* Optional diagnostic-storage bound (app-runner --bootstrap-evidence-files):
   * keep raw bytes of only the first N requests. Every request is still decoded,
   * admitted or refused, answered and logged exactly as above; the request bound,
   * the unsupported-framing file and the UIS audit file are unchanged. */
  _Static_assert(ARM_BOOTSTRAP_EVIDENCE_MAX_FILES>=1&&ARM_BOOTSTRAP_EVIDENCE_MAX_FILES<=16384,"bootstrap evidence files must be 1..16384");
  if(request_index<=ARM_BOOTSTRAP_EVIDENCE_MAX_FILES) {
   bootstrap_evidence_keep(evidence_index,raw.bytes,length);   /* advisory: never ends the service */
  } else if(request_index==ARM_BOOTSTRAP_EVIDENCE_MAX_FILES+1) {
   fprintf(stderr,"linux-display bootstrap-evidence-retention-complete files=%u configured=1 later-requests-logged-only=1\n",
    (unsigned)ARM_BOOTSTRAP_EVIDENCE_MAX_FILES);
  }
#endif
  uint64_t routine=(uint32_t)raw.h.msgh_id&0xffffU;
  audit_token_t sender; { mach_msg_audit_trailer_t tr0; memset(&tr0,0,sizeof(tr0)); memcpy(&tr0,raw.bytes+(((size_t)raw.h.msgh_size+3)&~(size_t)3),sizeof(tr0)); sender=tr0.msgh_audit; }
#ifdef ARM_UIS_INITIALIZATION
  scene_capture_job_audit(sender);
#endif
  { static unsigned msg_seen; if(msg_seen<400) { msg_seen++;
     fprintf(stderr,"linux-display bootstrap-msg pid=%u routine=%llu size=%u\n",sender.val[5],(unsigned long long)routine,raw.h.msgh_size); } }
  if(routine!=207&&routine!=804) {
   unsigned n=raw.h.msgh_size<512?raw.h.msgh_size:512;
   { mach_msg_audit_trailer_t tr; memset(&tr,0,sizeof(tr));
    memcpy(&tr,raw.bytes+(((size_t)raw.h.msgh_size+3)&~(size_t)3),sizeof(tr));
    fprintf(stderr,"linux-display bootstrap-unknown-routine pid=%u routine=%llu size=%u bits=%x descriptors=%u hex=",tr.msgh_audit.val[5],
    (unsigned long long)routine,raw.h.msgh_size,raw.h.msgh_bits,
    (raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)&&raw.h.msgh_size>=28?((uint32_t *)raw.bytes)[6]:0); }
   for(unsigned i=24;i<n;i++)fprintf(stderr,"%02x",((unsigned char *)raw.bytes)[i]);
   fprintf(stderr,"\n");
  }
  struct bootstrap_lookup request;
  int decoded=!bootstrap_decode_request(raw.bytes+24,raw.h.msgh_size-24,(uint32_t)routine,&request);
  { extern void linux_display_job_extension_name(long,char *,size_t) __attribute__((weak));   /* an extension with a process per host (launcher.c) */
    if(decoded&&linux_display_job_extension_name)linux_display_job_extension_name((long)sender.val[5],request.name,sizeof(request.name)); }
  const char *name=decoded?request.name:"<unsupported-interface>";
  /* lab 2 C104: launch_activate_socket (see launchd_socket_fd) */
  if(decoded&&routine==805&&(request.flags&0x20)&&launchd_socket_declared(request.name)&&launchd_socket_sender_hosted((long)sender.val[5])) {
   int serr=0, sfd=launchd_socket_fd(request.name,&serr);
   xpc_object_t sreply=xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
   if(!sreply){bootstrap_reply_lost("context",request.name,sender.val[5],0);mach_msg_destroy(&raw.h);continue;}
   raw.h.msgh_remote_port=MACH_PORT_NULL;
   if(sfd>=0){ xpc_object_t fds=xpc_array_create(NULL,0); xpc_array_set_fd(fds,XPC_ARRAY_APPEND,sfd);
     xpc_dictionary_set_int64(sreply,"error",0); xpc_dictionary_set_value(sreply,"port",fds); xpc_release(fds); }
   else xpc_dictionary_set_int64(sreply,"error",serr?serr:5);
   int src=xpc_pipe_routine_reply(sreply); xpc_release(sreply);
   fprintf(stderr,"linux-display launchd-socket-activate name=%s sender=%u fd=%d error=%d rc=%d\n",request.name,sender.val[5],sfd,sfd>=0?0:serr,src);
   mach_msg_destroy(&raw.h);
   if(src)bootstrap_reply_lost("send",request.name,sender.val[5],src);
   continue;
  }
  /* Snapshot the real right before the policy check. The optional observer
   * only retires its admission; its right remains alive until process exit. */
  if(decoded&&(routine==804||routine==805||routine==206)&&bootstrap_webkit_dynamic(request.name)) {   /* lab 4 L4-0002, issue #3287 */
   struct bootstrap_webkit_entry *we=bootstrap_webkit_find(request.name);
   if(we)bootstrap_webkit_check(we,1);
   if(routine!=804&&bootstrap_webkit_ui_pid(request.name)==(long)sender.val[5])bootstrap_webkit_abandoned(request.name);   /* the bridge: its helper ended */
   else if(!we&&routine!=206) {
    /* only the UI process the name carries, or a descendant of it (the helper), makes the entry; every process here descends from this one */
    int rr=pid_owner_match((long)sender.val[5],bootstrap_webkit_ui_pid(request.name))&&!pid_owner_match((long)getpid(),bootstrap_webkit_ui_pid(request.name))?bootstrap_webkit_reserve(request.name):BOOTSTRAP_RESERVE_SENDER; static unsigned long long refused;
    if(!rr||ld_reply_due(++refused))
     fprintf(stderr,"linux-display webkit-dynamic-reserve name=%s routine=%llu pid=%u rc=%d reason=%s live=%d max=%d refused=%llu\n",request.name,
      (unsigned long long)routine,sender.val[5],rr,bootstrap_reserve_reason(rr),bootstrap_webkit_live(),BOOTSTRAP_WEBKIT_MAX,refused);
   }
  }
  /* lab 2 C95: a lookup of a running extension job's sub-service before the job checked it in (launchd: registered from the job) */
  if(decoded&&(routine==804||routine==207)&&!bootstrap_service_find(request.name)) {
   extern long linux_display_job_extension_for_name(const char *) __attribute__((weak));
   long xo=linux_display_job_extension_for_name?linux_display_job_extension_for_name(request.name):0;
   if(xo>0&&!display_reserve_name(request.name)){ struct bootstrap_reserved_entry *xe=bootstrap_service_find(request.name); if(xe)xe->owner=xo;
    fprintf(stderr,"linux-display extension-lookup-reserve name=%s owner=%ld sender=%u\n",request.name,xo,sender.val[5]); }
  }
  /* lab 2 C105: per-pid services (see perpid_service_checkin) */
  if(decoded&&(routine==805||routine==206||routine==207||routine==804)&&strstr(request.name,"axserver")) {
   static unsigned axlog; if(axlog++<64)fprintf(stderr,"linux-display axserver-request routine=%llu name=%s flags=%#llx targetpid=%lld sender=%u declared=%d\n",
    (unsigned long long)routine,request.name,(unsigned long long)request.flags,(long long)request.targetpid,sender.val[5],perpid_service_declared(request.name));
  }
  if(decoded&&perpid_service_declared(request.name)&&!bootstrap_service_find(request.name)&&
     ((routine==805||routine==206)||((routine==207||routine==804)&&request.targetpid>0))) {
   extern void xpc_dictionary_set_mach_recv(xpc_object_t, const char *, mach_port_t);
   int pin=routine==805||routine==206; mach_port_t pport=pin?perpid_service_checkin(request.name,(long)sender.val[5]):perpid_service_find(request.name,(long)request.targetpid);
   xpc_object_t preply=xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
   if(!preply){bootstrap_reply_lost("context",request.name,sender.val[5],0);mach_msg_destroy(&raw.h);continue;}
   raw.h.msgh_remote_port=MACH_PORT_NULL;
   xpc_dictionary_set_int64(preply,"error",pport?0:124);
   if(pport&&pin)xpc_dictionary_set_mach_recv(preply,"port",pport);
   else if(pport)xpc_dictionary_set_mach_send(preply,"port",pport);
   int prc=xpc_pipe_routine_reply(preply); xpc_release(preply);
   { static unsigned pplog; if(pplog++<256)fprintf(stderr,"linux-display perpid-%s name=%s pid=%lld sender=%u port=%u error=%d rc=%d\n",pin?"checkin":"lookup",
      request.name,pin?(long long)sender.val[5]:(long long)request.targetpid,sender.val[5],pport,pport?0:124,prc); }
   mach_msg_destroy(&raw.h);
   if(prc)bootstrap_reply_lost("send",request.name,sender.val[5],prc);
   continue;
  }
  mach_port_t service=decoded?(mach_port_t)bootstrap_lookup_port(&request):MACH_PORT_NULL;
  extern void xpc_dictionary_set_mach_recv(xpc_object_t, const char *, mach_port_t);
  int checkin=0, absent=0, told=0, error;
  if(routine==805||routine==206) {   /* lab 4 L4-0009: 206 = legacy check-in, same reply */
   /* launchd check-in: the owner's first check-in takes the reserved receive
    * right (MOVE_RECEIVE) and the provider keeps its send right for lookups. */
   struct bootstrap_reserved_entry *re=decoded?bootstrap_service_find(request.name):NULL;
   /* lab 2 C95: an extension job checks in the Mach services its bundle's launchd job would declare; launchd would have
    * reserved them from the job, here the job's first check-in of a name nobody holds reserves it for the job */
   if(decoded&&!re&&!bootstrap_webkit_dynamic(request.name)&&linux_display_job_is_extension&&linux_display_job_is_extension((long)sender.val[5])&&!display_reserve_name(request.name)) {
    re=bootstrap_service_find(request.name); if(re)re->owner=(long)sender.val[5];
    fprintf(stderr,"linux-display extension-checkin-reserve name=%s pid=%u ok=%d\n",request.name,sender.val[5],re!=NULL);
   }
   if(re&&re->owner==0&&bootstrap_webkit_dynamic(re->name)&&pid_owner_match((long)sender.val[5],bootstrap_webkit_ui_pid(re->name))) {   /* lab 4 L4-0002: first checker owns it; issue #3287: a descendant of its UI process */
    bootstrap_webkit_claim(re->name,(long)sender.val[5]);
    fprintf(stderr,"linux-display webkit-dynamic-owner name=%s pid=%ld\n",re->name,re->owner);
   }
   if(!decoded) error=45;
   else if(re&&re->owner>0&&pid_owner_match((long)sender.val[5],re->owner)&&(re->moved||bootstrap_reserved_right(re))) {
    if(!re->moved) {
     re->moved=1; service=re->recv_port; checkin=1;
     if(!strcmp(request.name,"com.apple.iphone.axserver-systemwide")){
      int alias=perpid_service_alias("com.apple.iphone.axserver",(long)sender.val[5],service);
      fprintf(stderr,"linux-display ax-host-application-alias pid=%u result=%d\n",sender.val[5],alias);
     }
     fprintf(stderr,"linux-display reserved-move name=%s pid=%ld\n",re->name,re->owner);
    }
    error=0;
   } else error=re?124:124;
  } else {
   /* v10 behaviour for undecoded routines: no body scan, no name guess. */
   error=bootstrap_lookup_error((uint32_t)routine,decoded?&request:NULL);
   /* lab 2 C53: routine 720 is libxpc's service-instance query (xpc_get_instance -> _xpc_get_service_instance, request {pid}).
    * launchd answers 113 for a job that is not a multi-instance service; libxpc reads 0 as "instance UUID in the reply", 113 as "no
    * instance" and traps on anything else (MEASURED, 23F77 libxpc). The 45 below made every caller trap: assistantd
    * (AFProcessIsRunningAsInstance) died on each start. Frostline hosts no multi-instance jobs, so the answer is always 113. */
   if(routine==720) error=113;
   /* A name that nobody here has may be a service of iOS that no app has asked for yet: its job joins now and waits for its first message like
    * every job on demand (launcher.c linux_display_service_take_in). */
   if(error==124&&decoded&&(routine==207||routine==804)&&!bootstrap_service_find(request.name)&&
      !(told=linux_display_service_declared(request.name,(long)sender.val[5],pid_chain))&&
      linux_display_service_take_in(request.name,(long)sender.val[5]==device_host_pid?(long)getpid():(long)sender.val[5],pid_chain)) {
    error=bootstrap_lookup_error((uint32_t)routine,&request); service=(mach_port_t)bootstrap_lookup_port(&request); }
   if(!error&&decoded&&(routine==207||routine==804)&&linux_display_service_kept_in(request.name,(long)sender.val[5],pid_chain)) { error=124;
    static unsigned long long kept; if(ld_reply_due(++kept))fprintf(stderr,"linux-display service-kept-in name=%s sender=%u answered=124 n=%llu\n",request.name,sender.val[5],kept); }
   /* lab 2 C73: early children with demand jobs. While the L4-0056 gate is closed, every hosted job's own bootstrap requests
    * are held until this provider has initialized, so a job cannot check in yet. A lookup by this provider itself of a hosted
    * job's name (owner != 0: running, launching or demand-armed) is answered 124, as if the job were not hosted, and starts
    * nothing. MEASURED lab 2 t27 sn3/sn4: DisplayHost's own start looked up com.apple.containermanagerd.system (C54/C72's
    * LaunchServices half), demand-started it and waited for a reply the gate kept the job from giving: no first UI in 240 s.
    * That deadlock is why canon4.12 r12 made `demand` imply noearly (late children, +3-4 s first UI). Before C72 this lookup
    * found no job and was answered 124 as well. After the gate opens, the provider's lookups are answered normally. */
   if(!error&&decoded&&(routine==207||routine==804)&&atomic_load_explicit(&bootstrap_gate_closed,memory_order_acquire)&&
      sender.val[5]==(uint32_t)getpid()) {
    struct bootstrap_reserved_entry *ge=bootstrap_service_find(request.name);
    if(ge&&ge->owner&&!ge->moved) {
     error=124;
     { static unsigned gate_own; if(gate_own++<16)fprintf(stderr,"linux-display early-children own-lookup name=%s answered=124 (job requests held)\n",request.name); }
    }
   }
   /* lab 2 L2-LS-0018: a lookup of a demand-launched job's name is answered at once with the provider-held send right. As with
    * launchd the lookup alone starts nothing: the right is watched, and the first message on it starts the job (job_demand_fire).
    * libxpc looks a name up when a connection is activated and sends its first message with the client's own first one, so an app
    * that only makes a store object asks nobody anything (MEASURED: Expo Go looks remindd up at each start, never sends it a message,
    * and remindd brought searchd along). Where no right can be watched, the lookup starts the job as before. */
   if(!error&&decoded&&(routine==207||routine==804)&&linux_display_job_demand_hook) {   /* lab 2 C74: not while failed */
    struct bootstrap_reserved_entry *de=bootstrap_service_find(request.name);
    if(de&&de->owner<0){ long old=-de->owner,asker=(long)sender.val[5];
     /* a job of the device host asks through the device host: the phone's own, as DisplayHost itself */
     int wanted=linux_display_job_start_wanted(de->name,old,asker==device_host_pid?(long)getpid():asker,pid_chain);
     if(wanted<=0){ error=124; absent=wanted<0;
      static unsigned long long quiet; if(ld_reply_due(++quiet))   /* a job may ask without pause */
       fprintf(stderr,"linux-display job-demand-quiet name=%s sender=%ld answered=124 n=%llu\n",de->name,asker,quiet); }
     else if(!de->moved&&job_demand_watch(de-bootstrap_reserved,de->recv_port)){ static unsigned long long held; if(ld_reply_due(++held))
       fprintf(stderr,"linux-display job-lookup name=%s old_owner=%ld sender=%ld starts=its-first-message n=%llu\n",de->name,old,asker,held); }
     else { fprintf(stderr,"linux-display job-demand name=%s old_owner=%ld sender=%ld\n",de->name,old,asker);
      linux_display_job_demand_hook(old); } }
   }
  }
  if(error==124&&!absent&&decoded&&(routine==207||routine==804)&&sender.val[5]!=(uint32_t)getpid()) { struct bootstrap_reserved_entry *fe=bootstrap_service_find(request.name);   /* its job is gone, or not wanted */
   if(fe&&ld_refusal_held(fe,raw.h.msgh_remote_port,sender.val[5])){ raw.h.msgh_remote_port=MACH_PORT_NULL; mach_msg_destroy(&raw.h); continue; } }
#ifdef ARM_UIS_INITIALIZATION
  if(!error&&uis_initialization) {
   int audit_error=uis_capture_child_audit(raw.bytes,length,&request,(uint32_t)routine,request_index-1);
   if(audit_error==UIS_FOREIGN_PEER) {
    /* lab 2 C18: a hosted daemon (a provider-reserved job owner, e.g. lsd opening a URL) gets the separate open-application
     * endpoint (com.apple.frontboard.open only); the app's own endpoint and audit are untouched. Any other foreign peer: 124. */
    long fsender=uis_bootstrap_sender_pid(raw.bytes,length); int hosted=0;
    mach_port_t open_port=uis_listener_owner?arm_uis_listener_open_port(uis_listener_owner):MACH_PORT_NULL;
    /* lab 2 C106: in UI test runs (LINUX_DISPLAY_OPEN_FOR_UIKIT_JOBS=1) a UIKit-mapping hosted job (testmanagerd: it maps
     * UIKit but runs no UIApplication) also gets the open-application endpoint, so XCUIApplication's launch reaches the host */
    if(open_port)hosted=uis_sender_is_hosted_job(fsender)&&(!uis_process_maps_uikit(fsender)||getenv("LINUX_DISPLAY_OPEN_FOR_UIKIT_JOBS"));
    /* lab 2 C64 (viewsvc): a running view-service job (a UIKit app) gets the view-service UIS endpoint */
    mach_port_t vs_port=uis_listener_owner?arm_uis_listener_view_service_port(uis_listener_owner):MACH_PORT_NULL;
    int vsjob=vs_port&&linux_display_job_is_ui_application&&linux_display_job_is_ui_application(fsender);
    if(vsjob){ service=vs_port; error=0; hosted=2; }
    else if(hosted){ service=open_port; error=0; }
    else error=124;
    fprintf(stderr,"linux-display uis-foreign-peer service=%s sender=%ld child=%ld answered=%s\n",request.name,fsender,
     atomic_load_explicit(&uis_actual_child,memory_order_acquire),hosted==2?"view-service-uis-endpoint":hosted?"open-application-endpoint":"124");
   } else if(audit_error) {
    error=45;frontboard_admit_service(0);
    fprintf(stderr,"linux-display uis-independent-audit-refused error=%d child=%ld\n",audit_error,
     atomic_load_explicit(&uis_actual_child,memory_order_acquire));
   }
  }
#endif
#ifdef ARM_IOHID_TRANSPORT
  if(!error&&decoded&&!strcmp(request.name,"com.apple.iohideventsystem")) {
   /* Only the owned app child's frozen full audit gets the transport right;
    * lookups by this provider (UIKit is loaded here) do not, and one before the freeze waits for it. */
   audit_token_t expected;mach_msg_audit_trailer_t trailer;
   memcpy(&trailer,raw.bytes+(((size_t)raw.h.msgh_size+3)&~(size_t)3),sizeof(trailer));
   if(uis_read_owned_child_audit(NULL,&expected)||trailer.msgh_trailer_type!=MACH_MSG_TRAILER_FORMAT_0||
      trailer.msgh_trailer_size<sizeof(trailer)||memcmp(&expected,&trailer.msgh_audit,sizeof(expected))) {
    /* lab 2 C69: a running view-service job (a UIKit process showing a hosted scene) gets its own transport, as each
     * BackBoard client has its own IOHIDEventSystemClient connection; events reach it only when routed to its scene. */
    mach_port_t vsp=trailer.msgh_trailer_type==MACH_MSG_TRAILER_FORMAT_0&&trailer.msgh_trailer_size>=sizeof(trailer)?
     vs_hid_port_for(&trailer.msgh_audit):MACH_PORT_NULL;
    if(vsp){ service=vsp;
     fprintf(stderr,"linux-display iohid-lookup-view-service audit-pid=%u\n",trailer.msgh_audit.val[5]);
    } else if(iohid_injector_port&&trailer.msgh_trailer_type==MACH_MSG_TRAILER_FORMAT_0&&
              uis_sender_is_hosted_job((long)trailer.msgh_audit.val[5])) {
     /* lab 2 C106: a hosted job (testmanagerd) gets the event-injector role: its synthesized events (Home, touches, keys)
      * reach the host's actions through it, as a device's go to backboardd's event system */
     service=iohid_injector_port;
     fprintf(stderr,"linux-display iohid-lookup-injector audit-pid=%u\n",trailer.msgh_audit.val[5]);
    } else {
     /* the app may ask before the host knows it: that question waits (touch_asker.h). Anybody else gets no, as before. */
     int kernels=trailer.msgh_trailer_type==MACH_MSG_TRAILER_FORMAT_0&&trailer.msgh_trailer_size>=sizeof(trailer);
     enum touch_answer said=kernels?touch_asked(&trailer.msgh_audit,raw.h.msgh_remote_port):TOUCH_NO;
     if(said==TOUCH_WAIT){ raw.h.msgh_remote_port=MACH_PORT_NULL; mach_msg_destroy(&raw.h); continue; }
     if(said==TOUCH_NO){ error=45; if(kernels)touch_word((long)trailer.msgh_audit.val[5],0);
      fprintf(stderr,"linux-display iohid-lookup-audit-refused audit-pid=%u\n",trailer.msgh_audit.val[5]); }
    }
   } else touch_word((long)trailer.msgh_audit.val[5],1);
  }
#endif
  /* lab 2 C55: a name nobody serves here is looked up in the other registry of the device (generation <-> device host) */
  if(error==124&&!told&&decoded&&(routine==207||routine==804)&&(MACH_PORT_VALID(registry_parent)||device_host_mode)&&
     !bootstrap_service_find(request.name)&&   /* lab 2 C74: a failed hosted job's name is not served elsewhere */
     !bootstrap_webkit_dynamic(request.name)&&   /* issue #3287: a helper and its UI process share this registry; a refused name must not take a slot in the other one */
     registry_try_forward(&raw.h,request.name,(uint32_t)routine,(long)sender.val[5])){mach_msg_destroy(&raw.h);continue;}
  /* Nobody has the name: the log says what the app asked for, and why it does not get it (launcher.c linux_display_service_missing). */
  if(error==124&&!told&&decoded&&(routine==207||routine==804)&&!bootstrap_service_find(request.name)) {
   linux_display_service_missing(request.name,(long)sender.val[5]==device_host_pid?(long)getpid():(long)sender.val[5],pid_chain);
   if(linux_display_job_is_service((long)sender.val[5])&&raw.h.msgh_remote_port&&ld_unknown_held(request.name,raw.h.msgh_remote_port,sender.val[5])){
    raw.h.msgh_remote_port=MACH_PORT_NULL; mach_msg_destroy(&raw.h); continue; } }
  int known=error==0;
  if(!known)service=MACH_PORT_NULL;
  xpc_object_t reply=xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
  if(!reply){if(checkin)bootstrap_webkit_reply_lost(name);bootstrap_reply_lost("context",name,sender.val[5],0);mach_msg_destroy(&raw.h);continue;}
  raw.h.msgh_remote_port=MACH_PORT_NULL; /* the reply object owns this actual right */
  /* routine 904 arrives with an empty dictionary (a libxpc start-up handshake);
   * answer it with an empty dictionary rather than an error dictionary. */
  xpc_dictionary_set_int64(reply,"error",error);
  /* Each exact admitted name routes to its own separately allocated right. */
  if(known&&!service)die("bootstrap-service-port",1);
  if(known&&checkin)xpc_dictionary_set_mach_recv(reply,"port",service);
  else if(known)xpc_dictionary_set_mach_send(reply,"port",service);
  rc=xpc_pipe_routine_reply(reply);
  { unsigned long long reply_n=ld_reply_count(routine,name,error); /* canon4.7 (P72): deduplicated, counted */
    if(rc||ld_reply_due(reply_n))
     fprintf(stderr,"linux-display bootstrap-reply routine=%llu service=%s decoded=%d error=%d provided=%d port=%u rc=%d n=%llu sender=%u\n",(unsigned long long)routine,name,decoded,error,known,service,rc,reply_n,sender.val[5]); }
  xpc_release(reply);mach_msg_destroy(&raw.h);
  if(rc&&checkin)bootstrap_webkit_reply_lost(name);
  if(rc)bootstrap_reply_lost("send",name,sender.val[5],rc);
 }
}

/* Validate only inline descriptor bounds/types before asking genuine
 * mach_msg_destroy to release received rights/OOL. No attached address is
 * dereferenced by this observer. Unknown layouts remain owned by this finite
 * provider until process exit rather than guessing how to walk them. */
static int frontboard_destroyable(const unsigned char *bytes,size_t size,uint32_t *count) {
 const mach_msg_header_t *head=(const mach_msg_header_t *)bytes;*count=0;
 if(!(head->msgh_bits&MACH_MSGH_BITS_COMPLEX))return 1;
 size_t offset=sizeof(*head)+sizeof(mach_msg_body_t);
 if(size<offset)return 0;
 mach_msg_body_t body;memcpy(&body,bytes+sizeof(*head),sizeof(body));
 *count=body.msgh_descriptor_count;
 if(*count>(size-offset)/sizeof(mach_msg_type_descriptor_t))return 0;
 for(uint32_t i=0;i<*count;i++) {
  mach_msg_type_descriptor_t descriptor;
  if(size-offset<sizeof(descriptor))return 0;
  memcpy(&descriptor,bytes+offset,sizeof(descriptor));
  size_t length;
  switch(descriptor.type) {
   case MACH_MSG_PORT_DESCRIPTOR:length=sizeof(mach_msg_port_descriptor_t);break;
   case MACH_MSG_OOL_DESCRIPTOR:
   case MACH_MSG_OOL_VOLATILE_DESCRIPTOR:length=sizeof(mach_msg_ool_descriptor_t);break;
   case MACH_MSG_OOL_PORTS_DESCRIPTOR:length=sizeof(mach_msg_ool_ports_descriptor_t);break;
   case MACH_MSG_GUARDED_PORT_DESCRIPTOR:length=sizeof(mach_msg_guarded_port_descriptor_t);break;
   default:return 0;
  }
  if(length>size-offset)return 0;
  offset+=length;
 }
 return 1;
}
static void *frontboard_observer_main(void *unused) {
 (void)unused;unsigned index=0;
 /* At most 32 consumed requests and 120 one-second receive attempts. The
  * harness additionally bounds the whole app. No semantic reply is sent. */
 for(unsigned attempt=0;attempt<120&&index<32;attempt++) {
  union {mach_msg_header_t h;unsigned char bytes[16384];} raw={0};
  int rc=mach_msg(&raw.h,0x03000a06U|MACH_RCV_TIMEOUT,0,sizeof(raw),frontboard_observer,1000,0);
  if(rc==MACH_RCV_INTERRUPTED||rc==MACH_RCV_TIMED_OUT)continue;
  if(rc) {
   /* TOO_LARGE is not dequeued: its attached resources remain kernel-owned.
    * Retire admission and retain this receive right until provider exit. */
   fprintf(stderr,"linux-display frontboard-observation receive-error=%d required-size=%u cap=%zu no-reply=1\n",rc,raw.h.msgh_size,sizeof(raw));
   break;
  }
  if(raw.h.msgh_size<sizeof(raw.h)||raw.h.msgh_size>sizeof(raw)-sizeof(mach_msg_trailer_t)) {
   fprintf(stderr,"linux-display frontboard-observation unsupported-framing size=%u retained-until-exit=1\n",raw.h.msgh_size);
   break;
  }
  mach_msg_header_t head=raw.h;
  size_t offset=(head.msgh_size+3u)&~(size_t)3u;
  mach_msg_trailer_t trailer={0};memcpy(&trailer,raw.bytes+offset,sizeof(trailer));
  int trailer_valid=trailer.msgh_trailer_size>=sizeof(trailer)&&trailer.msgh_trailer_size<=sizeof(raw)-offset;
  size_t length=trailer_valid?offset+trailer.msgh_trailer_size:head.msgh_size;
  uint32_t descriptors=0;
  int destroyable=frontboard_destroyable(raw.bytes,head.msgh_size,&descriptors);
  char path[96];snprintf(path,sizeof(path),"/frames/frontboard-request-%u.msg",index);
  FILE *file=fopen(path,"wbx");if(!file)die("frontboard-evidence-open",errno);
  if(fwrite(raw.bytes,1,length,file)!=length||fclose(file))die("frontboard-evidence-write",1);
  fprintf(stderr,"linux-display frontboard-observation index=%u id=%d bits=%x size=%u captured=%zu descriptors=%u destroyable=%d no-reply=1 activation-qualified=0\n",index,head.msgh_id,head.msgh_bits,head.msgh_size,length,descriptors,destroyable);
  if(destroyable)mach_msg_destroy(&raw.h);
  snprintf(path,sizeof(path),"/frames/frontboard-request-%u.json",index++);
  file=fopen(path,"wbx");if(!file)die("frontboard-metadata-open",errno);
  int written=fprintf(file,"{\"id\":%d,\"bits\":%u,\"message_size\":%u,\"captured_bytes\":%zu,\"complex\":%s,\"descriptor_count\":%u,\"trailer_valid\":%s,\"trailer_size\":%u,\"message_destroyed\":%s,\"retained_until_provider_exit\":%s,\"capture_scope\":\"received-inline-and-trailer-only\",\"attached_addresses_dereferenced\":false,\"semantic_reply_sent\":false,\"activation_qualified\":false,\"ui_passed\":false,\"actual_input\":false}\n",
   head.msgh_id,head.msgh_bits,head.msgh_size,length,(head.msgh_bits&MACH_MSGH_BITS_COMPLEX)?"true":"false",descriptors,
   trailer_valid?"true":"false",trailer_valid?trailer.msgh_trailer_size:0,destroyable?"true":"false",destroyable?"false":"true");
  int closed=fclose(file);if(written<0||closed)die("frontboard-metadata-write",1);
  if(!destroyable||!trailer_valid)break;
 }
 frontboard_admit_service(0);
 fprintf(stderr,"linux-display frontboard-observation retired requests=%u semantic-replies=0 endpoint-right-retained-until-exit=1\n",index);
 return NULL;
}

/* Transport observation only. Genuine libxpc owns the check-in receive/send
 * rights and constructs peers. Retaining the first messages also retains their
 * unanswered reply resources until this finite provider exits. No semantic
 * reply, empty acknowledgement, activation or application-state change occurs.
 * All peer handlers target the same serial queue, which owns these bounds. */
static const char *frontboard_xpc_type(xpc_object_t value) {
 if(!value)return "null-input";
 xpc_type_t type=xpc_get_type(value);
 if(type==XPC_TYPE_DICTIONARY)return "dictionary";
 if(type==XPC_TYPE_CONNECTION)return "connection";
 if(type==XPC_TYPE_ERROR)return "error";
 if(type==XPC_TYPE_STRING)return "string";
 if(type==XPC_TYPE_UINT64)return "uint64";
 if(type==XPC_TYPE_INT64)return "int64";
 if(type==XPC_TYPE_BOOL)return "bool";
 if(type==XPC_TYPE_DOUBLE)return "double";
 if(type==XPC_TYPE_DATA)return "data";
 if(type==XPC_TYPE_ARRAY)return "array";
 if(type==XPC_TYPE_ENDPOINT)return "endpoint";
 if(type==XPC_TYPE_UUID)return "uuid";
 if(type==XPC_TYPE_NULL)return "null";
 return "other";
}
static void frontboard_json_string(FILE *file,const char *bytes,size_t length,size_t bound) {
 fputc('"',file);
 if(bytes)for(size_t i=0;i<length&&i<bound;i++) {
  unsigned char c=(unsigned char)bytes[i];
  if(c=='"'||c=='\\')fprintf(file,"\\%c",c);
  else if(c<0x20||c>=0x7f)fprintf(file,"\\u%04x",c);
  else fputc(c,file);
 }
 fputc('"',file);
}
static void frontboard_xpc_value(FILE *file,xpc_object_t value) {
 fprintf(file,"{\"type\":\"%s\"",frontboard_xpc_type(value));
 if(value) {
  xpc_type_t type=xpc_get_type(value);
  if(type==XPC_TYPE_UINT64)fprintf(file,",\"value\":%llu",(unsigned long long)xpc_uint64_get_value(value));
  else if(type==XPC_TYPE_INT64)fprintf(file,",\"value\":%lld",(long long)xpc_int64_get_value(value));
  else if(type==XPC_TYPE_BOOL)fprintf(file,",\"value\":%s",xpc_bool_get_value(value)?"true":"false");
  else if(type==XPC_TYPE_DOUBLE) {
   double number=xpc_double_get_value(value);uint64_t bits;memcpy(&bits,&number,sizeof(bits));
   if(isfinite(number))fprintf(file,",\"value\":%.17g",number);
   else fprintf(file,",\"nonfinite_bits\":\"%016llx\"",(unsigned long long)bits);
  } else if(type==XPC_TYPE_STRING) {
   size_t length=xpc_string_get_length(value);const char *bytes=xpc_string_get_string_ptr(value);
   fprintf(file,",\"bytes\":%zu,\"truncated\":%s,\"value\":",length,length>256?"true":"false");
   frontboard_json_string(file,bytes,bytes?length:0,256);
  } else if(type==XPC_TYPE_DATA)fprintf(file,",\"bytes\":%zu",xpc_data_get_length(value));
  else if(type==XPC_TYPE_ARRAY)fprintf(file,",\"count\":%zu",xpc_array_get_count(value));
  else if(type==XPC_TYPE_DICTIONARY)fprintf(file,",\"count\":%zu",xpc_dictionary_get_count(value));
  else if(type==XPC_TYPE_UUID) {
   const unsigned char *bytes=xpc_uuid_get_bytes(value);fputs(",\"hex\":\"",file);
   if(bytes)for(unsigned i=0;i<16;i++)fprintf(file,"%02x",bytes[i]);
   fputc('"',file);
  }
 }
 fputc('}',file);
}
static void frontboard_xpc_record(unsigned index,unsigned peer_index,xpc_object_t message) {
 char path[96];snprintf(path,sizeof(path),"/frames/frontboard-xpc-%u.json",index);
 FILE *file=fopen(path,"wbx");if(!file)die("frontboard-xpc-evidence-open",errno);
 fprintf(file,"{\"kind\":\"frontboard-xpc-transport-observation\",\"index\":%u,\"peer_index\":%u,\"peer_pid_observed\":false,\"listener_binding\":\"frontboard-xpc-listener.json\",\"type\":\"%s\",\"string_encoding\":\"escaped-byte-prefix\",\"retained_until_provider_exit\":true,\"semantic_reply_sent\":false,\"activation_qualified\":false,\"ui_passed\":false,\"actual_input\":false",
  index,peer_index,frontboard_xpc_type(message));
 char *description=xpc_copy_description(message);
 if(description) {
  size_t length=strnlen(description,8193);
  char raw_path[112];snprintf(raw_path,sizeof(raw_path),"/frames/frontboard-xpc-%u.description.txt",index);
  FILE *raw=fopen(raw_path,"wbx");if(!raw)die("frontboard-xpc-description-open",errno);
  size_t raw_length=length>8192?8192:length;
  int raw_failed=fwrite(description,1,raw_length,raw)!=raw_length;
  if(fclose(raw)||raw_failed)die("frontboard-xpc-description-write",1);
  fprintf(file,",\"description_truncated\":%s,\"description\":",length>8192?"true":"false");
  frontboard_json_string(file,description,length,1024);
  fprintf(file,",\"description_json_prefix_truncated\":%s,\"description_file\":\"frontboard-xpc-%u.description.txt\"",length>1024?"true":"false",index);
  free(description);
 } else fputs(",\"description_unavailable\":true",file);
 if(xpc_get_type(message)==XPC_TYPE_DICTIONARY) {
  size_t count=xpc_dictionary_get_count(message);__block unsigned entries=0;__block int budget_truncated=0;
  fprintf(file,",\"dictionary_count\":%zu,\"entries_truncated\":%s,\"entries\":[",count,count>64?"true":"false");
  xpc_dictionary_apply(message,^bool(const char *key,xpc_object_t value) {
   if(entries>=64)return false;
   long position=ftell(file);if(position<0)die("frontboard-xpc-evidence-position",errno);
   /* Worst-case byte escaping for one key/value stays below the 16 KiB
    * record cap. The separate raw description has its own 8 KiB cap. */
   if(position>11000){budget_truncated=1;return false;}
   if(entries++)fputc(',',file);
   size_t length=strnlen(key,257);fputs("{\"key\":",file);frontboard_json_string(file,key,length,256);
   fprintf(file,",\"key_truncated\":%s,\"value\":",length>256?"true":"false");
   frontboard_xpc_value(file,value);fputc('}',file);return true;
  });
  fprintf(file,"],\"entries_budget_truncated\":%s",budget_truncated?"true":"false");
 } else {fputs(",\"value\":",file);frontboard_xpc_value(file,message);}
 fputs("}\n",file);int failed=ferror(file);if(fclose(file)||failed)die("frontboard-xpc-evidence-write",1);
 fprintf(stderr,"linux-display frontboard-xpc-message index=%u peer=%u peer-pid-unobserved=1 type=%s retained=1 semantic-reply=0 activation-qualified=0\n",
  index,peer_index,frontboard_xpc_type(message));
}
static void frontboard_xpc_peer_event(unsigned peer_index,xpc_object_t message) {
 if(!message||xpc_get_type(message)==XPC_TYPE_ERROR) {
  if(frontboard_xpc_peer_errors[peer_index]++<4)
   fprintf(stderr,"linux-display frontboard-xpc-peer-event peer=%u type=%s semantic-reply=0\n",peer_index,frontboard_xpc_type(message));
  return;
 }
 if(frontboard_xpc_peer_cancelled[peer_index])return;
 if(frontboard_xpc_message_count>=FRONTBOARD_XPC_MAX_MESSAGES) {
  frontboard_xpc_peer_cancelled[peer_index]=1;
  frontboard_admit_service(0);
  fprintf(stderr,"linux-display frontboard-xpc-refused peer=%u error=%d reason=message-retention-bound semantic-reply=0\n",peer_index,ENOSPC);
  xpc_connection_cancel(frontboard_xpc_peers[peer_index]);return;
 }
 unsigned index=frontboard_xpc_message_count++;
 xpc_retain(message);frontboard_xpc_messages[index]=message;
 frontboard_xpc_record(index,peer_index,message);
}
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_CODE("display.libxpc-endpoint-binding", "/usr/lib/system/libxpc.dylib", fl_anchor_uis_listener_port_23F77, 0x22e04, 32);
static int frontboard_xpc_start(void) {
 typedef mach_port_t (*copy_listener_port_fn)(xpc_endpoint_t);
 void *symbol=dlsym(RTLD_DEFAULT,"xpc_endpoint_copy_listener_port_4sim");
 Dl_info binding={0},anchor={0};
 const fl_anchor_row *site=NULL;   /* patch anchor libxpc.copy-listener-port-4sim (GENERATED block above) */
 if(!symbol||!dladdr(symbol,&binding)||!dladdr((const void *)xpc_endpoint_create,&anchor)||
    !binding.dli_fname||binding.dli_fbase!=anchor.dli_fbase||!(site=FL_ANCHOR(uis_listener_port,binding.dli_fbase))||
    (uintptr_t)symbol-(uintptr_t)binding.dli_fbase!=site->offset||
    !dh_code_same(symbol,site->words,4*site->nwords))return ENOTSUP;   /* lab 2 t176: cache rewrites allowed (dh_image.h) */
 const char *suffix="/usr/lib/system/libxpc.dylib";size_t path_length=strlen(binding.dli_fname),suffix_length=strlen(suffix);
 if(path_length<suffix_length||strcmp(binding.dli_fname+path_length-suffix_length,suffix))return ENOTSUP;
 frontboard_xpc_queue=dispatch_queue_create("dev.frostline.display.frontboard-xpc",DISPATCH_QUEUE_SERIAL);
 if(!frontboard_xpc_queue)return ENOMEM;
 int rc=0;
 frontboard_xpc_listener=xpc_connection_create(NULL,frontboard_xpc_queue);
 if(!frontboard_xpc_listener){rc=ENOMEM;goto failed;}
 xpc_connection_set_event_handler(frontboard_xpc_listener,^(xpc_object_t event) {
  if(!event||xpc_get_type(event)!=XPC_TYPE_CONNECTION) {
   if(frontboard_xpc_listener_errors++<4)
    fprintf(stderr,"linux-display frontboard-xpc-listener-event type=%s semantic-reply=0\n",frontboard_xpc_type(event));
   return;
  }
  xpc_connection_t peer=(xpc_connection_t)event;
  if(frontboard_xpc_peer_count>=FRONTBOARD_XPC_MAX_PEERS) {
   frontboard_admit_service(0);
   if(!frontboard_xpc_peer_overflows++)
    fprintf(stderr,"linux-display frontboard-xpc-refused error=%d reason=peer-retention-bound semantic-reply=0\n",ENOSPC);
   xpc_connection_cancel(peer);return;
  }
  unsigned index=frontboard_xpc_peer_count++;
  xpc_retain(peer);frontboard_xpc_peers[index]=peer;
  xpc_connection_set_target_queue(peer,frontboard_xpc_queue);
  xpc_connection_set_event_handler(peer,^(xpc_object_t message){frontboard_xpc_peer_event(index,message);});
  fprintf(stderr,"linux-display frontboard-xpc-peer index=%u peer-pid-unobserved=1 retained=1 semantic-reply=0\n",index);
  xpc_connection_resume(peer);
 });
 xpc_connection_resume(frontboard_xpc_listener);
 frontboard_xpc_endpoint=xpc_endpoint_create(frontboard_xpc_listener);
 if(!frontboard_xpc_endpoint){rc=EIO;goto failed;}
 frontboard_xpc_port=((copy_listener_port_fn)symbol)(frontboard_xpc_endpoint);
 if(!MACH_PORT_VALID(frontboard_xpc_port)){rc=EIO;goto failed;}
 mach_port_type_t type=0;rc=mach_port_type(mach_task_self(),frontboard_xpc_port,&type);
 if(rc)goto failed;
 if(!(type&MACH_PORT_TYPE_SEND)){rc=EPROTO;goto failed;}
 FILE *file=fopen("/frames/frontboard-xpc-listener.json","wbx");if(!file){rc=errno;goto failed;}
 fprintf(file,"{\"kind\":\"frontboard-xpc-transport-listener\",\"image\":");frontboard_json_string(file,binding.dli_fname,path_length,1024);
 fputs(",\"symbol\":",file);frontboard_json_string(file,binding.dli_sname,binding.dli_sname?strlen(binding.dli_sname):0,128);
 fprintf(file,",\"anchor_runtime\":\"%s\",\"image_base\":\"%p\",\"export_address\":\"%p\",\"export_offset\":\"0x%x\",\"live_code32_matched\":true,\"listener_port\":%u,\"send_right_verified\":true,\"max_retained_peers\":%u,\"max_retained_messages\":%u,\"retained_until_provider_exit\":true,\"semantic_reply_sent\":false,\"activation_qualified\":false,\"ui_passed\":false,\"actual_input\":false}\n",
  site->runtime,binding.dli_fbase,symbol,(unsigned)site->offset,frontboard_xpc_port,FRONTBOARD_XPC_MAX_PEERS,FRONTBOARD_XPC_MAX_MESSAGES);
 int write_failed=ferror(file);if(fclose(file)||write_failed){rc=EIO;goto failed;}
 frontboard_admit_service(frontboard_xpc_port);
 fprintf(stderr,"linux-display frontboard-xpc-listener started port=%u peers-bound=%u messages-bound=%u transport-only=1 semantic-replies=0\n",frontboard_xpc_port,FRONTBOARD_XPC_MAX_PEERS,FRONTBOARD_XPC_MAX_MESSAGES);
 return 0;
failed:
 if(MACH_PORT_VALID(frontboard_xpc_port))mach_port_deallocate(mach_task_self(),frontboard_xpc_port);
 frontboard_xpc_port=MACH_PORT_NULL;
 if(frontboard_xpc_endpoint)xpc_release(frontboard_xpc_endpoint);
 frontboard_xpc_endpoint=NULL;
 if(frontboard_xpc_listener){xpc_connection_cancel(frontboard_xpc_listener);xpc_release(frontboard_xpc_listener);}
 frontboard_xpc_listener=NULL;
 dispatch_release(frontboard_xpc_queue);frontboard_xpc_queue=NULL;
 return rc;
}

struct info_reply {mach_msg_header_t h;NDR_record_t ndr;int32_t rc;float w,hgt,scale,reserved;uint32_t external,disabled;};
_Static_assert(sizeof(struct info_reply)==60,"pinned BKS screen-info response layout");
/* __BKSDisplayGetMainScreenInfo asks with a bare header (24 bytes). Its number is 6001012 on the default runtime and 6001013 on
 * builds 24B8117 and 24C64 (READ from BackBoardServices' own stub), where one message was put in before it. The number alone does not
 * say which message it is: on the default runtime 6001013 is SetCloneRotationDisabled, and on the later builds 6001012 is the
 * FlipBook setter. Both of those carry an argument, so neither is ever a bare header. */
static int fl_screen_info_request(int32_t id,uint32_t size,uint32_t bits) {
 return (id==6001012||id==6001013)&&size==24&&!(bits&MACH_MSGH_BITS_COMPLEX);
}
static void *display_main(void *unused) {
 (void)unused;
 for (;;) {
  union {mach_msg_header_t h;unsigned char bytes[8192];} request={0};
  int rc=mach_msg(&request.h,MACH_RCV_MSG|MACH_RCV_LARGE,0,sizeof(request),display,0,0);
  if(rc)die("display-receive",rc);
  fprintf(stderr,"linux-display mach-request id=%d size=%u bits=%x reply=%u\n",request.h.msgh_id,request.h.msgh_size,request.h.msgh_bits,request.h.msgh_remote_port);
  int known=fl_screen_info_request(request.h.msgh_id,request.h.msgh_size,request.h.msgh_bits);
  struct info_reply reply={0};reply.h.msgh_bits=MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(request.h.msgh_bits),0);
  reply.h.msgh_size=known?sizeof(reply):36;reply.h.msgh_remote_port=request.h.msgh_remote_port;
  reply.h.msgh_id=request.h.msgh_id+100;reply.ndr=NDR_record;reply.rc=known?0:-303;
  if(known){uint32_t n=fl_screen_app_scale();if(!n)n=1;   /* lab 3 v126: the app-visible screen, as MobileGestalt answers it */
   reply.w=(float)(width*n);reply.hgt=(float)(height*n);reply.scale=(float)(scale*n);reply.reserved=0;}
  rc=mach_msg(&reply.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,reply.h.msgh_size,0,0,1000,0);
  fprintf(stderr,"linux-display mach-reply known=%d rc=%d dimensions=%ux%u framebuffer=%p\n",known,rc,width,height,framebuffer);
  request.h.msgh_remote_port=MACH_PORT_NULL;mach_msg_destroy(&request.h);
  if(rc)die("display-reply",rc);
 }
}

/* Encode and verify the enumeration blob once, then keep it in a page-aligned
 * Mach-allocated region the provider owns for the process lifetime. The
 * encoding is pure C and re-checked by an independent structural walk; a
 * failure refuses to start the endpoint instead of sending bad bytes. */
static int ca_prepare_display_blob(void) {
 size_t n=ca_display_bplist_encode(ca_ool_canonical,sizeof(ca_ool_canonical),CA_DISPLAY_ID,CA_DISPLAY_NAME,CA_DISPLAY_DEVICE_NAME);
 if(!n||!ca_display_bplist_verify(ca_ool_canonical,n,CA_DISPLAY_ID,CA_DISPLAY_NAME,CA_DISPLAY_DEVICE_NAME))return EINVAL;
 vm_address_t page=0;
 kern_return_t rc=vm_allocate(mach_task_self(),&page,CA_BPLIST_MAX,VM_FLAGS_ANYWHERE);
 if(rc)return (int)rc;
 memcpy((void *)(uintptr_t)page,ca_ool_canonical,n);
 ca_ool_page=page;ca_ool_len=(mach_msg_size_t)n;
 fprintf(stderr,"linux-display ca-bplist bytes=%zu page=%p verified=1\n",n,(void *)(uintptr_t)page);
 return 0;
}
static int ca_prepare_display_mode(void) {
 int page_size=getpagesize();if(page_size<4096)return EINVAL;
 vm_address_t page=0;
 kern_return_t rc=vm_allocate(mach_task_self(),&page,(vm_size_t)page_size,VM_FLAGS_ANYWHERE);
 if(rc)return (int)rc;
 uint64_t mode=ca_display_info_mode(width,height);if(!mode)return EINVAL;
 ca_display_info_put64((unsigned char *)(uintptr_t)page,mode);
 /* This namespace owns one display. Assign its identity from the provider
  * process and resource id; it is not an Apple hardware/device identifier. */
 snprintf(ca_display_uuid,sizeof(ca_display_uuid),"%08x-0000-4000-8000-%012x",(unsigned)getpid(),CA_DISPLAY_ID);
 static const char product[]="Linux software framebuffer";
 ca_mode_resource=(struct ca_display_info_resource){
  .width=width,.height=height,.scale=scale,.display_id=CA_DISPLAY_ID,.provider_pid=(uint32_t)getpid(),
  .modes_address=page,.modes_allocation_bytes=(size_t)page_size,.page_size=(size_t)page_size,
  .uuid={ca_display_uuid,sizeof(ca_display_uuid)},.container_id={ca_display_uuid,sizeof(ca_display_uuid)},
  .product_name={product,sizeof(product)}
 };
 memcpy(ca_mode_resource.ndr,&NDR_record,sizeof(NDR_record_t));
 unsigned char proof[CA_DISPLAY_INFO_MAX_REPLY_SIZE];size_t fixed=0;
 if(!ca_display_info_encode(proof,sizeof(proof),&ca_mode_resource,&fixed))return EINVAL;
 FILE *f=fopen("/frames/ca-mode.bin","wbx");if(!f)return errno;
 if(fwrite((void *)(uintptr_t)page,1,8,f)!=8||fclose(f))return EIO;
 fprintf(stderr,"linux-display ca-mode id=%u uuid=%s page=%p allocated=%d mode=%llx framebuffer=%ux%u scale=%u nominal-hz=%u frame-clock-qualified=0\n",CA_DISPLAY_ID,ca_display_uuid,(void *)(uintptr_t)page,page_size,(unsigned long long)mode,width,height,scale,CA_DISPLAY_INFO_NOMINAL_HZ);
 return 0;
}
/* com.apple.CARenderServer responder: a real separately allocated receive
 * right with its own bounded thread, distinct from the BKS endpoint above.
 * The validation ladder mirrors the pinned __XGetDisplays exactly: complex
 * bit, exact 36-byte size, format-0 trailer type and a trailer larger than
 * 0x1f, then the scalar arg (the pinned client always sends zero; the pinned
 * server answers any other value with RetCode 5). The NDR equality check is
 * an extra strict gate on top. GetDisplayInfo describes this allocated
 * software framebuffer and retained mode page. Optional resources are absent
 * through the pinned server's null paths; opaque metadata remains experimental
 * defaults. All other operations return real errors. This advertises no
 * render submission, frame-clock, input or UIKit acceptance qualification. */
static void *ca_main(void *unused) {
 (void)unused;unsigned request_index=0;
 for(;;) {
  union {mach_msg_header_t h;unsigned char bytes[8192];} raw={0};
  /* Receive with the same measured options as the bootstrap boundary:
   * message/large/voucher plus the format-0 audit trailer (52 bytes
   * observed). The pinned server validates that trailer, so the mirrored
   * checks below need it present. */
  int rc=mach_msg(&raw.h,0x03000a06U,0,sizeof(raw),ca,0,0);
  if(rc==MACH_RCV_INTERRUPTED)continue;
  if(rc)die("ca-mach-receive",rc);
  if(raw.h.msgh_size<24||raw.h.msgh_size>sizeof(raw)-52)die("ca-request-bound",1);
  if(request_index>=16384)die("ca-request-bound",1);
  unsigned index=request_index++;
  /* Preserve the raw bounded request bytes plus the actual received trailer. */
  size_t trailer_offset=(raw.h.msgh_size+3u)&~(size_t)3u;
  mach_msg_trailer_t *trailer=(mach_msg_trailer_t *)(raw.bytes+trailer_offset);
  size_t trailer_bytes=trailer->msgh_trailer_size>=8&&trailer->msgh_trailer_size<=sizeof(raw)-trailer_offset?trailer->msgh_trailer_size:8;
  char path[96];snprintf(path,sizeof(path),"/frames/ca-request-%u.msg",index);
  FILE *evidence=fopen(path,"wbx");if(!evidence)die("ca-evidence-open",errno);
  size_t length=trailer_offset+trailer_bytes;
  if(fwrite(raw.bytes,1,length,evidence)!=length||fclose(evidence))die("ca-evidence-write",1);
  uint32_t id=(uint32_t)raw.h.msgh_id,arg=0;
  int ndr_ok=raw.h.msgh_size>=CA_GETDISPLAYS_REQUEST_SIZE&&memcmp(raw.bytes+24,&NDR_record,sizeof(NDR_record_t))==0;
  kern_return_t retcode=MIG_BAD_ID;
  if(id==CA_GETDISPLAYS_REQUEST_ID||id==CA_GETDISPLAYINFO_REQUEST_ID) {
   if(raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX)retcode=MIG_BAD_ARGUMENTS;
   else if(raw.h.msgh_size!=CA_GETDISPLAYS_REQUEST_SIZE)retcode=MIG_BAD_ARGUMENTS;
   else if(trailer->msgh_trailer_type!=0||trailer->msgh_trailer_size<=0x1f)retcode=MIG_ARRAY_TOO_LARGE;
   else {
    memcpy(&arg,raw.bytes+32,4);
    if(!ndr_ok)retcode=MIG_TYPE_ERROR;
    else if(id==CA_GETDISPLAYS_REQUEST_ID)retcode=arg?5:0;
    else retcode=arg==CA_DISPLAY_ID?0:KERN_INVALID_ARGUMENT;
   }
  }
  if(id==CA_GETDISPLAYS_REQUEST_ID&&retcode==0) {
   struct ca_getdisplays_reply reply;memset(&reply,0,sizeof(reply));
   reply.head.msgh_bits=MACH_MSGH_BITS_COMPLEX|MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits),0);
   reply.head.msgh_size=CA_GETDISPLAYS_REPLY_SIZE;
   reply.head.msgh_remote_port=raw.h.msgh_remote_port;
   reply.head.msgh_local_port=MACH_PORT_NULL; /* the pinned client requires a null received remote port */
   reply.head.msgh_voucher_port=MACH_PORT_NULL;
   reply.head.msgh_id=(mach_msg_id_t)CA_GETDISPLAYS_REPLY_ID;
   reply.body.msgh_descriptor_count=1;
   /* Out-of-line ownership: the page-aligned vm_allocate region is kept by
    * the provider (deallocate false) and never written again, so it can be
    * re-sent. The pinned server instead deallocates a fresh page per call;
    * the pinned client accepts both since it only checks the descriptor
    * type byte, the size and the byte count. */
   reply.displays.address=(void *)(uintptr_t)ca_ool_page;
   reply.displays.size=ca_ool_len;
   reply.displays.deallocate=0;
   reply.displays.copy=MACH_MSG_VIRTUAL_COPY;
   reply.displays.pad1=0;
   reply.displays.type=MACH_MSG_OOL_DESCRIPTOR;
   reply.ndr=NDR_record;
   reply.count=ca_ool_len; /* the pinned client requires count == descriptor size */
   rc=mach_msg(&reply.head,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(reply),0,MACH_PORT_NULL,1000,MACH_PORT_NULL);
   if(rc)die("ca-reply",rc);
   /* The kept owned page must still hold exactly the emitted bytes. */
   if(memcmp((const void *)(uintptr_t)ca_ool_page,ca_ool_canonical,ca_ool_len)!=0)die("ca-ool-unchanged",1);
   snprintf(path,sizeof(path),"/frames/ca-request-%u.bplist",index);
   FILE *blob=fopen(path,"wbx");if(!blob)die("ca-evidence-open",errno);
   if(fwrite((const void *)(uintptr_t)ca_ool_page,1,ca_ool_len,blob)!=ca_ool_len||fclose(blob))die("ca-evidence-write",1);
   fprintf(stderr,"linux-display ca-reply getdisplays index=%u arg=%u ool=%u page=%p rc=%d unchanged=1\n",index,arg,(unsigned)ca_ool_len,(void *)(uintptr_t)ca_ool_page,rc);
  } else if(id==CA_GETDISPLAYINFO_REQUEST_ID&&retcode==0) {
   union {mach_msg_header_t head;unsigned char bytes[CA_DISPLAY_INFO_MAX_REPLY_SIZE];} reply;
   size_t fixed=0,size=ca_display_info_encode(reply.bytes,sizeof(reply),&ca_mode_resource,&fixed);
   if(!size)die("ca-info-encode",1);
   reply.head.msgh_bits=MACH_MSGH_BITS_COMPLEX|MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits),0);
   reply.head.msgh_size=(mach_msg_size_t)size;reply.head.msgh_remote_port=raw.h.msgh_remote_port;
   reply.head.msgh_id=CA_GETDISPLAYINFO_REPLY_ID;
   snprintf(path,sizeof(path),"/frames/ca-request-%u.info",index);
   FILE *f=fopen(path,"wbx");if(!f)die("ca-info-evidence-open",errno);
   if(fwrite(reply.bytes,1,size,f)!=size||fclose(f))die("ca-info-evidence-write",1);
   rc=mach_msg(&reply.head,MACH_SEND_MSG|MACH_SEND_TIMEOUT,(mach_msg_size_t)size,0,MACH_PORT_NULL,1000,MACH_PORT_NULL);
   if(rc)die("ca-info-reply",rc);
   uint64_t mode=ca_display_info_mode(width,height);unsigned char expected[8];ca_display_info_put64(expected,mode);
   if(memcmp((void *)(uintptr_t)ca_mode_resource.modes_address,expected,8))die("ca-mode-unchanged",1);
   fprintf(stderr,"linux-display ca-reply getdisplayinfo index=%u id=%u size=%zu fixed=%zu mode=%llx nominal-hz=%u rc=0 retained=1 frame-clock-qualified=0\n",index,arg,size,fixed,(unsigned long long)mode,CA_DISPLAY_INFO_NOMINAL_HZ);
  } else {
   mig_reply_error_t reply;memset(&reply,0,sizeof(reply));
   reply.Head.msgh_bits=MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits),0);
   reply.Head.msgh_size=sizeof(reply);
   reply.Head.msgh_remote_port=raw.h.msgh_remote_port;
   reply.Head.msgh_local_port=MACH_PORT_NULL;
   reply.Head.msgh_voucher_port=MACH_PORT_NULL;
   reply.Head.msgh_id=(mach_msg_id_t)(id+100);
   reply.NDR=NDR_record;
   reply.RetCode=retcode;
   rc=mach_msg(&reply.Head,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(reply),0,MACH_PORT_NULL,1000,MACH_PORT_NULL);
   if(rc)die("ca-reply",rc);
   fprintf(stderr,"linux-display ca-reply error id=%u reply-id=%u retcode=%d size=%u\n",id,id+100,(int)retcode,(unsigned)sizeof(reply));
  }
  fprintf(stderr,"linux-display ca-request index=%u id=%u size=%u bits=%x voucher=%u arg=%u ndr=%d trailer=%u trailer-type=%u retcode=%d\n",index,id,raw.h.msgh_size,raw.h.msgh_bits,raw.h.msgh_voucher_port,arg,ndr_ok,(unsigned)trailer_bytes,trailer->msgh_trailer_type,(int)retcode);
  raw.h.msgh_remote_port=MACH_PORT_NULL;mach_msg_destroy(&raw.h);
 }
}
#ifdef ARM_FRONTBOARD_PROVIDER
static int frontboard_open_job_url(void *unused, long pid, const char *url) {
 (void)unused;
 void *owner=atomic_load(&scene_foreground_owner);
 if(!owner)return EAGAIN;
 audit_token_t child;
 int error=scene_read_child_audit(NULL,pid,&child);
 return error ? error : cv_provider_bridge_open_job_url(owner,&child,url);
}
/* lab 3 v75 (L3-0387): the identifier of the scene the provider bridge will create for the app child that is now asking for its
 * initialization context: this provider and the current resource generation. Off with LINUX_DISPLAY_DEFAULT_SCENE_TOKEN=0. */
static int frontboard_default_scene_identifier(void *unused,char *buf,size_t size) {
 (void)unused;
 uint64_t generation=atomic_load_explicit(&frontboard_resource_generation,memory_order_acquire);
 if(!generation)return ESTALE;
 return cv_provider_bridge_scene_identifier((uint32_t)getpid(),generation,buf,size);
}
static int frontboard_read_resource(void *unused,struct cv_provider_resource *out) {
 (void)unused;
 if(!out || !frontboard_provider_enabled || !atomic_load_explicit(&frontboard_resource_live,memory_order_acquire) ||
    atomic_load_explicit(&frontboard_self_init_refused,memory_order_acquire))return ECANCELED;
 uint64_t generation=atomic_load_explicit(&frontboard_resource_generation,memory_order_acquire);
 mach_port_t workspace=atomic_load_explicit(&bootstrap_admitted_frontboard_observer,memory_order_acquire);
 if(!generation || !workspace || !framebuffer || framebuffer==MAP_FAILED || frontboard_framebuffer_fd<0 ||
    bootstrap_admitted_backboard!=display || bootstrap_admitted_carender!=ca)return ESTALE;
#ifdef ARM_GENUINE_CA
 /* Genuine server: the published right is the one the genuine receiver returned,
  * still held SEND+RECEIVE below, and the display is its registered virtual display. */
 if(genuine_ca_enabled){
  if(!genuine_ca_owner || ca!=genuine_ca.server_port || !genuine_ca.display_id ||
     genuine_ca.width!=width || genuine_ca.height!=height || genuine_ca.scale!=(double)scale)return ESTALE;
 } else
#endif
 if(ca_mode_resource.display_id!=CA_DISPLAY_ID || ca_mode_resource.provider_pid!=(uint32_t)getpid() ||
    ca_mode_resource.width!=width || ca_mode_resource.height!=height || ca_mode_resource.scale!=scale ||
    !ca_mode_resource.modes_address || ca_mode_resource.modes_allocation_bytes<4096)return ESTALE;
 struct stat st;
 if(fstat(frontboard_framebuffer_fd,&st))return errno;
 if(!S_ISREG(st.st_mode) || (st.st_size!=(off_t)((size_t)width*height*4) && !fl_picture_of_screen(st.st_size)))return ESTALE;
 /* All four rights are the existing owned receive/send pairs. */
 mach_port_t rights[]={registry,display,ca,workspace};
 for(unsigned i=0;i<4;i++){
  mach_port_type_t type=0;kern_return_t kr=mach_port_type(mach_task_self(),rights[i],&type);
  if(kr || !(type&MACH_PORT_TYPE_SEND) || (i<3 && !(type&MACH_PORT_TYPE_RECEIVE)))return ESTALE;
 }
#ifdef ARM_GENUINE_CA
 if(genuine_ca_enabled){
  /* No synthetic mode page or UUID exists in this mode; genuine_ca names the server and display. */
  *out=(struct cv_provider_resource){.framebuffer_fd=frontboard_framebuffer_fd,
   .framebuffer_address=framebuffer,.framebuffer_bytes=(size_t)width*height*4,.row_bytes=(size_t)width*4,
   .width=width,.height=height,.scale=scale,.display_id=genuine_ca.display_id,
   .provider_pid=(uint32_t)getpid(),.generation=generation,.registry=registry,.bks=display,.ca=ca,.workspace=workspace,
   .genuine_ca_server=1};
  memcpy(out->genuine_display_name,genuine_ca.name,sizeof(out->genuine_display_name));
 } else {
#endif
 uint64_t actual_mode=0;memcpy(&actual_mode,(const void *)(uintptr_t)ca_mode_resource.modes_address,sizeof(actual_mode));
 if(actual_mode!=ca_display_info_mode(width,height))return ESTALE;
 *out=(struct cv_provider_resource){.framebuffer_fd=frontboard_framebuffer_fd,
  .framebuffer_address=framebuffer,.framebuffer_bytes=(size_t)width*height*4,.row_bytes=(size_t)width*4,
  .width=width,.height=height,.scale=scale,.display_id=ca_mode_resource.display_id,
  .provider_pid=(uint32_t)getpid(),.generation=generation,.registry=registry,.bks=display,.ca=ca,.workspace=workspace,
  .mode_address=(uintptr_t)ca_mode_resource.modes_address,.mode_allocation_bytes=ca_mode_resource.modes_allocation_bytes};
 memcpy(out->display_uuid,ca_display_uuid,sizeof(out->display_uuid));
#ifdef ARM_GENUINE_CA
 }
#endif
 if(!atomic_load_explicit(&frontboard_resource_live,memory_order_acquire) ||
    generation!=atomic_load_explicit(&frontboard_resource_generation,memory_order_acquire) ||
    workspace!=atomic_load_explicit(&bootstrap_admitted_frontboard_observer,memory_order_acquire) ||
    atomic_load_explicit(&frontboard_self_init_refused,memory_order_acquire))return ECANCELED;
 return 0;
}
#ifdef ARM_GENUINE_CA_FIRST_FRAME
static int frontboard_same_resource(const struct cv_provider_resource *a,const struct cv_provider_resource *b) {
 /* Field comparisons: no padding bytes compared. */
 return a->framebuffer_fd==b->framebuffer_fd && a->framebuffer_address==b->framebuffer_address &&
  a->framebuffer_bytes==b->framebuffer_bytes && a->row_bytes==b->row_bytes && a->width==b->width &&
  a->height==b->height && a->scale==b->scale && a->display_id==b->display_id &&
  a->provider_pid==b->provider_pid && a->generation==b->generation && a->registry==b->registry &&
  a->bks==b->bks && a->ca==b->ca && a->workspace==b->workspace && a->mode_address==b->mode_address &&
  a->mode_allocation_bytes==b->mode_allocation_bytes &&
  !memcmp(a->display_uuid,b->display_uuid,sizeof(a->display_uuid)) &&
  a->genuine_ca_server==b->genuine_ca_server &&
  !strncmp(a->genuine_display_name,b->genuine_display_name,sizeof(a->genuine_display_name));
}
#include "render_watchdog_budget.h"
/* FIRST_FRAME_KERNEL_WATCHDOG_BEGIN
 * Linux process-owned monotonic timer, independent of Darwin RPC and queues.
 * SIGKILL cannot be blocked by the framework/RPC signal masks. Timer lifetime
 * is owned by this process, so no numeric PID reuse or helper process exists.
 * ARM64 Linux UAPI: timer_create=107, timer_settime=110, timer_delete=111;
 * CLOCK_MONOTONIC=1, SIGEV_SIGNAL=0, SIGKILL=9. Native ELF control authenticates
 * the UAPI layouts/constants against this lab's headers and exercises the
 * exact functions with blocked signals and the production 25-second arm.
 */
struct cv_ff_linux_sigevent { uint64_t value; int32_t signo,notify; uint64_t pad[6]; };
struct cv_ff_linux_itimerspec { int64_t interval_s,interval_ns,value_s,value_ns; };
_Static_assert(sizeof(struct cv_ff_linux_sigevent)==64,"Linux ARM64 sigevent size");
_Static_assert(__builtin_offsetof(struct cv_ff_linux_sigevent,signo)==8,"Linux ARM64 signo offset");
_Static_assert(__builtin_offsetof(struct cv_ff_linux_sigevent,notify)==12,"Linux ARM64 notify offset");
_Static_assert(sizeof(struct cv_ff_linux_itimerspec)==32,"Linux ARM64 itimerspec size");
static long frontboard_watchdog_linux_call(long number,long a,long b,long c,long d) {
 register long x8 __asm__("x8")=number,x0 __asm__("x0")=a,x1 __asm__("x1")=b,
  x2 __asm__("x2")=c,x3 __asm__("x3")=d;
 __asm__ volatile("svc #0":"+r"(x0):"r"(x8),"r"(x1),"r"(x2),"r"(x3):"memory","cc");
 return x0;
}
static void frontboard_disarm_render_watchdog(void *unused,int timer) {
 (void)unused;
 if(timer<0 || frontboard_watchdog_linux_call(111,timer,0,0,0)<0) {
  /* A failed cancel cannot leave a live timer around after frame credit. */
  static const char message[]="linux-display fatal first-frame-watchdog-disarm\n";
  frontboard_watchdog_linux_call(64,2,(long)message,sizeof(message)-1,0);
  frontboard_watchdog_linux_call(94,90,0,0,0);__builtin_unreachable();
 }
}
/* dj-field B14: host stall share (max of PSI cpu/io/memory "some avg10"), raw Linux syscalls only (no Darwin RPC: the
 * thing a hang would block), read at most once a second; 0 (base budget) when /proc/pressure cannot be read.
 * openat=56 read=63 close=57 write=64 clock_gettime=113, AT_FDCWD=-100, O_CLOEXEC=02000000. */
static unsigned frontboard_watchdog_stall_pct(void) {
 static long checked_s=-1; static unsigned cached;
 struct { int64_t s,ns; } now={0,0};
 if(frontboard_watchdog_linux_call(113,1,(long)&now,0,0)<0)return __atomic_load_n(&cached,__ATOMIC_RELAXED);
 long last=__atomic_load_n(&checked_s,__ATOMIC_RELAXED);
 if(last>=0 && now.s-last<1)return __atomic_load_n(&cached,__ATOMIC_RELAXED);
 __atomic_store_n(&checked_s,(long)now.s,__ATOMIC_RELAXED);
 static const char *const files[]={"/proc/pressure/cpu","/proc/pressure/io","/proc/pressure/memory",
  "/Volumes/SystemRoot/proc/pressure/cpu","/Volumes/SystemRoot/proc/pressure/io","/Volumes/SystemRoot/proc/pressure/memory"};
 unsigned worst=0; int read_any=0;
 for(unsigned i=0;i<sizeof(files)/sizeof(files[0]);i++){
  if(i==3 && read_any)break;   /* the vchroot spelling only when the Linux one is not visible */
  long fd=frontboard_watchdog_linux_call(56,-100,(long)files[i],02000000,0);
  if(fd<0)continue;
  char text[256];long n=frontboard_watchdog_linux_call(63,fd,(long)text,sizeof(text)-1,0);
  frontboard_watchdog_linux_call(57,fd,0,0,0);
  if(n<=0)continue;
  text[n]=0;unsigned pct;
  if(!rwb_some_avg10_pct(text,&pct)){read_any=1;if(pct>worst)worst=pct;}
 }
 __atomic_store_n(&cached,worst,__ATOMIC_RELAXED);
 return worst;
}
/* The budget actually armed, logged when it moves (at most once per 5 s while it moves; always when it returns to the base),
 * so a kill can be named with the budget and pressure it had: `linux-display render-watchdog budget=..` (frostline_runs). */
static void frontboard_watchdog_note(unsigned base,unsigned budget,unsigned stall) {
 static unsigned logged; static long logged_s=-10;
 struct { int64_t s,ns; } now={0,0};
 frontboard_watchdog_linux_call(113,1,(long)&now,0,0);
 unsigned prev=__atomic_load_n(&logged,__ATOMIC_RELAXED);
 if(budget==prev || (budget!=base && prev && now.s-__atomic_load_n(&logged_s,__ATOMIC_RELAXED)<5))return;
 if(!prev && budget==base)return;   /* the calm default is not news */
 __atomic_store_n(&logged,budget,__ATOMIC_RELAXED);__atomic_store_n(&logged_s,(long)now.s,__ATOMIC_RELAXED);
 char line[128];
 int n=snprintf(line,sizeof(line),"linux-display render-watchdog budget=%us base=%us stall=%u%%\n",budget,base,stall);
 if(n>0)frontboard_watchdog_linux_call(64,2,(long)line,n<(int)sizeof(line)?n:(int)sizeof(line)-1,0);
}
static int frontboard_arm_render_watchdog(void *unused,uint32_t seconds,int *out) {
 (void)unused;
 if(!out || !seconds || seconds>25)return EINVAL;
 *out=-1;
 unsigned stall=frontboard_watchdog_stall_pct();
 unsigned budget=rwb_budget_seconds(seconds,stall);
 frontboard_watchdog_note(seconds,budget,stall);
 struct cv_ff_linux_sigevent event={.signo=9,.notify=0};
 int timer=-1;
 long rc=frontboard_watchdog_linux_call(107,1,(long)&event,(long)&timer,0);
 if(rc<0)return (int)-rc;
 struct cv_ff_linux_itimerspec spec={.value_s=budget};
 rc=frontboard_watchdog_linux_call(110,timer,0,(long)&spec,0);
 if(rc<0) {frontboard_disarm_render_watchdog(NULL,timer);return (int)-rc;}
 *out=timer;return 0;
}
/* FIRST_FRAME_KERNEL_WATCHDOG_END */
/* lab 3 v175: the live lease generation for the bridge's pacing skip (provider_bridge.m): one atomic read, no mach calls. 0 while
 * the resource is not live or self-init was refused, so it never equals a held lease's (non-zero) generation then. */
__attribute__((visibility("default"))) uint64_t cv_frontboard_resource_generation(void);
uint64_t cv_frontboard_resource_generation(void){
 if(!atomic_load_explicit(&frontboard_resource_live,memory_order_acquire) ||
    atomic_load_explicit(&frontboard_self_init_refused,memory_order_acquire))return 0;
 return atomic_load_explicit(&frontboard_resource_generation,memory_order_acquire);
}
/* The REAL linearized framebuffer lease: the existing MAP_SHARED mapping of
 * /frames/display.rgba (width*4 rows, no padding). Under the retirement lock it
 * revalidates the live generation/rights (frontboard_read_resource), the full
 * eight-word child audit, exact equality with the caller's expected snapshot and
 * the fd's dev/ino/size captured at mmap, then calls copy exactly once and
 * returns its result. Nothing here calls into an Apple framework. */
static int frontboard_with_lease(void *unused,const struct cv_provider_resource *expected,const audit_token_t *child,
 int (*copy)(void *,const struct cv_provider_resource *),void *context) {
 (void)unused;
 if(!expected||!child||!copy||!genuine_ca_enabled)return EINVAL;
 pthread_mutex_lock(&frontboard_lease_lock);
 struct cv_provider_resource live;audit_token_t actual;struct stat st;
 int e=frontboard_read_resource(NULL,&live);
 if(!e)e=scene_experiment()?scene_read_child_audit(NULL,child->val[5],&actual):uis_read_owned_child_audit(NULL,&actual);
 if(!e&&memcmp(&actual,child,sizeof(actual)))e=EACCES;
 if(!e&&scene_experiment()&&!scene_may_present(NULL,child->val[5]))e=EACCES;
 if(!e&&(!live.genuine_ca_server||!frontboard_same_resource(&live,expected)||
    live.framebuffer_address!=framebuffer||live.framebuffer_fd!=frontboard_framebuffer_fd||
    live.row_bytes!=(size_t)width*4||live.framebuffer_bytes!=live.row_bytes*height))e=ESTALE;
 if(!e&&(fstat(frontboard_framebuffer_fd,&st)||st.st_dev!=frontboard_framebuffer_dev||
    st.st_ino!=frontboard_framebuffer_ino||(st.st_size!=(off_t)live.framebuffer_bytes&&!fl_picture_of_screen(st.st_size))))e=ESTALE;
 if(!e)e=copy(context,&live);
 pthread_mutex_unlock(&frontboard_lease_lock);
 return e;
}
/* C123: grant the display to an authenticated application job before binding its distinct host scene. */
static int scene_configure_secondary(void *primary,void *connection,const audit_token_t *token){
 if(!scene_experiment()||!token||!linux_display_job_is_view_service||linux_display_job_is_view_service(token->val[5]))return EACCES;
 audit_token_t actual;int e=scene_read_child_audit(NULL,token->val[5],&actual);
 if(e||memcmp(&actual,token,sizeof(actual)))return EACCES;
 /* census row 19: 64 live scenes (was 8; with the replaced foreground pruned the list rarely holds more than one), loud at the bound */
 enum{SCENE_LIVE_MAX=64};static void *owners[SCENE_LIVE_MAX];static unsigned count;static unsigned scene_cap_hits;static int scene_cap_hw;
 /* lab 2 t59 C162: the bound is 8 LIVE scenes. The foreground scene this call replaces is closed below, so its slot is
  * freed; before, the count only grew and a UI-test run's 9th app launch got ENOSPC (no scene, no UI: MEASURED t59).
  * LINUX_DISPLAY_UIS_PRUNE=0 = the old fixed count. */
 const char *prune=getenv("LINUX_DISPLAY_UIS_PRUNE");unsigned closing=0;
 void *previous=atomic_load(&scene_foreground_owner);
 if(!(prune&&!strcmp(prune,"0"))&&previous)for(unsigned i=0;i<count;i++)if(owners[i]==previous){closing=1;break;}
 if(count-closing>=SCENE_LIVE_MAX){fl_limit_hit("live-scenes",(long)(count-closing)+1,SCENE_LIVE_MAX,"refused",&scene_cap_hits);return ENOSPC;}
 /* review of #1137: this grant names the target INSTANCE (pid, launcher instance, full audit token) in a lease that is not committed
  * yet, and ends the previous target's authority at once. A target that is not a running job instance is refused. */
 { unsigned long long instance=linux_display_job_instance?linux_display_job_instance(token->val[5]):0;
   pthread_mutex_lock(&frontboard_lease_lock);int lb=fl_lease_begin(&scene_lease,token->val[5],instance,token->val);pthread_mutex_unlock(&frontboard_lease_lock);
   if(lb)return EACCES; }
 atomic_store(&scene_foreground_owner,NULL);
 pthread_mutex_lock(&frontboard_lease_lock);atomic_store(&scene_foreground_pid,token->val[5]);pthread_mutex_unlock(&frontboard_lease_lock);
 if(previous){cv_provider_bridge_close(previous);
  if(closing)for(unsigned i=0;i<count;i++)if(owners[i]==previous){owners[i]=owners[--count];break;}}
 for(unsigned i=0;i<100;i++){e=cv_gca_reset_for_next_child(genuine_ca_owner);if(e!=EBUSY)break;usleep(10000);}
 /* lab 2 C184: the UI test's app under test (job tag uitarget) launches in ITS bundle's Info.plist orientation (the C90 rule
  * applied to the target); every other app: the process's. FROSTLINE_UITARGET_ORIENTATION=0 = off. */
 char target[4200]={0};{const char *off=getenv("FROSTLINE_UITARGET_ORIENTATION");
  const char *p=(off&&!strcmp(off,"0"))||!linux_display_job_program?NULL:linux_display_job_program(token->val[5],"uitarget");
  if(p&&snprintf(target,sizeof(target),"/Volumes/SystemRoot%s",p)>=(int)sizeof(target))target[0]=0;}   /* the provider runs in the vchroot */
 void *made=NULL;if(!e)e=cv_provider_bridge_configure_secondary(primary,connection,token,target[0]?target:NULL,&made);
 /* review of #1137: the lease commits only now, after the scene was configured, and only while this very instance still runs. A
  * grant that failed (reset, configure, a target that died meanwhile) leaves no foreground pid and no lease behind. */
 pthread_mutex_lock(&frontboard_lease_lock);
 if(!e)e=fl_lease_commit(&scene_lease,linux_display_job_instance?linux_display_job_instance(token->val[5]):0);
 if(e){fl_lease_clear(&scene_lease);atomic_store(&scene_foreground_pid,0);}
 pthread_mutex_unlock(&frontboard_lease_lock);
 if(e&&made){cv_provider_bridge_close(made);made=NULL;}
 if(!e){owners[count++]=made;atomic_store(&scene_foreground_owner,made);fl_limit_level("live-scenes",(long)count,SCENE_LIVE_MAX,&scene_cap_hw);}
 fprintf(stderr,"linux-display secondary-scene pid=%u result=%d count=%u uitarget=%d\n",token->val[5],e,count,target[0]!=0);
 return e;
}
/* Authorize com.apple.frontboard.open on the view-service domain ONLY for the committed foreground lease: the authenticated top-level
 * UI application job (XCTest target) that was granted the scene, still the same running instance, with the audit token it was granted
 * under, never for view services (vs_*), extensions (vs_x_*), or unauthenticated children. Called when the connection is accepted AND
 * again at every open request (listener.m), so a target that lost the foreground, exited, was replaced, or whose pid was recycled
 * has no authority left (review of #1137). */
static int scene_authorize_secondary_open(void *primary,const audit_token_t *token){
 (void)primary;
 _Static_assert(sizeof(((audit_token_t *)0)->val[0])==sizeof(uint32_t)&&sizeof(((audit_token_t *)0)->val)==32,"audit token layout");
 long pid=token?(long)token->val[5]:0;
 audit_token_t actual;memset(&actual,0,sizeof(actual));
 int is_ui=pid>0&&linux_display_job_is_ui_application&&linux_display_job_is_ui_application(pid);
 int is_vs=pid>0&&(!linux_display_job_is_view_service||linux_display_job_is_view_service(pid));
 int audit_ok=pid>0&&scene_read_child_audit(NULL,pid,&actual)==0;
 unsigned long long instance=pid>0&&linux_display_job_instance?linux_display_job_instance(pid):0;
 pthread_mutex_lock(&frontboard_lease_lock);
 struct fl_open_lease lease=scene_lease;
 pthread_mutex_unlock(&frontboard_lease_lock);
 int e=fl_authorize_secondary_open(
  scene_experiment(),
  token?token->val:NULL,
  atomic_load_explicit(&uis_actual_child,memory_order_acquire),
  &lease,instance,is_ui,is_vs,audit_ok,audit_ok?actual.val:NULL);
 fprintf(stderr,"linux-display secondary-open-auth pid=%ld result=%d lease_pid=%ld committed=%d instance=%llu lease_instance=%llu ui=%d vs=%d audit_ok=%d\n",
  pid,e,lease.pid,lease.committed,instance,lease.instance,is_ui,is_vs,audit_ok);
 return e;
}
#endif
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
static void hid_release_delivery_owner(void) {
 pthread_mutex_lock(&hid_policy_owner_lock);
 void *owner=hid_delivery_owner;hid_delivery_owner=NULL;
 pthread_mutex_unlock(&hid_policy_owner_lock);
 cv_hid_delivery_release(owner);
 pthread_mutex_lock(&hid_binding_lock);
 void *endpoint=hid_scene_endpoint;hid_scene_endpoint=NULL;
 pthread_mutex_unlock(&hid_binding_lock);
 if(endpoint)CFRelease(endpoint);
}
/* Manager input: actual owned host binding for pending rule registration.
 * provider is the Manager's retained bridge owner. Lease checked before and
 * after; the bridge/host recheck their own identity and resources. */
static int hid_copy_host_binding(void *provider,const audit_token_t *child,uint64_t generation,void **out) {
 if(!out)return EINVAL;*out=NULL;
 if(!provider || !child || !generation)return EINVAL;
 uint64_t live=0;int e=hid_read_live_lease(NULL,child,&live);
 if(e)return e;if(live!=generation)return ESTALE;
 pthread_mutex_lock(&hid_binding_lock);
 e=cv_provider_bridge_copy_hid_binding(provider,child,generation,hid_scene_endpoint,out);
 pthread_mutex_unlock(&hid_binding_lock);
 if(e)return e;
 live=0;e=hid_read_live_lease(NULL,child,&live);
 if(e || live!=generation){if(*out)CFRelease(*out);*out=NULL;return e?:ESTALE;}
 return 0;
}
#ifdef ARM_HID_OBSERVER_REFUSAL
/* Borrowed callback inputs; success transfers a +1 immutable real-store NSSet
 * through out. Mutex prevents Manager release while the readonly API runs.
 * Observer calls this without its own lock; Manager performs no rule changes. */
static int hid_copy_policy_observations(void *unused,const audit_token_t *child,
                                       uint64_t generation,void **out) {
 (void)unused;if(!out)return EINVAL;*out=NULL;
 pthread_mutex_lock(&hid_policy_owner_lock);
 int e=hid_delivery_owner?cv_hid_delivery_copy_policy_observations(hid_delivery_owner,child,generation,out):ECANCELED;
 pthread_mutex_unlock(&hid_policy_owner_lock);
 return e;
}
#endif
static void hid_retire_admission(void *unused){(void)unused;bootstrap_admit_hid_delivery(0);}
static int hid_read_live_lease(void *unused,const audit_token_t *child,uint64_t *generation) {
 (void)unused;if(!child||!generation)return EINVAL;
 audit_token_t actual;struct cv_provider_resource resource;
 int e=uis_read_owned_child_audit(NULL,&actual);if(e)return e;
 if(memcmp(&actual,child,sizeof(actual)))return EACCES;
 e=frontboard_read_resource(NULL,&resource);if(e)return e;
 if(!resource.genuine_ca_server || !resource.generation)return ESTALE;
 e=uis_read_owned_child_audit(NULL,&actual);if(e)return e;
 if(memcmp(&actual,child,sizeof(actual)))return EACCES;
 *generation=resource.generation;return 0;
}
#endif
#ifdef ARM_IOHID_TRANSPORT
/* The same independent authorities as hid_read_live_lease: frozen full child
 * audit read twice around the live genuine-CA resource generation. Lock-free. */
/* lab 2 C106: the host's Home / go-to-background action (and its return): the app scene's settings to foreground NO, and
 * RunningBoard's state of the app without the visibility endowment, pushed to its observers, as SpringBoard + runningboardd
 * do on a device. */
/* canon4.28: looked up at run time, not a weak reference: ld64 still needs a weak symbol's definition at static link, so the
 * norbstub variant (no runningboard_stub.m) failed to link DisplayHost ("_cv_runningboard_set_foreground" undefined; MEASURED
 * pr-gate #217). Same behaviour when the stub is linked (it exports the symbol). */
typedef int (*cv_rb_set_foreground_fn)(long,int);
extern void cv_system_sheet_leave(void) __attribute__((weak));   /* system_sheet.h */
static _Atomic long host_home_pid;   /* the app that Home sent to the background and nobody brought back */
__attribute__((visibility("default"))) int linux_display_host_home(int foreground,const char *why) {
 long child=atomic_load(&scene_foreground_pid);if(!child)child=atomic_load_explicit(&uis_actual_child,memory_order_acquire);
 int se=ENOSYS,re=ENOSYS;
 cv_rb_set_foreground_fn cv_runningboard_set_foreground=(cv_rb_set_foreground_fn)dlsym(RTLD_DEFAULT,"cv_runningboard_set_foreground");
#ifdef ARM_FRONTBOARD_PROVIDER
 void *front=atomic_load(&scene_foreground_owner);
 if(!front)front=frontboard_provider_owner;
 se=front?cv_provider_bridge_set_foreground(front,foreground,why):EAGAIN;
#endif
 if(cv_runningboard_set_foreground&&child>0)re=cv_runningboard_set_foreground(child,foreground);
 if(!se)atomic_store(&host_home_pid,foreground?0:child);
 if(!foreground&&!se&&cv_system_sheet_leave)cv_system_sheet_leave();   /* after the app: it goes to the background, not back to active first */
 fprintf(stderr,"linux-display host-home foreground=%d why=%s child=%ld scene=%d runningboard=%d\n",foreground,why?why:"",child,se,re);
 return se;
}
/* An app that is opened while it is behind the home screen comes to the front, as SpringBoard brings it: XCUIApplication's activate()
 * after XCUIDevice's press(.home) opens it again and waits for that. Every other open of a running app changes nothing here. */
__attribute__((visibility("default"))) int linux_display_host_return(long pid,const char *why) {
 return pid>0&&atomic_load(&host_home_pid)==pid?linux_display_host_home(1,why):0;
}
/* lab 2 t120: the foreground scene's deactivation reasons (system_alert.m: SpringBoard's alert deactivates the app). */
__attribute__((visibility("default"))) int linux_display_scene_deactivation(unsigned long long mask,int on,const char *why) {
 int se=ENOSYS;
#ifdef ARM_FRONTBOARD_PROVIDER
 void *front=atomic_load(&scene_foreground_owner);
 if(!front)front=frontboard_provider_owner;
 se=front?cv_provider_bridge_set_deactivation(front,mask,on,why):EAGAIN;
#else
 (void)mask;(void)on;(void)why;
#endif
 return se;
}
/* system_alert.m: whether the app in front is still being started. Under a UI test it has its place (the pid) before it has its scene. */
__attribute__((visibility("default"))) int linux_display_scene_starting(void) {
#ifdef ARM_FRONTBOARD_PROVIDER
 void *front=atomic_load(&scene_foreground_owner);
 if(!front&&atomic_load(&scene_foreground_pid))return 1;
 if(!front)front=frontboard_provider_owner;
 return front?cv_provider_bridge_starting(front):0;
#else
 return 0;
#endif
}
/* system_sheet.h: what the app in front was granted (safe area, corners, light or dark, orientation) */
__attribute__((visibility("default"))) void *linux_display_scene_settings_copy(void) {
#ifdef ARM_FRONTBOARD_PROVIDER
 void *front=atomic_load(&scene_foreground_owner);
 if(!front)front=frontboard_provider_owner;
 return front?cv_provider_bridge_copy_scene_settings(front):NULL;
#else
 return NULL;
#endif
}
typedef struct __IOHIDEvent *CVHostEventRef;
extern uint32_t IOHIDEventGetType(CVHostEventRef);
extern long IOHIDEventGetIntegerValue(CVHostEventRef,uint32_t);
extern double IOHIDEventGetFloatValue(CVHostEventRef,uint32_t);
extern CFArrayRef IOHIDEventGetChildren(CVHostEventRef);
enum { HID_EV_KEYBOARD=3, HID_EV_DIGITIZER=11, HID_EV_UNICODE=30 };
/* lab 2 C106: one event an injector client (testmanagerd) dispatched. Consumer-page Menu (0x0C/0x40, XCUIDeviceButtonHome)
 * or AC Home (0x0C/0x223): Home on release. Digitizer and other key events are recorded (routing them is the next piece). */
static void iohid_injector_sink(void *unused,const void *event,uint64_t service,int pid) {
 (void)unused;CVHostEventRef e=(CVHostEventRef)(uintptr_t)event;uint32_t type=IOHIDEventGetType(e);
 static _Atomic unsigned rows;unsigned n=atomic_fetch_add(&rows,1)+1;
 const char *synth=getenv("LINUX_DISPLAY_UITEST_SYNTH_EVENTS");int deliver=synth&&!strcmp(synth,"1");
 if(type==HID_EV_KEYBOARD){
  long page=IOHIDEventGetIntegerValue(e,(HID_EV_KEYBOARD<<16)|0),usage=IOHIDEventGetIntegerValue(e,(HID_EV_KEYBOARD<<16)|1),
       down=IOHIDEventGetIntegerValue(e,(HID_EV_KEYBOARD<<16)|2);
  if(n<=256&&page==7)fprintf(stderr,"linux-display iohid-injector-event n=%u pid=%d type=keyboard page=0x7 values=redacted\n",n,pid);
  if(n<=256&&page!=7)fprintf(stderr,"linux-display iohid-injector-event n=%u pid=%d service=%llu type=keyboard page=0x%lx usage=0x%lx down=%ld\n",
   n,pid,(unsigned long long)service,page,usage,down);
  const char *off=getenv("LINUX_DISPLAY_HOST_HOME");   /* lab 2 t50: run.py sets it from FROSTLINE_HOST_HOME (either form) */
  if(page==0x0c&&(usage==0x40||usage==0x223)&&!down&&!(off&&!strcmp(off,"0")))linux_display_host_home(0,"iohid-home");
#ifdef ARM_IOHID_TRANSPORT_PUBLISH
  if(deliver&&page==7)cv_iohid_touch_injector_dispatch_decoded(event);
#endif
  return;
 }
 if(type==HID_EV_UNICODE){
#ifdef ARM_IOHID_TRANSPORT_PUBLISH
  if(deliver)cv_iohid_touch_injector_dispatch_decoded(event);
#endif
  if(n<=256)fprintf(stderr,"linux-display iohid-injector-event n=%u pid=%d type=text values=redacted\n",n,pid);
  return;
 }
 if(type==HID_EV_DIGITIZER){
#ifdef ARM_IOHID_TRANSPORT_PUBLISH
  if(deliver)cv_iohid_touch_injector_dispatch_decoded(event);
#endif
  CFArrayRef kids=IOHIDEventGetChildren(e);
  if(n<=256)fprintf(stderr,"linux-display iohid-injector-event n=%u pid=%d service=%llu type=digitizer x=%.4f y=%.4f range=%ld touch=%ld mask=0x%lx children=%ld\n",
   n,pid,(unsigned long long)service,IOHIDEventGetFloatValue(e,(HID_EV_DIGITIZER<<16)|0),IOHIDEventGetFloatValue(e,(HID_EV_DIGITIZER<<16)|1),
   IOHIDEventGetIntegerValue(e,(HID_EV_DIGITIZER<<16)|8),IOHIDEventGetIntegerValue(e,(HID_EV_DIGITIZER<<16)|9),
   IOHIDEventGetIntegerValue(e,(HID_EV_DIGITIZER<<16)|7),kids?(long)CFArrayGetCount(kids):0L);
  return;
 }
 if(n<=256)fprintf(stderr,"linux-display iohid-injector-event n=%u pid=%d service=%llu type=%u\n",n,pid,(unsigned long long)service,type);
}
static int iohid_read_live_lease(void *unused,audit_token_t *audit,uint64_t *generation) {
 (void)unused;if(!audit||!generation)return EINVAL;
 audit_token_t again;struct cv_provider_resource resource;
 int e=uis_read_owned_child_audit(NULL,audit);if(e)return e;
 e=frontboard_read_resource(NULL,&resource);if(e)return e;
 if(!resource.genuine_ca_server || !resource.generation)return ESTALE;
 e=uis_read_owned_child_audit(NULL,&again);if(e)return e;
 if(memcmp(&again,audit,sizeof(again)))return EACCES;
 *generation=resource.generation;return 0;
}
static int iohid_with_live_lease(void *unused,const audit_token_t *expected,uint64_t generation,
 int (*commit)(void *),void *context) {
 (void)unused;
 if(!expected||!generation||!commit)return EINVAL;
 pthread_mutex_lock(&iohid_owner_lease_lock);
 audit_token_t actual;uint64_t current=0;
 int e=iohid_read_live_lease(NULL,&actual,&current);
 if(!e&&(current!=generation||memcmp(&actual,expected,sizeof(actual))))e=ESTALE;
 if(!e)e=commit(context);
 pthread_mutex_unlock(&iohid_owner_lease_lock);
 return e;
}
static void iohid_retire_admission(void *unused){(void)unused;bootstrap_admit_iohid_event_system(0);}
/* Bounded share of the UIS evidence files; later transport rows go to stderr only. */
static void iohid_record_json(void *unused,const char *bytes,size_t length) {
 /* Plan start/done rows are control records the driver waits on; they always go to the
  * UIS evidence. Only per-key/per-publish rows share the 48-row cap (lab 3 flow41: a dropped
  * plan-done row read as PLAN.TIMEOUT for a plan that had published every step). */
 if(length<4096&&memmem(bytes,length,"\"event\":\"frostline-plan-",sizeof("\"event\":\"frostline-plan-")-1)){uis_record_json(unused,bytes,length);return;}
 if(atomic_fetch_add_explicit(&iohid_record_count,1,memory_order_relaxed)<48)uis_record_json(unused,bytes,length);
 else fprintf(stderr,"linux-display iohid-evidence-row-not-retained %.*s\n",(int)(length>512?512:length),bytes);
}
/* lab 2 C69: one owned IOHID transport per running view-service job, and routing of each input plan to the process that owns
 * the scene under its touch-down (CA's own hit test, cv_gca_hit_test). Keys go to the keyboard focus: the last touched
 * process, as SpringBoard moves keyboard focus to the scene a touch lands in. While no view-service transport is live the
 * router answers at once and every plan takes the app's path, unchanged. Only with LINUX_DISPLAY_VIEW_SERVICES (viewsvc). */
/* census row 18: 32 live view-service transports (was 4: one app with one window); dead slots are reused; loud when none is free */
#define VS_HID_MAX 32
static unsigned vs_hid_cap_hits;static int vs_hid_cap_hw;
struct vs_hid { long pid; audit_token_t audit; struct cv_iohid_transport *t; };
static struct vs_hid vs_hid[VS_HID_MAX];
static pthread_mutex_t vs_hid_lock=PTHREAD_MUTEX_INITIALIZER;
static _Atomic int vs_hid_live;
static _Atomic long vs_hid_focus_pid;   /* keyboard focus: pid of the last touched view-service scene, 0 = the app */
static _Atomic uint32_t vs_hid_focus_context;
extern int linux_display_job_is_keyboard(long pid) __attribute__((weak));   /* launcher.c: a keyboard extension job */
static int vs_hid_alive(const struct vs_hid *v){ return v->pid>0&&linux_display_job_is_ui_application&&linux_display_job_is_ui_application(v->pid); }
static int vs_hid_read_lease(void *context,audit_token_t *audit,uint64_t *generation) {
 struct vs_hid *v=context;if(!v||!audit||!generation)return EINVAL;
 if(!vs_hid_alive(v))return ESRCH;
 struct cv_provider_resource resource;int e=frontboard_read_resource(NULL,&resource);if(e)return e;
 if(!resource.genuine_ca_server||!resource.generation)return ESTALE;
 *audit=v->audit;*generation=resource.generation;return 0;
}
static int vs_hid_with_lease(void *context,const audit_token_t *expected,uint64_t generation,int (*commit)(void *),void *commit_context) {
 if(!expected||!generation||!commit)return EINVAL;
 pthread_mutex_lock(&iohid_owner_lease_lock);
 audit_token_t actual;uint64_t current=0;
 int e=vs_hid_read_lease(context,&actual,&current);
 if(!e&&(current!=generation||memcmp(&actual,expected,sizeof(actual))))e=ESTALE;
 if(!e)e=commit(commit_context);
 pthread_mutex_unlock(&iohid_owner_lease_lock);
 return e;
}
static void vs_hid_retire_admission(void *context){(void)context;}   /* answered per lookup; no exact-name admission */
static mach_port_t vs_hid_port_for(const audit_token_t *audit) {
 long pid=(long)audit->val[5];
 if(!getenv("LINUX_DISPLAY_VIEW_SERVICES")||!linux_display_job_is_ui_application||!linux_display_job_is_ui_application(pid))return MACH_PORT_NULL;
 mach_port_t port=MACH_PORT_NULL;
 pthread_mutex_lock(&vs_hid_lock);
 struct vs_hid *slot=NULL;
 for(int k=0;k<VS_HID_MAX&&!port;k++){ struct vs_hid *v=&vs_hid[k];
  if(v->t&&v->pid==pid&&!memcmp(&v->audit,audit,sizeof(*audit)))port=cv_iohid_transport_service_port(v->t);
  else if(!slot&&(!v->t||!vs_hid_alive(v)))slot=v; }
 if(!port&&!slot)fl_limit_hit("view-service-hid-slots",VS_HID_MAX+1,VS_HID_MAX,"dropped",&vs_hid_cap_hits);
 if(!port&&slot){
  {int used=1;for(int k=0;k<VS_HID_MAX;k++)used+=&vs_hid[k]!=slot&&vs_hid[k].t&&vs_hid_alive(&vs_hid[k]);
   fl_limit_level("view-service-hid-slots",used,VS_HID_MAX,&vs_hid_cap_hw);}
  if(slot->t)cv_iohid_transport_retire(slot->t,"view-service-replaced");   /* its ring stays mapped (transport contract) */
  slot->t=NULL;slot->pid=pid;slot->audit=*audit;
  struct cv_iohid_transport_inputs in={.read_live_lease=vs_hid_read_lease,.with_live_lease=vs_hid_with_lease,
   .retire_admission=vs_hid_retire_admission,.record_json=iohid_record_json,.context=slot};
  struct cv_iohid_transport *t=NULL;int rc=cv_iohid_transport_create(&in,&t);
#ifdef ARM_IOHID_TRANSPORT_PUBLISH
  struct cv_iohid_scratch *scratch=NULL;struct cv_iohid_scratch_setup setup;
  if(!rc)rc=cv_iohid_scratch_create(0x20000,&scratch,&setup);
  struct cv_iohid_event_serializer serializer={.serialize=cv_iohid_scratch_serialize_entry,.context=scratch,
   .provenance=cv_iohid_scratch_provenance};
  if(!rc)rc=cv_iohid_transport_set_serializer(t,&serializer);
#endif
  if(!rc){ slot->t=t;port=cv_iohid_transport_service_port(t);atomic_store(&vs_hid_live,1); }
  else { if(t)cv_iohid_transport_retire(t,"view-service-setup-failed");slot->pid=0; }
  fprintf(stderr,"linux-display iohid-view-service-transport pid=%ld rc=%d port=%u\n",pid,rc,port);
 }
 pthread_mutex_unlock(&vs_hid_lock);
 return port;
}
/* system_sheet.h: a sheet of the system takes the keys while it is up, and gives them back (pid 0: the app) */
__attribute__((visibility("default"))) void linux_display_keyboard_focus(long pid,uint32_t context) {
 atomic_store(&vs_hid_focus_context,context);atomic_store(&vs_hid_focus_pid,pid);
}
extern int cv_system_sheet_target(long *,uint32_t *) __attribute__((weak));
#ifdef ARM_IOHID_TRANSPORT_PUBLISH
static int vs_hid_route(double x,double y,int key_only,uint32_t app_context,struct cv_iohid_route *out) {
 if(!atomic_load(&vs_hid_live))return ENOENT;   /* the single-app path: no hit test */
 long pid=0;uint32_t context=0;const char *why;
 if(key_only){ pid=atomic_load(&vs_hid_focus_pid);context=atomic_load(&vs_hid_focus_context);why="keyboard-focus";
  if(!pid)return ENOENT;
 } else {
  static int (*hit)(double,double,uint32_t *,int *);static int looked;
  if(!looked){looked=1;*(void **)&hit=dlsym(RTLD_DEFAULT,"cv_gca_hit_test");}
  int hpid=0;int e=hit?hit(x,y,&context,&hpid):ENOSYS;
  fprintf(stderr,"linux-display iohid-hit x=%.1f y=%.1f rc=%d context=%u pid=%d app_context=%u\n",x,y,e,context,hpid,app_context);
  pid=hpid;why="hit-test";
  /* a sheet of the system is modal: a touch beside its windows' content goes to it too, never to the app below */
  { long sheet=0;uint32_t top=0;
    if(cv_system_sheet_target&&cv_system_sheet_target(&sheet,&top)&&(e||pid!=sheet)){ pid=sheet;context=top;e=0;why="system-sheet"; } }
  int vs=0;
  if(!e&&pid>0){ pthread_mutex_lock(&vs_hid_lock);for(int k=0;k<VS_HID_MAX;k++)vs|=vs_hid[k].t&&vs_hid[k].pid==pid;pthread_mutex_unlock(&vs_hid_lock); }
  /* A custom keyboard's keys and globe are touches in its own process, but the field they type into keeps key focus, as on iOS
   * (hardware keys never reach a keyboard extension). MEASURED 4.38.36: focus moved to the extension by its globe key sent every
   * later `type` key there (0/15 landed) until the field was tapped again. */
  int keyboard=vs&&linux_display_job_is_keyboard&&linux_display_job_is_keyboard(pid);
  if(!keyboard){ atomic_store(&vs_hid_focus_pid,vs?pid:0);atomic_store(&vs_hid_focus_context,vs?context:0); }
  if(!vs)return ENOENT;   /* the app's (or no one's) scene: the app path */
 }
 pthread_mutex_lock(&vs_hid_lock);
 struct vs_hid *v=NULL;for(int k=0;k<VS_HID_MAX&&!v;k++)if(vs_hid[k].t&&vs_hid[k].pid==pid&&vs_hid_alive(&vs_hid[k]))v=&vs_hid[k];
 pthread_mutex_unlock(&vs_hid_lock);
 if(!v||!context){ if(key_only)atomic_store(&vs_hid_focus_pid,0);return ENOENT; }
 /* display points stay as they are: MEASURED t25 (evtrace) a hosted scene's windows are screen-sized (0,0,402,874) and UIKit
  * resolved (201,383) to the WKContentView under it; the close button at (38,110) dismissed the sheet.
  * lab 2 t116: a remote view controller's _UIHostedWindow (a custom keyboard extension) starts at its remote view's origin
  * instead; the touch is moved into the hosted context as the window server would (genuine_ca_output.m cv_gca_hit_offset,
  * 0 for screen-sized scenes). A key-only (focus) route has no point. */
 double dx=0,dy=0;
 if(!key_only){
  static int (*offset)(double,double,uint32_t,double *,double *);static int looked;
  if(!looked){looked=1;*(void **)&offset=dlsym(RTLD_DEFAULT,"cv_gca_hit_offset");}
  if(!offset||offset(x,y,context,&dx,&dy)){dx=0;dy=0;}
 }
 *out=(struct cv_iohid_route){.transport=v->t,.read_live_lease=vs_hid_read_lease,.lease_context=v,.context_id=context,
  .dx=dx,.dy=dy,.pid=pid,.why=why};
 return 0;
}
#endif
#endif
static int registry_adopted;
/* lab 2 C80: the bootstrap registry's receive right gets launchd's large queue limit (MACH_PORT_QLIMIT_LARGE), as the
 * diagnosticd stub's ports already do. With the default limit (5) every client's lookup blocks in its send while the registry
 * thread is busy, and a busy process sends many: SafariViewService looks up com.apple.accessibility.AXBackBoardServer for
 * every keyboard key image (n=1000 in one sheet). MEASURED lab 2 t31 (2 or 4 devices, so a few CPUs per device): the
 * service's main thread stayed in bootstrap_look_up's mach_msg for good (AXBackBoardServer, hid.services) with its keys
 * queued behind it, the hosted sheet took no text (TRIAGE #34), and a later frame waited past DisplayHost's 25 s
 * watchdog. INFERRED: the lookup's send blocked on the full registry queue and its wakeup was lost when the queue drained
 * (darlingserver also logged MACH_SEND_TIMED_OUT from the service). With this limit no service thread stayed in a lookup
 * in the 2- and 4-device runs (MEASURED). */
static void registry_raise_qlimit(mach_port_t port,const char *how) {
 mach_port_limits_t lim={.mpl_qlimit=MACH_PORT_QLIMIT_LARGE};
 kern_return_t kr=mach_port_set_attributes(mach_task_self(),port,MACH_PORT_LIMITS_INFO,(mach_port_info_t)&lim,MACH_PORT_LIMITS_INFO_COUNT);
 fprintf(stderr,"linux-display registry-qlimit port=%u how=%s qlimit=%u kr=%#x\n",port,how,(unsigned)MACH_PORT_QLIMIT_LARGE,kr);
}
/* A receive right already installed as this task's bootstrap special port
 * before its libSystem initializers ran (see launcher.c). Adopting it keeps
 * libxpc's init-time bootstrap pipe pointed at the registry served here. */
int linux_display_adopt_registry(mach_port_t port) {
 mach_port_t special=MACH_PORT_NULL;mach_port_type_t type=0;
 if(framebuffer||registry_adopted||!MACH_PORT_VALID(port))return EINVAL;
 kern_return_t special_kr=task_get_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,&special);
 kern_return_t type_kr=mach_port_type(mach_task_self(),port,&type);
 fprintf(stderr,"linux-display registry adoption port=%u special-kr=%d special=%u type-kr=%d type=%x\n",port,special_kr,special,type_kr,type);
 if(special_kr||special!=port)return EPROTO;
 if(type_kr||!(type&MACH_PORT_TYPE_RECEIVE)||!(type&MACH_PORT_TYPE_SEND))return EPROTO;
 registry=port;registry_adopted=1;registry_raise_qlimit(port,"adopted");   /* lab 2 C80 */
 bootstrap_instance_name_ok=bootstrap_extension_name;   /* lab 2 C95 */
 fprintf(stderr,"linux-display registry adopted port=%u type=%x source=pre-initialization-bootstrap\n",port,type);
 return 0;
}
/* lab 2 C55: the device host's start: the adopted registry and its thread only (no framebuffer, CA, scene host or UIS). */
int linux_display_start_registry_only(void) {
 if(framebuffer||!registry_adopted)return EINVAL;
 device_host_mode=1;
 int rc=pthread_create(&registry_thread,NULL,registry_main,NULL);if(rc)return rc;
 rc=task_set_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,registry);if(rc)return rc;
 bootstrap_port=registry;
 fprintf(stderr,"linux-display device-host started registry=%u pid=%d\n",registry,(int)getpid());
 return 0;
}
int linux_display_start(const char *path) {
 if(framebuffer)return EALREADY;
 const char *observe=getenv("LINUX_DISPLAY_OBSERVE_FRONTBOARD");
 const char *listener=getenv("LINUX_DISPLAY_FRONTBOARD_LISTENER");
 const char *uis=getenv("LINUX_DISPLAY_UIS_INITIALIZATION");
 int observe_frontboard=observe!=NULL;
 int listen_frontboard=listener!=NULL;
 int initialize_uis=uis!=NULL;
 const char *host_scene=getenv("LINUX_DISPLAY_FRONTBOARD_HOST_SCENE");
 int enable_host_scene=host_scene!=NULL;
 if(enable_host_scene && (strcmp(host_scene,"1") || !initialize_uis ||
    getenv("LINUX_UI_OBSERVER_DRIVE_LAUNCH")))return EINVAL;
#if !defined(ARM_FRONTBOARD_PROVIDER) || !defined(ARM_UIS_INITIALIZATION)
 if(enable_host_scene)return ENOTSUP;
#else
 frontboard_provider_enabled=enable_host_scene;
#endif
 const char *hid=getenv("LINUX_DISPLAY_HID_DELIVERY_REFUSAL");
 if(hid && (strcmp(hid,"1") || !enable_host_scene))return EINVAL;
#ifndef ARM_HID_DELIVERY_REFUSAL
 if(hid)return ENOTSUP;
#else
 hid_delivery_enabled=hid!=NULL;
 if(hid_delivery_enabled && unsetenv("LINUX_DISPLAY_HID_DELIVERY_REFUSAL"))return errno;
#endif
 const char *keyboard=getenv("LINUX_DISPLAY_BKS_KEYBOARD_SERVICE");
 if(keyboard && (strcmp(keyboard,"1") || !hid))return EINVAL;
#ifndef ARM_BKS_KEYBOARD_SERVICE
 if(keyboard)return ENOTSUP;
#else
 keyboard_service_enabled=keyboard!=NULL;
 if(keyboard_service_enabled && unsetenv("LINUX_DISPLAY_BKS_KEYBOARD_SERVICE"))return errno;
#endif
 const char *genuine=getenv("LINUX_DISPLAY_GENUINE_CA");
 if(hid && !genuine)return EINVAL;
 if(genuine && (strcmp(genuine,"1") || !enable_host_scene))return EINVAL;
#ifndef ARM_GENUINE_CA
 if(genuine)return ENOTSUP;
#else
 genuine_ca_enabled=genuine!=NULL;
 if(genuine_ca_enabled&&unsetenv("LINUX_DISPLAY_GENUINE_CA"))return errno;
#endif
 /* lab 3 v126: apps told 2x/3x need the genuine CA server (its virtual display carries the Nx mode); the synthetic
  * CARenderServer reply (ca_display_info.h) is 1x only. A malformed LINUX_DISPLAY_SCREEN_SCALE refuses too. */
 if(screen_geometry_init())return EINVAL;   /* device-sizes step 1: before the framebuffer is sized from it */
 if(!fl_screen_app_scale() || (fl_screen_app_scale()>1 && !genuine)){
  fprintf(stderr,"linux-display screen-scale refused value=%s genuine=%d\n",getenv("LINUX_DISPLAY_SCREEN_SCALE"),genuine!=NULL);return EINVAL;}
 const char *iohid=getenv("LINUX_DISPLAY_IOHID_TRANSPORT");
 if(iohid && (strcmp(iohid,"1") || !enable_host_scene || !genuine))return EINVAL;
#ifndef ARM_IOHID_TRANSPORT
 if(iohid)return ENOTSUP;
#else
 iohid_transport_enabled=iohid!=NULL;
 if(iohid_transport_enabled&&unsetenv("LINUX_DISPLAY_IOHID_TRANSPORT"))return errno;
#endif
 if((observe_frontboard&&strcmp(observe,"1"))||(listen_frontboard&&strcmp(listener,"1"))||
    (initialize_uis&&strcmp(uis,"1"))||observe_frontboard+listen_frontboard+initialize_uis>1)return EINVAL;
#ifndef ARM_UIS_INITIALIZATION
 if(initialize_uis)return ENOTSUP;
#else
 uis_initialization=initialize_uis;
#endif
 /* This provider-only switch is not part of the app's launch environment. */
 if(observe_frontboard&&unsetenv("LINUX_DISPLAY_OBSERVE_FRONTBOARD"))return errno;
 if(listen_frontboard&&unsetenv("LINUX_DISPLAY_FRONTBOARD_LISTENER"))return errno;
 if(initialize_uis&&unsetenv("LINUX_DISPLAY_UIS_INITIALIZATION"))return errno;
 if(enable_host_scene&&unsetenv("LINUX_DISPLAY_FRONTBOARD_HOST_SCENE"))return errno;
 int fd=open(path,O_RDWR|O_CREAT|O_EXCL,0600);if(fd<0)return errno;
 size_t bytes=(size_t)width*height*4;
 if(ftruncate(fd,bytes)){int e=errno;close(fd);return e;}
 framebuffer=mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
#ifdef ARM_FRONTBOARD_PROVIDER
 if(enable_host_scene && framebuffer!=MAP_FAILED){
  if(fcntl(fd,F_SETFD,FD_CLOEXEC)){int e=errno;close(fd);return e;}
#ifdef ARM_GENUINE_CA_FIRST_FRAME
  struct stat identity;
  if(fstat(fd,&identity)){int e=errno;close(fd);return e;}
  frontboard_framebuffer_dev=identity.st_dev;frontboard_framebuffer_ino=identity.st_ino;
#endif
  frontboard_framebuffer_fd=fd;
 }else close(fd);
#else
 close(fd);
#endif
 if(framebuffer==MAP_FAILED){framebuffer=NULL;return errno;}
 int rc=configure_simulator_screen();if(rc)return rc;
 if(!registry_adopted) {
  rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&registry);if(rc)return rc;
  rc=mach_port_insert_right(mach_task_self(),registry,registry,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
  registry_raise_qlimit(registry,"allocated");   /* lab 2 C80 */
 }
 rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&display);if(rc)return rc;
 rc=mach_port_insert_right(mach_task_self(),display,display,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
 /* A real separately allocated receive/send right pair for the exact
  * com.apple.CARenderServer name, with its own bounded responder and its
  * verified out-of-line enumeration blob. */
#ifdef ARM_GENUINE_CA
 /* Genuine mode starts QuartzCore's server after the registry serves (below). */
 if(!genuine_ca_enabled){
#endif
 rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&ca);if(rc)return rc;
 rc=mach_port_insert_right(mach_task_self(),ca,ca,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
 rc=ca_prepare_display_blob();if(rc)return rc;
 rc=ca_prepare_display_mode();if(rc)return rc;
#ifdef ARM_GENUINE_CA
 }
#endif
 rc=pthread_create(&display_thread,NULL,display_main,NULL);if(rc)return rc;
#ifdef ARM_GENUINE_CA
 if(!genuine_ca_enabled)
#endif
 {rc=pthread_create(&ca_thread,NULL,ca_main,NULL);if(rc)return rc;}
 /* The bootstrap allowlist expands to the exact CARenderServer name only
  * here, after its real rights, responder and owned OOL buffer exist. */
 bootstrap_admit_backboard_display_services(display);
#ifdef ARM_GENUINE_CA
 if(!genuine_ca_enabled)
#endif
 bootstrap_admit_carender_server(ca);
 if(observe_frontboard) {
  rc=mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&frontboard_observer);if(rc)return rc;
  rc=mach_port_insert_right(mach_task_self(),frontboard_observer,frontboard_observer,MACH_MSG_TYPE_MAKE_SEND);if(rc)return rc;
  rc=pthread_create(&frontboard_observer_thread,NULL,frontboard_observer_main,NULL);if(rc)return rc;
  rc=pthread_detach(frontboard_observer_thread);if(rc)return rc;
  frontboard_admit_service(frontboard_observer);
  fprintf(stderr,"linux-display frontboard-observation started port=%u capture-only=1 semantic-replies=0\n",frontboard_observer);
 }
 if(listen_frontboard) {rc=frontboard_xpc_start();if(rc)return rc;}
 rc=pthread_create(&registry_thread,NULL,registry_main,NULL);if(rc)return rc;
 rc=task_set_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,registry);if(rc)return rc;
 bootstrap_port=registry;
 fprintf(stderr,"linux-display checked-files n=%d\n",fl_files_checked(getenv("LINUX_DISPLAY_CHECKED_FILES")));   /* before a framework is asked about */
 if(unsetenv("LINUX_DISPLAY_CHECKED_FILES"))return errno;
#ifdef ARM_GENUINE_CA
 if(genuine_ca_enabled){
  /* QuartzCore's own render server and a registered virtual display, after the
   * registry serves (its startup reads preferences through bootstrap: cfprefsd
   * against an unserved registry trapped in libxpc, app-h84-N-DNS-20261101T030327Z-cc024d)
   * and before any BoardServices/UIKit load or app exists. Its receiver alone serves
   * the right; no owned CA receive right, enumeration page, mode page or ca_main exists. */
  rc=cv_gca_provider_startup(getenv("LINUX_DISPLAY_FB_QUARTZCORE"),width,height,&genuine_ca_owner,&genuine_ca);
  fprintf(stderr,"linux-display genuine-ca-startup rc=%d port=%u display-id=%u name=%s %ux%u scale=%g bounds=%g,%g,%g,%g\n",
   rc,genuine_ca.server_port,genuine_ca.display_id,genuine_ca.name,genuine_ca.width,genuine_ca.height,
   genuine_ca.scale,genuine_ca.bounds[0],genuine_ca.bounds[1],genuine_ca.bounds[2],genuine_ca.bounds[3]);
  if(rc)return rc;
  ca=genuine_ca.server_port;
  bootstrap_admit_carender_server(ca);
 }
#endif
#ifdef ARM_UIS_INITIALIZATION
 if(initialize_uis) {
  const char *board=getenv("LINUX_DISPLAY_UIS_BOARD_SERVICES");
  const char *uikit=getenv("LINUX_DISPLAY_UIS_UIKIT_SERVICES");
  if(!board||!uikit)return EINVAL;
  struct arm_uis_listener_inputs inputs={
   .board_services_path=board,.uikit_services_path=uikit,
   /* lab 3 v126: the genuine display configuration apps get (402N x 874N px, scale N); the framebuffer itself stays 1x */
   .framebuffer_width=width*fl_screen_app_scale(),.framebuffer_height=height*fl_screen_app_scale(),.framebuffer_scale=scale*fl_screen_app_scale(),
   .fresh_provider_namespace=1,.read_owned_child_audit=uis_read_owned_child_audit,
   .copy_listener_port=uis_copy_listener_port,.record_json=uis_record_json,.owner=NULL};
#ifdef ARM_FRONTBOARD_PROVIDER
  if(enable_host_scene){
   const char *keys[CV_IMAGE_COUNT]={"LINUX_DISPLAY_FB_BASEBOARD","LINUX_DISPLAY_UIS_BOARD_SERVICES",
    "LINUX_DISPLAY_FB_FRONTBOARDSERVICES","LINUX_DISPLAY_FB_QUARTZCORE",
    "LINUX_DISPLAY_UIS_UIKIT_SERVICES","LINUX_DISPLAY_FB_UIKITCORE"};
   struct cv_provider_bridge_inputs bridge={.read_resource=frontboard_read_resource,
    .read_owned_child_audit=uis_read_owned_child_audit,.record_json=uis_record_json,.owner=NULL};
#ifdef ARM_GENUINE_CA_FIRST_FRAME
   /* Opt-in only with the genuine server; the owner object stays retained here
    * until process exit, so the bridge's borrowed reference cannot dangle. */
   if(genuine_ca_enabled){bridge.with_lease=frontboard_with_lease;bridge.genuine_ca_owner=genuine_ca_owner;
    bridge.arm_render_watchdog=frontboard_arm_render_watchdog;bridge.disarm_render_watchdog=frontboard_disarm_render_watchdog;}
#endif
   if(scene_experiment()){bridge.read_scene_child_audit=scene_read_child_audit;bridge.may_present_child=scene_may_present;}
   for(unsigned i=0;i<CV_IMAGE_COUNT;i++)bridge.image_paths[i]=getenv(keys[i]);
   rc=cv_provider_bridge_create(&bridge,&frontboard_provider_owner);if(rc)return rc;
   /* Bridge copied all paths; do not mutate getenv storage before listener start. */
   inputs.frontboard_configure=cv_provider_bridge_configure;
   inputs.frontboard_close=cv_provider_bridge_close;inputs.frontboard_owner=frontboard_provider_owner;
#ifdef ARM_GENUINE_CA_FIRST_FRAME
   if(scene_experiment()){
    inputs.frontboard_configure_secondary=scene_configure_secondary;
    inputs.frontboard_authorize_secondary_open=scene_authorize_secondary_open;
   }
#endif
   inputs.frontboard_open_url=cv_provider_bridge_open_url;   /* lab 2 C18 */
   if(scene_experiment())inputs.frontboard_open_job_url=frontboard_open_job_url;
   {const char *t=getenv("LINUX_DISPLAY_DEFAULT_SCENE_TOKEN");   /* lab 3 v75 (L3-0387) */
    if(!t || strcmp(t,"0"))inputs.default_scene_identifier=frontboard_default_scene_identifier;}
  }
#endif
#ifdef ARM_HID_DELIVERY_REFUSAL
  if(hid_delivery_enabled){
   struct cv_hid_delivery_inputs hid_inputs={
    .base_board_path=getenv("LINUX_DISPLAY_FB_BASEBOARD"),.board_services_path=board,
    .back_board_services_path=getenv("LINUX_DISPLAY_HID_BACKBOARDSERVICES"),
    .read_live_lease=hid_read_live_lease,.retire_admission=hid_retire_admission,
    .record_json=uis_record_json,.owner=NULL,.retained_provider_owner=frontboard_provider_owner,
    .copy_host_binding=hid_copy_host_binding};
   rc=cv_hid_delivery_create(&hid_inputs,&hid_delivery_owner);if(rc){linux_display_finish();return rc;}
   inputs.hid_configure=cv_hid_delivery_configure;inputs.hid_close=cv_hid_delivery_close;inputs.hid_owner=hid_delivery_owner;
#ifdef ARM_HID_OBSERVER_REFUSAL
   /* Same independently authenticated lease and actual Manager store; own
    * Observer connection and per-client subscription. No rules are applied. */
   hid_inputs.copy_policy_observations=hid_copy_policy_observations;
   rc=cv_hid_observer_create(&hid_inputs,&hid_observer_owner);if(rc){linux_display_finish();return rc;}
   inputs.hid_observer_configure=cv_hid_observer_configure;inputs.hid_observer_close=cv_hid_observer_close;
   inputs.hid_observer_owner=hid_observer_owner;
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
   if(keyboard_service_enabled){
    rc=cv_keyboard_service_create(&hid_inputs,&keyboard_service_owner);if(rc){linux_display_finish();return rc;}
    inputs.keyboard_configure=cv_keyboard_service_configure;inputs.keyboard_close=cv_keyboard_service_close;
    inputs.keyboard_owner=keyboard_service_owner;
   }
#endif
   if(unsetenv("LINUX_DISPLAY_HID_BACKBOARDSERVICES")){int e=errno;linux_display_finish();return e;}
  }
#endif
  mach_port_t port=MACH_PORT_NULL;
  rc=arm_uis_listener_start(&inputs,&uis_listener_owner,&port);
  int unset_failed=unsetenv("LINUX_DISPLAY_UIS_BOARD_SERVICES")||unsetenv("LINUX_DISPLAY_UIS_UIKIT_SERVICES");
  if(rc){linux_display_finish();return rc;}
#ifdef ARM_FRONTBOARD_PROVIDER
  if(enable_host_scene){
   const char *keys[]={"LINUX_DISPLAY_FB_BASEBOARD","LINUX_DISPLAY_FB_FRONTBOARDSERVICES",
    "LINUX_DISPLAY_FB_QUARTZCORE","LINUX_DISPLAY_FB_UIKITCORE"};
   for(unsigned i=0;i<sizeof(keys)/sizeof(keys[0]);i++)if(unsetenv(keys[i]))unset_failed=1;
  }
#endif
  if(unset_failed){int error=errno;linux_display_finish();return error;}
  uis_listener_port=port;   /* lab 4 L4-0141 */
  frontboard_admit_service(port);
#ifdef ARM_FRONTBOARD_PROVIDER
  if(enable_host_scene){
   IOHID_LEASE_STORE(frontboard_resource_generation,1,memory_order_relaxed);
   IOHID_LEASE_STORE(frontboard_resource_live,1,memory_order_release);
#ifdef ARM_IOHID_TRANSPORT
   if(iohid_transport_enabled){
    struct cv_iohid_transport_inputs iohid_inputs={.read_live_lease=iohid_read_live_lease,.with_live_lease=iohid_with_live_lease,
     .retire_admission=iohid_retire_admission,.record_json=iohid_record_json,.context=NULL};
    rc=cv_iohid_transport_create(&iohid_inputs,&iohid_transport);
#ifdef ARM_IOHID_TRANSPORT_PUBLISH
    /* Grounded serializer for a later builder join; nothing publishes here. */
    if(!rc){
     struct cv_iohid_scratch *scratch=NULL;struct cv_iohid_scratch_setup setup;
     rc=cv_iohid_scratch_create(0x20000,&scratch,&setup);
     struct cv_iohid_event_serializer serializer={.serialize=cv_iohid_scratch_serialize_entry,.context=scratch,
      .provenance=cv_iohid_scratch_provenance};
     if(!rc)rc=cv_iohid_transport_set_serializer(iohid_transport,&serializer);
     if(!rc)rc=cv_iohid_touch_injector_start(iohid_transport,iohid_read_live_lease,NULL,
      iohid_record_json,NULL);
     if(!rc&&getenv("LINUX_DISPLAY_VIEW_SERVICES"))cv_iohid_touch_injector_set_router(vs_hid_route);   /* lab 2 C69 */
    }
#endif
    if(rc){linux_display_finish();return rc;}
    bootstrap_admit_iohid_event_system(cv_iohid_transport_service_port(iohid_transport));
    { const char *inj=getenv("LINUX_DISPLAY_IOHID_INJECTOR");   /* lab 2 C106: UI test runs */
      if(inj&&!strcmp(inj,"1")){ int ie=cv_iohid_injector_start(iohid_injector_sink,NULL,NULL,NULL,&iohid_injector_port);
        fprintf(stderr,"linux-display iohid-injector start rc=%d port=%u\n",ie,iohid_injector_port); } }
   }
#endif
#ifdef ARM_KEYBOARD_ARBITER
   { /* com.apple.UIKit.KeyboardManagement.hosted, normally SpringBoard (keyboard_arbiter.m) */
    extern int cv_keyboard_arbiter_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *);
    mach_port_t arbiter=MACH_PORT_NULL;
    int arbiter_rc=cv_keyboard_arbiter_start(uis_copy_listener_port,&arbiter);
    if(arbiter_rc)fprintf(stderr,"linux-display kb-arbiter start-failed rc=%d\n",arbiter_rc);
    else bootstrap_admit_keyboard_arbiter(arbiter);
   }
#endif
#ifdef ARM_SYSTEM_ALERT
   { /* lab 2 C47: com.apple.SBUserNotification, normally SpringBoard (system_alert.m): CFUserNotification alerts above the app */
    extern int cv_system_alert_start(mach_port_t *);
    mach_port_t alerts=MACH_PORT_NULL;
    int alert_rc=cv_system_alert_start(&alerts);
    if(alert_rc||bootstrap_registry_add("com.apple.SBUserNotification",alerts))
     fprintf(stderr,"linux-display system-alert start-failed rc=%d\n",alert_rc);
    /* Settings > Apps: com.apple.springboard.backgroundappservices, normally SpringBoard (springboard_services_server.h): this
     * device's display identifiers for SBSCopyDisplayIdentifiers; every other id answers MIG_BAD_ID */
    extern int cv_springboard_services_start(mach_port_t *) __attribute__((weak_import));
    if(cv_springboard_services_start) {
     mach_port_t sbs=MACH_PORT_NULL; int sbs_rc=cv_springboard_services_start(&sbs);
     if(sbs_rc||bootstrap_registry_add("com.apple.springboard.backgroundappservices",sbs))
      fprintf(stderr,"linux-display springboard-services start-failed rc=%d\n",sbs_rc);
    }
    /* lab 2 C51: com.apple.usernotifications.usernotificationsettingsservice, normally SpringBoard (notification_settings.m):
     * per-app notification settings and authorization for usernotificationsd, through UserNotificationsServer's own classes */
    extern int cv_notification_settings_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *) __attribute__((weak_import));
    if(cv_notification_settings_start) {
     mach_port_t nset=MACH_PORT_NULL;
     int nset_rc=cv_notification_settings_start(uis_copy_listener_port,&nset);
     if(nset_rc||bootstrap_registry_add("com.apple.usernotifications.usernotificationsettingsservice",nset))
      fprintf(stderr,"linux-display notification-settings start-failed rc=%d\n",nset_rc);
     extern int cv_user_notification_service_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *) __attribute__((weak_import));
     mach_port_t nsvc=MACH_PORT_NULL;
     int nsvc_rc=nset_rc||!cv_user_notification_service_start?-1:cv_user_notification_service_start(uis_copy_listener_port,&nsvc);
     if(nsvc_rc||bootstrap_registry_add("com.apple.usernotifications.usernotificationservice",nsvc))
      fprintf(stderr,"linux-display user-notification-service start-failed rc=%d\n",nsvc_rc);
     /* lab 2 C83: com.apple.usernotifications.remotenotificationservice, normally SpringBoard (notification_settings.m): remote
      * notification registration (registerForRemoteNotifications) through UserNotificationsServer's own connection listener */
     extern int cv_remote_notification_service_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *) __attribute__((weak_import));
     mach_port_t rnot=MACH_PORT_NULL;
     int rnot_rc=nset_rc||!cv_remote_notification_service_start?-1:cv_remote_notification_service_start(uis_copy_listener_port,&rnot);
     if(rnot_rc||bootstrap_registry_add("com.apple.usernotifications.remotenotificationservice",rnot))
      fprintf(stderr,"linux-display remote-notification-service start-failed rc=%d\n",rnot_rc);
    }
   }
#endif
#ifdef ARM_SYSTEM_ALERT
   { /* lab 2 C75: com.apple.IOSurface.Remote, the simulator host's IOSurface server (iosurface_remote.c, linked with this block) */
    extern int cv_iosurface_remote_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *);
    mach_port_t isp=MACH_PORT_NULL; int isr_rc=cv_iosurface_remote_start(uis_copy_listener_port,&isp);
    if(isr_rc||bootstrap_registry_add("com.apple.IOSurface.Remote",isp))fprintf(stderr,"linux-display iosurface-remote start-failed rc=%d\n",isr_rc);
   }
#endif
#ifdef ARM_SYSTEM_ALERT
   { /* lab 2 C78: com.apple.audio.audiohald, the simulator host's audio HAL server (audio_server.c) */
    const char *ahs=getenv("LINUX_DISPLAY_AUDIO_SERVER");   /* "1" = linked (--audio-server); a path = lab dev build, dlopened */
    int (*cv_audio_server_start)(mach_port_t *)=NULL;
    if(ahs&&!strcmp(ahs,"1"))cv_audio_server_start=(int (*)(mach_port_t *))dlsym(RTLD_DEFAULT,"cv_audio_server_start");
    else if(ahs&&ahs[0]=='/') { void *h=dlopen(ahs,RTLD_NOW); if(h)cv_audio_server_start=(int (*)(mach_port_t *))dlsym(h,"cv_audio_server_start");
     else fprintf(stderr,"linux-display audiohald dlopen-failed %s\n",dlerror()); }
    if(cv_audio_server_start) {
     mach_port_t ahp=MACH_PORT_NULL; int ah_rc=cv_audio_server_start(&ahp);
     if(ah_rc||bootstrap_registry_add("com.apple.audio.audiohald",ahp))fprintf(stderr,"linux-display audiohald start-failed rc=%d\n",ah_rc);
    }
   }
#endif
#ifdef ARM_RUNNINGBOARD_STUB
   { /* lab 3 0184: com.apple.runningboard, normally runningboardd (runningboard_stub.m); env-gated, never inherited */
    const char *rbs=getenv("LINUX_DISPLAY_RUNNINGBOARD_STUB");
    if(rbs&&!strcmp(rbs,"1")) {
     extern int cv_runningboard_stub_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *);
     mach_port_t rb=MACH_PORT_NULL;
     int rb_rc=cv_runningboard_stub_start(uis_copy_listener_port,&rb);
     if(rb_rc)fprintf(stderr,"linux-display runningboard start-failed rc=%d\n",rb_rc);
     else bootstrap_admit_runningboard(rb);
     { /* which apps this one may take data from, asked of profiled (runningboard_stub.m FrostlineOpenInAnswers) */
      extern int cv_open_in_service_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *) __attribute__((weak_import));
      mach_port_t oi=MACH_PORT_NULL; int oi_rc=cv_open_in_service_start?cv_open_in_service_start(uis_copy_listener_port,&oi):-1;
      if(oi_rc||bootstrap_registry_add("com.apple.managedconfiguration.profiled.public",oi))fprintf(stderr,"linux-display open-in start-failed rc=%d\n",oi_rc);
     }
     /* lab 2 C61: LaunchServices' device identifier service (identifierForVendor), run.py --device-identifiers */
     if(getenv("LINUX_DISPLAY_DEVICE_ID_SEED")){
      extern int cv_device_identifier_service_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *) __attribute__((weak_import));
      mach_port_t did=MACH_PORT_NULL; int did_rc=cv_device_identifier_service_start?cv_device_identifier_service_start(uis_copy_listener_port,&did):-1;
      if(did_rc||bootstrap_registry_add("com.apple.lsd.advertisingidentifiers",did)||bootstrap_registry_add("com.apple.lsd.system.advertisingidentifiers",did))
       fprintf(stderr,"linux-display device-identifier start-failed rc=%d\n",did_rc);
      unsetenv("LINUX_DISPLAY_DEVICE_ID_SEED");
     }
     { /* a service whose absence crashes Safari now and then: there, and does nothing (runningboard_stub.m cv_quiet_service_start) */
      extern int cv_quiet_service_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *) __attribute__((weak_import));
      mach_port_t qs=MACH_PORT_NULL; int qs_rc=cv_quiet_service_start?cv_quiet_service_start(uis_copy_listener_port,&qs):-1;
      if(qs_rc||bootstrap_registry_add("com.apple.SafariBookmarksSyncAgent",qs))fprintf(stderr,"linux-display quiet-service start-failed rc=%d\n",qs_rc);
     }
    }
    unsetenv("LINUX_DISPLAY_RUNNINGBOARD_STUB");
   }
#endif
#ifdef ARM_TCCD_STUB
   { /* lab 3 0189: com.apple.tccd / com.apple.tccd.system, normally tccd (tccd_stub.c); env-gated, never inherited */
    const char *tcs=getenv("LINUX_DISPLAY_TCCD_STUB");
    if(tcs&&!strcmp(tcs,"1")) {
     extern int cv_tccd_stub_start(mach_port_t (*)(xpc_endpoint_t),mach_port_t *);
     mach_port_t tc=MACH_PORT_NULL;
     int tc_rc=cv_tccd_stub_start(uis_copy_listener_port,&tc);
     if(tc_rc)fprintf(stderr,"linux-display tccd start-failed rc=%d\n",tc_rc);
     else bootstrap_admit_tccd(tc);
    }
    unsetenv("LINUX_DISPLAY_TCCD_STUB");
   }
#endif
#ifdef ARM_MC_SEED
   { /* lab 3 0190: ManagedConfiguration effective user settings from the genuine defaults (mc_seed.c), normally profiled */
    const char *mcs=getenv("LINUX_DISPLAY_MC_SEED");
    if(mcs&&!strcmp(mcs,"1")) {
     extern int cv_mc_seed_effective_settings(void);
     int mc_rc=cv_mc_seed_effective_settings();
     if(mc_rc)fprintf(stderr,"linux-display mc-seed failed rc=%d\n",mc_rc);
    }
    unsetenv("LINUX_DISPLAY_MC_SEED");
   }
#endif
   /* UIS domain and CA/bootstrap are published BEFORE any explicit UIKitCore
    * load. No listener monitor held; reentrant self-calls still fail audit. */
#ifdef ARM_HID_DELIVERY_REFUSAL
   if(hid_delivery_enabled){
    mach_port_t hid_port=arm_uis_listener_hid_port(uis_listener_owner);
    if(!MACH_PORT_VALID(hid_port)){linux_display_finish();return EPROTO;}
    bootstrap_admit_hid_delivery(hid_port);
    rc=cv_hid_delivery_load(hid_delivery_owner);
#ifdef ARM_HID_OBSERVER_REFUSAL
    if(!rc)rc=cv_hid_observer_load(hid_observer_owner);
#endif
#ifdef ARM_BKS_KEYBOARD_SERVICE
    if(!rc && keyboard_service_enabled)rc=cv_keyboard_service_load(keyboard_service_owner);
#endif
    if(rc){linux_display_finish();return rc;}
    /* Absent endpoint leaves the canonical scene token unavailable; it is
     * reported per rule, never replaced by the UIS endpoint or payload text. */
    pthread_mutex_lock(&hid_binding_lock);
    if(!hid_scene_endpoint)hid_scene_endpoint=arm_uis_listener_copy_scene_endpoint(uis_listener_owner);
    pthread_mutex_unlock(&hid_binding_lock);
   }
#endif
   rc=arm_uis_listener_load_uikit_services(uis_listener_owner);
   if(!rc)rc=cv_provider_bridge_load(frontboard_provider_owner);
   if(rc){linux_display_finish();return rc;}
  }
#endif
  fprintf(stderr,"linux-display uis-initialization started real-port=%u scope=owned-child-configuration ui-qualified=0\n",port);
 }
#endif
 fprintf(stderr,"linux-display started registry=%u display=%u ca=%u ool=%u framebuffer=%s bytes=%zu %ux%u scale=%u\n",registry,display,ca,(unsigned)ca_ool_len,path,bytes,width,height,scale);
 return 0;
}
