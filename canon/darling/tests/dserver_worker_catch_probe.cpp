// D369 host probe: Server::_worker runs a thread's doWork. It must catch D369ThreadLeft, which doWork throws only after it
// has left the thread, end that thread's process and go on; and it must catch nothing else, because any other throw left
// state that was not put back (SEC-2972 F2), so it still ends the server. run_dserver_worker_catch_test.sh cuts the tree's
// real _worker out of src/server.cpp and D369ThreadLeft out of internal-include/darlingserver/thread.hpp, and this file
// compiles them against model types, with kill and dprintf recorded rather than done. Each case runs in a forked child.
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
#include <sys/wait.h>
#include <unistd.h>

namespace Model {
int kills, killedPid, killedSignal;
std::vector<std::string> logs;
int throwWhat;   // 0 nothing, 1 D369ThreadLeft, 2 std::runtime_error, 3 an int
}

static int model_kill(int pid, int sig) { ++Model::kills; Model::killedPid = pid; Model::killedSignal = sig; return 0; }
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
#define dprintf model_dprintf

namespace DarlingServer {
#include D369_TYPE_INC

struct Process {
    int pid;
    int id() const { return pid; }
    static std::shared_ptr<Process> kernelProcess()
    {
        static auto k = std::make_shared<Process>(Process{0});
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
#undef dprintf

static std::shared_ptr<DarlingServer::Thread> threadOf(int pid)
{
    auto t = std::make_shared<DarlingServer::Thread>();
    t->proc = pid ? std::make_shared<DarlingServer::Process>(DarlingServer::Process{pid}) : DarlingServer::Process::kernelProcess();
    return t;
}

// the worker's own throw ends the thread's process (SIGKILL) and is logged; the worker returns
static int left_is_caught()
{
    Model::throwWhat = 1;
    DarlingServer::Server()._worker(threadOf(4242));
    if (Model::kills != 1 || Model::killedPid != 4242 || Model::killedSignal != SIGKILL) return 1;
    if (Model::logs.size() != 1 || Model::logs[0].find("d369-work-threw pid=4242 ") == std::string::npos) return 1;
    return 0;
}

// on the kernel process nothing is killed
static int kernel_process_not_killed()
{
    Model::throwWhat = 1;
    DarlingServer::Server()._worker(threadOf(0));
    return Model::kills == 0 && Model::logs.size() == 1 ? 0 : 1;
}

// logs: the first 8, then powers of two (40 throws: 1-8, 16, 32)
static int logs_are_bounded()
{
    Model::throwWhat = 1;
    for (int i = 0; i < 40; i++) DarlingServer::Server()._worker(threadOf(4242));
    return Model::kills == 40 && Model::logs.size() == 10 ? 0 : 1;
}

// any other throw is not the worker's to catch: it leaves the worker (and, on a server, ends it)
static int other_throw_passes(int what)
{
    Model::throwWhat = what;
    try {
        DarlingServer::Server()._worker(threadOf(4242));
    } catch (...) {
        return Model::kills == 0 && Model::logs.empty() ? 0 : 1;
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
        return Model::kills == 0 ? 0 : 1;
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
    fail |= run("worker-logs-the-first-8-then-powers-of-two", logs_are_bounded);
    fail |= run("worker-leaves-a-runtime-error-to-end-the-server", runtime_error_passes);
    fail |= run("worker-leaves-a-non-std-throw-to-end-the-server", non_std_throw_passes);
    fail |= run("worker-strict-rethrows", strict_rethrows);
    return fail;
}
