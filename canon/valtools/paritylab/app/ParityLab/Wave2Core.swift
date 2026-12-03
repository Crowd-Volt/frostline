// Wave2Core.swift (Lab 2, ParityLab Wave 2 torture probes)
// Shared plumbing for the Wave 2 screens:
//   - ParityReceiptStore: structured JSON action/state receipt published as ONE accessibility element per probe
//     (identifier `parity.<probe>.receipt`, label = canonical sorted-keys JSON) so every divergence is machine-checkable.
//   - ParityClock / ParityPRNG: pinned clock (manifest fixed_epoch_utc) and pinned seed (manifest prng_seed).
//   - ParityBaseVC / ParityUIKitScreen: host for UIKit screens that must exercise the real UIKit control.
// Zero external egress: nothing here touches a non-loopback address.
import SwiftUI
import UIKit

// MARK: - Pinned clock and seed (mirrors manifest.json fixture_app.pinned_seed)
enum ParityClock {
    /// 2026-01-01T13:05:00Z
    static let fixedEpoch: TimeInterval = 1_767_272_700
    static let pinnedDate = Date(timeIntervalSince1970: fixedEpoch)
    static let seed: UInt64 = 20_261_121
    static let iso = "2026-01-01T13:05:00Z"
}

/// SplitMix64: tiny, fully deterministic, identical on every platform.
struct ParityPRNG {
    private var state: UInt64
    init(seed: UInt64 = ParityClock.seed) { state = seed }
    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }
}

// MARK: - Receipts
enum ParityReceipt {
    /// Canonical JSON: sorted keys, no whitespace. Never throws; an unserializable payload becomes an error receipt.
    static func json(_ fields: [String: Any]) -> String {
        guard JSONSerialization.isValidJSONObject(fields),
              let data = try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys]),
              let text = String(data: data, encoding: .utf8) else {
            return "{\"receipt_error\":\"unserializable\"}"
        }
        return text
    }

    static func r(_ value: CGFloat) -> Double { (Double(value) * 100).rounded() / 100 }
    static func r(_ value: Double) -> Double { (value * 100).rounded() / 100 }

    static func rect(_ rect: CGRect) -> [Double] {
        [r(rect.origin.x), r(rect.origin.y), r(rect.size.width), r(rect.size.height)]
    }

    /// A view's frame in window coordinates, rounded to 0.01 pt.
    static func windowRect(_ view: UIView) -> [Double] {
        rect(view.convert(view.bounds, to: nil))
    }
}

/// Thread-safe receipt sink. All mutation hops to the main queue in call order.
final class ParityReceiptStore: ObservableObject {
    @Published var fields: [String: Any] = [:]

    func merge(_ updates: [String: Any]) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            var next = self.fields
            for (key, value) in updates { next[key] = value }
            self.fields = next
        }
    }

    func reset(_ initial: [String: Any] = [:]) {
        DispatchQueue.main.async { [weak self] in self?.fields = initial }
    }
}

/// One AX element carrying the whole receipt. `expect_receipt` in the steps file reads this label.
struct ParityJSONReceipt: View {
    let id: String
    let fields: [String: Any]

    /// Readers that cap an accessibility label (Frostline's `look --raw` cuts at 240 characters) get the same JSON in
    /// 200-character pieces: `<id>.c0`, `<id>.c1`, ... Concatenate them in order. XCUITest reads the full label instead.
    static let chunkSize = 200

    var body: some View {
        let json = ParityReceipt.json(fields)
        let chars = Array(json)
        let chunks: [String] = chars.count <= Self.chunkSize ? [] : stride(from: 0, to: chars.count, by: Self.chunkSize).map {
            String(chars[$0..<min($0 + Self.chunkSize, chars.count)])
        }
        VStack(spacing: 0) {
            Text(json)
                .font(.system(size: 8, design: .monospaced))
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(json)
                .accessibilityIdentifier(id)
            ForEach(Array(chunks.enumerated()), id: \.offset) { index, piece in
                Color.clear
                    .frame(height: 1)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(piece)
                    .accessibilityIdentifier("\(id).c\(index)")
            }
        }
    }
}

