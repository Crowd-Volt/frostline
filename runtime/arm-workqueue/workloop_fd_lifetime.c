/* Genuine workloop descriptor lifetime and simultaneous readiness, using the
 * app's measured registration shape (kevent_id 0x403, EV_ADD|EV_ENABLE|
 * EV_DISPATCH|EV_UDATA_SPECIFIC|EV_VANISHED). Darwin is the reference:
 * EVFILT_READ and EVFILT_WRITE on one socket are independent notes; write data
 * is the space remaining in the send buffer, so bytes left unread by the peer
 * reduce it; close() detaches a live note (knote_fdclose), so nothing is
 * delivered for it afterwards, the reused number accepts a fresh registration
 * and deleting the old udata reports ENOENT. EV_VANISHED delivery for a client
 * that closes before cancelling is not exercised. No UI/network claim. */
#include <errno.h>
#include <fcntl.h>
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
enum {UDATA_SPECIFIC=0x100,VANISHED=0x200,APP_FLAGS=EV_ADD|EV_ENABLE|EV_DISPATCH|UDATA_SPECIFIC|VANISHED,
      REENABLE=EV_ENABLE|EV_DISPATCH|UDATA_SPECIFIC,REMOVE=EV_DELETE|UDATA_SPECIFIC,APP_QOS=(int32_t)0x840008ff,
      LOOP_FLAGS=0x403,RECORDS=32,FILL=4096};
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
  printf("workloop-fd-lifetime-delivery nonce=%s index=%u ident=%llu filter=%d flags=%x udata=%llx data=%lld\n",nonce,slot,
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
static int change(const char *name,struct event e){
 struct event out[16]={{0}},saved=e;errno=0;
 int n=kevent_id(loop,&e,1,out,16,NULL,NULL,LOOP_FLAGS);int result=errno;
 printf("workloop-fd-lifetime-change nonce=%s case=%s filter=%d flags=%x udata=%llx n=%d errno=%d event_error=%lld\n",nonce,name,
  e.filter,e.flags,(unsigned long long)e.udata,n,result,n>0?(long long)out[0].data:0);
 if(memcmp(&e,&saved,sizeof(e)))return -1;
 if(n==0)return 0;
 if(n==1&&(out[0].flags&EV_ERROR)&&out[0].data>0&&out[0].ident==e.ident&&out[0].filter==e.filter&&
    out[0].udata==e.udata&&out[0].flags==(e.flags|EV_ERROR))return (int)out[0].data;
 return -1;
}
static int wait_records(unsigned count){for(unsigned i=0;i<2000&&atomic_load(&recorded)<count;i++)usleep(1000);return atomic_load(&recorded)==count;}
static int quiet(unsigned count){usleep(300000);return atomic_load(&recorded)==count;}
static int find(unsigned from,unsigned to,int fd,int16_t filter,uint64_t tag){
 int found=-1;for(unsigned i=from;i<to;i++){struct record r=records[i];
  if(r.ident==(uint64_t)fd&&r.filter==filter&&r.udata==(token|tag)&&!(r.flags&(EV_ERROR|EV_EOF))){if(found>=0)return -2;found=(int)i;}}
 return found;
}
static int pair(int sv[2]){
 if(socketpair(AF_UNIX,SOCK_STREAM,0,sv))return 0;
 for(int i=0;i<2;i++)if(fcntl(sv[i],F_SETFL,fcntl(sv[i],F_GETFL)|O_NONBLOCK))return 0;
 return 1;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(40);signal(SIGPIPE,SIG_IGN);
 token=strtoull(nonce,NULL,16)&~0xffULL;loop=(token>>8)|0x300000000ULL;
 struct config cfg={.version=2,.kevent_cb=wrong_k,.workloop_cb=delivered,.workq_cb=wrong_q};if(pthread_workqueue_setup(&cfg,sizeof(cfg)))return 3;
 int sv[2];if(!pair(sv))return 4;
 /* Both filters armed together on one descriptor, each with its own udata. */
 if(write(sv[1],"genuine",7)!=7)return 5;
 if(change("read-register",note(sv[0],EVFILT_READ,APP_FLAGS,1))||change("write-register",note(sv[0],EVFILT_WRITE,APP_FLAGS,2)))return 20;
 if(!wait_records(2)||!quiet(2))return 21;
 int r=find(0,2,sv[0],EVFILT_READ,1),w=find(0,2,sv[0],EVFILT_WRITE,2);
 if(r<0||w<0||records[r].data!=7||records[w].data<=FILL)return 22;
 int64_t space=records[w].data;
 /* Bytes left unread by the peer reduce the remaining send space. */
 char fill[FILL];memset(fill,'x',sizeof(fill));
 if(write(sv[0],fill,sizeof(fill))!=(ssize_t)sizeof(fill))return 23;
 if(change("write-reenable-after-fill",note(sv[0],EVFILT_WRITE,REENABLE,2)))return 24;
 if(!wait_records(3)||!quiet(3))return 25;
 int w2=find(2,3,sv[0],EVFILT_WRITE,2);
 if(w2<0||records[w2].data<=0||records[w2].data>space-FILL)return 26;
 printf("workloop-fd-lifetime-space nonce=%s before=%lld after=%lld unread=%d\n",nonce,(long long)space,(long long)records[w2].data,FILL);
 if(change("read-delete",note(sv[0],EVFILT_READ,REMOVE,1))||change("write-delete",note(sv[0],EVFILT_WRITE,REMOVE,2)))return 27;
 if(close(sv[0])||close(sv[1]))return 28;
 /* close() with a live registration detaches it: no delivery afterwards. */
 int old[2];if(!pair(old))return 29;
 if(change("closing-register",note(old[0],EVFILT_READ,APP_FLAGS,3)))return 30;
 int number=old[0];
 if(close(old[0]))return 31;
 if(write(old[1],"late",4)>=0||!quiet(3))return 32;
 if(close(old[1]))return 33;
 /* The same number on a new socket is a fresh registration. */
 int fresh[2];if(!pair(fresh))return 34;
 if(fresh[0]!=number){printf("workloop-fd-lifetime-number nonce=%s expected=%d actual=%d\n",nonce,number,fresh[0]);return 35;}
 if(write(fresh[1],"reused",6)!=6)return 36;
 if(change("reuse-register",note(number,EVFILT_READ,APP_FLAGS,4)))return 37;
 if(!wait_records(4)||!quiet(4))return 38;
 int u=find(3,4,number,EVFILT_READ,4);
 if(u<0||records[u].data!=6||find(0,4,number,EVFILT_READ,3)!=-1)return 39;
 if(change("reuse-delete",note(number,EVFILT_READ,REMOVE,4)))return 40;
 if(change("closed-udata-delete",note(number,EVFILT_READ,REMOVE,3))!=ENOENT)return 41;
 if(close(fresh[0])||close(fresh[1]))return 42;
 if(atomic_load(&overflow)||atomic_load(&foreign))return 43;
 printf("workloop-fd-lifetime-complete nonce=%s deliveries=4 simultaneous=1 write-space-reduced=1 closed-quiet=1 reuse-fresh=1 closed-delete-enoent=1\n",nonce);
 return 0;
}
