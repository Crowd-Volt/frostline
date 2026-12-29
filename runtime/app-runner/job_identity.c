// lab 2 C105: launchd's UserName for a hosted job (FrostlineJobIdentity.dylib).
//
// launchd runs a job whose plist says `UserName mobile` as that user (uid/gid 501). Under Darling every process runs as euid 0,
// and some daemons refuse that: fileproviderd logs "[CRIT] Running as euid 0. We will keep running, but deny all IPCs." and
// then answers no client (MEASURED lab 2 t47 k1: the document picker shows no locations, so no "On My iPhone").
//
// DisplayHost inserts this library only into the jobs run.py lists (LINUX_DISPLAY_JOB_USERS=<tag>=<uid>, FROSTLINE_JOB_UID set
// for that job alone). At load and for every image added later it rebinds the image's imported getuid/geteuid/getgid/getegid:
// each pointer in an image's GOT sections whose resolved value is one of those functions is replaced with a function that
// answers the job's uid/gid. This matches resolved values, so it works for images with chained fixups (DYLD_INSERT
// __interpose does not fire under Frostline's loader). Nothing else changes: no setuid, no file ownership, no other process.
// One line `frostline-job-identity uid=N gid=N rebound=K images=I` per process at load; FROSTLINE_JOB_UID unset = no-op.
//
// lab 2 C111: the device's data volume as the simulator's. On a Mac the simulator's home is on the Mac's APFS data volume, so
// statfs answers f_fstypename "apfs". Here it is the prefix's tmpfs, and fileproviderd's volume check
// (FileProvider FPVolumeFPFSSupported: writable, MNT_LOCAL, not quarantined, "apfs") refuses it: FPDVolume init answers nil
// for the home volume, no provider domain is created, LocalStorage's providedItemsURLs stays empty and the document picker
// shows no "On My iPhone" (MEASURED lab 2 t51 p2/p3). In the same jobs this library also rebinds statfs/fstatfs/getfsstat so a
// local, writable mount answers "apfs" as the type (nothing else of the result changes). FROSTLINE_JOB_VOLUME_APFS=0 = off.
//
// dyld_shared_cache_file_path() has no answer here: dyld_sim turns the cache file's ID back into a path, and Darling's dyld, which it asks, cannot.
// cloudd, iOS's service behind CloudKit, writes that path down as it makes its database, and ended at the missing string at each of its starts, so
// no app got an answer from iCloud, not even that nobody is signed in (MEASURED iOS 26.5). In these jobs it is the file in DYLD_SHARED_CACHE_DIR.
//
// The icon service (iconservicesagent, plist UserName _iconservices) keeps every icon it drew in a folder, and at its start deletes that
// folder unless the folder's owner is an account named "_iconservices" and the build in the folder's note is the one in
// /System/Library/CoreServices/SystemVersion.plist. The phone has neither, so each start of a phone drew every icon again and Settings
// showed grey squares for about ten seconds (MEASURED iOS 26.5; with both answers the folder stays: 3 of 3). FROSTLINE_JOB_UID=<uid>:<name>
// gives a job both and nothing else: getpwuid_r names the job's own uid when the phone has no account for it, and an open of exactly that
// file, when the phone has none, opens the runtime's. Every other call answers as before.
// Only while FL_OWN_APPS is there (run.py ICON_OWN_APPS: no app but the runtime's own ran on this phone). The launcher stops an idle service
// (job_idle.h) and the next question starts it again: with its folder kept over that, it went on showing the old icon of an app that had
// changed meanwhile. Without the file a start of the service is as it always was: the folder goes, and every icon is drawn as it is now.
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <mach-o/loader.h>
#include <pwd.h>
#include <stdbool.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/mount.h>
#include <unistd.h>

static uid_t fl_uid;
static gid_t fl_gid;
enum { FL_CACHE_PATH = 7, FL_NAMED = 8, FL_N = 10 };   // the first that only these jobs get, and only a job with an account's name
#ifndef FL_OWN_APPS
#define FL_OWN_APPS "/.frostline-own-apps"
#endif
static void *fl_targets[FL_N], *fl_repl[FL_N];
static unsigned long fl_rebound, fl_images, fl_protect_failed;

