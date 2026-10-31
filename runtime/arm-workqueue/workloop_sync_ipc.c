/* Genuine workloop sync-IPC handoff registration in libdispatch's exact shape
 * (_dispatch_sync_ipc_handoff_begin/_end, kevent_id 0x403): EVFILT_WORKLOOP,
 * ident = a real Mach port name, EV_ADD|EV_DISABLE, NOTE_WL_SYNC_IPC|
 * NOTE_WL_IGNORE_ESTALE, udata = wlh, ext = {0, &word, ~0, wlh}.
 *
 * Darwin is the reference (pinned xnu kern_event.c / ipc_pset.c):
 * - filt_wlattach: EV_DISABLE required, UPDATE_QOS/DISCOVER_OWNER refused
 *   (EINVAL) before any debounce or port lookup;
 * - filt_wlupdate_sync_ipc: copyin of ext[ADDR] is written back into
 *   ext[VALUE], a masked mismatch is ESTALE (hidden with IGNORE_ESTALE, which
 *   then leaves no knote), an unreadable address is EFAULT; all before the port;
 * - filt_wlattach_sync_ipc: ENOENT unless the name is a SEND_ONCE right to a
 *   special reply port (or a non-special RECEIVE right) whose sync link is not
 *   PORT_SYNC_LINK_ANY: only a chain started by a MACH_SEND_SYNC_OVERRIDE send
 *   can be furthered;
 * - the knote is disabled, its filter never activates: no event is delivered;
 * - kevent_register: EV_ADD on the existing knote touches it (debounce again),
 *   EV_ADD|EV_DELETE on a workloop is a soft delete (no ENOENT), plain
 *   EV_DELETE of a missing knote is ENOENT, and a knote survives the reply
 *   consuming its send-once right (mach.c: "the client callout ... may consume
 *   the send once") until libdispatch's handoff_end deletes it.
 * Priority inheritance (turnstile push) is not observable here and is not
 * credited. A RECEIVE right linked through a workloop EVFILT_MACHPORT knote is
 * not exercised: libdispatch's handoff passes reply ports. No UI claim. */
#include <errno.h>
#include <mach/mach.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>
struct event {uint64_t ident;int16_t filter;uint16_t flags;int32_t qos;uint64_t udata;uint32_t fflags,xflags;int64_t data;uint64_t ext[4];};
_Static_assert(sizeof(struct event)==72,"actual qos event ABI");
extern int kevent_id(uint64_t,const struct event*,int,struct event*,int,void*,size_t*,unsigned);
extern mach_port_t thread_get_special_reply_port(void);
struct config {uint32_t flags,version;void(*kevent_cb)(void**,int*);void(*workloop_cb)(uint64_t*,void**,int*);void(*workq_cb)(unsigned long);uint64_t serialno,label;};
extern int pthread_workqueue_setup(struct config*,size_t);
enum {WORKLOOP=-17,WL_SYNC_IPC=(int)0x80000000,WL_IGNORE_ESTALE=0x100,WL_UPDATE_QOS=0x10,WL_DISCOVER_OWNER=0x80,
      ADDR=1,MASK=2,VALUE=3,LOOP_FLAGS=0x403,DARWIN_ESTALE=70,SYNC_OVERRIDE=0x00100000,RCV_SYNC_WAIT=0x00004000,
      REQUEST_ID=0x53495043,REPLY_ID=0x53495044};
