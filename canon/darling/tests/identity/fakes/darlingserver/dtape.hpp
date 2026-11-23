/* Host-test stand-in for the duct-tape calls the code under test makes (0BSD). A task is a counted object that is never
 * really freed: its last release marks it freed, so a read of a released task is counted (taskFaults), not a crash.
 * dtape_task_audit_token waits a little between its two looks at the task, so a release racing a reader lands inside
 * the read when the reader holds no reference. */
#ifndef IDENTITY_FAKE_DTAPE_HPP
#define IDENTITY_FAKE_DTAPE_HPP
#include <sys/types.h>
#include <atomic>
#include <cstdint>
#include <ctime>

typedef int dserver_rpc_architecture_t;

struct dtape_task {
	static constexpr uint32_t live = 0x7a5c11feu, freed = 0xdeadbeefu;
	std::atomic<uint32_t> magic{live};
	std::atomic<int> refs{1};
	dtape_task* parent = nullptr;
	int nsid = 0;
	uint32_t token[8] = {};
	bool sigexc = false;
	int resumed = 0;
};
typedef dtape_task dtape_task_t;
typedef int dtape_semaphore_t;

inline std::atomic<unsigned long> taskFaults{0};

inline dtape_task_t* dtape_task_create(dtape_task_t* parent, int nsid, void*, dserver_rpc_architecture_t) {
	auto t = new dtape_task;   // never deleted: see the header
	t->parent = parent;
	t->nsid = nsid;
	t->token[5] = (uint32_t)nsid;
	t->token[7] = 1;
	return t;
}

inline void dtape_task_retain(dtape_task_t* t) {
	if (t->magic.load() != dtape_task::live) {
		++taskFaults;
	}
	++t->refs;
}

inline void dtape_task_release(dtape_task_t* t) {
	if (t->magic.load() != dtape_task::live) {
		++taskFaults;
		return;
	}
	if (--t->refs == 0) {
		t->magic = dtape_task::freed;
	}
}

inline bool dtape_task_audit_token(dtape_task_t* t, uint32_t out[8]) {
	if (!t || !out) {
		return false;
	}
	bool fault = t->magic.load() != dtape_task::live;
	struct timespec pause = {0, 20000};
	nanosleep(&pause, nullptr);
	fault = fault || t->magic.load() != dtape_task::live;
	if (fault) {
		++taskFaults;
	}
	for (int i = 0; i < 8; ++i) {
		out[i] = t->token[i];
	}
	return true;
}

inline dtape_semaphore_t* dtape_semaphore_create(dtape_task_t*, int) { static dtape_semaphore_t s; return &s; }
inline void dtape_semaphore_destroy(dtape_semaphore_t*) {}
inline void dtape_task_set_sigexc_enabled(dtape_task_t* t, bool on) { t->sigexc = on; }
inline void dtape_task_try_resume(dtape_task_t* t) { ++t->resumed; }

/* debug_list_*: every task has three ports */
typedef struct { uint32_t name; uint32_t rights; uint32_t refs; uint64_t messages; } dtape_debug_port_t;
typedef struct { int sender; uint64_t size; } dtape_debug_message_t;
typedef struct { int pid; uint64_t port_count; } dserver_debug_process_t;
typedef struct { uint32_t port_name; uint32_t rights; uint32_t refs; uint64_t messages; } dserver_debug_port_t;
typedef struct { int sender; uint64_t size; } dserver_debug_message_t;
typedef bool (*dtape_debug_port_iterator_f)(void* context, const dtape_debug_port_t* port);
typedef bool (*dtape_debug_message_iterator_f)(void* context, const dtape_debug_message_t* message);

inline uint64_t dtape_debug_task_port_count(dtape_task_t*) { return 3; }
inline uint64_t dtape_debug_task_list_ports(dtape_task_t*, dtape_debug_port_iterator_f it, void* ctx) {
	for (uint32_t i = 0; i < 3; ++i) {
		dtape_debug_port_t p = { 0x103 + 0x100 * i, 1, 1, 0 };
		it(ctx, &p);
	}
	return 3;
}
inline uint64_t dtape_debug_portset_list_members(dtape_task_t* t, uint32_t, dtape_debug_port_iterator_f it, void* ctx) {
	return dtape_debug_task_list_ports(t, it, ctx);
}
inline uint64_t dtape_debug_port_list_messages(dtape_task_t*, uint32_t, dtape_debug_message_iterator_f it, void* ctx) {
	dtape_debug_message_t m = { 7, 64 };
	it(ctx, &m);
	return 1;
}
#endif
