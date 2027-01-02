// TapGuard: a button that starts something, tapped twice without a pause. The app itself counts what was pressed.
//
// tapguard://KIT/ROW/TRY opens a row fresh (KIT: uikit or swiftui). Every event is one line on stderr:
//   tapguard {"try":17,"kit":"uikit","row":"page-150","ev":"press","what":"Open","pending":false,"page":"old","ms":123456.7}
// pending: an earlier press of this try has started something that is not on the screen yet. A press with pending true is a press too many.
import Darwin
import SwiftUI
import UIKit

func now() -> Double { Double(clock_gettime_nsec_np(CLOCK_UPTIME_RAW)) / 1e6 }

@MainActor final class Row {
    static var current = Row(kit: "uikit", name: "count", id: 0)
    let kit: String, name: String, id: Int
    /// Something a press has started and that is not on the screen yet.
    var pending = false
    /// The new page has begun to come in.
    var opened = false
    var presses = 0
    var fingers = 0
    /// Shows at once that a finger or a press has arrived, so that a command can return on it and the next one follows without a pause.
    weak var stage: Stage?
    init(kit: String, name: String, id: Int) { (self.kit, self.name, self.id) = (kit, name, id) }

    func log(_ event: String, _ what: String = "", extra: String = "") {
        let line = "tapguard {\"try\":\(id),\"kit\":\"\(kit)\",\"row\":\"\(name)\",\"ev\":\"\(event)\",\"what\":\"\(what)\",\"pending\":\(pending),"
            + "\"page\":\"\(opened ? "new" : "old")\"\(extra),\"ms\":\(String(format: "%.1f", now()))}\n"
        line.withCString { _ = write(2, $0, strlen($0)) }
    }
    var live: Bool { Row.current === self }
    /// The number at the end of the row's name: page-150 is 150.
    var delay: Double { Double(name.split(separator: "-").last ?? "") ?? 0 }
}

/// What a row can do to its screen. UIKit and SwiftUI each have one.
@MainActor protocol Stage: AnyObject {
    var row: Row { get }
    func say(_ what: String)
    func open(_ how: String)      // page, sheet, alert, cover
    func change(_ what: String)   // moves, gone, label, shift
    func animate(_ seconds: Double, then: @escaping @MainActor () -> Void)
}

/// The ways a page can come late. Everything here runs in the press itself.
@MainActor func pressed(_ stage: Stage, _ label: String) {
    let row = stage.row
    row.log("press", label)
    row.presses += 1
    stage.say("Pressed \(row.presses)")
    guard row.live, row.presses == 1 || row.name == "count" else { return }
    let go: @MainActor () -> Void = { [weak stage] in
        guard let stage, row.live else { return }
        row.opened = true
        stage.open(row.name.hasPrefix("sheet") ? "sheet" : row.name.hasPrefix("alert") ? "alert" : "page")
        row.log("open")
    }
    let ms = row.delay
    func later(_ ms: Double, _ body: @escaping @MainActor () -> Void) {
        if ms == 0 { body() } else { DispatchQueue.main.asyncAfter(deadline: .now() + ms / 1000) { MainActor.assumeIsolated(body) } }
    }
    let kind = row.name.split(separator: "-").dropLast().joined(separator: "-")
    if ["page", "sheet", "alert", "task", "timer", "net", "queue", "anim", "thread", "flag", "gcdflag", "taskid"].contains(kind) { row.pending = true }
    switch kind {
    case "page", "sheet", "alert": later(ms, go)
    case "task": Task { @MainActor in try? await Task.sleep(nanoseconds: UInt64(ms * 1e6)); go() }
    case "timer": Timer.scheduledTimer(withTimeInterval: ms / 1000, repeats: false) { _ in MainActor.assumeIsolated(go) }
    case "net":
        URLSession.shared.dataTask(with: URL(string: "http://127.0.0.1:\(Late.port)/\(Int(ms))")!) { _, _, _ in
            DispatchQueue.main.async { MainActor.assumeIsolated(go) }
        }.resume()
    case "queue": DispatchQueue.global().async { usleep(UInt32(ms * 1000)); DispatchQueue.main.async { MainActor.assumeIsolated(go) } }
    case "anim": stage.animate(ms / 1000, then: go)
    case "thread": Late.wake(after: ms, go)
    case "flag", "gcdflag": Late.flag(after: ms, go)
    case "taskid": Late.view = (ms, go); stage.change("task")   // the view's own .task(id:) does the rest: SwiftUI starts it, not the press
    case "buy-moves", "buy-gone", "buy-label", "list-shifts":
        row.pending = true
        later(ms) { [weak stage] in
            guard let stage, row.live else { return }
            stage.change(String(kind.split(separator: "-").last!))
            row.pending = false
            row.log("changed")
        }
    default: break
    }
}

