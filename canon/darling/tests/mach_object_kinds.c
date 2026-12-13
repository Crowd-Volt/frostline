/* D352 guest probe: Mach routines given a port of another kind (or MACH_PORT_NULL as an object argument) return
 * KERN_INVALID_ARGUMENT (mach_vm_msync: KERN_INVALID_TASK), as XNU does, and darlingserver keeps answering. The MIG
 * conversion of such a port gives a null task, thread or map; each routine must refuse it before using it. The same
 * calls on the right kinds still succeed.
 * Prints one ROW per case and a VERDICT line; exits 0 when every case holds. */
#include <mach/mach.h>
#include <mach/thread_status.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

/* the iOS SDK refuses <mach/mach_vm.h> and leaves out the pid lookups; their prototypes, as libsystem_kernel exports them */
extern kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t *, mach_vm_size_t, int);
extern kern_return_t mach_vm_deallocate(vm_map_t, mach_vm_address_t, mach_vm_size_t);
extern kern_return_t mach_vm_protect(vm_map_t, mach_vm_address_t, mach_vm_size_t, boolean_t, vm_prot_t);
extern kern_return_t mach_vm_msync(vm_map_t, mach_vm_address_t, mach_vm_size_t, vm_sync_t);
extern kern_return_t mach_vm_region(vm_map_t, mach_vm_address_t *, mach_vm_size_t *, vm_region_flavor_t, vm_region_info_t,
                                    mach_msg_type_number_t *, mach_port_t *);
extern kern_return_t mach_vm_region_recurse(vm_map_t, mach_vm_address_t *, mach_vm_size_t *, natural_t *,
                                            vm_region_recurse_info_t, mach_msg_type_number_t *);
extern kern_return_t mach_vm_remap(vm_map_t, mach_vm_address_t *, mach_vm_size_t, mach_vm_offset_t, int, vm_map_t,
                                   mach_vm_address_t, boolean_t, vm_prot_t *, vm_prot_t *, vm_inherit_t);
extern kern_return_t mach_vm_read_overwrite(vm_map_t, mach_vm_address_t, mach_vm_size_t, mach_vm_address_t, mach_vm_size_t *);
extern kern_return_t vm_region_64(vm_map_t, vm_address_t *, vm_size_t *, vm_region_flavor_t, vm_region_info_t,
                                  mach_msg_type_number_t *, mach_port_t *);
extern kern_return_t vm_remap(vm_map_t, vm_address_t *, vm_size_t, vm_address_t, int, vm_map_t, vm_address_t, boolean_t,
                              vm_prot_t *, vm_prot_t *, vm_inherit_t);
extern kern_return_t task_name_for_pid(mach_port_t, int, mach_port_t *);
extern kern_return_t task_for_pid(mach_port_t, int, mach_port_t *);

static int failures;
static int cases;

/* a plain Mach call the server must answer */
static int server_alive(void)
{
    /* port rights live in darlingserver's IPC space: this round trip needs the server */
    mach_port_t port = MACH_PORT_NULL;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) != KERN_SUCCESS) {
        return 0;
    }
    mach_port_type_t type = 0;
    kern_return_t kr = mach_port_type(mach_task_self(), port, &type);
    return mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1) == KERN_SUCCESS && kr == KERN_SUCCESS;
}

static void row(const char *name, kern_return_t kr, kern_return_t want)
{
    int alive = server_alive();
    int ok = kr == want && alive;
    cases++;
    failures += !ok;
    printf("ROW %s kr=0x%x want=0x%x server=%s %s\n", name, kr, want, alive ? "alive" : "gone", ok ? "ok" : "FAIL");
    fflush(stdout);
}

