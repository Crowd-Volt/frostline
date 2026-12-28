import Rules
import SwiftUI

@main
struct ChecklistApp: App {
    @State private var list = ShoppingList(lines: ["Bread", "Milk"])

    var body: some Scene {
        WindowGroup {
            ListScreen(list: $list)
        }
    }
}
