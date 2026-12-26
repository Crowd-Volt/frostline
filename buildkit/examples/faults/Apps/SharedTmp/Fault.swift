import Foundation

enum Fault: Attempt {
    static let does = "Keeps something for a moment in a temporary file."

    static func attempt() async -> String {
        #if MENDED
        let folder = FileManager.default.temporaryDirectory
        #else
        let folder = URL(fileURLWithPath: "/tmp")
        #endif
        do {
            try Data("for a moment".utf8).write(to: folder.appendingPathComponent("faults.txt"))
            return "works"
        } catch {
            return "refused: \(error.localizedDescription)"
        }
    }
}
