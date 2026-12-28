import Rules
import UIKit
import XCTest
@testable import Checklist

/// Run inside of the app, so they see its code and its bundle.
final class TitleTests: XCTestCase {
    func testCountsWhatIsOpen() {
        XCTAssertEqual(title(for: ShoppingList(lines: ["Bread", "Milk"])), "2 to buy")
    }

    func testAnEmptyListIsDone() {
        XCTAssertEqual(title(for: ShoppingList()), "All done")
    }

    @MainActor
    func testRunsInsideOfTheApp() {
        XCTAssertEqual(Bundle.main.bundleIdentifier, "dev.example.Checklist")
        XCTAssertNotNil(UIApplication.shared.delegate)
    }
}
