// D373 host probe (SEC-2972 F1): no throw crosses into the duct-tape. The memory hooks answer every throw with their
// failure value (a system_error silently, as before; anything else logged, the first 8 then powers of two), and every
// hook-table entry runs through D373Guarded, which is noexcept and aborts, naming the hook, on a throw. SEC-3512 N1 and its
// delta D2/D4: the memory-info hook answers a dead process's ESRCH (a guest's task_info on an exited child) with false (its
// task_info then fails as XNU's does), through the guard, and leaves any other throw, another errno too, to it. D3: the
// tree's real Process::memoryInfo reads a live process's statm, and a reaped one's missing statm is ESRCH, not stack bytes.
// run_dserver_hook_guard_test.sh cuts the tree's real memory hooks and d373HookFailed out of src/server.cpp, and
// Process::memoryInfo out of src/process.cpp (renamed RealProcess::), and includes its internal-include/darlingserver/utility.hpp;
// this file compiles the hooks against a model Process whose calls throw, and memoryInfo against a bare one.
// Each case runs in a forked child.
#include <atomic>
#include <cerrno>
#include <csignal>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <type_traits>
#include <vector>
#include <fcntl.h>
#include <sys/wait.h>
#include <unistd.h>

#include UTILITY_INC   // before the model dprintf: the guard's abort log goes to the real stderr

namespace Model {
std::vector<std::string> logs;
int mode;   // 0 returns, 1 system_error (ESRCH from memoryInfo), 2 runtime_error, 3 an int, 4 memoryInfo's system_error EIO
}
static int model_dprintf(int fd, const char* fmt, ...)
{
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    if (fd == 2) Model::logs.emplace_back(b);
    return n;
}
#define dprintf model_dprintf

typedef int dtape_memory_flags_t;
typedef struct {
    uint64_t virtual_size, resident_size, page_size, region_count, resident_size_peak, internal_size, external_size, swapped_size;
} dtape_memory_info_t;
enum { dtape_memory_flag_fixed = 1, dtape_memory_flag_overwrite = 2, dtape_memory_flag_private = 4 };

namespace DarlingServer {
struct Process {
    void act() const
    {
        switch (Model::mode) {
        case 1: throw std::system_error(ENOMEM, std::generic_category(), "S2C mmap call failed");
        case 2: throw std::runtime_error("Invalid S2C reply: unxpected size");
        case 3: throw 73;
        }
    }
    struct MemoryInfo {
        uint64_t virtualSize, residentSize, pageSize, regionCount, residentSizePeak, internalSize, externalSize, swappedSize;
    };
    MemoryInfo memoryInfo() const
    {
        if (Model::mode == 1) throw std::system_error(ESRCH, std::generic_category(), "dead process; can't call memoryInfo");
        if (Model::mode == 4) throw std::system_error(EIO, std::generic_category(), "statm read failed");
        act();
        return {40960, 12288, 4096, 7};
    }
    uintptr_t allocatePages(size_t, int, uintptr_t, bool, bool) { act(); return 0x1000; }
    void freePages(uintptr_t, size_t) { act(); }
    uintptr_t mapFile(int, size_t, int, uintptr_t, size_t, bool, bool) { act(); return 0x2000; }
    void changeProtection(uintptr_t, size_t, int) { act(); }
    void syncMemory(uintptr_t, size_t, int) { act(); }
};
}

#include FAILED_INC
struct DTapeHooks {
#include HOOKS_INC
};
#undef dprintf

struct RealProcess {
    pid_t _pid;
    bool dead;
    bool isDead() const { return dead; }
    struct MemoryInfo {
        uint64_t virtualSize, residentSize, pageSize, regionCount, residentSizePeak, internalSize, externalSize, swappedSize;
    };
    MemoryInfo memoryInfo() const;
};
#include MEMINFO_INC

static DarlingServer::Process proc;

// every hook once: {its result, the failure it must give}
static bool allFail(const char* expectLog)
{
    size_t logs = Model::logs.size();
    bool ok = DTapeHooks::dtape_hook_task_allocate_pages(&proc, 1, 3, 0, 0) == 0 &&
        DTapeHooks::dtape_hook_task_free_pages(&proc, 0x1000, 1) == -1 &&
        DTapeHooks::dtape_hook_task_map_file(&proc, 3, 1, 1, 0, 0, 0) == 0 &&
        DTapeHooks::dtape_hook_task_change_protection(&proc, 0x1000, 1, 1) == false &&
        DTapeHooks::dtape_hook_task_sync_memory(&proc, 0x1000, 4096, 0) == false;
    if (!ok) return false;
    if (!expectLog) return Model::logs.size() == logs;
    if (Model::logs.size() != logs + 5) return false;
    const char* hooks[] = {"task_allocate_pages", "task_free_pages", "task_map_file", "task_change_protection", "task_sync_memory"};
    for (int i = 0; i < 5; i++) {
        const std::string& l = Model::logs[logs + i];
        if (l.find(std::string("d373-hook-failed hook=") + hooks[i] + " ") == std::string::npos || l.find(expectLog) == std::string::npos) return false;
    }
    return true;
}

