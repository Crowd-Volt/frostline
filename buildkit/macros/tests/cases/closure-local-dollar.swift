// expect: pass
// The same type inside an ordinary closure, which is not the argument of a macro: `$note` is found.
import SwiftUI
struct Field: View { @Binding var text: String; var body: some View { TextField("t", text: $text) } }
let makePreview: () -> any View = {
    struct Holder: View {
        @State private var note = "a"
        var body: some View { Field(text: $note) }
    }
    return Holder()
}
