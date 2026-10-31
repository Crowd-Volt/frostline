/* Explicit experimental display-host launcher for an unchanged app input.
 * A normal child exec inherits the real registered bootstrap service. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern int linux_display_start(const char *);
extern int linux_display_argv(const char *,char *const *,const char *);
#ifdef ARM_UIS_INITIALIZATION
extern void linux_display_finish(void);
#endif
int main(int argc,char **argv) {
 setbuf(stdout,NULL);setbuf(stderr,NULL);
 /* mldr, program, exact private socket, exact prefix, optional app arguments */
 if(argc<5)return 2;
 int rc=linux_display_start("/frames/display.rgba");
 if(rc){fprintf(stderr,"linux-display startup failed %d\n",rc);return 3;}
#ifdef ARM_UIS_INITIALIZATION
 /* This is the real child's bundle/service name, not a provider identity.
  * BoardServices' owned anonymous domain is initialized before installing the
  * unchanged app input for its ordinary exec. Remove the provider-only key. */
 const char *child_service=getenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME");
 if(child_service) {
  if(!*child_service||strlen(child_service)>255||setenv("XPC_SERVICE_NAME",child_service,1)||
     unsetenv("LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME"))return 7;
 }
#endif
 if(setenv("__mldr_sockpath",argv[3],1)||setenv("__mldr_vchroot",argv[4],1)||
    setenv("__mldr_host_profile","experimental-darwin23",1)||
    setenv("__mldr_tpidrro_emulation","experimental-tpidrro-fault-emulation",1))return 4;
 /* This is set only after the provider has initialized, and takes effect in
  * the child's ordinary dyld launch. Never inject UIKit into the provider. */
 const char *observer=getenv("LINUX_CHILD_UI_OBSERVER");
 if(observer) {
  if(strcmp(observer,"/bin/LinuxUIObserver.dylib")||
     setenv("DYLD_INSERT_LIBRARIES",observer,1))return 6;
 }
 char **child=calloc((size_t)argc+1,sizeof(char *));if(!child)return 5;
 child[0]=argv[1];child[1]=argv[2];
 for(int i=5;i<argc;i++)child[i-3]=argv[i];
 rc=linux_display_argv(argv[1],child,"/frames/client-pid.txt");
#ifdef ARM_UIS_INITIALIZATION
 linux_display_finish();
#endif
 free(child);return rc;
}
