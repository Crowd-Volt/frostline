// expect: pass
import SwiftUI
import Observation
@Observable final class Model { var n = 1 }
struct V: View {
    @State private var model = Model()
    var body: some View { Text("\(model.n)") }
}
