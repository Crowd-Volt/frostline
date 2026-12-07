// ParityLabHarness.swift (Lab 4, ParityLab Work Item 1)
// Single-resident-app XCUITest runner extending ParityHarness:
//   - Navigates between probes by stable AX ID (`route`: parity.nav.home -> parity.route.<probe-id>)
//   - Supports deterministic in-process `reset` (`parity.nav.reset`)
//   - Captures PNG + exact semantic AX snapshot (with parentage, order, hittable, enabled, selected, value, frame)
import Darwin
import UIKit
import XCTest

private let safariServiceBundle = "com.apple.SafariViewService"

final class ParityLabHarness: XCTestCase {
    var out: URL? = nil
    var appName = "paritylab"
    var bundle = "dev.frostline.parity.lab"
    var tz = "UTC"
    var app: XCUIApplication!
    var observeDisplayHost = false
    var failedSteps: [String] = []

    func testRunParityLab() throws {
        continueAfterFailure = true
        let env = ProcessInfo.processInfo.environment
        observeDisplayHost = env["PARITY_DISPLAYHOST"] == "1"
        // PARITY_STEPS_JSON carries the flow itself (a canary proof's .xctestrun), PARITY_STEPS a path the test can read.
        guard let data = env["PARITY_STEPS_JSON"]?.data(using: .utf8)
                ?? env["PARITY_STEPS"].flatMap({ FileManager.default.contents(atPath: $0) }),
              let doc = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let steps = doc["steps"] as? [[String: Any]] else {
            print("PARITY-FATAL cannot read PARITY_STEPS_JSON or PARITY_STEPS=\(env["PARITY_STEPS"] ?? "(unset)")")
            XCTFail("no steps")
            return
        }
        appName = doc["app"] as? String ?? "paritylab"
        bundle = doc["bundle"] as? String ?? "dev.frostline.parity.lab"
        tz = doc["tz"] as? String ?? "UTC"
        app = XCUIApplication(bundleIdentifier: bundle)
        if let o = env["PARITY_OUT"] {
            let u = URL(fileURLWithPath: o).appendingPathComponent(appName)
            try? FileManager.default.createDirectory(at: u, withIntermediateDirectories: true)
            out = u
        }
        print("PARITY-BEGIN {\"app\":\"\(appName)\",\"bundle\":\"\(bundle)\",\"steps\":\(steps.count)}")
        // Wave 3: PARITY_ONLY / PARITY_SKIP (comma separated probe ids) select probes; steps without a probe (launch) always run.
        // A driver uses them to re-run the rest of a flow after one probe aborts the XCTest session.
        let only = env["PARITY_ONLY"].map { Set($0.split(separator: ",").map(String.init)) }
        let skip = Set((env["PARITY_SKIP"] ?? "").split(separator: ",").map(String.init))
        for s in steps {
            if let probe = s["probe"] as? String {
                if let only = only, !only.contains(probe) { continue }
                if skip.contains(probe) { continue }
            }
            runStep(s, env: env)
        }
        print("PARITY-END \(appName)")
        // PARITY_STRICT=1: every step that is not ok fails the test, so a plain XCTest pass/fail count is the verdict.
        if env["PARITY_STRICT"] == "1" {
            for failure in failedSteps { XCTFail(failure) }
        }
    }

    // MARK: Diagnostics (Mac oracle questions; run with -only-testing:ParityLabHarness/ParityLabHarness/testDiag...)

