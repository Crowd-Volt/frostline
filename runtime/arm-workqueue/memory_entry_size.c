/* Share-mode Mach memory entries, with XNU's reported entry size.
 * memory_entry (46066e15) stays as frozen: on h80 (mementry-h80-20261031T224242Z-7ffda3) it stopped
 * at step=size, expecting the requested length. Pinned XNU (duct-tape osfmk/vm/vm_user.c 2911-2924,
 * 3063-3077) reports round(offset+length) - offset at the target map's page size; memory_entry_pages
 * on h80 (mepages-h80-20261031T224936Z-afe308) measured this task's vm_page_size as 4096. This copy
 * expects that rule at the task's own vm_page_size and is otherwise unchanged.
 * Measured on h79 (ca-fixture-20261031T222406Z-c2553c): QuartzCore's CA::Render::Shmem::port
 * calls mach_make_memory_entry_64(self, &size, buffer, VM_PROT_READ|VM_PROT_WRITE|
 * MAP_MEM_USE_DATA_ADDR|MAP_MEM_VM_SHARE, &port, MACH_PORT_NULL) for its render buffer;
 * darlingserver's stub aborted ("stub (unsafe): _mach_make_memory_entry") and every later RPC
 * failed with ECONNREFUSED. The importer then maps the entry with mach_vm_map(self, &address,
 * size, vm_page_mask, VM_FLAGS_ANYWHERE|VM_FLAGS_RETURN_DATA_ADDR|tag, port, 0, FALSE, prot,
 * prot, VM_INHERIT_NONE). Darwin reference: the mapping aliases the same pages, so a store through
 * either address is read through the other.
 * Cases: an entry for a page-offset byte range of a fresh allocation reports the data size and maps,
 * under a 16KiB alignment mask, at a new address whose returned value is the data byte; stores alias
 * both ways; after
 * both mappings are deallocated and the same address is allocated again, a new entry names the new
 * pages, not the old ones. */
#include <mach/mach.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
/* The iOS SDK withholds <mach/mach_vm.h>; these are the libsystem_kernel exports QuartzCore calls. */
extern kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t *, mach_vm_size_t, int);
extern kern_return_t mach_vm_deallocate(vm_map_t, mach_vm_address_t, mach_vm_size_t);
extern kern_return_t mach_vm_map(vm_map_t, mach_vm_address_t *, mach_vm_size_t, mach_vm_offset_t, int,
    mem_entry_name_port_t, memory_object_offset_t, boolean_t, vm_prot_t, vm_prot_t, vm_inherit_t);
static const char *nonce;
static int fail(int code,const char *what,kern_return_t kr){printf("memory-entry-size-refusal nonce=%s step=%s kr=%d\n",nonce,what,kr);return code;}
/* Entry for [base+offset, base+offset+length) and its read-write mapping anywhere under a 16KiB mask. */
static int share(mach_vm_address_t base,mach_vm_size_t offset,mach_vm_size_t length,mach_port_t *port,volatile unsigned char **alias){
 memory_object_size_t size=length;
 kern_return_t kr=mach_make_memory_entry_64(mach_task_self(),&size,base+offset,VM_PROT_READ|VM_PROT_WRITE|MAP_MEM_USE_DATA_ADDR|MAP_MEM_VM_SHARE,port,MACH_PORT_NULL);
 if(kr!=KERN_SUCCESS)return fail(11,"make",kr);
 mach_vm_size_t expected=((base+offset+length+vm_page_mask)&~(mach_vm_size_t)vm_page_mask)-(base+offset);
 if(size!=expected)return fail(12,"size",(kern_return_t)size);
 mach_vm_address_t mapped=0;
 kr=mach_vm_map(mach_task_self(),&mapped,length,0x3fff,VM_FLAGS_ANYWHERE|VM_FLAGS_RETURN_DATA_ADDR,*port,0,FALSE,VM_PROT_READ|VM_PROT_WRITE,VM_PROT_READ|VM_PROT_WRITE,VM_INHERIT_NONE);
 if(kr!=KERN_SUCCESS)return fail(13,"map",kr);
 if(mapped==base+offset)return fail(14,"placement",0);
 *alias=(volatile unsigned char*)mapped;return 0;
}
int main(int argc,char **argv){
 if(argc!=3)return 2;nonce=argv[2];setbuf(stdout,NULL);alarm(20);
 const mach_vm_size_t total=0x8000,offset=0x1230,length=0x2345;
 mach_vm_address_t base=0;
 if(mach_vm_allocate(mach_task_self(),&base,total,VM_FLAGS_ANYWHERE)!=KERN_SUCCESS)return 3;
 volatile unsigned char *source=(volatile unsigned char*)(base+offset),*alias;
 for(mach_vm_size_t i=0;i<length;i++)source[i]=(unsigned char)(i*7+1);
 mach_port_t port;int r=share(base,offset,length,&port,&alias);if(r)return r;
 for(mach_vm_size_t i=0;i<length;i++)if(alias[i]!=(unsigned char)(i*7+1))return fail(20,"alias-reads-source",(kern_return_t)i);
 alias[5]=0xa5;source[length-1]=0x5a;
 if(source[5]!=0xa5||alias[length-1]!=0x5a)return fail(21,"stores-alias",0);
 printf("memory-entry-size-alias nonce=%s offset=%llu length=%llu both-ways=1\n",nonce,(unsigned long long)offset,(unsigned long long)length);
 mach_vm_address_t alias_page=(mach_vm_address_t)alias&~(mach_vm_address_t)vm_page_mask;
 if(mach_vm_deallocate(mach_task_self(),alias_page,(mach_vm_address_t)alias+length-alias_page)!=KERN_SUCCESS)return fail(30,"deallocate-alias",0);
 if(mach_vm_deallocate(mach_task_self(),base,total)!=KERN_SUCCESS)return fail(31,"deallocate-source",0);
 if(mach_port_deallocate(mach_task_self(),port)!=KERN_SUCCESS)return fail(32,"deallocate-port",0);
 mach_vm_address_t again=base;
 if(mach_vm_allocate(mach_task_self(),&again,total,VM_FLAGS_FIXED)!=KERN_SUCCESS)return fail(33,"reallocate",0);
 source=(volatile unsigned char*)(again+offset);
 for(mach_vm_size_t i=0;i<length;i++)source[i]=(unsigned char)(i*3+2);
 r=share(again,offset,length,&port,&alias);if(r)return 40+r;
 for(mach_vm_size_t i=0;i<length;i++)if(alias[i]!=(unsigned char)(i*3+2))return fail(50,"reused-address-reads-new-pages",(kern_return_t)i);
 alias[9]=0x3c;if(source[9]!=0x3c)return fail(51,"reused-address-stores-alias",0);
 printf("memory-entry-size-complete nonce=%s cases=3 reused-address-fresh=1\n",nonce);
 return 0;
}
