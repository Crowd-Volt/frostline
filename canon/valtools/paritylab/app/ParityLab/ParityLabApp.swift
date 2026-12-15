// ParityLabApp.swift (Lab 4, ParityLab Work Item 1)
// Single routed SwiftUI/UIKit fixture app navigable by stable AX IDs.
// Zero external network egress, bundled assets, pinned deterministic state, and in-process reset.
import SwiftUI
import UIKit

enum ProbeRoute: String, CaseIterable, Identifiable {
    case stackWrap = "stack-wrap"
    case tabs = "tabs"
    case glassOverlap = "glass-overlap"
    case keyboardTraits = "keyboard-traits"
    case alertHit = "alert-hit"
    case springCurves = "spring-curves"
    case webLandmarks = "web-landmarks"
    case safariService = "safari-service"
    case landscapeHit = "landscape-hit"
    // Wave 2 torture probes (Lab 2, t168).
    case tableFooter = "table-footer"
    case glassToolbar = "glass-toolbar"
    case correction = "correction"
    case secureField = "secure-field"
    case imeComposition = "ime-composition"
    case sheetDetent = "sheet-detent"
    case popoverDismiss = "popover-dismiss"
    case tccRoundtrip = "tcc-roundtrip"
    case pushPop = "push-pop"
    case reducedMotion = "reduced-motion"
    case interactiveCancel = "interactive-cancel"
    case dragCoast = "drag-coast"
    case bounceInset = "bounce-inset"
    case nestedPan = "nested-pan"
    case scrollUnderLoad = "scroll-under-load"
    case webFrameMessage = "web-frame-message"
    case webReveal = "web-reveal"
    case nwLoopback = "nw-loopback"
    case tlsTrust = "tls-trust"
    case coredataMigrate = "coredata-migrate"
    case fileAtomic = "file-atomic"
    case keychain = "keychain"
    case pasteboard = "pasteboard"
    case deepLink = "deep-link"
    case axOrder = "ax-order"
    case axAction = "ax-action"
    case dynamicType = "dynamic-type"
    // Wave 3 P0 probes (ParityLab Wave 3).
    case bgFgRoundtrip = "bg-fg-roundtrip"
    case memoryWarning = "memory-warning"
    case restore = "restore"
    case urlOpenColdWarmFg = "url-open-cold-warm-fg"
    case geoLiveResize = "geo-live-resize"
    case geoSizeClassFlip = "geo-size-class-flip"
    case geoSafeAreaLive = "geo-safe-area-live"
    case geoStateKeeping = "geo-state-keeping"
    case urlReplay = "url-replay"
    case bgUrlDownload = "bg-url-download"
    case shareSheet = "share-sheet"
    case notifLocalRoundtrip = "notif-local-roundtrip"
    case imageSymbolFontFidelity = "image-symbol-font-fidelity"
    case scrollIndicatorRefresh = "scroll-indicator-refresh"
    case metalCapabilities = "metal-capabilities"
    case engineSdkSmoke = "engine-sdk-smoke"
    // Wave 3 P1 probes (ParityLab Wave 3 P1), implemented in the Wave3P1*.swift files.
    case bgTaskWindow = "bg-task-window"
    case geoPostureLayout = "geo-posture-layout"
    case websocketStream = "websocket-stream"
    case cookiesAtsLocalnet = "cookies-ats-localnet"
    case audioSessionRoute = "audio-session-route"
    case videoScrub = "video-scrub"
    case playerFullscreenPipCaptions = "player-fullscreen-pip-captions"
    case photoPicker = "photo-picker"
    case documentPicker = "document-picker"
    case contextEditMenu = "context-edit-menu"
    case notifRemoteSim = "notif-remote-sim"
    case locationSim = "location-sim"
    case mapProjectionAnnotation = "map-projection-annotation"
    case localAuthBiometry = "local-auth-biometry"
    case keychainGroupsExtension = "keychain-groups-extension"
    case textkitBidiLayout = "textkit-bidi-layout"
    case rtlMirroring = "rtl-mirroring"
    case materialsVibrancy = "materials-vibrancy"
    case multitouchGestures = "multitouch-gestures"
    case listEditingDnd = "list-editing-dnd"
    case keyboardAvoidanceHw = "keyboard-avoidance-hw"
    // Review fixtures (bet3): states a reviewer flips through; reached by deep link, not on the home catalog.
    case reviewStates = "review-states"