static int hooks_succeed()
{
    Model::mode = 0;
    return DTapeHooks::dtape_hook_task_allocate_pages(&proc, 1, 3, 0, 0) == 0x1000 &&
        DTapeHooks::dtape_hook_task_free_pages(&proc, 0x1000, 1) == 0 &&
        DTapeHooks::dtape_hook_task_map_file(&proc, 3, 1, 1, 0, 0, 0) == 0x2000 &&
        DTapeHooks::dtape_hook_task_change_protection(&proc, 0x1000, 1, 1) &&
        DTapeHooks::dtape_hook_task_sync_memory(&proc, 0x1000, 4096, 0) && Model::logs.empty() ? 0 : 1;
}
static int system_error_fails_silently() { Model::mode = 1; return allFail(nullptr) ? 0 : 1; }
static int runtime_error_fails_logged() { Model::mode = 2; return allFail("what=Invalid S2C reply") ? 0 : 1; }
static int non_std_throw_fails_logged() { Model::mode = 3; return allFail("(not a std::exception)") ? 0 : 1; }
static int failures_log_bounded()
{
    Model::mode = 2;
    for (int i = 0; i < 40; i++) DTapeHooks::dtape_hook_task_allocate_pages(&proc, 1, 3, 0, 0);
    return Model::logs.size() == 10 ? 0 : 1;   // 1-8, 16, 32
}

// the table's guard: a hook that returns passes its value through; one that throws aborts, named
static int guarded_answer(int x) { return x + 1; }
static void guarded_thrower(int) { throw std::runtime_error("timerfd_settime failed"); }
static int guard_passes_values()
{
    static_assert(noexcept(DarlingServer::D373Guarded<guarded_answer>::call(1)), "the guard is noexcept");
    return DarlingServer::D373Guarded<guarded_answer>::call(41) == 42 ? 0 : 1;
}
static int guard_aborts_named()
{
    DarlingServer::D373Guarded<guarded_thrower>::call(1);
    return 0;   // not reached when it holds
}

// N1: through the table's guard, as the duct-tape calls it
static bool memoryInfoGuarded(dtape_memory_info_t& info)
{
    static_assert(std::is_same<decltype(DTapeHooks::dtape_hook_task_get_memory_info(nullptr, nullptr)), bool>::value,
                  "the memory-info hook says whether it answered");
    return DarlingServer::D373Guarded<DTapeHooks::dtape_hook_task_get_memory_info>::call(&proc, &info);
}
static int memory_info_passes_values()
{
    Model::mode = 0;
    dtape_memory_info_t info{1, 1, 1, 1};
    return memoryInfoGuarded(info) && info.virtual_size == 40960 && info.resident_size == 12288 && info.page_size == 4096 &&
        info.region_count == 7 ? 0 : 1;
}
static int memory_info_of_a_dead_process_fails()
{
    Model::mode = 1;
    dtape_memory_info_t info{1, 1, 1, 1};   // a caller's stack bytes: zeroed even on false (SEC-3512-delta2 E1)
    return !memoryInfoGuarded(info) && Model::logs.empty() && info.virtual_size == 0 && info.resident_size == 0 &&
        info.page_size == 0 && info.region_count == 0 ? 0 : 1;
}
static int memory_info_other_throw_aborts()
{
    Model::mode = 2;
    dtape_memory_info_t info{};
    memoryInfoGuarded(info);
    return 0;   // not reached when it holds
}
static int memory_info_other_errno_aborts()
{
    Model::mode = 4;
    dtape_memory_info_t info{};
    memoryInfoGuarded(info);
    return 0;   // not reached when it holds
}

