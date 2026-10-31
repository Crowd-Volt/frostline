/* Genuine workloop file-descriptor readiness, shaped like the actual Network
 * socket source measured in the app: kevent_id(flags 0x403) registering
 * EVFILT_READ with EV_ADD|EV_ENABLE|EV_DISPATCH|EV_UDATA_SPECIFIC|EV_VANISHED,
 * NOTE_LOWAT 1 and qos 0x840008ff. Real AF_UNIX socket data drives every
 * delivery; nothing is synthesized. Darwin semantics are the reference: a
 * dispatch note stays disabled after delivery until re-enabled, a drained
 * socket is not readable, deleted notes never fire and a reused descriptor
 * number carries no stale registration. Where Darwin would accept a second
 * udata-specific note, an exactly attributed ENOTSUP refusal that leaves the
 * original note intact is also accepted and reported. No UI/network claim. */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/socket.h>
#include <unistd.h>
struct event {uint64_t ident;int16_t filter;uint16_t flags;int32_t qos;uint64_t udata;uint32_t fflags,xflags;int64_t data;uint64_t ext[4];};
_Static_assert(sizeof(struct event)==72,"actual qos event ABI");
extern int kevent_id(uint64_t,const struct event*,int,struct event*,int,void*,size_t*,unsigned);
struct config {uint32_t flags,version;void(*kevent_cb)(void**,int*);void(*workloop_cb)(uint64_t*,void**,int*);void(*workq_cb)(unsigned long);uint64_t serialno,label;};
extern int pthread_workqueue_setup(struct config*,size_t);
enum {UDATA_SPECIFIC=0x100,VANISHED=0x200,APP_READ_FLAGS=EV_ADD|EV_ENABLE|EV_DISPATCH|UDATA_SPECIFIC|VANISHED,
      REENABLE=EV_ENABLE|EV_DISPATCH|UDATA_SPECIFIC,REMOVE=EV_DELETE|UDATA_SPECIFIC,APP_QOS=(int32_t)0x840008ff,
      LOOP_FLAGS=0x403,RECORDS=64};
struct record {int16_t filter;uint16_t flags;uint64_t ident,udata;int64_t data;};
static const char *nonce;static uint64_t loop,token;
static struct record records[RECORDS];static _Atomic unsigned recorded,overflow,foreign;
static void wrong_k(void**p,int*n){(void)p;(void)n;_exit(70);}static void wrong_q(unsigned long p){(void)p;_exit(71);}
static void delivered(uint64_t *id,void **p,int *n){
 struct event *e=*p;
 if(*id!=loop){atomic_fetch_add(&foreign,1);*n=0;return;}
 for(int i=0;i<*n;i++){
  unsigned slot=atomic_load(&recorded);
  if(slot>=RECORDS){atomic_fetch_add(&overflow,1);continue;}
  records[slot]=(struct record){e[i].filter,e[i].flags,e[i].ident,e[i].udata,e[i].data};
  printf("workloop-fd-delivery nonce=%s index=%u ident=%llu filter=%d flags=%x udata=%llx data=%lld\n",nonce,slot,
   (unsigned long long)e[i].ident,e[i].filter,e[i].flags,(unsigned long long)e[i].udata,(long long)e[i].data);
  atomic_store(&recorded,slot+1);
 }
 *n=0;
}
static struct event note(int fd,int16_t filter,uint16_t flags,uint64_t tag){
 struct event e={.ident=(uint64_t)fd,.filter=filter,.flags=flags,.qos=APP_QOS,.udata=token|tag};
 if(filter==EVFILT_READ&&(flags&EV_ADD)){e.fflags=NOTE_LOWAT;e.data=1;}
 return e;
}
/* 0: accepted with no error record; >0: exactly attributed EV_ERROR errno;
 * -1: any other result (including a mutated input or arena). */
static int change(const char *name,struct event e,int arena){
 struct event out[16]={{0}},saved=e;_Alignas(16) unsigned char bytes[4096];memset(bytes,0x5a,sizeof(bytes));
 size_t left=sizeof(bytes);errno=0;
 int n=kevent_id(loop,&e,1,out,16,arena?bytes:NULL,arena?&left:NULL,LOOP_FLAGS);int result=errno;
 printf("workloop-fd-change nonce=%s case=%s filter=%d flags=%x udata=%llx n=%d errno=%d event_error=%lld\n",nonce,name,
  e.filter,e.flags,(unsigned long long)e.udata,n,result,n>0?(long long)out[0].data:0);
 if(memcmp(&e,&saved,sizeof(e)))return -1;
 if(arena){if(left!=sizeof(bytes))return -1;for(size_t i=0;i<sizeof(bytes);i++)if(bytes[i]!=0x5a)return -1;}
 if(n==0)return 0;
 if(n==1&&(out[0].flags&EV_ERROR)&&out[0].data>0&&out[0].ident==e.ident&&out[0].filter==e.filter&&
    out[0].udata==e.udata&&out[0].flags==(e.flags|EV_ERROR))return (int)out[0].data;
 return -1;
}
static int wait_records(unsigned count,unsigned ms){
 for(unsigned i=0;i<ms&&atomic_load(&recorded)<count;i++)usleep(1000);
 return atomic_load(&recorded)==count;
}
static int quiet(unsigned count){usleep(300000);return atomic_load(&recorded)==count;}
static int is(unsigned index,int fd,int16_t filter,uint64_t tag,int64_t data){
 struct record r=records[index];
 return r.ident==(uint64_t)fd&&r.filter==filter&&r.udata==(token|tag)&&!(r.flags&(EV_ERROR|EV_EOF))&&(data<0?r.data>0:r.data==data);
}
static int put(int fd,const char *text){return write(fd,text,strlen(text))==(ssize_t)strlen(text);}
static int drain(int fd,size_t expected){char buffer[64];ssize_t got=read(fd,buffer,sizeof(buffer));
 return got==(ssize_t)expected&&read(fd,buffer,sizeof(buffer))<0&&errno==EAGAIN;}
