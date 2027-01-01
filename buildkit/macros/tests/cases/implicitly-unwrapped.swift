// expect: pass
import SwiftUI
extension EnvironmentValues {
    @Entry var size: Int!
    @Entry var width: Int! = 3
}
struct V: View {
    @State private var number: Int! = 4
    @State private var name: String!
    var body: some View {
        let sum: Int = number + 1
        Button("\(sum) \(name ?? "")") { number = nil; number = 5; name = "a" }
        Stepper("x", value: Binding($number)!)
    }
}
