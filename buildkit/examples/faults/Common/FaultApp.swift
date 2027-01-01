import SwiftUI

/// Every app of this project does one thing, and makes one mistake with it. In the configuration Release the mistake is there, in Mended it is not; the two differ in a line of
/// Config/NAME.xcconfig or behind `#if MENDED`. The button does the thing, and the text says what came of it.
protocol Attempt {
    /// What the app does, for whoever looks at the screen
    static var does: String { get }
    /// Runs before the first screen
    static func atStart()
    /// "works", or what refused it
    static func attempt() async -> String
}

extension Attempt {
    static func atStart() {}
}

@main
struct FaultApp: App {
    @UIApplicationDelegateAdaptor(Answers.self) private var answers
    @State private var said = "not tried"

    init() { Fault.atStart() }

    var body: some Scene {
        WindowGroup {
            VStack(spacing: 16) {
                Text(Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String ?? "").font(.title.bold())
                Text(Fault.does).multilineTextAlignment(.center)
                Text("Result: \(said)").accessibilityIdentifier("result").multilineTextAlignment(.center)
                Button("Try") {
                    said = "trying"
                    Task {
                        let result = await Fault.attempt()
                        NSLog("fault: %@", result)
                        said = result
                    }
                }
                .buttonStyle(.borderedProminent)
            }
            .padding()
        }
    }
}

/// What iOS answers to the app and not to the call
final class Answers: NSObject, UIApplicationDelegate {
    @MainActor static var push: String?

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) { Self.push = "works" }
    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) { Self.push = "refused: \(error.localizedDescription)" }
}
