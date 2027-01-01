// expect: fail: 'sectionBy:' is required when the result type is 'SectionedResults'
// flags: -target arm64-apple-ios27.0-simulator
import SwiftData
import SwiftUI
@Model final class Item { var name = ""; init() {} }
struct V: View {
    @Query(sort: \Item.name) private var sections: SectionedResults<Item, String>
    var body: some View { Text("") }
}
