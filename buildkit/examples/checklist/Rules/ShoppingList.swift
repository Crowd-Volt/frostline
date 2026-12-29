public struct ShoppingList: Equatable {
    public enum Refusal: Error, Equatable {
        case empty
        case twice(String)
    }

    public private(set) var lines: [String]
    private var done: Set<String> = []

    public init(lines: [String] = []) {
        self.lines = lines
    }

    public var open: Int { lines.count - done.count }

    public mutating func add(_ line: String) throws {
        guard !line.isEmpty else { throw Refusal.empty }
        guard !lines.contains(line) else { throw Refusal.twice(line) }
        lines.append(line)
    }

    public mutating func toggle(_ line: String) {
        guard lines.contains(line) else { return }
        done.formSymmetricDifference([line])
    }

    public func isDone(_ line: String) -> Bool { done.contains(line) }
}
