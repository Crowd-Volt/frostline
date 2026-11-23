// Wave3P1Text.swift (ParityLab Wave 3 P1): textkit-bidi-layout, rtl-mirroring, materials-vibrancy, keyboard-avoidance-hw.
// Fixed strings and fixed geometry: every value is a function of the platform's text, layout or compositing code only.
import CoreText
import GameController
import SwiftUI
import UIKit

// ------------------------------------------------------------------------------------------------------ textkit-bidi-layout
final class TextKitModel: P1Model {
    struct Sample {
        let id: String
        let text: String
        let font: UIFont
    }

    static let widths: [CGFloat] = [200, 280, 360]

    static var samples: [Sample] {
        let body = UIFont.systemFont(ofSize: 17)
        let serif = UIFont(descriptor: body.fontDescriptor.withDesign(.serif) ?? body.fontDescriptor, size: 17)
        let mono = UIFont.monospacedSystemFont(ofSize: 15, weight: .regular)
        return [
            Sample(id: "sf", text: "Frostline renders this sentence identically everywhere, including kerning and tracking.", font: body),
            Sample(id: "ny", text: "Frostline renders this sentence identically everywhere, including kerning and tracking.", font: serif),
            Sample(id: "mono", text: "func parity() -> Int { return 42 } // monospaced columns stay aligned", font: mono),
            Sample(id: "emoji", text: "Ship it 🚢 now 👩🏽‍💻 from 🇳🇵 with 🎉 and a keycap 1️⃣ done", font: body),
            Sample(id: "cjk", text: "日本語の組版と中文排版、한국어 텍스트の折り返し検証用の文章です。", font: body),
            Sample(id: "bidi", text: "English مرحبا بالعالم and שלום עולם 123 then English again 456 end", font: body),
        ]
    }

    func setup() { replace(["done": false, "strings": Self.samples.count, "widths": Self.widths.map { Int($0) }.map(String.init).joined(separator: ",")]) }

    func measure() {
        var fields: [String: Any] = [:]
        var monotone = true
        var rtlRuns = 0
        for sample in Self.samples {
            var counts: [Int] = []
            for width in Self.widths {
                let attributed = NSAttributedString(string: sample.text, attributes: [.font: sample.font])
                let storage = NSTextStorage(attributedString: attributed)
                let manager = NSLayoutManager()
                let container = NSTextContainer(size: CGSize(width: width, height: .greatestFiniteMagnitude))
                container.lineFragmentPadding = 0
                manager.addTextContainer(container)
                storage.addLayoutManager(manager)
                manager.ensureLayout(for: container)
                var rects: [String] = []
                var baselines: [String] = []
                var lines = 0
                let glyphs = manager.glyphRange(for: container)
                manager.enumerateLineFragments(forGlyphRange: glyphs) { rect, used, _, range, _ in
                    lines += 1
                    rects.append("\(ParityReceipt.r(used.origin.x)),\(ParityReceipt.r(used.origin.y)),\(ParityReceipt.r(used.width)),\(ParityReceipt.r(used.height))")
                    baselines.append("\(ParityReceipt.r(rect.origin.y + manager.location(forGlyphAt: range.location).y))")
                }
                // Truncation: two lines, tail truncation.
                let truncStorage = NSTextStorage(attributedString: attributed)
                let truncManager = NSLayoutManager()
                let truncContainer = NSTextContainer(size: CGSize(width: width, height: .greatestFiniteMagnitude))
                truncContainer.lineFragmentPadding = 0
                truncContainer.maximumNumberOfLines = 2
                truncContainer.lineBreakMode = .byTruncatingTail
                truncManager.addTextContainer(truncContainer)
                truncStorage.addLayoutManager(truncManager)
                truncManager.ensureLayout(for: truncContainer)
                var truncation = "none"
                let truncGlyphs = truncManager.glyphRange(for: truncContainer)
                if truncGlyphs.length > 0 {
                    let range = truncManager.truncatedGlyphRange(inLineFragmentForGlyphAt: truncGlyphs.location + truncGlyphs.length - 1)
                    if range.location != NSNotFound { truncation = "\(range.location)+\(range.length)" }
                }
                // Glyph runs through Core Text.
                let framesetter = CTFramesetterCreateWithAttributedString(attributed)
                let frame = CTFramesetterCreateFrame(framesetter, CFRangeMake(0, 0), CGPath(rect: CGRect(x: 0, y: 0, width: width, height: 10_000), transform: nil), nil)
                var runParts: [String] = []
                for line in (CTFrameGetLines(frame) as? [CTLine]) ?? [] {
                    for run in (CTLineGetGlyphRuns(line) as? [CTRun]) ?? [] {
                        let count = CTRunGetGlyphCount(run)
                        var ids = [CGGlyph](repeating: 0, count: count)
                        CTRunGetGlyphs(run, CFRangeMake(0, 0), &ids)
                        runParts.append("\(count):\(CTRunGetStatus(run).contains(.rightToLeft) ? "r" : "l"):" + ids.map(String.init).joined(separator: "."))
                        if sample.id == "bidi", width == Self.widths.last, CTRunGetStatus(run).contains(.rightToLeft) { rtlRuns += 1 }
                    }
                }
                counts.append(lines)
                let key = "layout_\(sample.id)_\(Int(width))"
                fields[key] = "\(lines)|\(P1.hash(rects))|\(P1.hash(baselines))|\(truncation)|\(P1.hash(runParts))"
            }
            for index in 1..<counts.count where counts[index] > counts[index - 1] { monotone = false }
        }
        fields["lines_monotone_ok"] = monotone
        fields["bidi_rtl_runs"] = rtlRuns
        fields["done"] = true
        set(fields)
    }
}

