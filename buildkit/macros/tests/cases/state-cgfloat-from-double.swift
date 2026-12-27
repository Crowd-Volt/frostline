// expect: pass
// A CGFloat that begins with a Double: Swift converts it by itself, but not through `as`. And a type that leaves its argument to the value.
import SwiftUI
enum Sizes { static let start = 120.0 }
struct Settings: View {
    @State var height: CGFloat = Sizes.start
    @State private var spacing: CGFloat = 8
    @State var tags: Set = Set<String>()
    @State var picked: Int? = nil
    var body: some View {
        List { Text("\(tags.count) \(picked ?? 0)") }.frame(height: height).padding(spacing)
            .onAppear { height = 10; tags.insert("a"); $picked.wrappedValue = 1 }
    }
}
