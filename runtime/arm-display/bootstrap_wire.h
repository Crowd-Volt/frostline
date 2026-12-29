/* Bounded decoder for the measured bootstrap lookup interface (routine 207).
 * This is an explicit local service protocol, not the generic XPC decoder.
 * Port-bearing/complex requests and other routines are refused by the caller.
 * Exact admitted service names are kept below with the real allocated Mach
 * right each one resolves to; every other name is refused. The com.apple.
 * CARenderServer entry only exists after the provider registers its real
 * separately allocated receive/send right pair; until then that name is
 * refused exactly like any unknown service.
 */
#ifndef LINUX_DISPLAY_BOOTSTRAP_WIRE_H
#define LINUX_DISPLAY_BOOTSTRAP_WIRE_H
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdatomic.h>
#include <time.h>
#include <stdio.h>
#include <stdlib.h>
#include <limits.h>
#include <errno.h>
#include <pthread.h>
#include <signal.h>
struct bootstrap_lookup {
 uint64_t handle,flags,type,lookup_handle;
 int64_t targetpid;
 unsigned char instance[16];
 char name[129];
};
struct bootstrap_cursor {const unsigned char *p;size_t n,offset;};
/* The genuine libxpc client also sends this one port-bearing interface.
 * Recognizing its bounded receive layout permits an honest unsupported error
 * and normal destruction of the received SEND right. It never admits a
 * service, adopts that right, or claims the operation succeeded. */
static int bootstrap_complex_refusal(const void *bytes,size_t n) {
 if(!bytes||n<80)return 0;
 const unsigned char *b=bytes;
 uint32_t h[7];memcpy(h,b,sizeof(h));
 if(h[0]!=0x80001112U||h[1]!=80||!h[2]||!h[3]||h[4]||h[5]!=0x400002c8U||h[6]!=1)return 0;
 uint32_t port,padding;memcpy(&port,b+28,4);memcpy(&padding,b+32,4);
 if(!port||padding||b[36]||b[37]||b[38]!=17||b[39])return 0;
 static const unsigned char payload[40]={
  0x3f,0x63,0x70,0x78,5,0,0,0,0,0xf0,0,0,24,0,0,0,1,0,0,0,
  's','e','r','v','i','c','e','-','p','o','r','t',0,0,0,0,0,0xd0,0,0};
 return !memcmp(b+40,payload,sizeof(payload));
}
static int bootstrap_take(struct bootstrap_cursor *c,void *out,size_t n) {
 if(n>c->n-c->offset)return -1;
 memcpy(out,c->p+c->offset,n);c->offset+=n;return 0;
}
static int bootstrap_u32(struct bootstrap_cursor *c,uint32_t *out) {
 unsigned char b[4];if(bootstrap_take(c,b,4))return -1;
 *out=(uint32_t)b[0]|(uint32_t)b[1]<<8|(uint32_t)b[2]<<16|(uint32_t)b[3]<<24;return 0;
}
static int bootstrap_u64(struct bootstrap_cursor *c,uint64_t *out) {
 uint32_t lo,hi;if(bootstrap_u32(c,&lo)||bootstrap_u32(c,&hi))return -1;
 *out=(uint64_t)lo|(uint64_t)hi<<32;return 0;
}
static int bootstrap_padding(struct bootstrap_cursor *c) {
 while(c->offset&3){unsigned char b;if(bootstrap_take(c,&b,1)||b)return -1;}
 return 0;
}
static int bootstrap_key(struct bootstrap_cursor *c,char key[16]) {
 for(size_t i=0;i<16;i++) {
  if(bootstrap_take(c,key+i,1))return -1;
  if(!key[i])return bootstrap_padding(c);
 }
 return -1;
}
/* lab 2 C95: names whose 804 lookups may carry an instance UUID (an extension job's services: its host connects with
 * xpc_connection_set_instance / the launch's instance; one process serves the name, so the instance needs no fan-out). */
