// Wave3Geometry.swift (ParityLab Wave 3 P0): geo-live-resize, geo-size-class-flip, geo-safe-area-live, geo-state-keeping.
// One geometry transition provider per run, and the assertions never name the cause: the harness `rotate` action is the
// provider on a phone. A provider that cannot exist (live resize with no relaunch, a regular-width phone) is reported as an
// explicit receipt field, never as a crash. Every receipt carries pid so "no relaunch" is checkable.
import Metal
import QuartzCore
import SwiftUI
import UIKit

// ---------------------------------------------------------------------------------------------------------- shared base
class GeoBaseVC: ParityProbeVC {
    let startPid = ParityProcess.pid
    var transitions: [String] = []
    var traitLog: [String] = []
    private var lastClasses = ""
    private var link: CADisplayLink?
    private var frames = 0
    private var settleStart = 0
    private var stable = 0
    private var settling = false
    private var lastSize = CGSize.zero
    private(set) var settledFrames = -1

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        lastClasses = classes()
        let displayLink = CADisplayLink(target: self, selector: #selector(frameTick))
        displayLink.add(to: .main, forMode: .common)
        link = displayLink
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        link?.invalidate()
        link = nil
    }

    func classes() -> String {
        "\(ParityGeo.sizeClass(traitCollection.horizontalSizeClass))/\(ParityGeo.sizeClass(traitCollection.verticalSizeClass))"
    }

    override func viewWillTransition(to size: CGSize, with coordinator: UIViewControllerTransitionCoordinator) {
        super.viewWillTransition(to: size, with: coordinator)
        transitions.append(ParityGeo.sizeString(size))
        settling = true
        stable = 0
        settleStart = frames
        lastSize = .zero
        coordinator.animate(alongsideTransition: nil) { [weak self] _ in self?.geometryChanged("transition") }
    }

    override func traitCollectionDidChange(_ previousTraitCollection: UITraitCollection?) {
        super.traitCollectionDidChange(previousTraitCollection)
        let now = classes()
        if now != lastClasses {
            traitLog.append("\(lastClasses)>\(now)")
            lastClasses = now
            geometryChanged("trait")
        }
    }

    @objc private func frameTick() {
        frames += 1
        guard settling else { return }
        let size = view.window?.bounds.size ?? view.bounds.size
        if size == lastSize { stable += 1 } else { stable = 0; lastSize = size }
        if stable >= 3 {
            settling = false
            settledFrames = frames - settleStart
            geometryChanged("settled")
        }
    }

    /// Subclasses publish their own receipt here.
    func geometryChanged(_ reason: String) {}

    func baseFields(_ reason: String) -> [String: Any] {
        let scene = ParityGeo.scene(of: view)
        let window = view.window
        return [
            "reason": reason,
            "pid": ParityProcess.pid,
            "pid_unchanged": ParityProcess.pid == startPid,
            "launches_in_process": 1,
            "transition_calls": transitions.count,
            "transition_sizes": transitions.joined(separator: ">"),
            "scene_bounds": scene.map { ParityReceipt.rect($0.coordinateSpace.bounds) } ?? [],
            "window_bounds": window.map { ParityReceipt.rect($0.bounds) } ?? [],
            "safe_area_insets": ParityGeo.insets(window?.safeAreaInsets ?? view.safeAreaInsets),
            "size_class_tuple": classes(),
            "trait_change_log": traitLog.joined(separator: ","),
            "orientation": ParityGeo.orientationName(scene),
            "scale": ParityReceipt.r(traitCollection.displayScale),
            "idiom": traitCollection.userInterfaceIdiom == .pad ? "pad" : "phone",
            "layout_settled_frames": settledFrames,
        ]
    }

    func publishBase(_ extra: [String: Any], reason: String) {
        var fields = baseFields(reason)
        for (key, value) in extra { fields[key] = value }
        publishDeduped(fields)
    }
}

// ------------------------------------------------------------------------------------------------------ geo-live-resize
final class GeoLiveResizeViewController: GeoBaseVC {
    private let label = UILabel()
    private var requestResult = "none"
    private var lastOrientation = ""
    private var sizeChangedWithoutRotation = false
    private var lastSize = CGSize.zero

