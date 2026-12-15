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
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <mach-o/loader.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <unistd.h>

static uid_t fl_uid;
static gid_t fl_gid;
#define FL_N 7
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
    const char *names[FL_N] = {"getuid", "geteuid", "getgid", "getegid", "statfs", "fstatfs", "getfsstat"};
    void *repl[FL_N] = {(void *)fl_getuid, (void *)fl_geteuid, (void *)fl_getgid, (void *)fl_getegid,
                        (void *)fl_statfs, (void *)fl_fstatfs, (void *)fl_getfsstat};
    const char *va = getenv("FROSTLINE_JOB_VOLUME_APFS");
    int nk = va && !strcmp(va, "0") ? 4 : FL_N;   // lab 2 C111: FROSTLINE_JOB_VOLUME_APFS=0 = the volume type unchanged
    for (int k = 0; k < nk; k++) { fl_targets[k] = dlsym(RTLD_DEFAULT, names[k]); fl_repl[k] = repl[k]; }
    fl_real_statfs = (int (*)(const char *, struct statfs *))fl_targets[4];
    fl_real_fstatfs = (int (*)(int, struct statfs *))fl_targets[5];
    fl_real_getfsstat = (int (*)(struct statfs *, int, int))fl_targets[6];
    _dyld_register_func_for_add_image(fl_add_image);   // runs for every image already loaded, then for each new one
    fprintf(stderr, "frostline-job-identity uid=%ld gid=%ld rebound=%lu images=%lu protect_failed=%lu volume_apfs=%d\n", uid, gid,
            fl_rebound, fl_images, fl_protect_failed, nk == FL_N);
}