static int (*bootstrap_instance_name_ok)(const char *name);
static int bootstrap_decode_request(const void *bytes,size_t n,uint32_t routine,struct bootstrap_lookup *out) {
 struct bootstrap_cursor c={bytes,n,0};uint32_t magic,version,tag,length,count,seen=0;
 memset(out,0,sizeof(*out));
 /* lab 4 L4-0009: routine 206 is libxpc's legacy bootstrap_check_in, the same four keys as 805 (handle, flags, name, type 7): the genuine notifyd's
  * check-in (MEASURED lab 4 l4-c1: refused as an unsupported interface, notifyd exit(1), every libnotify client blocked). */
 if(routine!=206&&routine!=207&&routine!=804&&routine!=805)return -1;
 if(bootstrap_u32(&c,&magic)||magic!=0x7870633f||bootstrap_u32(&c,&version)||version!=5||
    bootstrap_u32(&c,&tag)||tag!=0xf000||bootstrap_u32(&c,&length)||length!=n-c.offset||
    bootstrap_u32(&c,&count)||(count!=(routine==207?6U:(routine==805||routine==206?4U:5U))&&!(routine==804&&count==6U)))return -1;
 for(uint32_t i=0;i<count;i++) {
  char key[16];uint32_t bit=0,expected=0;uint64_t value;
  if(bootstrap_key(&c,key)||bootstrap_u32(&c,&tag))return -1;
  if(!strcmp(key,"handle")){bit=1;expected=0x4000;}
  else if(!strcmp(key,"instance")){bit=2;expected=0xa000;}
  else if(!strcmp(key,"flags")){bit=4;expected=0x4000;}
  else if(!strcmp(key,"name")){bit=8;expected=0x9000;}
  else if(!strcmp(key,"type")){bit=16;expected=0x4000;}
  else if(!strcmp(key,"targetpid")){bit=32;expected=0x3000;}
  else if(!strcmp(key,"lookup-handle")){bit=64;expected=0x4000;}
  else return -1;
  if((seen&bit)||tag!=expected)return -1;
  seen|=bit;
  if(bit==2){if(bootstrap_take(&c,out->instance,16))return -1;}
  else if(bit==8) {
   uint32_t size;
   if(bootstrap_u32(&c,&size)||!size||size>sizeof(out->name)||
      bootstrap_take(&c,out->name,size)||out->name[size-1]||
      memchr(out->name,0,size-1)||bootstrap_padding(&c))return -1;
  } else {
   if(bootstrap_u64(&c,&value))return -1;
   if(bit==1)out->handle=value;
   else if(bit==4)out->flags=value;
   else if(bit==16)out->type=value;
   else if(bit==32)memcpy(&out->targetpid,&value,sizeof(value));
   else out->lookup_handle=value;
  }
 }
 /* lab 4 L4-0002: WebKit's helper connections carry xpc_connection_set_oneshot_instance's UUID (an 804 lookup with
  * "instance", 6 keys). Accepted only for the private org.frostline.webkit.* names (one helper per name, so the
  * instance needs no fan-out); every other name keeps the exact 5-key shape. */
 if(routine==804&&seen==95U&&c.offset==n)return !strncmp(out->name,"org.frostline.webkit.",21)||
                                               (bootstrap_instance_name_ok&&bootstrap_instance_name_ok(out->name))?0:-1;
 return seen==(routine==207?63U:(routine==805||routine==206?29U:93U))&&c.offset==n?0:-1;
}
static inline int bootstrap_decode_lookup(const void *bytes,size_t n,struct bootstrap_lookup *out) {
 return bootstrap_decode_request(bytes,n,207,out);
}
static int bootstrap_lookup_supported(const struct bootstrap_lookup *r) {
 if(r->handle||r->flags||r->type!=7||r->targetpid||r->lookup_handle)return 0;
 for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 0;
 return 1;
}
/* Admitted exact names, each bound to its own real Mach right (0 = not set
 * up yet). The caller registers a right only after it is actually allocated
 * and its responder exists; lookups never fabricate a port. */
static uint32_t bootstrap_admitted_backboard = 0, bootstrap_admitted_carender = 0;
/* The mutually exclusive raw observer, transport listener or owned-child UIS
 * initialization service binds its own actual right at this exact name.
 * Admission retires before that selected owner stops. */
static _Atomic uint32_t bootstrap_admitted_frontboard_observer = 0;
/* Separate exact-name admission. No aliases to UIS/workspace/CA rights. */
static _Atomic uint32_t bootstrap_admitted_hid_delivery = 0;
static inline void bootstrap_admit_hid_delivery(uint32_t port) {
 atomic_store_explicit(&bootstrap_admitted_hid_delivery,port,memory_order_release);
}
/* Separate exact-name admission for the owned IOHID event-system transport
 * (arm-iohid-transport). Distinct from the BS HID policy domain above. */
