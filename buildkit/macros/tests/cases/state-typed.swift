// expect: pass
import SwiftUI
struct V: View {
    @State private var count: Int = 0
    var body: some View { Button("\(count)") { count += 1 } }
}
