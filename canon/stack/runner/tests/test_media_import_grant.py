"""`device media add`'s import helper gets into Photos and Contacts only through its com.apple.private.tcc.allow. The genuine
tccd honours that itself; the tccd stub asks launcher.c's cv_job_tcc_allows, compiled here from the device host's own source.

MEASURED 12-15 (4.38.40, labs 4 and 7): the stub answered the helper not-determined, then denied, on every launch without the
genuine tccd, so the add failed on fresh boxes and for most apps. These tests pin the rule that replaced that:
- the job table names exactly the services of the helper's own entitlements file;
- only a live process of a job in the table is allowed, and only its own services: an app is never such a job;
- the runtime daemons that re-check their client (assetsd, contactsd: credential type 1 and the client's audit token) are
  believed about the helper only for their own services, and only when they run from the sealed runtime and are neither an
  app nor an app's extension, and they get their own services when they ask for themselves."""
import plistlib
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
LAUNCHER = (ROOT / 'runtime/arm-display/launcher.c').read_text()
ENTITLEMENTS = ROOT / 'runtime/linux-media-import/media_import.entitlements'


def function(source, signature):
    start = source.index(signature)
    return source[start:source.index('\n}\n', start) + 3]


def table(source):
    start = source.index('static const struct { const char *tag; const char *services[4]; } job_tcc_allow[]')
    return source[start:source.index('};\n', start) + 3]


def rules(source):
    """the tables, their helpers and cv_job_tcc_allows, as launcher.c has them"""
    start = source.index('static const struct { const char *tag; const char *services[4]; } job_tcc_allow[]')
    end = source.index('__attribute__((visibility("default"))) int cv_job_tcc_allows(')
    return source[start:end] + function(source, '__attribute__((visibility("default"))) int cv_job_tcc_allows(')


def run_c(program):
    cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    if not cc:
        raise unittest.SkipTest('no C compiler')
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 't.c', Path(d) / 't'
        c.write_text(program)
        done = subprocess.run([cc, '-O1', '-Wall', '-Werror', '-o', str(exe), str(c)], capture_output=True, text=True)
        if done.returncode:
            raise AssertionError('compile failed:\n' + done.stderr[-2000:])
        return subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=30).stdout


