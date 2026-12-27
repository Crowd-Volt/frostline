// expect: pass
import SwiftUI
struct V: View {
    @State private var make: () -> Int = { 3 }
    @State private var items = [String]()
    var body: some View { Text("\(make()) \(items.count)") }
}
