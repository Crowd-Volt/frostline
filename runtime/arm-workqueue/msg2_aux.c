/* Genuine message-owned aux payload through actual Mach queue and kevent copyout. */
#include <mach/mach.h>
#include <mach/mach_traps.h>
#include <mach/mach_voucher.h>
#include <sys/event.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
extern mach_port_t thread_get_special_reply_port(void);
extern mach_msg_return_t mach_msg2_internal(void*,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
struct vector {uint64_t data,receive;uint32_t send_size,receive_size;};
struct packet {mach_msg_header_t h;uint64_t nonce;};
struct auxiliary {uint32_t size,reserved;uint64_t words[4];};
_Static_assert(sizeof(struct vector)==24 && sizeof(struct auxiliary)==40,"pinned vector/aux ABI");
static uint64_t pack(uint32_t a,uint32_t b){return a|((uint64_t)b<<32);}
static mach_msg_return_t send_aux(struct packet *p,struct auxiliary *aux,uint32_t n,uint64_t low) {
 struct vector v[2]={{(uintptr_t)p,0,sizeof(*p),0},{(uintptr_t)aux,0,n,0}};
 return mach_msg2_internal(v,(1ULL<<32)|(1ULL<<34)|MACH_SEND_MSG|MACH_SEND_TIMEOUT|MACH_SEND_OVERRIDE|low,
  pack(p->h.msgh_bits,2),pack(p->h.msgh_remote_port,p->h.msgh_local_port),
  pack(p->h.msgh_voucher_port,p->h.msgh_id),0,pack(0,0x44ff00),0);
}
struct qevent {uint64_t ident;int16_t filter;uint16_t flags;int32_t qos;uint64_t udata;uint32_t fflags,xflags;int64_t data;uint64_t ext[4];};
_Static_assert(sizeof(struct qevent)==72,"actual kevent_qos ABI");
extern int runtime_kevent_id(uint64_t,const struct qevent*,int,struct qevent*,int,void*,size_t*,unsigned) __asm__("_kevent_id");
struct config {uint32_t flags,version;void(*kevent_cb)(void**,int*);void(*workloop_cb)(uint64_t*,void**,int*);void(*workq_cb)(unsigned long);uint64_t queue_serialno_offs,queue_label_offs;};
extern int pthread_workqueue_setup(struct config*,size_t);
static void wrong_k(void **p,int *n){_exit(70);}static void wrong_q(unsigned long p){_exit(71);}
static void unexpected(uint64_t *id,void **p,int *n){_exit(72);}
static uint64_t workloop_id,token;
static int poll_packet(int unused,mach_port_t port,void *buffer,unsigned capacity,int strict,struct qevent *event) {
 (void)unused;
 struct qevent change={.ident=port,.filter=EVFILT_MACHPORT,.flags=EV_ENABLE|EV_DISPATCH|0x100,
  .qos=0x8ff,.udata=token,
  .fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_LARGE_IDENTITY|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV)};
 if(strict)change.fflags|=MACH_RCV_VOUCHER|MACH_MSG_STRICT_REPLY;
 size_t left=capacity;int n=runtime_kevent_id(workloop_id,&change,1,event,1,buffer,&left,0x20401);
 if(n==1 && event->fflags==0 && (event->ext[1]+event->ext[3]>capacity || left!=capacity-event->ext[1]-event->ext[3]))return -99;
 return n;
}
static int valid_aux(struct packet *p,const struct qevent *event,const struct auxiliary *sent) {
 mach_msg_trailer_t *trailer=(void*)((char*)p+((p->h.msgh_size+3)&~3U));
 if(event->ext[1]!=p->h.msgh_size+trailer->msgh_trailer_size || event->ext[3]!=sizeof(*sent))return 0;
 struct auxiliary aux;memcpy(&aux,(char*)p+event->ext[1],sizeof(aux));
 return aux.size==sizeof(aux) && aux.reserved==0 && !memcmp(aux.words,sent->words,sizeof(aux.words));
}
int main(int argc,char **argv) {
 if(argc!=3)return 2;setbuf(stdout,NULL);uint64_t value=strtoull(argv[2],NULL,16);mach_port_t port=0;
 token=value;workloop_id=value|0x100000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=unexpected,.workq_cb=wrong_q};
 if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 18;
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&port) || mach_port_insert_right(mach_task_self(),port,port,MACH_MSG_TYPE_MAKE_SEND))return 10;
 struct packet p={{MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0),sizeof(p),port,0,0,0x4a70},value};
 struct auxiliary aux={0xdeadbeef,0xfeedbeef,{value,value^0x1234,value+1,~value}};
 _Alignas(16) unsigned char buffer[2048];memset(buffer,0x5a,sizeof(buffer));int kq=0;struct qevent event={0};
 struct qevent change={.ident=port,.filter=EVFILT_MACHPORT,.flags=EV_ADD|EV_DISABLE|EV_DISPATCH|0x300,
  .qos=0x8ff,.udata=token,.fflags=MACH_RCV_MSG|MACH_RCV_LARGE|MACH_RCV_LARGE_IDENTITY|MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV)};
 if(runtime_kevent_id(workloop_id,&change,1,&event,1,NULL,NULL,0x403))return 11;
 mach_msg_return_t kr=send_aux(&p,&aux,sizeof(aux),0);printf("aux-send nonce=%s kr=%x\n",argv[2],kr);if(kr)return 3;
 int n=poll_packet(kq,port,buffer,64,0,&event);
 printf("aux-small-buffer nonce=%s n=%d status=%x ext1=%llu ext3=%llu\n",argv[2],n,event.fflags,(unsigned long long)event.ext[1],(unsigned long long)event.ext[3]);
 int retained=n==1 && event.fflags==MACH_RCV_TOO_LARGE && event.ext[3]==sizeof(aux);if(!retained)return 4;
 n=poll_packet(kq,port,buffer,sizeof(buffer),0,&event);struct packet *got=(void*)buffer;
 printf("aux-large-buffer nonce=%s n=%d status=%x ext1=%llu ext3=%llu value=%llx\n",argv[2],n,event.fflags,(unsigned long long)event.ext[1],(unsigned long long)event.ext[3],(unsigned long long)got->nonce);
 if(n!=1 || event.fflags || got->nonce!=value || !valid_aux(got,&event,&aux))return 5;
 printf("aux-copyout nonce=%s body-trailer=%llu aux=%llu retained-before-copy=1 exact-payload=1\n",argv[2],(unsigned long long)event.ext[1],(unsigned long long)event.ext[3]);
 /* Same strict/synchronous/voucher contract as the actual CFPreferences send. */
 mach_port_t reply=thread_get_special_reply_port(),bank=0;uint32_t recipe[4]={MACH_VOUCHER_ATTR_KEY_BANK,610,0,0};
 if(!reply || host_create_mach_voucher(mach_host_self(),(void*)recipe,sizeof(recipe),&bank) || !bank)return 12;
 p.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,MACH_MSG_TYPE_MAKE_SEND_ONCE)|(MACH_MSG_TYPE_COPY_SEND<<16);
 p.h.msgh_local_port=reply;p.h.msgh_voucher_port=bank;p.h.msgh_id++;p.nonce++;
 aux.words[0]=p.nonce;kr=send_aux(&p,&aux,sizeof(aux),MACH_MSG_STRICT_REPLY|MACH_SEND_SYNC_OVERRIDE);
 printf("aux-strict-send nonce=%s kr=%x\n",argv[2],kr);if(kr)return 6;
 memset(buffer,0x5a,sizeof(buffer));n=poll_packet(kq,port,buffer,sizeof(buffer),1,&event);got=(void*)buffer;
 printf("aux-strict-receive nonce=%s n=%d status=%x ext1=%llu ext3=%llu value=%llx reply=%u voucher=%u payload=%d\n",argv[2],n,event.fflags,(unsigned long long)event.ext[1],(unsigned long long)event.ext[3],(unsigned long long)got->nonce,got->h.msgh_remote_port,got->h.msgh_voucher_port,valid_aux(got,&event,&aux));
 if(n!=1 || event.fflags || got->nonce!=p.nonce || !got->h.msgh_remote_port || !got->h.msgh_voucher_port || !valid_aux(got,&event,&aux))return 7;
 struct packet answer={{MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE,0),sizeof(answer),got->h.msgh_remote_port,0,0,0x4a80},value+2};
 if(mach_msg(&answer.h,MACH_SEND_MSG,sizeof(answer),0,0,0,0))return 13;
 memset(buffer,0,sizeof(buffer));kr=mach_msg((void*)buffer,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(buffer),reply,1000,0);
 if(kr || ((struct packet*)buffer)->nonce!=value+2)return 14;
 /* Refusals precede message/right consumption. */
 struct packet saved=p;mach_msg_return_t bad=send_aux(&p,(void*)8,sizeof(aux),MACH_MSG_STRICT_REPLY|MACH_SEND_SYNC_OVERRIDE);
 mach_msg_return_t small=send_aux(&p,&aux,4,MACH_MSG_STRICT_REPLY|MACH_SEND_SYNC_OVERRIDE);
 mach_msg_return_t large=send_aux(&p,&aux,129,MACH_MSG_STRICT_REPLY|MACH_SEND_SYNC_OVERRIDE);
 printf("aux-refusals nonce=%s bad=%x small=%x large=%x\n",argv[2],bad,small,large);
 if(bad!=MACH_SEND_INVALID_DATA || small!=(mach_msg_return_t)0x10000018 || large!=(mach_msg_return_t)0x10000013 || memcmp(&p,&saved,sizeof(p)))return 8;
 if(poll_packet(kq,port,buffer,sizeof(buffer),1,&event)!=0)return 15;

 /* A legacy receiver has no aux destination: canonical backward compatibility. */
 mach_port_t legacy=0;
 if(mach_port_allocate(mach_task_self(),MACH_PORT_RIGHT_RECEIVE,&legacy) || mach_port_insert_right(mach_task_self(),legacy,legacy,MACH_MSG_TYPE_MAKE_SEND))return 19;
 p.h.msgh_remote_port=legacy;p.h.msgh_bits=MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND,0);p.h.msgh_local_port=0;p.h.msgh_voucher_port=0;p.nonce=value+3;
 if(send_aux(&p,&aux,sizeof(aux),0))return 16;
 memset(buffer,0x5a,sizeof(buffer));kr=mach_msg((void*)buffer,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(buffer),legacy,1000,0);
 if(kr || ((struct packet*)buffer)->nonce!=value+3)return 17;
 printf("aux-complete nonce=%s strict-sync-voucher-real-reply=1 invalid-inputs-refused=1 queue-not-consumed-by-refusals=1 legacy-receiver-contract=1\n",argv[2]);return 0;
}