    override func viewDidLoad() {
        super.viewDidLoad()
        label.font = .monospacedSystemFont(ofSize: 12, weight: .regular)
        label.numberOfLines = 0
        label.accessibilityIdentifier = "parity.geolive.size"
        let request = makeButton("Request landscape update", id: "parity.geolive.request") { [weak self] in self?.requestLandscape() }
        let stack = UIStackView(arrangedSubviews: [label, request])
        stack.axis = .vertical
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 16),
            stack.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor, constant: 16),
            stack.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor, constant: -16),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        lastSize = view.window?.bounds.size ?? view.bounds.size
        lastOrientation = ParityGeo.orientationName(ParityGeo.scene(of: view))
        geometryChanged("enter")
    }

    private func requestLandscape() {
        guard let scene = ParityGeo.scene(of: view) else {
            requestResult = "no_scene"
            geometryChanged("request")
            return
        }
        requestResult = "pending"
        let preferences = UIWindowScene.GeometryPreferences.iOS(interfaceOrientations: .landscapeRight)
        scene.requestGeometryUpdate(preferences) { [weak self] error in
            DispatchQueue.main.async {
                self?.requestResult = "error:\((error as NSError).domain)#\((error as NSError).code)"
                self?.geometryChanged("request_error")
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { [weak self] in
            guard let self = self, self.requestResult == "pending" else { return }
            self.requestResult = "accepted"
            self.geometryChanged("request_accepted")
        }
    }

    override func geometryChanged(_ reason: String) {
        let scene = ParityGeo.scene(of: view)
        let size = view.window?.bounds.size ?? view.bounds.size
        let orientation = ParityGeo.orientationName(scene)
        if size != lastSize, orientation == lastOrientation, !lastOrientation.isEmpty { sizeChangedWithoutRotation = true }
        lastSize = size
        lastOrientation = orientation
        label.text = "\(ParityGeo.sizeString(size)) \(orientation)"
        let isPad = traitCollection.userInterfaceIdiom == .pad
        publishBase([
            "window_matches_scene": size == (scene?.coordinateSpace.bounds.size ?? size),
            "last_transition_is_view_size": transitions.isEmpty || transitions.last == ParityGeo.sizeString(view.bounds.size),
            "last_transition_is_window_size": transitions.isEmpty || transitions.last == ParityGeo.sizeString(size),
            "resizable_scene_supported": isPad && !(scene?.isFullScreen ?? true),
            "supports_multiple_scenes": UIApplication.shared.supportsMultipleScenes,
            "live_size_change_without_rotation": sizeChangedWithoutRotation,
            "provider": sizeChangedWithoutRotation ? "resize" : (transitions.isEmpty ? "none_yet" : "rotate"),
            "geometry_request": requestResult,
        ], reason: reason)
    }
}

struct GeoLiveResizeScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @State private var readerSizes: [String] = []

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.geolive.receipt", store: store) {
            ParityVCRepresentable { GeoLiveResizeViewController(store: store) }
                .background(
                    GeometryReader { proxy in
                        Color.clear
                            .onAppear { note(proxy.size) }
                            .onChange(of: proxy.size) { _, newSize in note(newSize) }
                    }
                )
        }
    }

    private func note(_ size: CGSize) {
        readerSizes.append(ParityGeo.sizeString(size))
        store.merge(["geometry_reader_sizes": readerSizes.joined(separator: ">"), "geometry_reader_changes": readerSizes.count])
    }
}

