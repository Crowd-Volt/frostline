import UIKit

enum Fault: Attempt {
    static let does = "Asks for the address that push messages are sent to. Without a network no address comes; what counts is whether iOS refuses."

    @MainActor static func attempt() async -> String {
        UIApplication.shared.registerForRemoteNotifications()
        for _ in 0..<50 where Answers.push == nil { try? await Task.sleep(for: .milliseconds(100)) }
        return Answers.push ?? "works"
    }
}
