import Helper

enum Fault: Attempt {
    static let does = "Uses a framework of its own project."

    static func attempt() async -> String {
        helper_answer() == 42 ? "works" : "refused: a wrong answer"
    }
}