// D3: the tree's real Process::memoryInfo
static int statm_of_a_live_process_is_read()
{
    auto info = RealProcess{getpid(), false}.memoryInfo();
    return info.virtualSize > 0 && info.residentSize > 0 && info.virtualSize % sysconf(_SC_PAGESIZE) == 0 &&
        info.pageSize == (uint64_t)sysconf(_SC_PAGESIZE) && info.regionCount == 0 ? 0 : 1;
}
static int esrchOf(pid_t pid, bool dead)
{
    try {
        auto info = RealProcess{pid, dead}.memoryInfo();
        std::printf("  got virtual=%#llx resident=%#llx\n", (unsigned long long)info.virtualSize, (unsigned long long)info.residentSize);
        return 1;
    } catch (const std::system_error& e) {
        return e.code().value() == ESRCH ? 0 : 1;
    }
}
static int statm_of_a_reaped_process_is_esrch()
{
    pid_t child = fork();
    if (child == 0) _exit(0);
    if (child < 0 || waitpid(child, nullptr, 0) != child) return 1;
    return esrchOf(child, false);   // /proc/<child> is gone and its pid not yet reused
}
static int memory_info_of_a_dead_process_is_esrch() { return esrchOf(getpid(), true); }
// SEC-3512-delta2 E3a: a zombie (exited, not yet reaped) reads statm 0 0: dead too
static int statm_of_a_zombie_is_esrch()
{
    pid_t child = fork();
    if (child == 0) _exit(0);
    if (child < 0) return 1;
    char path[64], state = 0;
    std::snprintf(path, sizeof path, "/proc/%d/stat", (int)child);
    for (int i = 0; i < 2000 && state != 'Z'; i++) {
        std::ifstream stat(path);
        std::string s;
        std::getline(stat, s);
        size_t close = s.rfind(')');
        state = close != std::string::npos && close + 2 < s.size() ? s[close + 2] : 0;
        if (state != 'Z') usleep(1000);
    }
    int rc = state == 'Z' ? esrchOf(child, false) : 1;
    waitpid(child, nullptr, 0);
    return rc;
}

// rc 0 = held; want_abort: the child must die by SIGABRT and its stderr name the hook (abort_names) and the throw (abort_what)
static const char* abort_names = "guarded_thrower";
static const char* abort_what = "timerfd_settime failed";
static int run(const char* name, int (*fn)(), bool want_abort = false)
{
    std::fflush(stdout);
    int p[2];
    if (pipe(p) != 0) return 1;
    pid_t pid = fork();
    if (pid == 0) {
        alarm(5);
        dup2(p[1], 2);
        close(p[0]);
        _exit(fn());
    }
    close(p[1]);
    std::string err;
    char b[512];
    ssize_t n;
    while ((n = read(p[0], b, sizeof b)) > 0) err.append(b, n);
    close(p[0]);
    int st = 0;
    waitpid(pid, &st, 0);
    bool ok;
    if (want_abort) {
        ok = WIFSIGNALED(st) && WTERMSIG(st) == SIGABRT && err.find("d373-hook-threw") != std::string::npos &&
            err.find(abort_names) != std::string::npos && err.find(abort_what) != std::string::npos;
    } else {
        ok = WIFEXITED(st) && WEXITSTATUS(st) == 0;
    }
    std::printf("%s %s\n", ok ? "PASS" : "FAIL", name);
    return !ok;
}

int main()
{
    int fail = 0;
    fail |= run("memory-hooks-pass-results-through", hooks_succeed);
    fail |= run("memory-hooks-fail-a-system-error-silently", system_error_fails_silently);
    fail |= run("memory-hooks-fail-a-runtime-error-logged", runtime_error_fails_logged);
    fail |= run("memory-hooks-fail-a-non-std-throw-logged", non_std_throw_fails_logged);
    fail |= run("memory-hook-failures-log-the-first-8-then-powers-of-two", failures_log_bounded);
    fail |= run("guard-passes-a-hooks-value", guard_passes_values);
    fail |= run("guard-aborts-on-a-throw-naming-the-hook", guard_aborts_named, true);
    fail |= run("memory-info-passes-values", memory_info_passes_values);
    fail |= run("memory-info-of-a-dead-process-fails", memory_info_of_a_dead_process_fails);
    abort_names = "dtape_hook_task_get_memory_info";
    abort_what = "Invalid S2C reply";
    fail |= run("memory-info-other-throw-aborts", memory_info_other_throw_aborts, true);
    abort_what = "statm read failed";
    fail |= run("memory-info-other-errno-aborts", memory_info_other_errno_aborts, true);
    fail |= run("statm-of-a-live-process-is-read", statm_of_a_live_process_is_read);
    fail |= run("statm-of-a-reaped-process-is-esrch", statm_of_a_reaped_process_is_esrch);
    fail |= run("memory-info-of-a-dead-process-is-esrch", memory_info_of_a_dead_process_is_esrch);
    fail |= run("statm-of-a-zombie-is-esrch", statm_of_a_zombie_is_esrch);
    return fail;
}
