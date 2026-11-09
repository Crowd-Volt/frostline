/* Controlled owned-client IOHID transport fixture ONLY. No app, scene, event,
 * touch, payload or UI credit; nothing is ever enqueued for a client.
 *
 * --provider: owns the arm-iohid-transport service, admits it at the exact name
 * com.apple.iohideventsystem in its own bootstrap registry (bootstrap_wire.h
 * policy; every message admitted only from the clone child's frozen kernel
 * audit), runs itself as --client through linux_child.c's raw clone/execve,
 * then sends payload-free data-available notifications once the genuine client
 * has started its queue. A genuine CreateWithVM scratch queue is also built
 * in-process (no event) to check the serializer's queue mechanics.
 * --client: the genuine IOKit IOHIDEventSystemClient, type 2, HighFrequency, in
 * BKS's order: create (lookup + open), schedule on its run loop, register the
 * event callback (queue start). The NEW notification-handshake identity uses
 * two owned inherited POSIX pipes: ready -> GO -> one handled CF source ->
 * ack -> provider notification observation -> RELEASE. It never scans VM.
 * A return from CFRunLoop is not by itself an IOHID mapping proof. The callback
 * only counts; no event bytes or UIKit operations exist in this fixture.
 * Native owner builds/runs on unchanged qualified h84; never execute on Mac. */
#include "bootstrap_wire.h"
#include "iohid_ring.h"
#include "iohid_scratch_serializer.h"
#include "iohid_transport.h"
#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach.h>
#include <mach/task_info.h>
#include <xpc/xpc.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdarg.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

extern mach_port_t bootstrap_port;
extern xpc_object_t xpc_pipe_create_reply_from_port(mach_port_t);
extern int xpc_pipe_routine_reply(xpc_object_t);
extern void xpc_dictionary_set_mach_send(xpc_object_t, const char *, mach_port_t);
extern long linux_display_clone_image(const char *, char *const *);
extern int linux_display_wait_image(long, int);
typedef struct __IOHIDEventSystemClient *CVIOHIDEventSystemClientRef;
extern CVIOHIDEventSystemClientRef IOHIDEventSystemClientCreateWithType(CFAllocatorRef, uint32_t, CFDictionaryRef);
extern void IOHIDEventSystemClientScheduleWithRunLoop(CVIOHIDEventSystemClientRef, CFRunLoopRef, CFStringRef);
extern void IOHIDEventSystemClientRegisterEventCallback(CVIOHIDEventSystemClientRef,
                                                        void (*)(void *, void *, void *, void *), void *, void *);

enum { CLIENT_CAPACITY = 0x20000 }; /* SetupAsyncSupport with HighFrequency (0x811cc) */

