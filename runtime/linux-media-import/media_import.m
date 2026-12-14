/* `device media add` (simctl addmedia): puts photos, videos and contacts into the device's own stores, through PhotoKit (assetsd
 * builds Photos.sqlite and the DCIM files) and Contacts (contactsd's AddressBook store), so nothing is copied from a Mac.
 *
 * DisplayHost's media follower (host_scene.m followMedia) starts it when /frames/media-request changes. It is a demand-armed
 * provider job with no names (LINUX_DISPLAY_DAEMONS ...|=|mediaimport, run.py), but any process in the device can write the
 * inbox and the request, and so have files imported with this helper's com.apple.private.tcc.allow for Photos and AddressBook
 * (media_import.entitlements): it writes both stores without asking, as simctl does, and reads nothing of either but the count
 * it adds. As for privacy-request, these grants are a test convenience: TCC inside the device is not a boundary.
 *
 * The core writes the inbox /frames/media-in/NN.EXT (NN 01..MEDIA_MAX in order, EXT the type the core checked the bytes of) and then
 * the request "<seq>\n<count>\n". This helper imports exactly those names, removes the inbox, and answers
 *   seq=<seq> outcome=<done|partial|failed|malformed> photos=<n> videos=<n> contacts=<n> failed=<n>\n
 * in /frames/media-status (tmp then rename). A request that came while it ran is carried out before it exits. Each name is opened
 * once without following a link or waiting (a FIFO), and must be a regular file; everything is read from that descriptor: a vCard
 * whole, a photo or video copied into a private file (mkdtemp, mkstemps) that PhotoKit then reads, never the inbox name. A request
 * that runs past MEDIA_DEADLINE_S ends the helper with no answer, so it never holds the job. The status is the device's own
 * report, and the core removes the inbox again after it. */
#import <Foundation/Foundation.h>
#import <Photos/Photos.h>
#import <Contacts/Contacts.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define MEDIA_DIR "/frames/media-in"
#define MEDIA_REQUEST "/frames/media-request"
#define MEDIA_MAX 12
#define MEDIA_DEADLINE_S 100 /* under the core's 120 s wait */
#define MEDIA_CARD_MAX (4 << 20)

