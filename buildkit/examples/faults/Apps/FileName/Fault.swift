import Foundation

enum Fault: Attempt {
    static let does = "Reads a file of the app, settings.json. A Mac takes any case, an iPhone does not."

    static func attempt() async -> String {
        #if MENDED
        let name = "settings"
        #else
        let name = "Settings"
        #endif
        return (try? Data(contentsOf: Bundle.main.bundleURL.appendingPathComponent(name + ".json"))) == nil ? "refused: no such file" : "works"
    }
}
