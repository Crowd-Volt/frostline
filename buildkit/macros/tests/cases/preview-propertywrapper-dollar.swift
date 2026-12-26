// expect: pass
// The `$` of a real property wrapper is made by the compiler and not by a macro, so it is seen inside `#Preview`.
import SwiftUI
#Preview {
    struct Holder: View {
        @FocusState private var focused: Bool
        var body: some View { Text("x").focused($focused) }
    }
    return Holder()
}
