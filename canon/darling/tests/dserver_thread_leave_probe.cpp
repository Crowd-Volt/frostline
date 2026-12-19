// D373 host probe (SEC-2972-delta FU-1, FU-4): doWork's own throw (d369LeaveAndThrow) must first leave the thread as
// doneWorking does: not running (dtape_thread_exiting, no current thread), its lock and the suspend lock released, the
// waiters on _runningCondvar told. A dead thread (notifyDead resumed it to finish its call) is never run again after the
// throw, so it is also marked terminating and released, once. run_dserver_thread_leave_test.sh cuts the tree's real
// lambda out of src/thread.cpp and this file compiles it inside a model Thread. Each case runs in a forked child.
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <stdexcept>
#include <string>
#include <sys/wait.h>
#include <unistd.h>

typedef struct { int state; } libsimple_lock_t;

namespace Model {
int exiting, simpleUnlocks, releases, releasesWithLockHeld;
}
static void dtape_thread_exiting(void*) { ++Model::exiting; }
static void libsimple_lock_unlock(libsimple_lock_t*) { ++Model::simpleUnlocks; }

namespace DarlingServer {
#include D369_TYPE_INC

struct Thread;
static Thread* currentThreadVar;

struct RW {
    bool held = true;
    int unlocks = 0;
    void unlock() { held = false; ++unlocks; }
};
struct CV {
    int notifies = 0;
    void notify_all() { ++notifies; }
};

struct Thread {
    bool _running = true, _dead = false, _terminating = false;
    void* _dtapeThread = this;
    RW _rwlock;
    libsimple_lock_t suspendLock{0};
    libsimple_lock_t* unlockMeWhenSuspending = &suspendLock;
    CV _runningCondvar;
    void _scheduleRelease()
    {
        ++Model::releases;
        if (_rwlock.held) ++Model::releasesWithLockHeld;
    }
    void leave(const char* what)
    {
#include LEAVE_INC
        d369LeaveAndThrow(what);
    }
};
}

using DarlingServer::Thread;

// returns the throw's what(), or "" when nothing (or something else) was thrown
static std::string leave(Thread& t)
{
    DarlingServer::currentThreadVar = &t;
    try {
        t.leave("Thread has both a pending call and a pending continuation");
    } catch (const DarlingServer::D369ThreadLeft& e) {
        return e.what();
    } catch (...) {
    }
    return "";
}

static bool putBack(Thread& t)
{
    return !t._running && !t._rwlock.held && t._rwlock.unlocks == 1 && t._runningCondvar.notifies == 1 &&
        t.unlockMeWhenSuspending == nullptr && Model::simpleUnlocks == 1;
}

// a running, live thread: put back, the throw carries its reason, not released
static int running_thread_put_back()
{
    Thread t;
    if (leave(t).find("pending call and a pending continuation") == std::string::npos) return 1;
    if (!putBack(t) || Model::exiting != 1 || DarlingServer::currentThreadVar != nullptr) return 1;
    return Model::releases == 0 && !t._terminating ? 0 : 1;
}

// a thread that is not running: no second dtape_thread_exiting, the rest the same
static int idle_thread_put_back()
{
    Thread t;
    t._running = false;
    if (leave(t).empty() || !putBack(t)) return 1;
    return Model::exiting == 0 && Model::releases == 0 ? 0 : 1;
}

// FU-4: a dead thread is marked terminating and released once, after its lock is released
static int dead_thread_released()
{
    Thread t;
    t._dead = true;
    if (leave(t).empty() || !putBack(t)) return 1;
    return t._terminating && Model::releases == 1 && Model::releasesWithLockHeld == 0 ? 0 : 1;
}

// a dead thread already terminating (its release already scheduled) is not released twice
static int terminating_thread_not_released_again()
{
    Thread t;
    t._dead = t._terminating = true;
    if (leave(t).empty() || !putBack(t)) return 1;
    return Model::releases == 0 ? 0 : 1;
}

// no suspend lock to release: nothing unlocked
static int no_suspend_lock()
{
    Thread t;
    t.unlockMeWhenSuspending = nullptr;
    if (leave(t).empty()) return 1;
    return Model::simpleUnlocks == 0 && !t._rwlock.held && t._runningCondvar.notifies == 1 ? 0 : 1;
}

static int run(const char* name, int (*fn)())
{
    std::fflush(stdout);
    pid_t pid = fork();
    if (pid == 0) {
        alarm(5);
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
    fail |= run("leave-puts-a-running-thread-back", running_thread_put_back);
    fail |= run("leave-puts-an-idle-thread-back", idle_thread_put_back);
    fail |= run("leave-releases-a-dead-thread", dead_thread_released);
    fail |= run("leave-releases-a-terminating-thread-once", terminating_thread_not_released_again);
    fail |= run("leave-without-a-suspend-lock", no_suspend_lock);
    return fail;
}
