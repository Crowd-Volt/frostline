/* Bounds-only genuine Mach memory-entry regression. Source candidate, unrun.
 * Uses one fresh private allocation; shared-source coherence is a separate
 * control. Negative imports must reject before mapping. Valid nonzero and
 * final-byte offsets must still alias the original pages. */
#include <mach/mach.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
extern kern_return_t mach_vm_allocate(vm_map_t,mach_vm_address_t *,mach_vm_size_t,int);
extern kern_return_t mach_vm_deallocate(vm_map_t,mach_vm_address_t,mach_vm_size_t);
extern kern_return_t mach_vm_map(vm_map_t,mach_vm_address_t *,mach_vm_size_t,mach_vm_offset_t,int,
    mem_entry_name_port_t,memory_object_offset_t,boolean_t,vm_prot_t,vm_prot_t,vm_inherit_t);
static const char *nonce;
static unsigned checks,failures;
static mach_vm_size_t page,mask;
static void check(const char *name,int ok,kern_return_t kr) {
    checks++;failures+=!ok;
    printf("memory-bounds-check nonce=%s name=%s passed=%d kr=%d\n",nonce,name,ok,kr);
}
static kern_return_t map_entry(mach_port_t port,mach_vm_size_t size,memory_object_offset_t offset,
        mach_vm_offset_t align,mach_vm_address_t *address) {
    *address=0;
    return mach_vm_map(mach_task_self(),address,size,align,VM_FLAGS_ANYWHERE|VM_FLAGS_RETURN_DATA_ADDR,
        port,offset,FALSE,VM_PROT_READ|VM_PROT_WRITE,VM_PROT_READ|VM_PROT_WRITE,VM_INHERIT_NONE);
}
static int unmap_alias(mach_vm_address_t address,mach_vm_size_t length) {
    mach_vm_address_t start=address&~mask;
    return mach_vm_deallocate(mach_task_self(),start,address+length-start)==KERN_SUCCESS;
}
int main(int argc,char **argv) {
    if(argc!=3)return 2;nonce=argv[2];
    if(strlen(nonce)!=16||strspn(nonce,"0123456789abcdef")!=16)return 3;
    setbuf(stdout,NULL);alarm(20);page=vm_page_size;mask=page-1;
    if(page<4096||(page&mask))return 4;
    mach_vm_address_t allocation=0;
    if(mach_vm_allocate(mach_task_self(),&allocation,5*page,VM_FLAGS_ANYWHERE))return 5;
    mach_vm_address_t aligned=(allocation+mask)&~mask;
    volatile unsigned char *bytes=(volatile unsigned char *)aligned;
    for(mach_vm_size_t i=0;i<2*page;i++)bytes[i]=(unsigned char)(i*5+17);
    mach_vm_address_t data=aligned+64;
    memory_object_size_t size=page;mach_port_t port=MACH_PORT_NULL;
    kern_return_t kr=mach_make_memory_entry_64(mach_task_self(),&size,data,
        VM_PROT_READ|VM_PROT_WRITE|MAP_MEM_VM_SHARE|MAP_MEM_USE_DATA_ADDR,&port,MACH_PORT_NULL);
    if(kr||size!=2*page-64)return 6;
    printf("memory-bounds-begin nonce=%s page=%llu displacement=64 reported-size=%llu\n",
        nonce,(unsigned long long)page,(unsigned long long)size);
    mach_vm_address_t mapped=0;
    kr=map_entry(port,page,(memory_object_offset_t)0-64,0,&mapped);
    check("wrapped-offset-refused",kr==KERN_INVALID_ARGUMENT&&mapped==0,kr);
    if(kr==KERN_SUCCESS&&!unmap_alias(mapped,page))return 7;
    kr=map_entry(port,0,0,0,&mapped);
    check("zero-length-refused",kr==KERN_INVALID_ARGUMENT&&mapped==0,kr);
    if(kr==KERN_SUCCESS&&!unmap_alias(mapped,size))return 8;
    kr=map_entry(port,128,0,~(mach_vm_offset_t)0,&mapped);
    check("overflow-mask-refused",kr==KERN_INVALID_ARGUMENT&&mapped==0,kr);
    if(kr==KERN_SUCCESS&&!unmap_alias(mapped,128))return 9;
    memory_object_size_t huge=~(memory_object_size_t)0-data;
    mach_port_t bad_port=MACH_PORT_NULL;
    kr=mach_make_memory_entry_64(mach_task_self(),&huge,data,
        VM_PROT_READ|VM_PROT_WRITE|MAP_MEM_VM_SHARE|MAP_MEM_USE_DATA_ADDR,&bad_port,MACH_PORT_NULL);
    check("export-rounding-overflow-refused",kr==KERN_INVALID_ARGUMENT&&bad_port==MACH_PORT_NULL,kr);
    if(bad_port!=MACH_PORT_NULL&&mach_port_deallocate(mach_task_self(),bad_port))return 10;
    kr=map_entry(port,128,16,0,&mapped);
    int ok=kr==KERN_SUCCESS&&mapped!=data+16;
    if(kr==KERN_SUCCESS) {
        volatile unsigned char *alias=(volatile unsigned char *)mapped;
        for(unsigned i=0;i<128;i++)if(alias[i]!=((volatile unsigned char *)data)[16+i])ok=0;
        alias[17]=0x47;((volatile unsigned char *)data)[48]=0x58;
        if(((volatile unsigned char *)data)[33]!=0x47||alias[32]!=0x58)ok=0;
        if(!unmap_alias(mapped,128))return 11;
    }
    check("valid-nonzero-offset-alias",ok,kr);
    kr=map_entry(port,1,size-1,0,&mapped);
    ok=kr==KERN_SUCCESS&&*(volatile unsigned char *)mapped==((volatile unsigned char *)data)[size-1];
    if(kr==KERN_SUCCESS) {
        *(volatile unsigned char *)mapped=0x69;
        if(((volatile unsigned char *)data)[size-1]!=0x69)ok=0;
        if(!unmap_alias(mapped,1))return 12;
    }
    check("valid-final-byte-alias",ok,kr);
    if(mach_port_deallocate(mach_task_self(),port)||mach_vm_deallocate(mach_task_self(),allocation,5*page))return 13;
    printf("memory-bounds-complete nonce=%s checks=%u failures=%u\n",nonce,checks,failures);
    return failures?1:0;
}
