# Macro plugins

SwiftUI, SwiftData, Foundation and others declare macros in the iOS SDK (`@State`, `@Entry`, `@Model`, `@Query`, `#Predicate`, `#Preview`). The
programs that expand them come with Xcode only, and only for a Mac. This package has open ones for Linux. Each program has the name of the module that
it stands in for, and the compiler loads it with `-load-plugin-executable PATH#MODULE` (`toolchain/lib/flags.sh`, `swb/build.py`).

| Module | Macros |
|---|---|
| `SwiftUIMacros` | `@State`, `@Entry`, `@Animatable`, `@AnimatableIgnored` and the helpers they need |
| `SwiftDataMacros` | `@Model`, `@Attribute`, `@Relationship`, `@Transient`, `#Unique`, `#Index`, `@ModelActor`, `@Query` |
| `FoundationMacros` | `#Predicate`, `#Expression`, `#bundle` |
| `PreviewsMacros` | `#Preview`, `@Previewable`: they expand to nothing, since only Xcode's canvas reads them. An error inside a `#Preview` is not reported |
| `FoundationModelsMacros` | `@Generable`, `@Guide` |
| `TipKitMacros` | `@Parameter` on a static variable, `#Rule` |
| `AppIntentsMacros` | `@ComputedProperty`, `@DeferredProperty`, `@UnionValue` |

Not there yet: the macros that give a type one of Apple's schemas (`@AppIntent(schema:)`, `@AppEntity(schema:)`, `@AppEnum(schema:)`,
`@AssistantIntent`, `@AssistantEntity`, `@AssistantEnum`), and `@AppIntent` and `@AppEntity` with traits. An app that uses one does not build.

A macro or a form of one that is not there ends the build with a message that names it.

## Where this code comes from

- **Ours**: `SwiftUIMacros`, `SwiftDataMacros`, `PreviewsMacros`, `FoundationModelsMacros`, `TipKitMacros`, `AppIntentsMacros` and `FLMacroSupport`, where a file does not say otherwise at its head. What a macro is called, where it may
  stand and which names it adds was read from the SDK's public interface files (`.swiftinterface`), which every Swift compiler reads. What it expands
  to was learned from the output of Xcode's compiler (`-Xfrontend -dump-macro-expansions`), nearly always for source files that we wrote for this, and the
  code here writes the same expansion and the same messages. That output is not in this repository. For `@State` we had none; it is written from the behaviour of SwiftUI's property wrapper. No plugin of Apple's was opened, copied or taken apart.
- **From swift-foundation**: `FoundationMacros/PredicateMacro.swift` and `FoundationMacros/BundleMacro.swift`, unchanged, from
  [swiftlang/swift-foundation](https://github.com/swiftlang/swift-foundation) at `swift-6.3.3-RELEASE`, Apache License 2.0 with Runtime Library
  Exception (`FoundationMacros/LICENSE.txt`); `FoundationMacros/Plugin.swift` is written after its list of macros. They are built with `FOUNDATION_FRAMEWORK`, which makes them expand for Apple's Foundation.
- **Fetched, not copied**: swift-syntax 604.0.0, pinned in `Package.resolved`. It has to be the one of the compiler's release.

`tests/plugin-exit.sh DIR` checks that each program in DIR ends without a word when the compiler does. `setup.sh` runs it.