// ---------------------------------------------------------------------------------------------------- geo-size-class-flip
struct GeoSizeClassFlipScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @Environment(\.horizontalSizeClass) private var horizontal
    @Environment(\.verticalSizeClass) private var vertical
    @State private var selected: String?
    @State private var log: [String] = []
    @State private var visibility = NavigationSplitViewVisibility.automatic
    @State private var lastTuple = ""
    @State private var sawRegularWidth = false

    private let items = ["A", "B", "C", "D"]

    private func tuple() -> String {
        func name(_ value: UserInterfaceSizeClass?) -> String {
            switch value {
            case .some(.compact): return "compact"
            case .some(.regular): return "regular"
            default: return "unspecified"
            }
        }
        return "\(name(horizontal))/\(name(vertical))"
    }

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.geoflip.receipt", store: store) {
            NavigationSplitView(columnVisibility: $visibility) {
                List(items, id: \.self, selection: $selected) { item in
                    Text("Item \(item)").accessibilityIdentifier("parity.geoflip.item.\(item)")
                }
                .accessibilityIdentifier("parity.geoflip.list")
                .navigationTitle("Items")
            } detail: {
                Text(selected.map { "Detail \($0)" } ?? "No selection")
                    .accessibilityIdentifier("parity.geoflip.detail")
                    .navigationTitle(selected.map { "Detail \($0)" } ?? "Detail")
            }
        }
        .onAppear {
            lastTuple = tuple()
            publish("enter")
        }
        .onChange(of: tuple()) { _, now in
            log.append("\(lastTuple)>\(now)")
            lastTuple = now
            if horizontal == .regular { sawRegularWidth = true }
            publish("trait")
        }
        .onChange(of: selected) { _, _ in publish("selection") }
        .onChange(of: visibility) { _, _ in publish("visibility") }
    }

    private func publish(_ reason: String) {
        let scene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first
        store.merge([
            "reason": reason,
            "pid": ParityProcess.pid,
            "size_class_tuple": tuple(),
            "trait_change_log": log.joined(separator: ","),
            "trait_flips": log.count,
            "regular_width_reachable": sawRegularWidth || horizontal == .regular,
            "selected_item": selected ?? "none",
            "detail_title": selected.map { "Detail \($0)" } ?? "No selection",
            "nav_columns_visible": "\(visibility)",
            "orientation": ParityGeo.orientationName(scene),
            "scene_bounds": scene.map { ParityReceipt.rect($0.coordinateSpace.bounds) } ?? [],
        ])
    }
}

// ------------------------------------------------------------------------------------------------------ geo-safe-area-live
extension Notification.Name {
    static let paritySafeAreaRefresh = Notification.Name("dev.frostline.parity.safearea.refresh")
}

final class GeoSafeAreaViewController: GeoBaseVC {
    private let pinTop = UIView()
    private let edge = UIButton(type: .system)
    private let kbPinned = UIView()
    private let field = UITextField()
    private let scroll = UIScrollView()
    private var edgeTaps = 0
    private var observer: NSObjectProtocol?

