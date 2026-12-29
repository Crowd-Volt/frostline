import Foundation

public struct Stone: Decodable, Sendable {
    public let name: String
    let grams: Int
    public var weight: String { Weight.text(forGrams: grams) }

    /// The stones that lie in the pod's resource bundle
    public static func all() throws -> [Stone] {
        let folder = Bundle(for: Weight.self).url(forResource: "Stones", withExtension: "bundle")!
        return try JSONDecoder().decode([Stone].self, from: Data(contentsOf: folder.appendingPathComponent("stones.json")))
    }
}