/// The app's own threads, for the rows `thread` and `flag`. They are there before the finger and end with the row: an app that has threads of
/// its own can be told from one that has none, so no other row may have them.
enum Late {
    /// Answers GET /MS after MS milliseconds: slow.py on the machine, passed on with `up --forward 18150`.
    static let port = 18150
    nonisolated(unsafe) static var lock = pthread_mutex_t(), cond = pthread_cond_t(), ready = false
    nonisolated(unsafe) static var job: (Double, @MainActor () -> Void)?
    nonisolated(unsafe) static var polled: (Double, @MainActor () -> Void)?
    nonisolated(unsafe) static var view: (Double, @MainActor () -> Void)?
    nonisolated(unsafe) static var stop = false
    nonisolated(unsafe) static var running: pthread_t?
    nonisolated(unsafe) static var looping = 0

    static func locked(_ body: () -> Void) { pthread_mutex_lock(&lock); body(); pthread_mutex_unlock(&lock) }
    static func wake(after ms: Double, _ body: @escaping @MainActor () -> Void) { locked { job = (ms, body); pthread_cond_signal(&cond) } }
    /// A variable that a running thread looks at every 5 ms: nothing is called.
    static func flag(after ms: Double, _ body: @escaping @MainActor () -> Void) { locked { polled = (ms, body) } }
    static func finish(_ work: (Double, @MainActor () -> Void)) {
        usleep(UInt32(work.0 * 1000))
        DispatchQueue.main.async { MainActor.assumeIsolated(work.1) }
    }
    /// Ends the thread of the row before, starts the one this row needs.
    @MainActor static func row(_ kind: String) {
        if !ready { ready = true; pthread_mutex_init(&lock, nil); pthread_cond_init(&cond, nil) }
        if let t = running { locked { stop = true; pthread_cond_signal(&cond) }; pthread_join(t, nil); running = nil }
        locked { looping += 1 }
        stop = false; job = nil; polled = nil
        var t: pthread_t?
        if kind == "thread" {
            pthread_create(&t, nil, { _ in
                while true {
                    pthread_mutex_lock(&Late.lock)
                    while Late.job == nil && !Late.stop { pthread_cond_wait(&Late.cond, &Late.lock) }
                    let work = Late.job, end = Late.stop; Late.job = nil; pthread_mutex_unlock(&Late.lock)
                    if end { return nil }
                    if let work { Late.finish(work) }
                }
            }, nil)
        } else if kind == "flag" {
            pthread_create(&t, nil, { _ in
                while true {
                    usleep(5000)
                    pthread_mutex_lock(&Late.lock); let work = Late.polled, end = Late.stop; Late.polled = nil; pthread_mutex_unlock(&Late.lock)
                    if end { return nil }
                    if let work { Late.finish(work) }
                }
            }, nil)
        }
        if kind == "gcdflag" {   // the same loop as work on a queue: no thread of the app's own
            let mine = looping
            DispatchQueue.global().async {
                while true {
                    usleep(5000)
                    pthread_mutex_lock(&Late.lock); let work = Late.polled, end = Late.looping != mine; Late.polled = nil; pthread_mutex_unlock(&Late.lock)
                    if end { return }
                    if let work { Late.finish(work) }
                }
            }
        }
        running = t
    }
}

