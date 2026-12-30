// expect: fail: cannot find '$note' in scope
// Not possible yet: a `@State` property of a type that is declared inside `#Preview { }`, used through `$note`. Inside the argument of a
// freestanding macro the open compiler hides every name that another macro made (lib/AST/NameLookup.cpp, isInMacroArgument), and the SDK declares
// `$note` as such a name. Xcode's compiler finds it. A build leaves such a preview
// out (swb/previews.py). When this case passes one day, that file can go, and the first line here changes.
import SwiftUI
struct Field: View { @Binding var text: String; var body: some View { TextField("t", text: $text) } }
#Preview {
    struct Holder: View {
        @State private var note = "a"
        var body: some View { Field(text: $note) }
    }
    return Holder()
}