static _Atomic uint32_t bootstrap_admitted_iohid_event_system = 0;
static inline void bootstrap_admit_iohid_event_system(uint32_t port) {
 atomic_store_explicit(&bootstrap_admitted_iohid_event_system,port,memory_order_release);
}
/* lab 3 0184: owned RunningBoard stub (runningboard_stub.m): send right to its anonymous XPC listener port. */
static _Atomic uint32_t bootstrap_admitted_runningboard = 0;
static inline void bootstrap_admit_runningboard(uint32_t port) {
 atomic_store_explicit(&bootstrap_admitted_runningboard,port,memory_order_release);
}
/* lab 3 0189: owned TCC stub (tccd_stub.c): send right to its anonymous XPC listener port (com.apple.tccd + .system). */
static _Atomic uint32_t bootstrap_admitted_tccd = 0;
static inline void bootstrap_admit_tccd(uint32_t port) {
 atomic_store_explicit(&bootstrap_admitted_tccd,port,memory_order_release);
}
/* Owned keyboard arbiter (keyboard_arbiter.m): send right to its NSXPC anonymous listener port. */
static _Atomic uint32_t bootstrap_admitted_keyboard_arbiter = 0;
static inline void bootstrap_admit_keyboard_arbiter(uint32_t port) {
 atomic_store_explicit(&bootstrap_admitted_keyboard_arbiter,port,memory_order_release);
}
static inline void bootstrap_admit_frontboard_observer(uint32_t port) {
 atomic_store_explicit(&bootstrap_admitted_frontboard_observer,port,memory_order_release);
}
static inline void bootstrap_admit_backboard_display_services(uint32_t port) {
 bootstrap_admitted_backboard = port;
}
static inline void bootstrap_admit_carender_server(uint32_t port) {
 bootstrap_admitted_carender = port;
}

/* ---- Dynamically registered services (Darwin bootstrap register/check-in) ----
 * A peer that owns a right for a name publishes it here; lookups consult this
 * table before the fixed table so the six pre-existing services are unchanged. */
#define BOOTSTRAP_REGISTRY_MAX 16
struct bootstrap_registry_entry { char name[128]; uint32_t port; };
static struct bootstrap_registry_entry bootstrap_registry_entries[BOOTSTRAP_REGISTRY_MAX];
static _Atomic int bootstrap_registry_count;
static inline int bootstrap_registry_add(const char *name,uint32_t port) {
 int n=atomic_load_explicit(&bootstrap_registry_count,memory_order_acquire);
 if(!name||!*name||strlen(name)>=sizeof(bootstrap_registry_entries[0].name))return -1;
 for(int i=0;i<n;i++)if(!strcmp(bootstrap_registry_entries[i].name,name)) {
  bootstrap_registry_entries[i].port=port;return 0;
 }
 if(n>=BOOTSTRAP_REGISTRY_MAX)return -1;
 strcpy(bootstrap_registry_entries[n].name,name);
 bootstrap_registry_entries[n].port=port;
 atomic_store_explicit(&bootstrap_registry_count,n+1,memory_order_release);
 return 0;
}
static inline uint32_t bootstrap_registry_lookup(const char *name) {
 int n=atomic_load_explicit(&bootstrap_registry_count,memory_order_acquire);
 if(!name)return 0;
 for(int i=0;i<n;i++)if(!strcmp(bootstrap_registry_entries[i].name,name))return bootstrap_registry_entries[i].port;
 return 0;
}

/* ---- launchd-style reserved MachServices -------------------------------
 * A job's plist MachServices names are reserved before the job runs: the
 * provider owns the receive right. The owner receives that right (MOVE) on
 * its first check-in-style lookup; every other peer gets a send right, so
 * messages queue until the owner services them. Independent of the six
 * hardcoded names above. */
/* Room for every name of the runtime's job list at once (iOS 26.5: 350 jobs with 1,412 names, and the view services), so that one more hosted service never
 * takes the place of another. At 256 about 17 were free: a trial list of 18 more services had 64 names refused, most of them of iOS's own
 * view services, which are reserved last, and the phone came up without them and without a word (MEASURED). Only the entries in use are
 * touched, so the size costs nothing. A launch whose list does not fit ends (launcher.c, run.py job_name_room). The dynamic
 * org.frostline.webkit.* names have their own table below, issue #3287. */
#define BOOTSTRAP_RESERVED_MAX 2560   /* iOS 26.5: 1,567 names in all (ui-runtime-inputs/service_table.py), the view services' and the extensions' beside them */
/* lab 2 C74: failed_until = CLOCK_MONOTONIC second until which the name answers 124 (its job crash-looped or exited for good;
 * 0 = serving, LONG_MAX = for the rest of the launch). orphan_deaths = job deaths while callers waited on the name unchecked-in. */
