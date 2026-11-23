// Wave3P1Core.swift (ParityLab Wave 3 P1)
// Shared plumbing for the 21 Wave 3 P1 probes:
//   - P1Model / P1Scaffold: a published receipt dictionary plus the one JSON receipt element every probe owns.
//   - ParityP1Hub: counters for hooks that only the app delegate receives (remote-notification wake, background tasks).
//   - ParityWSFixtureServer: loopback-only WebSocket echo server (Network.framework, RFC 6455 handled by the framework).
// Same conventions as Wave 3 P0: sorted-keys JSON, exact counters and ids, geometry rounded to 0.01 pt, loopback only,
// no wall clock. A probe never asserts a Mac-only value; it records it and lets the oracle say.
import BackgroundTasks
import CryptoKit
import Network
import SwiftUI
import UIKit

// MARK: - Model and scaffold
class P1Model: NSObject, ObservableObject {
    @Published var fields: [String: Any] = [:]

    private var didSetup = false
    /// A hosted system view (full-screen player, QuickLook) dismissing makes SwiftUI call `onAppear` again; the setup that
    /// resets the receipt must run once per screen instance, or the receipt would be wiped by the dismissal.
    func once(_ setup: () -> Void) {
        if didSetup { return }
        didSetup = true
        setup()
    }

    /// Merge fields in call order. Safe from any thread: off-main callers hop to the main queue.
    func set(_ updates: [String: Any]) {
        let apply = {
            var next = self.fields
            for (key, value) in updates { next[key] = value }
            self.fields = next
        }
        if Thread.isMainThread { apply() } else { DispatchQueue.main.async(execute: apply) }
    }

    func replace(_ updates: [String: Any]) {
        let apply = { self.fields = updates }
        if Thread.isMainThread { apply() } else { DispatchQueue.main.async(execute: apply) }
    }
}

/// Content on top, the receipt pinned underneath (same layout as ParityReceiptScaffold).
struct P1Scaffold<Content: View>: View {
    let receiptID: String
    @ObservedObject var model: P1Model
    let content: Content

    init(receiptID: String, model: P1Model, @ViewBuilder content: () -> Content) {
        self.receiptID = receiptID
        self.model = model
        self.content = content()
    }

    var body: some View {
        VStack(spacing: 0) {
            content.frame(maxWidth: .infinity, maxHeight: .infinity)
            Divider()
            ParityJSONReceipt(id: receiptID, fields: model.fields)
                .padding(.horizontal, 6)
                .padding(.vertical, 4)
        }
    }
}

func p1Button(_ title: String, _ id: String, prominent: Bool = false, _ action: @escaping () -> Void) -> some View {
    Button(title, action: action)
        .buttonStyle(.bordered)
        .tint(prominent ? .accentColor : .gray)
        .accessibilityIdentifier(id)
}

/// A UIKit screen with the receipt underneath, for probes whose subject is a UIViewController.
func p1HostScreen(_ receiptID: String, initial: [String: Any] = [:], _ make: @escaping (ParityReceiptStore) -> UIViewController) -> some View {
    ParityUIKitScreen(receiptID: receiptID, initial: initial, make: make)
}

enum P1 {
    static func errorString(_ error: Error?) -> String {
        guard let error = error else { return "none" }
        let ns = error as NSError
        return "\(ns.domain)#\(ns.code)"
    }

    static func hash(_ parts: [String]) -> String {
        String(paritySHA256Hex(Data(parts.joined(separator: "|").utf8)).prefix(16))
    }

    static func rgb(_ r: UInt8, _ g: UInt8, _ b: UInt8) -> [Int] { [Int(r), Int(g), Int(b)] }

    static func documents() -> URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
    }

    /// Safety net for probes that present system UI: if the harness cannot dismiss it, dismiss the top controller after
    /// `seconds` so later probes in the flow can still route (a presented picker would hide the Home button).
    /// Hard limit for one hosted view: dismiss `controller` itself if it is still presented after `seconds`. It never touches
    /// whatever is on top by then, so an earlier probe step's timer cannot dismiss a later step's picker.
    static func safetyDismiss(after seconds: Double, controller: UIViewController) {
        after(seconds) { [weak controller] in
            guard let controller = controller, controller.presentingViewController != nil else { return }
            controller.dismiss(animated: false)
        }
    }

    /// Wait for a condition on the main queue without blocking it; used for async system calls with a hard limit.
    static func after(_ seconds: Double, _ work: @escaping () -> Void) {
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
    }
}

// MARK: - Hub for hooks only the app delegate receives
final class ParityP1Hub {
    static let shared = ParityP1Hub()
    static let refreshTaskID = "dev.frostline.parity.lab.refresh"
    static let processingTaskID = "dev.frostline.parity.lab.processing"

    private(set) var bgTaskRegisterOK = false
    private(set) var bgTaskRegisterLog: [String] = []
    private(set) var remoteWakeCount = 0
    private(set) var remoteTokenLength = -1
    private(set) var remoteRegisterError = "none"
    private(set) var remoteCompleted = 0
    var onChange: (() -> Void)?

    /// Called from didFinishLaunching: BGTaskScheduler.register must run before launch completes or it raises.
    func registerBackgroundTasks() {
        let refresh = BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.refreshTaskID, using: nil) { task in
            task.setTaskCompleted(success: true)
        }
        let processing = BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.processingTaskID, using: nil) { task in
            task.setTaskCompleted(success: true)
        }
        bgTaskRegisterOK = refresh && processing
        bgTaskRegisterLog = ["refresh=\(refresh)", "processing=\(processing)"]
    }

    func remoteWake(_ completion: ((UIBackgroundFetchResult) -> Void)?) {
        remoteWakeCount += 1
        completion?(.newData)
        remoteCompleted += completion == nil ? 0 : 1
        onChange?()
    }

    func remoteToken(_ length: Int) { remoteTokenLength = length; onChange?() }
    func remoteFailure(_ error: Error) { remoteRegisterError = P1.errorString(error); onChange?() }
}

