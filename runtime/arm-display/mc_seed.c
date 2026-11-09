/* lab 3 verdict27 (0190): seed ManagedConfiguration's effective user settings from the genuine defaults (DisplayHost, once).
 *
 * No profiled runs under Frostline. An app's MCProfileConnection reads the effective user settings that profiled writes
 * (-[MCRestrictionManager memberQueueEffectiveUserSettings], 23F77 disassembly): MCEffectiveUserSettingsFilePath()
 * (<UserConfigurationProfiles>/EffectiveUserSettings.plist), else MCPublicEffectiveUserSettingsFilePath(), else an empty
 * dictionary. With the empty dictionary every restricted bool reads 0 (not explicitly yes), so for example
 * allowIdentifierForAdvertising is not "yes" and +[ATTrackingManager _userAllowedToChangeSettings] is false: ATT reports
 * restricted before it asks TCC (lab 3 l3-391).
 *
 * This asks the genuine framework for a fresh device's settings, the computation profiled does with no profile installed:
 *   +[MCRestrictionManager newEffectiveSettingsByApplyingRestrictions:[m defaultRestrictions] toSettings:[m defaultSettings]]
 * (defaultRestrictions.plist / defaultSettings.plist of the bundle, which the base layer supplies under
 * --runtime-base-layer-rebase ManagedConfiguration.framework), and writes it with NSDictionary writeToFile:atomically: to
 * MCEffectiveUserSettingsFilePath() as resolved in this process (same shared-resources directory as the app), unless a
 * file already exists; and profiled's migration marker (MCMeta.plist LastMigratedBuild, ms_write_meta). INFERRED: profiled additionally applies MCHacks heuristics/mandatory settings; those are not run.
 * Opt-in: run.py --mc-effective-settings (env LINUX_DISPLAY_MC_SEED=1, ARM_MC_SEED). */
#include <objc/runtime.h>
#include <objc/message.h>
#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define MS_LOG(...) fprintf(stderr, "linux-display mc-seed " __VA_ARGS__)
typedef id (*msg0)(id, SEL);
typedef id (*msg1)(id, SEL, id);
typedef id (*msg2)(id, SEL, id, id);
typedef signed char (*msg2b)(id, SEL, id, signed char);

static void ms_mkdirs(const char *path) {
    char buf[1024]; snprintf(buf, sizeof buf, "%s", path);
    for (char *p = buf + 1; *p; p++) if (*p == '/') { *p = 0; mkdir(buf, 0755); *p = '/'; }
    mkdir(buf, 0755);
}

/* profiled's migration marker: -[MCProfileConnection needsCheckIn] is false only when MCHasMigrated(), i.e. no legacy
 * metadata and MCMeta.plist at MCSystemMetadataFilePath() and MCUserMetadataFilePath() both carry LastMigratedBuild ==
 * MCProductBuildVersion() (23F77 ___MCHasMigrated_block_invoke). Until then every effective*ValueForSetting: of an app's
 * MCProfileConnection answers 0 without reading the settings file (l3-395/396). */