static int pair(int sv[2]){
 if(socketpair(AF_UNIX,SOCK_STREAM,0,sv))return 0;
 for(int i=0;i<2;i++)if(fcntl(sv[i],F_SETFL,fcntl(sv[i],F_GETFL)|O_NONBLOCK))return 0;
 return 1;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(40);
 token=strtoull(nonce,NULL,16)&~0xffULL;loop=(token>>8)|0x200000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 int sv[2];if(!pair(sv))return 4;
 /* Actual app registration after real socket data is already queued. */
 if(!put(sv[1],"genuine"))return 5;
 int r=change("read-ready-register",note(sv[0],EVFILT_READ,APP_READ_FLAGS,1),0);
 if(r){printf("workloop-fd-refused nonce=%s case=read-ready-register result=%d\n",nonce,r);return 20;}
 if(!wait_records(1,2000)||!is(0,sv[0],EVFILT_READ,1,7))return 21;
 /* EV_DISPATCH: still readable, but no second delivery until re-enabled. */
 if(!quiet(1))return 22;
 if(change("read-reenable-pending",note(sv[0],EVFILT_READ,REENABLE,1),0))return 23;
 if(!wait_records(2,2000)||!is(1,sv[0],EVFILT_READ,1,7))return 24;
 /* A drained socket is not readable; new real bytes are. */
 if(!drain(sv[0],7))return 25;
 if(change("read-reenable-drained",note(sv[0],EVFILT_READ,REENABLE,1),0))return 26;
 if(!quiet(2))return 27;
 if(!put(sv[1],"fresh"))return 28;
 if(!wait_records(3,2000)||!is(2,sv[0],EVFILT_READ,1,5)||!drain(sv[0],5))return 29;
 /* Write readiness on the same descriptor coexists with the read note. */
 if(change("write-register",note(sv[0],EVFILT_WRITE,APP_READ_FLAGS,2),0))return 30;
 if(!wait_records(4,2000)||!is(3,sv[0],EVFILT_WRITE,2,-1))return 31;
 /* Deleted notes never fire, even for later real data. */
 if(change("read-delete",note(sv[0],EVFILT_READ,REMOVE,1),0)||change("write-delete",note(sv[0],EVFILT_WRITE,REMOVE,2),0))return 32;
 if(!put(sv[1],"abc")||!quiet(4)||!drain(sv[0],3))return 33;
 /* A second udata-specific note: Darwin keeps both; a truthful subset may
  * refuse the second with ENOTSUP while the first still delivers. */
 if(change("conflict-first",note(sv[0],EVFILT_READ,APP_READ_FLAGS,3),0))return 34;
 int second=change("conflict-second",note(sv[0],EVFILT_READ,APP_READ_FLAGS,4),0);
 if(second!=0&&second!=ENOTSUP)return 35;
 if(!put(sv[1],"four"))return 36;
 unsigned expect=second?5:6;
 if(!wait_records(expect,2000)||!quiet(expect))return 37;
 int first_seen=0,second_seen=0;
 for(unsigned i=4;i<expect;i++){
  if(is(i,sv[0],EVFILT_READ,3,4))first_seen++;else if(is(i,sv[0],EVFILT_READ,4,4))second_seen++;else return 38;
 }
 if(first_seen!=1||second_seen!=(second?0:1))return 39;
 if(change("conflict-first-delete",note(sv[0],EVFILT_READ,REMOVE,3),0))return 40;
 if(!second&&change("conflict-second-delete",note(sv[0],EVFILT_READ,REMOVE,4),0))return 41;
 if(!drain(sv[0],4))return 42;
 printf("workloop-fd-conflict nonce=%s second=%s\n",nonce,second?"refused-ENOTSUP-original-intact":"accepted-both-delivered");
 /* A data arena on an fd change is untouched whether accepted or refused. */
 int arena=change("arena-disabled-register",note(sv[0],EVFILT_READ,EV_ADD|EV_DISABLE|EV_DISPATCH|UDATA_SPECIFIC,5),1);
 if(arena!=0&&arena!=ENOTSUP)return 43;
 if(!arena&&change("arena-delete",note(sv[0],EVFILT_READ,REMOVE,5),0))return 44;
 if(!put(sv[1],"zz")||!quiet(expect)||!drain(sv[0],2))return 45;
 /* Descriptor lifetime: the same number on a new socket carries only the new note. */
 int number=sv[0],fresh[2];
 if(close(sv[0])||close(sv[1])||!pair(fresh))return 46;
 if(fresh[0]!=number){if(dup2(fresh[0],number)!=number||close(fresh[0]))return 47;fresh[0]=number;}
 if(!put(fresh[1],"reused"))return 48;
 if(change("reuse-register",note(number,EVFILT_READ,APP_READ_FLAGS,6),0))return 49;
 if(!wait_records(expect+1,2000)||!is(expect,number,EVFILT_READ,6,6)||!quiet(expect+1))return 50;
 if(change("reuse-delete",note(number,EVFILT_READ,REMOVE,6),0)||!drain(number,6))return 51;
 if(atomic_load(&overflow)||atomic_load(&foreign))return 52;
 printf("workloop-fd-complete nonce=%s deliveries=%u read-ready=1 dispatch-disabled=1 reenable=1 drained-quiet=1 write-ready=1 delete-quiet=1 conflict=%s arena=%s reuse=1\n",
  nonce,expect+1,second?"refused":"accepted",arena?"refused":"untouched");
 return 0;
}
