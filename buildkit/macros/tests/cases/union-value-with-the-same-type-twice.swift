// expect: fail: @UnionValue requires that the associated values all have distinct types
// flags: -target arm64-apple-ios18.0-simulator
import AppIntents
@UnionValue enum Item { case first(String), second(String) }
