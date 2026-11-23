// Wave3Services.swift (ParityLab Wave 3 P0): url-replay, bg-url-download, share-sheet, notif-local-roundtrip.
// All network traffic is loopback (ParityHTTPFixtureServer). Receipts are exact for counters, ids and hashes.
import SwiftUI
import UIKit
import UserNotifications

// ------------------------------------------------------------------------------------------------------------ url-replay
final class URLReplayRunner: NSObject, URLSessionDataDelegate {
    private let store: ParityReceiptStore
    private let queue = OperationQueue()
    private let lock = NSLock()
    private var fields: [String: Any] = [:]
    private var session: URLSession?
    private var phase = "idle"
    private var order: [String] = []
    private var chain: [Int] = []
    private var body = Data()
    private var chunksSeen = 0
    private var cancelled = false
    private var etagFirstSHA = ""

    init(store: ParityReceiptStore) {
        self.store = store
        super.init()
        queue.maxConcurrentOperationCount = 1
        queue.name = "dev.frostline.parity.urlreplay"
    }

    private func set(_ updates: [String: Any]) {
        lock.lock()
        for (key, value) in updates { fields[key] = value }
        let copy = fields
        lock.unlock()
        store.merge(copy)
    }

    func run() {
        lock.lock()
        fields = [:]
        lock.unlock()
        ParityHTTPFixtureServer.shared.resetCounters()
        set(["run": 1, "phase": "starting"])
        ParityHTTPFixtureServer.shared.start { [weak self] ok in
            guard let self = self else { return }
            guard ok else { self.set(["phase": "server_unavailable", "server": "failed"]); return }
            let configuration = URLSessionConfiguration.default
            configuration.urlCache = URLCache(memoryCapacity: 1 << 20, diskCapacity: 0, diskPath: nil)
            configuration.requestCachePolicy = .useProtocolCachePolicy
            configuration.timeoutIntervalForRequest = 8
            configuration.waitsForConnectivity = false
            self.session = URLSession(configuration: configuration, delegate: self, delegateQueue: self.queue)
            self.set(["server": "ready"])
            self.start("redirect", path: "/redirect/1")
        }
    }

    private func start(_ name: String, path: String) {
        phase = name
        order = []
        chain = []
        body = Data()
        chunksSeen = 0
        guard let url = ParityHTTPFixtureServer.shared.url(path), let session = session else {
            set(["phase": "bad_url"])
            return
        }
        session.dataTask(with: URLRequest(url: url)).resume()
    }

    private func note(_ label: String) {
        // Several data callbacks collapse into one; every redirect stays visible.
        if label == "data", order.last == "data" { return }
        order.append(label)
    }

    func urlSession(
        _ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
    ) {
        note("redirect")
        chain.append(response.statusCode)
        completionHandler(request)
    }

    func urlSession(
        _ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        note("response")
        if let http = response as? HTTPURLResponse { chain.append(http.statusCode) }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        note("data")
        chunksSeen += 1
        body.append(data)
        if phase == "stream", !cancelled {
            cancelled = true
            dataTask.cancel()
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        note("complete")
        let code = (error as NSError?)?.code ?? 0
        switch phase {
        case "redirect":
            set([
                "redirect_count": chain.filter { $0 == 302 }.count,
                "redirect_chain": chain.map(String.init).joined(separator: ","),
                "final_status": chain.last ?? 0,
                "body_len": body.count,
                "body_sha": paritySHA256Hex(body),
                "callback_order": order.joined(separator: ","),
                "redirect_error": code,
            ])
            start("etag1", path: "/etag")
        case "etag1":
            etagFirstSHA = paritySHA256Hex(body)
            set(["etag_first_status": chain.last ?? 0, "etag_first_sha": etagFirstSHA])
            start("etag2", path: "/etag")
        case "etag2":
            set([
                "etag_second_status": chain.last ?? 0,
                "etag_second_sha_same": paritySHA256Hex(body) == etagFirstSHA,
                "etag_second_len": body.count,
            ])
            cancelled = false
            start("stream", path: "/stream")
        default:
            let finalChunks = chunksSeen
            set(["cancel_error_code": code, "chunks_before_cancel": finalChunks, "stream_error_domain": (error as NSError?)?.domain ?? "none"])
            // Give the server a moment to notice the closed connection, then publish its counters.
            DispatchQueue.global().asyncAfter(deadline: .now() + 1.0) { [weak self] in
                let counters = ParityHTTPFixtureServer.shared.snapshot()
                self?.set([
                    "server_requests": counters.filter { $0.key.hasPrefix("req_") }.values.reduce(0, +),
                    "server_if_none_match_seen": counters["if_none_match_seen"] ?? 0,
                    "server_sent_304": counters["sent_304"] ?? 0,
                    "server_sent_200_etag": counters["sent_200_etag"] ?? 0,
                    "server_stream_closed_early": counters["stream_closed_early"] ?? 0,
                    "server_stream_completed": counters["stream_completed"] ?? 0,
                    "phase": "done",
                ])
            }
        }
    }
}

struct URLReplayScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @State private var runner: URLReplayRunner?

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.urlreplay.receipt", store: store) {
            VStack(spacing: 14) {
                Button("Run replay") {
                    let next = URLReplayRunner(store: store)
                    runner = next
                    next.run()
                }
                .buttonStyle(.borderedProminent)
                .accessibilityIdentifier("parity.urlreplay.run")
                Spacer()
            }
            .padding(20)
        }
        .onAppear { store.reset(["phase": "idle"]) }
    }
}

