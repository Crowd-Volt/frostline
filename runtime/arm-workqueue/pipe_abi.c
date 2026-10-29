#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdint.h>
#include <unistd.h>
static void describe(const char *name,void *fn) {
  Dl_info i={0};int rc=dladdr(fn,&i);
  printf("pipe-abi-symbol name=%s address=%p image=%s base=%p symbol=%s rc=%d\n",name,fn,i.dli_fname?i.dli_fname:"?",i.dli_fbase,i.dli_sname?i.dli_sname:"?",rc);
  if(fn) {const uint32_t *p=fn;printf("pipe-abi-words name=%s",name);for(int n=0;n<20;n++)printf(" %08x",p[n]);puts("");}
}
int main(int argc,char **argv) {
 if(argc!=3)return 2;setbuf(stdout,NULL);
 int (*internal)(int *)=dlsym(RTLD_DEFAULT,"__pipe");
 describe("pipe",(void *)pipe);describe("__pipe",(void *)internal);
 int all=1;
 for(int n=0;n<2;n++) {
  int (*volatile fn)(int *)=n?pipe:internal;
  if(!fn){puts("pipe-abi-missing-internal");continue;}
  int fds[2]={-77,-88};errno=0;int rc=fn(fds),e=errno;
  int ok=rc==0 && fds[0]>2 && fds[1]>2 && fds[0]!=fds[1];
  printf("pipe-abi-result nonce=%s kind=%s rc=%d errno=%d read=%d write=%d ok=%d\n",argv[2],n?"public":"internal",rc,e,fds[0],fds[1],ok);all &= ok;
  for(int j=0;j<2;j++)if(fds[j]>2)close(fds[j]);
 }
 return all?0:1;
}
