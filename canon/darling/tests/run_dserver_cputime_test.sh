#!/usr/bin/env bash
# D483: darlingserver /proc stat CPU-time parser, live vs terminated task thread times, and dtape_thread_cpu_usage.
set -euo pipefail
darling=$(realpath "${1:?usage: run_dserver_cputime_test.sh DARLING_TREE}")
ds="$darling/src/external/darlingserver"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT

# Extract readStatCpuTicks, ticksToUs, dtape_hook_thread_get_cpu_times, dtape_hook_task_get_cpu_times from server.cpp
python3 - "$ds/src/server.cpp" "$ds/duct-tape/src/thread.c" "$tmp/server_cpu.inc" "$tmp/thread_cpu.inc" <<'PY'
import sys
srv = open(sys.argv[1]).read()
thr = open(sys.argv[2]).read()

start = srv.index("static bool readStatCpuTicks(")
end = srv.index("\tstatic int dtape_hook_thread_send_signal(", start)
open(sys.argv[3], "w").write(srv[start:end])

tstart = thr.index("static integer_t dtape_thread_cpu_usage(")
tend = thr.index("kern_return_t thread_info(", tstart)
open(sys.argv[4], "w").write(thr[tstart:tend])
PY

cat > "$tmp/probe.cpp" <<'CPP'
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <fcntl.h>
#include <memory>
#include <pthread.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

typedef int integer_t;
#define TH_USAGE_SCALE 1000
struct dtape_cpu_times_t { uint64_t user_us; uint64_t system_us; uint64_t age_us; };
struct dtape_thread_t { uint64_t cpu_usage_time_us; uint64_t cpu_usage_age_us; integer_t cpu_usage; };

namespace DarlingServer {
struct Process {
    pid_t _id;
    pid_t id() const { return _id; }
};
struct Thread {
    pid_t _id;
    std::shared_ptr<Process> _proc;
    pid_t id() const { return _id; }
    std::shared_ptr<Process> process() const { return _proc; }
};
}

struct Hooks {
#include "server_cpu.inc"
};

#include "thread_cpu.inc"

static std::atomic<bool> stopBurn{false};
static std::atomic<pid_t> burnTid{0};

static void* burner(void*) {
    burnTid.store(static_cast<pid_t>(syscall(SYS_gettid)), std::memory_order_release);
    volatile unsigned long x = 0;
    while (!stopBurn.load(std::memory_order_relaxed)) {
        x++;
    }
    return nullptr;
}

#define CHECK(cond, msg) do { if (!(cond)) { std::printf("FAIL %s (line %d)\n", msg, __LINE__); return 1; } else { std::printf("PASS %s\n", msg); } } while (0)

int main() {
    auto proc = std::make_shared<DarlingServer::Process>();
    proc->_id = getpid();

    pthread_t th;
    if (pthread_create(&th, nullptr, burner, nullptr) != 0) return 2;
    while (burnTid.load(std::memory_order_acquire) == 0) usleep(1000);
    // Burn CPU for 400 ms so tick accounting is clearly > 200 ms even under load
    struct timespec nap = { 0, 400000000 };
    nanosleep(&nap, nullptr);

    DarlingServer::Thread mockThread{ burnTid.load(), proc };
    dtape_cpu_times_t tt{};
    bool gotT = Hooks::dtape_hook_thread_get_cpu_times(&mockThread, &tt);
    double tSec = (tt.user_us + tt.system_us) / 1e6;
    dtape_thread_t dth{};
    integer_t usage = dtape_thread_cpu_usage(&dth, &tt);
    CHECK(gotT && tSec >= 0.2 && tSec <= 1.0, "live-thread-cpu-time");
    CHECK(usage > TH_USAGE_SCALE / 2 && usage <= TH_USAGE_SCALE, "live-thread-cpu-usage");

    dtape_cpu_times_t liveTask{};
    bool gotLive = Hooks::dtape_hook_task_get_cpu_times(proc.get(), false, &liveTask);
    double liveSec = (liveTask.user_us + liveTask.system_us) / 1e6;
    CHECK(gotLive && liveSec >= 0.2, "task-live-threads-cpu-time");

    stopBurn.store(true, std::memory_order_release);
    pthread_join(th, nullptr);
    struct timespec settle = { 0, 30000000 };
    nanosleep(&settle, nullptr);

    dtape_cpu_times_t endedTask{}, afterLive{};
    bool gotEnded = Hooks::dtape_hook_task_get_cpu_times(proc.get(), true, &endedTask);
    Hooks::dtape_hook_task_get_cpu_times(proc.get(), false, &afterLive);
    double endedSec = (endedTask.user_us + endedTask.system_us) / 1e6;
    double afterLiveSec = (afterLive.user_us + afterLive.system_us) / 1e6;
    CHECK(gotEnded && endedSec >= 0.2 && afterLiveSec < 0.15, "task-terminated-threads-cpu-time");

    // Verify comm with spaces & parentheses parses properly via a temp file
    char path[] = "/tmp/d483-stat-XXXXXX";
    int fd = mkstemp(path);
    if (fd < 0) return 2;
    const char* sample = "123 (app (v2) helper) S 1 1 1 0 -1 0 0 0 0 0 42 13 0 0 20 0 2 0 1000 0 0\n";
    if (write(fd, sample, std::strlen(sample)) != static_cast<ssize_t>(std::strlen(sample))) return 2;
    close(fd);
    uint64_t u = 0, s = 0, b = 0;
    bool parsed = Hooks::readStatCpuTicks(path, u, s, b);
    unlink(path);
    CHECK(parsed && u == 42 && s == 13 && b == 1000, "stat-comm-with-parens-and-spaces");
    return 0;
}
CPP

"${CXX:-c++}" -std=gnu++17 -O2 -Wall -Wextra -Werror -pthread -I"$tmp" "$tmp/probe.cpp" -o "$tmp/probe"
"$tmp/probe"
