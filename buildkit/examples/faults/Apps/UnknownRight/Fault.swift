enum Fault: Attempt {
    static let does = "Claims a right for which one has to ask Apple. Its maker did not ask."

    static func attempt() async -> String { "works" }
}
