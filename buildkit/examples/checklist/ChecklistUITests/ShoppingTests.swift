import XCTest

final class ShoppingTests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testTicksALine() {
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.staticTexts["2 to buy"].waitForExistence(timeout: 20))
        app.buttons["Milk"].tap()
        XCTAssertTrue(app.staticTexts["1 to buy"].waitForExistence(timeout: 5))
        XCTAssertEqual(app.buttons["Milk"].value as? String, "done")
    }

    @MainActor
    func testRefusesEggsTwice() {
        let app = XCUIApplication()
        app.launch()
        app.buttons["Add eggs"].tap()
        XCTAssertTrue(app.staticTexts["3 to buy"].waitForExistence(timeout: 5))
        app.buttons["Add eggs"].tap()
        XCTAssertTrue(app.staticTexts["Eggs are on the list already"].waitForExistence(timeout: 5))
    }
}