static pthread_mutex_t out_lock = PTHREAD_MUTEX_INITIALIZER;
static void line(const char *bytes, size_t length) {
 pthread_mutex_lock(&out_lock);
 if(fwrite(bytes, 1, length, stdout) != length || putchar('\n') == EOF || fflush(stdout))_exit(74);
 pthread_mutex_unlock(&out_lock);
}
static void row(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void row(const char *fmt, ...) {
 char b[1536];va_list ap;va_start(ap, fmt);int n = vsnprintf(b, sizeof(b), fmt, ap);va_end(ap);
 if(n <= 0 || (size_t)n >= sizeof(b))_exit(74);
 line(b, (size_t)n);
}
static void words(char out[128], const audit_token_t *a) {
 snprintf(out, 128, "[%u,%u,%u,%u,%u,%u,%u,%u]", a->val[0], a->val[1], a->val[2], a->val[3], a->val[4], a->val[5], a->val[6], a->val[7]);
}
static int self_audit(audit_token_t *out) {
 mach_msg_type_number_t n = TASK_AUDIT_TOKEN_COUNT;
 return task_info(mach_task_self(), TASK_AUDIT_TOKEN, (task_info_t)out, &n) || n != TASK_AUDIT_TOKEN_COUNT ||
  out->val[5] != (uint32_t)getpid();
}
static uint64_t now_ns(void) { struct timespec t;clock_gettime(CLOCK_MONOTONIC, &t);return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec; }

/* ---------------- client ---------------- */
static _Atomic unsigned client_callbacks;
static void client_callback(void *target, void *refcon, void *sender, void *event) {
 (void)target;(void)refcon;(void)sender;(void)event;
 atomic_fetch_add_explicit(&client_callbacks, 1, memory_order_relaxed);
}
/* The original timed-loop/mapping-scan fixture is retained separately. This
 * control has one event-driven handshake, with the Linux 25s group hard stop
 * bounding every read/run-loop wait independently of Darwin alarms/timers. */
static int byte_io(int fd,char value,int write_byte) {
 char got=0;ssize_t n;
 do {n=write_byte?write(fd,&value,1):read(fd,&got,1);} while(n<0 && errno==EINTR);
 return n==1 && (write_byte || got==value) ? 0 : EIO;
}
static int client(int commands,int status,int unused_read,int unused_write) {
 close(unused_read);close(unused_write);
 audit_token_t audit;char w[128];
 if(self_audit(&audit))return 65;
 words(w, &audit);
 mach_port_t name = MACH_PORT_NULL;
 kern_return_t name_kr = task_name_for_pid(mach_task_self(), getpid(), &name);
 if(!name_kr)mach_port_deallocate(mach_task_self(), name);
 row("{\"role\":\"client\",\"stage\":\"exec\",\"pid\":%d,\"audit_words\":%s,\"bootstrap_port\":%u,"
     "\"task_name_for_pid_kr\":%d}", getpid(), w, bootstrap_port, name_kr);
 const void *keys[] = {CFSTR("HighFrequency")}, *values[] = {kCFBooleanTrue};
 CFDictionaryRef properties = CFDictionaryCreate(kCFAllocatorDefault, keys, values, 1, &kCFTypeDictionaryKeyCallBacks,
                                                 &kCFTypeDictionaryValueCallBacks);
 uint64_t start = now_ns();
 CVIOHIDEventSystemClientRef system = IOHIDEventSystemClientCreateWithType(kCFAllocatorDefault, 2, properties);
 row("{\"role\":\"client\",\"stage\":\"created\",\"client\":%s,\"type\":2,\"elapsed_ms\":%llu}", system ? "true" : "false",
     (unsigned long long)((now_ns() - start) / 1000000));
 if(!system)return 70;
 IOHIDEventSystemClientScheduleWithRunLoop(system, CFRunLoopGetCurrent(), kCFRunLoopCommonModes);
 IOHIDEventSystemClientRegisterEventCallback(system, client_callback, NULL, NULL);
 row("{\"role\":\"client\",\"stage\":\"scheduled-and-registered\",\"modes\":\"common\"}");
 row("{\"role\":\"client\",\"stage\":\"notification-ready\",\"mapping_scan_attempted\":false}");
 if(byte_io(status,'R',1) || byte_io(commands,'G',0))return 71;
 row("{\"role\":\"client\",\"stage\":\"runloop-enter\",\"return_after_source_handled\":true}");
 SInt32 loop = CFRunLoopRunInMode(kCFRunLoopDefaultMode, 4.0, true);
 row("{\"role\":\"client\",\"stage\":\"runloop-returned\",\"run_loop_result\":%d}",(int)loop);
 if(byte_io(status,'H',1) || byte_io(commands,'X',0))return 72;
 close(commands);close(status);
 row("{\"role\":\"client\",\"stage\":\"final\",\"run_loop_result\":%d,\"event_callbacks\":%u,"
     "\"mapping_scan_attempted\":false,\"ring_scan_end_kr\":null,\"ring_scan_regions\":null,"
     "\"ring_mappings_matched\":null,\"expected_region_size\":%llu,\"actual_input\":false}",
     (int)loop,atomic_load(&client_callbacks),
     (unsigned long long)cv_iohid_ring_region_size(CLIENT_CAPACITY,vm_page_size));
 return 0;
}

/* ---------------- provider ---------------- */
static mach_port_t registry;
static long child;
static pthread_mutex_t audit_lock = PTHREAD_MUTEX_INITIALIZER;
static int audit_frozen, child_alive;
static audit_token_t child_audit;
static _Atomic unsigned registry_requests, registry_refusals;
static struct cv_iohid_transport *transport;

static void refuse_exit(const char *why, int value) {
 fprintf(stderr, "provider: refused %s %d\n", why, value);
 if(child > 0)linux_display_wait_image(child, 1);
 _exit(65);
}
/* The first admitted message freezes the clone child's full kernel audit;
 * every later registry message must equal it. */
static int admit(const mach_msg_audit_trailer_t *t) {
 if(t->msgh_trailer_type != MACH_MSG_TRAILER_FORMAT_0 || t->msgh_trailer_size < sizeof(*t))return EPROTO;
 int e = 0;pthread_mutex_lock(&audit_lock);
 if(!child_alive || t->msgh_audit.val[5] != (uint32_t)child)e = EACCES;
 else if(!audit_frozen){child_audit = t->msgh_audit;audit_frozen = 1;}
 else if(memcmp(&child_audit, &t->msgh_audit, sizeof(child_audit)))e = EACCES;
 pthread_mutex_unlock(&audit_lock);return e;
}
static int lease(void *unused, audit_token_t *audit, uint64_t *generation) {
 (void)unused;int e = EACCES;pthread_mutex_lock(&audit_lock);
 if(child_alive && audit_frozen){*audit = child_audit;*generation = 1;e = 0;}
 pthread_mutex_unlock(&audit_lock);return e;
}
static int with_lease(void *unused,const audit_token_t *expected,uint64_t generation,
                      int (*commit)(void *),void *context) {
 (void)unused;int e=ESTALE;
 pthread_mutex_lock(&audit_lock);
 if(child_alive && audit_frozen && generation==1 &&
    !memcmp(expected,&child_audit,sizeof(child_audit)))e=commit(context);
 pthread_mutex_unlock(&audit_lock);return e;
}

static void retire_admission(void *unused) { (void)unused;bootstrap_admit_iohid_event_system(0); }
static void record(void *unused, const char *bytes, size_t length) { (void)unused;line(bytes, length); }

/* display.c registry_main's framing, decoder and reply; admitted only from the child. */
static void *registry_main(void *unused) {
 (void)unused;
 for(;;) {
  union { mach_msg_header_t h; unsigned char bytes[8192]; } raw;
  memset(&raw, 0, sizeof(raw));
  int rc = mach_msg(&raw.h, 0x03000a06U, 0, sizeof(raw), registry, 0, 0);
  if(rc == MACH_RCV_INTERRUPTED)continue;
  if(rc)refuse_exit("bootstrap-receive", rc);
  unsigned index = registry_requests++;
  if(index >= 4096)refuse_exit("bootstrap-request-bound", (int)index);
  if(raw.h.msgh_size < 32 || raw.h.msgh_size > sizeof(raw) - 52 ||
     ((raw.h.msgh_bits & MACH_MSGH_BITS_COMPLEX) && !bootstrap_complex_refusal(raw.bytes, raw.h.msgh_size)) ||
     raw.h.msgh_voucher_port || MACH_MSGH_BITS_REMOTE(raw.h.msgh_bits) != MACH_MSG_TYPE_MOVE_SEND_ONCE ||
     ((uint32_t)raw.h.msgh_id & 0xffff0000U) != 0x40000000U)refuse_exit("bootstrap-framing", raw.h.msgh_id);
  mach_msg_audit_trailer_t trailer;memcpy(&trailer, raw.bytes + ((raw.h.msgh_size + 3u) & ~3u), sizeof(trailer));
  uint32_t routine = (uint32_t)raw.h.msgh_id & 0xffffU;
  struct bootstrap_lookup request;
  int decoded = !bootstrap_decode_request(raw.bytes + 24, raw.h.msgh_size - 24, routine, &request);
  const char *name = decoded ? request.name : "<unsupported-interface>";
  int audit = admit(&trailer), error;mach_port_t service = MACH_PORT_NULL;
  if(audit)error = 45;
  else {service = decoded ? (mach_port_t)bootstrap_lookup_port(&request) : MACH_PORT_NULL;
        error = bootstrap_lookup_error(routine, decoded ? &request : NULL);}
  if(error){service = MACH_PORT_NULL;registry_refusals += audit != 0;}
  xpc_object_t reply = xpc_pipe_create_reply_from_port(raw.h.msgh_remote_port);
  if(!reply)refuse_exit("bootstrap-reply-context", 0);
  raw.h.msgh_remote_port = MACH_PORT_NULL;
  xpc_dictionary_set_int64(reply, "error", error);
  if(!error)xpc_dictionary_set_mach_send(reply, "port", service);
  rc = xpc_pipe_routine_reply(reply);
  if(decoded && !strcmp(name, "com.apple.iohideventsystem"))
   row("{\"role\":\"provider\",\"stage\":\"iohid-lookup\",\"index\":%u,\"routine\":%u,\"flags\":%llu,\"type\":%llu,"
       "\"targetpid\":%lld,\"audit_admitted\":%s,\"error\":%d,\"provided\":%s,\"reply_rc\":%d}", index, routine,
       (unsigned long long)request.flags, (unsigned long long)request.type, (long long)request.targetpid,
       audit ? "false" : "true", error, error ? "false" : "true", rc);
  fprintf(stderr, "provider: bootstrap-reply index=%u routine=%u service=%s audit=%d error=%d provided=%d rc=%d\n",
          index, routine, name, audit, error, !error, rc);
  xpc_release(reply);mach_msg_destroy(&raw.h);
  if(rc)refuse_exit("bootstrap-reply", rc);
 }
 return NULL;
}

/* Payload-free notifications against the client's qlimit-1 port: back-to-back
 * sends show the limit (second times out while one is pending); a later send
 * succeeding shows the client's run loop consumed the pending one. */
static int notification_probe(int commands,int status,int *limit_seen,int *consumed_seen) {
 kern_return_t first=-1,second=-1,later=-1;
 int e1=cv_iohid_transport_notify(transport,&first);
 int e2=e1?e1:cv_iohid_transport_notify(transport,&second);
 /* Child cannot return/exit until the explicit RELEASE. A successful later
  * send is not confused with client-port destruction or an elapsed timer. */
 if(byte_io(commands,'G',1) || byte_io(status,'H',0))return EIO;
 int e3=e2?e2:cv_iohid_transport_notify(transport,&later);
 *limit_seen=!e2 && !first && second==MACH_SEND_TIMED_OUT;
 *consumed_seen=*limit_seen && !e3 && !later;
 row("{\"role\":\"provider\",\"stage\":\"notification-probe\",\"round\":0,\"errno\":[%d,%d,%d],"
     "\"kr\":[%d,%d,%d],\"limit_observed\":%s,\"consumed_observed\":%s,"
     "\"child_held_until_release\":true,\"actual_input\":false}",e1,e2,e3,first,second,later,
     *limit_seen?"true":"false",*consumed_seen?"true":"false");
 return byte_io(commands,'X',1);
}

static int provider(const char *mldr, const char *sock, const char *prefix, const char *self) {
 struct cv_iohid_transport_inputs inputs = {.read_live_lease = lease, .with_live_lease = with_lease, .retire_admission = retire_admission,
                                            .record_json = record, .context = NULL};
 int e = cv_iohid_transport_create(&inputs, &transport);
 if(e){row("{\"role\":\"provider\",\"stage\":\"transport-refused\",\"errno\":%d}", e);return 69;}
 struct cv_iohid_scratch *scratch = NULL;struct cv_iohid_scratch_setup setup;
 int scratch_e = cv_iohid_scratch_create(CLIENT_CAPACITY, &scratch, &setup);
 row("{\"role\":\"provider\",\"stage\":\"scratch-queue\",\"errno\":%d,\"capacity\":%u,\"region_size\":%llu,"
     "\"allocate_kr\":%d,\"entry_kr\":%d,\"notification_kr\":%d,\"queue_created\":%s,\"active\":%s,"
     "\"memory_handle_matched\":%s,\"empty_dequeue_null\":%s,\"events_serialized\":0}", scratch_e, setup.capacity,
     (unsigned long long)setup.region_size, setup.allocate_kr, setup.entry_kr, setup.notification_kr,
     setup.queue_created ? "true" : "false", setup.active ? "true" : "false",
     setup.memory_handle_matched ? "true" : "false", setup.empty_dequeue_null ? "true" : "false");
 /* Registry served for the child only; this task's own libxpc keeps its namespace. */
 if(mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &registry) ||
    mach_port_insert_right(mach_task_self(), registry, registry, MACH_MSG_TYPE_MAKE_SEND) ||
    task_set_special_port(mach_task_self(), TASK_BOOTSTRAP_PORT, registry))return 69;
 bootstrap_admit_iohid_event_system(cv_iohid_transport_service_port(transport));
 if(setenv("__mldr_sockpath", sock, 1) || setenv("__mldr_vchroot", prefix, 1) ||
    setenv("__mldr_host_profile", "experimental-darwin23", 1) ||
    setenv("__mldr_tpidrro_emulation", "experimental-tpidrro-fault-emulation", 1))return 69;
 int p2c[2],c2p[2];if(pipe(p2c) || pipe(c2p))return 69;
 char fd[4][24];int values[4]={p2c[0],c2p[1],c2p[0],p2c[1]};
 for(unsigned i=0;i<4;i++)snprintf(fd[i],sizeof(fd[i]),"%d",values[i]);
 char *args[] = {(char *)mldr,(char *)self,(char *)"--client",fd[0],fd[1],fd[2],fd[3],NULL};
 pthread_mutex_lock(&audit_lock);
 child = linux_display_clone_image(mldr, args);
 child_alive = child > 0;
 pthread_mutex_unlock(&audit_lock);
 close(p2c[0]);close(c2p[1]);
 if(child <= 0){fprintf(stderr, "provider: clone failed %ld\n", child);return 69;}
 pthread_t thread;
 if(pthread_create(&thread, NULL, registry_main, NULL) || pthread_detach(thread))refuse_exit("registry-thread", 0);
 row("{\"role\":\"provider\",\"stage\":\"client-exec\",\"child_pid\":%ld,\"exec\":\"linux_child.c raw clone/execve\"}", child);
 row("{\"role\":\"provider\",\"stage\":\"await-client-ready\"}");
 if(byte_io(c2p[0],'R',0))refuse_exit("client-ready",EIO);
 /* Bounded wait for the genuine client's open, queue create and start. */
 struct cv_iohid_transport_state state;
 uint64_t deadline = now_ns() + 12000000000ull;
 do { cv_iohid_transport_copy_state(transport, &state);if(state.started || state.retired)break;usleep(20000); }
 while(now_ns() < deadline);
 int limit_seen = 0, consumed_seen = 0;
 if(!state.started || notification_probe(p2c[1],c2p[0],&limit_seen,&consumed_seen))
  refuse_exit("notification-handshake",EIO);
 close(p2c[1]);close(c2p[0]);
 int status = linux_display_wait_image(child, 0);
 pthread_mutex_lock(&audit_lock);child_alive = 0;pthread_mutex_unlock(&audit_lock);
 cv_iohid_transport_retire(transport, "child-exited");
 cv_iohid_transport_copy_state(transport, &state);
 char w[128];words(w, &state.audit);
 row("{\"role\":\"provider\",\"stage\":\"final\",\"client_exit\":%d,\"registry_requests\":%u,\"registry_audit_refusals\":%u,"
     "\"opened\":%s,\"queue_created\":%s,\"starts\":%u,\"stops\":%u,\"retired\":%s,\"client_type\":%u,\"capacity\":%u,"
     "\"region_size\":%llu,\"alias_header_matched\":%s,\"head\":%u,\"tail\":%u,\"bound_audit_words\":%s,\"generation\":%llu,"
     "\"refusals\":%u,\"notifications\":%u,\"notification_timeouts\":%u,\"notification_limit_observed\":%s,"
     "\"notification_consumed_observed\":%s,\"scratch_queue_ready\":%s,\"events_published\":0,\"publish_supported\":false,"
     "\"actual_input\":false,\"ui_passed\":false,\"Demoapp_success\":false}",
     status, registry_requests, registry_refusals, state.opened ? "true" : "false", state.queue_created ? "true" : "false",
     state.starts, state.stops, state.retired ? "true" : "false", state.client_type, state.capacity,
     (unsigned long long)state.region_size, state.alias_header_matched ? "true" : "false", state.head, state.tail, w,
     (unsigned long long)state.generation, state.refusals, state.notifications, state.notification_timeouts,
     limit_seen ? "true" : "false", consumed_seen ? "true" : "false", scratch_e ? "false" : "true");
 return status == 0 && state.opened && state.queue_created && state.starts && state.alias_header_matched ? 0 : 1;
}

int main(int argc, char **argv) {
 setvbuf(stdout, NULL, _IOLBF, 0);
 if(argc == 6 && !strcmp(argv[1], "--client")) {
  int fd[4];
  for(unsigned i=0;i<4;i++) {
   char *end=NULL;long n=strtol(argv[2+i],&end,10);
   if(!end||*end||n<0||n>INT_MAX)return 64;
   fd[i]=(int)n;
   for(unsigned j=0;j<i;j++)if(fd[i]==fd[j])return 64;
  }
  return client(fd[0],fd[1],fd[2],fd[3]);
 }
 if(argc != 5 || strcmp(argv[1], "--provider") || argv[0][0] != '/')return 64;
 for(int i = 2; i < 5; i++)if(argv[i][0] != '/')return 64;
 /* mldr opens a host path; argv[0] is relative to the exact vchroot prefix. */
 char self[4096];
 if(snprintf(self, sizeof(self), "%s%s", argv[4], argv[0]) >= (int)sizeof(self))return 64;
 alarm(24);
 return provider(argv[2], argv[3], argv[4], self);
}
