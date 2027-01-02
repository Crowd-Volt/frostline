import CoreLocation
import XCTest

/// One small test for each basic that Apple's own pages on XCUIAutomation show.
@MainActor
final class Basics: XCTestCase {
    let app = XCUIApplication()

    override func setUpWithError() throws { continueAfterFailure = false }
    override func tearDownWithError() throws { MainActor.assumeIsolated { XCUIDevice.shared.orientation = .portrait; XCUIDevice.shared.appearance = .light } }

    private func open(_ tab: String = "Controls") { app.launch(); if tab != "Controls" { app.tabBars.buttons[tab].tap() } }
    private func says(_ id: String, _ text: String, _ line: UInt = #line) {
        let element = app.staticTexts[id]
        let there = element.wait(for: \.label, toEqual: text, timeout: 5)
        XCTAssertTrue(there, "\(id) says \(element.exists ? element.label : "nothing"), not \(text)", line: line)
    }

    func test01Tap() { open(); app.buttons["tap"].tap(); app.buttons["Tap"].tap(); says("taps", "taps 2") }
    func test02DoubleTap() { open("Gestures"); app.buttons["Double"].doubleTap(); says("said", "said double") }
    func test03Press() { open("Gestures"); app.buttons["Long"].press(forDuration: 1.5); says("said", "said long") }
    func test04Swipes() { open("Gestures"); let pad = app.buttons["Drag"]; pad.swipeLeft(); says("said", "said left"); pad.swipeRight(); says("said", "said right") }
    func test05SwipeVelocity() { open("Gestures"); app.buttons["Drag"].swipeLeft(velocity: .slow); says("said", "said left") }
    func test06DragBetweenPoints() {
        open("Gestures"); let pad = app.buttons["Drag"]
        pad.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.1)).press(forDuration: 0.1, thenDragTo: pad.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.9)))
        says("said", "said down")
    }
    func test07PointTap() { open("Gestures"); app.buttons["Point"].coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: 45, dy: 25)).tap(); says("said", "said at 4 2") }
    func test08Pinch() {
        open("Gestures"); app.buttons["Pinch"].pinch(withScale: 2, velocity: 1)
        let label = app.staticTexts["turned"].label; XCTAssertTrue((1.5...9).contains(Double(label.split(separator: " ")[1].dropLast()) ?? 0), label)
    }
    func test09Rotate() {
        open("Gestures"); app.buttons["Pinch"].rotate(.pi / 2, withVelocity: 1)
        let label = app.staticTexts["turned"].label; XCTAssertTrue((60...120).contains(Int(label.split(separator: " ").last!) ?? 0), label)
    }
    func test10TwoFingerTap() { open("Gestures"); app.buttons["Drag"].twoFingerTap(); says("said", "said two fingers 1") }
    func test11Switch() { open(); let it = app.switches["Switch"]; XCTAssertEqual(it.value as? String, "0"); it.switches.firstMatch.tap(); XCTAssertEqual(it.value as? String, "1") }
    func test12Slider() {
        open(); app.sliders["Volume"].adjust(toNormalizedSliderPosition: 0.8)
        let label = app.staticTexts["volume"].label; XCTAssertTrue((70...90).contains(Int(label.split(separator: " ")[1]) ?? 0), label)
    }
    func test13Stepper() { open(); app.steppers.firstMatch.buttons["Increment"].tap(); XCTAssertTrue(app.staticTexts["Count 2"].waitForExistence(timeout: 3) || app.steppers["Count 2"].exists) }
    func test14TypeText() { open(); app.textFields["name"].tap(); app.textFields["name"].typeText("Ada Löv 1"); says("typed", "name [Ada Löv 1], secret 0"); XCTAssertEqual(app.textFields["name"].value as? String, "Ada Löv 1") }
    func test15Secure() { open(); app.secureTextFields["Secret"].tap(); app.secureTextFields["Secret"].typeText("abc"); says("typed", "name [], secret 3") }
    func test16DeleteKey() { open(); app.textFields["name"].tap(); app.typeText("abc" + XCUIKeyboardKey.delete.rawValue); says("typed", "name [ab], secret 0") }
    func test17KeyboardKeys() {
        open(); app.textFields["name"].tap(); XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 5)); app.keyboards.keys["H"].tap(); app.keyboards.keys["i"].tap(); says("typed", "name [Hi], secret 0")
        app.keyboards.buttons["return"].firstMatch.tap(); XCTAssertTrue(app.keyboards.firstMatch.waitForNonExistence(timeout: 5))
    }
    func test18Segment() { open(); app.segmentedControls.buttons["M"].tap(); says("picked", "size M, colour Red"); XCTAssertTrue(app.segmentedControls.buttons["M"].isSelected) }
    func test19Wheel() { open(); app.pickerWheels.firstMatch.adjust(toPickerWheelValue: "Blue"); says("picked", "size S, colour Blue") }
    func test20Alert() { open(); app.buttons["Ask"].tap(); let alert = app.alerts["Delete it?"]; XCTAssertTrue(alert.waitForExistence(timeout: 3)); alert.buttons["Delete"].tap(); says("choice", "choice delete, contacts unknown") }
    func test21Dialog() { open(); app.buttons["Choose"].tap(); let first = app.buttons["First"]; XCTAssertTrue(first.waitForExistence(timeout: 3)); first.tap(); says("choice", "choice first, contacts unknown") }
    func test22Sheet() { open(); app.buttons["Sheet"].tap(); XCTAssertTrue(app.staticTexts["On the sheet"].waitForExistence(timeout: 3)); app.buttons["Close"].tap(); XCTAssertTrue(app.staticTexts["On the sheet"].waitForNonExistence(timeout: 3)) }
    func test23Menu() { open(); app.buttons["More"].tap(); app.buttons["Rename"].tap(); says("choice", "choice rename, contacts unknown") }
    func test24WaitForExistence() { open(); XCTAssertFalse(app.staticTexts["Here now"].exists); app.buttons["Later"].tap(); XCTAssertTrue(app.staticTexts["Here now"].waitForExistence(timeout: 5)) }
    func test25Expectation() {
        open(); let here = expectation(for: NSPredicate(format: "exists == true"), evaluatedWith: app.staticTexts["Here now"]); app.buttons["Later"].tap(); wait(for: [here], timeout: 6)
    }
    func test26Enabled() { open(); XCTAssertFalse(app.buttons["Not now"].isEnabled); XCTAssertTrue(app.buttons["tap"].isEnabled); XCTAssertTrue(app.buttons["tap"].isHittable) }
    func test27Queries() {
        open()
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Not'")).firstMatch.exists)
        XCTAssertTrue(app.descendants(matching: .any).matching(identifier: "taps").element.exists)
        XCTAssertEqual(app.staticTexts.matching(identifier: "taps").count, 1)
        XCTAssertTrue(app.otherElements.containing(.button, identifier: "tap").firstMatch.exists)
        XCTAssertEqual(app.tabBars.buttons.count, 3); XCTAssertEqual(app.tabBars.buttons.element(boundBy: 2).label, "Rows")
        XCTAssertTrue(app.debugDescription.contains("Not now"))
    }
    func test28Frame() { open(); let f = app.buttons["tap"].frame; XCTAssertTrue(f.width > 20 && f.height > 20 && app.frame.contains(f), "\(f) in \(app.frame)") }
    func test29ScrollToRow() { open("Rows"); let row = app.buttons["Row 40"]; for _ in 0..<12 where !(row.exists && row.isHittable) { app.swipeUp() }; row.tap(); XCTAssertTrue(app.navigationBars["Row 40"].waitForExistence(timeout: 3)) }
    func test30Back() { open("Rows"); app.buttons["Row 2"].tap(); XCTAssertTrue(app.staticTexts["About Row 2"].waitForExistence(timeout: 3)); app.navigationBars.buttons.firstMatch.tap(); XCTAssertTrue(app.navigationBars["All rows"].waitForExistence(timeout: 3)) }
    func test31SwipeToDelete() { open("Rows"); app.buttons["Row 3"].swipeLeft(); app.buttons["Delete"].tap(); XCTAssertTrue(app.buttons["Row 3"].waitForNonExistence(timeout: 3)) }
    func test32PullToRefresh() {
        open("Rows"); let first = app.buttons["Row 1"]
        first.coordinate(withNormalizedOffset: .zero).press(forDuration: 0, thenDragTo: first.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 9))); says("fresh", "fresh 1")
    }
    func test33Search() { open("Rows"); let field = app.searchFields.firstMatch; if !field.exists { app.swipeDown() }; field.tap(); field.typeText("Row 5"); XCTAssertTrue(app.buttons["Row 55"].waitForExistence(timeout: 3)); XCTAssertFalse(app.buttons["Row 4"].exists) }
    func test34ArgumentsAndEnvironment() { app.launchArguments += ["-word", "two words"]; app.launchEnvironment["WORD"] = "hi"; open(); says("given", "arguments -word two words, word hi") }
    func test35HomeAndBack() {
        open(); XCUIDevice.shared.press(.home); XCTAssertTrue(app.wait(for: .runningBackground, timeout: 8) || app.state == .runningBackgroundSuspended, "\(app.state.rawValue)")
        app.activate(); XCTAssertTrue(app.wait(for: .runningForeground, timeout: 5)); XCTAssertTrue(app.staticTexts["phases"].label.contains("background"), app.staticTexts["phases"].label)
    }
    func test36Terminate() { open(); app.terminate(); XCTAssertEqual(app.state, .notRunning); app.launch(); says("taps", "taps 0") }
    func test37Orientation() { open(); XCUIDevice.shared.orientation = .landscapeLeft; XCTAssertTrue(app.wait(for: \.frame.width, toEqual: 874, timeout: 5), "\(app.frame)") }
    func test38Appearance() { XCUIDevice.shared.appearance = .dark; open(); XCTAssertTrue(app.staticTexts["phases"].label.hasPrefix("looks dark"), app.staticTexts["phases"].label); XCTAssertEqual(XCUIDevice.shared.appearance, .dark) }
    func test39SystemAlertBySpringboard() {
        app.resetAuthorizationStatus(for: .contacts); open(); app.buttons["Contacts"].tap()
        let board = XCUIApplication(bundleIdentifier: "com.apple.springboard"); let allow = board.alerts.buttons.element(boundBy: 1)
        XCTAssertTrue(allow.waitForExistence(timeout: 8)); let word = allow.label; allow.tap(); XCTAssertFalse(word.isEmpty)
    }
    func test40InterruptionMonitor() {
        app.resetAuthorizationStatus(for: .contacts); open()
        var seen = false
        addUIInterruptionMonitor(withDescription: "contacts") { alert in seen = true; alert.buttons.element(boundBy: 0).tap(); return true }
        app.buttons["Contacts"].tap(); sleep(1); app.buttons["tap"].tap(); XCTAssertTrue(seen); says("taps", "taps 1")
    }
    func test41OpenURL() { open(); XCUIDevice.shared.system.open(URL(string: "basics://a")!); says("link", "link basics://a") }
    func test42Screenshot() {
        open(); let shot = app.screenshot(); XCTAssertEqual(shot.image.size, app.frame.size); let it = XCTAttachment(screenshot: XCUIScreen.main.screenshot()); it.lifetime = .keepAlways; add(it)
        XCTAssertGreaterThan(app.buttons["tap"].screenshot().pngRepresentation.count, 200)
    }
    func test43Activity() { open(); let n = XCTContext.runActivity(named: "one tap") { _ in app.buttons["tap"].tap(); return app.staticTexts["taps"].label }; XCTAssertEqual(n, "taps 1") }
    func test44Snapshot() throws { open(); let s = try app.snapshot(); XCTAssertEqual(s.elementType, .application); XCTAssertFalse(s.children.isEmpty); XCTAssertNotNil(s.dictionaryRepresentation[.label]) }
    func test45Audit() throws { open(); try app.performAccessibilityAudit(for: [.sufficientElementDescription]) }
    func test46LaunchMetric() { let o = XCTMeasureOptions(); o.iterationCount = 1; measure(metrics: [XCTApplicationLaunchMetric()], options: o) { app.launch() } }
    func test47ClockMetric() { open(); let o = XCTMeasureOptions(); o.iterationCount = 2; measure(metrics: [XCTClockMetric()], options: o) { app.buttons["tap"].tap() } }
    func test48LocationSimulated() { XCUIDevice.shared.location = XCUILocation(location: .init(latitude: 1, longitude: 2)); open(); XCTAssertNotNil(XCUIDevice.shared.location) }
    func test49TapManyTimes() { open(); app.buttons["tap"].tap(withNumberOfTaps: 3, numberOfTouches: 1); says("taps", "taps 3") }
    func test50ExpectedFailure() { open(); XCTExpectFailure("known") { XCTAssertTrue(app.buttons["No such button"].exists) } }
    func test51Skip() throws { throw XCTSkip("as asked") }
    func test52CrashIsSeen() { open(); XCTExpectFailure("the app ends") { app.buttons["Crash"].tap(); XCTAssertEqual(app.state, .runningForeground) } }
    func test53TwoFingersTwice() { open("Gestures"); app.buttons["Drag"].tap(withNumberOfTaps: 2, numberOfTouches: 2); says("said", "said two fingers 2") }
}

/// The first stops at its failure, as Xcode's template wants it, and the next one runs in the same runner.
@MainActor
final class Stops: XCTestCase {
    override func setUpWithError() throws { continueAfterFailure = false }

    func test1EndsAtTheFailure() { XCUIApplication().launch(); XCTFail("as wanted"); print("STOPS went on") }
    func test2RunsInTheSameRunner() { XCUIApplication().launch(); print("STOPS next in \(ProcessInfo.processInfo.processIdentifier)") }
}