// ------------------------------------------------------------------------------------------------------- bg-url-download
final class BGURLRunner: NSObject, URLSessionDownloadDelegate {
    static let identifier = "dev.frostline.parity.lab.bgurl"
    private let store: ParityReceiptStore
    private let lock = NSLock()
    private var fields: [String: Any] = [:]
    private var session: URLSession?
    private var downloadTask: URLSessionDownloadTask?
    private var resumeTask: URLSessionDownloadTask?
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid
    private var finished = 0
    private var finishEvents = 0

    init(store: ParityReceiptStore) {
        self.store = store
        super.init()
        ParityBackgroundSessionHub.shared.onChange = { [weak self] in self?.hubChanged() }
    }

    private func set(_ updates: [String: Any]) {
        lock.lock()
        for (key, value) in updates { fields[key] = value }
        let copy = fields
        lock.unlock()
        store.merge(copy)
    }

    private func hubChanged() {
        set(["handle_events_calls": ParityBackgroundSessionHub.shared.handleEventsCalls, "handle_events_identifier": ParityBackgroundSessionHub.shared.lastIdentifier])
    }

    private func makeSession() -> URLSession {
        let configuration = URLSessionConfiguration.background(withIdentifier: Self.identifier)
        configuration.isDiscretionary = false
        configuration.sessionSendsLaunchEvents = true
        configuration.timeoutIntervalForRequest = 30
        return URLSession(configuration: configuration, delegate: self, delegateQueue: nil)
    }

    /// Reattach on appear: report what the system still holds for this identifier and the id persisted by a previous launch.
    func reattach() {
        let defaults = UserDefaults.standard
        let persisted = defaults.integer(forKey: "parity.bgurl.taskid")
        let session = makeSession()
        self.session = session
        set([
            "session_created": true,
            "persisted_task_id": persisted,
            "handle_events_calls": ParityBackgroundSessionHub.shared.handleEventsCalls,
            "did_finish_downloading": 0,
            "finish_events_called": 0,
        ])
        session.getAllTasks { [weak self] tasks in
            let ids = tasks.map { $0.taskIdentifier }
            self?.set([
                "reattached_task_ids": ids.map(String.init).joined(separator: ","),
                "task_id_stable": persisted != 0 && ids.contains(persisted),
            ])
        }
    }

    func start() {
        ParityHTTPFixtureServer.shared.start { [weak self] ok in
            guard let self = self else { return }
            guard ok, let url = ParityHTTPFixtureServer.shared.url("/download") else { self.set(["server": "failed"]); return }
            DispatchQueue.main.async {
                self.backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "parity.bgurl") { [weak self] in
                    if let task = self?.backgroundTask { UIApplication.shared.endBackgroundTask(task) }
                    self?.backgroundTask = .invalid
                }
            }
            let session = self.session ?? self.makeSession()
            self.session = session
            let task = session.downloadTask(with: url)
            task.taskDescription = "parity-bgurl-1"
            self.downloadTask = task
            UserDefaults.standard.set(task.taskIdentifier, forKey: "parity.bgurl.taskid")
            self.set(["task_identifier": task.taskIdentifier, "started": true, "state": "started"])
            task.resume()
        }
    }

    func cancelWithResumeData() {
        ParityHTTPFixtureServer.shared.start { [weak self] ok in
            guard let self = self else { return }
            guard ok, let url = ParityHTTPFixtureServer.shared.url("/download") else { return }
            let session = self.session ?? self.makeSession()
            self.session = session
            let task = session.downloadTask(with: url)
            task.taskDescription = "parity-bgurl-2"
            self.resumeTask = task
            task.resume()
            DispatchQueue.global().asyncAfter(deadline: .now() + 0.7) {
                task.cancel(byProducingResumeData: { data in
                    self.set(["resume_data_present": data != nil, "resume_data_bytes": data?.count ?? 0])
                })
            }
        }
    }

    // MARK: delegate
    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        guard downloadTask.taskDescription == "parity-bgurl-1" else { return }
        let data = (try? Data(contentsOf: location)) ?? Data()
        finished += 1
        let state = DispatchQueue.main.sync { parityStateName(UIApplication.shared.applicationState) }
        set([
            "did_finish_downloading": finished,
            "bytes": data.count,
            "file_sha": paritySHA256Hex(data),
            "finished_in_state": state,
            "task_identifier_at_finish": downloadTask.taskIdentifier,
            "state": "finished",
        ])
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard task.taskDescription == "parity-bgurl-1" else { return }
        set(["complete_error": (error as NSError?).map { "\($0.domain)#\($0.code)" } ?? "none"])
    }

    func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        finishEvents += 1
        set(["finish_events_called": finishEvents])
        DispatchQueue.main.async {
            ParityBackgroundSessionHub.shared.finishEvents()
            if self.backgroundTask != .invalid {
                UIApplication.shared.endBackgroundTask(self.backgroundTask)
                self.backgroundTask = .invalid
            }
        }
    }
}

