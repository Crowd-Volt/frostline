/* Isolated discriminator: ordinary mk_timer_arm (Mach trap 93, already green)
 * versus mk_timer_arm_leeway (trap 95, currently dispatched to
 * __unknown_mach_syscall and returning KERN_FAILURE).
 *
 * Patterns the frozen timer.c executor (same preallocated-port create/arm/
 * receive/cancel/destroy shape). Bounded everywhere: finite deadlines, finite
 * receive timeouts, fixed iteration counts, no fabricated expiration event.
 * A weak binding lets the run distinguish "public symbol absent" from
 * "symbol present but trap unhandled" instead of failing the link.
 *
 * Exit 0 only when ordinary arm AND leeway (zero and nonzero) deliver without preceding
 * their real deadline, cancel reports a valid coalesced deadline and suppresses
 * delivery, and a destroyed port is refused. */
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <stdint.h>
#include <stdio.h>

extern mach_port_name_t mk_timer_create(void);
extern kern_return_t mk_timer_destroy(mach_port_name_t);
extern kern_return_t mk_timer_arm(mach_port_name_t,uint64_t);
extern kern_return_t mk_timer_cancel(mach_port_name_t,uint64_t*);
/* Public SPI; weak so an absent symbol is measured, not a link failure. */
extern kern_return_t mk_timer_arm_leeway(mach_port_name_t,uint64_t,uint64_t,uint64_t)
    __attribute__((weak_import));

#define MK_TIMER_NORMAL 0
#define MK_TIMER_CRITICAL 1
struct expire {mach_msg_header_t header;uint64_t unused[3];} __attribute__((packed,aligned(4)));

static int receive(mach_port_t port,unsigned timeout) {
 unsigned char bytes[1024]={0};mach_msg_return_t kr=mach_msg((void*)bytes,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(bytes),port,timeout,0);
 struct expire *m=(void*)bytes;
 if(kr)return kr==MACH_RCV_TIMED_OUT?1:2;
 return m->header.msgh_size==sizeof(*m) && m->header.msgh_id==0 && m->header.msgh_local_port==port && !m->header.msgh_remote_port && !m->unused[0] && !m->unused[1] && !m->unused[2]?0:3;
}

