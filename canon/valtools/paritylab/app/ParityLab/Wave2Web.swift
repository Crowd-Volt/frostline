// Wave2Web.swift (Lab 2, ParityLab Wave 2): web-frame-message, web-reveal.
// Inline HTML only (no external fetch). Base URL is the loopback literal so same-origin rules stay deterministic.
import SwiftUI
import UIKit
import WebKit

private let frameMessageHTML = """
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ParityLab Frame Message</title>
<style>body{font-family:-apple-system,sans-serif;margin:12px}button{font-size:17px;padding:10px 14px}iframe{width:100%;height:96px;border:1px solid #888;margin-top:10px}#out{font:12px monospace}</style>
</head><body>
<h2 id="title">Frame Message</h2>
<button id="ping" type="button" aria-label="Ping Native">Ping Native</button>
<button id="reply" type="button" aria-label="Ask Reply">Ask Reply</button>
<div id="out" aria-label="Web Output">idle</div>
<iframe id="child" title="Child Frame" srcdoc="<!doctype html><body style='font:14px sans-serif'><span id='c'>child ready</span><script>parent.postMessage({from:'child',kind:'frame-ready'},'*');</script></body>"></iframe>
<script>
var pings = 0;
function post(obj) { window.webkit.messageHandlers.parity.postMessage(obj); }
document.getElementById('ping').addEventListener('click', function () {
  pings += 1; post({kind: 'ping', n: pings});
  document.getElementById('out').textContent = 'ping:' + pings;
});
document.getElementById('reply').addEventListener('click', function () {
  window.webkit.messageHandlers.parityReply.postMessage({kind: 'ask', n: 1}).then(function (r) {
    document.getElementById('out').textContent = 'reply:' + r;
    post({kind: 'reply-seen', value: r});
  });
});
window.addEventListener('message', function (e) {
  if (e.data && e.data.from === 'child') { post({kind: 'frame-ready', origin: String(e.origin)}); }
});
window.parityNative = function (value) {
  document.getElementById('out').textContent = 'native:' + value;
  post({kind: 'native-ack', value: value});
  return 'ack:' + value;
};
post({kind: 'loaded', ready: document.readyState});
</script></body></html>
"""

final class FrameMessageCoordinator: NSObject, WKNavigationDelegate, WKScriptMessageHandler, WKScriptMessageHandlerWithReply {
    let store: ParityReceiptStore
    private var received: [String] = []
    private var counts: [String: Int] = [:]
    private var frameReady = false
    private var loaded = false
    private var replies = 0
    private var lastReply = ""
    private var evalResult = ""
    weak var webView: WKWebView?

    init(store: ParityReceiptStore) { self.store = store }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loaded = true
        publish("did_finish")
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any] else {
            received.append("non-dict")
            publish("message")
            return
        }
        let kind = body["kind"] as? String ?? "unknown"
        counts[kind, default: 0] += 1
        received.append(kind)
        if kind == "frame-ready" { frameReady = true }
        publish("message")
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage, replyHandler: @escaping (Any?, String?) -> Void) {
        replies += 1
        lastReply = "pong:\(replies)"
        replyHandler(lastReply, nil)
        publish("reply")
    }

    func nativeRoundTrip() {
        webView?.evaluateJavaScript("window.parityNative('swift')") { [weak self] result, error in
            self?.evalResult = (result as? String) ?? "error:\(error.map { "\(($0 as NSError).code)" } ?? "nil")"
            self?.publish("native_eval")
        }
    }

    func arithmetic() {
        webView?.evaluateJavaScript("1+1") { [weak self] result, _ in
            self?.evalResult = "\(result ?? "nil")"
            self?.publish("arith")
        }
    }

    func publish(_ reason: String) {
        store.merge([
            "reason": reason,
            "loaded": loaded,
            "frame_ready": frameReady,
            "ping_count": counts["ping", default: 0],
            "loaded_msgs": counts["loaded", default: 0],
            "native_ack_count": counts["native-ack", default: 0],
            "reply_seen_count": counts["reply-seen", default: 0],
            "reply_requests": replies,
            "last_reply": lastReply,
            "eval_result": evalResult,
            "sequence": received.suffix(8).joined(separator: ","),
        ])
    }
}

private struct FrameMessageWebView: UIViewRepresentable {
    let coordinator: FrameMessageCoordinator

    func makeCoordinator() -> FrameMessageCoordinator { coordinator }

    func makeUIView(context: Context) -> WKWebView {
        let controller = WKUserContentController()
        controller.add(coordinator, name: "parity")
        controller.addScriptMessageHandler(coordinator, contentWorld: .page, name: "parityReply")
        let config = WKWebViewConfiguration()
        config.userContentController = controller
        let web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = coordinator
        web.accessibilityIdentifier = "parity.webframe.webview"
        coordinator.webView = web
        web.loadHTMLString(frameMessageHTML, baseURL: URL(string: "http://127.0.0.1/"))
        return web
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}
}

struct WebFrameMessageScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @State private var coordinator: FrameMessageCoordinator?

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.webframe.receipt", store: store) {
            VStack(spacing: 6) {
                HStack(spacing: 8) {
                    Button("Native Ping") { coordinator?.nativeRoundTrip() }
                        .buttonStyle(.borderedProminent)
                        .accessibilityIdentifier("parity.webframe.native_ping")
                    Button("Eval 1+1") { coordinator?.arithmetic() }
                        .buttonStyle(.bordered)
                        .accessibilityIdentifier("parity.webframe.eval")
                }
                .padding(.top, 6)
                if let coordinator = coordinator {
                    FrameMessageWebView(coordinator: coordinator)
                } else {
                    Color.clear
                }
            }
        }
        .onAppear {
            if coordinator == nil { coordinator = FrameMessageCoordinator(store: store) }
        }
    }
}