struct bootstrap_reserved_entry { char name[128]; uint32_t recv_port; uint32_t send_port; long owner; int moved; long failed_until; int orphan_deaths; };
static inline int bootstrap_reserved_failed(struct bootstrap_reserved_entry *e) {
 long until=__atomic_load_n(&e->failed_until,__ATOMIC_ACQUIRE);
 if(!until)return 0;
 struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
 if((long)ts.tv_sec<until)return 1;
 __atomic_compare_exchange_n(&e->failed_until,&until,0,0,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE);   /* cooldown over: the next lookup demand-starts the job */
 return 0;
}
static struct bootstrap_reserved_entry bootstrap_reserved[BOOTSTRAP_RESERVED_MAX];
static _Atomic int bootstrap_reserved_n;
/* Why a reservation was refused: > 0 is the kern_return of the failed port call. */
#define BOOTSTRAP_RESERVE_FULL (-1)
#define BOOTSTRAP_RESERVE_NAME (-2)
#define BOOTSTRAP_RESERVE_SENDER (-3)   /* a WebKit name asked for by neither its UI process nor a descendant of it */
static inline const char *bootstrap_reserve_reason(int rc) {
 return !rc?"none":rc==BOOTSTRAP_RESERVE_FULL?"table-full":rc>0?"port-allocation":rc==BOOTSTRAP_RESERVE_SENDER?"foreign-sender":"bad-name";
}
/* A fresh port whose receive and send rights this provider holds under one name. 0, or the kern_return. */
static inline int bootstrap_reserve_port(uint32_t *port) {
 int kr=(int)mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,port);
 if(kr)return kr;
 kr=(int)mach_port_insert_right(mach_task_self(),*port,*port,MACH_MSG_TYPE_MAKE_SEND);
 if(kr)mach_port_mod_refs(mach_task_self(),*port,MACH_PORT_RIGHT_RECEIVE,-1);
 return kr;
}
/* The right of a reserved name, made when it is first needed: somebody asks for the name, or its job starts. Making it takes some calls to
 * the kernel, about 0.1 ms, and a phone reserves 401 names while its app waits, of which a start needs some fifty: 46 ms of each start
 * (MEASURED). Any thread. 0: the kernel gave none, and the log says so: whoever asks hears only that there is no such service. A WebKit name has its right from its reservation and never one after its end. */
static pthread_mutex_t bootstrap_right_lock=PTHREAD_MUTEX_INITIALIZER;
static inline uint32_t bootstrap_reserved_right(struct bootstrap_reserved_entry *e) {
 uint32_t right=__atomic_load_n(&e->send_port,__ATOMIC_ACQUIRE),port=0; int kr=0; static _Atomic unsigned none;
 if(right)return right;
 pthread_mutex_lock(&bootstrap_right_lock);
 if(!e->send_port&&!(kr=bootstrap_reserve_port(&port))){ e->recv_port=port; __atomic_store_n(&e->send_port,port,__ATOMIC_RELEASE); }
 right=e->send_port;
 pthread_mutex_unlock(&bootstrap_right_lock);
 if(kr){ unsigned k=atomic_fetch_add(&none,1)+1;   /* some ask again without a pause */
  if(k<=16||k%4096==0)fprintf(stderr,"linux-display reserve-refused name=%s reason=%s rc=%d n=%u\n",e->name,bootstrap_reserve_reason(kr),kr,k); }
 return right;
}
static inline int bootstrap_reserve_name(const char *name) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire);
 if(!name||!*name||strlen(name)>=sizeof(bootstrap_reserved[0].name))return BOOTSTRAP_RESERVE_NAME;
 for(int i=0;i<n;i++)if(!strcmp(bootstrap_reserved[i].name,name))return 0;
 if(n>=BOOTSTRAP_RESERVED_MAX)return BOOTSTRAP_RESERVE_FULL;
 strcpy(bootstrap_reserved[n].name,name);
 bootstrap_reserved[n].recv_port=0;   /* bootstrap_reserved_right */
 bootstrap_reserved[n].send_port=0;
 bootstrap_reserved[n].owner=0;
 bootstrap_reserved[n].moved=0;
 bootstrap_reserved[n].failed_until=0;
 bootstrap_reserved[n].orphan_deaths=0;
 atomic_store_explicit(&bootstrap_reserved_n,n+1,memory_order_release);
 return 0;
}
static inline void bootstrap_reserve_owner(const char *name,long pid) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire);
 for(int i=0;i<n;i++)if(!strcmp(bootstrap_reserved[i].name,name))bootstrap_reserved[i].owner=pid;
}
static inline struct bootstrap_reserved_entry *bootstrap_reserved_find(const char *name) {
 int n=atomic_load_explicit(&bootstrap_reserved_n,memory_order_acquire);
 if(!name)return NULL;
 for(int i=0;i<n;i++)if(!strcmp(bootstrap_reserved[i].name,name))return &bootstrap_reserved[i];
 return NULL;
}
/* lab 4 L4-0002: WKWebView helper rendezvous. The UI-process bridge (FrostlineWebKitBridge.dylib) spawns a genuine
 * WebKit helper with a private name; the first lookup (UI side) or check-in (helper) reserves it launchd-style, the
 * first checker owns it and takes the receive right, and the UI's send right queues messages until then. */