/* "<digits>\n<1..MEDIA_MAX>\n" and nothing else, from a regular file, no link followed */
static int readRequest(unsigned long long *seq, int *count) {
    int fd = open(MEDIA_REQUEST, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return 0;
    struct stat st; char b[64] = {0}; ssize_t n = 0;
    if (!fstat(fd, &st) && S_ISREG(st.st_mode)) n = read(fd, b, sizeof b - 1);
    close(fd);
    unsigned long long s = 0; int c = 0, used = 0;
    if (n <= 0 || sscanf(b, "%20llu\n%2d\n%n", &s, &c, &used) != 2 || used != n || c < 1 || c > MEDIA_MAX) return -1;
    *seq = s; *count = c;
    return 1;
}

/* the kind of an inbox name the core writes: 1 image, 2 video, 3 contacts, 0 any other name */
static int kindOf(const char *name, int index) {
    char want[8]; snprintf(want, sizeof want, "%02d.", index);
    if (strncmp(name, want, 3)) return 0;
    const char *x = name + 3;
    if (!strcmp(x, "jpg") || !strcmp(x, "png") || !strcmp(x, "gif") || !strcmp(x, "heic")) return 1;
    if (!strcmp(x, "mov") || !strcmp(x, "mp4") || !strcmp(x, "m4v")) return 2;
    return !strcmp(x, "vcf") ? 3 : 0;
}

/* Copies a checked descriptor into a new file in the private folder (made on first use, priv names it); its URL, or nil.
 * PhotoKit reads that copy, so no name an app in the device can change between the check and the read. */
static NSURL *privateCopy(int fd, const char *ext, char *priv, size_t privSize) {
    if (!priv[0]) {
        snprintf(priv, privSize, "%s/frostline-media-XXXXXX", NSTemporaryDirectory().fileSystemRepresentation);
        if (!mkdtemp(priv)) { priv[0] = 0; return nil; }
    }
    char path[PATH_MAX]; int n = snprintf(path, sizeof path, "%s/in-XXXXXX%s", priv, ext);
    if (n < 0 || (size_t)n >= sizeof path) return nil;
    int out = mkstemps(path, (int)strlen(ext));
    if (out < 0) return nil;
    char buf[1 << 16]; ssize_t got; int ok = 1;
    while ((got = read(fd, buf, sizeof buf)) > 0) if (write(out, buf, (size_t)got) != got) { ok = 0; break; }
    if (got < 0) ok = 0;
    if (close(out) || !ok) { unlink(path); return nil; }
    return [NSURL fileURLWithPath:@(path)];
}

/* Imports the inbox; the counts of what went in, and of what did not */
static void importInbox(int count, int *photos, int *videos, int *contacts, int *failed) {
    NSMutableArray<NSURL *> *images = [NSMutableArray new], *movies = [NSMutableArray new];
    NSMutableArray<NSData *> *cardData = [NSMutableArray new];
    DIR *d = opendir(MEDIA_DIR); struct dirent *e; int seen = 0;
    char names[MEDIA_MAX][16] = {{0}}; int fds[MEDIA_MAX]; char priv[PATH_MAX] = {0};
    while (d && (e = readdir(d))) {
        if (e->d_name[0] == '.') continue;
        int i = (e->d_name[0] - '0') * 10 + (e->d_name[1] - '0');
        struct stat st; int fd = -1;
        if (++seen > MEDIA_MAX || i < 1 || i > count || strlen(e->d_name) >= sizeof names[0] || !kindOf(e->d_name, i) || names[i - 1][0] ||
            (fd = openat(dirfd(d), e->d_name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)) < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode)) {
            if (fd >= 0) close(fd);
            (*failed)++; continue;
        }
        snprintf(names[i - 1], sizeof names[0], "%s", e->d_name); fds[i - 1] = fd;
    }
    if (d) closedir(d);
    for (int i = 0; i < count; i++) {
        if (!names[i][0]) { (*failed)++; continue; }
        int kind = kindOf(names[i], i + 1);
        if (kind == 3) {
            NSMutableData *data = [NSMutableData dataWithLength:MEDIA_CARD_MAX + 1]; size_t have = 0; ssize_t n;
            while (have < data.length && (n = read(fds[i], (char *)data.mutableBytes + have, data.length - have)) > 0) have += (size_t)n;
            close(fds[i]); data.length = have; [cardData addObject:data];
            continue;
        }
        NSURL *u = privateCopy(fds[i], names[i] + 2, priv, sizeof priv);
        close(fds[i]);
        if (!u) { (*failed)++; continue; }
        [(kind == 1 ? images : movies) addObject:u];
    }
    if (images.count + movies.count) {
        NSError *err = nil;
        BOOL ok = [PHPhotoLibrary.sharedPhotoLibrary performChangesAndWait:^{
            for (NSURL *u in images) [PHAssetChangeRequest creationRequestForAssetFromImageAtFileURL:u];
            for (NSURL *u in movies) [PHAssetChangeRequest creationRequestForAssetFromVideoAtFileURL:u];
        } error:&err];
        if (ok) { *photos += (int)images.count; *videos += (int)movies.count; }
        else { *failed += (int)(images.count + movies.count); fprintf(stderr, "frostline-mediaimport photos error=%s\n", err.description.UTF8String); }
    }
    for (NSURL *u in [images arrayByAddingObjectsFromArray:movies]) unlink(u.fileSystemRepresentation);
    if (priv[0]) rmdir(priv);
    for (NSData *data in cardData) {
        NSError *err = nil;
        NSArray<CNContact *> *people = data.length && data.length <= MEDIA_CARD_MAX ? [CNContactVCardSerialization contactsWithData:data error:&err] : nil;
        CNSaveRequest *save = [CNSaveRequest new];
        for (CNContact *c in people) [save addContact:[c mutableCopy] toContainerWithIdentifier:nil];
        if (people.count && [[CNContactStore new] executeSaveRequest:save error:&err]) *contacts += (int)people.count;
        else { (*failed)++; fprintf(stderr, "frostline-mediaimport contacts error=%s\n", err ? err.description.UTF8String : "no contact"); }
    }
}

/* empties and removes the inbox: names only, never a link's target */
static void removeInbox(void) {
    int dfd = open(MEDIA_DIR, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    DIR *d = dfd < 0 ? NULL : fdopendir(dfd); struct dirent *e;
    while (d && (e = readdir(d))) if (strcmp(e->d_name, ".") && strcmp(e->d_name, "..")) unlinkat(dfd, e->d_name, 0);
    if (d) closedir(d); else if (dfd >= 0) close(dfd);
    rmdir(MEDIA_DIR);
}

int main(void) {
    @autoreleasepool {
        unsigned long long done = 0; int first = 1;
        for (;;) {
            unsigned long long seq = 0; int count = 0, got = readRequest(&seq, &count);
            if (!got || (!first && seq == done)) break;
            alarm(MEDIA_DEADLINE_S); /* SIGALRM ends a request that hangs (a stalled store), with no answer */
            int photos = 0, videos = 0, contacts = 0, failed = 0;
            const char *outcome = "malformed";
            if (got > 0) {
                importInbox(count, &photos, &videos, &contacts, &failed);
                outcome = !failed ? "done" : photos + videos + contacts ? "partial" : "failed";
            }
            removeInbox();
            char line[160]; int n = snprintf(line, sizeof line, "seq=%llu outcome=%s photos=%d videos=%d contacts=%d failed=%d\n",
                                             seq, outcome, photos, videos, contacts, failed);
            fprintf(stderr, "frostline-mediaimport %s", line);
            int fd = (unlink("/frames/.media-status.tmp"), open("/frames/.media-status.tmp", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644));
            if (fd >= 0) { ssize_t w = write(fd, line, (size_t)n); close(fd); if (w == n) rename("/frames/.media-status.tmp", "/frames/media-status"); }
            done = seq; first = 0;
        }
    }
    return 0;
}
