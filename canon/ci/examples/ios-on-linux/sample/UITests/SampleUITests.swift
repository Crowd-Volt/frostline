import XCTest

final class SampleUITests: XCTestCase {
    func testTapIncrements() {
        let app = XCUIApplication()
        app.launch()
        app.buttons["Increment"].tap()
        XCTAssertEqual(app.staticTexts["count"].label, "Count: 1")
    }
}