#define BOOTSTRAP_WEBKIT_PREFIX "org.frostline.webkit."
static inline int bootstrap_webkit_dynamic(const char *name) {
 return name&&!strncmp(name,BOOTSTRAP_WEBKIT_PREFIX,sizeof(BOOTSTRAP_WEBKIT_PREFIX)-1)&&strlen(name)<128;
}
/* Issue #3287: those names, org.frostline.webkit.<kind>.<UI pid>.<n>, in a table of their own. Every web view launch uses a new
 * one, and they used to take bootstrap_reserved entries that nothing gives back (a plist name outlives its job on purpose):
 * MEASURED 4.38.45: 191 to 211 of the 256 were launchd names, so the 44th to 64th web view of a session, open or closed, got no
 * port and stayed blank. An entry here ends with its helper: the port the helper took is dead, the helper is gone, or it ended (or
 * its UI process did) without taking it. An ended entry keeps its name, holds no port and owner -1, and answers 124; the slot that ended
 * first is used again once every slot has been used, so a late lookup of a dead helper's name is refused, not left to wait on a
 * new port nobody will check in.
 * Only the registry thread (display.c registry_main) touches this table, so a slot cannot change name under a reader. Other
 * threads use bootstrap_reserved_find, which never looks here. */
#define BOOTSTRAP_WEBKIT_MAX 512
/* ended: 0 = in use, else the order it ended in. start: when the process the entry hangs on started (the UI process until the
 * check-in, the helper after it), so that another process with its pid later is not taken for it; 0 = not known. */
struct bootstrap_webkit_entry { struct bootstrap_reserved_entry e; unsigned long long ended,start; };
static struct bootstrap_webkit_entry bootstrap_webkit[BOOTSTRAP_WEBKIT_MAX];
static int bootstrap_webkit_n;
static unsigned long long bootstrap_webkit_ended;
static inline int bootstrap_webkit_live(void) {
 int live=0; for(int i=0;i<bootstrap_webkit_n;i++)live+=!bootstrap_webkit[i].ended;
 return live;
}
static inline struct bootstrap_webkit_entry *bootstrap_webkit_find(const char *name) {
 if(!bootstrap_webkit_dynamic(name))return NULL;
 for(int i=0;i<bootstrap_webkit_n;i++)if(!strcmp(bootstrap_webkit[i].e.name,name))return &bootstrap_webkit[i];
 return NULL;
}
/* The entry a request's name has in either table. Registry thread only. */
static inline struct bootstrap_reserved_entry *bootstrap_service_find(const char *name) {
 struct bootstrap_webkit_entry *w=bootstrap_webkit_find(name);
 return w?&w->e:bootstrap_reserved_find(name);
}
/* The UI process that launched the helper: the last part but one of the name (a kind can have a dot in it). 0 when the name does
 * not end in .<pid>.<n>. */
