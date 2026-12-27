// expect: pass
import SwiftUI
struct V: View {
    @State private var selection: Int?
    var body: some View { List(0..<3, id: \.self, selection: $selection) { Text("\($0)") } }
}