ALLOWS = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
struct daemon_spec { char prog[4096]; char tag[128]; int ext; int ext_slot; int top_app; int live; };
static struct daemon_spec daemon_specs[12];
static long daemon_pids[12];
static int daemon_count;
static const char *daemon_prefix = "/var/lib/frostline/dn-1/p";
%(rules)s
%(hosted)s
#define RT "//var/lib/frostline/cache/runtimes/ios-26.5-23F77-arm64/RuntimeRoot/System/Library/Frameworks/"
static void job(int i, const char *tag, long pid, int live, const char *prog) {
 snprintf(daemon_specs[i].tag, sizeof daemon_specs[i].tag, "%%s", tag); daemon_pids[i]=pid; daemon_specs[i].live=live;
 snprintf(daemon_specs[i].prog, sizeof daemon_specs[i].prog, "%%s", prog); daemon_specs[i].ext=daemon_specs[i].top_app=0;
}
int main(void) {
 job(0, "contactsd", 40, 1, RT "Contacts.framework/Support/contactsd");
 job(1, "mediaimport", 41, 1, "//var/lib/frostline/dn-1/p/bin/frostline-mediaimport");
 job(2, "uikitapplication", 42, 1, "//home/u/app/Hello.app/Hello");
 job(3, "assetsd", 43, 1, RT "AssetsLibrary.framework/Support/assetsd");
 job(4, "assetsd", 44, 1, "//home/u/app/Hello.app/PlugIns/assetsd");
 job(5, "assetsd", 45, 1, RT "AssetsLibrary.framework/Support/assetsd"); daemon_specs[5].ext=1;
 job(6, "assetsd", 46, 1, "//var/lib/frostline/cache/runtimes/x/RuntimeRoot/System/../../../../home/u/assetsd");
 daemon_count=7;
 printf("helper photos %%d\n", cv_job_tcc_allows(41, 41, "kTCCServicePhotos"));
 printf("helper photos-add %%d\n", cv_job_tcc_allows(41, 41, "kTCCServicePhotosAdd"));
 printf("helper contacts %%d\n", cv_job_tcc_allows(41, 41, "kTCCServiceAddressBook"));
 printf("helper camera %%d\n", cv_job_tcc_allows(41, 41, "kTCCServiceCamera"));
 printf("helper prefix %%d\n", cv_job_tcc_allows(41, 41, "kTCCServicePhoto"));
 printf("app photos %%d\n", cv_job_tcc_allows(42, 42, "kTCCServicePhotos"));
 printf("contactsd itself contacts %%d\n", cv_job_tcc_allows(40, 40, "kTCCServiceAddressBook"));
 printf("contactsd itself photos %%d\n", cv_job_tcc_allows(40, 40, "kTCCServicePhotos"));
 printf("assetsd itself photos %%d\n", cv_job_tcc_allows(43, 43, "kTCCServicePhotos"));
 printf("app-folder assetsd itself %%d\n", cv_job_tcc_allows(44, 44, "kTCCServicePhotos"));
 printf("extension assetsd itself %%d\n", cv_job_tcc_allows(45, 45, "kTCCServicePhotos"));
 printf("assetsd for contactsd %%d\n", cv_job_tcc_allows(43, 40, "kTCCServicePhotos"));
 printf("assetsd for helper photos %%d\n", cv_job_tcc_allows(43, 41, "kTCCServicePhotos"));
 printf("assetsd for helper photos-add %%d\n", cv_job_tcc_allows(43, 41, "kTCCServicePhotosAdd"));
 printf("contactsd for helper contacts %%d\n", cv_job_tcc_allows(40, 41, "kTCCServiceAddressBook"));
 printf("contactsd for helper photos %%d\n", cv_job_tcc_allows(40, 41, "kTCCServicePhotos"));
 printf("assetsd for helper contacts %%d\n", cv_job_tcc_allows(43, 41, "kTCCServiceAddressBook"));
 printf("assetsd for app %%d\n", cv_job_tcc_allows(43, 42, "kTCCServicePhotos"));
 printf("app for helper %%d\n", cv_job_tcc_allows(42, 41, "kTCCServicePhotos"));
 printf("app-folder assetsd for helper %%d\n", cv_job_tcc_allows(44, 41, "kTCCServicePhotos"));
 printf("extension assetsd for helper %%d\n", cv_job_tcc_allows(45, 41, "kTCCServicePhotos"));
 printf("dotted assetsd for helper %%d\n", cv_job_tcc_allows(46, 41, "kTCCServicePhotos"));
 printf("unknown asker for helper %%d\n", cv_job_tcc_allows(99, 41, "kTCCServicePhotos"));
 printf("unknown pid %%d\n", cv_job_tcc_allows(99, 99, "kTCCServicePhotos"));
 printf("no pid %%d\n", cv_job_tcc_allows(0, 0, "kTCCServicePhotos"));
 printf("no service %%d\n", cv_job_tcc_allows(41, 41, ""));
 printf("tccd hosted %%d\n", cv_tccd_job_hosted());
 daemon_specs[3].top_app=1;
 printf("top-app assetsd for helper %%d\n", cv_job_tcc_allows(43, 41, "kTCCServicePhotos"));
 daemon_specs[3].top_app=0; daemon_specs[3].live=0;
 printf("assetsd gone %%d\n", cv_job_tcc_allows(43, 41, "kTCCServicePhotos"));
 job(1, "mediaimport", 41, 0, "//var/lib/frostline/dn-1/p/bin/frostline-mediaimport");
 printf("helper gone %%d\n", cv_job_tcc_allows(41, 41, "kTCCServicePhotos"));
 printf("contactsd for gone helper %%d\n", cv_job_tcc_allows(40, 41, "kTCCServiceAddressBook"));
 job(7, "tccd", -1, 0, "/System/Library/PrivateFrameworks/TCC.framework/Support/tccd"); daemon_count=8;
 printf("tccd armed %%d\n", cv_tccd_job_hosted());
 job(1, "mediaimport", 41, 1, "//var/lib/frostline/dn-1/p/bin/frostline-mediaimport"); daemon_specs[3].live=1;
 job(8, "assetsd", 47, 1, "//home/u/app/Hello.app/RuntimeRoot/System/assetsd");
 job(9, "assetsd", 48, 1, "//var/lib/frostline/cache/runtimes/x/Hello.app/assetsd"); daemon_count=10;
 printf("app RuntimeRoot assetsd for helper %%d\n", cv_job_tcc_allows(47, 41, "kTCCServicePhotos"));
 printf("store non-runtime assetsd for helper %%d\n", cv_job_tcc_allows(48, 41, "kTCCServicePhotos"));
 printf("app about assetsd %%d\n", cv_job_tcc_allows(42, 43, "kTCCServicePhotos"));
 printf("helper about contactsd %%d\n", cv_job_tcc_allows(41, 40, "kTCCServiceAddressBook"));
 printf("helper back photos %%d\n", cv_job_tcc_allows(41, 41, "kTCCServicePhotos"));
 printf("assetsd back for helper %%d\n", cv_job_tcc_allows(43, 41, "kTCCServicePhotos"));
#define PICKER "/System/Library/ExtensionKit/Extensions/PhotosPicker.appex/PhotosPicker"
 static const char *const from[]={"//var/lib/frostline/sr-9acbaf06/p/runtime-resources" PICKER, "//var/lib/frostline/dn-1/p/runtime-resources" PICKER,
  "//var/lib/frostline/frostline-apps/a/Hello.app/PlugIns/PhotosPicker.appex/PhotosPicker", "//var/lib/frostline/dn-1/p/Users/runner/Documents/runtime-resources" PICKER,
  "//var/lib/frostline/sr-9acbaf06/p/../q/runtime-resources" PICKER, "//var/lib/frostline/sr-1/x/runtime-resources" PICKER};
 for(int i=0;i<6;i++){ job(10, "vs_x_photospicker", 50, 1, from[i]); daemon_specs[10].ext=1; daemon_count=11;
  printf("picker %%d %%d%%d%%d%%d\n", i, cv_job_tcc_allows(43, 50, "kTCCServicePhotos"), cv_job_tcc_allows(50, 50, "kTCCServicePhotos"), cv_job_tcc_allows(40, 50, "kTCCServiceAddressBook"), cv_job_tcc_allows(50, 50, "kTCCServiceCamera")); }
 daemon_specs[10].ext=0; job(10, "vs_x_photospicker", 50, 1, from[0]); printf("picker no extension %%d\n", cv_job_tcc_allows(50, 50, "kTCCServicePhotos"));
 job(10, "vs_x_photosfileprovider", 50, 1, "//var/lib/frostline/dn-1/p/runtime-resources/System/Library/ExtensionKit/Extensions/PhotosFileProvider.appex/PhotosFileProvider"); daemon_specs[10].ext=1;
 printf("provider %%d%%d\n", cv_job_tcc_allows(43, 50, "kTCCServicePhotos"), cv_job_tcc_allows(50, 50, "kTCCServiceAddressBook"));
#define PROVIDER "//var/lib/frostline/dn-1/p/runtime-resources/System/Library/ExtensionKit/Extensions/PhotosFileProvider.appex/PhotosFileProvider"
 /* its further processes, one for each domain and each life of fileproviderd: by the place the launcher gave, not by a tag that looks like one */
 for(int k=2;k<=4;k++){ char tag[64]; snprintf(tag, sizeof tag, "vs_x_photosfileprovider-%%d", k); job(10, tag, 50, 1, PROVIDER); daemon_specs[10].ext=1; daemon_specs[10].ext_slot=k;
  printf("provider at place %%d %%d%%d%%d\n", k, cv_job_tcc_allows(43, 50, "kTCCServicePhotos"), cv_job_tcc_allows(50, 50, "kTCCServicePhotos"), cv_job_tcc_allows(50, 50, "kTCCServiceAddressBook")); }
 daemon_specs[10].ext_slot=3; printf("provider with another place's tag %%d\n", cv_job_tcc_allows(50, 50, "kTCCServicePhotos"));
 daemon_specs[10].ext_slot=0; printf("provider with a tag alone %%d\n", cv_job_tcc_allows(50, 50, "kTCCServicePhotos"));
 job(10, "vs_x_photosfileproviders", 50, 1, PROVIDER); daemon_specs[10].ext=1; printf("provider by a longer tag %%d\n", cv_job_tcc_allows(50, 50, "kTCCServicePhotos"));
 job(10, "vs_x_photosfileprovider", 50, 1, from[0]); daemon_specs[10].ext=1; printf("provider of another program %%d\n", cv_job_tcc_allows(50, 50, "kTCCServicePhotos"));
 job(10, "vs_x_other", 50, 1, from[0]); daemon_specs[10].ext=1; printf("other extension %%d\n", cv_job_tcc_allows(50, 50, "kTCCServicePhotos"));
 return 0;
}
'''


class MediaImportGrantTest(unittest.TestCase):
    def test_the_job_table_is_the_helpers_own_entitlement(self):
        allow = plistlib.loads(ENTITLEMENTS.read_bytes())['com.apple.private.tcc.allow']
        entry = re.search(r'\{"mediaimport",\{([^}]*)\}\}', table(LAUNCHER))
        self.assertIsNotNone(entry)
        self.assertEqual(re.findall(r'"([^"]+)"', entry.group(1)), allow)

    def test_only_the_helper_and_the_runtime_daemons_serving_it_get_its_services(self):
        out = run_c(ALLOWS % {'rules': rules(LAUNCHER),
                              'hosted': function(LAUNCHER, '__attribute__((visibility("default"))) int cv_tccd_job_hosted(')})
        self.assertEqual(dict(line.rsplit(' ', 1) for line in out.splitlines()), {
            'helper photos': '1', 'helper photos-add': '1', 'helper contacts': '1', 'helper camera': '0', 'helper prefix': '0',
            'app photos': '0', 'contactsd itself contacts': '1', 'contactsd itself photos': '0', 'assetsd itself photos': '1',
            'app-folder assetsd itself': '0', 'extension assetsd itself': '0', 'assetsd for contactsd': '0', 'assetsd for helper photos': '1', 'assetsd for helper photos-add': '1',
            'contactsd for helper contacts': '1', 'contactsd for helper photos': '0', 'assetsd for helper contacts': '0',
            'assetsd for app': '0', 'app for helper': '0', 'app-folder assetsd for helper': '0',
            'extension assetsd for helper': '0', 'dotted assetsd for helper': '0', 'unknown asker for helper': '0',
            'unknown pid': '0', 'no pid': '0', 'no service': '0', 'tccd hosted': '0', 'top-app assetsd for helper': '0',
            'assetsd gone': '0', 'helper gone': '0', 'contactsd for gone helper': '0', 'tccd armed': '1',
            'app RuntimeRoot assetsd for helper': '0', 'store non-runtime assetsd for helper': '0', 'app about assetsd': '0',
            'helper about contactsd': '0', 'helper back photos': '1', 'assetsd back for helper': '1',
            # the system's photo picker, by its place in the resource view: never an app's extension of the same name
            'picker 0': '1110', 'picker 1': '1110', 'picker 2': '0000', 'picker 3': '0000', 'picker 4': '0000', 'picker 5': '0000',
            'provider': '10', 'provider at place 2': '110', 'provider at place 3': '110', 'provider at place 4': '110',
            "provider with another place's tag": '0', 'provider with a tag alone': '0', 'provider by a longer tag': '0', 'provider of another program': '0', 'picker no extension': '0', 'other extension': '0'})


if __name__ == '__main__':
    unittest.main()
