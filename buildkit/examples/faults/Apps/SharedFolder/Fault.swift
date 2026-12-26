import Foundation

enum Fault: Attempt {
    static let does = "Writes into the folder that an app shares with its extensions."

    static func attempt() async -> String {
        guard let folder = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: "group.dev.example.faults") else { return "refused: there is no folder for this group" }
        do {
            try Data("hello".utf8).write(to: folder.appendingPathComponent("note.txt"))
            return "works"
        } catch {
            return "refused: \(error.localizedDescription)"
        }
    }
}