    override func viewDidLoad() {
        super.viewDidLoad()
        pinTop.backgroundColor = .systemBlue
        pinTop.accessibilityIdentifier = "parity.geosafe.pintop"
        pinTop.isAccessibilityElement = true
        pinTop.accessibilityLabel = "Pinned to top safe area"
        edge.setTitle("Edge control", for: .normal)
        edge.backgroundColor = .systemGreen
        edge.accessibilityIdentifier = "parity.geosafe.edge"
        edge.addAction(UIAction { [weak self] _ in
            self?.edgeTaps += 1
            self?.geometryChanged("edge_tap")
        }, for: .touchUpInside)
        kbPinned.backgroundColor = .systemOrange
        kbPinned.accessibilityIdentifier = "parity.geosafe.kbpin"
        kbPinned.isAccessibilityElement = true
        kbPinned.accessibilityLabel = "Pinned to keyboard guide"
        field.borderStyle = .roundedRect
        field.placeholder = "keyboard"
        field.accessibilityIdentifier = "parity.geosafe.field"
        field.autocorrectionType = .no
        scroll.contentInsetAdjustmentBehavior = .always
        scroll.contentSize = CGSize(width: 300, height: 2000)
        scroll.backgroundColor = .secondarySystemBackground
        scroll.accessibilityIdentifier = "parity.geosafe.scroll"
        for item in [scroll, pinTop, edge, kbPinned, field] {
            item.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(item)
        }
        NSLayoutConstraint.activate([
            scroll.topAnchor.constraint(equalTo: view.topAnchor),
            scroll.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            scroll.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            pinTop.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            pinTop.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor),
            pinTop.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor),
            pinTop.heightAnchor.constraint(equalToConstant: 24),
            edge.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor),
            edge.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor),
            edge.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor),
            edge.heightAnchor.constraint(equalToConstant: 44),
            field.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            field.widthAnchor.constraint(equalToConstant: 220),
            field.topAnchor.constraint(equalTo: pinTop.bottomAnchor, constant: 40),
            kbPinned.bottomAnchor.constraint(equalTo: view.keyboardLayoutGuide.topAnchor),
            kbPinned.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            kbPinned.widthAnchor.constraint(equalToConstant: 60),
            kbPinned.heightAnchor.constraint(equalToConstant: 20),
        ])
        observer = NotificationCenter.default.addObserver(forName: .paritySafeAreaRefresh, object: nil, queue: .main) { [weak self] _ in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { self?.geometryChanged("refresh") }
        }
    }

    deinit { if let observer = observer { NotificationCenter.default.removeObserver(observer) } }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        geometryChanged("enter")
    }

    override func viewSafeAreaInsetsDidChange() {
        super.viewSafeAreaInsetsDidChange()
        geometryChanged("safe_area")
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        geometryChanged("layout")
    }

    override func geometryChanged(_ reason: String) {
        guard isViewLoaded, view.window != nil else { return }
        let safe = view.window?.safeAreaInsets ?? view.safeAreaInsets
        let own = view.safeAreaInsets
        let adjusted = scroll.adjustedContentInset
        let keyboard = view.keyboardLayoutGuide.layoutFrame
        publishBase([
            "inset_top": ParityReceipt.r(safe.top),
            "inset_left": ParityReceipt.r(safe.left),
            "inset_bottom": ParityReceipt.r(safe.bottom),
            "inset_right": ParityReceipt.r(safe.right),
            "view_safe_area": ParityGeo.insets(own),
            "pinned_top_frame": ParityReceipt.windowRect(pinTop),
            "pinned_top_ok": abs(pinTop.frame.minY - own.top) <= 0.34,
            "edge_frame": ParityReceipt.windowRect(edge),
            "pinned_bottom_ok": abs(edge.frame.maxY - (view.bounds.height - own.bottom)) <= 0.34,
            "adjusted_content_inset": ParityGeo.insets(adjusted),
            "adjusted_matches_safe_area": abs(adjusted.top - own.top) <= 0.34 && abs(adjusted.bottom - own.bottom) <= 0.34,
            "keyboard_guide_height": ParityReceipt.r(keyboard.height),
            "kb_pinned_gap": ParityReceipt.r(abs(kbPinned.frame.maxY - keyboard.minY)),
            "edge_taps": edgeTaps,
        ], reason: reason)
    }
}

struct GeoSafeAreaScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @State private var hidden = false

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.geosafe.receipt", store: store) {
            VStack(spacing: 0) {
                Button(hidden ? "Show status bar" : "Hide status bar") {
                    hidden.toggle()
                    store.merge(["status_bar_hidden": hidden])
                    NotificationCenter.default.post(name: .paritySafeAreaRefresh, object: nil)
                }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("parity.geosafe.statusbar")
                ParityVCRepresentable { GeoSafeAreaViewController(store: store) }
            }
            .statusBarHidden(hidden)
        }
        .onAppear { store.merge(["status_bar_hidden": false]) }
    }
}

// ----------------------------------------------------------------------------------------------------- geo-state-keeping
/// Hosts a CAMetalLayer and keeps its frame and drawable size in step with the view in layoutSubviews (the earliest correct point).
final class MetalHostView: UIView {
    let metal = CAMetalLayer()

    override init(frame: CGRect) {
        super.init(frame: frame)
        layer.addSublayer(metal)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func layoutSubviews() {
        super.layoutSubviews()
        metal.frame = bounds
        metal.contentsScale = traitCollection.displayScale
        metal.drawableSize = CGSize(width: bounds.width * metal.contentsScale, height: bounds.height * metal.contentsScale)
    }
}

final class GeoStateViewController: GeoBaseVC, UITableViewDataSource, UITableViewDelegate, UIPopoverPresentationControllerDelegate {
    private let field = UITextField()
    private let table = UITableView()
    private let metalHost = MetalHostView()
    private var metal: CAMetalLayer { metalHost.metal }
    private var baseline: [String: Any] = [:]
    private var baselineReady = false
    private var mediaPosition = 0.0
    private var mediaMonotonic = true
    private var mediaLink: CADisplayLink?
    private var lastMediaTick = 0.0
    private var requestTask: URLSessionDataTask?
    private var requestState = "none"
    private var sheetContent: UIViewController?
    private var anchor: UIButton?
    private var popover: UIViewController?

