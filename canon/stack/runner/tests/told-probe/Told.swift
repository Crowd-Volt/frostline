// Told: prints every word that UIKit and SwiftUI tell an app about its own life, one JSON line each, with the time and what the app could ask at that moment.
// Launch arguments: -style swiftui|scene   -ask none|will|did|load|appear|active|late   -kind notif|loc|contacts|both   -cover 0|1   -end SECONDS
import Contacts
import CoreLocation
import SwiftUI
import UIKit
import UserNotifications

// what clang's own library has for an availability check, for a link without it
@_cdecl("__isPlatformVersionAtLeast") public func isPlatformVersionAtLeast(_: UInt32, _ major: UInt32, _ minor: UInt32, _ patch: UInt32) -> Int32 {
    ProcessInfo.processInfo.isOperatingSystemAtLeast(OperatingSystemVersion(majorVersion: Int(major), minorVersion: Int(minor), patchVersion: Int(patch))) ? 1 : 0
}

@main enum Start {
    static func main() {
        _ = Told.t0   // the zero of the clock before the first reading
        Told.say("main", "")
        Told.hook()
        if Told.style == "swiftui" { ToldApp.main() } else {
            UIApplicationMain(CommandLine.argc, CommandLine.unsafeArgv, nil, NSStringFromClass(AppDelegate.self))
        }
    }
}

@MainActor enum Told {
    nonisolated static let t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW)
    static let style = arg("style", "swiftui"), ask = arg("ask", "did"), kind = arg("kind", "notif"), cover = arg("cover", "1") == "1", end = Double(arg("end", "12")) ?? 12
    static var asked = false, frames = 0, timers = 0, phase = "-", coverView: UIView?
    static let manager = CLLocationManager(), listener = Listener()
    static var file: FileHandle?

    static func arg(_ n: String, _ d: String) -> String { UserDefaults.standard.string(forKey: n) ?? d }
    static var state: [String: Any] {
        guard let app = (UIApplication.self as AnyObject).perform(NSSelectorFromString("sharedApplication"))?.takeUnretainedValue() as? UIApplication else { return [:] }
        var d: [String: Any] = ["app": app.applicationState.rawValue]
        if let s = app.connectedScenes.first {
            d["scene"] = s.activationState.rawValue
            if let w = s as? UIWindowScene { d["key"] = w.keyWindow != nil; d["windows"] = w.windows.count }
        }
        return d
    }
    static func say(_ who: String, _ what: String, _ more: [String: Any] = [:]) {
        var d: [String: Any] = ["ms": Double((clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 10_000) / 100, "who": who, "what": what]
        if who != "main" { d["now"] = state }
        d["frames"] = frames; d["phase"] = phase
        for (k, v) in more { d[k] = v }
        guard let j = try? JSONSerialization.data(withJSONObject: d, options: [.sortedKeys]) else { return }
        let line = "TOLD " + String(decoding: j, as: UTF8.self) + "\n"
        FileHandle.standardError.write(Data(line.utf8))
        if file == nil, let dir = NSSearchPathForDirectoriesInDomains(.documentDirectory, .userDomainMask, true).first {
            FileManager.default.createFile(atPath: dir + "/told.txt", contents: nil); file = FileHandle(forWritingAtPath: dir + "/told.txt")
        }
        file?.write(Data(line.utf8))
    }
    static func hook() {
        let names: [Notification.Name] = [
            UIApplication.didFinishLaunchingNotification, UIApplication.didBecomeActiveNotification, UIApplication.willResignActiveNotification,
            UIApplication.didEnterBackgroundNotification, UIApplication.willEnterForegroundNotification, UIApplication.willTerminateNotification,
            UIApplication.protectedDataDidBecomeAvailableNotification, UIApplication.significantTimeChangeNotification,
            UIScene.willConnectNotification, UIScene.didActivateNotification, UIScene.willDeactivateNotification,
            UIScene.didEnterBackgroundNotification, UIScene.willEnterForegroundNotification, UIScene.didDisconnectNotification,
            UIWindow.didBecomeKeyNotification, UIWindow.didResignKeyNotification, UIWindow.didBecomeVisibleNotification,
            UIApplication.keyboardWillShowNotification, UIApplication.keyboardWillHideNotification, UIAccessibility.voiceOverStatusDidChangeNotification]
        for n in names {
            NotificationCenter.default.addObserver(forName: n, object: nil, queue: nil) { note in
                let what = n.rawValue, of = note.object.map { String(describing: type(of: $0)) } ?? "-"
                MainActor.assumeIsolated {
                    say("note", what, ["of": of])
                    if n == UIApplication.willResignActiveNotification { showCover() }
                    if n == UIApplication.didBecomeActiveNotification { hideCover(); want("active"); if ask == "late" { DispatchQueue.main.asyncAfter(deadline: .now() + 2) { want("late") } } }
                }
            }
        }
    }
    static func begin() {
        let link = CADisplayLink(target: listener, selector: #selector(Listener.tick)); link.add(to: .main, forMode: .common)
        Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { _ in MainActor.assumeIsolated { timers += 1; say("each half second", "") } }
        DispatchQueue.main.asyncAfter(deadline: .now() + end) { say("end", "END") }
    }
    // as an app does that hides its page while it is not in front
    static func showCover() {
        guard cover, coverView == nil, let w = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).flatMap(\.windows).first else { return }
        let v = UIView(frame: w.bounds); v.backgroundColor = .systemYellow; v.accessibilityIdentifier = "told.cover"; v.isAccessibilityElement = true; v.accessibilityLabel = "covered"
        w.addSubview(v); coverView = v; say("cover", "on")
    }
    static func hideCover() { if coverView != nil { coverView?.removeFromSuperview(); coverView = nil; say("cover", "off") } }
    static func want(_ when: String) {
        guard ask == when, !asked else { return }
        asked = true
        if kind == "notif" || kind == "both" {
            say("ask", "notifications")
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { ok, e in
                DispatchQueue.main.async { say("answer", "notifications", ["ok": ok, "error": e.map { "\($0)" } ?? "-"]) } }
        }
        if kind == "loc" || kind == "both" { say("ask", "location"); manager.delegate = listener; manager.requestWhenInUseAuthorization() }
        if kind == "contacts" {
            say("ask", "contacts")
            CNContactStore().requestAccess(for: .contacts) { ok, _ in DispatchQueue.main.async { say("answer", "contacts", ["ok": ok]) } }
        }
        say("ask", "returned")
    }
}