struct TextKitScreen: View {
    @StateObject private var model = TextKitModel()
    var body: some View {
        P1Scaffold(receiptID: "parity.textkit.receipt", model: model) {
            VStack(spacing: 14) {
                p1Button("Measure layouts", "parity.textkit.measure", prominent: true) { model.measure() }
                Spacer()
            }.padding(20)
        }
        .onAppear { model.once { model.setup() } }
    }
}

// ------------------------------------------------------------------------------------------------------ rtl-mirroring
private struct DirectionProbe: View {
    @Environment(\.layoutDirection) private var direction
    let report: (String) -> Void
    var body: some View {
        Text("probe").onAppear { report(direction == .rightToLeft ? "rtl" : "ltr") }
    }
}

final class RTLMirrorViewController: ParityProbeVC, UITableViewDataSource {
    private let nav = UINavigationController()
    private let table = UITableView(frame: .zero, style: .plain)
    private let label = UILabel()
    private let forcedStack = UIStackView()
    private var swiftUIDirection = "unset"
    private var host: UIHostingController<DirectionProbe>?

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        let root = UIViewController()
        root.title = "Root"
        table.dataSource = self
        table.rowHeight = 44
        table.accessibilityIdentifier = "parity.rtl.table"
        table.frame = CGRect(x: 0, y: 0, width: 300, height: 200)
        root.view.addSubview(table)
        table.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            table.topAnchor.constraint(equalTo: root.view.safeAreaLayoutGuide.topAnchor),
            table.leadingAnchor.constraint(equalTo: root.view.leadingAnchor),
            table.trailingAnchor.constraint(equalTo: root.view.trailingAnchor),
            table.heightAnchor.constraint(equalToConstant: 132),
        ])
        label.text = "Hello"
        label.textAlignment = .natural
        label.accessibilityIdentifier = "parity.rtl.label"
        for text in ["A", "B"] {
            let chip = UILabel()
            chip.text = text
            chip.tag = text == "A" ? 1 : 2
            forcedStack.addArrangedSubview(chip)
        }
        forcedStack.semanticContentAttribute = .forceLeftToRight
        forcedStack.axis = .horizontal
        forcedStack.distribution = .fillEqually
        let measure = makeButton("Measure", id: "parity.rtl.measure") { [weak self] in self?.measure() }
        let detail = makeButton("Push detail", id: "parity.rtl.push") { [weak self] in self?.pushDetail() }
        let column = UIStackView(arrangedSubviews: [measure, detail, label, forcedStack])
        column.axis = .vertical
        column.spacing = 8
        column.translatesAutoresizingMaskIntoConstraints = false
        root.view.addSubview(column)
        NSLayoutConstraint.activate([
            column.topAnchor.constraint(equalTo: table.bottomAnchor, constant: 12),
            column.leadingAnchor.constraint(equalTo: root.view.leadingAnchor, constant: 16),
            column.trailingAnchor.constraint(equalTo: root.view.trailingAnchor, constant: -16),
        ])
        nav.setViewControllers([root], animated: false)
        addChild(nav)
        nav.view.frame = view.bounds
        nav.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(nav.view)
        nav.didMove(toParent: self)
        let probe = UIHostingController(rootView: DirectionProbe { [weak self] value in self?.swiftUIDirection = value })
        host = probe
        addChild(probe)
        probe.view.frame = CGRect(x: 0, y: 0, width: 1, height: 1)
        probe.view.alpha = 0.01
        view.addSubview(probe.view)
        probe.didMove(toParent: self)
        publishDeduped(["measured": false, "locale": Locale.current.identifier, "language": Locale.preferredLanguages.first ?? "none"])
    }

    func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { 3 }
    func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        let cell = UITableViewCell(style: .default, reuseIdentifier: nil)
        cell.textLabel?.text = "Row \(indexPath.row)"
        cell.accessoryType = .disclosureIndicator
        return cell
    }

    private func pushDetail() {
        let detail = UIViewController()
        detail.title = "Detail"
        detail.view.backgroundColor = .systemBackground
        nav.pushViewController(detail, animated: false)
        P1.after(0.6) { self.publishDeduped(["back_button_side": self.backButtonSide()]) }
    }

    // lab 4 t129: the first UIControl in the bar is not always the back button: the bar can keep views of the item it just
    // replaced (hidden or transparent) and wraps its buttons in its own controls. Take only views that are on screen (no hidden
    // or transparent ancestor up to the bar, non-empty), skip the bar's own title control, and
    // record every candidate (back_button_candidates) so a Mac/Frostline difference names the view it came from. MEASURED
    // Frostline ar_SA: the old finder took the title control (midX = the bar's midX, so "left"); the back button was at 364 of 402.
    private func backButtonSide() -> String {
        var candidates: [UIView] = []
        let bar = nav.navigationBar
        func shown(_ node: UIView) -> Bool {
            var v: UIView? = node
            while let cur = v, cur !== bar { if cur.isHidden || cur.alpha < 0.01 { return false }; v = cur.superview }
            return node.bounds.width > 0 && node.bounds.height > 0
        }
        func visit(_ node: UIView) {
            let label = node.accessibilityLabel ?? ""
            if (node is UIControl || label == "Root" || label.contains("Back")) && shown(node) { candidates.append(node) }
            node.subviews.forEach(visit)
        }
        visit(bar)
        // The bar's title is a control too (_UINavigationBarTitleControl, centred): it is never the back button. The back
        // button's label is localized (ar: "رجوع"), so no label is matched.
        let labelled = candidates.first { !String(describing: type(of: $0)).contains("TitleControl") }
        publishDeduped(["back_button_candidates": candidates.map { node -> String in
            let f = node.convert(node.bounds, to: bar)
            return "\(type(of: node)):\(node.accessibilityLabel ?? "-"):\(Int(f.midX))"
        }.joined(separator: ",")])
        guard let node = labelled ?? candidates.first else { return "unknown" }
        let frame = node.convert(node.bounds, to: bar)
        return frame.midX > bar.bounds.midX ? "right" : "left"
    }

    func measure() {
        table.layoutIfNeeded()
        let cell = table.cellForRow(at: IndexPath(row: 0, section: 0))
        let contentMinX = cell?.contentView.frame.minX ?? -1
        label.layoutIfNeeded()
        let textRect = label.textRect(forBounds: label.bounds, limitedToNumberOfLines: 1)
        forcedStack.layoutIfNeeded()
        let first = forcedStack.arrangedSubviews.first(where: { $0.tag == 1 })?.frame.minX ?? 0
        let second = forcedStack.arrangedSubviews.first(where: { $0.tag == 2 })?.frame.minX ?? 0
        let number = NumberFormatter()
        number.numberStyle = .decimal
        number.locale = Locale.current
        let date = DateFormatter()
        date.locale = Locale.current
        date.timeZone = TimeZone(identifier: "UTC")
        date.dateStyle = .long
        date.timeStyle = .none
        publishDeduped([
            "measured": true,
            "layout_direction": view.effectiveUserInterfaceLayoutDirection == .rightToLeft ? "rtl" : "ltr",
            "swiftui_layout_direction": swiftUIDirection,
            "table_accessory_side": contentMinX > 1 ? "left" : "right",
            "text_alignment_side": textRect.midX > label.bounds.midX ? "right" : "left",
            "forced_ltr_not_mirrored": first < second,
            "number_string": number.string(from: 12_345.67) ?? "",
            "date_string": date.string(from: ParityClock.pinnedDate),
            "calendar": Calendar.current.identifier == .gregorian ? "gregorian" : "\(Calendar.current.identifier)",
            "locale": Locale.current.identifier,
            "language": Locale.preferredLanguages.first ?? "none",
            "back_button_side": fieldsNow["back_button_side"] ?? "not_pushed",
        ])
    }
}

