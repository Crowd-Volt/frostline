// Run in a Darling guest with a disposable working directory.
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

#define AT_RESOLVE_BENEATH_VALUE 0x2000
#define AT_NOFOLLOW_ANY_VALUE 0x800
#define ENOTCAPABLE_VALUE 107

static void check_cleanup(int result, const char *operation)
{
    if (result != 0)
        perror(operation);
    assert(result == 0);
}

int main(void)
{
    char fixture[] = "beneath-XXXXXX";
    assert(mkdtemp(fixture));
    int root = open(fixture, O_RDONLY | O_DIRECTORY);
    assert(root >= 0);
    int fd = openat(root, "Inside", O_CREAT | O_EXCL | O_RDWR, 0600);
    assert(fd >= 0);
    close(fd);
    assert(symlinkat("inside", root, "link") == 0);

    // symlinkat creates the link relative to its directory descriptor.
    struct stat entry;
    assert(fstatat(root, "link", &entry, AT_SYMLINK_NOFOLLOW) == 0 && S_ISLNK(entry.st_mode));
    assert(fstatat(AT_FDCWD, "link", &entry, AT_SYMLINK_NOFOLLOW) == -1 && errno == ENOENT);

    assert(fstatat(root, "Inside", &entry, AT_RESOLVE_BENEATH_VALUE) == 0);
    assert(faccessat(root, "INSIDE", R_OK, AT_RESOLVE_BENEATH_VALUE) == 0);
    assert(fchmodat(root, "inside", 0400, AT_RESOLVE_BENEATH_VALUE) == 0);
    assert(fstatat(root, "link", &entry, AT_RESOLVE_BENEATH_VALUE) == 0);
    assert((entry.st_mode & 0777) == 0400);

    assert(fstatat(root, "..", &entry, AT_RESOLVE_BENEATH_VALUE) == -1 && errno == ENOTCAPABLE_VALUE);
    assert(faccessat(root, "..", F_OK, AT_RESOLVE_BENEATH_VALUE) == -1 && errno == ENOTCAPABLE_VALUE);
    assert(fchmodat(root, "..", 0700, AT_RESOLVE_BENEATH_VALUE) == -1 && errno == ENOTCAPABLE_VALUE);
    // AT_SYMLINK_NOFOLLOW_ANY names a terminal link and refuses one that must be traversed.
    assert(fstatat(root, "link", &entry, AT_RESOLVE_BENEATH_VALUE | AT_NOFOLLOW_ANY_VALUE) == 0 &&
        S_ISLNK(entry.st_mode));
    assert(faccessat(root, "link", F_OK, AT_RESOLVE_BENEATH_VALUE | AT_NOFOLLOW_ANY_VALUE) == 0);
    assert(mkdirat(root, "dir", 0700) == 0);
    assert(symlinkat("dir", root, "dirlink") == 0);
    fd = openat(root, "dir/file", O_CREAT | O_EXCL | O_RDWR, 0600);
    assert(fd >= 0);
    close(fd);
    assert(fstatat(root, "dirlink/file", &entry, AT_RESOLVE_BENEATH_VALUE) == 0 && S_ISREG(entry.st_mode));
    assert(fstatat(root, "dirlink/file", &entry, AT_RESOLVE_BENEATH_VALUE | AT_NOFOLLOW_ANY_VALUE) == -1 &&
        errno == ELOOP);
    check_cleanup(unlinkat(root, "dir/file", 0), "unlinkat dir/file");
    check_cleanup(unlinkat(root, "dirlink", 0), "unlinkat dirlink");
    check_cleanup(unlinkat(root, "dir", AT_REMOVEDIR), "rmdir dir");
    check_cleanup(unlinkat(root, "link", 0), "unlinkat link");
    check_cleanup(unlinkat(root, "Inside", 0), "unlinkat Inside");
    check_cleanup(close(root), "close beneath directory");
    check_cleanup(rmdir(fixture), "rmdir beneath fixture");
    return 0;
}
