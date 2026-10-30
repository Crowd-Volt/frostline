/* Genuine forward-growing Mach receive data, atomic rearm and too-large retention. */
#include <errno.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>
struct qevent {uint64_t ident;int16_t filter;uint16_t flags;int32_t qos;uint64_t udata;uint32_t fflags,xflags;int64_t data;uint64_t ext[4];};
_Static_assert(sizeof(struct qevent)==72,"actual kevent_qos layout");
extern int runtime_kevent_id(uint64_t,const struct qevent*,int,struct qevent*,int,void*,size_t*,unsigned) __asm__("_kevent_id");
struct config {uint32_t flags,version;void(*kevent_cb)(void**,int*);void(*workloop_cb)(uint64_t*,void**,int*);void(*workq_cb)(unsigned long);uint64_t queue_serialno_offs,queue_label_offs;};
extern int pthread_workqueue_setup(struct config*,size_t);
static _Atomic unsigned callbacks;static const char*nonce;
static void wrong_k(void**p,int*n){_exit(70);}static void wrong_q(unsigned long p){_exit(71);}
static void unexpected(uint64_t*id,void**p,int*n){atomic_fetch_add(&callbacks,1);printf("workloop-data-unexpected-callback nonce=%s id=%llx\n",nonce,*id);_exit(72);}
struct packet {mach_msg_header_t h;uint64_t value;};struct large_packet {mach_msg_header_t h;uint64_t value;unsigned char payload[512];};
static int send_message(void*p,unsigned bytes){return mach_msg(p,MACH_SEND_MSG|MACH_SEND_TIMEOUT,bytes,0,0,500,0);}
static int rearm(uint64_t id,struct qevent*change,struct qevent*out,void*data,size_t*available){errno=0;int rc=runtime_kevent_id(id,change,1,out,1,data,available,0x20401);printf("workloop-data-poll nonce=%s rc=%d errno=%d fflags=%x size=%llu available=%zu\n",nonce,rc,errno,out->fflags,out->ext[1],*available);return rc;}
static int verify(struct qevent*event,unsigned char*storage,size_t capacity,size_t left,unsigned id,uint64_t value){struct packet*p=(void*)(uintptr_t)event->ext[0];int ok=event->fflags==0&&event->ext[0]==(uintptr_t)storage&&event->ext[1]>=sizeof(*p)&&event->ext[1]<=capacity&&left==capacity-event->ext[1];if(!ok)return 0;ok=p->h.msgh_id==(int)id&&p->value==value;for(size_t i=event->ext[1];i<capacity;i++)ok&=storage[i]==0x5a;return ok;}
int main(int argc,char**argv){if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,0);uint64_t value=strtoull(nonce,0,16),id=value|0x100000000ULL;struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=unexpected,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 mach_port_t port=0;if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port)||mach_port_insert_right(mach_task_self(),port,port,MACH_MSG_TYPE_MAKE_SEND))return 4;
 struct qevent change={.ident=port,.filter=EVFILT_MACHPORT,.flags=EV_ADD|EV_DISABLE|EV_DISPATCH|0x300,.qos=0x8ff,.udata=value,.fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_LARGE_IDENTITY|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV)},event={0};
 if(runtime_kevent_id(id,&change,1,&event,1,0,0,0x403))return 5;
 struct packet one={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(one),port,0,0,0x4501},value};if(send_message(&one,sizeof(one)))return 6;
 unsigned char storage[32768];memset(storage,0x5a,sizeof(storage));size_t left=sizeof(storage);change.flags=EV_ENABLE|EV_DISPATCH|0x100;
 int rc=rearm(id,&change,&event,storage,&left);if(rc!=1||!verify(&event,storage,sizeof(storage),left,0x4501,value))return 7;
 struct large_packet two={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(two),port,0,0,0x4502},value+1,{0}};for(unsigned i=0;i<sizeof(two.payload);i++)two.payload[i]=(unsigned char)(value+i);if(send_message(&two,sizeof(two)))return 8;
 size_t bad=32768;errno=0;rc=runtime_kevent_id(id,&change,1,&event,1,(void*)8,&bad,0x20401);int bad_refused=rc==-1&&errno==EFAULT;if(!bad_refused)return 9;
 unsigned char small[64];memset(small,0x5a,sizeof(small));left=sizeof(small);memset(&event,0,sizeof(event));rc=rearm(id,&change,&event,small,&left);int large_retained=rc==1&&event.fflags==MACH_RCV_TOO_LARGE&&event.ext[1]>=sizeof(two)&&left==sizeof(small);if(!large_retained)return 10;
 memset(storage,0x5a,sizeof(storage));left=sizeof(storage);memset(&event,0,sizeof(event));rc=rearm(id,&change,&event,storage,&left);if(rc!=1||!verify(&event,storage,sizeof(storage),left,0x4502,value+1))return 11;
 struct large_packet*got=(void*)(uintptr_t)event.ext[0];int payload=memcmp(got->payload,two.payload,sizeof(two.payload))==0;usleep(30000);int ok=payload&&!atomic_load(&callbacks);printf("workloop-data-complete nonce=%s actual-payload=%d too-large-retained=%d invalid-buffer-refused=%d callbacks=%u ok=%d\n",nonce,payload,large_retained,bad_refused,atomic_load(&callbacks),ok);return ok?0:12;}
