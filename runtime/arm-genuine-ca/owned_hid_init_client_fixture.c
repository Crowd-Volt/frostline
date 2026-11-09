/* ONE controlled genuine Create/Open observation. No HID responder, transport,
 * queue, service/device/IORegistry record, event or UI. Dedicated parent registry
 * and raw clone/exec reused from green controls. Unknown services remain absent.
 * External pinned Linux25s whole-group SIGKILL bounds every operation.
 */
#ifndef ARM_GENUINE_HID_INIT_CONTROL
#error genuine init fixture requires explicit controlled build opt-in
#endif
#ifndef CV_HID_INIT_FIXTURE_SHA256
#error runner must pin exact fixture SHA256
#endif
#include "bootstrap_wire.h"
#include "hid_init_control.h"
#include "owned_source_init_probe.h"
#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach.h>
#include <mach/task_info.h>
enum { CV_HID_INIT_BOOTSTRAP_UNKNOWN_SERVICE = 1102 };
#include <xpc/xpc.h>
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
extern mach_port_t bootstrap_port;
extern kern_return_t bootstrap_look_up2(mach_port_t,const char *,mach_port_t *,int,uint64_t);
extern xpc_object_t xpc_pipe_create_reply_from_port(mach_port_t);
extern int xpc_pipe_routine_reply(xpc_object_t);
extern long linux_display_clone_image(const char *,char *const *);
extern int linux_display_wait_image(long,int);
static pthread_mutex_t output_lock=PTHREAD_MUTEX_INITIALIZER;
static void line(const char *s,size_t n) {
 pthread_mutex_lock(&output_lock);
 if(fwrite(s,1,n,stdout)!=n || putchar('\n')==EOF || fflush(stdout))_exit(74);
 pthread_mutex_unlock(&output_lock);
}
static void row(const char *fmt,...) __attribute__((format(printf,1,2)));
static void row(const char *fmt,...) {
 char b[20000];va_list ap;va_start(ap,fmt);int n=vsnprintf(b,sizeof(b),fmt,ap);va_end(ap);
 if(n<=0 || (size_t)n>=sizeof(b))_exit(74);line(b,(size_t)n);
}
static void words(char b[128],const uint32_t a[8]) {
 snprintf(b,128,"[%u,%u,%u,%u,%u,%u,%u,%u]",a[0],a[1],a[2],a[3],a[4],a[5],a[6],a[7]);
}
static int self_audit(audit_token_t *a) {
 mach_msg_type_number_t n=TASK_AUDIT_TOKEN_COUNT;
 return task_info(mach_task_self(),TASK_AUDIT_TOKEN,(task_info_t)a,&n) || n!=TASK_AUDIT_TOKEN_COUNT || a->val[5]!=(uint32_t)getpid();
}
static int transfer(int fd,void *data,size_t size,int writing) {
 size_t off=0;unsigned char *p=data;
 while(off<size) {
  ssize_t n=writing?write(fd,p+off,size-off):read(fd,p+off,size-off);
  if(n<0 && errno==EINTR)continue;
  if(n<=0)return EIO;off+=(size_t)n;
 }
 return 0;
}
static int byte_io(int fd,char expected,int writing) {
 char c=expected;int e=transfer(fd,&c,1,writing);return e?e:c==expected?0:EPROTO;
}
/* Parent owns the authority. Child sends only L, never a purported audit.
 * Parent answers with its frozen kernel-trailer audit and live generation. */
