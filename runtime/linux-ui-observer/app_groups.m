// lab 2 wave 1b (P78): app group containers without containermanagerd.
//
// Foundation's -[NSFileManager containerURLForSecurityApplicationGroupIdentifier:] asks libsystem_containermanager
// (container_create_or_lookup_app_group_path_by_app_group_identifier), which asks containermanagerd over XPC. No
// containermanagerd runs under Frostline (bootstrap lookup com.apple.containermanagerd fails), so the call returns NULL
// and apps that force-unwrap their group container trap (NetNewsWire: ExtensionContainersFile.filePath, SIGTRAP in its
// dispatch_once initializer). On the Mac the simulator's containermanagerd creates the group container under the
// device's data/Containers/Shared/AppGroup. Here the group container is created under the app's own data home:
// $HOME/Library/Group Containers/<group id> (with Library/Caches and Library/Preferences, as a fresh container has).
// Opt-in (run.py --app-group-containers); an identifier that is empty, has a '/', is "." or "..", or a HOME that is not an
// absolute existing directory falls through to the genuine call. Each answer is logged (16 max).
// Installed twice: as a dyld interpose of the libsystem_containermanager call (Foundation's only caller) and as the
// IMP of -[NSFileManager containerURLForSecurityApplicationGroupIdentifier:] from a constructor. MEASURED on lab 2: the
// interpose alone never ran under dyld_sim here (no lines, no directory; the observer's existing HID interpose has
// never logged either), so the method replacement is the effective path.
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

extern char *container_create_or_lookup_app_group_path_by_app_group_identifier(const char *identifier, uint64_t *error);
extern int csops(pid_t pid, unsigned int ops, void *useraddr, size_t usersize);

// lab 3 0209: the app's own com.apple.security.application-groups entitlement (CS_OPS_ENTITLEMENTS_BLOB: the simulator
// entitlements section, else the code signature; Darling 0208 / lab 2 L2-SS-0015). Filled by the constructor.
static NSSet<NSString *> *frostline_entitled_groups;

static int frostline_mkdir(const char *path) {
    return mkdir(path, 0755) == 0 || errno == EEXIST ? 0 : -1;
}

static char *frostline_app_group_path(const char *identifier, uint64_t *error) {
    static int reports;
    const char *home = getenv("HOME");
    struct stat st;
    // lab 3 0236: only "." and ".." are path components to refuse ('/' is refused already). A ".." inside an identifier is
    // ordinary: an app built with an empty DEVELOPMENT_TEAM gets "group.com..loopkit.LoopGroup" (Loop), which containermanagerd
    // accepts on a Mac; refusing it left Loop without its container ("Could not get a container directory URL").
    if (!identifier || !*identifier || strchr(identifier, '/') || !strcmp(identifier, ".") || !strcmp(identifier, "..") || strlen(identifier) > 255 ||
        !home || home[0] != '/' || stat(home, &st) != 0 || !S_ISDIR(st.st_mode))
        return container_create_or_lookup_app_group_path_by_app_group_identifier(identifier, error);
    char path[1024], sub[1100];
    if (snprintf(path, sizeof path, "%s/Library/Group Containers", home) >= (int)sizeof path ||
        frostline_mkdir(path) != 0 ||
        snprintf(path, sizeof path, "%s/Library/Group Containers/%s", home, identifier) >= (int)sizeof path ||
        frostline_mkdir(path) != 0)
        return container_create_or_lookup_app_group_path_by_app_group_identifier(identifier, error);
    const char *subs[] = {"Library", "Library/Caches", "Library/Preferences"};
    for (unsigned i = 0; i < sizeof subs / sizeof subs[0]; i++) {
        snprintf(sub, sizeof sub, "%s/%s", path, subs[i]);
        frostline_mkdir(sub);
    }
    if (reports < 16) {
        reports++;
        // lab 3 0209: an identifier the app is not entitled to is still answered (a device refuses it; unsigned builds that
        // never declare their group must keep working), and says so
        int entitled = frostline_entitled_groups && [frostline_entitled_groups containsObject:@(identifier)];
        fprintf(stderr, "frostline-app-group id=%s path=%s entitled=%d (no containermanagerd; container under the app home)\n",
                identifier, path, entitled);
    }
    return strdup(path);
}