static const char *nonce;static uint64_t loop;static _Atomic uint64_t word;
static _Atomic unsigned delivered_count,foreign;
static void wrong_k(void**p,int*n){(void)p;(void)n;_exit(70);}static void wrong_q(unsigned long p){(void)p;_exit(71);}
static void delivered(uint64_t *id,void **p,int *n){
 struct event *e=*p;
 if(*id!=loop){atomic_fetch_add(&foreign,1);*n=0;return;}
 for(int i=0;i<*n;i++)printf("workloop-sync-ipc-delivery nonce=%s ident=%llx filter=%d flags=%x fflags=%x data=%lld\n",nonce,
  (unsigned long long)e[i].ident,e[i].filter,e[i].flags,e[i].fflags,(long long)e[i].data);
 atomic_fetch_add(&delivered_count,(unsigned)*n);*n=0;
}
/* libdispatch _dispatch_sync_ipc_handoff_begin */
static struct event begin(mach_port_name_t port,uint16_t flags,uint32_t fflags,uint64_t *addr,uint64_t mask,uint64_t value){
 return (struct event){.ident=port,.filter=WORKLOOP,.flags=flags,.fflags=fflags,.udata=loop,
  .ext={0,(uint64_t)(uintptr_t)addr,mask,value}};
}
/* libdispatch _dispatch_sync_ipc_handoff_end */
static struct event end(mach_port_name_t port,uint16_t flags){
 return (struct event){.ident=port,.filter=WORKLOOP,.flags=flags,.fflags=(uint32_t)WL_SYNC_IPC,.udata=loop};
}
static uint64_t consumed_value;
/* 0 on an empty successful update, the exact error for one attributed error
 * event, -1 for anything else. ext[VALUE] of an error event is recorded. */
static int change(const char *name,struct event e){
 struct event out[4]={{0}};errno=0;
 int n=kevent_id(loop,&e,1,out,4,NULL,NULL,LOOP_FLAGS);int result=errno;
 printf("workloop-sync-ipc-change nonce=%s case=%s ident=%llx flags=%x fflags=%x n=%d errno=%d event_error=%lld event_flags=%x value=%llx\n",
  nonce,name,(unsigned long long)e.ident,e.flags,e.fflags,n,result,n>0?(long long)out[0].data:0,n>0?out[0].flags:0,
  n>0?(unsigned long long)out[0].ext[VALUE]:0ULL);
 if(n==0)return 0;
 if(n==1&&(out[0].flags&EV_ERROR)&&out[0].data>0&&out[0].ident==e.ident&&out[0].filter==WORKLOOP&&out[0].udata==loop){
  consumed_value=out[0].ext[VALUE];return (int)out[0].data;
 }
 return -1;
}
static int quiet(void){usleep(300000);return atomic_load(&delivered_count)==0&&atomic_load(&foreign)==0;}
struct request {mach_msg_header_t h;uint64_t tag;};
struct received {struct request r;mach_msg_max_trailer_t t;};
struct client {mach_port_t server,special;uint64_t tag;kern_return_t kr;struct received reply;};
/* The client side of a genuine sync request: the thread's special reply port
 * as MAKE_SEND_ONCE reply, MACH_SEND_SYNC_OVERRIDE|MACH_RCV_SYNC_WAIT. */
