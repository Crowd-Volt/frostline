// PilotScreens.swift (Lab 4, ParityLab Work Item 1)
// Deterministic pilot screens: stack-wrap, keyboard-traits, landscape-hit, spring-curves, tabs, web-landmarks.
import SwiftUI
import UIKit
import WebKit

// ---------------------------------------------------------------------------------------------------------- stack-wrap
private struct UIKitLabelStackView: UIViewRepresentable {
    let text: String

    func makeUIView(context: Context) -> UIStackView {
        let stack = UIStackView()
        stack.axis = .vertical
        stack.spacing = 4
        stack.alignment = .fill
        for idx in 0..<4 {
            let label = UILabel()
            label.numberOfLines = 2
            label.lineBreakMode = .byTruncatingTail
            label.font = UIFont.preferredFont(forTextStyle: idx == 0 ? .headline : .subheadline)
            label.accessibilityIdentifier = "parity.stackwrap.uikit.\(idx)"
            stack.addArrangedSubview(label)
        }
        return stack
    }

    func sizeThatFits(_ proposal: ProposedViewSize, uiView: UIStackView, context: Context) -> CGSize? {
        guard let width = proposal.width, width.isFinite, width > 0 else { return nil }
        return uiView.systemLayoutSizeFitting(
            CGSize(width: width, height: 0),
            withHorizontalFittingPriority: .required,
            verticalFittingPriority: .fittingSizeLevel
        )
    }

    func updateUIView(_ uiView: UIStackView, context: Context) {
        for (idx, view) in uiView.arrangedSubviews.enumerated() {
            if let label = view as? UILabel {
                label.text = "UIKit[\(idx)] \(text)"
            }
        }
    }
}

struct StackWrapScreen: View {
    @State private var longMode = false
    private let shortText = "Compact title line"
    private let longText = "Deterministic mixed UIKit and SwiftUI wrapping benchmark for sub-point baseline drift at native scale across multiple lines"

    var body: some View {
        let active = longMode ? longText : shortText
        let bodyFont = UIFont.preferredFont(forTextStyle: .body)
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Button(longMode ? "Use Short Text" : "Use Long Text") {
                    longMode.toggle()
                }
                .buttonStyle(.borderedProminent)
                .accessibilityIdentifier("parity.stackwrap.toggle")

                UIKitLabelStackView(text: active)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                    .background(Color(UIColor.tertiarySystemBackground))
                    .clipShape(RoundedRectangle(cornerRadius: 8))

                VStack(alignment: .leading, spacing: 4) {
                    ForEach(0..<4, id: \.self) { idx in
                        Text("SwiftUI[\(idx)] \(active)")
                            .font(idx == 0 ? .headline : .subheadline)
                            .lineLimit(2)
                            .truncationMode(.tail)
                            .accessibilityIdentifier("parity.stackwrap.swiftui.\(idx)")
                    }
                }
                .padding(10)
                .background(Color(UIColor.secondarySystemBackground))
                .clipShape(RoundedRectangle(cornerRadius: 8))

                ParityEcho(
                    id: "parity.stackwrap.metrics",
                    text: String(
                        format: "mode=%@|scale=%.2f|body_lh=%.3f",
                        longMode ? "long" : "short",
                        Double(UIScreen.main.scale),
                        Double(bodyFont.lineHeight)
                    )
                )
            }
            .padding(16)
        }
    }
}

// ----------------------------------------------------------------------------------------------------- keyboard-traits
struct KeyboardTraitsScreen: View {
    @State private var name = ""
    @State private var number = ""
    @State private var email = ""
    @State private var decimal = ""
    @State private var url = ""
    @State private var secret = ""

