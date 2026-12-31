#import <Foundation/Foundation.h>
#include <CommonCrypto/CommonDigest.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <libkern/OSCacheControl.h>
#include <dlfcn.h>
#include <sys/mman.h>
#include <pthread.h>
#include <stdint.h>
#include <string.h>
#include <stdio.h>
#include <unistd.h>
extern const unsigned char cv19_tls_blob[],cv19_tls_end[],cv19_tls_back[],cv19_tls_fn[];
static BOOL digest_matches(const char *path,const char *wanted){
 NSData *d=[NSData dataWithContentsOfFile:@(path)];if(!d)d=[NSData dataWithContentsOfFile:[@"/Volumes/SystemRoot" stringByAppendingString:@(path)]];
 if(!d || d.length>UINT32_MAX)return NO;unsigned char h[32];CC_SHA256(d.bytes,(CC_LONG)d.length,h);char hex[65];for(int i=0;i<32;i++)snprintf(hex+2*i,3,"%02x",h[i]);return !strcmp(hex,wanted);
}
/* The place of __tlv_get_addr's first word in the libdyld of each iOS (canon/darling/tpidrro-pins, role tlv_get_addr). 26.5's libdyld is a
   file and is known by its digest too. iOS 27's is only in the runtime's own library cache: there the UUID of the mapped image and the
   words below say which it is, as they do for mldr (tpidrro.c find_cached). Without this every read of a thread's own variable is a
   fault: MEASURED on 27.2, a Flutter app's main thread spent 87 of 100 in the kernel and its first window came after 40 s, not 1. */
