#ifndef LINUX_DISPLAY_BOOTSTRAP_EVIDENCE_H
#define LINUX_DISPLAY_BOOTSTRAP_EVIDENCE_H
/* Plain POSIX C, no Mach: tests/test_bootstrap_evidence.py builds it with the host cc under AddressSanitizer. */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* Raw bootstrap request evidence (diagnostic storage only; nothing reads the files back in production).
 *
 * Active density r2 moved the files from the frames directory to <frames>/bootstrap/ (the directory is probed many times a
 * second and every missed lookup re-reads all of it), and the r2 review of #1179 hardened that move. <frames> is guest-writable
 * and "exists" is not "is a directory we may use", so:
 *   - the evidence directory is made once, then PINNED: opened O_DIRECTORY|O_NOFOLLOW and kept as a descriptor. A regular file or a
 *     symlink at that name (ENOTDIR, ELOOP) makes the directory unusable; later renames or replacements of the name change
 *     nothing, because every file is created relative to the pinned descriptor (O_CREAT|O_EXCL|O_NOFOLLOW);
 *   - an unusable directory falls back to the flat names <frames>/bootstrap-<n>.msg (the 4.37.11 layout);
 *   - any failure to store a file is ADVISORY: the caller gets the errno to report and goes on answering the request. The
 *     helper never exits, so a guest that fills or poisons the evidence names cannot stop the bootstrap service.
 * Device-host mode keeps <device>/bootstrap-<n>.msg and flat mode keeps the flat names without creating the directory. */
struct bootstrap_evidence {
 const char *frames;   /* the guest-visible frames directory ("/frames") */
 const char *device;   /* device-host mode: its directory ("/device"), else NULL */
 int flat;             /* 1: the flat layout */
 int dir;              /* the pinned <frames>/bootstrap descriptor, or -1 */
 int state;            /* 0 not decided, 1 pinned directory, 2 flat names */
 int pin_errno;        /* why the directory was refused (state 2 and not flat), for the one report */
};
static inline void bootstrap_evidence_init(struct bootstrap_evidence *e,const char *frames,const char *device,int flat) {
 memset(e,0,sizeof(*e));e->frames=frames;e->device=device;e->flat=flat;e->dir=-1;
}
static inline int bootstrap_evidence_file(int dfd,const char *name,const void *bytes,size_t n) {
 int fd=openat(dfd,name,O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC,0666);
 if(fd<0)return errno;
 for(size_t done=0;done<n;) {
  ssize_t w=write(fd,(const char *)bytes+done,n-done);
  if(w<0){if(errno==EINTR)continue;int err=errno;close(fd);return err;}
  done+=(size_t)w;
 }
 return close(fd)?errno:0;
}
/* Keep the raw bytes of request <index>. Returns 0 when stored, else the errno that stopped it (advisory). */
static inline int bootstrap_evidence_store(struct bootstrap_evidence *e,unsigned index,const void *bytes,size_t n) {
 char name[48],path[512];
 snprintf(name,sizeof(name),"bootstrap-%u.msg",index);
 if(e->device) {
  snprintf(path,sizeof(path),"%s/%s",e->device,name);
  return bootstrap_evidence_file(AT_FDCWD,path,bytes,n);
 }
 if(!e->state) {
  e->state=2;
  if(!e->flat) {
   snprintf(path,sizeof(path),"%s/bootstrap",e->frames);
   if(mkdir(path,0700)&&errno!=EEXIST)e->pin_errno=errno;
   else {
    int fd=open(path,O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
    if(fd<0)e->pin_errno=errno;else{e->dir=fd;e->state=1;}
   }
  }
 }
 if(e->state==1)return bootstrap_evidence_file(e->dir,name,bytes,n);
 snprintf(path,sizeof(path),"%s/%s",e->frames,name);
 return bootstrap_evidence_file(AT_FDCWD,path,bytes,n);
}
#endif