int main(void)
{
    mach_port_t name_self = MACH_PORT_NULL;
    kern_return_t kr = task_name_for_pid(mach_task_self(), getpid(), &name_self);
    if (kr != KERN_SUCCESS || name_self == MACH_PORT_NULL) {
        printf("VERDICT FAIL no task name port for this process (kr=0x%x)\n", kr);
        return 1;
    }
    static char page[16384] __attribute__((aligned(16384)));
    memset(page, 1, sizeof(page));
    mach_vm_address_t address;
    mach_vm_size_t size;
    vm_region_basic_info_data_64_t basic;
    vm_region_submap_info_data_64_t submap;
    mach_msg_type_number_t count;
    mach_port_t object;
    natural_t depth;
    thread_basic_info_data_t thread_basic;
    mach_task_basic_info_data_t task_basic;
    task_dyld_info_data_t dyld;
    arm_thread_state64_t state;

    /* The right kinds: these succeed before and after. */
    address = 0; count = VM_REGION_BASIC_INFO_COUNT_64;
    row("region.task", mach_vm_region(mach_task_self(), &address, &size, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&basic,
                                      &count, &object), KERN_SUCCESS);
    count = THREAD_BASIC_INFO_COUNT;
    row("thread_info.thread", thread_info(mach_thread_self(), THREAD_BASIC_INFO, (thread_info_t)&thread_basic, &count),
        KERN_SUCCESS);
    count = TASK_DYLD_INFO_COUNT;
    row("task_info.dyld.task", task_info(mach_task_self(), TASK_DYLD_INFO, (task_info_t)&dyld, &count), KERN_SUCCESS);
    count = MACH_TASK_BASIC_INFO_COUNT;
    row("task_info.basic.name", task_info(name_self, MACH_TASK_BASIC_INFO, (task_info_t)&task_basic, &count), KERN_SUCCESS);

    /* Other kinds: each converts to a null object. */
    address = 0; count = VM_REGION_BASIC_INFO_COUNT_64;
    row("region.host", mach_vm_region(mach_host_self(), &address, &size, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&basic,
                                      &count, &object), KERN_INVALID_ARGUMENT);
    address = 0; count = VM_REGION_BASIC_INFO_COUNT_64;
    row("region.name", mach_vm_region(name_self, &address, &size, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&basic,
                                      &count, &object), KERN_INVALID_ARGUMENT);
    /* the native-sized names (vm_region_64, vm_remap) */
    vm_address_t short_address = 0;
    vm_size_t short_size = 0;
    count = VM_REGION_BASIC_INFO_COUNT_64;
    row("region64.name", vm_region_64(name_self, &short_address, &short_size, VM_REGION_BASIC_INFO_64,
                                      (vm_region_info_t)&basic, &count, &object), KERN_INVALID_ARGUMENT);
    address = 0; depth = 0; count = VM_REGION_SUBMAP_INFO_COUNT_64;
    row("region_recurse.name", mach_vm_region_recurse(name_self, &address, &size, &depth, (vm_region_recurse_info_t)&submap,
                                                      &count), KERN_INVALID_ARGUMENT);
    row("protect.name", mach_vm_protect(name_self, (mach_vm_address_t)page, sizeof(page), FALSE, VM_PROT_READ),
        KERN_INVALID_ARGUMENT);
    row("msync.name", mach_vm_msync(name_self, (mach_vm_address_t)page, sizeof(page), VM_SYNC_SYNCHRONOUS),
        KERN_INVALID_TASK);
    address = 0;
    row("allocate.name", mach_vm_allocate(name_self, &address, 16384, VM_FLAGS_ANYWHERE), KERN_INVALID_ARGUMENT);
    vm_prot_t current = VM_PROT_READ, maximum = VM_PROT_READ;
    address = 0;
    row("remap.null_source", mach_vm_remap(mach_task_self(), &address, sizeof(page), 0, VM_FLAGS_ANYWHERE, MACH_PORT_NULL,
                                           (mach_vm_address_t)page, TRUE, &current, &maximum, VM_INHERIT_NONE),
        KERN_INVALID_ARGUMENT);
    vm_prot_t short_current = VM_PROT_READ, short_maximum = VM_PROT_READ;
    short_address = 0;
    row("remap.null_port_source", vm_remap(mach_task_self(), &short_address, sizeof(page), 0, VM_FLAGS_ANYWHERE,
                                           MACH_PORT_NULL, (vm_address_t)page, TRUE, &short_current, &short_maximum,
                                           VM_INHERIT_NONE), KERN_INVALID_ARGUMENT);
    address = 0;
    row("remap.name_target", mach_vm_remap(name_self, &address, sizeof(page), 0, VM_FLAGS_ANYWHERE, mach_task_self(),
                                           (mach_vm_address_t)page, TRUE, &current, &maximum, VM_INHERIT_NONE),
        KERN_INVALID_ARGUMENT);
    count = TASK_DYLD_INFO_COUNT;
    row("task_info.dyld.name", task_info(name_self, TASK_DYLD_INFO, (task_info_t)&dyld, &count), KERN_INVALID_ARGUMENT);
    count = MACH_TASK_BASIC_INFO_COUNT;
    row("task_info.thread", task_info(mach_thread_self(), MACH_TASK_BASIC_INFO, (task_info_t)&task_basic, &count),
        KERN_INVALID_ARGUMENT);
    count = THREAD_BASIC_INFO_COUNT;
    row("thread_info.task", thread_info(mach_task_self(), THREAD_BASIC_INFO, (thread_info_t)&thread_basic, &count),
        KERN_INVALID_ARGUMENT);
    count = ARM_THREAD_STATE64_COUNT;
    row("get_state.host", thread_get_state(mach_host_self(), ARM_THREAD_STATE64, (thread_state_t)&state, &count),
        KERN_INVALID_ARGUMENT);
    memset(&state, 0, sizeof(state));
    row("set_state.host", thread_set_state(mach_host_self(), ARM_THREAD_STATE64, (thread_state_t)&state,
                                           ARM_THREAD_STATE64_COUNT), KERN_INVALID_ARGUMENT);
    row("terminate.host", thread_terminate(mach_host_self()), KERN_INVALID_ARGUMENT);

    printf("VERDICT %s cases=%d failures=%d\n", failures ? "FAIL" : "PASS", cases, failures);
    return failures != 0;
}
