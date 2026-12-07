// Run in a Darling guest against the candidate native core (D313).
//
// Two commpage fields XNU fills and mldr did not:
// - _COMM_PAGE_NCPUS (0x022), the CPU count. It is the kNumCPUs byte (bits 16-23) of the 32-bit capabilities word at
//   0x020. mldr wrote the byte and then stored the word over it with those bits clear, so every reader of the count
//   (the byte, or _NumCPUs() from either capabilities word) saw 0 CPUs.
// - _COMM_PAGE_CACHE_LINESIZE (0x026), the cache line size, which XNU derives from the kCache bit. mldr never wrote it.
#include <stdint.h>
#include <stdio.h>
#include <sys/sysctl.h>

#define COMM_PAGE(off) (0x0000000FFFFFC000ULL + (off))
#define COMM_PAGE_CPU_CAPABILITIES64 ((volatile uint64_t*) (uintptr_t) COMM_PAGE(0x010))
#define COMM_PAGE_CPU_CAPABILITIES ((volatile uint32_t*) (uintptr_t) COMM_PAGE(0x020))
#define COMM_PAGE_NCPUS ((volatile uint8_t*) (uintptr_t) COMM_PAGE(0x022))
#define COMM_PAGE_CACHE_LINESIZE ((volatile uint16_t*) (uintptr_t) COMM_PAGE(0x026))
#define kCache32 0x10
#define kCache64 0x20
#define kCache128 0x40
#define kUP 0x8000
#define kNumCPUs 0x00FF0000
#define kNumCPUsShift 16

static int line_of(uint64_t caps)
{
    uint64_t bits = caps & (kCache32 | kCache64 | kCache128);
    return bits == kCache32 ? 32 : bits == kCache64 ? 64 : bits == kCache128 ? 128 : 0;
}

int main(void)
{
    uint64_t caps64 = *COMM_PAGE_CPU_CAPABILITIES64;
    uint32_t caps32 = *COMM_PAGE_CPU_CAPABILITIES;
    int ncpus = *COMM_PAGE_NCPUS;
    int num64 = (int) ((caps64 & kNumCPUs) >> kNumCPUsShift);
    int num32 = (int) ((caps32 & kNumCPUs) >> kNumCPUsShift);
    int linesize = *COMM_PAGE_CACHE_LINESIZE;
    int hw_ncpu = 0;
    size_t len = sizeof(hw_ncpu);
    if (sysctlbyname("hw.ncpu", &hw_ncpu, &len, NULL, 0) != 0)
        hw_ncpu = -1;
    int want_cpus = hw_ncpu > 0xFF ? 0xFF : hw_ncpu;
    printf("ROW caps64=0x%llx caps=0x%x ncpus=%d numcpus64=%d numcpus=%d hw.ncpu=%d linesize=%d line_bit=%d\n",
        (unsigned long long) caps64, caps32, ncpus, num64, num32, hw_ncpu, linesize, line_of(caps64));

    int cpus_ok = want_cpus > 0 && ncpus == want_cpus && num64 == want_cpus && num32 == want_cpus
        && !!(caps64 & kUP) == (want_cpus == 1);
    int line_ok = line_of(caps64) != 0 && linesize == line_of(caps64);
    if (!cpus_ok)
        printf("FAIL the commpage's CPU count is %d (byte) / %d / %d (capabilities64 / capabilities), hw.ncpu is %d\n",
            ncpus, num64, num32, hw_ncpu);
    if (!line_ok)
        printf("FAIL the commpage's cache line size field is %d, its capability bit says %d\n", linesize,
            line_of(caps64));
    int ok = cpus_ok && line_ok;
    printf(ok ? "VERDICT commpage_cpu_fields PASS\n" : "VERDICT commpage_cpu_fields FAIL\n");
    return !ok;
}
