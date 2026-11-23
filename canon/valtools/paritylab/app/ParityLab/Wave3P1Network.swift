// Wave3P1Network.swift (ParityLab Wave 3 P1): websocket-stream, cookies-ats-localnet.
// Loopback fixtures only. The ATS probe uses the reserved `.invalid` TLD: ATS decides before any lookup, and the one
// exception-domain request fails at name resolution (RFC 2606 guarantees no such host), so nothing leaves the machine.
import Network
import SwiftUI
import UIKit
import WebKit

// ------------------------------------------------------------------------------------------------------ websocket-stream
final class WebSocketStreamModel: P1Model, URLSessionWebSocketDelegate, URLSessionDataDelegate {
    private var session: URLSession!
    private var openCount = 0
    private var closeInfo = "none"
    private var sseTask: URLSessionDataTask?
    private var sseBuffer = ""
    private var sseEvents = 0
    private var sseContentType = "none"
    private var running = false

    override init() {
        super.init()
        session = URLSession(configuration: .ephemeral, delegate: self, delegateQueue: .main)
    }

    func setup() { replace(["done": false, "server_ready": false]) }

    func run() {
        guard !running else { return }
        running = true
        ParityWSFixtureServer.shared.reset()
        ParityHTTPFixtureServer.shared.resetCounters()
        replace(["done": false, "server_ready": false])
        ParityWSFixtureServer.shared.start { ok in
            ParityHTTPFixtureServer.shared.start { httpOk in
                DispatchQueue.main.async {
                    guard ok, httpOk else { self.set(["server_ready": false, "done": true]); self.running = false; return }
                    self.set(["server_ready": true])
                    Task { @MainActor in await self.script() }
                }
            }
        }
    }

    @MainActor
    private func script() async {
        guard let url = ParityWSFixtureServer.shared.url() else { set(["done": true]); running = false; return }
        let task = session.webSocketTask(with: url)
        task.resume()
        var messages: [String] = []
        var failure = "none"
        do {
            try await task.send(.string("hello"))
            if case .string(let reply) = try await task.receive() { messages.append(reply) }
            try await task.send(.string("world"))
            if case .string(let reply) = try await task.receive() { messages.append(reply) }
        } catch { failure = P1.errorString(error) }
        var pingOK = false
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            task.sendPing { error in pingOK = error == nil; continuation.resume() }
        }
        var afterClose = "none"
        do {
            try await task.send(.string("bye"))
            _ = try await task.receive()
        } catch { afterClose = P1.errorString(error) }
        try? await Task.sleep(nanoseconds: 300_000_000)
        set([
            "ws_open_count": openCount,
            "messages": messages.joined(separator: ","),
            "script_failure": failure,
            "ping_ok": pingOK,
            "server_close_info": closeInfo,
            "receive_error_after_server_close": afterClose,
            "task_close_code": Int(task.closeCode.rawValue),
        ])
        // Second connection: the client closes with 1001 (goingAway); the server records the code.
        let second = session.webSocketTask(with: url)
        second.resume()
        do {
            try await second.send(.string("again"))
            _ = try await second.receive()
        } catch {}
        second.cancel(with: .goingAway, reason: Data("leaving".utf8))
        try? await Task.sleep(nanoseconds: 500_000_000)
        set([
            "client_close_codes_seen_by_server": ParityWSFixtureServer.shared.closeCodes().map(String.init).joined(separator: ","),
            "server_text_frames": ParityWSFixtureServer.shared.snapshot()["text_frames"] ?? 0,
            "server_connections": ParityWSFixtureServer.shared.snapshot()["connections"] ?? 0,
            "server_connections_ended": ParityWSFixtureServer.shared.snapshot()["connections_ended"] ?? 0,
            "server_close_frames": ParityWSFixtureServer.shared.snapshot()["close_frames"] ?? 0,
            "server_receive_errors": ParityWSFixtureServer.shared.snapshot()["receive_errors"] ?? 0,
        ])
        startSSE()
    }

    private func startSSE() {
        guard let url = ParityHTTPFixtureServer.shared.url("/sse") else { set(["done": true]); running = false; return }
        sseBuffer = ""
        sseEvents = 0
        let task = session.dataTask(with: url)
        sseTask = task
        task.resume()
        P1.after(3.5) {
            self.set([
                "sse_content_type": self.sseContentType,
                "sse_events_before_cancel": self.sseEvents,
                "sse_server_closed_early": ParityHTTPFixtureServer.shared.snapshot()["sse_closed_early"] ?? 0,
                "sse_server_completed": ParityHTTPFixtureServer.shared.snapshot()["sse_completed"] ?? 0,
                "done": true,
            ])
            self.running = false
        }
    }

    // MARK: delegates
    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol protocol: String?) { openCount += 1 }

    func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        closeInfo = "\(closeCode.rawValue):" + (reason.flatMap { String(data: $0, encoding: .utf8) } ?? "")
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse, completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        sseContentType = (response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Type") ?? "none"
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        sseBuffer += String(data: data, encoding: .utf8) ?? ""
        let events = sseBuffer.components(separatedBy: "\n\n")
        sseEvents = max(sseEvents, events.count - 1)
        if sseEvents >= 3 { dataTask.cancel() }
    }
}

struct WebSocketStreamScreen: View {
    @StateObject private var model = WebSocketStreamModel()
    var body: some View {
        P1Scaffold(receiptID: "parity.wsstream.receipt", model: model) {
            VStack(spacing: 14) {
                p1Button("Run WebSocket and SSE script", "parity.wsstream.run", prominent: true) { model.run() }
                Spacer()
            }.padding(20)
        }
        .onAppear { model.once { model.setup() } }
    }
}