    var body: some View {
        Form {
            Section("Traits") {
                TextField("Name", text: $name)
                    .autocorrectionDisabled()
                    .accessibilityIdentifier("parity.kb.name")
                TextField("Number", text: $number)
                    .keyboardType(.numberPad)
                    .accessibilityIdentifier("parity.kb.number")
                TextField("Email", text: $email)
                    .keyboardType(.emailAddress)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .accessibilityIdentifier("parity.kb.email")
                TextField("Decimal", text: $decimal)
                    .keyboardType(.decimalPad)
                    .accessibilityIdentifier("parity.kb.decimal")
                TextField("URL", text: $url)
                    .keyboardType(.URL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .accessibilityIdentifier("parity.kb.url")
                SecureField("Secret", text: $secret)
                    .accessibilityIdentifier("parity.kb.secret")
            }
            Section("Echo") {
                ParityEcho(
                    id: "parity.kb.echo",
                    text: "echo=\(name)|\(number)|\(email)|\(decimal)|\(url)|secret=\(secret.count)"
                )
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------------- landscape-hit
struct LandscapeHitScreen: View {
    @State private var leadingTaps = 0
    @State private var trailingTaps = 0
    @State private var bottomTaps = 0
    @State private var envSummary = ""

    var body: some View {
        GeometryReader { geo in
            VStack(spacing: 12) {
                HStack {
                    Button("Leading Edge") { leadingTaps += 1 }
                        .buttonStyle(.borderedProminent)
                        .accessibilityIdentifier("parity.landscape.target.leading")
                    Spacer()
                    Button("Trailing Edge") { trailingTaps += 1 }
                        .buttonStyle(.borderedProminent)
                        .accessibilityIdentifier("parity.landscape.target.trailing")
                }
                .padding(.horizontal, 4)

                Spacer()

                ParityEcho(
                    id: "parity.landscape.env",
                    text: envSummary.isEmpty ? currentEnv(geo: geo) : envSummary
                )
                ParityEcho(
                    id: "parity.landscape.receipt",
                    text: "hits=L\(leadingTaps)|T\(trailingTaps)|B\(bottomTaps)"
                )

                Spacer()

                Button("Bottom Safe Target") { bottomTaps += 1 }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.landscape.target.bottom")
                    .padding(.bottom, 4)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .onAppear { envSummary = currentEnv(geo: geo) }
            .onChange(of: geo.size) { _, _ in envSummary = currentEnv(geo: geo) }
        }
    }

    private func currentEnv(geo: GeometryProxy) -> String {
        let screen = UIScreen.main
        let scene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first
        let ins = scene?.windows.first?.safeAreaInsets ?? .zero
        return String(
            format: "ori=%d|scale=%.1f|view=%.1fx%.1f|safe=%.1f,%.1f,%.1f,%.1f",
            scene?.interfaceOrientation.rawValue ?? -1,
            Double(screen.scale),
            Double(geo.size.width),
            Double(geo.size.height),
            Double(ins.top),
            Double(ins.left),
            Double(ins.bottom),
            Double(ins.right)
        )
    }
}

// ------------------------------------------------------------------------------------------------------- spring-curves
struct SpringCurvesScreen: View {
    @State private var moved = false
    @State private var toggleCount = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            RoundedRectangle(cornerRadius: 12)
                .fill(Color.blue)
                .frame(width: 72, height: 72)
                .overlay(ParityMotionMarker(checkpoint: "spring-curves-01-animate"))
                .offset(x: moved ? 200 : 0)
                .animation(.spring(response: 0.4, dampingFraction: 0.6), value: moved)
                .accessibilityElement()
                .accessibilityLabel("Spring Box")
                .accessibilityIdentifier("parity.motion.spring")

            RoundedRectangle(cornerRadius: 12)
                .fill(Color.green)
                .frame(width: 72, height: 72)
                .offset(x: moved ? 200 : 0)
                .animation(.easeInOut(duration: 0.5), value: moved)
                .accessibilityElement()
                .accessibilityLabel("Ease Box")
                .accessibilityIdentifier("parity.motion.ease")

            RoundedRectangle(cornerRadius: 12)
                .fill(Color.orange)
                .frame(width: 72, height: 72)
                .opacity(moved ? 0.2 : 1.0)
                .animation(.linear(duration: 0.3), value: moved)
                .accessibilityElement()
                .accessibilityLabel("Fade Box")
                .accessibilityIdentifier("parity.motion.fade")

            HStack(spacing: 12) {
                Button("Animate") {
                    ParityMotionRecorder.shared.trigger("spring-curves-01-animate")
                    moved.toggle()
                    toggleCount += 1
                }
                .buttonStyle(.borderedProminent)
                .accessibilityIdentifier("parity.motion.trigger")

                ParityEcho(id: "parity.motion.state", text: "moved=\(moved)|count=\(toggleCount)")
            }
            Spacer()
        }
        .padding(20)
    }
}

// ---------------------------------------------------------------------------------------------------------------- tabs
struct TabsScreen: View {
    enum TabID: String {
        case feed, inbox, prefs
    }

    @State private var selection: TabID = .feed
    @State private var switchCount = 0

    var body: some View {
        VStack(spacing: 0) {
            ParityEcho(
                id: "parity.tabs.echo",
                text: "tab=\(selection.rawValue)|switches=\(switchCount)|badges=inbox:3,prefs:1"
            )
            .padding(8)

            TabView(selection: $selection) {
                VStack(spacing: 12) {
                    Text("Feed Pane").font(.title2).accessibilityIdentifier("parity.tabs.content.feed")
                    Text("Deterministic tab 1 content").font(.subheadline)
                }
                .tabItem {
                    Label("Feed", systemImage: "house.fill")
                        .accessibilityIdentifier("parity.tabs.item.feed")
                }
                .tag(TabID.feed)

                VStack(spacing: 12) {
                    Text("Inbox Pane").font(.title2).accessibilityIdentifier("parity.tabs.content.inbox")
                    Text("3 deterministic notifications").font(.subheadline)
                }
                .badge("3")
                .tabItem {
                    Label("Inbox", systemImage: "bell.fill")
                        .accessibilityIdentifier("parity.tabs.item.inbox")
                }
                .tag(TabID.inbox)

                VStack(spacing: 12) {
                    Text("Prefs Pane").font(.title2).accessibilityIdentifier("parity.tabs.content.prefs")
                    Text("1 pending setting").font(.subheadline)
                }
                .badge("1")
                .tabItem {
                    Label("Prefs", systemImage: "gearshape.fill")
                        .accessibilityIdentifier("parity.tabs.item.prefs")
                }
                .tag(TabID.prefs)
            }
            .onChange(of: selection) { _, _ in switchCount += 1 }
        }
    }
}

// ------------------------------------------------------------------------------------------------------- web-landmarks
private let fallbackLandmarksHTML = """
<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ParityLab Landmarks</title>
<style>body{font-family:-apple-system,sans-serif;margin:12px;background:#fff;color:#111}header,nav,main,aside,footer{padding:8px;margin-bottom:8px;border:1px solid #ccc;border-radius:6px}button{padding:8px 12px;font-size:15px}</style>
</head>
<body>
<header role="banner"><h1>ParityLab Web</h1></header>
<nav role="navigation" aria-label="Primary"><a href="#section-1" id="nav-link-1">Jump to Main</a></nav>
<main role="main" id="section-1">
  <h2>Landmark Controls</h2>
  <label for="search-box">Search</label>
  <input id="search-box" type="search" value="frostline" aria-label="Search Field">
  <label><input id="agree-box" type="checkbox" checked> Deterministic Mode</label>
  <button id="web-ping" type="button" onclick="window.webkit&&window.webkit.messageHandlers.parityBridge.postMessage('ping-clicked')">Ping Bridge</button>
</main>
<aside role="complementary"><p>Offline fixture notice</p></aside>
<footer role="contentinfo"><p>ParityLab v1 Offline</p></footer>
</body>
</html>
"""

private struct LandmarksWebView: UIViewRepresentable {
    @Binding var status: String

    func makeCoordinator() -> Coordinator {
        Coordinator(status: $status)
    }

    func makeUIView(context: Context) -> WKWebView {
        let contentController = WKUserContentController()
        contentController.add(context.coordinator, name: "parityBridge")
        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = context.coordinator
        webView.accessibilityIdentifier = "parity.web.webview"

        if let url = Bundle.main.url(forResource: "landmarks", withExtension: "html"),
           let html = try? String(contentsOf: url, encoding: .utf8) {
            webView.loadHTMLString(html, baseURL: url.deletingLastPathComponent())
        } else {
            webView.loadHTMLString(fallbackLandmarksHTML, baseURL: nil)
        }
        return webView
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}

    final class Coordinator: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
        @Binding var status: String

        init(status: Binding<String>) {
            _status = status
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            status = "loaded:landmarks"
        }

        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            status = "msg:\(message.body)"
        }
    }
}

struct WebLandmarksScreen: View {
    @State private var status = "loading"

    var body: some View {
        VStack(spacing: 8) {
            ParityEcho(id: "parity.web.status", text: "web=\(status)")
                .padding(.top, 8)
            LandmarksWebView(status: $status)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}
