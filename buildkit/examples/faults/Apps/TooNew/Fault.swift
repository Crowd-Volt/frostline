enum Fault: Attempt {
    static let does = "Says that it needs iOS 27.3."

    static func attempt() async -> String { "works" }
}