/// Screen scaffold for SwiftUI-only probes: content on top, the receipt pinned underneath.
struct ParityReceiptScaffold<Content: View>: View {
    let receiptID: String
    @ObservedObject var store: ParityReceiptStore
    let content: Content

    init(receiptID: String, store: ParityReceiptStore, @ViewBuilder content: () -> Content) {
        self.receiptID = receiptID
        self.store = store
        self.content = content()
    }

    var body: some View {
        VStack(spacing: 0) {
            content.frame(maxWidth: .infinity, maxHeight: .infinity)
            Divider()
            ParityJSONReceipt(id: receiptID, fields: store.fields)
                .padding(.horizontal, 6)
                .padding(.vertical, 4)
        }
    }
}

// MARK: - UIKit hosting
class ParityBaseVC: UIViewController {
    let store: ParityReceiptStore

    init(store: ParityReceiptStore) {
        self.store = store
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    func publish(_ updates: [String: Any]) { store.merge(updates) }

    func makeButton(_ title: String, id: String, _ handler: @escaping () -> Void) -> UIButton {
        var configuration = UIButton.Configuration.bordered()
        configuration.title = title
        configuration.buttonSize = .small
        let button = UIButton(configuration: configuration, primaryAction: UIAction { _ in handler() })
        button.accessibilityIdentifier = id
        return button
    }

    func makeButtonRow(_ buttons: [UIButton]) -> UIStackView {
        let row = UIStackView(arrangedSubviews: buttons)
        row.axis = .horizontal
        row.spacing = 6
        row.distribution = .fillProportionally
        row.translatesAutoresizingMaskIntoConstraints = false
        return row
    }
}

struct ParityVCRepresentable: UIViewControllerRepresentable {
    let make: () -> UIViewController
    func makeUIViewController(context: Context) -> UIViewController { make() }
    func updateUIViewController(_ uiViewController: UIViewController, context: Context) {}
}

/// UIKit probe with the receipt underneath it. `make` receives the store the receipt label observes.
struct ParityUIKitScreen: View {
    let receiptID: String
    let initial: [String: Any]
    let make: (ParityReceiptStore) -> UIViewController
    @StateObject private var store = ParityReceiptStore()

    init(receiptID: String, initial: [String: Any] = [:], make: @escaping (ParityReceiptStore) -> UIViewController) {
        self.receiptID = receiptID
        self.initial = initial
        self.make = make
    }

    var body: some View {
        ParityReceiptScaffold(receiptID: receiptID, store: store) {
            ParityVCRepresentable { make(store) }
        }
        .onAppear { if store.fields.isEmpty { store.merge(initial) } }
    }
}

// MARK: - Scratch storage, reset on every route entry
enum ParityScratch {
    static func directory(_ probe: String) -> URL {
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        return base.appendingPathComponent("paritylab", isDirectory: true).appendingPathComponent(probe, isDirectory: true)
    }

    @discardableResult
    static func fresh(_ probe: String) -> URL {
        let dir = directory(probe)
        try? FileManager.default.removeItem(at: dir)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }
}

// MARK: - Deep-link center (filled by ParityLabApp's onOpenURL)
final class ParityDeepLinkCenter: ObservableObject {
    static let shared = ParityDeepLinkCenter()
    @Published private(set) var events: [[String: Any]] = []

    func record(_ url: URL, source: String) {
        var query: [String: String] = [:]
        if let comps = URLComponents(url: url, resolvingAgainstBaseURL: false) {
            for item in comps.queryItems ?? [] { query[item.name] = item.value ?? "" }
        }
        let event: [String: Any] = [
            "scheme": url.scheme ?? "",
            "host": url.host ?? "",
            "path": url.path,
            "query": query,
            "source": source,
        ]
        DispatchQueue.main.async { self.events.append(event) }
    }

    func clear() { DispatchQueue.main.async { self.events = [] } }
}
