// lab 3 v40: Indium/Iridium (DARLING mode) reference `_elfcalls`, which Darling's libsystem_kernel exports but the
// simulator SDK's stub libSystem does not. Indium is compiled with -D_elfcalls=fl_elfcalls; this resolves it at load.
#include <dlfcn.h>
struct elf_calls;
struct elf_calls* fl_elfcalls;
__attribute__((constructor(101))) static void fl_elfcalls_init(void) {
	struct elf_calls** p = (struct elf_calls**)dlsym(RTLD_DEFAULT, "_elfcalls");
	fl_elfcalls = p ? *p : 0;
}
