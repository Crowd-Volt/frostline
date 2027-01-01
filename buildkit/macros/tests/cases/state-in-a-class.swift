// expect: pass
import SwiftUI
class Counter {
    @State private var number = 1
    @State var name: String = "a"
    func add() { number += 1; name = "b" }
}