static inline long bootstrap_webkit_ui_pid(const char *name) {
 if(!bootstrap_webkit_dynamic(name))return 0;
 const char *kind=name+sizeof(BOOTSTRAP_WEBKIT_PREFIX)-1,*p=name+strlen(name); long pid=0,unit=1; int digits=0;
 while(p>kind&&p[-1]>='0'&&p[-1]<='9'){ p--; digits++; }
 if(!digits||p<=kind||*--p!='.')return 0;
 for(digits=0;p>kind&&p[-1]>='0'&&p[-1]<='9'&&digits<10;digits++,unit*=10)pid+=(*--p-'0')*unit;
 return digits&&p-1>kind&&p[-1]=='.'&&pid>1&&pid<=INT_MAX?pid:0;
}
static inline void bootstrap_webkit_end(struct bootstrap_webkit_entry *w,const char *why) {
 uint32_t port=w->e.send_port;
 fprintf(stderr,"linux-display webkit-dynamic-end name=%s owner=%ld why=%s live=%d\n",w->e.name,w->e.owner,why,bootstrap_webkit_live()-1);
 w->e.recv_port=w->e.send_port=0; w->e.owner=-1; w->e.failed_until=LONG_MAX;
 w->ended=++bootstrap_webkit_ended;
 if(!w->e.moved)mach_port_mod_refs(mach_task_self(),port,MACH_PORT_RIGHT_RECEIVE,-1);   /* messages queued for the helper die, and their reply rights */
 mach_port_deallocate(mach_task_self(),port);   /* the send right, a dead name by now */
 w->e.moved=0;
}
/* The port behind this name is gone: its receive right's holder died and took it along (no port-destroyed request was armed). */
static inline int reserved_port_dead(uint32_t name) {
 mach_port_type_t type=0;
 return name&&!mach_port_type(mach_task_self(),name,&type)&&(type&MACH_PORT_TYPE_DEAD_NAME);
}
#ifndef BOOTSTRAP_PROC_STAT
#define BOOTSTRAP_PROC_STAT "/Volumes/SystemRoot/proc/%ld/stat"
#endif
/* Field 22 of the process's stat line, clock ticks since boot; 0 when it cannot be read. */
static inline unsigned long long bootstrap_pid_start(long pid) {
 char path[96],line[1024]; snprintf(path,sizeof(path),BOOTSTRAP_PROC_STAT,pid);
 FILE *f=fopen(path,"r"); if(!f)return 0;
 size_t n=fread(line,1,sizeof(line)-1,f); fclose(f); line[n]=0;
 char *p=strrchr(line,')'); unsigned long long start=0;
 if(!p||sscanf(p+1," %*c %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %llu",&start)!=1)return 0;
 return start;
}
/* The process is gone. exact also reads its start time: the pid can be another process's by now. */
static inline int bootstrap_pid_gone(long pid,unsigned long long start,int exact) {
 if(pid<=0)return 0;
 if(kill((pid_t)pid,0)&&errno==ESRCH)return 1;
 unsigned long long now=exact&&start?bootstrap_pid_start(pid):0;
 return now&&now!=start;
}
/* Ends the entry when its helper is gone. Returns 1 when the entry has ended. The bridge's report, a lookup and the trust check are
 * exact; a reservation looks at every entry, so it is exact only when the table is full (a missed report costs a slot until then). */
static inline int bootstrap_webkit_check(struct bootstrap_webkit_entry *w,int exact) {
 if(w->ended)return 1;
 if(w->e.moved) {
  if(reserved_port_dead(w->e.send_port)){ bootstrap_webkit_end(w,"port-dead"); return 1; }
  /* MEASURED (lab 8): a helper killed right after its check-in leaves a port that never becomes a dead name. The process decides
   * then, and the bridge reports each helper once it is reaped */
  if(!bootstrap_pid_gone(w->e.owner,w->start,exact))return 0;
  bootstrap_webkit_end(w,"helper-gone"); return 1;
 }
 if(!bootstrap_pid_gone(bootstrap_webkit_ui_pid(w->e.name),w->start,exact))return 0;
 bootstrap_webkit_end(w,"ui-process-gone"); return 1;
}
/* The check-in's answer was not sent: the helper died first. Its receive right can still be in this task, and its port would never
 * die by itself. Asked here only, right after the failed reply: a receive right seen later is one the helper sent to some XPC
 * listener of this process, and belongs to that connection. */
static inline void bootstrap_webkit_reply_lost(const char *name) {
 struct bootstrap_webkit_entry *w=bootstrap_webkit_find(name); mach_port_type_t type=0;
 if(!w||w->ended||!w->e.moved)return;
 if(!mach_port_type(mach_task_self(),w->e.send_port,&type)&&(type&MACH_PORT_TYPE_RECEIVE))w->e.moved=0;
 bootstrap_webkit_end(w,"reply-lost");
}
/* pid is a running helper that checked its name in. A dead helper's pid can belong to another process by now; without both start
 * times it is not trusted. */
