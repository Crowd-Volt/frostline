// Wave3Core.swift (ParityLab Wave 3 P0 probes)
// Shared plumbing for the Wave 3 screens:
//   - ParityProcess: monotonic process clock (systemUptime based; never the wall clock).
//   - ParityLifecycleHub / ParityURLHub: app and scene notification logs, URL delivery log (filled by the app delegate
//     adaptor and the root onOpenURL handler).
//   - ParityHTTPFixtureServer: loopback-only HTTP/1.1 fixture server (redirect, ETag/304, paced stream and download, hang).
//   - ParityDeduper: publish a receipt only when its JSON changed.
// Zero external egress: every socket here binds 127.0.0.1.
import CryptoKit
import Network
import SwiftUI
import UIKit

// MARK: - Process clock
enum ParityProcess {
    /// First touch is the app delegate's didFinishLaunching, so this is "app init" time, not kernel process start.
    static let startUptime = ProcessInfo.processInfo.systemUptime
    static func msSinceStart() -> Int { Int(((ProcessInfo.processInfo.systemUptime - startUptime) * 1000).rounded()) }
    static func uptime() -> Double { ProcessInfo.processInfo.systemUptime }
    static var pid: Int { Int(ProcessInfo.processInfo.processIdentifier) }
}

func parityStateName(_ state: UIApplication.State) -> String {
    switch state {
    case .active: return "active"
    case .inactive: return "inactive"
    case .background: return "background"
    @unknown default: return "unknown"
    }
}

func paritySHA256Hex(_ data: Data) -> String {
    SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
}

// MARK: - Lifecycle hub
/// Logs the UIApplication and UIScene lifecycle notifications in arrival order. Main-thread only.
final class ParityLifecycleHub {
    static let shared = ParityLifecycleHub()
    private(set) var appLog: [String] = []
    private(set) var sceneLog: [String] = []
    private(set) var counts: [String: Int] = [:]
    private(set) var lastUptime: [String: Double] = [:]
    private var started = false
    var onChange: (() -> Void)?

    func start() {
        guard !started else { return }
        started = true
        let center = NotificationCenter.default
        let appNames: [(NSNotification.Name, String)] = [
            (UIApplication.willResignActiveNotification, "will_resign_active"),
            (UIApplication.didEnterBackgroundNotification, "did_enter_background"),
            (UIApplication.willEnterForegroundNotification, "will_enter_foreground"),
            (UIApplication.didBecomeActiveNotification, "did_become_active"),
            (UIApplication.didReceiveMemoryWarningNotification, "memory_warning"),
        ]
        for (name, key) in appNames {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in self?.note(key, scene: false) }
        }
        let sceneNames: [(NSNotification.Name, String)] = [
            (UIScene.willDeactivateNotification, "will_deactivate"),
            (UIScene.didEnterBackgroundNotification, "did_enter_background"),
            (UIScene.willEnterForegroundNotification, "will_enter_foreground"),
            (UIScene.didActivateNotification, "did_activate"),
        ]
        for (name, key) in sceneNames {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in self?.note(key, scene: true) }
        }
    }

    private func note(_ key: String, scene: Bool) {
        if scene { sceneLog.append(key) } else { appLog.append(key) }
        counts[(scene ? "scene_" : "app_") + key, default: 0] += 1
        lastUptime[(scene ? "scene_" : "app_") + key] = ParityProcess.uptime()
        onChange?()
    }

    func reset() {
        appLog = []
        sceneLog = []
        counts = [:]
        lastUptime = [:]
    }
}

// MARK: - URL delivery hub
final class ParityURLHub: ObservableObject {
    static let shared = ParityURLHub()
    @Published private(set) var events: [[String: Any]] = []

    /// `path` names the delivery hook: finish_launching, legacy_open or onOpenURL.
    func record(_ path: String, url: URL?) {
        let state: String
        if Thread.isMainThread {
            state = parityStateName(UIApplication.shared.applicationState)
        } else {
            state = "off_main"
        }
        let event: [String: Any] = [
            "path": path,
            "url": url?.absoluteString ?? "",
            "state": state,
            "seq": events.count,
        ]
        let append = { self.events.append(event) }
        if Thread.isMainThread { append() } else { DispatchQueue.main.async(execute: append) }
    }

