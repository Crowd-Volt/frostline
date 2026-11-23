// HardScreens.swift (Lab 4, ParityLab Work Item 1)
// Enrolled Hard probe screens + alert-hit negative-oracle screen:
//   - glass-overlap (HARD): morphing glass pills over deterministic moving stripes + Reduce Transparency fallback
//   - safari-service (HARD): SFSafariViewController over deterministic 127.0.0.1 loopback server (zero external egress)
//   - alert-hit: hosted alert over underlying trap button to catch false hittability
import Network
import SafariServices
import SwiftUI
import UIKit

// ------------------------------------------------------------------------------------------------- glass-overlap (HARD)
struct GlassOverlapScreen: View {
    @State private var stripePhase: CGFloat = 0
    @State private var morphed = false
    @State private var darkBackdrop = false
    @State private var simulateReduceTransparency = false

    var body: some View {
        VStack(spacing: 12) {
            HStack(spacing: 8) {
                Button("Step Stripes") {
                    stripePhase = CGFloat((Int(stripePhase) + 18) % 72)
                }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("parity.glass.step")

                Button(morphed ? "Unmorph" : "Morph") {
                    ParityMotionRecorder.shared.trigger("glass-overlap-01-morph-step")
                    withAnimation(.easeInOut(duration: 0.35)) {
                        morphed.toggle()
                    }
                }
                .buttonStyle(.borderedProminent)
                .accessibilityIdentifier("parity.glass.morph")

                Button(darkBackdrop ? "Light BG" : "Dark BG") {
                    darkBackdrop.toggle()
                }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("parity.glass.backdrop")

                Button(simulateReduceTransparency ? "Glass On" : "Reduce Trans") {
                    simulateReduceTransparency.toggle()
                }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("parity.glass.reduce_transparency")
            }
            .padding(.horizontal, 12)
            .padding(.top, 8)

            ZStack {
                StripeBackdropView(phase: stripePhase, dark: darkBackdrop)
                    .frame(height: 260)
                    .clipShape(RoundedRectangle(cornerRadius: 16))
                    .accessibilityIdentifier("parity.glass.canvas")

                HStack(spacing: morphed ? -18 : 20) {
                    glassPill(title: "Primary Pill", symbol: "sparkles", id: "parity.glass.pill.a", selected: !morphed)
                        .overlay(ParityMotionMarker(checkpoint: "glass-overlap-01-morph-step"))
                    glassPill(title: "Overlap Pill", symbol: "slider.horizontal.3", id: "parity.glass.pill.b", selected: morphed)
                }
                .padding(.horizontal, 16)
            }
            .padding(.horizontal, 16)

            ParityEcho(
                id: "parity.glass.state",
                text: "phase=\(Int(stripePhase))|morphed=\(morphed)|bg=\(darkBackdrop ? "dark" : "light")|rt=\(simulateReduceTransparency || UIAccessibility.isReduceTransparencyEnabled)"
            )
            Spacer()
        }
    }

    @ViewBuilder
    private func glassPill(title: String, symbol: String, id: String, selected: Bool) -> some View {
        let reduced = simulateReduceTransparency || UIAccessibility.isReduceTransparencyEnabled
        let content = HStack(spacing: 6) {
            Image(systemName: symbol)
            Text(title).font(.subheadline.weight(.semibold))
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .foregroundStyle(darkBackdrop && !reduced ? .white : .primary)

        if reduced {
            content
                .background(selected ? Color(UIColor.systemGray4) : Color(UIColor.secondarySystemBackground))
                .clipShape(Capsule())
                .overlay(Capsule().strokeBorder(Color.primary.opacity(0.25), lineWidth: 1))
                .accessibilityIdentifier(id)
        } else if #available(iOS 26.0, *) {
            content
                .glassEffect(.regular, in: .capsule)
                .overlay(Capsule().strokeBorder(selected ? Color.accentColor : Color.white.opacity(0.35), lineWidth: selected ? 1.5 : 0.75))
                .accessibilityIdentifier(id)
        } else {
            content
                .background(.ultraThinMaterial, in: Capsule())
                .overlay(Capsule().strokeBorder(selected ? Color.accentColor : Color.white.opacity(0.35), lineWidth: selected ? 1.5 : 0.75))
                .accessibilityIdentifier(id)
        }
    }
}

