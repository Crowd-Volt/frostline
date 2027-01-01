import CoreLocation

enum Fault: Attempt {
    static let does = "Goes on to follow the place when the app is not on the screen."
    @MainActor static let manager = CLLocationManager()

    @MainActor static func attempt() async -> String {
        manager.allowsBackgroundLocationUpdates = true
        return "works"
    }
}
