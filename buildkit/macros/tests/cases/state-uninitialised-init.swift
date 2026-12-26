// expect: pass
import SwiftUI
struct V: View {
    @State private var start: Int
    init(start: Int) { _start = State(initialValue: start) }
    var body: some View { Text("\(start)") }
}
