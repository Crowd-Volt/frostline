#include <arm_neon.h>
#include <libkern/OSCacheControl.h>
static __attribute__((naked)) void *cv18_fill(void *b,int c,size_t n) {
    __asm__ volatile(
        "dup v0.16b, w1\n"
        "mov x8, x0\n"
        "cmp x2, #64\n"
        "b.lo 2f\n"
        "1: stp q0, q0, [x8]\n"
        "stp q0, q0, [x8, #32]\n"
        "add x8, x8, #64\n"
        "sub x2, x2, #64\n"
        "cmp x2, #64\n"
        "b.hs 1b\n"
        "2: cmp x2, #16\n"
        "b.lo 4f\n"
        "3: str q0, [x8], #16\n"
        "sub x2, x2, #16\n"
        "cmp x2, #16\n"
        "b.hs 3b\n"
        "4: cbz x2, 6f\n"
        "5: strb w1, [x8], #1\n"
        "subs x2, x2, #1\n"
        "b.ne 5b\n"
        "6: ret\n");
}
static void cv18_zero(void *p,size_t n){cv18_fill(p,0,n);}
static void cv18_pattern(void *b,const void *pattern,size_t n,size_t k){
    unsigned char *p=b;const unsigned char *s=pattern;
    uintptr_t d=(uintptr_t)p,a=(uintptr_t)s;
    if(n<k || (a>=d && a-d<n) || (d>a && d-a<k)){
        while(n>=k){memmove(p,s,k);p+=k;n-=k;}
        if(n)memmove(p,s,n);return;
    }
    unsigned char seed[16];for(size_t i=0;i<16;i++)seed[i]=s[i%k];
    uint8x16_t v=vld1q_u8(seed);
    while(n>=64){vst1q_u8(p,v);vst1q_u8(p+16,v);vst1q_u8(p+32,v);vst1q_u8(p+48,v);p+=64;n-=64;}
    while(n>=16){vst1q_u8(p,v);p+=16;n-=16;}
    for(size_t i=0;i<n;i++)*(volatile unsigned char *)(p+i)=seed[i];
}
static void cv18_pattern4(void*p,const void*s,size_t n){cv18_pattern(p,s,n,4);}
static void cv18_pattern8(void*p,const void*s,size_t n){cv18_pattern(p,s,n,8);}
static void cv18_pattern16(void*p,const void*s,size_t n){cv18_pattern(p,s,n,16);}
static BOOL cv18_patch(void *entry,void *island,const unsigned char expected[16]){
    if(!entry || memcmp(entry,expected,16))return NO;
    intptr_t delta=(intptr_t)island-(intptr_t)entry;
    if((delta&3) || delta<-(1ll<<27) || delta>=(1ll<<27))return NO;
    uintptr_t page=(uintptr_t)entry&~((uintptr_t)getpagesize()-1);
    if(mprotect((void *)page,getpagesize(),PROT_READ|PROT_WRITE|PROT_EXEC))return NO;
    uint32_t branch=0x14000000|((uint32_t)(delta>>2)&0x03ffffff);
    __atomic_store_n((uint32_t *)entry,branch,__ATOMIC_RELEASE);
    sys_icache_invalidate(entry,4);
    return !mprotect((void *)page,getpagesize(),PROT_READ|PROT_EXEC);
}
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_TEXT("sw-fill.memset", "/usr/lib/system/libsystem_platform.dylib", 0xa7a8, 0xa7a8, 16);
DH_CACHE_TEXT("sw-fill.bzero", "/usr/lib/system/libsystem_platform.dylib", 0xa7e8, 0xa7e8, 16);
DH_CACHE_TEXT("sw-fill.memset-pattern4", "/usr/lib/system/libsystem_platform.dylib", 0xaf48, 0xaf48, 16);
DH_CACHE_TEXT("sw-fill.memset-pattern8", "/usr/lib/system/libsystem_platform.dylib", 0xafc4, 0xafc4, 16);
DH_CACHE_TEXT("sw-fill.memset-pattern16", "/usr/lib/system/libsystem_platform.dylib", 0xb040, 0xb040, 16);
DH_CACHE_ISLAND("sw-fill", "/usr/lib/system/libsystem_platform.dylib", 0xa7a8, 80, 0xa7a8, 0xa7e8, 0xaf48, 0xafc4, 0xb040);   /* one 16-byte island per hook, one block */
/* a hook whose image, offset or entry bytes are not the pinned ones: one loud line, and CV18_REFUSED (not an errno, so it
 * cannot read like another pin's EACCES in genuine-ca-startup rc=) */