    func clear() {
        let wipe = { self.events = [] }
        if Thread.isMainThread { wipe() } else { DispatchQueue.main.async(execute: wipe) }
    }
}

// MARK: - Background URL session hub (handleEventsForBackgroundURLSession)
final class ParityBackgroundSessionHub {
    static let shared = ParityBackgroundSessionHub()
    private(set) var handleEventsCalls = 0
    private(set) var lastIdentifier = ""
    private var completion: (() -> Void)?
    var onChange: (() -> Void)?

    func handleEvents(_ identifier: String, _ completionHandler: @escaping () -> Void) {
        DispatchQueue.main.async {
            self.handleEventsCalls += 1
            self.lastIdentifier = identifier
            self.completion = completionHandler
            self.onChange?()
        }
    }

    func finishEvents() {
        let handler = completion
        completion = nil
        handler?()
    }
}

// MARK: - App delegate adaptor
final class ParityAppDelegate: NSObject, UIApplicationDelegate {
    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
    ) -> Bool {
        _ = ParityProcess.startUptime
        ParityLifecycleHub.shared.start()
        ParityURLHub.shared.record("finish_launching", url: launchOptions?[.url] as? URL)
        ParityP1Hub.shared.registerBackgroundTasks()
        return true
    }

    // Wave 3 P1: remote-notification hooks (notif-remote-sim). A simulated payload reaches the same method.
    func application(
        _ application: UIApplication,
        didReceiveRemoteNotification userInfo: [AnyHashable: Any],
        fetchCompletionHandler completionHandler: @escaping (UIBackgroundFetchResult) -> Void
    ) {
        ParityP1Hub.shared.remoteWake(completionHandler)
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        ParityP1Hub.shared.remoteToken(deviceToken.count)
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        ParityP1Hub.shared.remoteFailure(error)
    }

    func application(_ app: UIApplication, open url: URL, options: [UIApplication.OpenURLOptionsKey: Any] = [:]) -> Bool {
        ParityURLHub.shared.record("legacy_open", url: url)
        return true
    }

    func application(
        _ application: UIApplication,
        handleEventsForBackgroundURLSession identifier: String,
        completionHandler: @escaping () -> Void
    ) {
        ParityBackgroundSessionHub.shared.handleEvents(identifier, completionHandler)
    }
}

// MARK: - Receipt de-duplication
/// UIKit probes republish on every layout pass; this keeps the store quiet unless the JSON really changed.
final class ParityDeduper {
    private var last = ""
    func changed(_ fields: [String: Any]) -> Bool {
        let json = ParityReceipt.json(fields)
        if json == last { return false }
        last = json
        return true
    }
}

// MARK: - Geometry helpers shared by the geo-* probes
enum ParityGeo {
    static func scene(of view: UIView?) -> UIWindowScene? { view?.window?.windowScene }

    static func sizeString(_ size: CGSize) -> String {
        "\(Int(size.width.rounded()))x\(Int(size.height.rounded()))"
    }

    static func insets(_ insets: UIEdgeInsets) -> [Double] {
        [ParityReceipt.r(insets.top), ParityReceipt.r(insets.left), ParityReceipt.r(insets.bottom), ParityReceipt.r(insets.right)]
    }

    static func sizeClass(_ value: UIUserInterfaceSizeClass) -> String {
        switch value {
        case .compact: return "compact"
        case .regular: return "regular"
        default: return "unspecified"
        }
    }

    static func orientationName(_ scene: UIWindowScene?) -> String {
        guard let scene = scene else { return "none" }
        switch scene.interfaceOrientation {
        case .portrait: return "portrait"
        case .portraitUpsideDown: return "portraitUpsideDown"
        case .landscapeLeft: return "landscapeLeft"
        case .landscapeRight: return "landscapeRight"
        default: return "unknown"
        }
    }

    /// The top presented view controller of the key window, for probes that present system UI from SwiftUI.
    static func topViewController() -> UIViewController? {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        let window = scenes.flatMap { $0.windows }.first { $0.isKeyWindow } ?? scenes.flatMap { $0.windows }.first
        var top = window?.rootViewController
        while let next = top?.presentedViewController { top = next }
        return top
    }
}