static uid_t fl_getuid(void) { return fl_uid; }
static uid_t fl_geteuid(void) { return fl_uid; }
static gid_t fl_getgid(void) { return fl_gid; }
static gid_t fl_getegid(void) { return fl_gid; }

static int (*fl_real_statfs)(const char *, struct statfs *), (*fl_real_fstatfs)(int, struct statfs *);
static int (*fl_real_getfsstat)(struct statfs *, int, int);
static unsigned long fl_vol_presented;
static void fl_vol(struct statfs *b) {   // a local, writable mount answers as the simulator's APFS data volume
    if (!b || !(b->f_flags & MNT_LOCAL) || (b->f_flags & MNT_RDONLY) || !strcmp(b->f_fstypename, "apfs")) return;
    if (strcmp(b->f_fstypename, "tmpfs") && strcmp(b->f_fstypename, "ext4") && strcmp(b->f_fstypename, "overlay") &&
        strcmp(b->f_fstypename, "btrfs") && strcmp(b->f_fstypename, "xfs")) return;
    strlcpy(b->f_fstypename, "apfs", sizeof b->f_fstypename);
    if (!fl_vol_presented++) fprintf(stderr, "frostline-job-identity volume on=%s presented as apfs\n", b->f_mntonname);
}
static int fl_statfs(const char *path, struct statfs *b) { int r = fl_real_statfs(path, b); if (!r) fl_vol(b); return r; }
static int fl_fstatfs(int fd, struct statfs *b) { int r = fl_real_fstatfs(fd, b); if (!r) fl_vol(b); return r; }
static int fl_getfsstat(struct statfs *b, int size, int flags) {
    int r = fl_real_getfsstat(b, size, flags);
    for (int i = 0; b && i < r && (size_t)(i + 1) * sizeof *b <= (size_t)size; i++) fl_vol(&b[i]);
    return r;
}

static const char *(*fl_real_cache_path)(void);
static const char *fl_cache_path(void) {
    static char path[PATH_MAX];
    const char *own = fl_real_cache_path(), *dir = getenv("DYLD_SHARED_CACHE_DIR");
    if (own || !dir || !*dir || snprintf(path, sizeof path, "%s/dyld_sim_shared_cache_arm64", dir) >= (int)sizeof path) return own;
    return path;
}

static const char *fl_name;   // the job's account name, when its spec has one
static int (*fl_real_getpwuid_r)(uid_t, struct passwd *, char *, size_t, struct passwd **), (*fl_real_open)(const char *, int, ...);
static int fl_own_apps(void) {   // the runner's own small file: a link, a folder or one that cannot be read is no such file
    struct stat st;
    return !lstat(FL_OWN_APPS, &st) && S_ISREG(st.st_mode) && !access(FL_OWN_APPS, R_OK);
}
static int fl_getpwuid_r(uid_t uid, struct passwd *p, char *buf, size_t size, struct passwd **out) {
    int e = fl_real_getpwuid_r(uid, p, buf, size, out);
    if (e || !out || *out || uid != fl_uid) return e;   // an account of the phone's own stays
    size_t n = strlen(fl_name);
    if (size < n + 1) return ERANGE;
    memcpy(buf, fl_name, n + 1);
    char *none = buf + n;
    *p = (struct passwd){.pw_name = buf, .pw_passwd = none, .pw_uid = uid, .pw_gid = fl_gid, .pw_class = none, .pw_gecos = none,
                         .pw_dir = none, .pw_shell = none};
    *out = p;
    return 0;
}
static int fl_open(const char *path, int flags, ...) {
    va_list ap;
    va_start(ap, flags);
    int mode = flags & O_CREAT ? va_arg(ap, int) : 0;
    va_end(ap);
    int fd = fl_real_open(path, flags, mode), e = errno;
    static const char version[] = "/System/Library/CoreServices/SystemVersion.plist";
    if (fd >= 0) return fd;
    const char *root = e == ENOENT && !(flags & (O_ACCMODE | O_CREAT)) && !strcmp(path, version) ? getenv("SIMULATOR_ROOT") : NULL;
    char full[PATH_MAX];
    if (!root || snprintf(full, sizeof full, "%s%s", root, version) >= (int)sizeof full) {
        errno = e;
        return fd;
    }
    return fl_real_open(full, flags, mode);
}

