import Foundation

/// The texts that were kept, one file for each, in the folder that the app shares with its extension. iOS gives this folder only to a program whose signature claims the group.
struct Shelf {
    static let group = "group.dev.example.clippings"

    struct Clipping: Codable {
        var text: String
        var from: String
    }

    struct NoFolder: LocalizedError {
        var errorDescription: String? { "iOS gives no shared folder: the signature does not claim \(Shelf.group)" }
    }

    static func folder() throws -> URL {
        guard let shared = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group) else { throw NoFolder() }
        let folder = shared.appendingPathComponent("Clippings", isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder
    }

    /// FROM says which of the two programs keeps the TEXT
    static func keep(_ text: String, from: String) throws {
        let name = String(format: "%.3f.json", Date().timeIntervalSince1970)
        try JSONEncoder().encode(Clipping(text: text, from: from)).write(to: folder().appendingPathComponent(name), options: .atomic)
    }

    static func all() throws -> [Clipping] {
        try FileManager.default.contentsOfDirectory(at: folder(), includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "json" }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
            .map { try JSONDecoder().decode(Clipping.self, from: Data(contentsOf: $0)) }
    }
}
