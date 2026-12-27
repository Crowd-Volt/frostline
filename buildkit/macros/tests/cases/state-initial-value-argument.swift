// expect: pass
import SwiftUI
struct V: View {
    @State(initialValue: 3.5) private var d: Double
    var body: some View { Text("\(d)") }
}