// ------------------------------------------------------------------------------------------------------ cookies-ats-localnet
final class CookiesATSModel: P1Model {
    private var browser: NWBrowser?
    private var advertiser: NWListener?
    private var found: [String] = []
    private var webView: WKWebView?
    /// A default-configuration session shares HTTPCookieStorage.shared with the process (the cookie jar under test).
    private let session = URLSession(configuration: .default)

    func setup() {
        replace(["ready": true, "cookie_count_at_enter": HTTPCookieStorage.shared.cookies?.filter { $0.name == "paritycookie" }.count ?? 0])
        ParityHTTPFixtureServer.shared.start { _ in }
    }

    private func request(_ path: String, _ done: @escaping (Data?, URLResponse?, Error?) -> Void) {
        ParityHTTPFixtureServer.shared.start { ok in
            guard ok, let url = ParityHTTPFixtureServer.shared.url(path) else { done(nil, nil, NSError(domain: "parity", code: -1)); return }
            self.session.dataTask(with: url, completionHandler: done).resume()
        }
    }

    func setCookie() {
        request("/cookie/set") { _, response, error in
            let names = (HTTPCookieStorage.shared.cookies ?? []).filter { $0.domain.contains("127.0.0.1") }.map(\.name).sorted()
            self.set([
                "set_status": (response as? HTTPURLResponse)?.statusCode ?? -1,
                "set_error": P1.errorString(error),
                "jar_cookie_names": names.joined(separator: ","),
            ])
        }
    }

    func echoCookie() {
        request("/cookie/echo") { data, _, error in
            self.set([
                "echo_cookie_header": data.flatMap { String(data: $0, encoding: .utf8) } ?? "",
                "echo_error": P1.errorString(error),
                "server_with_cookie": ParityHTTPFixtureServer.shared.snapshot()["cookie_echo_with_cookie"] ?? 0,
                "server_without_cookie": ParityHTTPFixtureServer.shared.snapshot()["cookie_echo_without_cookie"] ?? 0,
            ])
        }
    }

    func runATS() {
        func code(_ error: Error?) -> Int { (error as NSError?)?.code ?? 0 }
        guard let blocked = URL(string: "http://ats-blocked.invalid/"), let exception = URL(string: "http://ats-exception.invalid/") else { return }
        self.session.dataTask(with: blocked) { _, _, error in
            self.set(["ats_blocked_error_code": code(error), "ats_blocked_domain": (error as NSError?)?.domain ?? "none"])
            self.session.dataTask(with: exception) { _, _, error in
                self.set(["ats_exception_error_code": code(error), "ats_exception_passed_ats": code(error) != -1022])
            }.resume()
        }.resume()
    }

    func readWebKit() {
        let web = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
        webView = web
        web.configuration.websiteDataStore.httpCookieStore.getAllCookies { cookies in
            self.set(["wk_cookie_names": cookies.map(\.name).sorted().joined(separator: ","), "wk_sees_urlsession_cookie": cookies.contains { $0.name == "paritycookie" }])
            self.webView = nil
        }
    }

    func clearCookies() {
        for cookie in HTTPCookieStorage.shared.cookies ?? [] { HTTPCookieStorage.shared.deleteCookie(cookie) }
        set(["cleared": true])
    }

    func bonjour() {
        browser?.cancel()
        advertiser?.cancel()
        found = []
        do {
            let listener = try NWListener(using: .tcp)
            listener.service = NWListener.Service(name: "parity-bonjour", type: "_paritylab._tcp")
            listener.newConnectionHandler = { $0.cancel() }
            listener.start(queue: .main)
            advertiser = listener
        } catch {
            set(["bonjour_advertise_error": P1.errorString(error)])
        }
        let browser = NWBrowser(for: .bonjour(type: "_paritylab._tcp", domain: nil), using: .tcp)
        browser.browseResultsChangedHandler = { results, _ in
            self.found = results.compactMap { result -> String? in
                if case .service(let name, _, _, _) = result.endpoint { return name }
                return nil
            }.sorted()
        }
        browser.stateUpdateHandler = { state in
            if case .failed(let error) = state { self.set(["bonjour_browse_error": P1.errorString(error)]) }
            if case .waiting(let error) = state { self.set(["bonjour_waiting": P1.errorString(error)]) }
        }
        browser.start(queue: .main)
        self.browser = browser
        P1.after(2.5) {
            self.set(["bonjour_results": self.found.joined(separator: ","), "bonjour_result_count": self.found.count, "bonjour_done": true])
            self.browser?.cancel()
            self.advertiser?.cancel()
        }
    }
}

struct CookiesATSScreen: View {
    @StateObject private var model = CookiesATSModel()
    var body: some View {
        P1Scaffold(receiptID: "parity.cookies.receipt", model: model) {
            VStack(spacing: 10) {
                p1Button("Set cookie", "parity.cookies.set", prominent: true) { model.setCookie() }
                p1Button("Echo cookie header", "parity.cookies.echo") { model.echoCookie() }
                p1Button("Read WebKit cookies", "parity.cookies.webkit") { model.readWebKit() }
                p1Button("ATS plain http", "parity.cookies.ats") { model.runATS() }
                p1Button("Bonjour advertise and browse", "parity.cookies.bonjour") { model.bonjour() }
                p1Button("Clear cookies", "parity.cookies.clear") { model.clearCookies() }
                Spacer()
            }.padding(16)
        }
        .onAppear { model.once { model.setup() } }
    }
}
