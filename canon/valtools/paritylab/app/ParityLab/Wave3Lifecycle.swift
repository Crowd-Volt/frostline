// Wave3Lifecycle.swift (ParityLab Wave 3 P0): bg-fg-roundtrip, memory-warning, restore, url-open-cold-warm-fg.
// Each screen has explicit buttons and publishes ONE structured receipt (ParityJSONReceipt).
import os
import SwiftUI
import UIKit

// ------------------------------------------------------------------------------------------------------ bg-fg-roundtrip
final class BGFGViewController: ParityProbeVC, UITextFieldDelegate {
    static let expectedApp = ["will_resign_active", "did_enter_background", "will_enter_foreground", "did_become_active"]
    static let expectedScene = ["will_deactivate", "did_enter_background", "will_enter_foreground", "did_activate"]

    private let field = UITextField()
    private let scroll = UIScrollView()
    private var timer: Timer?
    private var link: CADisplayLink?
    private var armed = false
    private var lastTick: Double = 0
    private var ticks = 0
    private var maxDriftMs: Double = 0
    private var resumeFlag = false
    private var timerResumeMs: [Double] = []
    private var linkResumeMs: [Double] = []
    private var linkWaiting = false
    private var activeUptime: Double = 0
    private var publishPending = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        field.borderStyle = .roundedRect
        field.accessibilityIdentifier = "parity.bgfg.field"
        field.autocorrectionType = .no
        field.delegate = self
        scroll.accessibilityIdentifier = "parity.bgfg.scroll"
        scroll.backgroundColor = .secondarySystemBackground
        scroll.contentInsetAdjustmentBehavior = .never
        scroll.contentSize = CGSize(width: 300, height: 3000)
        let arm = makeButton("Arm", id: "parity.bgfg.arm") { [weak self] in self?.arm() }
        let stack = UIStackView(arrangedSubviews: [arm, field, scroll])
        stack.axis = .vertical
        stack.spacing = 10
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 12),
            stack.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            stack.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -16),
            stack.bottomAnchor.constraint(equalTo: view.bottomAnchor, constant: -8),
            scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 120),
        ])
        ParityLifecycleHub.shared.start()
        ParityLifecycleHub.shared.onChange = { [weak self] in self?.lifecycleChanged() }
        publishState(reason: "enter")
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        timer?.invalidate()
        link?.invalidate()
        ParityLifecycleHub.shared.onChange = nil
    }

    private func arm() {
        ParityLifecycleHub.shared.reset()
        field.text = "frostline"
        field.becomeFirstResponder()
        if let start = field.position(from: field.beginningOfDocument, offset: 3),
           let end = field.position(from: field.beginningOfDocument, offset: 6) {
            field.selectedTextRange = field.textRange(from: start, to: end)
        }
        scroll.setContentOffset(CGPoint(x: 0, y: 240), animated: false)
        armed = true
        ticks = 0
        maxDriftMs = 0
        timerResumeMs = []
        linkResumeMs = []
        lastTick = 0
        timer?.invalidate()
        link?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in self?.tick() }
        let displayLink = CADisplayLink(target: self, selector: #selector(linkTick))
        displayLink.add(to: .main, forMode: .common)
        link = displayLink
        publishState(reason: "armed")
    }

    private func tick() {
        let now = ParityProcess.uptime()
        if resumeFlag {
            timerResumeMs.append(((now - activeUptime) * 1000).rounded())
            resumeFlag = false
        } else if lastTick > 0 {
            maxDriftMs = max(maxDriftMs, abs((now - lastTick) * 1000 - 100))
        }
        lastTick = now
        ticks += 1
    }

    @objc private func linkTick() {
        guard linkWaiting else { return }
        linkWaiting = false
        linkResumeMs.append(((ParityProcess.uptime() - activeUptime) * 1000).rounded())
    }

    private func lifecycleChanged() {
        let hub = ParityLifecycleHub.shared
        if let last = hub.appLog.last, last == "did_become_active", armed {
            activeUptime = ParityProcess.uptime()
            resumeFlag = true
            linkWaiting = true
            lastTick = 0
        }
        publishState(reason: hub.appLog.last ?? "none")
        guard !publishPending else { return }
        publishPending = true
        // Resume metrics only exist half a second after the app became active again.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { [weak self] in
            self?.publishPending = false
            self?.publishState(reason: "settled")
        }
    }

    private func selectionRange() -> [Int] {
        guard let range = field.selectedTextRange else { return [-1, -1] }
        return [field.offset(from: field.beginningOfDocument, to: range.start), field.offset(from: range.start, to: range.end)]
    }

    private func publishState(reason: String) {
        let hub = ParityLifecycleHub.shared
        func repeated(_ pattern: [String], _ log: [String]) -> Bool {
            !log.isEmpty && log.count % pattern.count == 0 && log == Array(repeating: pattern, count: log.count / pattern.count).flatMap { $0 }
        }
        let frames = linkResumeMs.map { Int(($0 / 16.67).rounded(.up)) }.max() ?? 0
        publishDeduped([
            "reason": reason,
            "armed": armed,
            "app_log": hub.appLog.joined(separator: ">"),
            "scene_log": hub.sceneLog.joined(separator: ">"),
            "did_enter_background": hub.counts["app_did_enter_background"] ?? 0,
            "will_enter_foreground": hub.counts["app_will_enter_foreground"] ?? 0,
            "did_become_active": hub.counts["app_did_become_active"] ?? 0,
            "will_resign_active": hub.counts["app_will_resign_active"] ?? 0,
            "scene_did_enter_background": hub.counts["scene_did_enter_background"] ?? 0,
            "scene_did_activate": hub.counts["scene_did_activate"] ?? 0,
            "app_order_ok": repeated(Self.expectedApp, hub.appLog),
            "scene_order_ok": repeated(Self.expectedScene, hub.sceneLog),
            "timer_drift_ms": Int(maxDriftMs.rounded()),
            "timer_resume_ms": timerResumeMs.map { Int($0) },
            "link_resume_ms": linkResumeMs.map { Int($0) },
            "link_resumed_within_frames": frames,
            "scroll_offset": ParityReceipt.r(scroll.contentOffset.y),
            "responder_id": field.isFirstResponder ? (field.accessibilityIdentifier ?? "unnamed") : "none",
            "selection_range": selectionRange(),
            "field_text": field.text ?? "",
            "state": parityStateName(UIApplication.shared.applicationState),
            "timer_ticks_gt0": ticks > 0,
        ])
    }
}

