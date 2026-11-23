// Wave2Access.swift (Lab 2, ParityLab Wave 2): ax-order, ax-action, dynamic-type.
import SwiftUI
import UIKit

// ----------------------------------------------------------------------------------------------------------------- ax-order
/// Three boxes laid out A B C left-to-right whose AX reading order is declared C, A, B, plus a semantic group.
final class AXOrderVC: ParityBaseVC {
    private let container = UIView()
    private let boxes: [UILabel] = ["A", "B", "C"].map { name in
        let label = UILabel()
        label.text = name
        label.textAlignment = .center
        label.font = UIFont.preferredFont(forTextStyle: .title1)
        label.backgroundColor = UIColor.systemTeal.withAlphaComponent(0.4)
        label.isAccessibilityElement = true
        label.accessibilityLabel = "Box \(name)"
        label.accessibilityIdentifier = "parity.axo.\(name.lowercased())"
        return label
    }
    private let group = UIView()
    private let groupLabelOne = UILabel()
    private let groupLabelTwo = UILabel()

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        container.translatesAutoresizingMaskIntoConstraints = false
        container.accessibilityIdentifier = "parity.axo.container"
        view.addSubview(container)
        let row = UIStackView(arrangedSubviews: boxes)
        row.axis = .horizontal
        row.spacing = 12
        row.distribution = .fillEqually
        row.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(row)

        group.translatesAutoresizingMaskIntoConstraints = false
        group.backgroundColor = UIColor.systemOrange.withAlphaComponent(0.25)
        group.accessibilityIdentifier = "parity.axo.group"
        group.accessibilityContainerType = .semanticGroup
        group.accessibilityLabel = "Related Group"
        groupLabelOne.text = "Group item one"
        groupLabelOne.accessibilityIdentifier = "parity.axo.group.one"
        groupLabelTwo.text = "Group item two"
        groupLabelTwo.accessibilityIdentifier = "parity.axo.group.two"
        let groupStack = UIStackView(arrangedSubviews: [groupLabelOne, groupLabelTwo])
        groupStack.axis = .vertical
        groupStack.spacing = 6
        groupStack.translatesAutoresizingMaskIntoConstraints = false
        group.addSubview(groupStack)
        view.addSubview(group)

        // Reading order is deliberately NOT geometric order.
        container.isAccessibilityElement = false
        container.accessibilityElements = [boxes[2], boxes[0], boxes[1]]

        NSLayoutConstraint.activate([
            container.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 16),
            container.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            container.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -16),
            container.heightAnchor.constraint(equalToConstant: 80),
            row.topAnchor.constraint(equalTo: container.topAnchor),
            row.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            row.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            row.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            group.topAnchor.constraint(equalTo: container.bottomAnchor, constant: 24),
            group.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            group.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            groupStack.topAnchor.constraint(equalTo: group.topAnchor, constant: 10),
            groupStack.bottomAnchor.constraint(equalTo: group.bottomAnchor, constant: -10),
            groupStack.leadingAnchor.constraint(equalTo: group.leadingAnchor, constant: 10),
            groupStack.trailingAnchor.constraint(equalTo: group.trailingAnchor, constant: -10),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        let declared = (container.accessibilityElements ?? []).compactMap { ($0 as? UIView)?.accessibilityIdentifier }
        publish([
            "declared_order": declared.joined(separator: ","),
            "geometric_order": boxes.sorted { $0.frame.minX < $1.frame.minX }.compactMap { $0.accessibilityIdentifier }.joined(separator: ","),
            "container_is_element": container.isAccessibilityElement,
            "group_type": group.accessibilityContainerType.rawValue,
            "group_is_element": group.isAccessibilityElement,
            "voiceover": UIAccessibility.isVoiceOverRunning,
        ])
    }
}

struct AXOrderScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.axo.receipt") { store in AXOrderVC(store: store) }
    }
}

// ---------------------------------------------------------------------------------------------------------------- ax-action
/// A card exposing custom AX actions, accessibilityActivate and an adjustable trait. XCTest has no public API to
/// invoke custom actions, so the screen publishes (a) the exposed action names, (b) handler wiring through a
/// self-invocation button that calls the real UIAccessibilityCustomAction handlers, and (c) activate/adjust counters.
final class ActionCardView: UIView {
    var onActivate: () -> Void = {}
    var onIncrement: () -> Void = {}
    var onDecrement: () -> Void = {}