private struct StripeBackdropView: View {
    let phase: CGFloat
    let dark: Bool

    var body: some View {
        Canvas { ctx, size in
            let stripeWidth: CGFloat = 18
            let base = dark ? Color(red: 0.08, green: 0.10, blue: 0.14) : Color(red: 0.94, green: 0.95, blue: 0.98)
            let accentA = dark ? Color(red: 0.22, green: 0.45, blue: 0.85) : Color(red: 0.15, green: 0.45, blue: 0.92)
            let accentB = dark ? Color(red: 0.80, green: 0.28, blue: 0.35) : Color(red: 0.90, green: 0.32, blue: 0.22)
            ctx.fill(Path(CGRect(origin: .zero, size: size)), with: .color(base))

            var x = -stripeWidth * 4 + phase
            var idx = 0
            while x < size.width + stripeWidth * 4 {
                let rect = CGRect(x: x, y: 0, width: stripeWidth, height: size.height)
                let color = idx % 2 == 0 ? accentA : accentB
                ctx.fill(Path(rect), with: .color(color.opacity(0.85)))
                x += stripeWidth * 2
                idx += 1
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------ safari-service (HARD)
private final class LoopbackFixtureServer: ObservableObject {
    @Published private(set) var port: UInt16 = 0
    @Published private(set) var requestsServed: Int = 0
    private var listener: NWListener?

    func start() {
        guard listener == nil else { return }
        do {
            let params = NWParameters.tcp
            params.requiredInterfaceType = .loopback
            let l = try NWListener(using: params, on: .any)
            l.stateUpdateHandler = { [weak self] state in
                if case .ready = state, let assigned = l.port?.rawValue {
                    DispatchQueue.main.async { self?.port = assigned }
                }
            }
            l.newConnectionHandler = { [weak self] conn in
                self?.handle(conn)
            }
            l.start(queue: DispatchQueue(label: "dev.frostline.parity.lab.loopback"))
            listener = l
        } catch {
            port = 0
        }
    }

    func stop() {
        listener?.cancel()
        listener = nil
    }

    private func handle(_ conn: NWConnection) {
        conn.start(queue: DispatchQueue(label: "dev.frostline.parity.lab.loopback.conn"))
        conn.receive(minimumIncompleteLength: 1, maximumLength: 4096) { [weak self] data, _, _, _ in
            let req = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
            let isLinked = req.contains("GET /safari-fixture/linked")
            let body: String
            if isLinked {
                body = "<!doctype html><html><head><title>ParityLab Linked</title></head><body><h1>Linked Fixture Page</h1><p id='done'>deterministic-linked-ok</p></body></html>"
            } else {
                body = "<!doctype html><html><head><title>ParityLab Safari</title></head><body><h1>Safari Service Fixture</h1><a id='follow-link' href='/safari-fixture/linked'>Follow Local Link</a></body></html>"
            }
            let bodyData = Data(body.utf8)
            let header = "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: \(bodyData.count)\r\nConnection: close\r\n\r\n"
            var resp = Data(header.utf8)
            resp.append(bodyData)
            if req.hasPrefix("GET /safari-fixture ") || req.hasPrefix("GET /safari-fixture/linked ") {
                DispatchQueue.main.async { self?.requestsServed += 1 }
            }
            conn.send(content: resp, completion: .contentProcessed { _ in
                conn.cancel()
            })
        }
    }
}

private struct SafariViewWrapper: UIViewControllerRepresentable {
    let url: URL
    let onInitialLoad: (Bool) -> Void
    let onFinish: () -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(onInitialLoad: onInitialLoad, onFinish: onFinish)
    }

    func makeUIViewController(context: Context) -> SFSafariViewController {
        let vc = SFSafariViewController(url: url)
        vc.delegate = context.coordinator
        vc.dismissButtonStyle = .close
        return vc
    }

    func updateUIViewController(_ uiViewController: SFSafariViewController, context: Context) {}

    final class Coordinator: NSObject, SFSafariViewControllerDelegate {
        let onInitialLoad: (Bool) -> Void
        let onFinish: () -> Void

        init(onInitialLoad: @escaping (Bool) -> Void, onFinish: @escaping () -> Void) {
            self.onInitialLoad = onInitialLoad
            self.onFinish = onFinish
        }

        func safariViewController(_ controller: SFSafariViewController, didCompleteInitialLoad didLoadSuccessfully: Bool) {
            onInitialLoad(didLoadSuccessfully)
        }

        func safariViewControllerDidFinish(_ controller: SFSafariViewController) {
            onFinish()
        }
    }
}

struct SafariServiceScreen: View {
    @StateObject private var server = LoopbackFixtureServer()
    @State private var presenting = false
    @State private var loaded = false
    @State private var dismissCount = 0

    private var targetURL: URL? {
        if let override = ProcessInfo.processInfo.environment["PARITY_LOOPBACK_URL"],
           let url = URL(string: override),
           url.host == "127.0.0.1" || url.host == "localhost" {
            return url
        }
        guard server.port > 0 else { return nil }
        return URL(string: "http://127.0.0.1:\(server.port)/safari-fixture")
    }

    var body: some View {
        VStack(spacing: 16) {
            Button("Open Loopback Safari") {
                if targetURL != nil {
                    loaded = false
                    presenting = true
                }
            }
            .buttonStyle(.borderedProminent)
            .disabled(targetURL == nil)
            .accessibilityIdentifier("parity.safari.open")

            ParityEcho(
                id: "parity.safari.state",
                text: "listener=\(targetURL != nil)|presenting=\(presenting)|loaded=\(loaded)|served=\(server.requestsServed)"
            )
            ParityEcho(id: "parity.safari.dismiss_count", text: "dismiss=\(dismissCount)")
            Spacer()
        }
        .padding(20)
        .onAppear { server.start() }
        .onDisappear { server.stop() }
        .sheet(isPresented: $presenting) {
            if let url = targetURL {
                SafariViewWrapper(
                    url: url,
                    onInitialLoad: { ok in loaded = ok },
                    onFinish: {
                        presenting = false
                        dismissCount += 1
                    }
                )
            }
        }
    }
}

// ----------------------------------------------------------------------------------------------------------- alert-hit
struct AlertHitScreen: View {
    @State private var showAlert = false
    @State private var underneathTaps = 0
    @State private var result = "none"

    var body: some View {
        VStack(spacing: 24) {
            Button("Show Hosted Alert") {
                showAlert = true
            }
            .buttonStyle(.borderedProminent)
            .accessibilityIdentifier("parity.alert.show")

            ParityEcho(id: "parity.alert.result", text: "result=\(result)")
            ParityEcho(id: "parity.alert.underneath_taps", text: "underneath_taps=\(underneathTaps)")

            Spacer()

            // Positioned below the centered alert platter so an unblocked tap leaks here (negative oracle).
            Button("Underlying Trap Control") {
                underneathTaps += 1
            }
            .buttonStyle(.bordered)
            .frame(maxWidth: .infinity, minHeight: 56)
            .accessibilityIdentifier("parity.alert.underneath")
            .padding(.bottom, 24)
        }
        .padding(20)
        .alert("Parity Hosted Alert", isPresented: $showAlert) {
            Button("Cancel", role: .cancel) { result = "Cancel" }
            Button("Confirm") { result = "Confirm" }
        } message: {
            Text("Underlying controls must not be hittable while this alert is live.")
        }
    }
}