// ------------------------------------------------------------------------------------------------------------- web-reveal
private let revealHTML = """
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ParityLab Reveal</title>
<style>body{font-family:-apple-system,sans-serif;margin:0}.pad{height:900px;background:linear-gradient(#e8f0ff,#ffe8e8);padding:16px}input{font-size:18px;padding:10px;width:80%;margin:12px 0}</style>
</head><body>
<div class="pad"><h2>Reveal Test</h2><p>Scroll target is below the fold.</p></div>
<label for="bottom">Reveal Input</label><br>
<input id="bottom" type="text" aria-label="Reveal Input" autocomplete="off" autocorrect="off" value="">
<div style="height:260px"></div>
<script>
window.parityMeasure = function () {
  var el = document.getElementById('bottom');
  var r = el.getBoundingClientRect();
  var vv = window.visualViewport;
  return JSON.stringify({input_top: Math.round(r.top), input_bottom: Math.round(r.bottom),
    vv_h: Math.round(vv ? vv.height : window.innerHeight), scroll_y: Math.round(window.scrollY),
    focused: document.activeElement === el});
};
</script></body></html>
"""

final class RevealCoordinator: NSObject, WKNavigationDelegate {
    let store: ParityReceiptStore
    weak var webView: WKWebView?
    fileprivate var keyboardShown = false
    fileprivate var keyboardFrame: [Double] = []
    private var loaded = false
    private var observers: [NSObjectProtocol] = []

    init(store: ParityReceiptStore) {
        self.store = store
        super.init()
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: UIResponder.keyboardDidShowNotification, object: nil, queue: .main) { [weak self] note in
            guard let self = self else { return }
            self.keyboardShown = true
            if let frame = note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? CGRect {
                self.keyboardFrame = ParityReceipt.rect(frame)
            }
            self.measure("keyboard_shown")
        })
        observers.append(center.addObserver(forName: UIResponder.keyboardDidHideNotification, object: nil, queue: .main) { [weak self] _ in
            self?.keyboardShown = false
            self?.measure("keyboard_hidden")
        })
    }

    deinit { observers.forEach { NotificationCenter.default.removeObserver($0) } }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loaded = true
        measure("did_finish")
    }

    func measure(_ reason: String) {
        var fields: [String: Any] = [
            "reason": reason,
            "loaded": loaded,
            "keyboard_shown": keyboardShown,
            "keyboard_frame": keyboardFrame,
            "native_scroll_y": ParityReceipt.r(webView?.scrollView.contentOffset.y ?? 0),
        ]
        guard let web = webView, loaded else {
            store.merge(fields)
            return
        }
        web.evaluateJavaScript("window.parityMeasure()") { [weak self] result, _ in
            if let text = result as? String,
               let data = text.data(using: .utf8),
               let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                for (key, value) in json { fields["js_\(key)"] = value }
                let bottom = (json["input_bottom"] as? NSNumber)?.doubleValue ?? .infinity
                let viewport = (json["vv_h"] as? NSNumber)?.doubleValue ?? 0
                fields["input_visible"] = bottom <= viewport && bottom > 0
                // The viewport meta is device-width, so CSS px == points. Compare against the real keyboard top.
                let webTop = Double(web.convert(web.bounds, to: nil).minY)
                let windowBottom = webTop + bottom
                fields["input_window_bottom"] = ParityReceipt.r(windowBottom)
                let keyboardTop = (self?.keyboardFrame.count ?? 0) == 4 ? (self?.keyboardFrame[1] ?? .infinity) : .infinity
                fields["input_above_keyboard"] = (self?.keyboardShown ?? false) ? windowBottom <= keyboardTop : true
            }
            self?.store.merge(fields)
        }
    }
}

private struct RevealWebView: UIViewRepresentable {
    let coordinator: RevealCoordinator

    func makeCoordinator() -> RevealCoordinator { coordinator }

    func makeUIView(context: Context) -> WKWebView {
        let web = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
        web.navigationDelegate = coordinator
        web.accessibilityIdentifier = "parity.webreveal.webview"
        coordinator.webView = web
        web.loadHTMLString(revealHTML, baseURL: URL(string: "http://127.0.0.1/"))
        return web
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}
}

struct WebRevealScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @State private var coordinator: RevealCoordinator?

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.webreveal.receipt", store: store) {
            VStack(spacing: 6) {
                HStack(spacing: 8) {
                    Button("Measure") { coordinator?.measure("measure") }
                        .buttonStyle(.borderedProminent)
                        .accessibilityIdentifier("parity.webreveal.measure")
                    Button("Dismiss KB") {
                        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
                        coordinator?.webView?.endEditing(true)
                    }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.webreveal.dismiss")
                }
                .padding(.top, 6)
                if let coordinator = coordinator {
                    RevealWebView(coordinator: coordinator)
                } else {
                    Color.clear
                }
            }
        }
        .onAppear {
            if coordinator == nil { coordinator = RevealCoordinator(store: store) }
        }
    }
}
