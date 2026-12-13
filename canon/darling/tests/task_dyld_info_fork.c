// Run in a Darling guest against the candidate native core (D357).
//
// task_info(TASK_DYLD_INFO) waits until the task's dyld info is set, and only mldr sets it, at an exec. A forked child runs
// no mldr, so the call on its task port, from its parent or from the child itself, waited for ever. A forked child's
// memory is its parent's copy and XNU gives it the parent's dyld info, so both answers must equal the parent's own.
// The parent waits 10 s for the child's own answer: a hung child gets a FAIL row and is killed, and the parent then skips
// its own call on the child (it would hang the same way; a signal cannot end it: Darling masks signals during a server
// call). On the unfixed server the probe stops there (MEASURED, lab 9 control build); a hang of the parent's own call
// still ends at the harness timeout.
#include <mach/mach.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static kern_return_t dyld_info(mach_port_t task, struct task_dyld_info* info)
{
    mach_msg_type_number_t count = TASK_DYLD_INFO_COUNT;
    memset(info, 0, sizeof *info);
    return task_info(task, TASK_DYLD_INFO, (task_info_t)info, &count);
}

static int same(const char* who, kern_return_t kr, const struct task_dyld_info* got, const struct task_dyld_info* want)
{
    int ok = kr == KERN_SUCCESS && got->all_image_info_addr == want->all_image_info_addr &&
        got->all_image_info_size == want->all_image_info_size && got->all_image_info_format == want->all_image_info_format;
    printf("ROW %s kr=%d addr=0x%llx size=%llu format=%d\n", who, kr, (unsigned long long)got->all_image_info_addr,
        (unsigned long long)got->all_image_info_size, got->all_image_info_format);
    if (!ok) printf("FAIL %s: want the parent's addr=0x%llx size=%llu\n", who, (unsigned long long)want->all_image_info_addr,
        (unsigned long long)want->all_image_info_size);
    return ok;
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);   // rows reach guest.log even when a call hangs and the harness kills the probe
    struct task_dyld_info self, got;
    kern_return_t kr = dyld_info(mach_task_self(), &self);
    printf("ROW self kr=%d addr=0x%llx size=%llu format=%d\n", kr, (unsigned long long)self.all_image_info_addr,
        (unsigned long long)self.all_image_info_size, self.all_image_info_format);
    if (kr != KERN_SUCCESS || self.all_image_info_addr == 0) {
        printf("FAIL self: no dyld info\nVERDICT task_dyld_info_fork FAIL\n");
        return 1;
    }

    int ready[2], answer[2], go[2];
    if (pipe(ready) || pipe(answer) || pipe(go)) return 1;
    pid_t pid = fork();
    if (pid < 0) return 1;
    if (pid == 0) {
        close(ready[0]);
        close(answer[0]);
        close(go[1]);
        char c;
        struct task_dyld_info mine;
        kern_return_t ckr = dyld_info(mach_task_self(), &mine);
        write(answer[1], &ckr, sizeof ckr);
        write(answer[1], &mine, sizeof mine);
        write(ready[1], "r", 1);
        read(go[0], &c, 1);   // stays alive while the parent asks about it
        _exit(0);
    }
    close(ready[1]);   // a child that exits before answering ends these reads
    close(answer[1]);
    close(go[0]);
    char c;
    int ok = 1;
    kern_return_t ckr = KERN_FAILURE;
    struct pollfd answered = {.fd = ready[0], .events = POLLIN};
    if (poll(&answered, 1, 10000) != 1) {
        printf("ROW child_self hung\nFAIL TASK_DYLD_INFO on the forked child's own task waited 10 s\n");
        kill(pid, SIGKILL);
        waitpid(pid, NULL, 0);
        printf("VERDICT task_dyld_info_fork FAIL\n");
        return 1;
    }
    if (read(ready[0], &c, 1) != 1 || read(answer[0], &ckr, sizeof ckr) != sizeof ckr ||
        read(answer[0], &got, sizeof got) != sizeof got) {
        printf("ROW child_self no answer\nFAIL the child did not answer\n");
        ok = 0;
    } else {
        ok &= same("child_self", ckr, &got, &self);
    }
    mach_port_t child = MACH_PORT_NULL;
    kr = task_for_pid(mach_task_self(), pid, &child);
    if (kr != KERN_SUCCESS) {
        printf("ROW child_port kr=%d\nFAIL no task port for the child\n", kr);
        ok = 0;
    } else {
        ok &= same("child_from_parent", dyld_info(child, &got), &got, &self);
    }
    write(go[1], "g", 1);
    waitpid(pid, NULL, 0);
    printf(ok ? "VERDICT task_dyld_info_fork PASS\n" : "VERDICT task_dyld_info_fork FAIL\n");
    return !ok;
}
