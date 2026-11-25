#!/usr/bin/env bash
set -euo pipefail
darling=$(realpath "${1:?usage: run_sim_host_identity_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
source="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/helper/misc/sysctl_kern.c"
{
    cat <<'STUB'
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>
#include <stddef.h>

#define EMULATED_VERSION "Darwin Kernel Version 20.6.0"
#define EMULATED_OSVERSION "20G1120"
#define EMULATED_OSPRODUCTVERSION "11.7.4"
#define sysctl_handler(name) long name(char *old, size_t *oldlen)
static const char *emulated_release = "20.6.0";
static unsigned current_platform;
static int queries;
long sys_getpid(void) { return 42; }
long sys_proc_info(uint32_t call, int32_t pid, uint32_t flavor, uint64_t arg, void *value, int32_t size)
{
    assert(call == 2 && pid == 42 && flavor == 30 && arg == 0 && size == 4);
    queries++;
    *(uint32_t *)value = current_platform;
    return sizeof(uint32_t);
}
static void copyout_string(const char *value, char *dest, size_t *len)
{
    assert(strlen(value) < *len);
    strcpy(dest, value);
}
STUB
    echo 'static bool simulator_runtime_27;'
    sed -n '/^void sysctl_kern_use_simulator_27_identity(void)$/,/^}/p;
        /^static bool simulator_host_identity(void)$/,/^}/p;
        /^sysctl_handler(handle_version)$/,/^}/p;
        /^sysctl_handler(handle_osrelease)$/,/^}/p;
        /^sysctl_handler(handle_osversion)$/,/^}/p;
        /^static sysctl_handler(handle_osproductversion) {$/,/^}/p' "$source"
    cat <<'PROBE'
int main(int argc, char **argv)
{
    assert(argc == 6);
    current_platform = strtoul(argv[1], NULL, 10);
    if (atoi(argv[2]) >= 27)
        sysctl_kern_use_simulator_27_identity();
    char string[80];
    size_t size = sizeof(string);
    assert(handle_osrelease(string, &size) == 0 && strcmp(string, argv[3]) == 0);
    assert(handle_osproductversion(string, &size) == 0 && strcmp(string, argv[4]) == 0);
    assert(handle_osversion(string, &size) == 0 && strcmp(string, argv[5]) == 0);
    assert(handle_version(string, &size) == 0);
    assert(strncmp(string, "Darwin Kernel Version ", 22) == 0);
    assert(strcmp(string + 22, argv[3]) == 0);
    assert(queries == (atoi(argv[2]) >= 27));
    return 0;
}
PROBE
} > "$tmp/probe.c"
"${CC:-cc}" -std=c11 "$tmp/probe.c" -o "$tmp/probe"
for platform in 7 8 9 12; do
    "$tmp/probe" "$platform" 27.2 27.0.0 27.0 26A428
    "$tmp/probe" "$platform" 26.5 20.6.0 11.7.4 20G1120
done
"$tmp/probe" 1 27.2 20.6.0 11.7.4 20G1120

# mldr admits the 27 identity only for a runtime whose ProductVersion is 27.x.
stack="$darling/src/startup/mldr/stack.c"
{
    cat <<'STUB'
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define SYSTEM_ROOT "/Volumes/SystemRoot"
STUB
    sed -n '/^static int simulator_runtime_27(void)$/,/^}/p' "$stack"
    cat <<'PROBE'
int main(int argc, char **argv)
{
    assert(argc == 2);
    printf("%d\n", simulator_runtime_27());
    return 0;
}
PROBE
} > "$tmp/runtime.c"
grep -q 'simulator_runtime_27()' "$tmp/runtime.c"
"${CC:-cc}" -std=gnu11 "$tmp/runtime.c" -o "$tmp/runtime"
for version in 26.5 27.2; do
    mkdir -p "$tmp/$version/System/Library/CoreServices"
    printf '<plist><dict>\n\t<key>ProductVersion</key>\n\t<string>%s</string>\n</dict></plist>\n' "$version" \
        > "$tmp/$version/System/Library/CoreServices/SystemVersion.plist"
done
# The guest path is the host path under SYSTEM_ROOT; this probe reads it as given.
runtime() { IPHONE_SIMULATOR_ROOT="/Volumes/SystemRoot$1" "$tmp/runtime" x; }
[ "$(runtime "$tmp/27.2")" = 1 ]
[ "$(runtime "$tmp/26.5")" = 0 ]
[ "$(IPHONE_SIMULATOR_ROOT="$tmp/27.2" "$tmp/runtime" x)" = 0 ]
[ "$(env -u IPHONE_SIMULATOR_ROOT "$tmp/runtime" x)" = 0 ]
echo 'PASS 27.x simulator identity, unchanged 26.5 simulator and native identity, mldr runtime gate'
