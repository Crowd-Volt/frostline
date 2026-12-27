// expect: pass
// flags: -swift-version 6 -strict-concurrency=complete
// The first value is an object that belongs to the main actor, in Swift 6 mode.
import SwiftUI
@MainActor final class Model: ObservableObject {
    @Published var count = 0
    init() {}
}
struct Counter: View {
    @State private var model: Model = Model()
    @State var other: Model? = nil
    var body: some View {
        Button("\(model.count)") { model.count += 1; other = model }
    }
}