    override func viewDidLoad() {
        super.viewDidLoad()
        field.borderStyle = .roundedRect
        field.accessibilityIdentifier = "parity.geostate.field"
        field.autocorrectionType = .no
        table.dataSource = self
        table.delegate = self
        table.rowHeight = 44
        table.contentInsetAdjustmentBehavior = .never
        table.accessibilityIdentifier = "parity.geostate.table"
        table.register(UITableViewCell.self, forCellReuseIdentifier: "cell")
        metalHost.accessibilityIdentifier = "parity.geostate.metal"
        let setup = makeButton("Set up state", id: "parity.geostate.setup") { [weak self] in self?.setup() }
        let stack = UIStackView(arrangedSubviews: [setup, field, metalHost, table])
        stack.axis = .vertical
        stack.spacing = 8
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 8),
            stack.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor, constant: 16),
            stack.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor, constant: -16),
            stack.bottomAnchor.constraint(equalTo: view.bottomAnchor, constant: -8),
            metalHost.heightAnchor.constraint(equalToConstant: 28),
            table.heightAnchor.constraint(greaterThanOrEqualToConstant: 120),
        ])
        let displayLink = CADisplayLink(target: self, selector: #selector(mediaTick))
        displayLink.add(to: .main, forMode: .common)
        mediaLink = displayLink
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        geometryChanged("enter")
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        mediaLink?.invalidate()
        requestTask?.cancel()
    }

    @objc private func mediaTick() {
        let now = ParityProcess.uptime()
        guard lastMediaTick > 0 else { lastMediaTick = now; return }
        let next = mediaPosition + (now - lastMediaTick)
        if next < mediaPosition { mediaMonotonic = false }
        mediaPosition = next
        lastMediaTick = now
    }

    func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { 60 }

    func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        let cell = tableView.dequeueReusableCell(withIdentifier: "cell", for: indexPath)
        var content = cell.defaultContentConfiguration()
        content.text = "Row \(indexPath.row)"
        cell.contentConfiguration = content
        return cell
    }

    private func setup() {
        field.text = "keepme"
        field.becomeFirstResponder()
        if let start = field.position(from: field.beginningOfDocument, offset: 2),
           let end = field.position(from: field.beginningOfDocument, offset: 4) {
            field.selectedTextRange = field.textRange(from: start, to: end)
        }
        table.scrollToRow(at: IndexPath(row: 17, section: 0), at: .top, animated: false)
        ParityHTTPFixtureServer.shared.start { [weak self] ok in
            DispatchQueue.main.async {
                guard let self = self else { return }
                if ok, let url = ParityHTTPFixtureServer.shared.url("/hang") {
                    let configuration = URLSessionConfiguration.ephemeral
                    configuration.timeoutIntervalForRequest = 120
                    self.requestTask = URLSession(configuration: configuration).dataTask(with: url) { _, _, _ in }
                    self.requestTask?.resume()
                    self.requestState = "started"
                } else {
                    self.requestState = "listener_unavailable"
                }
                self.presentSheet()
            }
        }
    }

    private func presentSheet() {
        let content = UIViewController()
        content.view.backgroundColor = .systemBackground
        content.modalPresentationStyle = .pageSheet
        let button = UIButton(type: .system)
        button.setTitle("Popover anchor", for: .normal)
        button.accessibilityIdentifier = "parity.geostate.anchor"
        button.frame = CGRect(x: 24, y: 60, width: 160, height: 40)
        content.view.addSubview(button)
        let close = UIButton(type: .system)
        close.setTitle("Close sheet", for: .normal)
        close.accessibilityIdentifier = "parity.geostate.close"
        close.frame = CGRect(x: 24, y: 120, width: 160, height: 40)
        close.addAction(UIAction { [weak self, weak content] _ in
            content?.dismiss(animated: false) { self?.geometryChanged("sheet_closed") }
        }, for: .touchUpInside)
        content.view.addSubview(close)
        anchor = button
        if let sheet = content.sheetPresentationController {
            sheet.detents = [.medium(), .large()]
            sheet.selectedDetentIdentifier = .medium
        }
        sheetContent = content
        present(content, animated: false) { [weak self] in self?.presentPopover(from: content) }
    }

    private func presentPopover(from host: UIViewController) {
        let pop = UIViewController()
        pop.view.backgroundColor = .systemYellow
        pop.preferredContentSize = CGSize(width: 180, height: 100)
        pop.modalPresentationStyle = .popover
        if let controller = pop.popoverPresentationController, let anchor = anchor {
            controller.sourceView = anchor
            controller.sourceRect = anchor.bounds
            controller.permittedArrowDirections = .any
            controller.delegate = self
        }
        popover = pop
        host.present(pop, animated: false) { [weak self] in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
                guard let self = self else { return }
                self.baseline = self.currentState()
                self.baselineReady = true
                self.geometryChanged("baseline")
            }
        }
    }

    func adaptivePresentationStyle(for controller: UIPresentationController) -> UIModalPresentationStyle { .none }

    func adaptivePresentationStyle(for controller: UIPresentationController, traitCollection: UITraitCollection) -> UIModalPresentationStyle { .none }

    private func selection() -> [Int] {
        guard let range = field.selectedTextRange else { return [-1, -1] }
        return [field.offset(from: field.beginningOfDocument, to: range.start), field.offset(from: range.start, to: range.end)]
    }

    private func currentState() -> [String: Any] {
        let sheet = sheetContent?.sheetPresentationController
        let anchorRect = anchor.map { ParityReceipt.rect($0.convert($0.bounds, to: nil)) } ?? []
        let popFrame = popover?.view.window.map { _ in ParityReceipt.windowRect(popover!.view) } ?? []
        return [
            "field_text": field.text ?? "",
            "first_responder": field.isFirstResponder ? "field" : "none",
            "selection": selection(),
            "scroll_anchor_row": Int(((table.contentOffset.y + table.adjustedContentInset.top) / 44).rounded()),
            "sheet_presented": sheetContent?.presentingViewController != nil,
            "sheet_detent": sheet?.selectedDetentIdentifier?.rawValue ?? "none",
            "popover_presented": popover?.presentingViewController != nil,
            "popover_anchor_rect": anchorRect,
            "popover_frame": popFrame,
        ]
    }

    override func geometryChanged(_ reason: String) {
        guard isViewLoaded, view.window != nil else { return }
        let now = currentState()
        var extra: [String: Any] = [
            "baseline_ready": baselineReady,
            "state_now": ParityReceipt.json(now),
            "media_position_monotonic": mediaMonotonic,
            "media_position_s": ParityReceipt.r(mediaPosition),
            "drawable_size": [ParityReceipt.r(metal.drawableSize.width), ParityReceipt.r(metal.drawableSize.height)],
            "drawable_size_ok": abs(metal.drawableSize.width - metalHost.bounds.width * metal.contentsScale) <= 0.34
                && abs(metal.drawableSize.height - metalHost.bounds.height * metal.contentsScale) <= 0.34,
            "in_flight_request": requestState,
            "in_flight_request_alive": requestTask?.state == .running,
        ]
        if baselineReady {
            func same(_ key: String) -> Bool { NSDictionary(dictionary: ["v": now[key] as Any]).isEqual(to: ["v": baseline[key] as Any]) }
            extra["field_text_kept"] = same("field_text")
            extra["first_responder_kept"] = same("first_responder")
            extra["selection_kept"] = same("selection")
            extra["scroll_anchor_kept"] = same("scroll_anchor_row")
            extra["sheet_kept"] = same("sheet_presented")
            extra["detent_kept"] = same("sheet_detent")
            extra["popover_kept"] = same("popover_presented")
            let anchorNow = now["popover_anchor_rect"] as? [Double] ?? []
            let bounds = ParityGeo.scene(of: view)?.coordinateSpace.bounds ?? view.bounds
            extra["popover_anchor_in_bounds"] = anchorNow.count == 4 && CGRect(x: anchorNow[0], y: anchorNow[1], width: anchorNow[2], height: anchorNow[3]).intersects(bounds)
            extra["baseline_state"] = ParityReceipt.json(baseline)
        }
        publishBase(extra, reason: reason)
    }
}

struct GeoStateScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.geostate.receipt") { store in GeoStateViewController(store: store) }
    }
}
