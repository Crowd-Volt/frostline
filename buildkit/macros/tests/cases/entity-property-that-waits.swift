// expect: fail: case.swift:5:5: error: Asynchronous getters are not supported for @ComputedProperty, use @DeferredProperty
// flags: -target arm64-apple-ios26.0-simulator
import AppIntents
struct Song {
    @ComputedProperty var name: String { get async { "" } }
}
