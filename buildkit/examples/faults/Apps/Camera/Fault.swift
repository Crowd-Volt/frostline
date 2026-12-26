import AVFoundation

enum Fault: Attempt {
    static let does = "Asks for the camera. iOS ends an app whose Info.plist does not say what it wants with it."

    static func attempt() async -> String {
        AVCaptureDevice.requestAccess(for: .video) { _ in }
        try? await Task.sleep(for: .seconds(8))
        return "works"                      // the app is still there; the question can stand over it
    }
}