struct BGFGScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.bgfg.receipt") { store in BGFGViewController(store: store) }
    }
}

// ----------------------------------------------------------------------------------------------------- memory-warning
final class MemoryWarningViewController: ParityProbeVC, NSCacheDelegate {
    private let objects = NSCache<NSNumber, NSData>()
    private var evictions = 0
    private var order: [String] = []
    private var notifCount = 0
    private var vcCount = 0
    private var path = "none"
    private var before = 0
    private var after = 0
    private var observer: NSObjectProtocol?

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        objects.delegate = self
        let run = makeButton("Fill cache and warn", id: "parity.memwarn.run") { [weak self] in self?.run() }
        run.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(run)
        NSLayoutConstraint.activate([
            run.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 24),
            run.centerXAnchor.constraint(equalTo: view.centerXAnchor),
        ])
        observer = NotificationCenter.default.addObserver(
            forName: UIApplication.didReceiveMemoryWarningNotification, object: nil, queue: .main
        ) { [weak self] _ in
            self?.notifCount += 1
            self?.order.append("notification")
            self?.publishAll("notification")
        }
        publishAll("enter")
    }

    deinit { if let observer = observer { NotificationCenter.default.removeObserver(observer) } }

    func cache(_ cache: NSCache<AnyObject, AnyObject>, willEvictObject obj: Any) { evictions += 1 }

    override func didReceiveMemoryWarning() {
        super.didReceiveMemoryWarning()
        vcCount += 1
        order.append("view_controller")
        publishAll("vc_warning")
    }

    private func run() {
        notifCount = 0
        vcCount = 0
        evictions = 0
        order = []
        for index in 0..<64 {
            objects.setObject(NSData(data: Data(repeating: UInt8(index & 0xFF), count: 256 * 1024)), forKey: NSNumber(value: index))
        }
        before = os_proc_available_memory()
        let selector = NSSelectorFromString("_performMemoryWarning")
        if UIApplication.shared.responds(to: selector) {
            path = "private_selector"
            UIApplication.shared.perform(selector)
        } else {
            path = "notification_post"
            NotificationCenter.default.post(name: UIApplication.didReceiveMemoryWarningNotification, object: UIApplication.shared)
        }
        publishAll("warned")
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) { [weak self] in
            guard let self = self else { return }
            self.after = os_proc_available_memory()
            self.publishAll("alive")
        }
    }

    private func publishAll(_ reason: String) {
        publishDeduped([
            "reason": reason,
            "request_path": path,
            "host_injected": "unavailable",
            "warning_notifs": notifCount,
            "vc_warnings": vcCount,
            "order": order.joined(separator: ">"),
            "nscache_evictions": evictions,
            "os_proc_available_memory_before": before,
            "os_proc_available_memory_after": after,
            "alive_after_s": reason == "alive" ? 2 : 0,
            "process_alive": true,
        ])
    }
}

struct MemoryWarningScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.memwarn.receipt") { store in MemoryWarningViewController(store: store) }
    }
}

// --------------------------------------------------------------------------------------------------------------- restore
enum ParityRestoreCounter {
    static var counted = false
    static let countKey = "parity.restore.count"
    static let baseKey = "parity.restore.base"
    static let tokenKey = "parity.restore.token"
    static let routeKey = "parity.restore.route"
    static let seedToken = "frostline-restore-20261121"

