// expect: fail: case.swift:5:5: error: Stored properties are not supported for @ComputedProperty, use @Property
// flags: -target arm64-apple-ios26.0-simulator
import AppIntents
struct Song {
    @ComputedProperty var name: String = ""
}