static inline int bootstrap_webkit_is_helper(long pid) {
 for(int i=0;i<bootstrap_webkit_n;i++)if(pid>0&&bootstrap_webkit[i].e.owner==pid&&!bootstrap_webkit_check(&bootstrap_webkit[i],1)&&bootstrap_webkit[i].start&&bootstrap_pid_start(pid)==bootstrap_webkit[i].start)return 1;
 return 0;
}
/* pid checks the name in: the entry hangs on it from now on. */
static inline void bootstrap_webkit_claim(const char *name,long pid) {
 struct bootstrap_webkit_entry *w=bootstrap_webkit_find(name);
 if(w&&!w->ended){ w->e.owner=pid; w->start=bootstrap_pid_start(pid); }
}
static inline int bootstrap_webkit_reserve(const char *name) {
 if(!bootstrap_webkit_dynamic(name))return BOOTSTRAP_RESERVE_NAME;
 if(bootstrap_webkit_find(name))return 0;
 struct bootstrap_webkit_entry *w=NULL;
 for(int i=0;i<bootstrap_webkit_n;i++)
  if(bootstrap_webkit_check(&bootstrap_webkit[i],0)&&(!w||bootstrap_webkit[i].ended<w->ended))w=&bootstrap_webkit[i];
 if(bootstrap_webkit_n<BOOTSTRAP_WEBKIT_MAX)w=&bootstrap_webkit[bootstrap_webkit_n];
 for(int i=0;i<bootstrap_webkit_n&&!w;i++)if(bootstrap_webkit_check(&bootstrap_webkit[i],1))w=&bootstrap_webkit[i];
 if(!w)return BOOTSTRAP_RESERVE_FULL;
 uint32_t port=0; int kr=bootstrap_reserve_port(&port);
 if(kr)return kr;
 memset(w,0,sizeof(*w));
 strcpy(w->e.name,name); w->e.recv_port=w->e.send_port=port; w->start=bootstrap_pid_start(bootstrap_webkit_ui_pid(name));
 if(w==&bootstrap_webkit[bootstrap_webkit_n])bootstrap_webkit_n++;
 return 0;
}
/* A helper that ended before its check-in (WebKit can end one right after launch) leaves a port nobody will take. The bridge
 * says so by checking the name in itself once the helper has been reaped. A name this table does not know yet gets an ended entry:
 * the UI process can look the helper up after it ended, and that lookup must not make a live entry nobody ever ends. */
