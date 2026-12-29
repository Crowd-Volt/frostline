// lab 2 L2-LS-0015: the provider's installer half of LaunchServices registration.
//
// On a simulator, installd installs an app and then registers it with lsd (LSApplicationWorkspace registration SPI,
// entitlement com.apple.lsapplicationworkspace.rebuildappdatabases). Frostline "installs" the app itself (it runs from the
// provider's app directory, not a bundle container), so this helper registers that bundle, at exactly the path the app runs
// from, after lsd's seed: the record (bundle id, executable, Info.plist, URL schemes, document types, PlugIns/Extensions) is what
// LaunchServices itself reads from the bundle. Nothing here names an app.
//
//   frostline-lsregister <bundle path>...    (DisplayHost spawns it like a launchd job; output to frames/lsregister.*)
#import <Foundation/Foundation.h>
#include <stdio.h>
#include <unistd.h>
#include <dlfcn.h>
#include <CommonCrypto/CommonDigest.h>
#include <sys/attr.h>
#include <unistd.h>
#import <objc/runtime.h>
#import <objc/message.h>   // lab 2 C26 (diagnostic --ls-probe)

@interface LSApplicationWorkspace : NSObject
+ (instancetype)defaultWorkspace;
- (BOOL)registerApplication:(NSURL *)url;
- (BOOL)registerApplicationDictionary:(NSDictionary *)dict;
- (BOOL)registerPlugin:(NSURL *)url;
@end
@interface LSApplicationRecord : NSObject
- (instancetype)initWithBundleIdentifier:(NSString *)bid allowPlaceholder:(BOOL)p error:(NSError **)e;
- (NSURL *)URL;
@end
@interface LSApplicationProxy : NSObject
+ (instancetype)applicationProxyForIdentifier:(NSString *)bid;
- (NSArray *)plugInKitPlugins;
- (NSString *)applicationType;
@end

static NSString *record_path(NSString *bid) {
	NSError *e = nil;
	LSApplicationRecord *r = [[NSClassFromString(@"LSApplicationRecord") alloc] initWithBundleIdentifier:bid allowPlaceholder:NO error:&e];
	return r ? [[r URL] path] : [NSString stringWithFormat:@"(none: %@)", e.localizedDescription];
}

// lab 2 C26 (diagnostic, --ls-probe): what a LaunchServices client sees of extension records once the app is registered:
// direct lookups of a few system extensions' bundle ids, and an enumeration of every extension record by location and
// extension point. Output to frames/lsregister.stderr. Nothing names the launched app.
@interface FSNode : NSObject
- (instancetype)initWithURL:(NSURL *)url flags:(unsigned long long)flags error:(NSError **)error;
- (BOOL)getLength:(unsigned long long *)length error:(NSError **)error;
- (BOOL)isRegularFile;
- (BOOL)getFileSystemRepresentation:(char *)buf error:(NSError **)error;
@end
@interface MIBundle : NSObject
+ (id)bundleForURL:(NSURL *)url platformHint:(unsigned int)hint forceAsPlaceholder:(BOOL)placeholder error:(NSError **)error;
- (NSArray *)executableImageSlicesWithError:(NSError **)error;
- (id)executablePlatformsWithError:(NSError **)error;
- (NSArray *)appExtensionBundlesPerformingPlatformValidation:(BOOL)validate withError:(NSError **)error;
- (NSArray *)extensionKitBundlesPerformingPlatformValidation:(BOOL)validate withError:(NSError **)error;
@end
@interface MILaunchServicesDatabaseGatherer : NSObject
+ (id)entryForBundle:(id)bundle inContainer:(id)container forPersona:(id)persona withError:(NSError **)error;
@end
@interface LSExtensionPointRecord : NSObject
+ (id)enumerator;
- (instancetype)initWithIdentifier:(NSString *)identifier error:(NSError **)error;
- (NSString *)identifier;
@end
@interface LSApplicationExtensionRecord : NSObject
+ (id)enumeratorWithOptions:(NSUInteger)options;
- (instancetype)initWithBundleIdentifier:(NSString *)bid error:(NSError **)error;
- (instancetype)initWithBundleIdentifier:(NSString *)bid requireValid:(BOOL)valid error:(NSError **)error;
- (instancetype)initWithURL:(NSURL *)url requireValid:(BOOL)valid error:(NSError **)error;
- (NSURL *)URL;
- (NSString *)bundleIdentifier;
- (LSExtensionPointRecord *)extensionPointRecord;
- (unsigned int)platform;
@end
#include <mach-o/dyld.h>
#include <fcntl.h>
#include <sys/stat.h>
extern void dyld_get_image_versions(const struct mach_header *mh, void (^callback)(uint32_t platform, uint32_t sdk, uint32_t min));
extern uint32_t dyld_get_active_platform(void);
static void ls_probe_versions(const char *what, const struct mach_header *mh) {
	__block int calls = 0;
	dyld_get_image_versions(mh, ^(uint32_t platform, uint32_t sdk, uint32_t min) {
		calls++; fprintf(stderr, "frostline-lsprobe versions %s platform=%u sdk=%x min=%x\n", what, platform, sdk, min); });
	fprintf(stderr, "frostline-lsprobe versions %s magic=%x calls=%d\n", what, mh ? *(const uint32_t *)mh : 0, calls);
}

