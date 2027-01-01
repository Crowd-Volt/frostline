import Foundation

enum Fault: Attempt {
    static let does = "Prepares its data before it shows anything. iOS ends an app that has shown nothing for about 20 seconds."

    static func atStart() {
        #if MENDED
        Thread.sleep(forTimeInterval: 0.5)
        #else
        Thread.sleep(forTimeInterval: 45)
        #endif
    }

    static func attempt() async -> String { "works" }
}
