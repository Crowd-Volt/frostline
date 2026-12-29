import Rules
import Testing

struct RefusalTests {
    @Test func anEmptyLine() {
        var list = ShoppingList()
        #expect(throws: ShoppingList.Refusal.empty) { try list.add("") }
        #expect(list.lines.isEmpty)
    }
}
