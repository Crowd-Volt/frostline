/* Page granularity of share-mode Mach memory entries, measured.
 * memory_entry on h80 (mementry-h80-20261031T224242Z-7ffda3) stopped at step=size: it expected the
 * requested length 9029 and got 11728. Pinned XNU (duct-tape osfmk/vm/vm_user.c 2911-2924,
 * 3063-3077) reports *size = round(offset+length) - offset, rounded at the target map's page size
 * (VM_MAP_PAGE_MASK). That page size differs between a 16KiB Darwin arm64 task and this server's
 * 4KiB Linux pages, so this control asserts no page model: it reports the task's vm_page_size,
 * vm_page_mask and host_page_size, the source allocation's alignment, and for two lengths the
 * size returned beside XNU's rule at 4KiB and at the reported vm_page_size, then requires only
 * that the mapping aliases the source both ways. Lengths: 0x2345 (both rules agree) and 0x1000
 * (they differ). */
#include <mach/mach.h>
#include <stdio.h>
#include <unistd.h>
extern kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t *, mach_vm_size_t, int);
extern kern_return_t mach_vm_map(vm_map_t, mach_vm_address_t *, mach_vm_size_t, mach_vm_offset_t, int,
    mem_entry_name_port_t, memory_object_offset_t, boolean_t, vm_prot_t, vm_prot_t, vm_inherit_t);
static const char *nonce;
static unsigned long long rule(unsigned long long offset,unsigned long long length,unsigned long long page){
 return ((offset+length+page-1)&~(page-1))-offset;
}
static int measure(int index,mach_vm_size_t length){
 const mach_vm_size_t offset=0x1230,total=0x10000;
 mach_vm_address_t base=0;
 if(mach_vm_allocate(mach_task_self(),&base,total,VM_FLAGS_ANYWHERE)!=KERN_SUCCESS)return 10+index;
 volatile unsigned char *source=(volatile unsigned char*)(base+offset);
 for(mach_vm_size_t i=0;i<length;i++)source[i]=(unsigned char)(i*5+index);
 memory_object_size_t size=length;mach_port_t port=MACH_PORT_NULL;
 kern_return_t kr=mach_make_memory_entry_64(mach_task_self(),&size,base+offset,VM_PROT_READ|VM_PROT_WRITE|MAP_MEM_USE_DATA_ADDR|MAP_MEM_VM_SHARE,&port,MACH_PORT_NULL);
 printf("memory-entry-pages nonce=%s case=%d base-mod-16k=%llu base-mod-4k=%llu offset=%llu length=%llu kr=%d size=%llu rule-4k=%llu rule-vm-page=%llu\n",
  nonce,index,(unsigned long long)(base&0x3fff),(unsigned long long)(base&0xfff),(unsigned long long)offset,(unsigned long long)length,kr,
  (unsigned long long)size,rule(base+offset,length,0x1000),rule(base+offset,length,vm_page_size));
 if(kr!=KERN_SUCCESS)return 20+index;
 mach_vm_address_t mapped=0;
 kr=mach_vm_map(mach_task_self(),&mapped,length,vm_page_mask,VM_FLAGS_ANYWHERE|VM_FLAGS_RETURN_DATA_ADDR,port,0,FALSE,VM_PROT_READ|VM_PROT_WRITE,VM_PROT_READ|VM_PROT_WRITE,VM_INHERIT_NONE);
 printf("memory-entry-pages-map nonce=%s case=%d kr=%d mapped-mod-16k=%llu mapped-mod-4k=%llu\n",nonce,index,kr,(unsigned long long)(mapped&0x3fff),(unsigned long long)(mapped&0xfff));
 if(kr!=KERN_SUCCESS||mapped==base+offset)return 30+index;
 volatile unsigned char *alias=(volatile unsigned char*)mapped;
 for(mach_vm_size_t i=0;i<length;i++)if(alias[i]!=(unsigned char)(i*5+index))return 40+index;
 alias[1]=0x77;source[length-2]=0x66;
 if(source[1]!=0x77||alias[length-2]!=0x66)return 50+index;
 return 0;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);
 vm_size_t host_page=0;host_page_size(mach_host_self(),&host_page);
 printf("memory-entry-pages-task nonce=%s vm-page-size=%llu vm-page-mask=%llu host-page-size=%llu getpagesize=%d\n",nonce,
  (unsigned long long)vm_page_size,(unsigned long long)vm_page_mask,(unsigned long long)host_page,getpagesize());
 int r=measure(1,0x2345);if(r)return r;
 r=measure(2,0x1000);if(r)return r;
 printf("memory-entry-pages-complete nonce=%s cases=2 aliased=1 page-model-asserted=0\n",nonce);
 return 0;
}