/// Every finger that comes down, with the number iOS gives it in a row of taps.
final class Window: UIWindow {
    override func sendEvent(_ event: UIEvent) {
        for t in event.allTouches ?? [] where t.phase == .began {
            let p = t.location(in: nil)
            Row.current.fingers += 1
            if ["double", "text"].contains(Row.current.name) { Row.current.stage?.say("Finger \(Row.current.fingers)") }
            Row.current.log("down", "", extra: ",\"x\":\(Int(p.x)),\"y\":\(Int(p.y)),\"taps\":\(t.tapCount)")
        }
        super.sendEvent(event)
        // Is a word selected half a second after the second finger? Asked only then: a timer that runs from the start would itself say "cannot tell".
        if Row.current.name == "text", Row.current.fingers == 2, event.allTouches?.contains(where: { $0.phase == .began }) == true {
            let row = Row.current
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in MainActor.assumeIsolated {
                if row.live, let f = self?.first() as? UITextInput, let r = f.selectedTextRange, !r.isEmpty { row.log("selected") }
            } }
        }
    }
}

@main final class App: UIResponder, UIApplicationDelegate {
    func application(_ a: UIApplication, didFinishLaunchingWithOptions o: [UIApplication.LaunchOptionsKey: Any]?) -> Bool { true }
    func application(_ a: UIApplication, configurationForConnecting s: UISceneSession, options: UIScene.ConnectionOptions) -> UISceneConfiguration {
        let c = UISceneConfiguration(name: nil, sessionRole: s.role); c.delegateClass = Scene.self; return c
    }
}

final class Scene: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?
    func scene(_ scene: UIScene, willConnectTo s: UISceneSession, options: UIScene.ConnectionOptions) {
        let w = Window(windowScene: scene as! UIWindowScene); window = w
        show("uikit", "count", 0); w.makeKeyAndVisible()
        if let u = options.urlContexts.first?.url { route(u) }
    }
    func scene(_ scene: UIScene, openURLContexts c: Set<UIOpenURLContext>) { if let u = c.first?.url { route(u) } }
    func route(_ u: URL) {
        let p = u.pathComponents.filter { $0 != "/" }
        if let kit = u.host, p.count == 2 { show(kit, p[0], Int(p[1]) ?? 0) }
    }
    func show(_ kit: String, _ name: String, _ id: Int) {
        guard let w = window else { return }
        w.endEditing(true)
        w.rootViewController?.dismiss(animated: false)
        let row = Row(kit: kit, name: name, id: id); Row.current = row
        Late.row(String(name.split(separator: "-").first ?? ""))
        w.rootViewController = kit == "swiftui" ? UIHostingController(rootView: Screen(model: Model(row))) : UINavigationController(rootViewController: Page(row))
        row.stage = kit == "swiftui" ? Model.last : (w.rootViewController as? UINavigationController)?.viewControllers.first as? Page
        row.log("ready")
        if name == "cost" { Cost.run { said in DispatchQueue.main.async { MainActor.assumeIsolated { row.log("cost", said); row.stage?.say("Cost \(id)") } } } }
        if name == "leak" { Leak.run { said in DispatchQueue.main.async { MainActor.assumeIsolated { row.log("leak", said); row.stage?.say("Leak \(id)") } } } }
        if name.hasPrefix("untouched") {   // a page that opens by itself: armed before the finger comes, 2.5 to 4.2 s after the row was opened
            let stage = kit == "swiftui" ? Model.last! as Stage : (w.rootViewController as! UINavigationController).viewControllers[0] as! Stage
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.5 + Double((id * 7919) % 1700) / 1000) { MainActor.assumeIsolated {
                if row.live { row.opened = true; stage.open("page"); row.log("open") }
            } }
        }
    }
}

extension UIView {
    func first() -> UIView? { isFirstResponder ? self : subviews.lazy.compactMap { $0.first() }.first }
}
