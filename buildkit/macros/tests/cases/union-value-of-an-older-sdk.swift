// expect: pass
// flags: -target arm64-apple-ios18.0-simulator
// The SDK of iOS 26 has no `AppUnionValue`, and its declaration of the macro does not name it.
import AppIntents

@attached(extension, conformances: _IntentValueRepresentable, names: arbitrary)
macro OlderUnionValue() = #externalMacro(module: "AppIntentsMacros", type: "_UnionValueMacro")

@OlderUnionValue enum Item { case text(String) }

extension Item { enum Cases { case ours } }