static const struct build {const char *name,*sha256;unsigned char uuid[16];uint32_t first;} builds[]={
 {"23F77","4acd7af11b89c041c64e0af76ac33757f2e424be97868fb12c510bd85fb28674",
  {0x2b,0x75,0x68,0xe6,0x5e,0xee,0x33,0xe0,0xb4,0x71,0x2f,0xda,0xae,0x4f,0xf4,0x48},0x15668},
 {"24B8117",NULL,{0x02,0xe7,0x99,0x05,0x4b,0x4a,0x3a,0xc0,0x81,0x76,0xec,0x76,0x21,0x94,0x70,0x44},0x2b08},
 {"24B91016s",NULL,{0xff,0xca,0x81,0x37,0xe2,0xf1,0x39,0xf2,0x9a,0x89,0x53,0x6f,0x96,0x59,0x00,0x13},0x2b08},   /* the folding iPhone's 27.2 */
 {"24C64",NULL,{0x41,0xc8,0x7f,0xb4,0xd4,0xb4,0x3f,0x18,0xaf,0xe4,0x7a,0xca,0x9e,0xe3,0x69,0xd5},0x2b08},
};
static const struct build *build_of(const struct mach_header_64 *mh){
 const struct load_command *lc=(const void*)(mh+1);
 for(uint32_t i=0;mh->magic==MH_MAGIC_64&&i<mh->ncmds;i++,lc=(const void*)((const char*)lc+lc->cmdsize))
  if(lc->cmd==LC_UUID)for(size_t k=0;k<sizeof(builds)/sizeof(*builds);k++)if(!memcmp(((const struct uuid_command*)lc)->uuid,builds[k].uuid,16))return &builds[k];
 return NULL;
}
struct desc {void *fn;uint32_t key,offset;};
static void*(*tlv)(struct desc*);
static pthread_key_t testkey;
static unsigned bad;
static void *check_thread(void *arg){
 unsigned char bytes[48];pthread_setspecific(testkey,bytes);struct desc d={0,(uint32_t)testkey,13};
 if(tlv(&d)!=bytes+13)__atomic_fetch_add(&bad,1,__ATOMIC_RELAXED);
 pthread_setspecific(testkey,NULL);return NULL;
}
__attribute__((constructor)) static void install_tls(void){
 const char *path=NULL;uintptr_t base=0;
 for(uint32_t i=0;i<_dyld_image_count();i++){const char *p=_dyld_get_image_name(i);if(p&&strstr(p,"/usr/lib/system/libdyld.dylib")){path=p;base=(uintptr_t)_dyld_get_image_header(i);break;}}
 const struct build *b=base?build_of((const struct mach_header_64*)base):NULL;
 if(!b || (b->sha256&&!digest_matches(path,b->sha256))){fprintf(stderr,"MEASURED cv19-tls refused image\n");return;}
 uint32_t expected[]={0xb9400810,0xd53bd071,0x927df231,0xf8707a31,0xb4000091};
 if(memcmp((void*)(base+b->first),expected,sizeof(expected))){fprintf(stderr,"MEASURED cv19-tls refused instruction seam\n");return;}
 void *get=dlsym(RTLD_DEFAULT,"pthread_getspecific");Dl_info di={0};
 if(!get||!dladdr(get,&di)||(uintptr_t)get-(uintptr_t)di.dli_fbase!=0xd1e4){fprintf(stderr,"MEASURED cv19-tls refused pthread ABI\n");return;}
 size_t page=getpagesize(),len=cv19_tls_end-cv19_tls_blob;void *island=MAP_FAILED;uintptr_t entry=base+b->first+4;
 /* lab 3 0247: the island must be within a B branch (+-128 MiB) of the site. Above libdyld is enough for a libdyld loaded on its
    own, but a libdyld inside the dyld shared cache has the rest of the cache above it, so every hint there was refused and each
    __tlv_get_addr took the TPIDRRO fault path. Try 4 MiB steps above (as before), then 1 MiB steps on both sides, out to 120 MiB. */
 for(int i=1;i<=16&&island==MAP_FAILED;i++){
  void *v=mmap((void*)(base+(uintptr_t)i*0x400000),page,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);if(v==MAP_FAILED)continue;
  intptr_t delta=(intptr_t)v-(intptr_t)entry;
  if(delta>-(1ll<<27)&&delta<(1ll<<27)){island=v;break;}munmap(v,page);
 }
 for(int i=1;i<=120&&island==MAP_FAILED;i++)for(int s=-1;s<=1;s+=2){
  uintptr_t hint=(entry&~(uintptr_t)0xfffff)+(uintptr_t)((intptr_t)s*i*0x100000);
  void *v=mmap((void*)hint,page,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0);if(v==MAP_FAILED)continue;
  intptr_t delta=(intptr_t)v-(intptr_t)entry;
  if(delta>-(1ll<<27)+(intptr_t)page&&delta<(1ll<<27)-(intptr_t)page){island=v;break;}munmap(v,page);
 }
 if(island==MAP_FAILED){fprintf(stderr,"MEASURED cv19-tls refused nearby allocation\n");return;}
 memcpy(island,cv19_tls_blob,len);memcpy((unsigned char*)island+(cv19_tls_fn-cv19_tls_blob),&get,8);
 uint32_t *back=(void*)((unsigned char*)island+(cv19_tls_back-cv19_tls_blob));intptr_t bd=(intptr_t)(base+b->first+16)-(intptr_t)back;*back=0x14000000|((uint32_t)(bd>>2)&0x3ffffff);
 sys_icache_invalidate(island,len);if(mprotect(island,page,PROT_READ|PROT_EXEC)){munmap(island,page);return;}
 uintptr_t codepage=entry&~(page-1);if(mprotect((void*)codepage,page,PROT_READ|PROT_WRITE|PROT_EXEC))return;
 uint32_t branch=0x14000000|((uint32_t)(((intptr_t)island-(intptr_t)entry)>>2)&0x3ffffff);
 __atomic_store_n((uint32_t*)entry,branch,__ATOMIC_RELEASE);sys_icache_invalidate((void*)entry,4);mprotect((void*)codepage,page,PROT_READ|PROT_EXEC);
 tlv=(void*)(base+b->first);if(!pthread_key_create(&testkey,NULL)){check_thread(NULL);pthread_t t;for(int i=0;i<4;i++){if(pthread_create(&t,NULL,check_thread,NULL)==0)pthread_join(t,NULL);else bad++;}pthread_key_delete(testkey);}else bad++;
 fprintf(stderr,"MEASURED cv19-tls installed build=%s site=%p island=%p key-path=pthread_getspecific tests=5 failures=%u unchanged_slow_path=1\n",b->name,(void*)entry,island,bad);
}