    var id: String { rawValue }
    var routeAXID: String { "parity.route.\(rawValue)" }
    /// Wave 2 torture probes live in the Wave2*.swift files.
    var isWave2: Bool {
        switch self {
        case .stackWrap, .tabs, .glassOverlap, .keyboardTraits, .alertHit, .springCurves, .webLandmarks, .safariService, .landscapeHit, .reviewStates:
            return false
        default:
            return !isWave3 && !isWave3P1
        }
    }

    /// Wave 3 P0 probes live in the Wave3*.swift files.
    var isWave3: Bool {
        switch self {
        case .bgFgRoundtrip, .memoryWarning, .restore, .urlOpenColdWarmFg, .geoLiveResize, .geoSizeClassFlip, .geoSafeAreaLive,
             .geoStateKeeping, .urlReplay, .bgUrlDownload, .shareSheet, .notifLocalRoundtrip, .imageSymbolFontFidelity,
             .scrollIndicatorRefresh, .metalCapabilities, .engineSdkSmoke:
            return true
        default:
            return false
        }
    }

    /// Wave 3 P1 probes live in the Wave3P1*.swift files.
    var isWave3P1: Bool {
        switch self {
        case .bgTaskWindow, .geoPostureLayout, .websocketStream, .cookiesAtsLocalnet, .audioSessionRoute, .videoScrub, .playerFullscreenPipCaptions, .photoPicker, .documentPicker, .contextEditMenu, .notifRemoteSim, .locationSim, .mapProjectionAnnotation, .localAuthBiometry, .keychainGroupsExtension, .textkitBidiLayout, .rtlMirroring, .materialsVibrancy, .multitouchGestures, .listEditingDnd, .keyboardAvoidanceHw:
            return true
        default:
            return false
        }
    }

    var isHard: Bool {
        switch self {
        case .glassOverlap, .safariService: return true
        default: return false
        }
    }

    var displayTitle: String {
        switch self {
        case .stackWrap: return "Stack Wrap"
        case .tabs: return "Tabs"
        case .glassOverlap: return "Glass Overlap (Hard)"
        case .keyboardTraits: return "Keyboard Traits"
        case .alertHit: return "Alert Hit"
        case .springCurves: return "Spring Curves"
        case .webLandmarks: return "Web Landmarks"
        case .safariService: return "Safari Service (Hard)"
        case .landscapeHit: return "Landscape Hit"
        case .tableFooter: return "Table Footer"
        case .glassToolbar: return "Glass Toolbar"
        case .correction: return "Correction"
        case .secureField: return "Secure Field"
        case .imeComposition: return "IME Composition"
        case .sheetDetent: return "Sheet Detent"
        case .popoverDismiss: return "Popover Dismiss"
        case .tccRoundtrip: return "TCC Roundtrip"
        case .pushPop: return "Push Pop"
        case .reducedMotion: return "Reduced Motion"
        case .interactiveCancel: return "Interactive Cancel"
        case .dragCoast: return "Drag Coast"
        case .bounceInset: return "Bounce Inset"
        case .nestedPan: return "Nested Pan"
        case .scrollUnderLoad: return "Scroll Under Load"
        case .webFrameMessage: return "Web Frame Message"
        case .webReveal: return "Web Reveal"
        case .nwLoopback: return "NW Loopback"
        case .tlsTrust: return "TLS Trust"
        case .coredataMigrate: return "CoreData Migrate"
        case .fileAtomic: return "File Atomic"
        case .keychain: return "Keychain"
        case .pasteboard: return "Pasteboard"
        case .deepLink: return "Deep Link"
        case .axOrder: return "AX Order"
        case .axAction: return "AX Action"
        case .dynamicType: return "Dynamic Type"
        case .bgFgRoundtrip: return "BG FG Roundtrip"
        case .memoryWarning: return "Memory Warning"
        case .restore: return "Restore"
        case .urlOpenColdWarmFg: return "URL Open Cold Warm FG"
        case .geoLiveResize: return "Geo Live Resize"
        case .geoSizeClassFlip: return "Geo Size Class Flip"
        case .geoSafeAreaLive: return "Geo Safe Area Live"
        case .geoStateKeeping: return "Geo State Keeping"
        case .urlReplay: return "URL Replay"
        case .bgUrlDownload: return "BG URL Download"
        case .shareSheet: return "Share Sheet"
        case .notifLocalRoundtrip: return "Notif Local Roundtrip"
        case .imageSymbolFontFidelity: return "Image Symbol Font Fidelity"
        case .scrollIndicatorRefresh: return "Scroll Indicator Refresh"
        case .metalCapabilities: return "Metal Capabilities"
        case .engineSdkSmoke: return "Engine SDK Smoke"
        case .bgTaskWindow: return "BG Task Window"
        case .geoPostureLayout: return "Geo Posture Layout"
        case .websocketStream: return "WebSocket Stream"
        case .cookiesAtsLocalnet: return "Cookies ATS Localnet"
        case .audioSessionRoute: return "Audio Session Route"
        case .videoScrub: return "Video Scrub"
        case .playerFullscreenPipCaptions: return "Player PiP Captions"
        case .photoPicker: return "Photo Picker"
        case .documentPicker: return "Document Picker"
        case .contextEditMenu: return "Context Edit Menu"
        case .notifRemoteSim: return "Notif Remote Sim"
        case .locationSim: return "Location Sim"
        case .mapProjectionAnnotation: return "Map Projection Annotation"
        case .localAuthBiometry: return "Local Auth Biometry"
        case .keychainGroupsExtension: return "Keychain Groups Extension"
        case .textkitBidiLayout: return "TextKit Bidi Layout"
        case .rtlMirroring: return "RTL Mirroring"
        case .materialsVibrancy: return "Materials Vibrancy"
        case .multitouchGestures: return "Multitouch Gestures"
        case .listEditingDnd: return "List Editing DnD"
        case .keyboardAvoidanceHw: return "Keyboard Avoidance HW"
        case .reviewStates: return "Review States"
        }
    }
}