int main(int argc,char **argv) {
 if(argc!=3)return 2;
 setbuf(stdout,NULL);
 const char *nonce=argv[2];
 int have = mk_timer_arm_leeway != 0;
 printf("leeway-enter nonce=%s symbol=%s\n",nonce,have?"present":"absent");

 mach_port_t port=mk_timer_create();
 printf("leeway-create nonce=%s port=%u\n",nonce,port);
 if(!port)return 3;
 mach_timebase_info_data_t tb;if(mach_timebase_info(&tb)||!tb.numer||!tb.denom)return 4;
 /* 20 ms deadlines, 5 ms leeway, expressed in host mach ticks. */
 uint64_t ticks=(uint64_t)(((__uint128_t)20000000*tb.denom)/tb.numer);
 uint64_t leeway=(uint64_t)(((__uint128_t)5000000*tb.denom)/tb.numer);

 /* A: reference path already known green (trap 93). */
 uint64_t da=mach_absolute_time()+ticks;
 kern_return_t ka=mk_timer_arm(port,da);
 int ga=receive(port,1000);uint64_t aa=mach_absolute_time();
 int a_ok = (ka==KERN_SUCCESS)&&(ga==0)&&(aa>=da);
 printf("leeway-arm93 nonce=%s kr=%d delivered=%d ontime=%d\n",nonce,(int)ka,ga==0,(ga==0&&aa>=da));

 /* B0: trap 95 with MK_TIMER_NORMAL and zero leeway (leeway is a no-op here). */
 uint64_t kr_b0=(kern_return_t)-1;int g0=1;int b0_ok=0;
 if(have){
  uint64_t db=mach_absolute_time()+ticks;
  kr_b0=mk_timer_arm_leeway(port,MK_TIMER_NORMAL,db,0);
  g0=receive(port,1000);uint64_t ab=mach_absolute_time();
  b0_ok=(kr_b0==KERN_SUCCESS)&&(g0==0)&&(ab>=db);
  printf("leeway-arm95-normal nonce=%s kr=%d delivered=%d ontime=%d\n",nonce,(int)kr_b0,g0==0,(g0==0&&ab>=db));
 }else{
  printf("leeway-arm95-normal nonce=%s kr=skip delivered=0 ontime=0\n",nonce);
 }

 /* B1: trap 95 with MK_TIMER_CRITICAL and nonzero leeway. */
 uint64_t kr_b1=(kern_return_t)-1;int g1=1;int b1_ok=0;long long late=-1;
 if(have){
  uint64_t dc=mach_absolute_time()+ticks;
  kr_b1=mk_timer_arm_leeway(port,MK_TIMER_CRITICAL,dc,leeway);
  g1=receive(port,1000);uint64_t ac=mach_absolute_time();
  if(g1==0)late=(long long)(ac>=dc?(ac-dc):-1);
  b1_ok=(kr_b1==KERN_SUCCESS)&&(g1==0)&&(ac>=dc);
  printf("leeway-arm95-leeway nonce=%s flags=critical kr=%d delivered=%d ontime=%d late_ticks=%lld leeway_ticks=%llu\n",
         nonce,(int)kr_b1,g1==0,(g1==0&&ac>=dc),late,(unsigned long long)leeway);
 }else{
  printf("leeway-arm95-leeway nonce=%s flags=critical kr=skip delivered=0 ontime=0 late_ticks=-1 leeway_ticks=%llu\n",nonce,(unsigned long long)leeway);
 }

 /* C: XNU cancellation reports the hard/coalesced deadline, not the
  * requested soft deadline: hard = saturating_add(soft,max(slop,leeway)).
  * Check the observable lower bound and wait past the REPORTED hard deadline.
  * Coalescing policy is dynamic; do not invent an exact platform slop here.
  * A deadline beyond this finite 3 s observation budget is explicitly unpassed. */
 int c_ok=0;
 if(have && kr_b1==KERN_SUCCESS){
  uint64_t dcancel=mach_absolute_time()+ticks*50,remaining=0;
  kern_return_t kc=mk_timer_arm_leeway(port,MK_TIMER_CRITICAL,dcancel,leeway);
  kern_return_t kx=(kc==KERN_SUCCESS)?mk_timer_cancel(port,&remaining):kc;
  uint64_t before=mach_absolute_time(),observed=before;
  int covers=(remaining>=dcancel && remaining-dcancel>=leeway);
  uint64_t slop=remaining>=dcancel?remaining-dcancel:0;
  uint64_t delay=remaining>before?remaining-before:0;
  int bounded=(kc==KERN_SUCCESS && kx==KERN_SUCCESS && covers && delay<=ticks*150);
  int g2=-1;
  if(bounded){
   __uint128_t ns=((__uint128_t)delay*tb.numer+tb.denom-1)/tb.denom;
   unsigned wait_ms=(unsigned)((ns+999999)/1000000)+50;
   g2=receive(port,wait_ms);observed=mach_absolute_time();
  }
  int checked_past_deadline=bounded && observed>=remaining;
  c_ok=(kc==KERN_SUCCESS)&&(kx==KERN_SUCCESS)&&covers&&(g2==1)&&checked_past_deadline;
  printf("leeway-cancel nonce=%s arm_kr=%d cancel_kr=%d requested=%llu remaining=%llu leeway=%llu slop_ticks=%llu remaining_covers_leeway=%d no_delivery=%d checked_past_deadline=%d observation_clock=%llu bounded_observation=%d\n",
         nonce,(int)kc,(int)kx,(unsigned long long)dcancel,(unsigned long long)remaining,
         (unsigned long long)leeway,(unsigned long long)slop,covers,g2==1,checked_past_deadline,
         (unsigned long long)observed,bounded);
 }else{
  printf("leeway-cancel nonce=%s arm_kr=skip cancel_kr=skip requested=0 remaining=0 leeway=0 slop_ticks=0 remaining_covers_leeway=0 no_delivery=0 checked_past_deadline=0 observation_clock=0 bounded_observation=0\n",nonce);
 }

 /* D: a destroyed timer port must refuse a leeway arm. */
 kern_return_t kd=KERN_SUCCESS,ko=mk_timer_destroy(port);
 if(ko==KERN_SUCCESS && have)kd=mk_timer_arm_leeway(port,MK_TIMER_NORMAL,mach_absolute_time()+ticks,0);
 int d_ok=(ko==KERN_SUCCESS)&&(have?kd!=KERN_SUCCESS:1);
 printf("leeway-destroy nonce=%s destroy_kr=%d refuse_arm=%d\n",nonce,(int)ko,(have?(kd!=KERN_SUCCESS):1));

 int green = have && a_ok && b0_ok && b1_ok && c_ok && d_ok;
 printf("leeway-complete nonce=%s symbol=%s arm93=%d arm95_normal=%d arm95_leeway=%d cancel=%d refuse=%d green=%d\n",
        nonce,have?"present":"absent",a_ok,b0_ok,b1_ok,c_ok,d_ok,green);
 return green?0:8;
}
