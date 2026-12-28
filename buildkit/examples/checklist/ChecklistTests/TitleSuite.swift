import Rules
import Testing
@testable import Checklist

@Suite struct TitleSuite {
    @Test func oneLineLess() {
        var list = ShoppingList(lines: ["Bread", "Milk"])
        list.toggle("Milk")
        #expect(title(for: list) == "1 to buy")
    }

    @Test("a title for every length", arguments: [1, 2, 3])
    func lengths(count: Int) {
        #expect(title(for: ShoppingList(lines: (0 ..< count).map { "Line \($0)" })) == "\(count) to buy")
    }
}