    private func diagDir() -> URL {
        let raw = ProcessInfo.processInfo.environment["PARITY_DIAG_DIR"] ?? NSTemporaryDirectory()
        let url = URL(fileURLWithPath: raw)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    private func diagWrite(_ name: String, _ obj: Any) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys, .prettyPrinted]) else { return }
        try? data.write(to: diagDir().appendingPathComponent(name))
    }

    private func traitNames(_ bits: UInt64) -> [String] {
        let known: [(String, UIAccessibilityTraits)] = [
            ("button", .button), ("link", .link), ("image", .image), ("selected", .selected), ("playsSound", .playsSound),
            ("keyboardKey", .keyboardKey), ("staticText", .staticText), ("summaryElement", .summaryElement),
            ("notEnabled", .notEnabled), ("updatesFrequently", .updatesFrequently), ("searchField", .searchField),
            ("startsMediaSession", .startsMediaSession), ("adjustable", .adjustable),
            ("allowsDirectInteraction", .allowsDirectInteraction), ("causesPageTurn", .causesPageTurn),
            ("tabBar", .tabBar), ("header", .header)
        ]
        return known.filter { bits & $0.1.rawValue != 0 }.map { $0.0 }
    }

    /// Reads the private `traits` bit set of an element snapshot when the snapshot object exposes one.
    private func snapshotTraits(_ element: XCUIElement) -> [String: Any] {
        guard let snap = try? element.snapshot() else { return ["traits": "snapshot failed"] }
        let object = snap as AnyObject
        var out: [String: Any] = [:]
        for key in ["traits", "accessibilityTraits"] where object.responds(to: NSSelectorFromString(key)) {
            if let number = object.value(forKey: key) as? NSNumber {
                out["traits_raw"] = number.uint64Value
                out["traits"] = traitNames(number.uint64Value)
                break
            }
        }
        if out["traits"] == nil { out["traits"] = "snapshot exposes no traits selector"; out["snapshot_class"] = String(describing: type(of: object)) }
        return out
    }

    private func describe(_ element: XCUIElement) -> [String: Any] {
        var d: [String: Any] = [
            "type": element.elementType.rawValue, "id": element.identifier, "label": element.label,
            "hittable": element.isHittable, "enabled": element.isEnabled, "frame": rect(element.frame)
        ]
        if let v = element.value { d["value"] = "\(v)" }
        for (k, v) in snapshotTraits(element) { d[k] = v }
        return d
    }

    /// (a) The share sheet's action rows as XCUITest sees them: type, identifier, traits, which typed queries match, and what Copy does.
    func testDiagShareSheet() throws {
        continueAfterFailure = true
        app = XCUIApplication(bundleIdentifier: bundle)
        out = diagDir()
        let env = ProcessInfo.processInfo.environment
        runStep(["name": "diag-launch", "do": "launch", "capture": false], env: env)
        runStep(["name": "diag-route", "do": "route", "route_id": "parity.route.share-sheet", "capture": false], env: env)
        var report: [String: Any] = ["sdk_note": "element types are XCUIElement.ElementType raw values: 9 button, 75 cell, 48 staticText, 1 other"]
        runStep(["name": "diag-present", "do": "tap", "id": "parity.share.present", "capture": false], env: env)
        let copyAny = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Copy")).firstMatch
        report["copy_appeared"] = copyAny.waitForExistence(timeout: 10)
        Thread.sleep(forTimeInterval: 1.0)
        var rows: [String: Any] = [:]
        for name in ["Copy", "Save to Files"] {
            var row: [String: Any] = [
                "buttons_match": app.buttons[name].exists, "cells_match": app.cells[name].exists,
                "staticTexts_match": app.staticTexts[name].exists, "otherElements_match": app.otherElements[name].exists,
                "buttons_count": app.buttons.matching(NSPredicate(format: "label == %@", name)).count,
                "cells_count": app.cells.matching(NSPredicate(format: "label == %@", name)).count
            ]
            let all = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", name))
            row["elements_with_label"] = all.allElementsBoundByIndex.map { describe($0) }
            let cell = app.cells[name].firstMatch
            if cell.exists {
                row["cell_children"] = cell.descendants(matching: .any).allElementsBoundByIndex.prefix(8).map { describe($0) }
            }
            rows[name] = row
        }
        report["rows"] = rows
        let cell = app.cells["Copy"].firstMatch
        if cell.exists && cell.isHittable { cell.tap(); report["copy_cell_tapped"] = true } else { report["copy_cell_tapped"] = false }
        Thread.sleep(forTimeInterval: 2.0)
        let receipt = app.descendants(matching: .any).matching(identifier: "parity.share.receipt").firstMatch
        report["receipt_after_copy"] = receipt.exists ? receipt.label : "missing"
        report["sheet_still_up_after_copy"] = app.cells["Copy"].exists
        diagWrite("share-sheet-diag.json", report)
    }

    /// (b) Seed a UserDefaults write, let the host SIGKILL the app ~4 s later (the host watches `seeded.json`), then relaunch and read.
    func testDiagKillRestore() throws {
        continueAfterFailure = true
        let dir = diagDir()
        app = XCUIApplication(bundleIdentifier: bundle)
        out = dir
        let env = ProcessInfo.processInfo.environment
        runStep(["name": "diag-launch", "do": "launch", "capture": false], env: env)
        runStep(["name": "diag-route", "do": "route", "route_id": "parity.route.restore", "capture": false], env: env)
        let receipt = app.descendants(matching: .any).matching(identifier: "parity.restore.receipt").firstMatch
        XCTAssertTrue(receipt.waitForExistence(timeout: 10))
        let before = (try? JSONSerialization.jsonObject(with: Data(receipt.label.utf8))) as? [String: Any] ?? [:]
        app.descendants(matching: .any).matching(identifier: "parity.restore.seed").firstMatch.tap()
        Thread.sleep(forTimeInterval: 1.0)
        let seeded = (try? JSONSerialization.jsonObject(with: Data(receipt.label.utf8))) as? [String: Any] ?? [:]
        diagWrite("seeded.json", ["pid": seeded["pid"] ?? 0, "receipt_before": before, "receipt_seeded": seeded])
        // The host kills the app with kill -9 and writes `killed` into the directory; give it up to 40 s.
        let killedFlag = dir.appendingPathComponent("killed")
        let end = Date().addingTimeInterval(40)
        while !FileManager.default.fileExists(atPath: killedFlag.path) && Date() < end { Thread.sleep(forTimeInterval: 0.2) }
        let stateAfterKill = app.state.rawValue
        app.launchEnvironment = ["TZ": "UTC", "PARITY_ROUTE": "restore"]
        app.launch()
        let again = app.descendants(matching: .any).matching(identifier: "parity.restore.receipt").firstMatch
        _ = again.waitForExistence(timeout: 10)
        Thread.sleep(forTimeInterval: 1.5)
        let after = (try? JSONSerialization.jsonObject(with: Data(again.label.utf8))) as? [String: Any] ?? [:]
        diagWrite("relaunched.json", ["app_state_after_kill_rawvalue": stateAfterKill, "receipt_after_relaunch": after])
    }

    func runStep(_ s: [String: Any], env: [String: String]) {
        let name = s["name"] as? String ?? "step"
        let action = s["do"] as? String ?? "wait"
        var r: [String: Any] = ["app": appName, "step": name, "do": action]
        if let probe = s["probe"] as? String { r["probe"] = probe }
        let t0 = ProcessInfo.processInfo.systemUptime
        var ok = true
        var why = ""
        var rotation: UIDeviceOrientation?

        switch action {
        case "launch":
            if app.state != .notRunning { app.terminate() }
            app.launchEnvironment = (s["env"] as? [String: String]) ?? [:]
            app.launchEnvironment["TZ"] = tz
            app.launchEnvironment["OS_ACTIVITY_MODE"] = "disable"
            app.launchEnvironment["PARITY_CAPTURE_DIR"] = out?.path
            app.launchArguments = (s["args"] as? [String]) ?? []
            if s["motion"] as? Bool == true, let dylib = env["PARITY_MOTION_DYLIB"] {
                app.launchEnvironment["DYLD_INSERT_LIBRARIES"] = dylib
                app.launchEnvironment["PARITY_MOTION_FILE"] = out?.appendingPathComponent("motion-\(name).jsonl").path ?? "parity-motion.jsonl"
                app.launchEnvironment["PARITY_MOTION_SECONDS"] = String(s["motion_seconds"] as? Double ?? 20)
                r["motion"] = true
            }
            app.launch()
            ok = app.wait(for: .runningForeground, timeout: 30)
            if !ok { why = "not running in foreground after 30 s" }
        case "route":
            // Return to catalog home if currently on another probe, then tap stable AX route ID.
            let homeBtn = app.buttons["parity.nav.home"].firstMatch
            if homeBtn.exists && homeBtn.isHittable { homeBtn.tap() }
            if let routeId = s["route_id"] as? String {
                let target = app.descendants(matching: .any).matching(identifier: routeId).firstMatch
                var scrolls = 0
                // The Wave 2 catalog can exceed a compact screen: swipe the home grid until the route is hittable.
                while target.waitForExistence(timeout: 5) && !target.isHittable && scrolls < 6 {
                    app.swipeUp(velocity: .fast)
                    scrolls += 1
                }
                if scrolls > 0 { r["route_scrolls"] = scrolls }
                if target.exists && target.isHittable {
                    target.tap()
                } else {
                    ok = false
                    why = "route target missing or not hittable: \(routeId)"
                }
            } else {
                ok = false
                why = "route step missing route_id"
            }
        case "reset":
            let resetBtn = app.buttons["parity.nav.reset"].firstMatch
            if resetBtn.waitForExistence(timeout: 5) && resetBtn.isHittable {
                resetBtn.tap()
            } else {
                ok = false
                why = "parity.nav.reset not hittable"
            }
        case "tap" where s["point"] != nil:
            // A point in the app's interface coordinates (the Mac board's form): no element lookup, so the tap is pure
            // input routing, as a rotated app's keyboard keys need (#2269).
            if let p = s["point"] as? [Double], p.count == 2 {
                r["point"] = p
                app.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0)).withOffset(CGVector(dx: p[0], dy: p[1])).tap()
            } else {
                ok = false; why = "point is [x, y]"
            }
        case "tap":
            let scope = s["in"] as? String
            let target = scope == "springboard" ? XCUIApplication(bundleIdentifier: "com.apple.springboard") : app as XCUIApplication
            let element = scope == "safari-service"
                ? waitForSafariDismiss(timeout: 5)?.button
                : find(s, in: target)
            if let e = element {
                if !e.waitForExistence(timeout: 5) {
                    ok = false; why = "target does not exist"
                } else if !e.isHittable {
                    ok = false; why = "target exists, not hittable"; r["frame"] = rect(e.frame)
                } else {
                    r["frame"] = rect(e.frame); e.tap()
                }
            } else {
                ok = false
                why = scope == "safari-service" ? "Safari Close/Done button not hittable" : "no id or label"
            }
        case "type":
            let text = s["text"] as? String ?? ""
            if let into = s["into"] as? String, let e = find(["id": into, "label": into], in: app) {
                if e.waitForExistence(timeout: 5) { e.tap(); Thread.sleep(forTimeInterval: 0.4); e.typeText(text) }
                else { ok = false; why = "field does not exist" }
            } else {
                app.typeText(text)
            }
        case "rotate":
            let destination: UIDeviceOrientation
            switch s["to"] as? String ?? "portrait" {
            case "landscapeLeft": destination = .landscapeLeft
            case "landscapeRight": destination = .landscapeRight
            default: destination = .portrait
            }
            XCUIDevice.shared.orientation = destination
            rotation = destination
        case "swipe":
            // Wave 2: real swipe gestures. id (optional element, default app), direction, velocity, count.
            let root: XCUIElement = (s["id"] as? String).map { app.descendants(matching: .any).matching(identifier: $0).firstMatch } ?? app!
            if !root.waitForExistence(timeout: 5) {
                ok = false; why = "swipe target does not exist"
            } else {
                let velocity = gestureVelocity(s["velocity"] as? String)
                for _ in 0..<max(1, s["count"] as? Int ?? 1) {
                    switch s["direction"] as? String ?? "up" {
                    case "down": root.swipeDown(velocity: velocity)
                    case "left": root.swipeLeft(velocity: velocity)
                    case "right": root.swipeRight(velocity: velocity)
                    default: root.swipeUp(velocity: velocity)
                    }
                }
            }
        case "drag":
            // Wave 2: press, drag, optional hold, release. from/to are normalized offsets inside id (default app).
            let root: XCUIElement = (s["id"] as? String).map { app.descendants(matching: .any).matching(identifier: $0).firstMatch } ?? app!
            if !root.waitForExistence(timeout: 5) {
                ok = false; why = "drag target does not exist"
            } else {
                let from = s["from"] as? [Double] ?? [0.5, 0.5]
                let to = s["to"] as? [Double] ?? [0.5, 0.2]
                let start = root.coordinate(withNormalizedOffset: CGVector(dx: from[0], dy: from[1]))
                let end = root.coordinate(withNormalizedOffset: CGVector(dx: to[0], dy: to[1]))
                start.press(
                    forDuration: s["press"] as? Double ?? 0.05,
                    thenDragTo: end,
                    withVelocity: gestureVelocity(s["velocity"] as? String),
                    thenHoldForDuration: s["hold"] as? Double ?? 0
                )
            }
        case "tap_at":
            // Wave 2: raw coordinate tap that bypasses hittability, so a covered control can be hit on purpose.
            let root: XCUIElement = (s["id"] as? String).map { app.descendants(matching: .any).matching(identifier: $0).firstMatch } ?? app!
            if !root.waitForExistence(timeout: 5) {
                ok = false; why = "tap_at target does not exist"
            } else {
                let at = s["at"] as? [Double] ?? [0.5, 0.5]
                root.coordinate(withNormalizedOffset: CGVector(dx: at[0], dy: at[1])).tap()
            }
        case "tap_any":
            // Wave 2: tap the first hittable button (or cell) matching any label (permission prompts differ per iOS version).
            let labels = s["labels"] as? [String] ?? []
            let host = s["in"] as? String == "springboard" ? XCUIApplication(bundleIdentifier: "com.apple.springboard") : app!
            let deadline = ProcessInfo.processInfo.systemUptime + (s["prompt_timeout"] as? Double ?? 6)
            var tapped: String?
            var chain: [String] = []
            // A trailing "*" matches a label prefix ("Share All*"). Prompts can chain (iOS 26: Continue, then Share All N
            // Contacts): after a tap, keep tapping matches until none appears for 2 s.
            func hittableMatch() -> (String, XCUIElement)? {
                for label in labels {
                    // Buttons first, then cells: a share sheet's action rows are cells in some sheets and buttons in others, and
                    // XCUITest share-sheet tests match them either way (app.buttons["Copy"] or app.cells["Copy"]).
                    for query in [host.buttons, host.cells] {
                        let match = label.hasSuffix("*")
                            ? query.matching(NSPredicate(format: "label BEGINSWITH %@", String(label.dropLast()))).firstMatch
                            : query[label].firstMatch
                        if match.exists && match.isHittable { return (label, match) }
                    }
                }
                return nil
            }
            var until = deadline
            repeat {
                if let (label, button) = hittableMatch() {
                    button.tap(); tapped = label; chain.append(label)
                    until = ProcessInfo.processInfo.systemUptime + 2
                } else {
                    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.25))
                }
            } while ProcessInfo.processInfo.systemUptime < until
            if let tapped = tapped { r["tapped_label"] = tapped; r["tapped_chain"] = chain }
            else if s["optional"] as? Bool == true { r["tapped_label"] = "none" }
            else { ok = false; why = "no button or cell matched labels \(labels)" }
        case "home":
            // Wave 3: send the app to the background with the Home button and wait until it is no longer foreground.
            XCUIDevice.shared.press(.home)
            let backgroundDeadline = ProcessInfo.processInfo.systemUptime + 8
            while app.state == .runningForeground && ProcessInfo.processInfo.systemUptime < backgroundDeadline {
                RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.2))
            }
            r["app_state"] = app.state.rawValue
            if app.state == .runningForeground { ok = false; why = "app still foreground 8 s after Home" }
            Thread.sleep(forTimeInterval: s["seconds"] as? Double ?? 0.6)
        case "activate":
            app.activate()
            ok = app.wait(for: .runningForeground, timeout: 15)
            r["app_state"] = app.state.rawValue
            if !ok { why = "not foreground 15 s after activate" }
        case "activate_icon":
            // Wave 3 diagnostic: bring a backgrounded app forward by tapping its SpringBoard icon instead of app.activate().
            let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
            let icon = springboard.icons[s["icon"] as? String ?? "ParityLab"]
            if icon.waitForExistence(timeout: 5) {
                icon.tap()
                ok = app.wait(for: .runningForeground, timeout: 15)
                if !ok { why = "icon tapped but app not foreground after 15 s" }
            } else {
                ok = false
                why = "no SpringBoard icon named ParityLab"
            }
            r["app_state"] = app.state.rawValue
        case "terminate":
            if app.state != .notRunning { app.terminate() }
            r["app_state"] = app.state.rawValue
        case "relaunch":
            // Wave 3: terminate and launch again without clearing app data (restore, background download).
            if app.state != .notRunning { app.terminate() }
            app.launchEnvironment = (s["env"] as? [String: String]) ?? [:]
            app.launchEnvironment["TZ"] = tz
            app.launchArguments = (s["args"] as? [String]) ?? []
            app.launch()
            ok = app.wait(for: .runningForeground, timeout: 30)
            if !ok { why = "not running in foreground after relaunch" }
        case "open_url":
            // Wave 3: deliver a URL through the system (cold, backgrounded or foreground app).
            if let raw = s["url"] as? String, let url = URL(string: raw) {
                XCUIDevice.shared.system.open(url)
                Thread.sleep(forTimeInterval: s["seconds"] as? Double ?? 0.8)
                r["app_state"] = app.state.rawValue
            } else {
                ok = false
                why = "open_url step missing a valid url"
            }
        case "tap_status_bar":
            let bar = app.statusBars.firstMatch
            if bar.exists { bar.tap() } else { app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.0)).tap(); r["status_bar_fallback"] = true }
        case "tap_text":
            // Wave 3: tap the first hittable element whose label contains `label`, in the app or in SpringBoard.
            let host = s["in"] as? String == "springboard" ? XCUIApplication(bundleIdentifier: "com.apple.springboard") : app!
            let needle = s["label"] as? String ?? ""
            // `exact: true` matches the whole label (a receipt label that merely mentions the word is never tapped).
            let format = s["exact"] as? Bool == true ? "label == %@" : "label CONTAINS %@"
            let match = host.descendants(matching: .any).matching(NSPredicate(format: format, needle)).firstMatch
            if match.waitForExistence(timeout: s["prompt_timeout"] as? Double ?? 6) && match.isHittable {
                match.tap()
                r["tapped_label"] = needle
            } else if s["optional"] as? Bool == true {
                r["tapped_label"] = "none"
            } else {
                ok = false
                why = "no hittable element with label containing \(needle)"
            }
        case "long_press":
            // Wave 3 P1: press and hold an element (context menus, edit menus, drag lifts).
            let root: XCUIElement = (s["id"] as? String).map { app.descendants(matching: .any).matching(identifier: $0).firstMatch } ?? app!
            if !root.waitForExistence(timeout: 5) {
                ok = false; why = "long_press target does not exist"
            } else {
                let at = s["at"] as? [Double] ?? [0.5, 0.5]
                root.coordinate(withNormalizedOffset: CGVector(dx: at[0], dy: at[1])).press(forDuration: s["duration"] as? Double ?? 1.0)
            }
        case "pinch":
            // Wave 3 P1: two-finger pinch on an element (scale > 1 opens, < 1 closes).
            let root: XCUIElement = (s["id"] as? String).map { app.descendants(matching: .any).matching(identifier: $0).firstMatch } ?? app!
            if !root.waitForExistence(timeout: 5) {
                ok = false; why = "pinch target does not exist"
            } else {
                root.pinch(withScale: CGFloat(s["scale"] as? Double ?? 2.0), velocity: CGFloat(s["rate"] as? Double ?? 1.0))
            }
        case "rotate_gesture":
            // Wave 3 P1: two-finger rotation gesture on an element (radians).
            let root: XCUIElement = (s["id"] as? String).map { app.descendants(matching: .any).matching(identifier: $0).firstMatch } ?? app!
            if !root.waitForExistence(timeout: 5) {
                ok = false; why = "rotate_gesture target does not exist"
            } else {
                root.rotate(CGFloat(s["radians"] as? Double ?? 1.0), withVelocity: CGFloat(s["rate"] as? Double ?? 1.0))
            }
        case "nav_back":
            let back = app.navigationBars.buttons.element(boundBy: 0)
            if back.waitForExistence(timeout: 5) && back.isHittable { back.tap() }
            else { ok = false; why = "navigation back button not hittable" }
        default:
            Thread.sleep(forTimeInterval: s["seconds"] as? Double ?? 0.5)
        }

        let timeout = s["expect_timeout"] as? Double ?? 0
        let deadline = ProcessInfo.processInfo.systemUptime + timeout
        let expectSafari = s["expect_in"] as? String == "safari-service"
        let hosted = expectSafari ? waitForSafariDismiss(timeout: timeout) : nil
        let surface = hosted?.owner ?? app!
        let expected = (s["expect"] as? [String]) ?? []
        var exp: [String: Bool] = [:]
        if expectSafari { exp["safari.dismiss_control"] = hosted != nil }
        if timeout > 0 {
            for x in expected {
                let node = expectation(x, in: surface)
                let remaining = deadline - ProcessInfo.processInfo.systemUptime
                exp[x] = remaining > 0 ? node.waitForExistence(timeout: remaining) : node.exists
            }
        }

        let (settled, settleMs, stablePNG) = settle(
            in: surface, max: s["settle_max"] as? Double ?? 4.0, rotation: rotation
        )
        r["settled"] = settled
        r["settle_ms"] = settleMs
        if s["read_scrollbars"] as? Bool == true {
            var bars: [[String: Any]] = []
            for bar in app.scrollBars.allElementsBoundByIndex.prefix(3) {
                bars.append(["value": "\(bar.value ?? "")", "label": bar.label, "frame": rect(bar.frame)])
            }
            r["scroll_bars"] = bars
        }
        if !settled && rotation != nil {
            ok = false
            why += (why.isEmpty ? "" : "; ") + "rotated window and screen did not settle"
        }
        for x in expected {
            let found = (exp[x] ?? true) && expectation(x, in: surface).exists
            exp[x] = found
            if !found { ok = false; why += (why.isEmpty ? "" : "; ") + "expect missing: " + x }
        }
        if let values = s["expect_values"] as? [String: String] {
            var seen: [String: String] = [:]
            defer { r["values"] = seen }
            for (id, value) in values {
                let key = "value:" + id
                let field = find(["id": id], in: surface)
                let actual = field?.exists == true ? field?.value as? String : nil
                seen[id] = actual ?? "(missing)"
                let matches = actual == value
                exp[key] = matches
                if !matches { ok = false; why += (why.isEmpty ? "" : "; ") + "value receipt missing: " + id }
            }
        }
        if let spec = s["expect_receipt"] as? [String: Any] {
            let result = checkReceipt(spec, in: surface)
            exp["receipt:" + (spec["id"] as? String ?? "?")] = result.ok
            if let parsed = result.parsed { r["receipt"] = parsed }
            if !result.ok {
                ok = false
                why += (why.isEmpty ? "" : "; ") + "receipt mismatch: " + result.bad.joined(separator: ",")
                r["receipt_mismatch"] = result.bad
            }
        }
        if let order = s["expect_order"] as? [String] {
            let inOrder = identifiersInReadingOrder(order, in: surface)
            exp["ax_order"] = inOrder
            if !inOrder { ok = false; why += (why.isEmpty ? "" : "; ") + "ax order differs: " + order.joined(separator: ">") }
        }
        if expectSafari && hosted == nil {
            ok = false
            why += (why.isEmpty ? "" : "; ") + "Safari Close/Done button not hittable"
        }
        if !exp.isEmpty { r["expect"] = exp }

        r["ok"] = ok
        if !why.isEmpty { r["why"] = why }
        if !ok { failedSteps.append("\(name): \(why) \(json(r["values"] as? [String: Any] ?? [:]))") }
        if s["capture_motion"] as? Bool == true, let path = out?.appendingPathComponent(name + ".motion.json").path {
            let motionDeadline = ProcessInfo.processInfo.systemUptime + 1.2
            while !FileManager.default.fileExists(atPath: path),
                  ProcessInfo.processInfo.systemUptime < motionDeadline {
                Thread.sleep(forTimeInterval: 0.025)
            }
        }
        r["orientation"] = XCUIDevice.shared.orientation.rawValue
        if s["capture"] as? Bool ?? true {
            capture(name, in: surface, stablePNG: stablePNG, into: &r)
        }
        r["step_ms"] = Int((ProcessInfo.processInfo.systemUptime - t0) * 1000)
        let line = json(r)
        print("PARITY-STEP " + line)
        append("steps.jsonl", line + "\n")
    }

    func capture(_ name: String, in surface: XCUIApplication, stablePNG: Data?, into r: inout [String: Any]) {
        let before = observeDisplayHost ? present() : nil
        let orientation = displayOrientation()
        if !observeDisplayHost {
            write(name + ".png", stablePNG ?? XCUIScreen.main.screenshot().pngRepresentation)
            r["png"] = name + ".png"
        }
        guard let snap = try? surface.snapshot() else { r["tree"] = "snapshot failed"; return }
        if observeDisplayHost {
            if let before = before, let shot = nativeShot(orientation: orientation),
               present() == before, displayOrientation() == orientation,
               shot.captureNS >= before.time {
                let size = orientation == 3 || orientation == 4
                    ? [before.height, before.width] : [before.width, before.height]
                if shot.viewport == size {
                    write(name + ".png", shot.png)
                    r["png"] = name + ".png"
                    r["display"] = [
                        "present_gen": before.generation,
                        "frame_age_ms": Double(shot.captureNS - before.time) / 1_000_000,
                        "viewport": shot.viewport,
                        "scale": shot.scale
                    ] as [String: Any]
                }
            }
            if r["display"] == nil { r["display_error"] = "missing native reply or present changed during AX and capture" }
        }
        var nodes: [[String: Any]] = []
        flatten(snap, parent: -1, depth: 0, into: &nodes)
        let interactive: Set<UInt> = [
            XCUIElement.ElementType.button.rawValue, XCUIElement.ElementType.cell.rawValue,
            XCUIElement.ElementType.textField.rawValue, XCUIElement.ElementType.secureTextField.rawValue,
            XCUIElement.ElementType.switch.rawValue, XCUIElement.ElementType.toggle.rawValue,
            XCUIElement.ElementType.link.rawValue, XCUIElement.ElementType.tab.rawValue,
            XCUIElement.ElementType.searchField.rawValue, XCUIElement.ElementType.checkBox.rawValue
        ]
        var seen: [String: Int] = [:]
        var checked = 0
        for i in nodes.indices {
            let t = nodes[i]["type_raw"] as? UInt ?? 0
            guard interactive.contains(t), checked < 80 else { continue }
            let id = nodes[i]["id"] as? String ?? ""
            let label = nodes[i]["label"] as? String ?? ""
            let key = "\(t)|\(id)|\(label)"
            let k = seen[key, default: 0]; seen[key] = k + 1
            guard let type = XCUIElement.ElementType(rawValue: t) else { continue }
            let q = surface.descendants(matching: type).matching(NSPredicate(format: "identifier == %@ AND label == %@", id, label))
            nodes[i]["hittable"] = q.element(boundBy: k).isHittable
            checked += 1
        }
        let tree: [String: Any] = ["app": appName, "step": name, "bundle": bundle, "nodes": nodes]
        if let d = try? JSONSerialization.data(withJSONObject: tree, options: [.sortedKeys]) {
            write(name + ".tree.json", d)
            r["tree"] = name + ".tree.json"
        }
    }

    private struct Present: Equatable {
        let sequence: UInt64
        let generation: UInt64
        let time: UInt64
        let width: Int
        let height: Int
    }

    private func present() -> Present? {
        guard let data = FileManager.default.contents(atPath: "/frames/display.present"), data.count >= 64 else { return nil }
        func word(_ offset: Int) -> UInt64 {
            data[offset..<(offset + 8)].reversed().reduce(0) { ($0 << 8) | UInt64($1) }
        }
        guard word(0) == 0x0000000152504c46 else { return nil }
        let seq = word(8), generation = word(16), time = word(24)
        guard seq.isMultiple(of: 2), generation > 0, time > 0 else { return nil }
        let geometry = word(48)
        let scale = Int(word(56) & 0xffffffff)
        let width = Int(geometry & 0xffffffff), height = Int(geometry >> 32)
        guard scale > 0, width > 0, height > 0, width.isMultiple(of: scale), height.isMultiple(of: scale) else { return nil }
        return Present(sequence: seq, generation: generation, time: time, width: width / scale, height: height / scale)
    }

    private func displayOrientation() -> Int {
        guard observeDisplayHost,
              let value = try? String(contentsOfFile: "/frames/scene-orientation", encoding: .utf8),
              let first = value.split(whereSeparator: \.isWhitespace).first,
              let orientation = Int(first), (1...4).contains(orientation) else { return 1 }
        return orientation
    }

    private func nativeShot(orientation: Int) -> (png: Data, scale: Int, viewport: [Int], captureNS: UInt64)? {
        let frames = URL(fileURLWithPath: "/frames", isDirectory: true)
        let request = frames.appendingPathComponent("frostline-native-shot.req")
        let id = Int.random(in: 1..<2_000_000_000)
        let reply = frames.appendingPathComponent("frostline-native-shot-\(id).json")
        let pixels = frames.appendingPathComponent("frostline-native-shot-\(id).bgra")
        defer {
            try? FileManager.default.removeItem(at: reply)
            try? FileManager.default.removeItem(at: pixels)
        }
        do {
            try Data("\(id) 0\n".utf8).write(to: request, options: .atomic)
        } catch {
            return nil
        }
        let deadline = ProcessInfo.processInfo.systemUptime + 2
        while !FileManager.default.fileExists(atPath: reply.path) {
            if ProcessInfo.processInfo.systemUptime >= deadline { return nil }
            Thread.sleep(forTimeInterval: 0.02)
        }
        let captureNS = clock_gettime_nsec_np(CLOCK_MONOTONIC)
        guard let response = try? Data(contentsOf: reply),
              let doc = (try? JSONSerialization.jsonObject(with: response)) as? [String: Any],
              doc["ok"] as? Bool == true, doc["seq"] as? Int == id,
              let scale = doc["scale"] as? Int, (1...3).contains(scale),
              let width = doc["w"] as? Int, let height = doc["h"] as? Int,
              (1...4096).contains(width), (1...4096).contains(height),
              width.isMultiple(of: scale), height.isMultiple(of: scale),
              let data = try? Data(contentsOf: pixels), data.count == width * height * 4,
              let provider = CGDataProvider(data: data as CFData),
              let image = CGImage(
                width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: width * 4,
                space: CGColorSpace(name: CGColorSpace.sRGB)!,
                bitmapInfo: [.byteOrder32Little, CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipFirst.rawValue)],
                provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent
              ) else { return nil }
        let rotation: UIImage.Orientation
        switch orientation {
        case 3: rotation = .left
        case 4: rotation = .right
        case 2: rotation = .down
        default: rotation = .up
        }
        let size = orientation == 3 || orientation == 4
            ? CGSize(width: height, height: width) : CGSize(width: width, height: height)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        format.preferredRange = .standard
        let renderer = UIGraphicsImageRenderer(size: size, format: format)
        let png = renderer.pngData { _ in
            UIImage(cgImage: image, scale: 1, orientation: rotation).draw(in: CGRect(origin: .zero, size: size))
        }
        return (png, scale, [Int(size.width) / scale, Int(size.height) / scale], captureNS)
    }

    func flatten(_ s: XCUIElementSnapshot, parent: Int, depth: Int, into nodes: inout [[String: Any]]) {
        let me = nodes.count
        var n: [String: Any] = [
            "i": me, "p": parent, "d": depth, "type_raw": s.elementType.rawValue,
            "id": s.identifier, "label": s.label, "frame": rect(s.frame),
            "enabled": s.isEnabled, "selected": s.isSelected, "focused": s.hasFocus
        ]
        if let v = s.value {
            let str = "\(v)"
            if !str.isEmpty && s.elementType != .secureTextField { n["value"] = String(str.prefix(200)) }
        }
        nodes.append(n)
        if depth < 60 { for c in s.children { flatten(c, parent: me, depth: depth + 1, into: &nodes) } }
    }

    func settle(in surface: XCUIApplication, max: Double, rotation: UIDeviceOrientation?) -> (Bool, Int, Data?) {
        let start = ProcessInfo.processInfo.systemUptime
        var stableSince = start
        var previousSignature = ""
        var previousPNG: Data?
        while ProcessInfo.processInfo.systemUptime - start < max {
            let sig = signature(in: surface)
            var png: Data?
            var rotationReady = true
            if let rotation = rotation {
                let size = surface.windows.firstMatch.frame.size
                rotationReady = size.width > 0 && size.height > 0
                    && (size.width > size.height) == rotation.isLandscape
                    && XCUIDevice.shared.orientation == rotation
                if rotationReady { png = XCUIScreen.main.screenshot().pngRepresentation }
            }
            let now = ProcessInfo.processInfo.systemUptime
            if !rotationReady || sig.isEmpty || sig != previousSignature || png != previousPNG {
                stableSince = now
            } else if now - stableSince >= (rotation == nil ? 0.4 : 0.6) {
                return (true, Int((now - start) * 1000), png)
            }
            previousSignature = sig
            previousPNG = png
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.2))
        }
        return (false, Int((ProcessInfo.processInfo.systemUptime - start) * 1000), nil)
    }

    func signature(in surface: XCUIApplication) -> String {
        guard let s = try? surface.snapshot() else { return "" }
        var parts: [String] = []
        func walk(_ e: XCUIElementSnapshot, _ d: Int) {
            let f = e.frame
            parts.append("\(e.elementType.rawValue)|\(e.identifier)|\(e.label)|\(Int(f.minX.rounded()))|\(Int(f.minY.rounded()))|\(Int(f.width.rounded()))|\(Int(f.height.rounded()))|\(e.isEnabled)")
            if d < 60 { for c in e.children { walk(c, d + 1) } }
        }
        walk(s, 0)
        return parts.joined(separator: ";")
    }

    func gestureVelocity(_ name: String?) -> XCUIGestureVelocity {
        switch name {
        case "slow": return .slow
        case "fast": return .fast
        default: return .default
        }
    }

    /// Reads the JSON label of the probe's receipt element and checks `equals`, `gt`, `lt` and `has` expectations.
    /// The check polls up to `timeout` seconds because several receipts are published after an animation settles.
    func checkReceipt(_ spec: [String: Any], in surface: XCUIApplication) -> (ok: Bool, parsed: [String: Any]?, bad: [String]) {
        guard let id = spec["id"] as? String else { return (false, nil, ["receipt spec missing id"]) }
        let element = surface.descendants(matching: .any).matching(identifier: id).firstMatch
        let deadline = ProcessInfo.processInfo.systemUptime + (spec["timeout"] as? Double ?? 0)
        var parsed: [String: Any]?
        var bad: [String] = []
        repeat {
            bad = []
            parsed = nil
            if element.exists,
               let data = element.label.data(using: .utf8),
               let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                parsed = json
                for (key, want) in (spec["equals"] as? [String: Any] ?? [:]) where !jsonEqual(json[key], want) {
                    bad.append("\(key)=\(json[key].map { "\($0)" } ?? "nil")!=\(want)")
                }
                for (key, floor) in (spec["gt"] as? [String: Any] ?? [:]) {
                    if let have = (json[key] as? NSNumber)?.doubleValue, let limit = (floor as? NSNumber)?.doubleValue, have > limit { continue }
                    bad.append("\(key)!>\(floor)")
                }
                for (key, ceiling) in (spec["lt"] as? [String: Any] ?? [:]) {
                    if let have = (json[key] as? NSNumber)?.doubleValue, let limit = (ceiling as? NSNumber)?.doubleValue, have < limit { continue }
                    bad.append("\(key)!<\(ceiling)")
                }
                for key in (spec["has"] as? [String] ?? []) where json[key] == nil { bad.append("\(key) missing") }
            } else {
                bad.append(element.exists ? "receipt label is not JSON" : "receipt element missing")
            }
            if bad.isEmpty { break }
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.25))
        } while ProcessInfo.processInfo.systemUptime < deadline
        return (bad.isEmpty, parsed, bad)
    }

    func jsonEqual(_ have: Any?, _ want: Any) -> Bool {
        guard let have = have else { return false }
        return NSDictionary(dictionary: ["v": have]).isEqual(to: ["v": want])
    }

    /// True when `ids` appear in the AX snapshot in exactly the listed (reading) order.
    func identifiersInReadingOrder(_ ids: [String], in surface: XCUIApplication) -> Bool {
        guard let snap = try? surface.snapshot() else { return false }
        var nodes: [[String: Any]] = []
        flatten(snap, parent: -1, depth: 0, into: &nodes)
        var last = -1
        for id in ids {
            guard let index = nodes.firstIndex(where: { ($0["id"] as? String) == id }), index > last else { return false }
            last = index
        }
        return true
    }

    func find(_ s: [String: Any], in target: XCUIApplication) -> XCUIElement? {
        if let id = s["id"] as? String, !id.isEmpty {
            let byId = target.descendants(matching: .any).matching(identifier: id).firstMatch
            if byId.exists || s["label"] == nil { return byId }
        }
        if let label = s["label"] as? String, !label.isEmpty {
            return target.descendants(matching: .any).matching(NSPredicate(format: "label == %@", label)).firstMatch
        }
        return nil
    }

    private func expectation(_ text: String, in surface: XCUIApplication) -> XCUIElement {
        surface.descendants(matching: .any)
            .matching(NSPredicate(format: "identifier == %@ OR label == %@", text, text)).firstMatch
    }

    private func waitForSafariDismiss(timeout: Double) -> (owner: XCUIApplication, button: XCUIElement)? {
        let service = XCUIApplication(bundleIdentifier: safariServiceBundle)
        let dismissLabel = NSPredicate(format: "label IN %@", ["Close", "Done"])
        let deadline = ProcessInfo.processInfo.systemUptime + timeout
        repeat {
            // Depending on the host, XCTest can expose the remote view through either AX root.
            for owner in [app!, service] where owner.state != .notRunning {
                let buttons = owner.buttons.matching(dismissLabel)
                for button in buttons.allElementsBoundByIndex where button.isHittable {
                    return (owner, button)
                }
            }
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.2))
        } while ProcessInfo.processInfo.systemUptime < deadline
        return nil
    }

    func rect(_ f: CGRect) -> [Double] {
        [Double(f.origin.x), Double(f.origin.y), Double(f.size.width), Double(f.size.height)]
    }

    func json(_ obj: [String: Any]) -> String {
        guard let d = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]),
              let s = String(data: d, encoding: .utf8) else { return "{}" }
        return s
    }

    func write(_ name: String, _ data: Data) {
        guard let u = out?.appendingPathComponent(name) else { return }
        try? data.write(to: u)
    }

    func append(_ name: String, _ text: String) {
        guard let u = out?.appendingPathComponent(name), let d = text.data(using: .utf8) else { return }
        if let h = try? FileHandle(forWritingTo: u) { h.seekToEndOfFile(); h.write(d); try? h.close() }
        else { try? d.write(to: u) }
    }
}