final class ParityRouter: ObservableObject {
    @Published var activeRoute: ProbeRoute?
    @Published var resetGeneration: Int = 0

    init() {
        let env = ProcessInfo.processInfo.environment
        if let raw = env["PARITY_ROUTE"] ?? env["PARITY_SCREEN"],
           let initial = ProbeRoute(rawValue: raw) {
            self.activeRoute = initial
        } else {
            self.activeRoute = nil
        }
    }

    func navigate(to route: ProbeRoute) {
        resetGeneration += 1
        activeRoute = route
    }

    func goHome() {
        activeRoute = nil
    }

    func resetCurrent() {
        resetGeneration += 1
    }
}

@main
struct ParityLabApp: App {
    @StateObject private var router = ParityRouter()
    @UIApplicationDelegateAdaptor(ParityAppDelegate.self) private var appDelegate

    var body: some Scene {
        WindowGroup {
            ParityRootView()
                .environmentObject(router)
                .onOpenURL { url in
                    ParityDeepLinkCenter.shared.record(url, source: "onOpenURL")
                    ParityURLHub.shared.record("onOpenURL", url: url)
                    if url.host == "route", let raw = url.pathComponents.dropFirst().first, let route = ProbeRoute(rawValue: raw) {
                        router.navigate(to: route)
                    }
                }
        }
    }
}

struct ParityEcho: View {
    let id: String
    let text: String

    var body: some View {
        Text(text)
            .font(.system(size: 12, design: .monospaced))
            .lineLimit(3)
            .accessibilityIdentifier(id)
    }
}

struct ParityRootView: View {
    @EnvironmentObject private var router: ParityRouter

