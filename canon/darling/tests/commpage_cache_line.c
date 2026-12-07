// Run in a Darling guest against the candidate native core (D312).
//
// The commpage's cpu capabilities carry the cache line size (kCache32/64/128). vImage (vImageBuffer_Init) aligns rowBytes
// to twice that size; mldr set none of the bits, so rowBytes came out 0 and vImageCreateCGImageFromBuffer failed
// (upstream a03e0c31: a wallpaper app crashed). The commpage must name exactly one line size, the host's smallest data
// cache line (CTR_EL0.DminLine). vImage itself is not loaded here: Accelerate's Foundation initializers need a full device.
#include <stdint.h>
#include <stdio.h>

#define COMM_PAGE_CPU_CAPABILITIES64 ((volatile uint64_t*) (uintptr_t) (0x0000000FFFFFC000ULL + 0x010))
#define COMM_PAGE_CPU_CAPABILITIES ((volatile uint32_t*) (uintptr_t) (0x0000000FFFFFC000ULL + 0x020))
#define kCache32 0x10
#define kCache64 0x20
#define kCache128 0x40

static int line_of(uint64_t caps)
{
    uint64_t bits = caps & (kCache32 | kCache64 | kCache128);
    return bits == kCache32 ? 32 : bits == kCache64 ? 64 : bits == kCache128 ? 128 : 0;
}

int main(void)
{
    uint64_t caps64 = *COMM_PAGE_CPU_CAPABILITIES64;
    uint32_t caps32 = *COMM_PAGE_CPU_CAPABILITIES;
    uint64_t ctr;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    int host = 4 << ((ctr >> 16) & 0xf);
    int want = host >= 128 ? 128 : host <= 32 ? 32 : 64;
    printf("ROW caps64=0x%llx caps=0x%x line64=%d line=%d host_dminline=%d\n", (unsigned long long) caps64, caps32,
        line_of(caps64), line_of(caps32), host);
    int ok = line_of(caps64) == want && line_of(caps32) == want;
    if (!ok)
        printf("FAIL the commpage's cache line size is %d (capabilities64) / %d (capabilities), the host's is %d\n",
            line_of(caps64), line_of(caps32), want);
    printf(ok ? "VERDICT commpage_cache_line PASS\n" : "VERDICT commpage_cache_line FAIL\n");
    return !ok;
}
