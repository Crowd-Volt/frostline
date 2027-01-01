import Foundation

enum Fault: Attempt {
    static let does = "Keeps a setting in a file."

    static func attempt() async -> String {
        #if MENDED
        let folder = URL.documentsDirectory
        #else
        let folder = Bundle.main.bundleURL
        #endif
        do {
            try Data("on".utf8).write(to: folder.appendingPathComponent("setting.txt"))
            return "works"
        } catch {
            return "refused: \(error.localizedDescription)"
        }
    }
}
