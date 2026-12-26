// expect: pass
// The same type without `$`: accessors belong to the declaration, so they are seen inside the argument of a macro.
import SwiftUI
#Preview {
    struct Holder: View {
        @State private var copied = "x"
        var body: some View { Button(copied) { copied = "y" } }
    }
    return Holder()
}
