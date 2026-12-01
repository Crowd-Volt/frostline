/* D294 guest probe: three Mach calls that used to abort darlingserver (and every process of the prefix) because a MIG destructor
 * or conversion behind them was dtape_stub_unsafe(). Each is made, then a plain Mach call proves the server still answers.
 * Exits 0 when the process is still alive and every check holds; an abort of the server takes this process down first. */
#include <errno.h>
#include <mach/mach.h>
#include <mach/mach_error.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #x); return 1; } } while (0)

extern kern_return_t task_resume2(task_suspension_token_t token);
extern kern_return_t mach_memory_object_memory_entry(host_t host, boolean_t internal, vm_size_t size, vm_prot_t permission,
                                                     memory_object_t pager, mach_port_t *entry_handle);

/* a plain Mach call the server must answer */
static int server_alive(void)
{
    vm_address_t a = 0;
    CHECK(vm_allocate(mach_task_self(), &a, 4096, VM_FLAGS_ANYWHERE) == KERN_SUCCESS);
    CHECK(vm_deallocate(mach_task_self(), a, 4096) == KERN_SUCCESS);
    return 0;
}

int main(void)
{
    CHECK(server_alive() == 0);

    /* task_name_deallocate: the MIG destructor of mach_task_is_self's task_name_t argument, on a name that is not mach_task_self()
       (libsystem answers that one itself) */
    mach_port_t name = MACH_PORT_NULL;
    kern_return_t kr = task_get_special_port(mach_task_self(), TASK_NAME_PORT, &name);
    if (kr == KERN_SUCCESS && name != MACH_PORT_NULL && name != mach_task_self()) {
        boolean_t is_self = mach_task_is_self(name);   /* libsyscall asks the server (MIG mach_task_is_self) for any other name */
        printf("mach_task_is_self(task name port) = %d\n", is_self);
        CHECK(server_alive() == 0);
    } else {
        printf("mach_task_is_self: no task name port to ask with (kr=%d), not exercised\n", kr);
    }

    /* task_suspension_token_deallocate: task_resume2 is sent to the task port, which is no suspension token (XNU refuses it) */
    kr = task_resume2((task_suspension_token_t)mach_task_self());
    printf("task_resume2(task port) kr=%d\n", kr);
    CHECK(server_alive() == 0);

    /* convert_port_to_memory_object: the pager argument of mach_memory_object_memory_entry (no memory object ports exist here) */
    mach_port_t entry = MACH_PORT_NULL;
    kr = mach_memory_object_memory_entry(mach_host_self(), TRUE, 4096, VM_PROT_DEFAULT, MACH_PORT_NULL, &entry);
    printf("mach_memory_object_memory_entry kr=%d\n", kr);
    CHECK(server_alive() == 0);

    printf("mach_stub_calls ok\n");
    return 0;
}