#define CV18_REFUSED 1018
static int cv18_refused(const char *name,uintptr_t want_at,uintptr_t at,const unsigned char want[16],const void *got){
    char w[33],g[33]="-";for(int k=0;k<16;k++)snprintf(w+2*k,3,"%02x",want[k]);
    if(got)for(int k=0;k<16;k++)snprintf(g+2*k,3,"%02x",((const unsigned char *)got)[k]);
    fprintf(stderr,"cv18-sw-fill refused hook=%s offset=+0x%lx at=+0x%lx want=%s got=%s rc=%d\n",name,(unsigned long)want_at,
        (unsigned long)at,w,g,CV18_REFUSED);
    return CV18_REFUSED;
}
static int cv18_install_fill(void){
    const char *mode=getenv("FROSTLINE_SW_FILL");if(!mode)return 0;int m=atoi(mode);if(m<1 || m>2)return EINVAL;
    struct {const char *name;uintptr_t offset;void *fn;unsigned char bytes[16];int group;} hooks[]={
        {"_platform_memset",0xa7a8,cv18_fill,{0xff,0xc3,0x0,0xd1,0xf4,0x4f,0x1,0xa9,0xfd,0x7b,0x2,0xa9,0xfd,0x83,0x0,0x91},1},
        {"_platform_bzero",0xa7e8,cv18_zero,{0xff,0x83,0x0,0xd1,0xfd,0x7b,0x1,0xa9,0xfd,0x43,0x0,0x91,0xe2,0x3,0x1,0xaa},1},
        {"_platform_memset_pattern4",0xaf48,cv18_pattern4,{0xf6,0x57,0xbd,0xa9,0xf4,0x4f,0x1,0xa9,0xfd,0x7b,0x2,0xa9,0xfd,0x83,0x0,0x91},2},
        {"_platform_memset_pattern8",0xafc4,cv18_pattern8,{0xf6,0x57,0xbd,0xa9,0xf4,0x4f,0x1,0xa9,0xfd,0x7b,0x2,0xa9,0xfd,0x83,0x0,0x91},2},
        {"_platform_memset_pattern16",0xb040,cv18_pattern16,{0xf6,0x57,0xbd,0xa9,0xf4,0x4f,0x1,0xa9,0xfd,0x7b,0x2,0xa9,0xfd,0x83,0x0,0x91},2}
    };
    const size_t count=sizeof(hooks)/sizeof(hooks[0]);void *entries[5]={0};uintptr_t base=0;
    for(unsigned i=0;i<count;i++){
        if(hooks[i].group>m)continue;
        entries[i]=dlsym(RTLD_DEFAULT,hooks[i].name);Dl_info di={0};
        /* layer 3 12-12: the hook's own offset and 16 entry bytes are the pin (the bytes about to be patched are the bytes
         * expected); libsystem_platform is the kit's own build, so its whole-file hash is not one (a public core's has its
         * own UUID and build paths, the same code) */
        if(!entries[i] || !dladdr(entries[i],&di) || (base && base!=(uintptr_t)di.dli_fbase))return cv18_refused(hooks[i].name,hooks[i].offset,0,hooks[i].bytes,NULL);
        uintptr_t at=(uintptr_t)entries[i]-(uintptr_t)di.dli_fbase;
        if(at!=hooks[i].offset || memcmp(entries[i],hooks[i].bytes,16))return cv18_refused(hooks[i].name,hooks[i].offset,at,hooks[i].bytes,entries[i]);
        base=(uintptr_t)di.dli_fbase;
    }
    /* lab 2 t176: one 16-byte island per hook; dh_island = the former mmap placement for an uncached libsystem_platform, the
     * nearest cache slack for a cached one (libsystem_platform has none: MEASURED 23F77, its neighbours do) */
    uint32_t code[5][4];memset(code,0,sizeof(code));uintptr_t lo=UINTPTR_MAX,hi=0;
    for(unsigned i=0;i<count;i++)if(entries[i]){
        code[i][0]=0x58000050;code[i][1]=0xd61f0200;memcpy(&code[i][2],&hooks[i].fn,8);
        if((uintptr_t)entries[i]<lo)lo=(uintptr_t)entries[i];
        if((uintptr_t)entries[i]>hi)hi=(uintptr_t)entries[i];
    }
    char why[120];void *islands=dh_island((const void *)base,lo,hi,0,8,code,count*16,why,sizeof(why));
    if(!islands){fprintf(stderr,"cv18-sw-fill refused: %s\n",why);return ENOMEM;}
    for(unsigned i=0;i<count;i++)if(entries[i] &&
        !cv18_patch(entries[i],(unsigned char *)islands+i*16,hooks[i].bytes))return EPROTO;
    fprintf(stderr,"MEASURED cv18-sw-fill installed mode=%d provider=%d\n",m,getpid());return 0;
}