@MainActor final class Listener: NSObject, @preconcurrency CLLocationManagerDelegate {
    @objc func tick() { Told.frames += 1; if Told.frames == 1 { Told.say("first tick of the display", "") } }
    func locationManagerDidChangeAuthorization(_ m: CLLocationManager) { Told.say("answer", "location", ["status": m.authorizationStatus.rawValue]) }
}

class AppDelegate: UIResponder, UIApplicationDelegate {
    func application(_ a: UIApplication, willFinishLaunchingWithOptions o: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool { Told.begin(); Told.say("app delegate", "willFinishLaunching"); Told.want("will"); return true }
    func application(_ a: UIApplication, didFinishLaunchingWithOptions o: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool { Told.say("app delegate", "didFinishLaunching"); Told.want("did"); return true }
    func applicationDidBecomeActive(_ a: UIApplication) { Told.say("app delegate", "didBecomeActive") }
    func applicationWillResignActive(_ a: UIApplication) { Told.say("app delegate", "willResignActive") }
    func applicationDidEnterBackground(_ a: UIApplication) { Told.say("app delegate", "didEnterBackground") }
    func applicationWillEnterForeground(_ a: UIApplication) { Told.say("app delegate", "willEnterForeground") }
    func application(_ a: UIApplication, configurationForConnecting s: UISceneSession, options: UIScene.ConnectionOptions) -> UISceneConfiguration {
        Told.say("app delegate", "configurationForConnecting")
        let c = UISceneConfiguration(name: nil, sessionRole: s.role); if Told.style != "swiftui" { c.delegateClass = SceneDelegate.self }; return c
    }
}

final class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?
    func scene(_ s: UIScene, willConnectTo: UISceneSession, options: UIScene.ConnectionOptions) {
        Told.say("scene delegate", "willConnectTo")
        guard let s = s as? UIWindowScene else { return }
        let w = UIWindow(windowScene: s); w.rootViewController = Page(); window = w; w.makeKeyAndVisible()
    }
    func sceneDidBecomeActive(_ s: UIScene) { Told.say("scene delegate", "didBecomeActive") }
    func sceneWillResignActive(_ s: UIScene) { Told.say("scene delegate", "willResignActive") }
    func sceneDidEnterBackground(_ s: UIScene) { Told.say("scene delegate", "didEnterBackground") }
    func sceneWillEnterForeground(_ s: UIScene) { Told.say("scene delegate", "willEnterForeground") }
    func sceneDidDisconnect(_ s: UIScene) { Told.say("scene delegate", "didDisconnect") }
}

final class Page: UIViewController {
    override func viewDidLoad() {
        super.viewDidLoad(); Told.say("page", "viewDidLoad"); view.backgroundColor = .systemBackground
        let l = UILabel(frame: CGRect(x: 20, y: 120, width: 360, height: 40)); l.text = "The page of Told"; l.font = .preferredFont(forTextStyle: .title1); view.addSubview(l)
        let b = UIButton(type: .system, primaryAction: UIAction(title: "Press") { _ in Told.say("button", "pressed") }); b.frame = CGRect(x: 20, y: 180, width: 100, height: 44); view.addSubview(b)
        Told.want("load")
    }
    override func viewWillAppear(_ a: Bool) { super.viewWillAppear(a); Told.say("page", "viewWillAppear") }
    override func viewIsAppearing(_ a: Bool) { super.viewIsAppearing(a); Told.say("page", "viewIsAppearing") }
    override func viewDidAppear(_ a: Bool) { super.viewDidAppear(a); Told.say("page", "viewDidAppear"); Told.want("appear") }
}

struct ToldApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @Environment(\.scenePhase) var phase
    init() { Told.say("SwiftUI app", "init") }
    var body: some Scene {
        WindowGroup { SwiftPage() }
            .onChange(of: phase, initial: true) { a, b in Told.say("SwiftUI app", "scenePhase", ["from": "\(a)", "to": "\(b)"]) }
    }
}

struct SwiftPage: View {
    @Environment(\.scenePhase) var phase
    init() { Told.want("load") }
    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            Text("The page of Told").font(.title)
            Text("phase: \(String(describing: phase))").accessibilityIdentifier("told.phase")
            Button("Press") { Told.say("button", "pressed") }
            Spacer()
        }.padding(20).padding(.top, 40).frame(maxWidth: .infinity, alignment: .leading)
            .onAppear { Told.say("SwiftUI page", "onAppear"); Told.want("appear") }
            .task { Told.say("SwiftUI page", "task") }
            .onChange(of: phase, initial: true) { a, b in Told.phase = "\(b)"; Told.say("SwiftUI page", "scenePhase", ["from": "\(a)", "to": "\(b)"]) }
    }
}
