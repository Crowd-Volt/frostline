// arm-hello native probe: the declarations of Darling's tpidrro_emulation.h
void tpidrro_emulation_from_applep(const char** applep);
int tpidrro_emulation_handle(int linux_signum, void* info, void* ucontext);
void tpidrro_emulation_report_exit(int status);