static void *client_main(void *raw){
 struct client *c=raw;memset(&c->reply,0,sizeof(c->reply));
 c->special=thread_get_special_reply_port();
 c->reply.r.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE);
 c->reply.r.h.msgh_size=sizeof(struct request);c->reply.r.h.msgh_remote_port=c->server;
 c->reply.r.h.msgh_local_port=c->special;c->reply.r.h.msgh_id=REQUEST_ID;c->reply.r.tag=c->tag;
 c->kr=mach_msg(&c->reply.r.h,MACH_SEND_MSG|MACH_RCV_MSG|SYNC_OVERRIDE|RCV_SYNC_WAIT|MACH_SEND_TIMEOUT|MACH_RCV_TIMEOUT,
  sizeof(struct request),sizeof(c->reply),c->special,10000,MACH_PORT_NULL);
 return NULL;
}
static int receive(mach_port_t port,struct received *in,uint64_t tag){
 memset(in,0,sizeof(*in));
 kern_return_t kr=mach_msg(&in->r.h,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(*in),port,5000,MACH_PORT_NULL);
 return kr==KERN_SUCCESS&&in->r.h.msgh_id==REQUEST_ID&&in->r.tag==tag&&
  MACH_MSGH_BITS_REMOTE(in->r.h.msgh_bits)==MACH_MSG_TYPE_PORT_SEND_ONCE&&MACH_PORT_VALID(in->r.h.msgh_remote_port);
}
static kern_return_t reply_to(mach_port_name_t once,uint64_t tag){
 struct request r={0};
 r.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0);r.h.msgh_size=sizeof(r);
 r.h.msgh_remote_port=once;r.h.msgh_id=REPLY_ID;r.tag=tag;
 return mach_msg(&r.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(r),0,MACH_PORT_NULL,5000,MACH_PORT_NULL);
}
static mach_port_t new_port(void){
 mach_port_t p=MACH_PORT_NULL;
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&p)||
    mach_port_insert_right(mach_task_self(),p,p,MACH_MSG_TYPE_MAKE_SEND))return MACH_PORT_NULL;
 return p;
}
/* Start a real sync chain and return the server's send-once name. */
static mach_port_name_t start_chain(mach_port_t server,struct client *c,pthread_t *t,uint64_t tag){
 struct received in;c->server=server;c->tag=tag;
 if(pthread_create(t,NULL,client_main,c)||!receive(server,&in,tag))return MACH_PORT_NULL;
 mach_port_type_t type=0;
 if(mach_port_type(mach_task_self(),in.r.h.msgh_remote_port,&type)||type!=MACH_PORT_TYPE_SEND_ONCE)return MACH_PORT_NULL;
 return in.r.h.msgh_remote_port;
}
static int finish_chain(mach_port_name_t once,struct client *c,pthread_t t,uint64_t tag){
 if(reply_to(once,tag))return 0;
 pthread_join(t,NULL);
 return c->kr==KERN_SUCCESS&&c->reply.r.h.msgh_id==REPLY_ID&&c->reply.r.tag==tag;
}
/* Every contract step is evaluated and reported; the first mismatch is the
 * exit status. Chain setup failures (fixture infrastructure) stop at once. */
