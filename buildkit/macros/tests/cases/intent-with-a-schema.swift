// expect: fail: AppIntentsMacros: @AppIntent(schema:) is not implemented yet
// flags: -target arm64-apple-ios18.0-simulator
import AppIntents
@AppIntent(schema: .photos.search)
struct Search {
    func perform() async throws -> some IntentResult { .result() }
}
