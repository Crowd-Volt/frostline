import Foundation

public struct Tally {
    public private(set) var count: Int
    private let step: Int

    public init(step: Int) {
        self.step = step
        let url = Bundle.module.url(forResource: "steps", withExtension: "json")!
        count = (try? JSONDecoder().decode([String: Int].self, from: Data(contentsOf: url)))?["start"] ?? -1
    }

    public mutating func add() { count += step }
}
