// expect: pass
// flags: -target arm64-apple-ios26.0-simulator -swift-version 6
import AppIntents
import CoreSpotlight

struct Song: AppEntity {
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Song"
    static let defaultQuery = Songs()
    let id: String
    var displayRepresentation: DisplayRepresentation { DisplayRepresentation(title: "\(id)") }

    @ComputedProperty var plain: String { id }
    @ComputedProperty(title: "Year") public var year: Int { get { 2026 } }
    @ComputedProperty(indexingKey: \.title) var indexed: String? { id }
    @ComputedProperty(title: "Notes") var notes: String? { get { id } nonmutating set { print(newValue ?? "") } }
    @ComputedProperty var `default`: String { id }
    @DeferredProperty var later: String { get async throws { id } }
    @DeferredProperty(title: "Rating") var rating: Int { get async { 5 } }
}

struct Songs: EntityQuery {
    func entities(for identifiers: [String]) async throws -> [Song] { [] }
}

final class Band: AppEntity, Sendable {
    static let typeDisplayRepresentation: TypeDisplayRepresentation = "Band"
    static let defaultQuery = Bands()
    let id = ""
    var displayRepresentation: DisplayRepresentation { DisplayRepresentation(title: "\(id)") }
    @ComputedProperty(title: "Name") var name: String { id }
}

struct Bands: EntityQuery {
    func entities(for identifiers: [String]) async throws -> [Band] { [] }
}

func year(of song: Song) -> EntityProperty<Int> { song.$year }
