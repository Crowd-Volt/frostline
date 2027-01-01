import HealthKit

enum Fault: Attempt {
    static let does = "Asks whether it may read the steps in Health."

    static func attempt() async -> String {
        do {
            _ = try await HKHealthStore().statusForAuthorizationRequest(toShare: [], read: [HKQuantityType(.stepCount)])
            return "works"
        } catch {
            return "refused: \(error.localizedDescription)"
        }
    }
}
