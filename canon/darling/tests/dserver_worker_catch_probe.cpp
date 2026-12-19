// D369 host probe: Server::_worker runs a thread's doWork. It must catch D369ThreadLeft, which doWork throws only after it
// has left the thread, end that thread's process and go on; and it must catch nothing else, because any other throw left
// state that was not put back (SEC-2972 F2), so it still ends the server. D373 (SEC-2972 F3): the process is ended by its
// own pidfd (pidfd_send_signal), never by its number, and not at all once it has exited or when it is the kernel process
// (pid -1, as process.cpp gives it; SEC-2972-delta FU-2). run_dserver_worker_catch_test.sh cuts the tree's real _worker
// out of src/server.cpp and D369ThreadLeft out of internal-include/darlingserver/thread.hpp, and this file compiles them
// against model types, with kill, syscall and dprintf recorded rather than done. Each case runs in a forked child.
#include <atomic>
#include <csignal>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

namespace Model {
int kills;                                  // kill(): the probe wants none (D373)
int signals, signalledFD, signalledSignal;  // pidfd_send_signal
std::vector<std::string> logs;
int throwWhat;   // 0 nothing, 1 D369ThreadLeft, 2 std::runtime_error, 3 an int
}

static int model_kill(int, int) { ++Model::kills; return 0; }
static long model_syscall(long nr, ...)
{
    va_list ap;
    va_start(ap, nr);
    int fd = va_arg(ap, int);
    int sig = va_arg(ap, int);
    va_end(ap);
    if (nr != SYS_pidfd_send_signal) return -1;
    ++Model::signals;
    Model::signalledFD = fd;
    Model::signalledSignal = sig;
    return 0;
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
#define kill model_kill
#define syscall model_syscall
#define dprintf model_dprintf

namespace DarlingServer {
#include D369_TYPE_INC

struct Process {
    int pid, fd;
    bool exited;
    int id() const { return pid; }
    int lifetimeFD() const { return fd; }
    bool linuxProcessExited() const { return exited; }
    static std::shared_ptr<Process> kernelProcess()
    {
        static auto k = std::make_shared<Process>(Process{-1, -1, false});   // process.cpp: the kernel process's pid is -1
        return k;
    }
};

struct Thread {
    std::shared_ptr<Process> proc;
    std::shared_ptr<Process> process() const { return proc; }
    void doWork()
    {
        switch (Model::throwWhat) {
        case 1: throw D369ThreadLeft("Need to schedule interrupt for processing, but thread has pending call");
        case 2: throw std::runtime_error("stackPool.allocate: mmap failed");
        case 3: throw 73;
        }
    }
};

struct Server {
    void _worker(std::shared_ptr<Thread> thread);
};
}

void dserver_worker_fatal_altstack(void) {}

#include WORKER_INC
#undef kill
#undef syscall
#undef dprintf

static std::shared_ptr<DarlingServer::Thread> threadOf(int pid, bool exited = false)
{
    auto t = std::make_shared<DarlingServer::Thread>();
    t->proc = pid ? std::make_shared<DarlingServer::Process>(DarlingServer::Process{pid, 77, exited}) : DarlingServer::Process::kernelProcess();
    return t;
}

// the worker's own throw ends the thread's process (SIGKILL, by its pidfd) and is logged; the worker returns
static int left_is_caught()
{
    Model::throwWhat = 1;
    DarlingServer::Server()._worker(threadOf(4242));
    if (Model::signals != 1 || Model::signalledFD != 77 || Model::signalledSignal != SIGKILL || Model::kills != 0) return 1;
    if (Model::logs.size() != 1 || Model::logs[0].find("d369-work-threw pid=4242 ") == std::string::npos) return 1;
    return 0;
}

// on the kernel process nothing is signalled
static int kernel_process_not_killed()
{
    Model::throwWhat = 1;
    DarlingServer::Server()._worker(threadOf(0));
    return Model::signals == 0 && Model::kills == 0 && Model::logs.size() == 1 ? 0 : 1;
}

// FU-2: a process that is not the kernel process but has pid -1 is not signalled either (the `pid > 0` guard alone)
static int pid_minus_one_not_killed()
{
    Model::throwWhat = 1;
    auto t = std::make_shared<DarlingServer::Thread>();
    t->proc = std::make_shared<DarlingServer::Process>(DarlingServer::Process{-1, -1, false});
    DarlingServer::Server()._worker(t);
    return Model::signals == 0 && Model::kills == 0 ? 0 : 1;
}

// D373 (F3): a process that has already exited is not signalled (its number may be another process's by now)
static int exited_process_not_killed()
{
    Model::throwWhat = 1;
    DarlingServer::Server()._worker(threadOf(4242, true));
    return Model::signals == 0 && Model::kills == 0 && Model::logs.size() == 1 ? 0 : 1;
}

// logs: the first 8, then powers of two (40 throws: 1-8, 16, 32)
static int logs_are_bounded()
{
    Model::throwWhat = 1;
    for (int i = 0; i < 40; i++) DarlingServer::Server()._worker(threadOf(4242));
    return Model::signals == 40 && Model::logs.size() == 10 ? 0 : 1;
}

// any other throw is not the worker's to catch: it leaves the worker (and, on a server, ends it)
static int other_throw_passes(int what)
{
    Model::throwWhat = what;
    try {
        DarlingServer::Server()._worker(threadOf(4242));
    } catch (...) {
        return Model::signals == 0 && Model::kills == 0 && Model::logs.empty() ? 0 : 1;
    }
    return 1;   // swallowed
}
static int runtime_error_passes() { return other_throw_passes(2); }
static int non_std_throw_passes() { return other_throw_passes(3); }

// DARLINGSERVER_STRICT=1: the worker's own throw is rethrown, nothing killed
static int strict_rethrows()
{
    setenv("DARLINGSERVER_STRICT", "1", 1);
    Model::throwWhat = 1;
    try {
        DarlingServer::Server()._worker(threadOf(4242));
    } catch (const DarlingServer::D369ThreadLeft&) {
        return Model::signals == 0 && Model::kills == 0 ? 0 : 1;
    }
    return 1;
}

static int run(const char* name, int (*fn)())
{
    std::fflush(stdout);
    pid_t pid = fork();
    if (pid == 0) {
        alarm(5);
        unsetenv("DARLINGSERVER_STRICT");
        _exit(fn());
    }
    int st = 0;
    waitpid(pid, &st, 0);
    int rc = WIFEXITED(st) ? WEXITSTATUS(st) : 1;
    if (WIFSIGNALED(st)) std::printf("FAIL %s (signal %d)\n", name, WTERMSIG(st));
    else std::printf("%s %s\n", rc == 0 ? "PASS" : "FAIL", name);
    return rc != 0;
}

int main()
{
    int fail = 0;
    fail |= run("worker-catches-its-own-throw-and-kills-the-process", left_is_caught);
    fail |= run("worker-kills-no-kernel-process", kernel_process_not_killed);
    fail |= run("worker-kills-no-pid-minus-one", pid_minus_one_not_killed);
    fail |= run("worker-kills-no-exited-process", exited_process_not_killed);
    fail |= run("worker-logs-the-first-8-then-powers-of-two", logs_are_bounded);
    fail |= run("worker-leaves-a-runtime-error-to-end-the-server", runtime_error_passes);
    fail |= run("worker-leaves-a-non-std-throw-to-end-the-server", non_std_throw_passes);
    fail |= run("worker-strict-rethrows", strict_rethrows);
    return fail;
}