struct RTLMirrorScreen: View {
    var body: some View {
        p1HostScreen("parity.rtlmirror.receipt", initial: ["measured": false]) { store in RTLMirrorViewController(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------ materials-vibrancy
final class MaterialsViewController: ParityProbeVC {
    static let styles: [(String, UIBlurEffect.Style)] = [
        ("ultrathin", .systemUltraThinMaterial), ("thin", .systemThinMaterial), ("regular", .systemMaterial),
        ("thick", .systemThickMaterial), ("chrome", .systemChromeMaterial),
    ]
    private let canvas = UIView()
    private var cells: [(String, CGRect)] = []

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        canvas.accessibilityIdentifier = "parity.materials.canvas"
        canvas.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(canvas)
        let measure = makeButton("Measure", id: "parity.materials.measure") { [weak self] in self?.measure() }
        measure.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(measure)
        NSLayoutConstraint.activate([
            measure.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 4),
            measure.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            canvas.topAnchor.constraint(equalTo: measure.bottomAnchor, constant: 6),
            canvas.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            canvas.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            canvas.heightAnchor.constraint(equalToConstant: 7 * 52),
        ])
        publishDeduped(["measured": false, "reduce_transparency": UIAccessibility.isReduceTransparencyEnabled])
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        guard canvas.subviews.isEmpty, canvas.bounds.width > 0 else { return }
        let width = canvas.bounds.width
        var names = ["control"] + Self.styles.map { $0.0 } + ["swiftui"]
        cells = []
        for (index, name) in names.enumerated() {
            let frame = CGRect(x: 0, y: CGFloat(index) * 52, width: width, height: 48)
            cells.append((name, frame))
            let back = UIView(frame: frame)
            let black = UIView(frame: CGRect(x: 0, y: 0, width: width / 2, height: 48))
            black.backgroundColor = .black
            let white = UIView(frame: CGRect(x: width / 2, y: 0, width: width / 2, height: 48))
            white.backgroundColor = .white
            back.addSubview(black)
            back.addSubview(white)
            canvas.addSubview(back)
            if let style = Self.styles.first(where: { $0.0 == name })?.1 {
                let effect = UIVisualEffectView(effect: UIBlurEffect(style: style))
                effect.frame = frame
                canvas.addSubview(effect)
            } else if name == "swiftui" {
                let controller = UIHostingController(rootView: Rectangle().fill(.regularMaterial))
                controller.view.backgroundColor = .clear
                controller.view.frame = frame
                addChild(controller)
                canvas.addSubview(controller.view)
                controller.didMove(toParent: self)
            }
        }
        names.removeAll()
    }

    func measure() {
        canvas.layoutIfNeeded()
        let renderer = UIGraphicsImageRenderer(bounds: canvas.bounds, format: { let f = UIGraphicsImageRendererFormat(); f.scale = 1; f.opaque = true; f.preferredRange = .standard; return f }())
        var drew = false
        let image = renderer.image { _ in drew = canvas.drawHierarchy(in: canvas.bounds, afterScreenUpdates: true) }
        guard let cg = image.cgImage, let data = cg.dataProvider?.data, let bytes = CFDataGetBytePtr(data) else { publishDeduped(["measured": false, "error": "no_pixels"]); return }
        let rowStride = cg.bytesPerRow
        let bpp = cg.bitsPerPixel / 8
        func pixel(_ x: Int, _ y: Int) -> [Int] {
            let p = bytes + y * rowStride + x * bpp
            return [Int(p[0]), Int(p[1]), Int(p[2])]
        }
        func luma(_ p: [Int]) -> Int { (p[0] * 299 + p[1] * 587 + p[2] * 114) / 1000 }
        var updates: [String: Any] = ["measured": true, "draw_hierarchy_ok": drew, "reduce_transparency": UIAccessibility.isReduceTransparencyEnabled]
        var controlStep = 0
        var allSoft = true
        for (name, frame) in cells {
            let x0 = Int(frame.minX), y0 = Int(frame.minY), w = Int(frame.width), h = Int(frame.height)
            var sums = [0, 0, 0]
            var count = 0
            for y in stride(from: y0 + 4, to: y0 + h - 4, by: 4) {
                for x in stride(from: x0 + 4, to: x0 + w - 4, by: 8) {
                    let p = pixel(x, y)
                    sums[0] += p[0]; sums[1] += p[1]; sums[2] += p[2]; count += 1
                }
            }
            let mid = x0 + w / 2
            var step = 0
            let row = y0 + h / 2
            for x in (mid - 10)..<(mid + 10) { step = max(step, abs(luma(pixel(x + 1, row)) - luma(pixel(x, row)))) }
            updates["mean_rgb_\(name)"] = count > 0 ? [sums[0] / count, sums[1] / count, sums[2] / count] : [-1, -1, -1]
            updates["edge_step_\(name)"] = step
            if name == "control" { controlStep = step } else if Double(step) >= Double(controlStep) * 0.6 { allSoft = false }
        }
        updates["control_edge_sharp"] = controlStep >= 200
        updates["blur_softens_all"] = allSoft
        publishDeduped(updates)
    }
}

struct MaterialsScreen: View {
    var body: some View {
        p1HostScreen("parity.materials.receipt", initial: ["measured": false]) { store in MaterialsViewController(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------ keyboard-avoidance-hw
final class KeyboardAvoidViewController: ParityProbeVC, UITextFieldDelegate {
    private let scroll = UIScrollView()
    private let pinned = UITextField()
    private let inline = UITextField()
    private let accessory = UILabel()
    private var keyboardFrame = CGRect.zero
    private var keyboardVisible = false
    private var commandReceipts: [String] = []

    override var keyCommands: [UIKeyCommand]? {
        [
            UIKeyCommand(input: "k", modifierFlags: .command, action: #selector(commandK)),
            UIKeyCommand(input: UIKeyCommand.inputDownArrow, modifierFlags: [], action: #selector(commandDown)),
            UIKeyCommand(input: "\t", modifierFlags: [], action: #selector(commandTab)),
        ]
    }

    @objc func inlineEdited() { publishLive() }
    @objc func commandK() { commandReceipts.append("cmd+k"); publishLive() }
    @objc func commandDown() { commandReceipts.append("down"); publishLive() }
    @objc func commandTab() { commandReceipts.append("tab"); publishLive() }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        scroll.accessibilityIdentifier = "parity.kbavoid.scroll"
        scroll.keyboardDismissMode = .interactive
        scroll.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(scroll)
        let content = UIStackView()
        content.axis = .vertical
        content.spacing = 8
        content.translatesAutoresizingMaskIntoConstraints = false
        scroll.addSubview(content)
        for index in 0..<6 {
            let row = UILabel()
            row.text = "Row \(index)"
            row.heightAnchor.constraint(equalToConstant: 56).isActive = true
            content.addArrangedSubview(row)
        }
        inline.borderStyle = .roundedRect
        inline.placeholder = "inline field"
        inline.autocorrectionType = .no
        inline.accessibilityIdentifier = "parity.kbavoid.inline"
        inline.delegate = self
        // lab 4 t129: republish on every edit. Typing changes no keyboard frame and begins no editing, so before this the
        // receipt kept the text from the last focus change (Frostline typed "ab" in time; the receipt showed it one step late).
        inline.addTarget(self, action: #selector(inlineEdited), for: .editingChanged)
        content.addArrangedSubview(inline)
        accessory.text = "Accessory"
        accessory.textAlignment = .center
        accessory.backgroundColor = .systemGray5
        accessory.frame = CGRect(x: 0, y: 0, width: 300, height: 44)
        accessory.accessibilityIdentifier = "parity.kbavoid.accessory"
        accessory.isAccessibilityElement = true
        inline.inputAccessoryView = accessory
        pinned.borderStyle = .roundedRect
        pinned.placeholder = "pinned field"
        pinned.autocorrectionType = .no
        pinned.accessibilityIdentifier = "parity.kbavoid.pinned"
        pinned.delegate = self
        pinned.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(pinned)
        let perform = makeButton("Perform key commands", id: "parity.kbavoid.perform") { [weak self] in
            self?.commandK(); self?.commandDown(); self?.commandTab()
        }
        perform.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(perform)
        NSLayoutConstraint.activate([
            perform.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 4),
            perform.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            scroll.topAnchor.constraint(equalTo: perform.bottomAnchor, constant: 4),
            scroll.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            scroll.bottomAnchor.constraint(equalTo: pinned.topAnchor, constant: -6),
            content.topAnchor.constraint(equalTo: scroll.contentLayoutGuide.topAnchor, constant: 8),
            content.leadingAnchor.constraint(equalTo: scroll.contentLayoutGuide.leadingAnchor, constant: 16),
            content.trailingAnchor.constraint(equalTo: scroll.contentLayoutGuide.trailingAnchor, constant: -16),
            content.bottomAnchor.constraint(equalTo: scroll.contentLayoutGuide.bottomAnchor, constant: -8),
            content.widthAnchor.constraint(equalTo: scroll.frameLayoutGuide.widthAnchor, constant: -32),
            pinned.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            pinned.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -16),
            pinned.bottomAnchor.constraint(equalTo: view.keyboardLayoutGuide.topAnchor, constant: -8),
        ])
        NotificationCenter.default.addObserver(self, selector: #selector(keyboardChanged(_:)), name: UIResponder.keyboardWillChangeFrameNotification, object: nil)
        publishLive()
    }

    @objc private func keyboardChanged(_ note: Notification) {
        guard let end = note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? CGRect else { return }
        keyboardFrame = end
        keyboardVisible = end.minY < UIScreen.main.bounds.height - 1
        let bottom = keyboardVisible ? end.height : 0
        scroll.contentInset.bottom = bottom > 0 ? 8 : 0
        if inline.isFirstResponder { scroll.scrollRectToVisible(inline.convert(inline.bounds, to: scroll).insetBy(dx: 0, dy: -12), animated: false) }
        P1.after(0.5) { self.publishLive() }
    }

    func textFieldDidBeginEditing(_ textField: UITextField) { P1.after(0.6) { self.publishLive() } }
    func textFieldDidEndEditing(_ textField: UITextField) { P1.after(0.3) { self.publishLive() } }

    private func publishLive() {
        let window = view.window
        let inlineFrame = window.map { inline.convert(inline.bounds, to: $0) } ?? .zero
        let pinnedFrame = window.map { pinned.convert(pinned.bounds, to: $0) } ?? .zero
        let accessoryFrame = accessory.window.map { accessory.convert(accessory.bounds, to: $0) } ?? .zero
        let keyboardTop = keyboardVisible ? keyboardFrame.minY : UIScreen.main.bounds.height
        publishDeduped([
            "keyboard_visible": keyboardVisible,
            "keyboard_frame": ParityReceipt.rect(keyboardVisible ? keyboardFrame : .zero),
            "accessory_frame": ParityReceipt.rect(accessoryFrame),
            "inline_above_keyboard": inline.isFirstResponder ? inlineFrame.maxY <= keyboardTop + 0.5 : true,
            "accessory_inside_keyboard_frame": accessoryFrame == .zero ? true : (accessoryFrame.minY >= keyboardTop - 0.5 && accessoryFrame.maxY <= keyboardFrame.maxY + 0.5),
            "pinned_above_keyboard": pinnedFrame.maxY <= keyboardTop + 0.5,
            "pinned_gap": ParityReceipt.r(keyboardTop - pinnedFrame.maxY),
            "inline_text": inline.text ?? "",
            "pinned_text": pinned.text ?? "",
            "first_responder": inline.isFirstResponder ? "inline" : (pinned.isFirstResponder ? "pinned" : "none"),
            "key_commands": (keyCommands ?? []).map { $0.input ?? "" }.map { $0 == "\t" ? "tab" : ($0 == UIKeyCommand.inputDownArrow ? "down" : $0) }.joined(separator: ","),
            "command_receipts": commandReceipts.joined(separator: ","),
            "hardware_keyboard_present": GCKeyboard.coalesced != nil,
        ])
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        publishLive()
    }
}

struct KeyboardAvoidScreen: View {
    var body: some View {
        p1HostScreen("parity.kbavoid.receipt", initial: ["keyboard_visible": false]) { store in KeyboardAvoidViewController(store: store) }
    }
}
