// expect: pass
import SwiftUI
public struct V: View {
    @State public var text = ""
    public var body: some View { TextField("t", text: $text) }
}