    override func accessibilityActivate() -> Bool {
        onActivate()
        return true
    }

    override func accessibilityIncrement() { onIncrement() }
    override func accessibilityDecrement() { onDecrement() }
}

final class AXActionVC: ParityBaseVC {
    private let card = ActionCardView()
    private var archive = 0
    private var flag = 0
    private var activate = 0
    private var increments = 0
    private var decrements = 0
    private var taps = 0

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        card.translatesAutoresizingMaskIntoConstraints = false
        card.backgroundColor = UIColor.systemIndigo.withAlphaComponent(0.25)
        card.layer.cornerRadius = 14
        card.isAccessibilityElement = true
        card.accessibilityLabel = "Message Card"
        card.accessibilityValue = "unread"
        card.accessibilityTraits = [.button, .adjustable]
        card.accessibilityIdentifier = "parity.axact.card"
        card.accessibilityCustomActions = [
            UIAccessibilityCustomAction(name: "Archive") { [weak self] _ in
                self?.archive += 1
                self?.snapshot("archive")
                return true
            },
            UIAccessibilityCustomAction(name: "Flag") { [weak self] _ in
                self?.flag += 1
                self?.snapshot("flag")
                return true
            },
        ]
        card.onActivate = { [weak self] in
            self?.activate += 1
            self?.snapshot("activate")
        }
        card.onIncrement = { [weak self] in
            self?.increments += 1
            self?.snapshot("increment")
        }
        card.onDecrement = { [weak self] in
            self?.decrements += 1
            self?.snapshot("decrement")
        }
        let tap = UITapGestureRecognizer(target: self, action: #selector(cardTapped))
        card.addGestureRecognizer(tap)
        let label = UILabel()
        label.text = "Message Card"
        label.translatesAutoresizingMaskIntoConstraints = false
        card.addSubview(label)
        view.addSubview(card)

        let invoke = makeButtonRow([
            makeButton("Invoke Archive", id: "parity.axact.invoke_archive") { [weak self] in self?.invoke(named: "Archive") },
            makeButton("Invoke Flag", id: "parity.axact.invoke_flag") { [weak self] in self?.invoke(named: "Flag") },
            makeButton("Activate", id: "parity.axact.activate") { [weak self] in _ = self?.card.accessibilityActivate() },
            makeButton("Increment", id: "parity.axact.increment") { [weak self] in self?.card.accessibilityIncrement() },
        ])
        view.addSubview(invoke)
        NSLayoutConstraint.activate([
            card.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 16),
            card.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            card.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -16),
            card.heightAnchor.constraint(equalToConstant: 96),
            label.centerXAnchor.constraint(equalTo: card.centerXAnchor),
            label.centerYAnchor.constraint(equalTo: card.centerYAnchor),
            invoke.topAnchor.constraint(equalTo: card.bottomAnchor, constant: 16),
            invoke.leadingAnchor.constraint(equalTo: card.leadingAnchor),
        ])
    }

    @objc private func cardTapped() {
        taps += 1
        snapshot("tap")
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        snapshot("appear")
    }

    private func invoke(named name: String) {
        guard let action = card.accessibilityCustomActions?.first(where: { $0.name == name }),
              let handler = action.actionHandler else {
            publish(["reason": "invoke_missing", "invoke_missing": name])
            return
        }
        _ = handler(action)
    }

    private func snapshot(_ reason: String) {
        publish([
            "reason": reason,
            "actions": (card.accessibilityCustomActions ?? []).map { $0.name }.joined(separator: ","),
            "archive": archive,
            "flag": flag,
            "activate": activate,
            "increments": increments,
            "decrements": decrements,
            "taps": taps,
            "card_value": card.accessibilityValue ?? "",
            "card_traits_adjustable": card.accessibilityTraits.contains(.adjustable),
            "card_traits_button": card.accessibilityTraits.contains(.button),
            "voiceover": UIAccessibility.isVoiceOverRunning,
        ])
    }
}

struct AXActionScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.axact.receipt") { store in AXActionVC(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------------- dynamic-type
private struct RectKey: PreferenceKey {
    static var defaultValue: [String: CGRect] = [:]
    static func reduce(value: inout [String: CGRect], nextValue: () -> [String: CGRect]) {
        value.merge(nextValue()) { $1 }
    }
}