    static func countOncePerProcess() {
        guard !counted else { return }
        counted = true
        UserDefaults.standard.set(UserDefaults.standard.integer(forKey: countKey) + 1, forKey: countKey)
    }
}

struct RestoreScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @SceneStorage("parity.restore.scene") private var sceneValue = ""
    @State private var frozen = false
    @State private var restoredToken = ""
    @State private var restoredRoute = ""
    @State private var restoredScene = ""
    @State private var restoredActivity = false
    @State private var firstLiveMs = 0
    @State private var seeded = false

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.restore.receipt", store: store) {
            VStack(spacing: 14) {
                Button("Seed state") { seed() }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.restore.seed")
                Text("scene storage: \(sceneValue)")
                    .font(.caption)
                    .accessibilityIdentifier("parity.restore.scene")
                Spacer()
            }
            .padding(20)
            .userActivity("dev.frostline.parity.restore") { activity in
                activity.isEligibleForHandoff = false
                activity.userInfo = ["seed": ParityClock.seed]
            }
            .onContinueUserActivity("dev.frostline.parity.restore") { _ in
                restoredActivity = true
                publish("activity")
            }
        }
        .onAppear {
            guard !frozen else { return }
            frozen = true
            ParityRestoreCounter.countOncePerProcess()
            let defaults = UserDefaults.standard
            restoredToken = defaults.string(forKey: ParityRestoreCounter.tokenKey) ?? ""
            restoredRoute = defaults.string(forKey: ParityRestoreCounter.routeKey) ?? ""
            restoredScene = sceneValue
            firstLiveMs = ParityProcess.msSinceStart()
            publish("enter")
        }
    }

    private func seed() {
        let defaults = UserDefaults.standard
        defaults.set(ParityRestoreCounter.seedToken, forKey: ParityRestoreCounter.tokenKey)
        defaults.set("restore-seeded", forKey: ParityRestoreCounter.routeKey)
        defaults.set(defaults.integer(forKey: ParityRestoreCounter.countKey), forKey: ParityRestoreCounter.baseKey)
        sceneValue = "scene-A7"
        seeded = true
        publish("seeded")
    }

    private func publish(_ reason: String) {
        let defaults = UserDefaults.standard
        store.merge([
            "reason": reason,
            "seeded": seeded,
            "restored_token": restoredToken,
            "restored_route": restoredRoute,
            "scene_storage_value": restoredScene,
            "user_activity_restored": restoredActivity,
            "first_live_frame_ms": firstLiveMs,
            "launches_since_seed": defaults.integer(forKey: ParityRestoreCounter.countKey) - defaults.integer(forKey: ParityRestoreCounter.baseKey),
            "pid": ParityProcess.pid,
        ])
    }
}

// ------------------------------------------------------------------------------------------- url-open-cold-warm-fg
struct URLOpenScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @ObservedObject private var hub = ParityURLHub.shared

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.urlopen.receipt", store: store) {
            VStack(spacing: 14) {
                Button("Clear deliveries") {
                    hub.clear()
                    store.merge(["reason": "clear"])
                }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("parity.urlopen.clear")
                Text("deliveries: \(hub.events.count)")
                    .font(.caption)
                    .accessibilityIdentifier("parity.urlopen.count")
                Spacer()
            }
            .padding(20)
        }
        .onAppear { publish("enter") }
        .onChange(of: hub.events.count) { _, _ in publish("event") }
        // `app_state` is a snapshot: a URL that foregrounds a backgrounded app arrives while the app is still inactive, so the
        // receipt must be republished when the app becomes active or it keeps reporting the transition state.
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in publish("active") }
    }

    private func publish(_ reason: String) {
        let events = hub.events
        let opened = events.filter { ($0["path"] as? String) == "onOpenURL" }
        let urls = opened.compactMap { $0["url"] as? String }
        let launchURLs = events.filter { ($0["path"] as? String) == "finish_launching" }.compactMap { $0["url"] as? String }
        store.merge([
            "reason": reason,
            "on_open_url_count": opened.count,
            "legacy_open_count": events.filter { ($0["path"] as? String) == "legacy_open" }.count,
            "finish_launching_events": events.filter { ($0["path"] as? String) == "finish_launching" }.count,
            "launch_options_url": launchURLs.first ?? "",
            "order": events.compactMap { $0["path"] as? String }.joined(separator: ">"),
            "state_at_delivery": opened.compactMap { $0["state"] as? String }.joined(separator: ","),
            "urls": urls.joined(separator: " "),
            "dup_deliveries": urls.count - Set(urls).count,
            "pid": ParityProcess.pid,
            "app_state": parityStateName(UIApplication.shared.applicationState),
        ])
    }
}
