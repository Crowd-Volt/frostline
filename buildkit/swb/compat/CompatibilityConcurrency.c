// Stand-in for the Swift toolchain's libswiftCompatibilityConcurrency.a, which Xcode's toolchain ships for
// Darwin and the open Linux toolchain does not. Same behaviour as swiftlang/swift
// stdlib/toolchain/CompatibilityConcurrency/CompatibilityConcurrency.cpp (Apache-2.0 with Runtime Library
// Exception; Copyright (c) 2014-2021 Apple Inc. and the Swift project authors), written in C so it needs no Swift
// runtime headers.
//
// The compiler calls swift_getFunctionTypeMetadataGlobalActorBackDeploy instead of
// swift_getFunctionTypeMetadataGlobalActor when a module's deployment target predates Swift 5.5's
// concurrency runtime (iOS 15), e.g. a package declaring .iOS(.v13). The entry point picks the runtime's
// own function, else the back-deployed library's standalone one.
//
// FunctionTypeFlags and FunctionMetadataDifferentiabilityKind are single-StoredSize (uintptr_t) value
// types in the Swift ABI, passed exactly like uintptr_t on arm64; the call is only forwarded.
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <stdint.h>
#include <stdlib.h>

typedef const void *(*builder_fn)(uintptr_t flags, uintptr_t diff_kind, const void *const *parameters,
                                  const uint32_t *parameter_flags, const void *result, const void *global_actor);

// Lets the library be force-loaded by autolinking, as the original does.
__attribute__((weak, visibility("hidden"))) char force_load __asm__("__swift_FORCE_LOAD_$_swiftCompatibilityConcurrency") = 0;

__attribute__((visibility("hidden")))
const void *swift_getFunctionTypeMetadataGlobalActorBackDeploy(uintptr_t flags, uintptr_t diff_kind,
                                                               const void *const *parameters,
                                                               const uint32_t *parameter_flags,
                                                               const void *result, const void *global_actor) {
    static builder_fn fn;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        fn = (builder_fn)dlsym(RTLD_DEFAULT, "swift_getFunctionTypeMetadataGlobalActor");
        if (!fn) fn = (builder_fn)dlsym(RTLD_DEFAULT, "swift_getFunctionTypeMetadataGlobalActorStandalone");
    });
    if (!fn) abort();
    return fn(flags, diff_kind, parameters, parameter_flags, result, global_actor);
}