static inline void bootstrap_webkit_abandoned(const char *name) {
 if(bootstrap_webkit_reserve(name))return;
 struct bootstrap_webkit_entry *w=bootstrap_webkit_find(name);
 if(w&&!w->ended&&!w->e.moved)bootstrap_webkit_end(w,"never-checked-in");
}
static int bootstrap_lookup_error(uint32_t routine,const struct bootstrap_lookup *r) {
 if((routine!=207&&routine!=804)||!r)return 45;
 if(routine==207&&bootstrap_lookup_supported(r)&&bootstrap_registry_lookup(r->name))return 0;
 /* lab 2 C78: CoreAudio's HALC_ProxySystem looks com.apple.audio.audiohald up with bootstrap_look_up2(bp,name,&p,0,8)
  * (BOOTSTRAP_PRIVILEGED_SERVER); a registered name answers that shape too (else as the plain lookup) */
 if(routine==207&&r->flags==8) { struct bootstrap_lookup r0=*r; r0.flags=0; if(bootstrap_lookup_supported(&r0)&&bootstrap_registry_lookup(r->name))return 0; }
 /* lab 2 C51: a registered name also answers libxpc's routine 804 (xpc_connection_create_mach_service / NSXPCConnection
  * initWithMachServiceName:) in the same plain shape: zero handle/instance/target, type 7 */
 if(routine==804&&!r->handle&&r->type==7&&!r->lookup_handle&&!r->targetpid&&bootstrap_registry_lookup(r->name)) {
  int zero=1; for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])zero=0;
  if(zero)return 0;
 }
 { struct bootstrap_reserved_entry *e0=bootstrap_service_find(r->name); if(e0)return bootstrap_reserved_failed(e0)||(!bootstrap_webkit_dynamic(e0->name)&&!bootstrap_reserved_right(e0))?124:0; }   /* lab 2 C74 */
 if(!strcmp(r->name,"com.apple.backboard.hid-services.xpc")) {
  if(!atomic_load_explicit(&bootstrap_admitted_hid_delivery,memory_order_acquire))return 124;
  /* Same genuine BS named endpoint API as FrontBoard: routine804, flags512,
   * zero handles/instance/target, type7. Other shapes get no right. */
  if(routine!=804||r->handle||r->flags!=512||r->type!=7||r->lookup_handle||r->targetpid)return 45;
  for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 45;
  return 0;
 }
 if(!strcmp(r->name,"com.apple.frontboard.systemappservices")) {
  if(!atomic_load_explicit(&bootstrap_admitted_frontboard_observer,memory_order_acquire))return 124;
  /* Exact B captures bootstrap-81/135: named endpoint lookup, not the
   * routine-207 BKS/CA lookup. This grants only the actual owned port. */
  if(routine!=804||r->handle||r->flags!=512||r->type!=7||r->lookup_handle||r->targetpid)return 45;
  for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 45;
  return 0;
 }
 if(!strcmp(r->name,"com.apple.iohideventsystem")) {
  if(!atomic_load_explicit(&bootstrap_admitted_iohid_event_system,memory_order_acquire))return 124;
  /* IOKit __IOHIDEventSystemClientRefresh 0x355c8 calls bootstrap_look_up2(bp,
   * name,&port,0,8); libxpc bootstrap_look_up3 0x18250 sends routine 207 with
   * that flags value unchanged, zero instance/targetpid, type 7, handle 0.
   * Other shapes, including the per-user lookup, get no right. */
  if(routine!=207||r->handle||r->flags!=8||r->type!=7||r->lookup_handle||r->targetpid)return 45;
  for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 45;
  return 0;
 }
 if(!strcmp(r->name,"com.apple.UIKit.KeyboardManagement.hosted")) {
  if(!atomic_load_explicit(&bootstrap_admitted_keyboard_arbiter,memory_order_acquire))return 124;
  /* NSXPCConnection initWithMachServiceName: -> libxpc routine 804; zero handle/instance/target, type 7. */
  if(routine!=804||r->handle||r->type!=7||r->lookup_handle||r->targetpid)return 45;
  for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 45;
  return 0;
 }
 if(!strcmp(r->name,"com.apple.runningboard")) {
  /* lab 3 0184: absent unless --runningboard-stub admitted it (then exactly as before: 124). RunningBoardServices
   * -[RBSConnection _lock_connect] -> xpc_connection_create_mach_service: libxpc routine 804 (or 207 via
   * bootstrap_look_up); zero handle/instance/target, type 7. */
  if(!atomic_load_explicit(&bootstrap_admitted_runningboard,memory_order_acquire))return 124;
  if((routine!=804&&routine!=207)||r->handle||r->type!=7||r->lookup_handle||r->targetpid)return 45;
  for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 45;
  return 0;
 }
 if(!strcmp(r->name,"com.apple.tccd")||!strcmp(r->name,"com.apple.tccd.system")) {
  /* lab 3 0189: absent unless --tccd-stub admitted it (then exactly as before: 124). TCC tccd() ->
   * xpc_connection_create_mach_service: libxpc routine 804 (or 207); zero handle/instance/target, type 7. */
  if(!atomic_load_explicit(&bootstrap_admitted_tccd,memory_order_acquire))return 124;
  if((routine!=804&&routine!=207)||r->handle||r->type!=7||r->lookup_handle||r->targetpid)return 45;
  for(size_t i=0;i<sizeof(r->instance);i++)if(r->instance[i])return 45;
  return 0;
 }
 if(!strcmp(r->name,"com.apple.CARenderServer")) {
  if(routine!=207||!bootstrap_lookup_supported(r))return 45;
  /* No right exists at this exact name until the real CA endpoint setup. */
  return bootstrap_admitted_carender?0:124;
 }
 /* No service exists at these other names, regardless of lookup policy.
  * Returning service-not-found neither admits the policy nor grants a right. */
 if(strcmp(r->name,"com.apple.backboard.display.services"))return 124;
 if(routine!=207||!bootstrap_lookup_supported(r))return 45;
 return 0;
}
/* The real right bound to an exact admitted name; 0 when none exists. */
static inline uint32_t bootstrap_lookup_port(const struct bootstrap_lookup *r) {
 if(!r)return 0;
 { struct bootstrap_reserved_entry *e=bootstrap_service_find(r->name); if(e)return bootstrap_webkit_dynamic(e->name)?e->send_port:bootstrap_reserved_right(e); } /* launchd: clients get the send right immediately; messages queue until the owner checks in */
 { uint32_t registered=bootstrap_registry_lookup(r->name); if(registered)return registered; }
 if(!strcmp(r->name,"com.apple.backboard.hid-services.xpc"))
  return atomic_load_explicit(&bootstrap_admitted_hid_delivery,memory_order_acquire);
 if(!strcmp(r->name,"com.apple.frontboard.systemappservices"))
  return atomic_load_explicit(&bootstrap_admitted_frontboard_observer,memory_order_acquire);
 if(!strcmp(r->name,"com.apple.iohideventsystem"))
  return atomic_load_explicit(&bootstrap_admitted_iohid_event_system,memory_order_acquire);
 if(!strcmp(r->name,"com.apple.UIKit.KeyboardManagement.hosted"))
  return atomic_load_explicit(&bootstrap_admitted_keyboard_arbiter,memory_order_acquire);
 if(!strcmp(r->name,"com.apple.runningboard"))
  return atomic_load_explicit(&bootstrap_admitted_runningboard,memory_order_acquire);
 if(!strcmp(r->name,"com.apple.tccd")||!strcmp(r->name,"com.apple.tccd.system"))
  return atomic_load_explicit(&bootstrap_admitted_tccd,memory_order_acquire);
 if(!strcmp(r->name,"com.apple.CARenderServer"))return bootstrap_admitted_carender;
 if(!strcmp(r->name,"com.apple.backboard.display.services"))return bootstrap_admitted_backboard;
 return 0;
}
#endif