struct remote_lease {int commands,status;uint64_t generation;uint32_t sequence;audit_token_t actual;};
static int read_lease(void *context,audit_token_t *audit,uint64_t *generation) {
 struct remote_lease *r=context;struct cv_hid_init_lease lease={0};audit_token_t actual;
 if(++r->sequence>CV_HID_INIT_MAX_LEASES || self_audit(&actual) || memcmp(&actual,&r->actual,sizeof(actual)) ||
    byte_io(r->status,'L',1) || transfer(r->commands,&lease,sizeof(lease),0) ||
    !cv_hid_init_lease_matches(&lease,actual.val,r->generation,r->sequence))return ESTALE;
 memcpy(audit->val,lease.audit,sizeof(lease.audit));*generation=lease.generation;return 0;
}
static void emit(void *unused,const char *bytes,size_t length) {(void)unused;line(bytes,length);}
static int client(int commands,int status,int unused_read,int unused_write) {
 close(unused_read);close(unused_write);
 row("{\"role\":\"client\",\"stage\":\"init-identity\",\"fixture_sha256\":\"%s\"}",CV_HID_INIT_FIXTURE_SHA256);
 struct remote_lease remote={.commands=commands,.status=status};char w[128];
 if(self_audit(&remote.actual))return 65;words(w,remote.actual.val);
 row("{\"role\":\"client\",\"stage\":\"exec\",\"pid\":%d,\"audit_words\":%s,\"bootstrap_port\":%u}",getpid(),w,bootstrap_port);
 mach_port_t absent=MACH_PORT_NULL;
 kern_return_t kr=bootstrap_look_up2(bootstrap_port,CV_HID_INIT_CONTROL_NAME,&absent,0,8);
 row("{\"role\":\"client\",\"stage\":\"CONTROL-return\",\"error\":%d,\"port\":%u}",(int)kr,absent);
 /* Pinned libxpc bootstrap_look_up3 maps wire error124 (0x7c) to
  * BOOTSTRAP_UNKNOWN_SERVICE1102 (0x44e) at0x1835c..0x18364. The
  * registry remains absent: no synthetic success/right at CONTROL. */
 if(kr!=CV_HID_INIT_BOOTSTRAP_UNKNOWN_SERVICE || absent)return 66;
 struct cv_hid_init_lease grant={0};
 if(byte_io(status,'R',1) || byte_io(commands,'G',0) || transfer(commands,&grant,sizeof(grant),0) ||
    !cv_hid_init_lease_matches(&grant,remote.actual.val,0,0))return 67;
 remote.generation=grant.generation;
 row("{\"role\":\"client\",\"stage\":\"grant-matched\",\"audit_words\":%s,\"generation\":%llu}",w,(unsigned long long)remote.generation);
 struct cv_owned_source_probe_inputs in={.read_live_lease=read_lease,.emit_json=emit,.context=&remote};
 int result=cv_owned_source_init_probe(&in);
 row("{\"role\":\"client\",\"stage\":\"final\",\"probe_result\":%d,\"lease_checks\":%u,\"audit_words\":%s,\"generation\":%llu,"
     "\"registered\":false,\"discovered\":false,\"classified\":false,\"actual_input\":false,\"ui_passed\":false,\"presentation_passed\":false,\"tap\":false}",
     result,remote.sequence,w,(unsigned long long)remote.generation);
 if(byte_io(status,'D',1) || transfer(status,&result,sizeof(result),1))return 72;
 close(commands);close(status);
 /* No unproven Close, CFRelease or callbacks after failure. Entire fresh owned
  * worker exits immediately; OS teardown and Linux hardstop own resources. */
 _exit(result);
}
static mach_port_t registry;
static long child;
static pthread_mutex_t audit_lock=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t prime_condition=PTHREAD_COND_INITIALIZER;
static audit_token_t child_audit;
static int child_alive,audit_frozen,primed;
static unsigned requests,replies;
static void fail(const char *why,int code) {
 row("{\"role\":\"provider\",\"stage\":\"infrastructure-refusal\",\"reason\":\"%s\",\"code\":%d}",why,code);
 pthread_mutex_lock(&audit_lock);long victim=child_alive?child:0;child_alive=0;pthread_mutex_unlock(&audit_lock);
 if(victim>0)linux_display_wait_image(victim,1);_exit(70);
}
/* Exact green-control kernel audit admission pattern. Never use the child self
 * report as authority. G additionally waits for an explicit CONTROL request. */