    var body: some View {
        if let route = router.activeRoute {
            VStack(spacing: 0) {
                HStack(spacing: 12) {
                    Button("Home") { router.goHome() }
                        .buttonStyle(.bordered)
                        .accessibilityIdentifier("parity.nav.home")
                    Button("Reset") { router.resetCurrent() }
                        .buttonStyle(.bordered)
                        .accessibilityIdentifier("parity.nav.reset")
                    Spacer()
                    ParityEcho(id: "parity.route.current", text: "route=\(route.rawValue)#\(router.resetGeneration)")
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(Color(UIColor.secondarySystemBackground))

                Divider()

                routeDestination(route)
                    .id("\(route.rawValue)-\(router.resetGeneration)")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        } else {
            ParityCatalogHomeView()
        }
    }

    @ViewBuilder
    private func routeDestination(_ route: ProbeRoute) -> some View {
        switch route {
        case .stackWrap:
            StackWrapScreen()
        case .tabs:
            TabsScreen()
        case .glassOverlap:
            GlassOverlapScreen()
        case .keyboardTraits:
            KeyboardTraitsScreen()
        case .alertHit:
            AlertHitScreen()
        case .springCurves:
            SpringCurvesScreen()
        case .webLandmarks:
            WebLandmarksScreen()
        case .safariService:
            SafariServiceScreen()
        case .landscapeHit:
            LandscapeHitScreen()
        case .tableFooter:
            TableFooterScreen()
        case .glassToolbar:
            GlassToolbarScreen()
        case .correction:
            CorrectionScreen()
        case .secureField:
            SecureFieldScreen()
        case .imeComposition:
            IMECompositionScreen()
        case .sheetDetent:
            SheetDetentScreen()
        case .popoverDismiss:
            PopoverDismissScreen()
        case .tccRoundtrip:
            TCCRoundtripScreen()
        case .pushPop:
            PushPopScreen()
        case .reducedMotion:
            ReducedMotionScreen()
        case .interactiveCancel:
            InteractiveCancelScreen()
        case .dragCoast:
            DragCoastScreen()
        case .bounceInset:
            BounceInsetScreen()
        case .nestedPan:
            NestedPanScreen()
        case .scrollUnderLoad:
            ScrollUnderLoadScreen()
        case .webFrameMessage:
            WebFrameMessageScreen()
        case .webReveal:
            WebRevealScreen()
        case .nwLoopback:
            NWLoopbackScreen()
        case .tlsTrust:
            TLSTrustScreen()
        case .coredataMigrate:
            CoreDataMigrateScreen()
        case .fileAtomic:
            FileAtomicScreen()
        case .keychain:
            KeychainScreen()
        case .pasteboard:
            PasteboardScreen()
        case .deepLink:
            DeepLinkScreen()
        case .axOrder:
            AXOrderScreen()
        case .axAction:
            AXActionScreen()
        case .dynamicType:
            DynamicTypeScreen()
        case .bgFgRoundtrip:
            BGFGScreen()
        case .memoryWarning:
            MemoryWarningScreen()
        case .restore:
            RestoreScreen()
        case .urlOpenColdWarmFg:
            URLOpenScreen()
        case .geoLiveResize:
            GeoLiveResizeScreen()
        case .geoSizeClassFlip:
            GeoSizeClassFlipScreen()
        case .geoSafeAreaLive:
            GeoSafeAreaScreen()
        case .geoStateKeeping:
            GeoStateScreen()
        case .urlReplay:
            URLReplayScreen()
        case .bgUrlDownload:
            BGURLScreen()
        case .shareSheet:
            ShareSheetScreen()
        case .notifLocalRoundtrip:
            NotifScreen()
        case .imageSymbolFontFidelity:
            FidelityScreen()
        case .scrollIndicatorRefresh:
            ScrollIndicatorScreen()
        case .metalCapabilities:
            MetalCapabilitiesScreen()
        case .engineSdkSmoke:
            EngineSmokeScreen()
        case .bgTaskWindow:
            BGTaskScreen()
        case .geoPostureLayout:
            GeoPostureScreen()
        case .websocketStream:
            WebSocketStreamScreen()
        case .cookiesAtsLocalnet:
            CookiesATSScreen()
        case .audioSessionRoute:
            AudioSessionScreen()
        case .videoScrub:
            VideoScrubScreen()
        case .playerFullscreenPipCaptions:
            PlayerPipScreen()
        case .photoPicker:
            PhotoPickerScreen()
        case .documentPicker:
            DocPickerScreen()
        case .contextEditMenu:
            ContextMenuScreen()
        case .notifRemoteSim:
            NotifRemoteScreen()
        case .locationSim:
            LocationSimScreen()
        case .mapProjectionAnnotation:
            MapProjectionScreen()
        case .localAuthBiometry:
            LocalAuthScreen()
        case .keychainGroupsExtension:
            KeyGroupsScreen()
        case .textkitBidiLayout:
            TextKitScreen()
        case .rtlMirroring:
            RTLMirrorScreen()
        case .materialsVibrancy:
            MaterialsScreen()
        case .multitouchGestures:
            MultitouchScreen()
        case .listEditingDnd:
            ListEditScreen()
        case .keyboardAvoidanceHw:
            KeyboardAvoidScreen()
        case .reviewStates:
            ReviewStatesScreen()
        }
    }
}

struct ParityCatalogHomeView: View {
    @EnvironmentObject private var router: ParityRouter

    var body: some View {
        // A compact non-lazy grid keeps every route hittable on one screen (no scrolling to find a probe).
        ScrollView {
            VStack(alignment: .leading, spacing: 6) {
                ParityEcho(
                    id: "parity.home.seed",
                    text: "tz=\(TimeZone.current.identifier)|locale=\(Locale.current.identifier)|scale=\(String(format: "%.1f", Double(UIScreen.main.scale)))"
                )
                Text("Pilot v1 Probes").font(.caption.bold())
                grid(ProbeRoute.allCases.filter { !$0.isWave2 && !$0.isWave3 && !$0.isWave3P1 && $0 != .reviewStates })
                Text("Wave 2 Torture Probes").font(.caption.bold())
                grid(ProbeRoute.allCases.filter { $0.isWave2 })
                Text("Wave 3 P0 Probes").font(.caption.bold())
                grid(ProbeRoute.allCases.filter { $0.isWave3 })
                Text("Wave 3 P1 Probes").font(.caption.bold())
                grid(ProbeRoute.allCases.filter { $0.isWave3P1 })
            }
            .padding(8)
        }
        .accessibilityIdentifier("parity.home.catalog")
    }

    private func grid(_ routes: [ProbeRoute]) -> some View {
        let rows: [[ProbeRoute]] = stride(from: 0, to: routes.count, by: 3).map { start in
            Array(routes[start..<min(start + 3, routes.count)])
        }
        return VStack(spacing: 6) {
            ForEach(rows.indices, id: \.self) { rowIndex in
                HStack(spacing: 6) {
                    ForEach(rows[rowIndex]) { route in
                        Button {
                            router.navigate(to: route)
                        } label: {
                            Text(route.displayTitle)
                                .font(.caption2)
                                .lineLimit(2)
                                .multilineTextAlignment(.center)
                                .frame(maxWidth: .infinity, minHeight: 36)
                        }
                        .buttonStyle(.bordered)
                        .tint(route.isHard ? .orange : .accentColor)
                        .accessibilityIdentifier(route.routeAXID)
                    }
                    if rows[rowIndex].count < 3 {
                        ForEach(0..<(3 - rows[rowIndex].count), id: \.self) { _ in Color.clear.frame(maxWidth: .infinity, minHeight: 36) }
                    }
                }
            }
        }
    }
}

// Sample the on-screen marker's presentation transform, including its animated ancestors.
struct ParityMotionMarker: UIViewRepresentable {
    let checkpoint: String

    func makeUIView(context: Context) -> UIView {
        let view = UIView(frame: .zero)
        view.isUserInteractionEnabled = false
        ParityMotionRecorder.shared.register(view, for: checkpoint)
        return view
    }

    func updateUIView(_ view: UIView, context: Context) {}
}

@MainActor
final class ParityMotionRecorder: NSObject {
    static let shared = ParityMotionRecorder()
    private let directory = ProcessInfo.processInfo.environment["PARITY_CAPTURE_DIR"]
    private weak var marker: UIView?
    private var checkpoint = ""
    private var link: CADisplayLink?
    private var event: CFTimeInterval?
    private var samples: [[String: Double]] = []

    func register(_ view: UIView, for name: String) {
        guard directory != nil else { return }
        link?.invalidate()
        marker = view
        checkpoint = name
        event = nil
        samples.removeAll()
        let ticker = CADisplayLink(target: self, selector: #selector(sample(_:)))
        ticker.add(to: .main, forMode: .common)
        link = ticker
    }

    func trigger(_ name: String) {
        guard checkpoint == name, link != nil else { return }
        event = CACurrentMediaTime()
    }

    @objc private func sample(_ ticker: CADisplayLink) {
        guard let marker = marker, let window = marker.window,
              let layer = marker.layer.presentation(), let root = window.layer.presentation() else {
            if marker == nil { ticker.invalidate(); link = nil }
            return
        }
        let center = CGPoint(x: layer.bounds.midX, y: layer.bounds.midY)
        let point = layer.convert(center, to: root)
        var alpha = 1.0
        var ancestor: CALayer? = layer
        while let current = ancestor {
            alpha *= Double(current.opacity)
            if current === root { break }
            ancestor = current.superlayer
        }
        let time = ticker.timestamp
        samples.append(["t": time, "x": Double(point.x), "y": Double(point.y), "opacity": alpha])
        guard let event = event, time >= event else {
            if samples.count > 8 { samples.removeFirst() }
            return
        }
        if time >= event + 1.0 || samples.count >= 240 {
            if let directory = directory {
                let path = URL(fileURLWithPath: directory).appendingPathComponent(checkpoint + ".motion.json")
                let doc: [String: Any] = ["event_s": event, "samples": samples]
                if let data = try? JSONSerialization.data(withJSONObject: doc) {
                    try? data.write(to: path, options: .atomic)
                }
            }
            ticker.invalidate()
            link = nil
        }
    }
}
