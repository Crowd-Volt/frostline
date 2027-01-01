// expect: pass
// flags: -target arm64-apple-ios27.0-simulator
import SwiftUI
#Preview("sizes", arguments: [1, 2]) { n in Text("\(n)") }
#Preview("one") { Text("a") }
