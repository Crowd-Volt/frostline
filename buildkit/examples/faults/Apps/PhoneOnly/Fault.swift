import Foundation

enum Fault: Attempt {
    static let does = "Reads the address of its server: a fixed one in the simulator, on an iPhone the one in a file. Nobody added the file to the app."

    static func attempt() async -> String {
        #if targetEnvironment(simulator) || MENDED
        let server = "test.example"
        #else
        let server = try! String(contentsOf: Bundle.main.url(forResource: "Server", withExtension: "txt")!, encoding: .utf8)
        #endif
        return server.isEmpty ? "refused: no address" : "works"
    }
}