// MARK: - WebSocket fixture server (loopback only)
/// Echo server: a text message `m` is answered with `echo:m`; the text `bye` makes the server close with code 4001 and
/// reason `bye`; `ping` makes the server send a ping (the client pong is counted). Close frames from the client are
/// recorded with their code. Counters are readable from any thread.
final class ParityWSFixtureServer {
    static let shared = ParityWSFixtureServer()
    private let queue = DispatchQueue(label: "dev.frostline.parity.ws")
    private var listener: NWListener?
    private var connections: [ObjectIdentifier: NWConnection] = [:]
    private var counters: [String: Int] = [:]
    private let lock = NSLock()
    private var portValue: UInt16 = 0
    private var starting = false
    private var waiters: [(Bool) -> Void] = []
    private(set) var clientCloseCodes: [Int] = []

    var port: UInt16 { lock.lock(); defer { lock.unlock() }; return portValue }
    func url() -> URL? { URL(string: "ws://127.0.0.1:\(port)/socket") }
    func snapshot() -> [String: Int] { queue.sync { counters } }
    func closeCodes() -> [Int] { queue.sync { clientCloseCodes } }

    func start(_ completion: @escaping (Bool) -> Void) {
        queue.async {
            if self.port != 0 { completion(true); return }
            self.waiters.append(completion)
            if self.starting { return }
            self.starting = true
            let webSocket = NWProtocolWebSocket.Options()
            webSocket.autoReplyPing = true
            let parameters = NWParameters.tcp
            parameters.defaultProtocolStack.applicationProtocols.insert(webSocket, at: 0)
            parameters.requiredLocalEndpoint = NWEndpoint.hostPort(host: .ipv4(.loopback), port: .any)
            guard let listener = try? NWListener(using: parameters) else { self.finish(false); return }
            self.listener = listener
            listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
            listener.stateUpdateHandler = { [weak self] state in
                guard let self = self else { return }
                switch state {
                case .ready:
                    self.lock.lock(); self.portValue = listener.port?.rawValue ?? 0; self.lock.unlock()
                    self.finish(self.port != 0)
                case .failed, .cancelled:
                    self.finish(false)
                default:
                    break
                }
            }
            listener.start(queue: self.queue)
        }
    }

    private func finish(_ ok: Bool) {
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
            self.lock.lock(); self.portValue = 0; self.lock.unlock()
        }
    }

    func reset() { queue.async { self.counters = [:]; self.clientCloseCodes = [] } }
    private func bump(_ key: String) { counters[key, default: 0] += 1 }

    private func accept(_ connection: NWConnection) {
        let key = ObjectIdentifier(connection)
        connections[key] = connection
        bump("connections")
        connection.stateUpdateHandler = { [weak self] state in
            if case .cancelled = state { self?.queue.async { self?.connections[key] = nil; self?.bump("connections_ended") } }
            if case .failed = state { self?.queue.async { self?.bump("connections_failed") } }
        }
        connection.start(queue: queue)
        receive(connection)
    }

    private func receive(_ connection: NWConnection) {
        connection.receiveMessage { [weak self] data, context, _, error in
            guard let self = self else { return }
            if error != nil { self.bump("receive_errors"); return }
            let meta = context?.protocolMetadata(definition: NWProtocolWebSocket.definition) as? NWProtocolWebSocket.Metadata
            switch meta?.opcode {
            case .text:
                let text = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
                self.bump("text_frames")
                if text == "bye" {
                    self.sendClose(connection, code: 4001, reason: "bye")
                    return
                }
                if text == "ping" {
                    self.sendPing(connection)
                } else {
                    self.sendText(connection, "echo:" + text)
                }
            case .pong:
                self.bump("pongs")
            case .close:
                self.bump("close_frames")
                let code = meta.map { Self.code(of: $0.closeCode) } ?? -1
                self.clientCloseCodes.append(code)
                connection.cancel()
                return
            default:
                break
            }
            self.receive(connection)
        }
    }

    private static func code(of closeCode: NWProtocolWebSocket.CloseCode) -> Int {
        switch closeCode {
        case .protocolCode(let definition): return Int(definition.rawValue)
        case .applicationCode(let value): return Int(value)
        case .privateCode(let value): return Int(value)
        @unknown default: return -1
        }
    }

    private func sendText(_ connection: NWConnection, _ text: String) {
        let metadata = NWProtocolWebSocket.Metadata(opcode: .text)
        let context = NWConnection.ContentContext(identifier: "text", metadata: [metadata])
        connection.send(content: Data(text.utf8), contentContext: context, isComplete: true, completion: .idempotent)
    }

    private func sendPing(_ connection: NWConnection) {
        let metadata = NWProtocolWebSocket.Metadata(opcode: .ping)
        let context = NWConnection.ContentContext(identifier: "ping", metadata: [metadata])
        connection.send(content: Data(), contentContext: context, isComplete: true, completion: .idempotent)
        bump("pings_sent")
    }

    private func sendClose(_ connection: NWConnection, code: UInt16, reason: String) {
        let metadata = NWProtocolWebSocket.Metadata(opcode: .close)
        metadata.closeCode = .privateCode(code)
        let context = NWConnection.ContentContext(identifier: "close", metadata: [metadata])
        connection.send(content: Data(reason.utf8), contentContext: context, isComplete: true, completion: .idempotent)
        bump("server_closes")
    }
}