// MARK: - HTTP fixture server (loopback only)
/// Tiny HTTP/1.1 responder. Routes: /redirect/1 -> /redirect/2 -> /final (302, 302, 200), /etag (200 then 304),
/// /stream (4096 bytes in 256-byte pieces every 150 ms), /download (131072 bytes, 8 pieces every 250 ms, Range aware),
/// /hang (accepts, never answers). Every request path and the interesting header facts are counted.
final class ParityHTTPFixtureServer {
    static let shared = ParityHTTPFixtureServer()
    static let fixtureBody = Data(String(repeating: "frostline-parity-fixture-v1|", count: 64).utf8)
    static let downloadSize = 131_072

    static func downloadBytes(from offset: Int) -> Data {
        var data = Data(count: downloadSize - offset)
        for index in 0..<data.count { data[index] = UInt8(truncatingIfNeeded: (index + offset) &* 31 &+ 7) }
        return data
    }

    let queue = DispatchQueue(label: "dev.frostline.parity.http")
    private var listener: NWListener?
    private var connections: [ObjectIdentifier: NWConnection] = [:]
    private var counters: [String: Int] = [:]
    private let portLock = NSLock()
    private var portValue: UInt16 = 0
    private var port: UInt16 {
        get { portLock.lock(); defer { portLock.unlock() }; return portValue }
        set { portLock.lock(); portValue = newValue; portLock.unlock() }
    }
    private var starting = false
    private var waiters: [(Bool) -> Void] = []

    func start(_ completion: @escaping (Bool) -> Void) {
        queue.async {
            if self.port != 0 { completion(true); return }
            self.waiters.append(completion)
            if self.starting { return }
            self.starting = true
            let parameters = NWParameters.tcp
            parameters.requiredLocalEndpoint = NWEndpoint.hostPort(host: .ipv4(.loopback), port: .any)
            guard let listener = try? NWListener(using: parameters) else { self.finishStart(false); return }
            self.listener = listener
            listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
            listener.stateUpdateHandler = { [weak self] state in
                guard let self = self else { return }
                switch state {
                case .ready:
                    self.port = listener.port?.rawValue ?? 0
                    self.finishStart(self.port != 0)
                case .failed, .cancelled:
                    self.finishStart(false)
                default:
                    break
                }
            }
            listener.start(queue: self.queue)
        }
    }

    private func finishStart(_ ok: Bool) {
        let pending = waiters
        waiters = []
        starting = false
        for waiter in pending { waiter(ok) }
    }

    func stop() {
        queue.async {
            self.listener?.cancel()
            self.listener = nil
            for connection in self.connections.values { connection.cancel() }
            self.connections = [:]
            self.port = 0
        }
    }

    func snapshot() -> [String: Int] { queue.sync { counters } }
    func resetCounters() { queue.async { self.counters = [:] } }
    /// Safe from any thread, including the server queue itself (completion handlers run there).
    func url(_ path: String) -> URL? { URL(string: "http://127.0.0.1:\(port)\(path)") }

    private func bump(_ key: String) { counters[key, default: 0] += 1 }

    private func accept(_ connection: NWConnection) {
        let key = ObjectIdentifier(connection)
        connections[key] = connection
        connection.stateUpdateHandler = { [weak self] state in
            if case .cancelled = state { self?.queue.async { self?.connections[key] = nil } }
        }
        connection.start(queue: queue)
        connection.receive(minimumIncompleteLength: 1, maximumLength: 8192) { [weak self] data, _, _, _ in
            guard let self = self, let data = data, let text = String(data: data, encoding: .utf8) else {
                connection.cancel()
                return
            }
            self.route(text, on: connection)
        }
    }

    private func head(_ status: Int, _ reason: String, _ headers: [(String, String)]) -> Data {
        var text = "HTTP/1.1 \(status) \(reason)\r\n"
        for (name, value) in headers { text += "\(name): \(value)\r\n" }
        text += "Connection: close\r\n\r\n"
        return Data(text.utf8)
    }

