/* Real anonymous XPC request/reply on a genuine dispatch workloop.
 * This isolates the app's synchronous IPC handoff, without a fake service or
 * changes to the Apple connection, Mach message flags, or event request.
 */
#include <dispatch/dispatch.h>
#include <xpc/xpc.h>
#include <mach/mach_time.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static void complete(xpc_object_t reply,uint64_t nonce,int mutate) {
 char *description=reply?xpc_copy_description(reply):NULL;
 fprintf(stderr,"display-xpc-client-reply %.1024s\n",description?description:"<null>");free(description);
 if(!reply||xpc_get_type(reply)!=XPC_TYPE_DICTIONARY||
    xpc_get_type(xpc_dictionary_get_value(reply,"nonce"))!=XPC_TYPE_UINT64){fprintf(stderr,"display-xpc-incomplete missing-typed-nonce\n");_exit(30);}
 uint64_t received=xpc_dictionary_get_uint64(reply,"nonce");
 if(mutate&&received!=nonce+1){fprintf(stderr,"display-xpc-incomplete wrong-mutant-value\n");_exit(30);}
 int ok=received==nonce;
 printf("display-xpc-complete nonce=%llx received=%llx echo_ok=%d expected_mutant=%d\n",(unsigned long long)nonce,(unsigned long long)received,ok,mutate);
 fflush(stdout);_exit(ok?0:31);
}
int linux_display_xpc_probe(int synchronous,int mutate) {
 uint64_t nonce=mach_absolute_time()^((uint64_t)(uint32_t)getpid()<<32);
 dispatch_queue_t server=dispatch_queue_create("com.rowan.display.xpc.server",DISPATCH_QUEUE_SERIAL);
 dispatch_workloop_t client_loop=dispatch_workloop_create("com.rowan.display.xpc.client");
 xpc_connection_t listener=xpc_connection_create(NULL,server);
 if(!listener||!client_loop||!server)return 32;
 xpc_connection_set_event_handler(listener,^(xpc_object_t event){
  if(xpc_get_type(event)!=XPC_TYPE_CONNECTION){char *s=xpc_copy_description(event);fprintf(stderr,"display-xpc-listener-event %s\n",s?s:"none");free(s);return;}
  xpc_connection_t peer=(xpc_connection_t)event;xpc_retain(peer);
  xpc_connection_set_event_handler(peer,^(xpc_object_t message){
   if(xpc_get_type(message)!=XPC_TYPE_DICTIONARY)return;
   if(xpc_get_type(xpc_dictionary_get_value(message,"nonce"))!=XPC_TYPE_UINT64||xpc_dictionary_get_uint64(message,"nonce")!=nonce)_exit(33);
   xpc_object_t reply=xpc_dictionary_create_reply(message);if(!reply)_exit(34);
   xpc_dictionary_set_uint64(reply,"nonce",nonce+(mutate?1:0));
   printf("display-xpc-server-reply nonce=%llx mutated=%d\n",(unsigned long long)nonce,mutate);fflush(stdout);
   xpc_connection_send_message(peer,reply);xpc_release(reply);
  });
  xpc_connection_resume(peer);
 });
 xpc_connection_resume(listener);
 xpc_endpoint_t endpoint=xpc_endpoint_create(listener);if(!endpoint)return 35;
 xpc_connection_t client=xpc_connection_create_from_endpoint(endpoint);xpc_release(endpoint);if(!client)return 36;
 xpc_connection_set_target_queue(client,client_loop);
 xpc_connection_set_event_handler(client,^(xpc_object_t event){char *s=xpc_copy_description(event);fprintf(stderr,"display-xpc-client-event %s\n",s?s:"none");free(s);});
 xpc_connection_resume(client);
 dispatch_async(client_loop,^{
  xpc_object_t request=xpc_dictionary_create(NULL,NULL,0);xpc_dictionary_set_uint64(request,"nonce",nonce);
  printf("display-xpc-send nonce=%llx synchronous=%d mutated=%d\n",(unsigned long long)nonce,synchronous,mutate);fflush(stdout);
  if(synchronous){xpc_object_t reply=xpc_connection_send_message_with_reply_sync(client,request);complete(reply,nonce,mutate);}
  else{xpc_connection_send_message_with_reply(client,request,client_loop,^(xpc_object_t reply){complete(reply,nonce,mutate);});xpc_release(request);}
 });
 dispatch_main();
}