struct BGURLScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @State private var runner: BGURLRunner?

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.bgurl.receipt", store: store) {
            VStack(spacing: 14) {
                Button("Start download") { runner?.start() }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.bgurl.start")
                Button("Cancel with resume data") { runner?.cancelWithResumeData() }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.bgurl.resume")
                Spacer()
            }
            .padding(20)
        }
        .onAppear {
            store.reset(["phase": "idle"])
            let next = BGURLRunner(store: store)
            runner = next
            next.reattach()
        }
    }
}

// ----------------------------------------------------------------------------------------------------------- share-sheet
final class ShareSheetModel: ObservableObject {
    @Published var fields: [String: Any] = [:]
    var presented = 0
    var completions = 0
    var lastCompleted = false
    var lastType = "none"
    var lastError = "none"
    /// Reading `UIPasteboard.string` that another process wrote (a host pasteboard synced into the simulator, a previous app) raises
    /// the system paste prompt and blocks the main thread until someone answers it. The probe reads only after its own write.
    private var pasteboardOwned = false

    func present() {
        guard let top = ParityGeo.topViewController() else {
            fields["error"] = "no_presenter"
            return
        }
        UIPasteboard.general.string = ""
        pasteboardOwned = true
        let controller = UIActivityViewController(activityItems: [ShareSheetModel.fixtureText], applicationActivities: nil)
        controller.completionWithItemsHandler = { [weak self] type, completed, _, error in
            guard let self = self else { return }
            self.completions += 1
            self.lastCompleted = completed
            self.lastType = type?.rawValue ?? "none"
            self.lastError = error.map { "\(($0 as NSError).domain)#\(($0 as NSError).code)" } ?? "none"
            self.refresh("completed")
        }
        presented += 1
        top.present(controller, animated: true) { [weak self] in self?.refresh("presented") }
    }

    static let fixtureText = "frostline-share-fixture-20261121"

    func refresh(_ reason: String) {
        DispatchQueue.main.async {
            self.fields = [
                "reason": reason,
                "presented_count": self.presented,
                "completion_calls": self.completions,
                "completed": self.lastCompleted,
                "activity_type": self.lastType,
                "error": self.lastError,
                "pasteboard_text": self.pasteboardOwned ? (UIPasteboard.general.string ?? "<nil>") : "<unread>",
                "presented_class": ParityGeo.topViewController().map { String(describing: type(of: $0)) } ?? "none",
            ]
        }
    }
}

struct ShareSheetScreen: View {
    @StateObject private var model = ShareSheetModel()

    var body: some View {
        VStack(spacing: 0) {
            VStack(spacing: 14) {
                Button("Present UIActivityViewController") { model.present() }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.share.present")
                ShareLink(item: ShareSheetModel.fixtureText) { Text("ShareLink") }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.share.sharelink")
                Button("Read pasteboard") { model.refresh("read") }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.share.read")
                Spacer()
            }
            .padding(20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            Divider()
            ParityJSONReceipt(id: "parity.share.receipt", fields: model.fields)
                .padding(.horizontal, 6)
                .padding(.vertical, 4)
        }
        .onAppear { model.refresh("enter") }
    }
}

// ------------------------------------------------------------------------------------------------ notif-local-roundtrip
final class NotifModel: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    @Published var fields: [String: Any] = [:]
    private var willPresent = 0
    private var responses = 0
    private var actionIdentifier = ""
    private var userText = ""
    private var authStatus = "unknown"
    private var authGranted = "none"
    private var authError = "none"
    private var pendingBefore = -1
    private var pendingAfter = -1
    private var delivered = -1
    private var categoryRegistered = false
    private var scheduled = false
    private var appStateAtPresent = "none"

