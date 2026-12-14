/* Real anonymous XPC request/reply on a genuine dispatch workloop.
 * This isolates the app's synchronous IPC handoff, without a fake service or
 * changes to the Apple connection, Mach message flags, or event request.
 */
#include <dispatch/dispatch.h>
#include <xpc/xpc.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

/* Optional public-API observation only: do not retain, consume or replace any
 * reply right. The normal case never performs these diagnostic queries. */
static void reply_rights(const char *stage,int enabled) {
 if(!enabled)return;
 mach_port_name_array_t names=NULL;mach_port_type_array_t types=NULL;
 mach_msg_type_number_t name_count=0,type_count=0;
 kern_return_t kr=mach_port_names(mach_task_self(),&names,&name_count,&types,&type_count);
 char line[16384];int used=snprintf(line,sizeof(line),"display-xpc-rights stage=%s kr=%d names=%u types=%u",stage,kr,name_count,type_count);
 if(kr==KERN_SUCCESS){
  mach_msg_type_number_t count=name_count<type_count?name_count:type_count;
  if(count>512)count=512;
  for(mach_msg_type_number_t i=0;i<count&&used>0&&(size_t)used<sizeof(line)-64;i++)
   used+=snprintf(line+used,sizeof(line)-(size_t)used," %x:%x",names[i],types[i]);
 }
 fprintf(stderr,"%s\n",line);
 if(names)vm_deallocate(mach_task_self(),(vm_address_t)names,(vm_size_t)name_count*sizeof(*names));
 if(types)vm_deallocate(mach_task_self(),(vm_address_t)types,(vm_size_t)type_count*sizeof(*types));
}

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
static int xpc_probe(int synchronous,int mutate,int lifecycle) {
 uint64_t nonce=mach_absolute_time()^((uint64_t)(uint32_t)getpid()<<32);
 dispatch_queue_t server=dispatch_queue_create("dev.frostline.display.xpc.server",DISPATCH_QUEUE_SERIAL);
 dispatch_workloop_t client_loop=dispatch_workloop_create("dev.frostline.display.xpc.client");
 xpc_connection_t listener=xpc_connection_create(NULL,server);
 if(!listener||!client_loop||!server)return 32;
 xpc_connection_set_event_handler(listener,^(xpc_object_t event){
  if(xpc_get_type(event)!=XPC_TYPE_CONNECTION){char *s=xpc_copy_description(event);fprintf(stderr,"display-xpc-listener-event %s\n",s?s:"none");free(s);return;}
  xpc_connection_t peer=(xpc_connection_t)event;xpc_retain(peer);
  xpc_connection_set_event_handler(peer,^(xpc_object_t message){
   if(xpc_get_type(message)!=XPC_TYPE_DICTIONARY)return;
   reply_rights("received-request",lifecycle);
   if(xpc_get_type(xpc_dictionary_get_value(message,"nonce"))!=XPC_TYPE_UINT64||xpc_dictionary_get_uint64(message,"nonce")!=nonce)_exit(33);
   xpc_object_t reply=xpc_dictionary_create_reply(message);if(!reply)_exit(34);
   reply_rights("created-reply",lifecycle);
   xpc_dictionary_set_uint64(reply,"nonce",nonce+(mutate?1:0));
   printf("display-xpc-server-reply nonce=%llx mutated=%d\n",(unsigned long long)nonce,mutate);fflush(stdout);
   xpc_connection_send_message(peer,reply);
   reply_rights("enqueued-reply",lifecycle);
   xpc_release(reply);
   reply_rights("released-reply",lifecycle);
   if(lifecycle)xpc_connection_send_barrier(peer,^{reply_rights("send-barrier",1);});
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
int linux_display_xpc_probe(int synchronous,int mutate) {return xpc_probe(synchronous,mutate,0);}
int linux_display_xpc_lifecycle_probe(void) {return xpc_probe(0,0,1);}
