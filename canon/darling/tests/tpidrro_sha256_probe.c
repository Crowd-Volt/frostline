// The SHA-256 of mldr's tpidrro.c: with the processor's own instructions and without them the answer is the one of Python's hashlib, for
// every length from 0 to 400 and for a large buffer at an odd address. Rows on stdin: length, digest. argv: a file with the bytes
#define _GNU_SOURCE
#include <sys/auxv.h>
static int without; // the processor says that it has no such instructions
#define getauxval(which) (without ? 0 : getauxval(which))
#include "tpidrro.c"
#include <time.h>

int mldr_diag_fd = -1; /* mldr.c has them */
unsigned long long mldr_diag_dev, mldr_diag_ino;

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }

static void plain(const uint8_t* p, size_t blocks, uint32_t h[8]) { for (; blocks > 0; blocks--, p += 64) sha256_block(h, p); }

int main(int argc, char** argv)
{
	static uint8_t bytes[1 << 21];
	char digest[65], want[65];
	size_t len;
	int rows = 0, bad = 0;
	FILE* f = fopen(argv[1], "rb");
	size_t have = fread(bytes + 1, 1, sizeof(bytes) - 1, f);

	(void) argc;
	while (scanf("%zu %64s", &len, want) == 2)
	{
		uint8_t out[32];
		if (len > have) return 2;
		sha256(bytes + 1, len, out);
		hex(out, 32, digest);
		rows++;
		bad += strcmp(digest, want) != 0;
		without = 1;
		sha256(bytes + 1, len, out);
		without = 0;
		hex(out, 32, digest);
		bad += strcmp(digest, want) != 0;
	}
	uint32_t a[8] = { 1, 2, 3, 4, 5, 6, 7, 8 }, b[8] = { 1, 2, 3, 4, 5, 6, 7, 8 };
	const size_t blocks = 1200000 / 64;
	double t = now(); sha256_blocks(a, bytes + 1, blocks); double fast = now() - t;
	t = now(); plain(bytes + 1, blocks, b); double slow = now() - t;
	bad += memcmp(a, b, sizeof(a)) != 0;
	printf("%s %d digests as hashlib says them, both ways the same; 1.2 MB in %.2f ms, %.2f without the processor's instructions\n", bad || rows < 400 ? "FAIL" : "PASS", rows, fast, slow);
	return bad || rows < 400;
}