    private func send(_ data: Data, on connection: NWConnection, final: Bool) {
        connection.send(content: data, isComplete: final, completion: .contentProcessed { [weak self] error in
            if error != nil { self?.queue.async { self?.bump("send_failed") } }
            if final { connection.cancel() }
        })
    }

    /// Sends `body` in `piece`-byte pieces every `delay` seconds; stops when the peer goes away.
    private func paced(_ body: Data, piece: Int, delay: Double, on connection: NWConnection, name: String) {
        var offset = 0
        func next() {
            if case .cancelled = connection.state {
                bump(name + "_closed_early")
                return
            }
            if case .failed = connection.state {
                bump(name + "_closed_early")
                return
            }
            if offset >= body.count {
                bump(name + "_completed")
                connection.cancel()
                return
            }
            let end = min(offset + piece, body.count)
            let chunk = body.subdata(in: offset..<end)
            offset = end
            connection.send(content: chunk, completion: .contentProcessed { [weak self] error in
                guard let self = self else { return }
                if error != nil {
                    self.bump(name + "_closed_early")
                    return
                }
                self.queue.asyncAfter(deadline: .now() + delay) { next() }
            })
        }
        next()
    }

    /// 256x256 PNG checker tile for the map-projection-annotation probe (canReplaceMapContent = true).
    static let tilePNG: Data = {
        let renderer = UIGraphicsImageRenderer(size: CGSize(width: 256, height: 256), format: { () -> UIGraphicsImageRendererFormat in
            let format = UIGraphicsImageRendererFormat()
            format.scale = 1
            format.opaque = true
            return format
        }())
        return renderer.pngData { context in
            UIColor(red: 0.85, green: 0.90, blue: 0.95, alpha: 1).setFill()
            context.fill(CGRect(x: 0, y: 0, width: 256, height: 256))
            UIColor(red: 0.55, green: 0.65, blue: 0.75, alpha: 1).setFill()
            context.fill(CGRect(x: 0, y: 0, width: 128, height: 128))
            context.fill(CGRect(x: 128, y: 128, width: 128, height: 128))
        }
    }()

    /// Chunked server-sent events: stops when the peer goes away and counts `sse_closed_early`.
    private func sse(on connection: NWConnection) {
        var sent = 0
        func next() {
            if case .cancelled = connection.state { bump("sse_closed_early"); return }
            if case .failed = connection.state { bump("sse_closed_early"); return }
            if sent >= 8 {
                connection.send(content: Data("0\r\n\r\n".utf8), isComplete: true, completion: .contentProcessed { [weak self] _ in
                    self?.bump("sse_completed")
                    connection.cancel()
                })
                return
            }
            let event = "data: \(sent)\n\n"
            let chunk = Data("\(String(event.utf8.count, radix: 16))\r\n\(event)\r\n".utf8)
            sent += 1
            connection.send(content: chunk, completion: .contentProcessed { [weak self] error in
                guard let self = self else { return }
                if error != nil { self.bump("sse_closed_early"); return }
                self.queue.asyncAfter(deadline: .now() + 0.15) { next() }
            })
        }
        next()
    }