static void ms_write_meta(const char *sym, CFStringRef build) {
    CFStringRef (*fn)(void) = (CFStringRef (*)(void))dlsym(RTLD_DEFAULT, sym);
    char path[1024] = "";
    if (!fn || !fn() || !CFStringGetFileSystemRepresentation(fn(), path, sizeof path)) { MS_LOG("meta-path-missing %s\n", sym); return; }
    if (access(path, F_OK) == 0) { MS_LOG("meta-exists %s path=%s (kept)\n", sym, path); return; }
    char dir[1024]; snprintf(dir, sizeof dir, "%s", path); char *slash = strrchr(dir, '/'); if (slash) *slash = 0;
    ms_mkdirs(dir);
    const void *k[] = { CFSTR("LastMigratedBuild") }, *v[] = { build };
    CFDictionaryRef d = CFDictionaryCreate(NULL, k, v, 1, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    id nspath = ((msg1)objc_msgSend)((id)objc_getClass("NSString"), sel_registerName("stringWithUTF8String:"), (id)(void *)path);
    signed char ok = ((msg2b)objc_msgSend)((id)d, sel_registerName("writeToFile:atomically:"), nspath, 1);
    char b[64] = ""; CFStringGetCString(build, b, sizeof b, kCFStringEncodingUTF8);
    MS_LOG("meta-wrote=%d %s path=%s LastMigratedBuild=%s\n", ok, sym, path, b);
    CFRelease(d);
}

int cv_mc_seed_effective_settings(void) {
    if (!dlopen("/System/Library/PrivateFrameworks/ManagedConfiguration.framework/ManagedConfiguration", RTLD_NOW | RTLD_GLOBAL)) {
        MS_LOG("dlopen-failed %s\n", dlerror()); return ENOENT;
    }
    CFStringRef (*path_fn)(void) = (CFStringRef (*)(void))dlsym(RTLD_DEFAULT, "MCEffectiveUserSettingsFilePath");
    Class rm = objc_getClass("MCRestrictionManager");
    if (!path_fn || !rm) { MS_LOG("symbols-missing path=%d manager=%d\n", path_fn != NULL, rm != Nil); return ENOTSUP; }
    void *pool = ((msg0)objc_msgSend)((id)objc_getClass("NSAutoreleasePool"), sel_registerName("new"));
    int rc = 0;
    char path[1024] = "";
    CFStringRef cfpath = path_fn();
    if (!cfpath || !CFStringGetFileSystemRepresentation(cfpath, path, sizeof path)) { MS_LOG("no-path\n"); rc = EINVAL; goto out; }
    {
        CFStringRef (*bv)(void) = (CFStringRef (*)(void))dlsym(RTLD_DEFAULT, "MCProductBuildVersion");
        CFStringRef build = bv ? bv() : NULL;
        if (build) { ms_write_meta("MCSystemMetadataFilePath", build); ms_write_meta("MCUserMetadataFilePath", build); }
        else MS_LOG("no-build-version\n");
    }
    if (access(path, F_OK) == 0) { MS_LOG("exists path=%s (kept)\n", path); goto out; }
    id m = ((msg0)objc_msgSend)((id)rm, sel_registerName("sharedManager"));
    id restrictions = m ? ((msg0)objc_msgSend)(m, sel_registerName("defaultRestrictions")) : nil;
    id settings = m ? ((msg0)objc_msgSend)(m, sel_registerName("defaultSettings")) : nil;
    if (!restrictions || !settings) { MS_LOG("defaults-missing restrictions=%d settings=%d (needs the ManagedConfiguration rebase)\n",
                                             restrictions != nil, settings != nil); rc = ENOENT; goto out; }
    id eff = ((msg2)objc_msgSend)((id)rm, sel_registerName("newEffectiveSettingsByApplyingRestrictions:toSettings:"), restrictions, settings);
    if (!eff) { MS_LOG("compute-failed\n"); rc = EIO; goto out; }
    char dir[1024]; snprintf(dir, sizeof dir, "%s", path); char *slash = strrchr(dir, '/'); if (slash) *slash = 0;
    ms_mkdirs(dir);
    id nspath = ((msg1)objc_msgSend)((id)objc_getClass("NSString"), sel_registerName("stringWithUTF8String:"), (id)(void *)path);
    signed char ok = ((msg2b)objc_msgSend)(eff, sel_registerName("writeToFile:atomically:"), nspath, 1);
    id bools = ((msg1)objc_msgSend)(eff, sel_registerName("objectForKey:"), (id)CFSTR("restrictedBool"));
    id adv = bools ? ((msg1)objc_msgSend)(bools, sel_registerName("objectForKey:"), (id)CFSTR("allowIdentifierForAdvertising")) : nil;
    id desc = adv ? ((msg0)objc_msgSend)(adv, sel_registerName("description")) : nil;
    const char *d = desc ? (const char *)((msg0)objc_msgSend)(desc, sel_registerName("UTF8String")) : "(none)";
    char one[256]; snprintf(one, sizeof one, "%s", d ? d : "(none)");
    for (char *c = one; *c; c++) if (*c == '\n') *c = ' ';
    MS_LOG("wrote=%d path=%s keys=%ld allowIdentifierForAdvertising=%s\n", ok, path,
           (long)CFDictionaryGetCount((CFDictionaryRef)eff), one);
    CFRelease((CFTypeRef)eff);
    if (!ok) rc = EIO;
out:
    { signed char (*hm)(void) = (signed char (*)(void))dlsym(RTLD_DEFAULT, "MCHasMigrated");
      if (hm) MS_LOG("MCHasMigrated=%d\n", hm()); }
    ((msg0)objc_msgSend)((id)pool, sel_registerName("drain"));
    return rc;
}
