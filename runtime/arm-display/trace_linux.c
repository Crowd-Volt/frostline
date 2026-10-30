/* Owned Linux ancestor observer. Never writes a tracee's memory or registers.
 * Signals are forwarded unchanged until the first actual SIGTRAP snapshot.
 * Then it stops this diagnostic; a finite deadline also applies. No UI pass.
 */
#define _GNU_SOURCE
#include <sys/ptrace.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <sys/stat.h>
#include <dirent.h>
#include <elf.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
static double now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec/1e9;}
static int write_all(int fd,const void *bytes,size_t length){const unsigned char *p=bytes;while(length){ssize_t n=write(fd,p,length);if(n<0&&errno==EINTR)continue;if(n<=0)return -1;p+=n;length-=n;}return 0;}
static int snapshot(const char *out,pid_t tid,pid_t app,unsigned stops){
 uint64_t r[34]={0};struct iovec v={r,sizeof(r)};
 if(ptrace(PTRACE_GETREGSET,tid,(void*)(uintptr_t)NT_PRSTATUS,&v)<0||v.iov_len!=sizeof(r))return -1;
 char name[4096];snprintf(name,sizeof(name),"%s/trap.json",out);FILE *f=fopen(name,"wx");if(!f)return -1;
 fprintf(f,"{\"kind\":\"actual-Linux-SIGTRAP-register-snapshot\",\"tid\":%d,\"app_pid\":%d,\"stops\":%u,\"regs\":[",tid,app,stops);
 for(unsigned i=0;i<34;i++)fprintf(f,"%s%llu",i?",":"",(unsigned long long)r[i]);
 fprintf(f,"],\"frames\":[");
 uint64_t fp=r[29];unsigned frames=0;
 while(fp && !(fp&15) && frames<48){uint64_t pair[2];struct iovec a={pair,sizeof(pair)},b={(void*)(uintptr_t)fp,sizeof(pair)};if(process_vm_readv(tid,&a,1,&b,1,0)!=sizeof(pair))break;fprintf(f,"%s{\"fp\":%llu,\"lr\":%llu}",frames?",":"",(unsigned long long)fp,(unsigned long long)pair[1]);frames++;if(pair[0]<=fp)break;fp=pair[0];}
 fprintf(f,"],\"ui_passed\":false,\"stopped_after_trap\":true}\n");fclose(f);
 unsigned char stack[8192];struct iovec local={stack,sizeof(stack)},remote={(void*)(uintptr_t)r[31],sizeof(stack)};ssize_t n=process_vm_readv(tid,&local,1,&remote,1,0);
 if(n>0){snprintf(name,sizeof(name),"%s/trap-stack.bin",out);int fd=open(name,O_WRONLY|O_CREAT|O_EXCL,0600);if(fd<0||write_all(fd,stack,n)<0)return -1;close(fd);}
 snprintf(name,sizeof(name),"/proc/%d/maps",app);int src=open(name,O_RDONLY);snprintf(name,sizeof(name),"%s/trap-maps.txt",out);int dst=open(name,O_WRONLY|O_CREAT|O_EXCL,0600);
 if(src<0||dst<0)return -1;
 char buf[8192];while((n=read(src,buf,sizeof(buf)))>0)if(write_all(dst,buf,n)<0)return -1;close(src);close(dst);
 return 0;
}
int main(int argc,char **argv){
 if(argc<5)return 2;
 const char *out=argv[1],*pidfile=argv[2];double start=now();pid_t root=fork();
 if(root<0)return 3;
 if(root==0){setpgid(0,0);execvp(argv[3],argv+3);_exit(127);}
 pid_t app=0;unsigned attached=0,stops=0;int status=0,result=4,root_reaped=0;
 while(now()-start<85){
  if(!app){FILE *f=fopen(pidfile,"r");if(f){int p=0;if(fscanf(f,"%d",&p)==1&&p>0)app=p;fclose(f);}
   if(app){char path[128],line[512];snprintf(path,sizeof(path),"/proc/%d/status",app);FILE *f=fopen(path,"r");int parent=0;if(!f)goto done;while(fgets(line,sizeof(line),f))if(sscanf(line,"PPid: %d",&parent)==1)break;fclose(f);if(parent!=root){result=5;goto done;}
    snprintf(path,sizeof(path),"/proc/%d/task",app);DIR *dir=opendir(path);if(!dir)goto done;struct dirent *entry;
    while((entry=readdir(dir))){char *end;long t=strtol(entry->d_name,&end,10);if(*end||t<=0)continue;
     if(ptrace(PTRACE_SEIZE,(pid_t)t,NULL,(void*)(uintptr_t)(PTRACE_O_TRACECLONE|PTRACE_O_EXITKILL))==0)attached++;
     else if(errno!=ESRCH){closedir(dir);result=6;goto done;}
    }closedir(dir);
   }
  }
  pid_t got=waitpid(-1,&status,__WALL|WNOHANG);
  if(got<0){if(errno==EINTR)continue;if(errno==ECHILD){result=7;break;}result=8;break;}
  if(got==0){usleep(100);continue;}
  if(got==root&&(WIFEXITED(status)||WIFSIGNALED(status))){root_reaped=1;result=9;break;}
  if(!WIFSTOPPED(status))continue;
  stops++;unsigned event=(unsigned)status>>16;int sig=WSTOPSIG(status);
  if(event==PTRACE_EVENT_CLONE){unsigned long child=0;if(ptrace(PTRACE_GETEVENTMSG,got,NULL,&child)==0)attached++;}
  if(event==0&&sig==SIGTRAP){result=snapshot(out,got,app,stops)==0?0:10;goto done;}
  int forward=event?0:sig;
  if(ptrace(PTRACE_CONT,got,NULL,(void*)(uintptr_t)forward)<0&&errno!=ESRCH){result=11;break;}
 }
 done:
 kill(-root,SIGKILL);if(app>0)kill(app,SIGKILL);
 /* Reap all owned tracees: exit-kill is an additional backstop, not a pass. */
 for(unsigned i=0;i<10000;i++){pid_t p=waitpid(-1,&status,__WALL|WNOHANG);if(p<0&&errno==ECHILD)break;if(p==root)root_reaped=1;if(p>0&&WIFSTOPPED(status))ptrace(PTRACE_CONT,p,NULL,(void*)(uintptr_t)SIGKILL);if(!p)usleep(100);}
 fprintf(stderr,"linux-ancestor-observer result=%d app=%d attached=%u stops=%u seconds=%.3f root_reaped=%d\n",result,app,attached,stops,now()-start,root_reaped);
 return result;
}
