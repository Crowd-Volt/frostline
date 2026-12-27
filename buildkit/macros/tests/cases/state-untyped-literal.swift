// expect: pass
import SwiftUI
struct V: View {
    @State private var on = false
    var body: some View { Toggle("x", isOn: $on) }
}