__attribute__((used)) static struct { const void *replacement; const void *original; } frostline_app_group_interpose[]
    __attribute__((section("__DATA,__interpose"))) = {
    {(const void *)frostline_app_group_path, (const void *)container_create_or_lookup_app_group_path_by_app_group_identifier},
};

static IMP frostline_original_group_url;

static NSURL *frostline_group_url(id self, SEL _cmd, NSString *identifier) {
    uint64_t error = 0;
    char *path = identifier ? frostline_app_group_path(identifier.UTF8String, &error) : NULL;
    if (!path)
        return frostline_original_group_url ? ((NSURL *(*)(id, SEL, NSString *))frostline_original_group_url)(self, _cmd, identifier) : nil;
    NSURL *url = [NSURL fileURLWithFileSystemRepresentation:path isDirectory:YES relativeToURL:nil];
    free(path);
    return url;
}

// lab 3 0209: the entitlements of this process as a dictionary (nil without any)
static NSDictionary *frostline_own_entitlements(void) {
    unsigned char hdr[8] = {0};
    if (csops(getpid(), 7 /*CS_OPS_ENTITLEMENTS_BLOB*/, hdr, sizeof hdr) == 0 || errno != ERANGE)
        return nil;   // 0 with a short buffer = no entitlements
    uint32_t len = ((uint32_t)hdr[4] << 24) | ((uint32_t)hdr[5] << 16) | ((uint32_t)hdr[6] << 8) | hdr[7];
    if (len <= 8 || len > (1u << 20))
        return nil;
    NSMutableData *blob = [NSMutableData dataWithLength:len];
    if (csops(getpid(), 7, blob.mutableBytes, len) != 0)
        return nil;
    id plist = [NSPropertyListSerialization propertyListWithData:[blob subdataWithRange:NSMakeRange(8, len - 8)] options:0 format:NULL error:NULL];
    return [plist isKindOfClass:[NSDictionary class]] ? plist : nil;
}

// lab 3 0209: CoreSimulator creates an app's entitled group containers when the app is installed, so an app (or an extension
// sharing it) can rely on the directory before it ever asks containermanagerd. Here that is done once, before the app's code
// runs, from the app's own entitlement, with the container metadata a fresh group container carries.
static void frostline_app_group_precreate(void) {
    NSArray *groups = frostline_own_entitlements()[@"com.apple.security.application-groups"];
    NSMutableSet *set = [NSMutableSet set], *made = [NSMutableSet set];
    if ([groups isKindOfClass:[NSArray class]])
        for (id g in groups)
            if ([g isKindOfClass:[NSString class]] && [g length]) [set addObject:g];
    frostline_entitled_groups = [set copy];
    for (NSString *g in set) {
        uint64_t error = 0;
        char *path = frostline_app_group_path(g.UTF8String, &error);
        if (!path) continue;
        NSString *meta = [@(path) stringByAppendingPathComponent:@".com.apple.mobile_container_manager.metadata.plist"];
        if (![NSFileManager.defaultManager fileExistsAtPath:meta])
            [@{@"MCMMetadataIdentifier": g, @"MCMMetadataContentClass": @7, @"MCMMetadataSchemaVersion": @1,
               @"MCMMetadataUUID": NSUUID.UUID.UUIDString, @"MCMMetadataInfo": @{}} writeToFile:meta atomically:YES];
        [made addObject:g];
        free(path);
    }
    fprintf(stderr, "frostline-app-group entitled=%lu precreated=%s\n", (unsigned long)set.count,
            [[made.allObjects componentsJoinedByString:@","] UTF8String] ?: "");
}

__attribute__((constructor)) static void frostline_app_group_install(void) {
    Method m = class_getInstanceMethod([NSFileManager class], @selector(containerURLForSecurityApplicationGroupIdentifier:));
    if (m)
        frostline_original_group_url = method_setImplementation(m, (IMP)frostline_group_url);
    fprintf(stderr, "frostline-app-group installed=%d\n", m != NULL);
    frostline_app_group_precreate();   // lab 3 0209
}