static int admit(const mach_msg_audit_trailer_t *t) {
 if(t->msgh_trailer_type!=MACH_MSG_TRAILER_FORMAT_0 || t->msgh_trailer_size<sizeof(*t))return EPROTO;
 int e=0;pthread_mutex_lock(&audit_lock);
 if(!child_alive || t->msgh_audit.val[5]!=(uint32_t)child)e=EACCES;
 else if(!audit_frozen){child_audit=t->msgh_audit;audit_frozen=1;}
 else if(memcmp(&child_audit,&t->msgh_audit,sizeof(child_audit)))e=EACCES;
 pthread_mutex_unlock(&audit_lock);return e;
}
static void hex(char *out,const unsigned char *p,size_t n) {
 static const char d[]="0123456789abcdef";
 for(size_t i=0;i<n;i++){out[2*i]=d[p[i]>>4];out[2*i+1]=d[p[i]&15];}out[2*n]=0;
}
static void name_json(char out[800],const char *s) {
 size_t n=0;out[n++]='"';
 for(size_t i=0;s[i] && i<129;i++) {
  unsigned char c=(unsigned char)s[i];
  if(c<' ' || c=='"' || c=='\\' || c>126){int k=snprintf(out+n,800-n,"\\u%04x",c);if(k<0 || (size_t)k>=800-n)_exit(74);n+=(size_t)k;}
  else out[n++]=(char)c;
 }
 out[n++]='"';out[n]=0;
}
static void *registry_main(void *unused) {
 (void)unused;
 for(;;) {
  union {mach_msg_header_t h;unsigned char bytes[8192];} raw;memset(&raw,0,sizeof(raw));
  kern_return_t rc=mach_msg(&raw.h,0x03000a06U,0,sizeof(raw),registry,0,0);
  if(rc==MACH_RCV_INTERRUPTED)continue;
  if(rc)fail("bootstrap-receive",rc);
  pthread_mutex_lock(&audit_lock);unsigned index=requests++;pthread_mutex_unlock(&audit_lock);
  if(index>=CV_HID_INIT_MAX_REQUESTS)fail("bootstrap-request-bound",EOVERFLOW);
  if(raw.h.msgh_size<32 || raw.h.msgh_size>sizeof(raw)-52)fail("bootstrap-size",EPROTO);
  mach_msg_audit_trailer_t trailer;memcpy(&trailer,raw.bytes+((raw.h.msgh_size+3u)&~3u),sizeof(trailer));
  int audit=admit(&trailer);
  int framing=raw.h.msgh_voucher_port || MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits)!=MACH_MSG_TYPE_MOVE_SEND_ONCE ||
   ((uint32_t)raw.h.msgh_id&0xffff0000U)!=0x40000000U ||
   ((raw.h.msgh_bits&MACH_MSGH_BITS_COMPLEX) && !bootstrap_complex_refusal(raw.bytes,raw.h.msgh_size));
  uint32_t routine=(uint32_t)raw.h.msgh_id&0xffffU;
  struct bootstrap_lookup request;
  int decoded=!framing && !bootstrap_decode_request(raw.bytes+24,raw.h.msgh_size-24,routine,&request);
  int error=cv_hid_init_absent_error(bootstrap_lookup_error(routine,decoded?&request:NULL));
  char wire[16385],trailer_hex[2*sizeof(trailer)+1],w[128],name[800];
  hex(trailer_hex,(const unsigned char *)&trailer,sizeof(trailer));hex(wire,raw.bytes,raw.h.msgh_size);words(w,trailer.msgh_audit.val);
  name_json(name,decoded?request.name:"<unsupported-interface>");
  row("{\"role\":\"provider\",\"stage\":\"bootstrap-request\",\"index\":%u,\"routine\":%u,\"message_id\":%d,\"size\":%u,"
      "\"decoded\":%s,\"name\":%s,\"flags\":%llu,\"audit_words\":%s,\"audit_admitted\":%s,\"framing_valid\":%s,\"planned_error\":%d,"
      "\"raw_message_hex\":\"%s\",\"raw_trailer_hex\":\"%s\"}",index,routine,raw.h.msgh_id,raw.h.msgh_size,decoded?"true":"false",name,
      decoded?(unsigned long long)request.flags:0,w,audit?"false":"true",framing?"false":"true",error,wire,trailer_hex);
  /* Unknown framing is preserved above, then terminal; never invent a new
   * check-in/complex-message protocol to keep the experiment moving. */
  if(audit || framing){mach_msg_destroy(&raw.h);fail("bootstrap-audit-or-framing",audit?audit:EPROTO);}
  xpc_object_t reply=xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
  if(!reply)fail("bootstrap-reply-context",EPROTO);
  raw.h.msgh_remote_port=MACH_PORT_NULL;
  xpc_dictionary_set_int64(reply,"error",error); /* no port key, no service grant */
  rc=xpc_pipe_routine_reply(reply);
  row("{\"role\":\"provider\",\"stage\":\"bootstrap-return\",\"index\":%u,\"error\":%d,\"reply_rc\":%d,\"port_provided\":false}",index,error,rc);
  xpc_release(reply);mach_msg_destroy(&raw.h);
  if(rc)fail("bootstrap-reply",rc);
  pthread_mutex_lock(&audit_lock);replies++;
  if(decoded && routine==207 && !strcmp(request.name,CV_HID_INIT_CONTROL_NAME) && error==124) {
   primed=1;pthread_cond_signal(&prime_condition);
  }
  pthread_mutex_unlock(&audit_lock);
 }
 return NULL;
}
static struct cv_hid_init_lease lease(uint32_t sequence) {
 struct cv_hid_init_lease r={0};pthread_mutex_lock(&audit_lock);
 if(child_alive && audit_frozen && primed){memcpy(r.audit,child_audit.val,sizeof(r.audit));r.generation=1;r.live=1;}
 r.sequence=sequence;pthread_mutex_unlock(&audit_lock);return r;
}
static int provider(const char *mldr,const char *sock,const char *prefix,const char *self) {
 row("{\"role\":\"provider\",\"stage\":\"init-identity\",\"fixture_sha256\":\"%s\"}",CV_HID_INIT_FIXTURE_SHA256);
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&registry) ||
    mach_port_insert_right(mach_task_self(),registry,registry,MACH_MSG_TYPE_MAKE_SEND) ||
    task_set_special_port(mach_task_self(),TASK_BOOTSTRAP_PORT,registry))return 69;
 row("{\"role\":\"provider\",\"stage\":\"registry-created\",\"registry_port\":%u,\"registered_services\":0,\"hid_responder_created\":false}",registry);
 if(setenv("__mldr_sockpath",sock,1) || setenv("__mldr_vchroot",prefix,1) ||
    setenv("__mldr_host_profile","experimental-darwin23",1) ||
    setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1))return 69;
 int p2c[2],c2p[2];if(pipe(p2c) || pipe(c2p))return 69;
 int values[4]={p2c[0],c2p[1],c2p[0],p2c[1]};char fd[4][24];
 for(unsigned i=0;i<4;i++)snprintf(fd[i],sizeof(fd[i]),"%d",values[i]);
 char *args[]={(char *)mldr,(char *)self,(char *)"--client",fd[0],fd[1],fd[2],fd[3],NULL};
 pthread_mutex_lock(&audit_lock);child=linux_display_clone_image(mldr,args);child_alive=child>0;pthread_mutex_unlock(&audit_lock);
 close(p2c[0]);close(c2p[1]);if(child<=0)return 69;
 pthread_t thread;if(pthread_create(&thread,NULL,registry_main,NULL) || pthread_detach(thread))fail("registry-thread",EPROTO);
 row("{\"role\":\"provider\",\"stage\":\"client-exec\",\"child_pid\":%ld}",child);
 if(byte_io(c2p[0],'R',0))fail("CONTROL-ready",EIO);
 pthread_mutex_lock(&audit_lock);while(!primed)pthread_cond_wait(&prime_condition,&audit_lock);pthread_mutex_unlock(&audit_lock);
 struct cv_hid_init_lease grant=lease(0);char w[128];words(w,grant.audit);
 if(!grant.live)fail("CONTROL-live-lease",ESTALE);
 row("{\"role\":\"provider\",\"stage\":\"grant\",\"audit_words\":%s,\"generation\":%llu}",w,(unsigned long long)grant.generation);
 if(byte_io(p2c[1],'G',1) || transfer(p2c[1],&grant,sizeof(grant),1))fail("grant-IPC",EIO);
 unsigned checks=0;int result=-1,done=0;
 for(unsigned i=0;i<=CV_HID_INIT_MAX_LEASES;i++) {
  char command=0;if(transfer(c2p[0],&command,1,0))fail("lease-or-result-EOF",EIO);
  if(command=='D'){if(transfer(c2p[0],&result,sizeof(result),0))fail("result-IPC",EIO);done=1;break;}
  if(command!='L' || checks>=CV_HID_INIT_MAX_LEASES)fail("finite-lease-protocol",EPROTO);
  grant=lease(++checks);words(w,grant.audit);
  row("{\"role\":\"provider\",\"stage\":\"lease\",\"sequence\":%u,\"live\":%s,\"audit_words\":%s,\"generation\":%llu}",checks,grant.live?"true":"false",w,(unsigned long long)grant.generation);
  if(!grant.live || transfer(p2c[1],&grant,sizeof(grant),1))fail("lease-response",ESTALE);
 }
 close(p2c[1]);close(c2p[0]);
 int status=linux_display_wait_image(child,0);
 pthread_mutex_lock(&audit_lock);child_alive=0;unsigned seen=requests,returned=replies;pthread_mutex_unlock(&audit_lock);
 words(w,child_audit.val);
 row("{\"role\":\"provider\",\"stage\":\"final\",\"child_exit\":%d,\"probe_result\":%d,\"lease_checks\":%u,\"requests\":%u,\"replies\":%u,"
     "\"audit_words\":%s,\"generation\":1,\"retired\":true,\"registered\":false,\"discovered\":false,\"classified\":false,"
     "\"actual_input\":false,\"ui_passed\":false,\"presentation_passed\":false,\"tap\":false}",status,result,checks,seen,returned,w);
 return done && status==result && (result==68 || result==69 || result==78)?0:1;
}
int main(int argc,char **argv) {
 setvbuf(stdout,NULL,_IOLBF,0);
 if(argc==6 && !strcmp(argv[1],"--client")) {
  int fd[4];for(unsigned i=0;i<4;i++){char *end=NULL;long n=strtol(argv[i+2],&end,10);if(!end || *end || n<0 || n>INT_MAX)return 64;
   fd[i]=(int)n;for(unsigned j=0;j<i;j++)if(fd[i]==fd[j])return 64;}
  return client(fd[0],fd[1],fd[2],fd[3]);
 }
 if(argc!=5 || strcmp(argv[1],"--provider") || argv[0][0]!='/')return 64;
 for(unsigned i=2;i<5;i++)if(argv[i][0]!='/')return 64;
 char self[4096];if(snprintf(self,sizeof(self),"%s%s",argv[4],argv[0])>=(int)sizeof(self))return 64;
 return provider(argv[2],argv[3],argv[4],self);
}