static int first_mismatch,mismatches;
#define EXPECT(code,expr,want) do{int got_=(expr);if(got_!=(want)){mismatches++;if(!first_mismatch)first_mismatch=code; \
 printf("workloop-sync-ipc-mismatch nonce=%s step=%d got=%d want=%d\n",nonce,code,got_,want);}}while(0)
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(25);signal(SIGPIPE,SIG_IGN);
 loop=(strtoull(nonce,NULL,16)>>12)|0x400000000ULL;atomic_store(&word,loop);
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 const uint16_t APP=EV_ADD|EV_DISABLE;const uint32_t APP_F=(uint32_t)WL_SYNC_IPC|WL_IGNORE_ESTALE;
 uint64_t *w=(uint64_t *)&word;
 mach_port_t server=new_port(),plain=new_port(),missing=new_port();
 if(!server||!plain||!missing)return 4;
 if(mach_port_mod_refs(mach_task_self(),missing,MACH_PORT_RIGHT_RECEIVE,-1)||
    mach_port_deallocate(mach_task_self(),missing))return 5;
 /* Validation precedes debounce and port lookup. */
 EXPECT(10,change("enabled-refused",begin(missing,EV_ADD,APP_F,w,~0ULL,loop)),EINVAL);
 EXPECT(11,change("update-qos-refused",begin(missing,APP,APP_F|WL_UPDATE_QOS,w,~0ULL,loop)),EINVAL);
 EXPECT(12,change("discover-owner-refused",begin(missing,APP,APP_F|WL_DISCOVER_OWNER,w,~0ULL,loop)),EINVAL);
 /* Debounce precedes the port lookup; ext[VALUE] carries what was read. */
 EXPECT(13,change("stale-visible",begin(missing,APP,(uint32_t)WL_SYNC_IPC,w,~0ULL,loop^0x10)),DARWIN_ESTALE);
 EXPECT(14,consumed_value==loop,1);
 EXPECT(15,change("stale-ignored",begin(missing,APP,APP_F,w,~0ULL,loop^0x10)),0);
 EXPECT(16,change("unreadable-address",begin(missing,APP,APP_F,(uint64_t *)(uintptr_t)0x10,~0ULL,loop)),EFAULT);
 EXPECT(17,change("masked-match-missing",begin(missing,APP,APP_F,w,0xffffffffULL,loop|0xff00000000000000ULL)),ENOENT);
 EXPECT(18,consumed_value==loop,1);
 /* Rights that cannot further a chain. */
 EXPECT(20,change("send-only",begin(mach_task_self(),APP,APP_F,w,~0ULL,loop)),ENOENT);
 EXPECT(21,change("unlinked-receive",begin(plain,APP,APP_F,w,~0ULL,loop)),ENOENT);
 EXPECT(22,change("special-reply-receive",begin(thread_get_special_reply_port(),APP,APP_F,w,~0ULL,loop)),ENOENT);
 {
  /* A send-once right to an ordinary (non-special) reply port. */
  struct request q={0};struct received in;
  q.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE);q.h.msgh_size=sizeof(q);
  q.h.msgh_remote_port=server;q.h.msgh_local_port=plain;q.h.msgh_id=REQUEST_ID;q.tag=7;
  if(mach_msg(&q.h,MACH_SEND_MSG|MACH_SEND_TIMEOUT,sizeof(q),0,MACH_PORT_NULL,5000,MACH_PORT_NULL)||!receive(server,&in,7))return 23;
  EXPECT(24,change("ordinary-send-once",begin(in.r.h.msgh_remote_port,APP,APP_F,w,~0ULL,loop)),ENOENT);
  if(reply_to(in.r.h.msgh_remote_port,7))return 25;
 }
 EXPECT(26,quiet(),1);
 /* The app's chain: attach, touch, reply consumes the send-once, end. */
 struct client c1;pthread_t t1;
 mach_port_name_t once=start_chain(server,&c1,&t1,0x11);if(!once)return 30;
 EXPECT(31,change("chain-attach",begin(once,APP,APP_F,w,~0ULL,loop)),0);
 EXPECT(32,change("chain-touch",begin(once,APP,APP_F,w,~0ULL,loop)),0);
 EXPECT(33,change("chain-touch-enable-only",begin(once,EV_ADD|EV_ENABLE,(uint32_t)WL_SYNC_IPC,w,~0ULL,loop)),EINVAL);
 EXPECT(34,change("chain-touch-stale-visible",begin(once,APP,(uint32_t)WL_SYNC_IPC,w,~0ULL,loop^0x20)),DARWIN_ESTALE);
 EXPECT(35,quiet(),1);
 if(!finish_chain(once,&c1,t1,0x11))return 36;
 EXPECT(37,change("end-after-consume",end(once,EV_ADD|EV_DELETE|EV_ENABLE)),0);
 EXPECT(38,change("end-repeat-soft",end(once,EV_ADD|EV_DELETE|EV_ENABLE)),0);
 EXPECT(39,change("delete-missing",end(once,EV_DELETE)),ENOENT);
 EXPECT(40,change("consumed-name",begin(once,APP,APP_F,w,~0ULL,loop)),ENOENT);
 /* IGNORE_ESTALE on a valid chain hides the error and keeps no knote. */
 struct client c2;pthread_t t2;
 once=start_chain(server,&c2,&t2,0x22);if(!once)return 50;
 EXPECT(51,change("chain-stale-ignored",begin(once,APP,APP_F,w,~0ULL,loop^0x40)),0);
 EXPECT(52,change("chain-stale-no-knote",end(once,EV_DELETE)),ENOENT);
 /* Repeat: a second registration on the same live chain, plain delete. */
 EXPECT(53,change("chain-reattach",begin(once,APP,APP_F,w,~0ULL,loop)),0);
 EXPECT(54,change("chain-delete",end(once,EV_DELETE)),0);
 EXPECT(55,change("chain-delete-again",end(once,EV_DELETE)),ENOENT);
 if(!finish_chain(once,&c2,t2,0x22))return 56;
 EXPECT(57,quiet(),1);
 if(first_mismatch){printf("workloop-sync-ipc-refused nonce=%s mismatches=%d first=%d\n",nonce,mismatches,first_mismatch);return first_mismatch;}
 printf("workloop-sync-ipc-complete nonce=%s validation=3 debounce=6 refused-rights=5 chain-attach=1 touch=1 "
        "reply-before-end=1 soft-delete=1 ignored-stale-no-knote=1 repeat=1 deliveries=0\n",nonce);
 return 0;
}