#include <dlfcn.h>
static void ls_probe_formatinfo(NSString *exe) {   // lab 2 C30 diagnostic: LaunchServices' own executable parser, as lsd runs it
	Dl_info di = {0}; void *anchor = dlsym(RTLD_DEFAULT, "_LSCreateRegistrationData");
	if (!anchor || !dladdr(anchor, &di)) { fprintf(stderr, "frostline-lsprobe fmt no-anchor\n"); return; }
	void (*addfmt)(id, id, uint32_t, id, CFMutableDictionaryRef) = (void (*)(id, id, uint32_t, id, CFMutableDictionaryRef))((char *)di.dli_fbase + 0xdb8c8);
	NSURL *eu = [NSURL fileURLWithPath:exe]; NSError *fe = nil;
	for (unsigned long long fl = 0; fl <= 0x40; fl = fl ? fl << 1 : 1) { NSError *fe2 = nil;
		FSNode *t = [(FSNode *)[NSClassFromString(@"FSNode") alloc] initWithURL:eu flags:fl error:&fe2];
		fprintf(stderr, "frostline-lsprobe fmt fsnode flags=%llx node=%d err=%s\n", fl, t != nil, [[fe2 description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String); }
	{ CFStringRef *fk = (CFStringRef *)dlsym(RTLD_DEFAULT, "_kCFURLFileIDKey");
	  for (NSURL *u in @[eu, [eu URLByDeletingLastPathComponent]]) {
	    id v = nil; NSError *ve = nil; BOOL ok = fk ? [u getResourceValue:&v forKey:(__bridge NSString *)*fk error:&ve] : NO;
	    struct stat ls1, st1; int lr = lstat(u.fileSystemRepresentation, &ls1), sr = stat(u.fileSystemRepresentation, &st1);
	    char lnk[512] = {0}; ssize_t rl = readlink(u.fileSystemRepresentation, lnk, sizeof lnk - 1);
	    struct attrlist al = {0}; al.bitmapcount = ATTR_BIT_MAP_COUNT; al.commonattr = ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_FILEID | ATTR_CMN_OBJTYPE;
	    char ab[256] = {0}; int g1 = getattrlist(u.fileSystemRepresentation, &al, ab, sizeof ab, 0); int g1e = errno;
	    int g2 = getattrlist(u.fileSystemRepresentation, &al, ab, sizeof ab, FSOPT_NOFOLLOW); int g2e = errno;
	    { struct attrlist cl = {0}; cl.bitmapcount = 5; cl.commonattr = 0xD61F9E0D; cl.dirattr = 0x5; cl.fileattr = 0x1; cl.forkattr = 0x350;
	      uint32_t cb[256] = {0}; int cr = getattrlist(u.fileSystemRepresentation, &cl, cb, sizeof cb, 0x25); int ce = errno;
	      char hex[1200] = {0}; for (int i = 0; i < 40 && i * 9 < 1100; i++) sprintf(hex + i * 9, "%08x ", cb[i]);
	      fprintf(stderr, "frostline-lsprobe cfattr %s r=%d errno=%d %s\n", u.path.UTF8String, cr, ce, hex); }
	    fprintf(stderr, "frostline-lsprobe fileid key=%s %s ok=%d v=%s err=%s lstat=%d mode=%o ino=%llu stat=%d ino=%llu link=%zd '%s' getattrlist=%d/%d nofollow=%d/%d\n",
	            fk ? [(__bridge NSString *)*fk UTF8String] : "?", u.path.UTF8String, ok, [v description].UTF8String,
	            [[ve description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String, lr, ls1.st_mode, (unsigned long long)ls1.st_ino, sr,
	            (unsigned long long)st1.st_ino, rl, lnk, g1, g1e, g2, g2e); } }
	FSNode *node = [(FSNode *)[NSClassFromString(@"FSNode") alloc] initWithURL:eu flags:1 error:&fe];
	char rep[1024] = {0}; BOOL rok = node ? [node getFileSystemRepresentation:rep error:nil] : NO;
	int fd = rok ? open(rep, O_RDONLY) : -1; int oerr = errno; unsigned long long len = 0; BOOL lok = node ? [node getLength:&len error:nil] : NO;
	int nc = fd >= 0 ? fcntl(fd, 48, 1) : -2; int ncerr = errno; off_t ls = fd >= 0 ? lseek(fd, 0, SEEK_SET) : -2;
	char *buf = malloc(0x2000); ssize_t n = fd >= 0 ? read(fd, buf, len < 0x2000 && len ? len : 0x2000) : -2; int rerr = errno;
	fprintf(stderr, "frostline-lsprobe fmt steps node=%d rep=%d '%s' open=%d errno=%d getLength=%d len=%llu nocache=%d errno=%d lseek=%lld read=%zd errno=%d magic=%x\n",
	        node != nil, rok, rep, fd, oerr, lok, len, nc, ncerr, (long long)ls, n, rerr, n >= 4 ? *(uint32_t *)buf : 0);
	if (n > 32) ls_probe_versions("fmt-buf", (const struct mach_header *)buf);
	if (fd >= 0) close(fd); free(buf);
	NSMutableDictionary *d = [NSMutableDictionary dictionary];
	if (node) addfmt(node, nil, 0x4150504c, nil, (__bridge CFMutableDictionaryRef)d);
	NSString *ds = [[d description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "];
	fprintf(stderr, "frostline-lsprobe fmt %s -> LSExecutablePlatformKey=%s dict=%s\n", exe.UTF8String, [d[@"LSExecutablePlatformKey"] description].UTF8String ?: "(none)", ds.UTF8String);
}
static void ls_probe_fileid_fresh(const char *path) {
	CFStringRef *fk = (CFStringRef *)dlsym(RTLD_DEFAULT, "_kCFURLFileIDKey");
	CFURLRef u = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)path, strlen(path), false);
	CFErrorRef e = NULL; CFTypeRef v = NULL; Boolean ok = fk ? CFURLCopyResourcePropertyForKey(u, *fk, &v, &e) : false;
	CFTypeRef rid = NULL; CFURLCopyResourcePropertyForKey(u, kCFURLFileResourceIdentifierKey, &rid, NULL);
	CFTypeRef vid = NULL; CFURLCopyResourcePropertyForKey(u, kCFURLVolumeIdentifierKey, &vid, NULL);
	CFTypeRef sz = NULL; CFURLCopyResourcePropertyForKey(u, kCFURLFileSizeKey, &sz, NULL);
	fprintf(stderr, "frostline-lsprobe fresh %s fileid ok=%d v=%s err=%s resid=%s volid=%s size=%s\n", path, ok, [[(__bridge id)v description] UTF8String],
	        [[(__bridge id)e description] UTF8String], [[(__bridge id)rid description] UTF8String], [[(__bridge id)vid description] UTF8String], [[(__bridge id)sz description] UTF8String]);
	CFRelease(u);
}
static void ls_probe(void) {
	ls_probe_fileid_fresh("/bin/frostline-lsregister"); ls_probe_fileid_fresh("/bin"); ls_probe_fileid_fresh("/System/Library/ExtensionKit/Extensions/QuickLookUIExtension.appex/QuickLookUIExtension");
	ls_probe_fileid_fresh("/usr/lib/libSystem.B.dylib"); ls_probe_fileid_fresh("/private/var/tmp");
	fprintf(stderr, "frostline-lsprobe active-platform=%u\n", dyld_get_active_platform());
	ls_probe_versions("main-loaded", _dyld_get_image_header(0));
	ls_probe_formatinfo([[NSBundle mainBundle] executablePath] ?: @"/bin/frostline-lsregister");
	{   // as LaunchServices' _LSParseLoadCommands: read the executable's header and load commands into memory
		const char *exe = "/System/Library/ExtensionKit/Extensions/QuickLookUIExtension.appex/QuickLookUIExtension";
		int fd = open(exe, O_RDONLY); char *buf = malloc(65536); ssize_t n = fd >= 0 ? read(fd, buf, 65536) : -1;
		fprintf(stderr, "frostline-lsprobe read %s fd=%d n=%zd errno=%d\n", exe, fd, n, errno);
		if (n > 32) ls_probe_versions("file-copy", (const struct mach_header *)buf);
		if (fd >= 0) close(fd); free(buf);
	}
	Class ext = NSClassFromString(@"LSApplicationExtensionRecord");
	for (NSString *bid in @[@"com.apple.quicklook.UIExtension", @"com.apple.WebKit.GPU", @"com.apple.reminders.sharingextension",
	                        @"com.apple.DocumentManagerUICore.SaveToFiles", @"com.apple.shortcuts.Run-Workflow"]) {
		NSError *e = nil;
		LSApplicationExtensionRecord *rec = [(LSApplicationExtensionRecord *)[ext alloc] initWithBundleIdentifier:bid error:&e];
		fprintf(stderr, "frostline-lsprobe lookup %s -> %s point=%s err=%s\n", bid.UTF8String,
		        rec ? rec.URL.path.UTF8String : "(none)", rec ? rec.extensionPointRecord.identifier.UTF8String : "-",
		        e ? [NSString stringWithFormat:@"%@ %ld %@", e.domain, (long)e.code, e.localizedDescription].UTF8String : "-");
	}
	Class xp = NSClassFromString(@"LSExtensionPointRecord");
	for (NSString *pid in @[@"com.apple.quicklook.UIExtensionPoint", @"com.apple.share-services", @"com.apple.web-browser-engine.rendering"]) {
		NSError *e = nil;
		LSExtensionPointRecord *pt = [(LSExtensionPointRecord *)[xp alloc] initWithIdentifier:pid error:&e];
		fprintf(stderr, "frostline-lsprobe point-lookup %s -> %s err=%s\n", pid.UTF8String, pt ? [[pt description] UTF8String] : "(none)",
		        e ? [NSString stringWithFormat:@"%@ %ld", e.domain, (long)e.code].UTF8String : "-");
	}
	{ unsigned np = 0; for (LSExtensionPointRecord *pt in [xp enumerator]) { if (np++ < 5) fprintf(stderr, "frostline-lsprobe point-rec %s\n", [[pt description] UTF8String]); }
	  fprintf(stderr, "frostline-lsprobe point-enumerate total=%u\n", np); }
	NSCountedSet *where = [NSCountedSet set], *points = [NSCountedSet set]; unsigned total = 0;
	for (LSApplicationExtensionRecord *rec in [ext enumeratorWithOptions:0]) {
		total++;
		NSString *p = rec.URL.path ?: @"(nil)";
		NSString *loc = [p containsString:@".app/"] ? @"app-plugins" : [p containsString:@"/ExtensionKit/Extensions/"] ? @"system-extensionkit" :
			[p containsString:@".framework/"] ? @"framework" : @"other";
		[where addObject:loc];
		NSString *pid = rec.extensionPointRecord.identifier ?: @"(no point)";
		[points addObject:pid];
		if ([rec.bundleIdentifier isEqual:@"com.apple.reminders.sharingextension"] || [rec.bundleIdentifier isEqual:@"com.apple.quicklook.UIExtension"]) {
			fprintf(stderr, "frostline-lsprobe debug %s\n", [[rec debugDescription] UTF8String]);
			{   // as LaunchServices' _LSParseLoadCommands: the executable's header and load commands, read into memory
				NSString *exe = [rec.URL.path stringByAppendingPathComponent:[NSBundle bundleWithURL:rec.URL].infoDictionary[@"CFBundleExecutable"] ?: @"?"];
				int fd = open(exe.fileSystemRepresentation, O_RDONLY); char *buf = malloc(65536); ssize_t n = fd >= 0 ? read(fd, buf, 65536) : -1;
				fprintf(stderr, "frostline-lsprobe read %s fd=%d n=%zd errno=%d\n", exe.UTF8String, fd, n, errno);
				if (n > 32) ls_probe_versions("file-copy", (const struct mach_header *)buf);
				ls_probe_formatinfo(exe);
				NSURL *eu = [NSURL fileURLWithPath:exe]; NSNumber *sz = nil, *tsz = nil, *reg = nil; NSError *re = nil;
				[eu getResourceValue:&sz forKey:NSURLFileSizeKey error:&re]; [eu getResourceValue:&tsz forKey:NSURLTotalFileSizeKey error:nil];
				[eu getResourceValue:&reg forKey:NSURLIsRegularFileKey error:nil];
				fprintf(stderr, "frostline-lsprobe url-size size=%s total=%s regular=%s err=%s\n", sz.description.UTF8String, tsz.description.UTF8String, reg.description.UTF8String, re.description.UTF8String);
				NSError *fe = nil; FSNode *node = [(FSNode *)[NSClassFromString(@"FSNode") alloc] initWithURL:eu flags:0 error:&fe];
				unsigned long long len = 12345; NSError *le = nil; BOOL ok = node ? [node getLength:&len error:&le] : NO;
				fprintf(stderr, "frostline-lsprobe fsnode node=%d regular=%d getLength=%d len=%llu err=%s\n", node != nil, node ? (int)[node isRegularFile] : -1, ok, len, (le ?: fe).description.UTF8String);
				{ void *icl = dlopen("/System/Library/PrivateFrameworks/InstalledContentLibrary.framework/InstalledContentLibrary", RTLD_NOW);
				  unsigned (*active)(void) = icl ? (unsigned (*)(void))dlsym(icl, "MIMachOActiveIOSPlatform") : NULL;
				  unsigned (*simfor)(unsigned) = icl ? (unsigned (*)(unsigned))dlsym(icl, "MIMachOSimPlatformForPlatform") : NULL;
				  fprintf(stderr, "frostline-lsprobe icl dlopen=%d activeIOS=%u simFor2=%u simFor7=%u\n", icl != NULL, active ? active() : 999, simfor ? simfor(2) : 999, simfor ? simfor(7) : 999);
				  { id (*slices)(const char *, NSError **) = icl ? (id (*)(const char *, NSError **))dlsym(icl, "MIMachOFileImageSlices") : NULL;
				    NSError *xe = nil; id r = slices ? slices(exe.fileSystemRepresentation, &xe) : nil;
				    fprintf(stderr, "frostline-lsprobe icl file-slices=%s err=%s\n", [r description].UTF8String, xe.description.UTF8String); }
				  { NSURL *parent = [[rec.URL URLByDeletingLastPathComponent] URLByDeletingLastPathComponent];
				    if (![parent.path hasSuffix:@".app"]) parent = [NSURL fileURLWithPath:[rec.URL.path stringByDeletingLastPathComponent]];
				    NSError *pe2 = nil; MIBundle *pb = [NSClassFromString(@"MIBundle") bundleForURL:parent platformHint:7 forceAsPlaceholder:NO error:&pe2];
				    fprintf(stderr, "frostline-lsprobe icl parent %s class=%s err=%s\n", parent.path.UTF8String, pb ? NSStringFromClass([pb class]).UTF8String : "(nil)", pe2.description.UTF8String);
				    for (NSString *selname in @[@"appExtensionBundlesPerformingPlatformValidation:withError:", @"extensionKitBundlesPerformingPlatformValidation:withError:"]) {
				      if (![pb respondsToSelector:NSSelectorFromString(selname)]) continue;
				      NSError *ee = nil; NSArray *xs = [selname hasPrefix:@"app"] ? [pb appExtensionBundlesPerformingPlatformValidation:YES withError:&ee] : [pb extensionKitBundlesPerformingPlatformValidation:YES withError:&ee];
				      fprintf(stderr, "frostline-lsprobe icl %s n=%lu err=%s\n", selname.UTF8String, (unsigned long)xs.count, ee.description.UTF8String);
				      for (id gb in @[xs.firstObject ?: [NSNull null], [NSClassFromString(@"MIExecutableBundle") bundleForURL:parent platformHint:7 forceAsPlaceholder:NO error:nil] ?: [NSNull null]]) {
				        if (gb == [NSNull null]) continue;
				        NSError *ge = nil; id ent = [NSClassFromString(@"MILaunchServicesDatabaseGatherer") entryForBundle:gb inContainer:nil forPersona:nil withError:&ge];
				        NSString *d = [[ent description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "];
				        fprintf(stderr, "frostline-lsprobe icl gather-entry class=%s err=%s %s\n", ent ? NSStringFromClass([ent class]).UTF8String : "(nil)", ge.description.UTF8String, [d substringToIndex:MIN(d.length, (NSUInteger)6000)].UTF8String); }
				      for (MIBundle *x in xs) { NSError *se2 = nil; NSArray *sl2 = [x respondsToSelector:@selector(executableImageSlicesWithError:)] ? [x executableImageSlicesWithError:&se2] : nil;
				        fprintf(stderr, "frostline-lsprobe icl   ext class=%s %s slices=%s err=%s\n", NSStringFromClass([x class]).UTF8String, [x description].UTF8String,
				                [[sl2 description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String, se2.description.UTF8String); }
				    } }
				  NSError *be = nil; MIBundle *mb = [NSClassFromString(@"MIBundle") bundleForURL:rec.URL platformHint:0 forceAsPlaceholder:NO error:&be];
				  NSError *se = nil, *pe = nil; NSArray *sl = [mb respondsToSelector:@selector(executableImageSlicesWithError:)] ? [mb executableImageSlicesWithError:&se] : nil;
				  id pl = [mb respondsToSelector:@selector(executablePlatformsWithError:)] ? [mb executablePlatformsWithError:&pe] : nil;
				  fprintf(stderr, "frostline-lsprobe icl bundle=%s err=%s slices=%s serr=%s platforms=%s perr=%s\n", mb ? NSStringFromClass([mb class]).UTF8String : "(nil)",
				          be.description.UTF8String, sl.description.UTF8String, se.description.UTF8String, [pl description].UTF8String, pe.description.UTF8String); }
				{ CFURLRef (*copyExe)(CFURLRef) = (CFURLRef (*)(CFURLRef))dlsym(RTLD_DEFAULT, "_CFBundleCopyExecutableURLInDirectory");
				  CFURLRef x = copyExe ? copyExe((__bridge CFURLRef)rec.URL) : NULL;
				  fprintf(stderr, "frostline-lsprobe cf-exe %s nsbundle-exe %s\n", x ? [[(__bridge NSURL *)x path] UTF8String] : "(null)",
				          [[[NSBundle bundleWithURL:rec.URL] executableURL] path].UTF8String ?: "(null)");
				  if (x) CFRelease(x); }
				struct stat st; int sr = stat(exe.fileSystemRepresentation, &st);
				fprintf(stderr, "frostline-lsprobe stat r=%d size=%lld mode=%o\n", sr, (long long)st.st_size, st.st_mode);
				if (fd >= 0) close(fd); free(buf);
			}
			NSError *e1 = nil, *e2 = nil;
			id r1 = [(LSApplicationExtensionRecord *)[ext alloc] initWithBundleIdentifier:rec.bundleIdentifier requireValid:NO error:&e1];
			id r2 = [(LSApplicationExtensionRecord *)[ext alloc] initWithURL:rec.URL requireValid:NO error:&e2];
			fprintf(stderr, "frostline-lsprobe novalid bid=%s err=%ld url=%s err=%ld\n", r1 ? "yes" : "no", (long)e1.code, r2 ? "yes" : "no", (long)e2.code);
			for (Class k = [rec class]; k && k != [NSObject class]; k = class_getSuperclass(k)) {
				unsigned n = 0; Method *ms = class_copyMethodList(k, &n);
				for (unsigned i = 0; i < n; i++) { const char *nm = sel_getName(method_getName(ms[i]));
					if ((strstr(nm, "latform") || strstr(nm, "xtensionPoint") || strstr(nm, "SDK") || strstr(nm, "ompatib")) && !strchr(nm, ':'))
						fprintf(stderr, "frostline-lsprobe recsel %s -%s %s\n", class_getName(k), nm, method_getTypeEncoding(ms[i])); }
				free(ms);
			}
			if ([rec respondsToSelector:@selector(platform)]) fprintf(stderr, "frostline-lsprobe platform ext=%u\n", rec.platform);
			id app = [[NSClassFromString(@"LSApplicationRecord") alloc] initWithBundleIdentifier:[[NSBundle mainBundle] bundleIdentifier] ?: @"com.apple.mobilesafari" allowPlaceholder:NO error:nil];
			if ([app respondsToSelector:@selector(platform)]) fprintf(stderr, "frostline-lsprobe platform app=%u (%s)\n", [(LSApplicationExtensionRecord *)app platform], [[app description] UTF8String]);
			LSExtensionPointRecord *pt = [(LSExtensionPointRecord *)[NSClassFromString(@"LSExtensionPointRecord") alloc] initWithIdentifier:@"com.apple.quicklook.UIExtensionPoint" error:nil];
			if ([pt respondsToSelector:@selector(platform)]) fprintf(stderr, "frostline-lsprobe platform point=%u\n", [(LSApplicationExtensionRecord *)pt platform]);
		}
		if ([pid containsString:@"quicklook"] || [pid containsString:@"share-services"] || [p containsString:@"Reminders"])
			fprintf(stderr, "frostline-lsprobe rec %s point=%s path=%s\n", rec.bundleIdentifier.UTF8String, pid.UTF8String, p.UTF8String);
	}
	fprintf(stderr, "frostline-lsprobe enumerate total=%u\n", total);
	for (NSString *k in where) fprintf(stderr, "frostline-lsprobe where %s=%lu\n", k.UTF8String, (unsigned long)[where countForObject:k]);
	for (NSString *k in points) if ([k containsString:@"quicklook"] || [k containsString:@"share"] || [k containsString:@"no point"])
		fprintf(stderr, "frostline-lsprobe point %s=%lu\n", k.UTF8String, (unsigned long)[points countForObject:k]);
}


// lab 2 turn 16 (C53 DIAGNOSTIC): the client-side NSError of a failed registration. -[LSApplicationWorkspace registerApplication:]
// is _LSRegisterURL(url, false) -> __LSRegisterBundleURL(NULL, url, 0x8000000, NULL, &error) -> OSStatus, and the error itself is
// dropped (MEASURED, 23F77 CoreServices disassembly). Pins per CoreServices LC_UUID (canon/stack/runtimes/<runtime>.json patch
// anchors coreservices.register-application and coreservices.register-bundle-url): the registerApplication: IMP and
// __LSRegisterBundleURL; no row or any mismatch -> no call, one log line.
/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */
#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif
/* coreservices.register-application: -[LSApplicationWorkspace registerApplication:] in CoreServices.framework/CoreServices */
static const fl_anchor_row fl_anchor_ls_register_application[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x27,0xd2,0x32,0x0d,0x91,0xdf,0x39,0x74,0xa8,0x15,0xfb,0xee,0x43,0x75,0x32,0x7a}, 0x17c7cc, 0, {0}, 0, {0}},
};
/* coreservices.register-bundle-url: __LSRegisterBundleURL in CoreServices.framework/CoreServices */
static const fl_anchor_row fl_anchor_ls_register_bundle_url[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x27,0xd2,0x32,0x0d,0x91,0xdf,0x39,0x74,0xa8,0x15,0xfb,0xee,0x43,0x75,0x32,0x7a}, 0x127918, 0, {0}, 0, {0}},
};
/* END GENERATED runtime anchors */
static void ls_register_error(NSString *path) {
	Method m = class_getInstanceMethod(NSClassFromString(@"LSApplicationWorkspace"), @selector(registerApplication:));
	Dl_info di; IMP imp = m ? method_getImplementation(m) : NULL;
	const fl_anchor_row *at_imp = NULL, *at_reg = NULL;
	if (!imp || !dladdr((void *)imp, &di) || !(at_imp = FL_ANCHOR(ls_register_application, di.dli_fbase)) ||
	    !(at_reg = FL_ANCHOR(ls_register_bundle_url, di.dli_fbase)) || (char *)imp - (char *)di.dli_fbase != at_imp->offset) {
		fprintf(stderr, "frostline-lsregister register-error pin mismatch (imp off=%lx)\n", imp && dladdr((void *)imp, &di) ? (unsigned long)((char *)imp - (char *)di.dli_fbase) : 0UL); return; }
	BOOL (*reg)(void *, CFURLRef, uint32_t, void *, NSError **) = (BOOL (*)(void *, CFURLRef, uint32_t, void *, NSError **))((char *)di.dli_fbase + at_reg->offset);
	{ NSURL *u = [NSURL fileURLWithPath:path isDirectory:YES];
	  CFBundleRef b = CFBundleCreate(NULL, (__bridge CFURLRef)u);
	  CFDictionaryRef idir = CFBundleCopyInfoDictionaryInDirectory((__bridge CFURLRef)u);
	  NSBundle *nb = [NSBundle bundleWithURL:u];
	  NSNumber *isdir = nil, *ispkg = nil; NSString *ctype = nil; NSError *re = nil;
	  [u getResourceValue:&isdir forKey:NSURLIsDirectoryKey error:&re]; [u getResourceValue:&ispkg forKey:NSURLIsPackageKey error:nil];
	  [u getResourceValue:&ctype forKey:NSURLTypeIdentifierKey error:nil];
	  fprintf(stderr, "frostline-lsregister register-error cf bundle=%p id=%s infodir=%s nsbundle=%s exe=%s isdir=%s ispkg=%s type=%s err=%s\n", b,
	          b && CFBundleGetIdentifier(b) ? [(__bridge NSString *)CFBundleGetIdentifier(b) UTF8String] : "(null)",
	          idir ? [(NSString *)((__bridge NSDictionary *)idir)[@"CFBundleIdentifier"] ?: @"(no id)" UTF8String] : "(null dict)",
	          nb.bundleIdentifier.UTF8String ?: "(null)", nb.executablePath.UTF8String ?: "(null)", isdir.description.UTF8String ?: "-",
	          ispkg.description.UTF8String ?: "-", ctype.UTF8String ?: "-", re.description.UTF8String ?: "-");
	  if (b) CFRelease(b);
	  if (idir) CFRelease(idir); }
	NSError *e = nil; BOOL ok = reg(NULL, (__bridge CFURLRef)[NSURL fileURLWithPath:path isDirectory:YES], 0x8000000, NULL, &e);
	NSString *d = [[e description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "];
	fprintf(stderr, "frostline-lsregister register-error ok=%d domain=%s code=%ld %s\n", ok, e.domain.UTF8String ?: "-", (long)e.code, d.UTF8String ?: "");
	for (NSError *u = e.userInfo[NSUnderlyingErrorKey]; u; u = u.userInfo[NSUnderlyingErrorKey])
		fprintf(stderr, "frostline-lsregister register-error underlying domain=%s code=%ld %s\n", u.domain.UTF8String, (long)u.code, [[u description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String);
}

// lab 2 turn 16 (C53): the app's own extensions. installd registers an app together with its PlugIns/Extensions bundles; the installer
// dictionary this helper falls back to carried none (MEASURED: "plugins=0" for every app, so LSApplicationRecord.applicationExtensionRecords
// was empty and e.g. NSFileProviderManager found no File Provider extension). LaunchServices' installer dictionary takes them under
// _LSBundlePlugins: bundle id -> the extension's Info.plist plus its Path (the shape MobileInstallation hands over). URL registration
// (registerApplication:) is find-only on iOS (-9499 for any bundle not yet registered; lab 2 C54), so this is the registration route.
// lab 2 t117: an app extension's data container, as installd creates it at install (containermanagerd class 4, PluginKitPlugin
// data, identifier = the extension's bundle id) and hands to LaunchServices with the plugin ("Container" + IsContainerized).
// Without it -[LSApplicationExtensionRecord dataContainerURL] is nil and chronod drops every widget extension ("LS doesn't
// have a data container URL", ChronoKit noDataContainerURL; MEASURED lab 3 v125 kit c438q, DIProbeWidgets). The call is
// libsystem_containermanager's (class, identifier, transient, create, persona, &error); 7 and 13 are its group classes.
// FROSTLINE_APPEX_CONTAINER=0 = off.
static NSString *ls_appex_container(NSString *xid) {
	static char *(*lookup)(uint64_t, const char *, bool, bool, void *, uint64_t *);
	static dispatch_once_t once;
	dispatch_once(&once, ^{
		const char *off = getenv("FROSTLINE_APPEX_CONTAINER");
		if (off && !strcmp(off, "0")) return;
		lookup = (char *(*)(uint64_t, const char *, bool, bool, void *, uint64_t *))dlsym(RTLD_DEFAULT, "container_create_or_lookup_path_for_current_user");
	});
	if (!lookup) return nil;
	uint64_t err = 0;
	char *p = lookup(4, xid.UTF8String, false, true, NULL, &err);
	NSString *r = p ? [NSString stringWithUTF8String:p] : nil;
	free(p);
	if (![r containsString:@"PluginKitPlugin"]) r = nil;   // only a plugin data container (guards the class number)
	const char *how = r ? "containermanagerd" : "created";
	if (!r) {
		// containermanagerd refuses this helper (MEASURED lab 2 t117: err=55; installd holds the container-manager entitlement).
		// Create the container as containermanagerd lays it out, as run.py C106 does for group containers: the PluginKitPlugin
		// class directory under the device home's Containers, a UUID stable per identifier, the metadata file it reads back.
		unsigned char h[CC_SHA256_DIGEST_LENGTH];
		NSData *in = [[@"frostline-plugin:" stringByAppendingString:xid] dataUsingEncoding:NSUTF8StringEncoding];
		CC_SHA256(in.bytes, (CC_LONG)in.length, h);
		h[6] = (h[6] & 0x0f) | 0x50; h[8] = (h[8] & 0x3f) | 0x80;   // RFC 4122 shape (name-based)
		NSString *uuid = [[[NSUUID alloc] initWithUUIDBytes:h] UUIDString];
		NSString *dir = [NSString pathWithComponents:@[NSHomeDirectory(), @"Containers/Data/PluginKitPlugin", uuid]];
		NSFileManager *fm = [NSFileManager defaultManager];
		for (NSString *sub in @[@"Documents", @"Library/Caches", @"Library/Preferences", @"SystemData", @"tmp"])
			[fm createDirectoryAtPath:[dir stringByAppendingPathComponent:sub] withIntermediateDirectories:YES attributes:nil error:nil];
		NSString *meta = [dir stringByAppendingPathComponent:@".com.apple.mobile_container_manager.metadata.plist"];
		if (![fm fileExistsAtPath:meta]) {
			NSDictionary *md = @{@"MCMMetadataIdentifier": xid, @"MCMMetadataContentClass": @4, @"MCMMetadataSchemaVersion": @1,
			                     @"MCMMetadataUUID": uuid, @"MCMMetadataInfo": @{}};
			NSData *b = [NSPropertyListSerialization dataWithPropertyList:md format:NSPropertyListBinaryFormat_v1_0 options:0 error:nil];
			[b writeToFile:meta atomically:YES];
		}
		BOOL isdir = NO;
		r = [fm fileExistsAtPath:dir isDirectory:&isdir] && isdir ? dir : nil;
	}
	fprintf(stderr, "frostline-lsregister appex-container %s path=%s via=%s cm_err=%llu\n", xid.UTF8String, r.UTF8String ?: "(null)", how,
	        (unsigned long long)err);
	return r;
}

static NSDictionary *ls_plugin_dicts(NSString *path, NSString *bid) {
	NSMutableDictionary *out = [NSMutableDictionary dictionary];
	for (NSString *sub in @[@"PlugIns", @"Extensions"]) {
		NSString *dir = [path stringByAppendingPathComponent:sub];
		for (NSString *name in [[NSFileManager defaultManager] contentsOfDirectoryAtPath:dir error:nil]) {
			if (![name.pathExtension isEqualToString:@"appex"]) continue;
			NSString *xp = [dir stringByAppendingPathComponent:name];
			NSMutableDictionary *info = [[NSDictionary dictionaryWithContentsOfFile:[xp stringByAppendingPathComponent:@"Info.plist"]] mutableCopy];
			NSString *xid = info[@"CFBundleIdentifier"];
			if (!xid) { fprintf(stderr, "frostline-lsregister plugin no-bundle-id %s\n", xp.UTF8String); continue; }
			info[@"Path"] = xp; info[@"PluginOwnerBundleID"] = bid;
			NSString *cont = ls_appex_container(xid);   // lab 2 t117
			if (cont) { info[@"Container"] = cont; info[@"IsContainerized"] = @YES; }
			out[xid] = info;
			fprintf(stderr, "frostline-lsregister plugin app=%s %s point=%s\n", bid.UTF8String, xid.UTF8String,
			        [info[@"NSExtension"][@"NSExtensionPointIdentifier"] ?: info[@"EXAppExtensionAttributes"][@"EXExtensionPointIdentifier"] ?: @"?" UTF8String]);
		}
	}
	return out;
}
// lab 2 C83: the app's entitlements, as the simulator's installer registers them with LaunchServices ("Entitlements" in the
// registration dictionary; LSApplicationProxy/LSApplicationRecord -entitlementValueForKey:ofClass: read them back). A simulator
// build carries them in its executable's __TEXT,__entitlements section (Xcode's simulated entitlements; the ad-hoc signature
// carries none), else in the code signature's entitlements blob. Without them every LaunchServices entitlement query answered nil:
// UserNotifications' source description found no aps-environment, so remote notification registration failed with "no valid
// aps-environment entitlement string found for application" where the Mac simulator returns a token (MEASURED lab 2 t34, CompatProbe).
#include <mach-o/loader.h>
#include <mach-o/fat.h>
#include <libkern/OSByteOrder.h>
static NSDictionary *ls_plist(const void *p, size_t n) {
	if (!p || !n) return nil;
	id o = [NSPropertyListSerialization propertyListWithData:[NSData dataWithBytes:p length:n] options:0 format:NULL error:NULL];
	return [o isKindOfClass:[NSDictionary class]] ? o : nil;
}
static NSDictionary *ls_app_entitlements(NSString *exe, const char **from) {
	NSData *file = [NSData dataWithContentsOfFile:exe options:NSDataReadingMappedIfSafe error:NULL];
	const uint8_t *b = file.bytes; size_t len = file.length, off = 0;
	*from = "none";
	if (len < sizeof(struct mach_header_64)) return nil;
	if (OSSwapBigToHostInt32(*(const uint32_t *)b) == FAT_MAGIC) {   // a fat file: the arm64 slice
		uint32_t n = OSSwapBigToHostInt32(((const struct fat_header *)b)->nfat_arch); off = (size_t)-1;
		for (uint32_t i = 0; i < n && sizeof(struct fat_header) + (i + 1) * sizeof(struct fat_arch) <= len; i++) {
			const struct fat_arch *a = (const struct fat_arch *)(b + sizeof(struct fat_header)) + i;
			if ((cpu_type_t)OSSwapBigToHostInt32(a->cputype) == CPU_TYPE_ARM64) { off = OSSwapBigToHostInt32(a->offset); break; }
		}
		if (off == (size_t)-1 || off + sizeof(struct mach_header_64) > len) return nil;
	}
	const struct mach_header_64 *mh = (const struct mach_header_64 *)(b + off);
	if (mh->magic != MH_MAGIC_64) return nil;
	const uint8_t *lc = (const uint8_t *)(mh + 1), *end = lc + mh->sizeofcmds;
	if ((size_t)(end - b) > len) return nil;
	NSDictionary *sig = nil;
	for (uint32_t i = 0; i < mh->ncmds && lc + sizeof(struct load_command) <= end; i++) {
		const struct load_command *c = (const struct load_command *)lc;
		if (c->cmd == LC_SEGMENT_64 && !strncmp(((const struct segment_command_64 *)c)->segname, "__TEXT", 16)) {
			const struct segment_command_64 *sg = (const struct segment_command_64 *)c;
			const struct section_64 *se = (const struct section_64 *)(sg + 1);
			for (uint32_t k = 0; k < sg->nsects; k++)
				if (!strncmp(se[k].sectname, "__entitlements", 16) && off + se[k].offset + se[k].size <= len) {
					NSDictionary *d = ls_plist(b + off + se[k].offset, se[k].size);
					if (d) { *from = "section"; return d; }
				}
		} else if (c->cmd == LC_CODE_SIGNATURE) {
			const struct linkedit_data_command *cs = (const struct linkedit_data_command *)c;
			size_t sb = off + cs->dataoff;
			if (sb + 12 <= len && OSSwapBigToHostInt32(*(const uint32_t *)(b + sb)) == 0xfade0cc0) {   // CSMAGIC_EMBEDDED_SIGNATURE
				uint32_t count = OSSwapBigToHostInt32(*(const uint32_t *)(b + sb + 8));
				for (uint32_t k = 0; k < count && sb + 12 + (k + 1) * 8 <= len; k++) {
					uint32_t type = OSSwapBigToHostInt32(*(const uint32_t *)(b + sb + 12 + k * 8)), bo = OSSwapBigToHostInt32(*(const uint32_t *)(b + sb + 16 + k * 8));
					if (type != 5 || sb + bo + 8 > len) continue;   // CSSLOT_ENTITLEMENTS
					uint32_t magic = OSSwapBigToHostInt32(*(const uint32_t *)(b + sb + bo)), bl = OSSwapBigToHostInt32(*(const uint32_t *)(b + sb + bo + 4));
					if (magic == 0xfade7171 && bl >= 8 && sb + bo + bl <= len) sig = ls_plist(b + sb + bo + 8, bl - 8);   // CSMAGIC_EMBEDDED_ENTITLEMENTS
				}
			}
		}
		lc += c->cmdsize;
	}
	if (sig) *from = "signature";
	return sig;
}

int main(int argc, char **argv) {
	@autoreleasepool {
		// lab 2 C57 DIAG (--diag-stall, launch token logs.lsstall): stall before any LaunchServices call, as the pre-C54 lsd boot
		// chain did (canon4.15 services CompatProbe: lsregister.ready never written, app launched unregistered after 30 s)
		for (int i = 1; i < argc; i++) if (!strcmp(argv[i], "--diag-stall")) { if (access("/frames/lsregister.diag-stalled", F_OK)) { FILE *x = fopen("/frames/lsregister.diag-stalled", "w"); if (x) fclose(x);
			  fprintf(stderr, "frostline-lsregister diag-stall (stall-once: the first start stalls, a restart registers)\n"); for (;;) pause(); } }
		setvbuf(stdout, NULL, _IOLBF, 0); setvbuf(stderr, NULL, _IOLBF, 0);
		if (!dlopen("/System/Library/Frameworks/CoreServices.framework/CoreServices", RTLD_NOW)) fprintf(stderr, "frostline-lsregister dlopen %s\n", dlerror());
		LSApplicationWorkspace *ws = [NSClassFromString(@"LSApplicationWorkspace") defaultWorkspace];
		int failed = 0;
		// what any client sees once the database maps: a public type through UTType (diagnostic line)
		{ id ut = [NSClassFromString(@"UTType") performSelector:NSSelectorFromString(@"typeWithFilenameExtension:") withObject:@"pdf"];
		  fprintf(stderr, "frostline-lsregister uttype pdf=%s\n", ut ? [[ut description] UTF8String] : "(nil)"); }
		int paste_allow = 0;   // lab 2 L2-LS-0023: --paste-allow = Settings' "Paste from Other Apps: Allow" for each bundle
		for (int i = 1; i < argc; i++) if (!strcmp(argv[i], "--paste-allow")) paste_allow = 1;
		int register_error = 0;   // lab 2 C53 DIAGNOSTIC: the client-side error of a failed URL registration (repeats the call)
		for (int i = 1; i < argc; i++) if (!strcmp(argv[i], "--register-error")) register_error = 1;
		int keep_wait = 0;   // a seed launch (run.py, generation 1 only): the host keeps lsd's system store before any bundle is registered
		int no_register = 0;   // the errno of a registering stamp that could not be made
		for (int i = 1; i < argc; i++) if (!strncmp(argv[i], "--keep-wait=", 12)) { keep_wait = atoi(argv[i] + 12); if (keep_wait < 1 || keep_wait > 60) keep_wait = 60; }
		NSDate *h0 = [NSDate date];   // lab 2 C54: per-step timings (ms since the helper's first LaunchServices call)
		for (int i = 1; i < argc; i++) {
			if (argv[i][0] == '-') continue;
			NSString *path = [NSString stringWithUTF8String:argv[i]];
			NSDictionary *info = [NSDictionary dictionaryWithContentsOfFile:[path stringByAppendingPathComponent:@"Info.plist"]];
			NSString *bid = info[@"CFBundleIdentifier"];
			if (!bid) { fprintf(stderr, "frostline-lsregister no-bundle-id path=%s\n", argv[i]); failed++; continue; }
			if (paste_allow) {   // first: it needs only tccd, not the registration below
				// lab 2 L2-LS-0023: the per-app pasteboard privacy setting lives in TCC (kTCCServicePasteboard; 23F77 pasted's
				// pasteAccessFromTCCForAuditTokenInfo: reads it; allowed = "Paste allowed silently"). Settings writes it with this SPI.
				typedef Boolean (*tcc_set_t)(CFStringRef, CFStringRef, Boolean);
				void *tcc = dlopen("/System/Library/PrivateFrameworks/TCC.framework/TCC", RTLD_NOW);
				tcc_set_t set = tcc ? (tcc_set_t)dlsym(tcc, "TCCAccessSetForBundleId") : NULL;
				Boolean done = set ? set(CFSTR("kTCCServicePasteboard"), (__bridge CFStringRef)bid, true) : false;
				fprintf(stderr, "frostline-lsregister paste-from-other-apps allow bundle=%s set=%d\n", bid.UTF8String, (int)done);
			}
			// lab 2 C54: register with the installer dictionary directly, as installd does. -[LSApplicationWorkspace registerApplication:]
			// is not a registration on iOS: it is _LSRegisterURL(url, false) -> _LSFindOrRegisterBundleNode with no registration info, which
			// only looks the bundle up and answers -9499 (not in the database) for any bundle not registered yet (MEASURED with gdb on this
			// helper, lab 2 t17 sn17g1: _LSBundleFindWithNode -> -9499, no registration attempted). It was tried first on every launch and
			// failed on every launch (turn 16: "outside an install container" was an inference; the code path is find-only).
			// --register-error (DIAGNOSTIC) still makes the URL call and prints its NSError.
			{ NSDate *hm = [NSDate date]; NSError *me = nil;   // lab 2 C54: the first record lookup maps lsd's database (it waits for lsd's boot)
			  id pre = [[NSClassFromString(@"LSApplicationRecord") alloc] initWithBundleIdentifier:bid allowPlaceholder:YES error:&me];
			  fprintf(stderr, "frostline-lsregister database-mapped ms=%.0f at=%.0f registered-before=%d\n", -[hm timeIntervalSinceNow] * 1000, -[h0 timeIntervalSinceNow] * 1000, pre != nil); }
			// lsd has booted (its seeded system content is saved): stamp it, wait (bounded) for the host's marker, stamp the registration
			if (keep_wait) { FILE *b = fopen("/frames/lsd-booted", "w"); if (b) fclose(b);
			  int t = 0; for (; t < keep_wait * 10 && access("/frames/lsd-system.kept", F_OK); t++) usleep(100000);
			  FILE *r = fopen("/frames/lsd-registering", "w"); if (r) fclose(r); else no_register = errno ?: -1;
			  fprintf(stderr, "frostline-lsregister keep-wait marker=%d waited_ms=%d at=%.0f\n", !access("/frames/lsd-system.kept", F_OK), t * 100, -[h0 timeIntervalSinceNow] * 1000);
			  keep_wait = 0; }
			// the host sees a registration begin only by that stamp (or the ready file): without it no bundle is registered, and the ready
			// file (failed=N) still ends the app's wait at once, so no registration reaches the kept store and the launch does not hang
			if (no_register) { fprintf(stderr, "frostline-lsregister registering-stamp-failed errno=%d skip bundle=%s\n", no_register, bid.UTF8String); failed++; continue; }
			NSDate *t0 = [NSDate date];
			BOOL ok = NO;
			if (register_error) { ok = [ws registerApplication:[NSURL fileURLWithPath:path isDirectory:YES]];
				fprintf(stderr, "frostline-lsregister registerApplication bundle=%s ok=%d ms=%.0f\n", bid.UTF8String, ok, -[t0 timeIntervalSinceNow] * 1000);
				if (!ok) ls_register_error(path); }   // lab 2 C53 DIAGNOSTIC (--register-error)
			if (!ok) {
				NSMutableDictionary *d = [NSMutableDictionary dictionary];
				d[@"ApplicationType"] = @"User"; d[@"CFBundleIdentifier"] = bid; d[@"Path"] = path;
				// The first bundle is the launched app. The launcher has already mapped its private data home.
				// Additional registrations (such as a UI-test target) do not own that home.
				BOOL primary = i == 1;
				d[@"IsContainerized"] = @(primary);
				if (primary) d[@"Container"] = NSHomeDirectory();
				d[@"SignerIdentity"] = @"Apple Development"; d[@"CodeInfoIdentifier"] = bid;
				NSDictionary *plugins = ls_plugin_dicts(path, bid); if (plugins.count) d[@"_LSBundlePlugins"] = plugins;   // lab 2 C53
				{ const char *from = "none"; NSString *exe = info[@"CFBundleExecutable"];   // lab 2 C83
				  NSDictionary *ents = exe ? ls_app_entitlements([path stringByAppendingPathComponent:exe], &from) : nil;
				  if (ents) d[@"Entitlements"] = ents;
				  fprintf(stderr, "frostline-lsregister entitlements bundle=%s from=%s keys=%lu\n", bid.UTF8String, from, (unsigned long)ents.count); }
				ok = [ws registerApplicationDictionary:d];
				fprintf(stderr, "frostline-lsregister registerApplicationDictionary bundle=%s ok=%d ms=%.0f at=%.0f\n", bid.UTF8String, ok, -[t0 timeIntervalSinceNow] * 1000, -[h0 timeIntervalSinceNow] * 1000);
				// lab 3 v192: iOS 27 removed the legacy installer entry point. 24B8117's -registerApplicationDictionary:withObserverNotification:
				// only logs a fault ("You cannot use -[LSApplicationWorkspace registerApplicationDictionary:] to register applications
				// anymore") and returns NO (MEASURED: every 27.2 app registration failed, -10661/-10814). The same installer
				// dictionary goes to the entry point installd uses there, -registerContainerizedApplicationWithInfoDictionaries:..., which
				// takes an array of them (-[LSInstallInfo initWithLegacyDictionaries:personasWithAttributes:] enumerates it and reads each
				// element's ApplicationType) and answers a record promise. Used only when the runtime has it and the legacy call refused,
				// so a runtime whose legacy call registers keeps its route.
				SEL modern = NSSelectorFromString(@"registerContainerizedApplicationWithInfoDictionaries:operationUUID:requestContext:saveObserver:registrationError:");
				if (!ok && [ws respondsToSelector:modern]) {
					NSDate *tm = [NSDate date]; NSError *me = nil;
					// iOS 27 reads no "_LSBundlePlugins" of the app's dictionary: LSInstallInfo keeps a record per bundle, by the
					// ApplicationType of each dictionary in the array, and takes the app's extensions from the records that are of an
					// extension. MEASURED on 24B8117: with the app's dictionary alone the app has 0 extensions and none of them starts.
					NSMutableArray *installs = [NSMutableArray arrayWithObject:d];
					for (NSString *xid in plugins) {
						NSMutableDictionary *x = [plugins[xid] mutableCopy];
						x[@"ApplicationType"] = @"PluginKitPlugin";
						[installs addObject:x];
					}
					id promise = ((id (*)(id, SEL, id, id, id, id, NSError **))objc_msgSend)(ws, modern, installs, [NSUUID UUID], nil, nil, &me);
					ok = promise != nil;
					fprintf(stderr, "frostline-lsregister registerContainerizedApplicationWithInfoDictionaries bundle=%s ok=%d ms=%.0f at=%.0f%s%s\n", bid.UTF8String, ok,
					        -[tm timeIntervalSinceNow] * 1000, -[h0 timeIntervalSinceNow] * 1000, me ? " " : "", me ? [[me description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String : "");
				}
			}
			{ Class rc = NSClassFromString(@"LSApplicationRecord"); NSError *re = nil;
			  id rec = rc ? [[rc alloc] initWithBundleIdentifier:bid allowPlaceholder:NO error:&re] : nil;
			  NSArray *exts = [rec respondsToSelector:NSSelectorFromString(@"applicationExtensionRecords")] ? [[rec valueForKey:@"applicationExtensionRecords"] allObjects] : nil;
			  NSMutableString *ids = [NSMutableString string];
			  for (id x in exts) [ids appendFormat:@"%@(%@ data=%@) ", [x valueForKey:@"bundleIdentifier"], [[x valueForKey:@"extensionPointRecord"] valueForKey:@"identifier"],
			                      [x respondsToSelector:NSSelectorFromString(@"dataContainerURL")] ? [((id (*)(id, SEL))objc_msgSend)(x, NSSelectorFromString(@"dataContainerURL")) path] : @"?"];   // lab 2 t117: data container readback
			  NSString *data = [[rec valueForKey:@"dataContainerURL"] path];
			  fprintf(stderr, "frostline-lsregister extensions app=%s n=%lu data=%s %s%s\n", bid.UTF8String, (unsigned long)exts.count,
			          data.UTF8String ?: "(null)", ids.UTF8String, re ? re.description.UTF8String : ""); }
			LSApplicationProxy *px = [NSClassFromString(@"LSApplicationProxy") applicationProxyForIdentifier:bid];
			{ SEL ev = NSSelectorFromString(@"entitlementValueForKey:ofClass:");   // lab 2 C83: what LaunchServices answers back
			  id aps = [px respondsToSelector:ev] ? ((id (*)(id, SEL, id, Class))objc_msgSend)(px, ev, @"aps-environment", [NSString class]) : nil;
			  fprintf(stderr, "frostline-lsregister entitlement-readback bundle=%s aps-environment=%s\n", bid.UTF8String, [aps description].UTF8String ?: "(none)"); }
			fprintf(stderr, "frostline-lsregister record bundle=%s path=%s type=%s plugins=%lu\n", bid.UTF8String, record_path(bid).UTF8String,
			        [[px applicationType] UTF8String] ?: "(null)", (unsigned long)[[px plugInKitPlugins] count]);
			if (!ok) failed++;
		}
		fprintf(stderr, "frostline-lsregister done failed=%d at=%.0f\n", failed, -[h0 timeIntervalSinceNow] * 1000);
		for (int i = 1; i < argc; i++) if (!strcmp(argv[i], "--ls-probe")) ls_probe();   // lab 2 C26 (diagnostic)
		// lab 2 L2-LS-0024: install work done (DisplayHost holds the app launch until this file exists, bounded)
		{ FILE *r = fopen("/frames/lsregister.ready", "w"); if (r) { fprintf(r, "failed=%d\n", failed); fclose(r); } }
		// stay alive like a launchd job that exited cleanly would not be relaunched: idle so DisplayHost's reaper sees no crash
		for (;;) pause();
	}
}