private extension View {
    func trackRect(_ name: String) -> some View {
        background(GeometryReader { proxy in
            Color.clear.preference(key: RectKey.self, value: [name: proxy.frame(in: .named("parity.dt.space"))])
        })
    }
}

struct DynamicTypeScreen: View {
    private struct SizeOption {
        let name: String
        let size: DynamicTypeSize
    }

    private let options: [SizeOption] = [
        SizeOption(name: "xSmall", size: .xSmall),
        SizeOption(name: "large", size: .large),
        SizeOption(name: "xxxLarge", size: .xxxLarge),
        SizeOption(name: "ax5", size: .accessibility5),
    ]

    @StateObject private var store = ParityReceiptStore()
    @State private var index = 1
    @State private var rects: [String: CGRect] = [:]

    private let bodyText = "A deliberately long deterministic paragraph that must wrap onto several lines and truncate cleanly at three lines without overlapping the badge or icon beside it."

    var body: some View {
        let option = options[index]
        ParityReceiptScaffold(receiptID: "parity.dt.receipt", store: store) {
            VStack(spacing: 8) {
                HStack(spacing: 6) {
                    ForEach(options.indices, id: \.self) { i in
                        Button(options[i].name) { index = i }
                            .buttonStyle(.bordered)
                            .accessibilityIdentifier("parity.dt.size.\(options[i].name)")
                    }
                }
                .font(.caption)
                .dynamicTypeSize(.large)
                .padding(.top, 6)
                ScrollView {
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(0..<3, id: \.self) { row in
                            HStack(alignment: .top, spacing: 8) {
                                Image(systemName: "star.fill")
                                    .frame(width: 28)
                                    .trackRect("icon\(row)")
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Row \(row) title that can wrap")
                                        .font(.headline)
                                        .lineLimit(2)
                                        .trackRect("title\(row)")
                                        .accessibilityIdentifier("parity.dt.title.\(row)")
                                    Text(bodyText)
                                        .font(.subheadline)
                                        .lineLimit(3)
                                        .truncationMode(.tail)
                                        .trackRect("body\(row)")
                                        .accessibilityIdentifier("parity.dt.body.\(row)")
                                }
                                Spacer(minLength: 4)
                                Text("99+")
                                    .font(.caption.bold())
                                    .padding(4)
                                    .background(Capsule().fill(Color.red.opacity(0.2)))
                                    .trackRect("badge\(row)")
                            }
                        }
                    }
                    .padding(12)
                }
                .coordinateSpace(name: "parity.dt.space")
                .onPreferenceChange(RectKey.self) { value in
                    rects = value
                    publish(value)
                }
            }
        }
        .dynamicTypeSize(option.size)
        .onChange(of: index) { _, _ in DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { publish(rects) } }
    }

    private func publish(_ rects: [String: CGRect]) {
        let option = options[index]
        var overlaps = 0
        for row in 0..<3 {
            let parts = ["icon", "title", "body", "badge"].compactMap { rects["\($0)\(row)"] }
            for i in 0..<parts.count {
                for j in (i + 1)..<max(parts.count, i + 1) where parts[i].insetBy(dx: 0.5, dy: 0.5).intersects(parts[j].insetBy(dx: 0.5, dy: 0.5)) {
                    overlaps += 1
                }
            }
        }
        let bodyHeights = (0..<3).map { ParityReceipt.r(rects["body\($0)"]?.height ?? -1) }
        let titleHeights = (0..<3).map { ParityReceipt.r(rects["title\($0)"]?.height ?? -1) }
        let lineHeight = UIFont.preferredFont(forTextStyle: .subheadline).lineHeight
        store.merge([
            "size": option.name,
            "overlaps": overlaps,
            "tracked": rects.count,
            "body_h": bodyHeights,
            "title_h": titleHeights,
            "badge_w": ParityReceipt.r(rects["badge0"]?.width ?? -1),
            "body_w": ParityReceipt.r(rects["body0"]?.width ?? -1),
            "system_category": UIApplication.shared.preferredContentSizeCategory.rawValue,
            "subheadline_line_h": ParityReceipt.r(lineHeight),
        ])
    }
}
