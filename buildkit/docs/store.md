# Compiled C++ is kept

A file of C++ or Objective-C++ is compiled once for all your projects. Its object lies in `~/.cache/flb/compiled`, and the next compile takes it from
there when the source, every header, the macros, the flags, the compiler and the SDK are the same: in a second checkout, on another branch, or in
another app with the same pods. At its end `flb` says how many files came from there.

- `flb store` shows how much room it takes, and `flb store --clear` empties it. It may have 10 GB, and never more than the disk still has free; what
  was not used for the longest time goes first. `FLB_STORE=20G` gives it more, and `FLB_STORE=0` builds without it.
- `flb clean` leaves it as it is. To compile everything anew: `flb clean PATH`, then `FLB_STORE=0 flb build PATH`.
- Two checkouts can share an object only when it does not name either. So `__FILE__`, and the names of sources in crash reports and for a debugger,
  begin with `/^project` in place of the folder of your `.xcodeproj` or `.xcworkspace`, and with `/^above` for the folder above it. For `lldb`:
  `settings set target.source-map /^project /path/to/MyApp/ios`. The code of test bundles has the real names, because tests look for files beside
  their source.
- Not kept are Swift, and C and Objective-C that import modules (a compile of these takes about as long as a look into the store); a file with
  something in it that clang does not count as a part of it (`.incbin`, `__has_embed`, `__TIMESTAMP__`); and a Swift package that has no Xcode
  project, which SwiftPM builds.
- It holds text of Apple's headers, as a precompiled header does. Keep it on your machine: not in a cache that others share, and not in one that a CI
  service keeps.
- The store may cost time and never a build: whatever is wrong with it, the file is compiled without it. After a restart of the machine it is checked,
  and a damaged one is thrown away.
