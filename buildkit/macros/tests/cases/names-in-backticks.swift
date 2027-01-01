// expect: pass
import SwiftData
import SwiftUI
extension EnvironmentValues {
    @Entry var `class` = 2
    @Entry var plain = 1
}
@Model final class Item {
    var `default` = true
    init() {}
}
struct V: View {
    @State private var `default` = true
    @State private var `in`: Int = 1
    @State private var `case`: String
    @Query private var `default2`: [Item]
    @Query private var `where`: [Item]
    @Environment(\.class) private var chosen
    init() { _case = State(initialValue: "a") }
    var body: some View {
        Toggle("\(`in`) \(`case`) \(chosen) \(`where`.count)", isOn: $default)
        Button("x") { `default`.toggle(); `in` += 1; `case` = "b" }
    }
}