static void fl_patch(const struct mach_header_64 *mh, const char *seg, const char *sect) {
    unsigned long size = 0;
    uint8_t *p = getsectiondata(mh, seg, sect, &size);
    if (!p || size < sizeof(void *)) return;
    void **v = (void **)(void *)p;
    size_t n = size / sizeof(void *);
    long page = sysconf(_SC_PAGESIZE);
    for (size_t i = 0; i < n; i++) {
        for (int k = 0; k < FL_N; k++) {
            if (!fl_targets[k] || v[i] != fl_targets[k]) continue;
            uintptr_t a = (uintptr_t)&v[i] & ~(uintptr_t)(page - 1);
            if (mprotect((void *)a, (size_t)page, PROT_READ | PROT_WRITE)) { fl_protect_failed++; break; }
            v[i] = fl_repl[k];
            fl_rebound++;
            break;
        }
    }
}

static void fl_add_image(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    if (!mh || mh->magic != MH_MAGIC_64) return;
    fl_images++;
    static const char *segs[] = {"__DATA_CONST", "__DATA", "__AUTH_CONST", "__AUTH"};
    static const char *sects[] = {"__got", "__auth_got", "__la_symbol_ptr"};
    for (unsigned s = 0; s < sizeof(segs) / sizeof(segs[0]); s++)
        for (unsigned t = 0; t < sizeof(sects) / sizeof(sects[0]); t++)
            fl_patch((const struct mach_header_64 *)mh, segs[s], sects[t]);
}

__attribute__((constructor)) static void fl_job_identity_init(void) {
    const char *u = getenv("FROSTLINE_JOB_UID");
    if (!u || !*u) return;
    long uid = strtol(u, NULL, 10);
    const char *g = getenv("FROSTLINE_JOB_GID");
    long gid = g && *g ? strtol(g, NULL, 10) : uid;
    if (uid <= 0 || uid > 65535 || gid <= 0 || gid > 65535) return;
    fl_uid = (uid_t)uid;
    fl_gid = (gid_t)gid;
    const char *names[FL_N] = {"getuid", "geteuid", "getgid", "getegid", "statfs", "fstatfs", "getfsstat", "dyld_shared_cache_file_path", "getpwuid_r", "open"};
    void *repl[FL_N] = {(void *)fl_getuid, (void *)fl_geteuid, (void *)fl_getgid, (void *)fl_getegid,
                        (void *)fl_statfs, (void *)fl_fstatfs, (void *)fl_getfsstat, (void *)fl_cache_path, (void *)fl_getpwuid_r, (void *)fl_open};
    const char *va = getenv("FROSTLINE_JOB_VOLUME_APFS"), *name = strchr(u, ':');
    if (name && !fl_own_apps()) return;   // a person's app ran here: this job gets no answer at all
    fl_name = name && name[1] ? name + 1 : NULL;
    bool apfs = !fl_name && !(va && !strcmp(va, "0"));   // lab 2 C111: FROSTLINE_JOB_VOLUME_APFS=0 = the volume type unchanged
    for (int k = 0; k < FL_N; k++) {
        if ((k >= FL_NAMED) != (fl_name != NULL) || (k >= 4 && k < FL_CACHE_PATH && !apfs)) continue;
        fl_targets[k] = dlsym(RTLD_DEFAULT, names[k]);
        fl_repl[k] = repl[k];
    }
    fl_real_statfs = (int (*)(const char *, struct statfs *))fl_targets[4];
    fl_real_fstatfs = (int (*)(int, struct statfs *))fl_targets[5];
    fl_real_getfsstat = (int (*)(struct statfs *, int, int))fl_targets[6];
    fl_real_getpwuid_r = (int (*)(uid_t, struct passwd *, char *, size_t, struct passwd **))fl_targets[FL_NAMED];
    fl_real_open = (int (*)(const char *, int, ...))fl_targets[FL_NAMED + 1];
    fl_real_cache_path = (const char *(*)(void))fl_targets[FL_CACHE_PATH];
    _dyld_register_func_for_add_image(fl_add_image);   // runs for every image already loaded, then for each new one
    fprintf(stderr, "frostline-job-identity uid=%ld gid=%ld rebound=%lu images=%lu protect_failed=%lu volume_apfs=%d name=%s\n", uid, gid,
            fl_rebound, fl_images, fl_protect_failed, apfs, fl_name ? fl_name : "-");
}
