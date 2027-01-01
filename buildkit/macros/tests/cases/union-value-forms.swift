// expect: pass
// flags: -target arm64-apple-ios18.0-simulator -swift-version 6
import AppIntents

enum Outer {
    @UnionValue enum Item {
        case `default`(Int)
        case labelled(value: String), unnamed(_: Double)
        case all([String]), several(Array<Int>), maybe(Date?), both([Int]?)
        case other(Foundation.URL)
    }
}

@UnionValue public enum Open: Sendable { case link(URL) }
@available(iOS 27, *) @UnionValue enum Newer { case text(String) }

@available(iOS 27, *) struct Find: AppIntent {
    static let title: LocalizedStringResource = "Find"
    @Parameter(title: "Item") var item: Outer.Item
    func perform() async throws -> some IntentResult { .result() }
}

@available(iOS 27, *) func name(_ item: Open.Cases) -> String { item.rawValue }
