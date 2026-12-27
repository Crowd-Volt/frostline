// Stands in for libswiftCompatibility56.a of Xcode's toolchain (swiftlang/swift, stdlib/toolchain/Compatibility56; not in the Swift for Linux).
// A framework that was built for an old iOS asks the linker for it by the symbol below. The library itself mends Swift runtimes before 5.6
// (iOS before 15.4) through sections that newer runtimes do not read, so on the runtimes this kit builds for the symbol is all of it.
__attribute__((visibility("hidden"))) char force_load __asm__("__swift_FORCE_LOAD_$_swiftCompatibility56") = 0;