    private func route(_ request: String, on connection: NWConnection) {
        let lines = request.components(separatedBy: "\r\n")
        let parts = (lines.first ?? "").split(separator: " ")
        let path = parts.count > 1 ? String(parts[1]) : "/"
        func header(_ name: String) -> String? {
            for line in lines.dropFirst() {
                let pair = line.split(separator: ":", maxSplits: 1).map { $0.trimmingCharacters(in: .whitespaces) }
                if pair.count == 2, pair[0].lowercased() == name.lowercased() { return pair[1] }
            }
            return nil
        }
        bump("req_" + path.split(separator: "?").first.map(String.init)!.replacingOccurrences(of: "/", with: "_"))
        let body = Self.fixtureBody
        switch path.split(separator: "?").first.map(String.init) ?? path {
        case "/redirect/1":
            send(head(302, "Found", [("Location", "/redirect/2"), ("Content-Length", "0")]), on: connection, final: true)
        case "/redirect/2":
            send(head(302, "Found", [("Location", "/final"), ("Content-Length", "0")]), on: connection, final: true)
        case "/final":
            send(head(200, "OK", [("Content-Type", "text/plain"), ("Content-Length", "\(body.count)")]) + body, on: connection, final: true)
        case "/etag":
            if let match = header("If-None-Match") {
                bump("if_none_match_seen")
                if match == "\"v1\"" {
                    bump("sent_304")
                    send(head(304, "Not Modified", [("ETag", "\"v1\""), ("Cache-Control", "max-age=0")]), on: connection, final: true)
                    return
                }
            }
            bump("sent_200_etag")
            send(
                head(200, "OK", [("Content-Type", "text/plain"), ("ETag", "\"v1\""), ("Cache-Control", "max-age=0"), ("Content-Length", "\(body.count)")]) + body,
                on: connection, final: true
            )
        case "/stream":
            let big = Data(repeating: 0x5A, count: 4096)
            let headData = head(200, "OK", [("Content-Type", "application/octet-stream"), ("Content-Length", "4096")])
            connection.send(content: headData, completion: .contentProcessed { [weak self] _ in
                self?.paced(big, piece: 256, delay: 0.15, on: connection, name: "stream")
            })
        case "/download":
            var offset = 0
            var status = 200
            var reason = "OK"
            var headers: [(String, String)] = [("Content-Type", "application/octet-stream"), ("ETag", "\"d1\""), ("Accept-Ranges", "bytes")]
            if let range = header("Range"), range.hasPrefix("bytes="),
               let start = Int(range.dropFirst(6).split(separator: "-").first ?? "") {
                offset = max(0, min(start, Self.downloadSize))
                status = 206
                reason = "Partial Content"
                headers.append(("Content-Range", "bytes \(offset)-\(Self.downloadSize - 1)/\(Self.downloadSize)"))
                bump("download_range_requests")
            }
            let payload = Self.downloadBytes(from: offset)
            headers.append(("Content-Length", "\(payload.count)"))
            let headData = head(status, reason, headers)
            connection.send(content: headData, completion: .contentProcessed { [weak self] _ in
                self?.paced(payload, piece: 16_384, delay: 0.25, on: connection, name: "download")
            })
        case "/hang":
            bump("hang_open")
        case "/sse":
            // Wave 3 P1 (websocket-stream): chunked text/event-stream, 8 events 150 ms apart, `data: <n>`.
            bump("sse_opened")
            let headData = head(200, "OK", [("Content-Type", "text/event-stream"), ("Cache-Control", "no-cache"), ("Transfer-Encoding", "chunked")])
            connection.send(content: headData, completion: .contentProcessed { [weak self] _ in
                self?.sse(on: connection)
            })
        case "/cookie/set":
            bump("cookie_set")
            send(
                head(200, "OK", [("Set-Cookie", "paritycookie=v1; Path=/; Max-Age=3600"), ("Content-Type", "text/plain"), ("Content-Length", "2")]) + Data("ok".utf8),
                on: connection, final: true
            )
        case "/cookie/echo":
            let seen = header("Cookie") ?? ""
            bump(seen.contains("paritycookie=v1") ? "cookie_echo_with_cookie" : "cookie_echo_without_cookie")
            let payload = Data(seen.utf8)
            send(head(200, "OK", [("Content-Type", "text/plain"), ("Content-Length", "\(payload.count)")]) + payload, on: connection, final: true)
        case let tile where tile.hasPrefix("/tile/"):
            bump("tile_requests")
            let png = Self.tilePNG
            send(head(200, "OK", [("Content-Type", "image/png"), ("Content-Length", "\(png.count)")]) + png, on: connection, final: true)
        default:
            send(head(404, "Not Found", [("Content-Length", "0")]), on: connection, final: true)
        }
    }
}

// MARK: - A UIKit base that publishes through the store only when the receipt changed
class ParityProbeVC: ParityBaseVC {
    private let deduper = ParityDeduper()
    private(set) var fieldsNow: [String: Any] = [:]

    func publishDeduped(_ updates: [String: Any]) {
        for (key, value) in updates { fieldsNow[key] = value }
        if deduper.changed(fieldsNow) { store.merge(updates) }
    }
}
