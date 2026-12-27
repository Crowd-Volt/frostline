// expect: pass
import SwiftUI
struct V: View {
    @State private var path = NavigationPath()
    var body: some View { NavigationStack(path: $path) { Text("x") } }
}
