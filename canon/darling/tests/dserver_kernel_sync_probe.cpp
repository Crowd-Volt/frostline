// D370 host probe: Thread::kernelSync hands a callback to the kernel async runner and waits for it. A throwing callback must
// still mark the call done and its throw must reach the caller (upstream darlingserver #236, 8e71d5b35): on a runner that
// drops throws (upstream #192, modelled here) the caller waited forever, and on this tree's runner, which has no catch, the
// throw ended the server away from its caller. And the runner must notify while it holds the completion lock, or the caller can see
// `done`, return and destroy its condition variable before the notify (upstream c6c6528fd). run_dserver_kernel_sync_test.sh
// cuts the tree's real kernelSync out of src/thread.cpp into kernel_sync.inc, and this file compiles it with `std` naming
// the model types below. Each case runs in a forked child with an alarm, so a caller that waits forever fails instead of
// hanging the core build.
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <functional>
#include <mutex>
#include <thread>
#include <utility>
#include <sys/wait.h>
#include <unistd.h>

namespace Model {
std::atomic<bool> controlled{false};            // the lifetime case: the runner waits after its unlock (see mutex::unlock)
std::atomic<const void*> destroyedCondvar{nullptr};
std::atomic<bool> notifiedDestroyed{false};
std::thread::id caller;
std::thread worker;
bool oneThread = false;                         // the caller is the thread that runs the jobs (Server::runReady)
std::function<void()> ready;
}

// the types kernelSync names as std::, compiled from the tree's body with `#define std Types`
namespace Types {
using ::std::function;
using ::std::unique_lock;
using ::std::exception_ptr;
using ::std::current_exception;
using ::std::rethrow_exception;

class mutex {
    ::std::mutex native;
public:
    void lock() { native.lock(); }
    bool try_lock() { return native.try_lock(); }
    // The runner's unlock: in the lifetime case it then lets the caller finish (return and destroy its condition variable)
    // before it goes on, the ordering that lets a notify after the unlock reach a destroyed condition variable.
    void unlock()
    {
        native.unlock();
        if (Model::controlled && ::std::this_thread::get_id() != Model::caller) {
            auto end = ::std::chrono::steady_clock::now() + ::std::chrono::seconds(2);
            while (!Model::destroyedCondvar && ::std::chrono::steady_clock::now() < end)
                ::std::this_thread::sleep_for(::std::chrono::milliseconds(1));
        }
    }
};

class condition_variable {
    ::std::condition_variable_any native;
public:
    ~condition_variable() { Model::destroyedCondvar = this; }
    // An allowed spurious wake: the caller checks its predicate every millisecond, with the lock dropped in between, so it
    // can see `done` without any notify.
    template <class Lock, class Pred> void wait(Lock& lock, Pred pred)
    {
        while (!pred()) {
            lock.unlock();
            ::std::this_thread::sleep_for(::std::chrono::milliseconds(1));
            lock.lock();
        }
    }
    void notify_all()
    {
        // compares the address only: once destroyed, this object is never touched
        if (Model::destroyedCondvar.load() == this) { Model::notifiedDestroyed = true; return; }
        native.notify_all();
    }
};
}

namespace DarlingServer {
// the server's: runs what is ready when the calling thread is the one that does so, and says whether there was anything
struct Server {
    static Server& sharedInstance() { static Server server; return server; }
    bool runReady(size_t)
    {
        if (!Model::ready) return false;
        auto fn = ::std::exchange(Model::ready, nullptr);
        try { fn(); } catch (...) {}
        return true;
    }
};
struct Thread {
    // a runner that drops a throw (upstream #192), so a throw kernelSync loses shows as a caller still waiting at the alarm
    static void kernelAsync(::std::function<void()> fn)
    {
        if (Model::oneThread) {
            Model::ready = ::std::move(fn);
            return;
        }
        Model::worker = ::std::thread([fn = ::std::move(fn)] {
            try { fn(); } catch (...) {}
        });
    }
    static void kernelSync(::std::function<void()> fn);
};
}

#define std Types
#include KERNEL_SYNC_INC
#undef std

static void finish() { if (Model::worker.joinable()) Model::worker.join(); }

static int returns_value()
{
    int calls = 0, result = 0;
    DarlingServer::Thread::kernelSync([&] { ++calls; result = 42; });
    finish();
    return calls == 1 && result == 42 ? 0 : 1;
}

static int throw_reaches_caller()
{
    int calls = 0;
    try {
        DarlingServer::Thread::kernelSync([&] { ++calls; throw 73; });   // not a std::exception, as upstream's test
    } catch (int v) {
        finish();
        if (v != 73 || calls != 1) return 1;
        return returns_value();   // and the next call still completes
    } catch (...) {
        finish();
        return 1;
    }
    finish();
    return 1;   // returned with no throw
}

static int notify_before_return()
{
    Model::controlled = true;
    DarlingServer::Thread::kernelSync([] {});
    finish();
    if (!Model::destroyedCondvar) return 2;   // the case did not run as modelled
    return Model::notifiedDestroyed ? 1 : 0;
}

static int one_thread()   // nobody else runs the job: a caller that only waits waits for ever
{
    Model::oneThread = true;
    return returns_value() || throw_reaches_caller();
}

static int run(const char* name, int (*fn)())
{
    std::fflush(stdout);
    pid_t pid = fork();
    if (pid == 0) {
        alarm(5);
        Model::caller = std::this_thread::get_id();
        std::fflush(stdout);
        _exit(fn());
    }
    int st = 0;
    waitpid(pid, &st, 0);
    if (WIFSIGNALED(st) && WTERMSIG(st) == SIGALRM) { std::printf("FAIL %s (the caller still waits after 5 s)\n", name); return 1; }
    if (WIFSIGNALED(st)) { std::printf("FAIL %s (signal %d)\n", name, WTERMSIG(st)); return 1; }
    int rc = WEXITSTATUS(st);
    std::printf("%s %s\n", rc == 0 ? "PASS" : rc == 2 ? "INCONCLUSIVE" : "FAIL", name);
    return rc == 1;
}

int main()
{
    int fail = 0;
    fail |= run("kernel-sync-returns-the-callbacks-work", returns_value);
    fail |= run("kernel-sync-throw-reaches-the-caller", throw_reaches_caller);
    fail |= run("kernel-sync-notifies-before-the-caller-can-return", notify_before_return);
    fail |= run("kernel-sync-runs-the-job-when-its-caller-is-the-runner", one_thread);
    return fail;
}
