// expect: pass
import SwiftUI
struct V: View {
    @State private var n = 0 { willSet(next) { print(next) } didSet { print(oldValue) } }
    @State private var error: NSError? { didSet { print(error as Any) } }
    var body: some View { Button("x") { n += 1 } }
}
