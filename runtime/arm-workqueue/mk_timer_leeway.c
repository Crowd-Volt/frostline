/* Mach timers armed with leeway.
 * Measured on h83 (ca-fixture-20261101T000406Z-ade84c): during the genuine CA fixture's second
 * synchronous render, "Unimplemented mach trap (95)" was printed and the render completed with bytes
 * identical to the first pass (d8d8c8b3, old red/green instead of the committed blue/green). Trap 95 is
 * mk_timer_arm_leeway; Darling had no entry and returned KERN_FAILURE, so the timer was never armed.
 * Darwin reference (XNU osfmk/kern/mk_timer.c): mk_timer_arm_leeway_trap and mk_timer_arm_trap both
 * call mk_timer_arm_trap_internal; leeway lets delivery be up to mk_leeway late and MK_TIMER_CRITICAL
 * only raises the delivering thread call's priority.
 * Cases: a timer armed with leeway for a future deadline, with flags 0 and with MK_TIMER_CRITICAL,
 * returns KERN_SUCCESS and its expiry message arrives no earlier than the deadline and within 2 s; a
 * deadline already passed is delivered at once. */
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <stdio.h>
#include <unistd.h>
/* libsystem_kernel exports (<mach/mk_timer.h> is not in the iOS SDK). */
extern mach_port_name_t mk_timer_create(void);
extern kern_return_t mk_timer_destroy(mach_port_name_t);
extern kern_return_t mk_timer_arm_leeway(mach_port_name_t,uint64_t,uint64_t,uint64_t);
#define MK_TIMER_CRITICAL 1
static const char *nonce;
static mach_timebase_info_data_t tb;
static uint64_t ns_to_abs(uint64_t ns){return ns*tb.denom/tb.numer;}
static int fire(const char *name,uint64_t flags,int64_t delay_ns){
 mach_port_name_t t=mk_timer_create();
 if(!MACH_PORT_VALID(t)){printf("mk-timer-refusal nonce=%s case=%s step=create\n",nonce,name);return 1;}
 uint64_t now=mach_absolute_time(),deadline=delay_ns>0?now+ns_to_abs((uint64_t)delay_ns):now-ns_to_abs((uint64_t)-delay_ns);
 kern_return_t kr=mk_timer_arm_leeway(t,flags,deadline,ns_to_abs(1000000));
 if(kr!=KERN_SUCCESS){printf("mk-timer-refusal nonce=%s case=%s step=arm kr=%d\n",nonce,name,kr);return 2;}
 struct{mach_msg_header_t h;uint64_t body[8];mach_msg_trailer_t tr;}m;
 kr=mach_msg(&m.h,MACH_RCV_MSG|MACH_RCV_TIMEOUT,0,sizeof(m),t,2000,MACH_PORT_NULL);
 uint64_t at=mach_absolute_time();
 if(kr!=MACH_MSG_SUCCESS){printf("mk-timer-refusal nonce=%s case=%s step=receive kr=%#x\n",nonce,name,kr);return 3;}
 if(delay_ns>0&&at<deadline){printf("mk-timer-refusal nonce=%s case=%s step=early\n",nonce,name);return 4;}
 if(mk_timer_destroy(t)!=KERN_SUCCESS)return 5;
 printf("mk-timer-leeway nonce=%s case=%s armed=1 delivered=1\n",nonce,name);
 return 0;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);
 if(mach_timebase_info(&tb)!=KERN_SUCCESS||!tb.numer||!tb.denom)return 3;
 int r;
 if((r=fire("normal",0,20000000)))return 10+r;
 if((r=fire("critical",MK_TIMER_CRITICAL,20000000)))return 20+r;
 if((r=fire("past",0,-1000000)))return 30+r;
 printf("mk-timer-leeway-complete nonce=%s cases=3\n",nonce);
 return 0;
}
