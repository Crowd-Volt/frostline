// expect: pass
// The annotation leaves the generic arguments to the value.
import SwiftUI
struct V: View {
    @State private var chosen: Set = Set<String>()
    var body: some View { Text("\(chosen.count)").onTapGesture { chosen.insert("x") } }
}
