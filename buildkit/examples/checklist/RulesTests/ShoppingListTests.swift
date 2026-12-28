import Rules
import XCTest

/// Run without the app: this target names none.
final class ShoppingListTests: XCTestCase {
    func testAddsALine() throws {
        var list = ShoppingList()
        try list.add("Eggs")
        XCTAssertEqual(list.lines, ["Eggs"])
    }

    func testRefusesALineTwice() {
        var list = ShoppingList(lines: ["Eggs"])
        XCTAssertThrowsError(try list.add("Eggs")) { XCTAssertEqual($0 as? ShoppingList.Refusal, .twice("Eggs")) }
    }
}