    private static let categoryID = "parity.notif.category"
    private static let replyActionID = "parity.notif.reply"
    private static let requestID = "parity.notif.request"

    func setup() {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        let reply = UNTextInputNotificationAction(
            identifier: Self.replyActionID, title: "Reply", options: [], textInputButtonTitle: "Send", textInputPlaceholder: "text"
        )
        let category = UNNotificationCategory(identifier: Self.categoryID, actions: [reply], intentIdentifiers: [], options: [])
        center.setNotificationCategories([category])
        center.getNotificationCategories { [weak self] categories in
            self?.categoryRegistered = categories.contains { $0.identifier == Self.categoryID }
            self?.refresh("setup")
        }
        center.getNotificationSettings { [weak self] settings in
            self?.authStatus = NotifModel.statusName(settings.authorizationStatus)
            self?.refresh("settings")
        }
    }

    static func statusName(_ status: UNAuthorizationStatus) -> String {
        switch status {
        case .notDetermined: return "notDetermined"
        case .denied: return "denied"
        case .authorized: return "authorized"
        case .provisional: return "provisional"
        case .ephemeral: return "ephemeral"
        @unknown default: return "unknown"
        }
    }

    func requestAuthorization() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { [weak self] granted, error in
            self?.authGranted = granted ? "granted" : "refused"
            self?.authError = error.map { "\(($0 as NSError).domain)#\(($0 as NSError).code)" } ?? "none"
            UNUserNotificationCenter.current().getNotificationSettings { settings in
                self?.authStatus = NotifModel.statusName(settings.authorizationStatus)
                self?.refresh("authorized")
            }
        }
    }

    func schedule() {
        let center = UNUserNotificationCenter.current()
        let content = UNMutableNotificationContent()
        content.title = "Parity local notification"
        content.body = "frostline-notif-20261121"
        content.categoryIdentifier = Self.categoryID
        content.sound = nil
        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: 1.5, repeats: false)
        let request = UNNotificationRequest(identifier: Self.requestID, content: content, trigger: trigger)
        center.add(request) { [weak self] error in
            self?.scheduled = error == nil
            self?.authError = error.map { "\(($0 as NSError).domain)#\(($0 as NSError).code)" } ?? self?.authError ?? "none"
            center.getPendingNotificationRequests { pending in
                self?.pendingBefore = pending.filter { $0.identifier == Self.requestID }.count
                self?.refresh("scheduled")
            }
        }
    }

    func readState() {
        let center = UNUserNotificationCenter.current()
        center.getPendingNotificationRequests { [weak self] pending in
            self?.pendingAfter = pending.filter { $0.identifier == Self.requestID }.count
            center.getDeliveredNotifications { delivered in
                self?.delivered = delivered.filter { $0.request.identifier == Self.requestID }.count
                self?.refresh("read")
            }
        }
    }

    // MARK: UNUserNotificationCenterDelegate
    func userNotificationCenter(
        _ center: UNUserNotificationCenter, willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        willPresent += 1
        DispatchQueue.main.async { self.appStateAtPresent = parityStateName(UIApplication.shared.applicationState) }
        completionHandler([.banner, .list])
        refresh("will_present")
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse, withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        responses += 1
        actionIdentifier = response.actionIdentifier
        userText = (response as? UNTextInputNotificationResponse)?.userText ?? ""
        completionHandler()
        refresh("response")
    }

    func refresh(_ reason: String) {
        DispatchQueue.main.async {
            self.fields = [
                "reason": reason,
                "auth_status": self.authStatus,
                "auth_request": self.authGranted,
                "auth_error": self.authError,
                "scheduled": self.scheduled,
                "pending_after_schedule": self.pendingBefore,
                "pending_now": self.pendingAfter,
                "delivered_now": self.delivered,
                "delegate_calls": self.willPresent,
                "app_state_at_present": self.appStateAtPresent,
                "response_calls": self.responses,
                "action_identifier": self.actionIdentifier,
                "user_text": self.userText,
                "category_registered": self.categoryRegistered,
            ]
        }
    }
}

struct NotifScreen: View {
    @StateObject private var model = NotifModel()

    var body: some View {
        VStack(spacing: 0) {
            VStack(spacing: 12) {
                Button("Request authorization") { model.requestAuthorization() }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.notif.auth")
                Button("Schedule local notification") { model.schedule() }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.notif.schedule")
                Button("Read delivery state") { model.readState() }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.notif.read")
                Spacer()
            }
            .padding(20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            Divider()
            ParityJSONReceipt(id: "parity.notif.receipt", fields: model.fields)
                .padding(.horizontal, 6)
                .padding(.vertical, 4)
        }
        .onAppear { model.setup() }
    }
}
