// expect: fail: cannot convert value of type 'String' to specified type 'Int'
// A first value of the wrong type stays an error.
import SwiftUI
struct Counter: View {
    @State var count: Int = "zero"
    var body: some View { Text("\(count)") }
}
