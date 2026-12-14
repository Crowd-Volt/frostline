// Run in a Darling guest whose root the probe owns. D360: a name missing directly in /frames is ENOENT without a
// case-insensitive listing; exact names there resolve, the folder itself still folds (/FRAMES), and every other folder,
// including ones that only look like frames (frames2, a deeper frames, a link named frames), still folds a case variant.
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define AT_RESOLVE_BENEATH_VALUE 0x2000 // as at_resolve_beneath.c: D274's lookup, common_at.c

static int checks;

static void row(const char *what, int ok)
{
    printf("ROW %s %s\n", ok ? "ok" : "FAIL", what);
    fflush(stdout);
    assert(ok);
    checks++;
}

static int exists(const char *path)
{
    struct stat st;
    return stat(path, &st) == 0;
}

static int missing(const char *path)
{
    struct stat st;
    return stat(path, &st) == -1 && errno == ENOENT;
}

static void touch(const char *path)
{
    int fd = open(path, O_CREAT | O_EXCL | O_WRONLY, 0600);
    if (fd < 0)
        perror(path);
    assert(fd >= 0);
    close(fd);
}

int main(void)
{
    int made_frames = mkdir("/frames", 0700) == 0;
    assert(made_frames || errno == EEXIST);
    touch("/frames/fl-probe-Exact.cmd");
    assert(mkdir("/fl-probe-d360", 0700) == 0);
    assert(mkdir("/fl-probe-d360/frames", 0700) == 0);
    assert(mkdir("/fl-probe-d360/other", 0700) == 0);
    assert(mkdir("/frames/fl-probe-sub", 0700) == 0);
    touch("/fl-probe-d360/Mixed");
    touch("/fl-probe-d360/frames/Kept");
    touch("/fl-probe-d360/other/Kept");
    touch("/frames/fl-probe-sub/Kept");
    assert(symlink("other", "/fl-probe-d360/linkframes") == 0);
    assert(mkdir("/frames2-fl-probe", 0700) == 0);
    touch("/frames2-fl-probe/Kept");

    // inside /frames: exact names resolve, a missing name and a case variant are ENOENT
    row("exact name in /frames resolves", exists("/frames/fl-probe-Exact.cmd"));
    row("missing name in /frames is ENOENT", missing("/frames/fl-probe-none.cmd"));
    row("case variant in /frames is not folded", missing("/frames/fl-probe-exact.cmd"));
    row("the folder itself folds: /FRAMES/<exact>", exists("/FRAMES/fl-probe-Exact.cmd"));
    int frames = open("/frames", O_RDONLY | O_DIRECTORY);
    assert(frames >= 0);
    struct stat st;
    row("fstatat(/frames fd, exact) resolves", fstatat(frames, "fl-probe-Exact.cmd", &st, 0) == 0);
    row("fstatat(/frames fd, variant) is ENOENT", fstatat(frames, "fl-probe-EXACT.cmd", &st, 0) == -1 && errno == ENOENT);
    row("fstatat(/frames fd, exact, beneath) resolves", fstatat(frames, "fl-probe-Exact.cmd", &st, AT_RESOLVE_BENEATH_VALUE) == 0);
    row("fstatat(/frames fd, variant, beneath) is ENOENT",
        fstatat(frames, "fl-probe-exact.CMD", &st, AT_RESOLVE_BENEATH_VALUE) == -1 && errno == ENOENT);
    row("openat(/frames fd, variant) is ENOENT", openat(frames, "FL-PROBE-EXACT.CMD", O_RDONLY) == -1 && errno == ENOENT);
    close(frames);

    // everywhere else a case variant still folds
    row("a folder inside /frames folds", exists("/frames/fl-probe-sub/KEPT"));
    row("frames/.. reaches the root and folds", exists("/frames/../fl-probe-d360/MIXED"));
    row("a sibling named frames2-* folds", exists("/frames2-fl-probe/KEPT"));
    row("a deeper folder named frames folds", exists("/fl-probe-d360/frames/KEPT"));
    row("a link named linkframes folds through", exists("/fl-probe-d360/linkframes/KEPT"));
    row("an ordinary folder folds", exists("/FL-PROBE-D360/mixed"));
    int dir = open("/fl-probe-d360", O_RDONLY | O_DIRECTORY);
    assert(dir >= 0);
    row("fstatat(ordinary fd, variant) folds", fstatat(dir, "MIXED", &st, 0) == 0);
    row("fstatat(ordinary fd, variant, beneath) folds", fstatat(dir, "mIXED", &st, AT_RESOLVE_BENEATH_VALUE) == 0);
    int fd = openat(dir, "mixed", O_RDONLY);
    row("openat(ordinary fd, variant) folds", fd >= 0);
    close(fd);
    close(dir);

    assert(unlink("/frames2-fl-probe/Kept") == 0 && rmdir("/frames2-fl-probe") == 0);
    assert(unlink("/fl-probe-d360/linkframes") == 0);
    assert(unlink("/frames/fl-probe-sub/Kept") == 0 && rmdir("/frames/fl-probe-sub") == 0);
    assert(unlink("/fl-probe-d360/other/Kept") == 0 && rmdir("/fl-probe-d360/other") == 0);
    assert(unlink("/fl-probe-d360/frames/Kept") == 0 && rmdir("/fl-probe-d360/frames") == 0);
    assert(unlink("/fl-probe-d360/Mixed") == 0 && rmdir("/fl-probe-d360") == 0);
    assert(unlink("/frames/fl-probe-Exact.cmd") == 0);
    if (made_frames)
        assert(rmdir("/frames") == 0);
    printf("VERDICT PASS vchroot_frames_miss checks=%d\n", checks);
    return 0;
}
