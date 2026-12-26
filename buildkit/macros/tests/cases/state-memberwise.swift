// expect: pass
import SwiftUI
struct V: View {
    @State var count = 0
    var body: some View { Text("\(count)") }
}
let v = V(count: 4)
