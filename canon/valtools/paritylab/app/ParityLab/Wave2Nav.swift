// Wave2Nav.swift (Lab 2, ParityLab Wave 2): push-pop, reduced-motion, interactive-cancel.
import SwiftUI
import UIKit

// --------------------------------------------------------------------------------------------------------------- push-pop
final class DepthTableVC: UITableViewController {
    let depth: Int
    var onScrollSettled: (() -> Void)?

    init(depth: Int) {
        self.depth = depth
        super.init(style: .plain)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func viewDidLoad() {
        super.viewDidLoad()
        title = "Depth \(depth)"
        navigationItem.largeTitleDisplayMode = .always
        tableView.accessibilityIdentifier = "parity.push.table.\(depth)"
        tableView.register(UITableViewCell.self, forCellReuseIdentifier: "cell")
    }

    override func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { 40 }

    override func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        let cell = tableView.dequeueReusableCell(withIdentifier: "cell", for: indexPath)
        var content = cell.defaultContentConfiguration()
        content.text = indexPath.row == 0 ? "Push Deeper" : "Filler row \(indexPath.row)"
        cell.contentConfiguration = content
        cell.accessibilityIdentifier = indexPath.row == 0 ? "parity.push.deeper" : "parity.push.row.\(indexPath.row)"
        return cell
    }

    override func tableView(_ tableView: UITableView, didSelectRowAt indexPath: IndexPath) {
        tableView.deselectRow(at: indexPath, animated: false)
        guard indexPath.row == 0, depth < 4 else { return }
        navigationController?.pushViewController(DepthTableVC(depth: depth + 1), animated: true)
    }

    override func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { onScrollSettled?() }

    override func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) {
        if !decelerate { onScrollSettled?() }
    }
}

final class PushPopNavController: UINavigationController, UINavigationControllerDelegate {
    let store: ParityReceiptStore
    private var pushes = 0
    private var pops = 0
    private var lastDepth = 1

    init(store: ParityReceiptStore) {
        self.store = store
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func viewDidLoad() {
        super.viewDidLoad()
        delegate = self
        navigationBar.prefersLargeTitles = true
        let root = makeLevel(depth: 0)
        setViewControllers([root], animated: false)
    }

    private func makeLevel(depth: Int) -> DepthTableVC {
        let vc = DepthTableVC(depth: depth)
        vc.onScrollSettled = { [weak self] in self?.measure("scroll") }
        let rootButton = UIBarButtonItem(title: "Root", image: nil, primaryAction: UIAction { [weak self] _ in
            self?.popToRootViewController(animated: true)
        })
        rootButton.accessibilityIdentifier = "parity.push.to_root"
        vc.navigationItem.rightBarButtonItem = rootButton
        return vc
    }

    override func pushViewController(_ viewController: UIViewController, animated: Bool) {
        if let table = viewController as? DepthTableVC, table.navigationItem.rightBarButtonItem == nil {
            table.onScrollSettled = { [weak self] in self?.measure("scroll") }
            let rootButton = UIBarButtonItem(title: "Root", image: nil, primaryAction: UIAction { [weak self] _ in
                self?.popToRootViewController(animated: true)
            })
            rootButton.accessibilityIdentifier = "parity.push.to_root"
            table.navigationItem.rightBarButtonItem = rootButton
        }
        super.pushViewController(viewController, animated: animated)
    }

    func navigationController(_ navigationController: UINavigationController, didShow viewController: UIViewController, animated: Bool) {
        let depth = viewControllers.count
        if depth > lastDepth { pushes += depth - lastDepth }
        if depth < lastDepth { pops += lastDepth - depth }
        lastDepth = depth
        measure("shown")
    }

    private func measure(_ reason: String) {
        let top = topViewController as? DepthTableVC
        let table = top?.tableView
        store.merge([
            "reason": reason,
            "depth": viewControllers.count,
            "title": top?.title ?? "",
            "back_title": navigationBar.backItem?.title ?? "none",
            "pushes": pushes,
            "pops": pops,
            "nav_bar_h": ParityReceipt.r(navigationBar.frame.height),
            "large_title": navigationBar.prefersLargeTitles,
            "scroll_y": ParityReceipt.r(table?.contentOffset.y ?? 0),
            "collapsed": navigationBar.frame.height < 70,
        ])
    }
}

struct PushPopScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.push.receipt") { store in PushPopNavController(store: store) }
    }
}

// ----------------------------------------------------------------------------------------------------------- reduced-motion
struct ReducedMotionScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @Environment(\.accessibilityReduceMotion) private var envReduceMotion
    @State private var moved = false
    @State private var forced = false
    @State private var runs = 0
    @State private var statusChanges = 0

    private var reduced: Bool { forced || UIAccessibility.isReduceMotionEnabled }
    private var duration: Double { reduced ? 0 : 0.4 }

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.rm.receipt", store: store) {
            VStack(alignment: .leading, spacing: 18) {
                RoundedRectangle(cornerRadius: 12)
                    .fill(Color.indigo)
                    .frame(width: 72, height: 72)
                    .offset(x: moved ? 200 : 0)
                    .opacity(moved && reduced ? 0.5 : 1)
                    .animation(reduced ? .easeInOut(duration: 0.0) : .spring(response: 0.4, dampingFraction: 0.6), value: moved)
                    .accessibilityElement()
                    .accessibilityLabel("Motion Box")
                    .accessibilityIdentifier("parity.rm.box")
                HStack(spacing: 12) {
                    Button("Animate") { animate() }
                        .buttonStyle(.borderedProminent)
                        .accessibilityIdentifier("parity.rm.animate")
                    Button(forced ? "Unforce" : "Force Reduced") {
                        forced.toggle()
                        publish("force")
                    }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.rm.force")
                }
                Spacer()
            }
            .padding(20)
        }
        .onAppear {
            store.reset([:])
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { publish("appear") }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIAccessibility.reduceMotionStatusDidChangeNotification)) { _ in
            statusChanges += 1
            publish("status_change")
        }
    }

    private func animate() {
        runs += 1
        moved.toggle()
        publish("animate")
    }

    private func publish(_ reason: String) {
        store.merge([
            "reason": reason,
            "reduce_motion": UIAccessibility.isReduceMotionEnabled,
            "env_reduce_motion": envReduceMotion,
            "reduce_transparency": UIAccessibility.isReduceTransparencyEnabled,
            "prefers_crossfade": UIAccessibility.prefersCrossFadeTransitions,
            "bold_text": UIAccessibility.isBoldTextEnabled,
            "forced": forced,
            "branch": reduced ? "reduced" : "full",
            "duration_s": duration,
            "moved": moved,
            "runs": runs,
            "status_changes": statusChanges,
        ])
    }
}

// ------------------------------------------------------------------------------------------------------- interactive-cancel
final class InteractiveRootVC: UIViewController {
    var onPush: () -> Void = {}

    override func viewDidLoad() {
        super.viewDidLoad()
        title = "Root"
        view.backgroundColor = UIColor.systemGray6
        var configuration = UIButton.Configuration.borderedProminent()
        configuration.title = "Push Detail"
        let button = UIButton(configuration: configuration, primaryAction: UIAction { [weak self] _ in self?.onPush() })
        button.accessibilityIdentifier = "parity.ic.push"
        button.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(button)
        NSLayoutConstraint.activate([
            button.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            button.centerYAnchor.constraint(equalTo: view.centerYAnchor, constant: -120),
        ])
    }
}

final class InteractiveDetailVC: UIViewController {
    let toggle = UISwitch()
    let stepper = UIStepper()
    let countLabel = UILabel()
    var willDisappear = 0
    var didDisappear = 0
    var willAppear = 0
    var lastInteractiveCancelled: Bool?
    var onEvent: () -> Void = {}

    override func viewDidLoad() {
        super.viewDidLoad()
        title = "Detail"
        view.backgroundColor = UIColor.systemYellow.withAlphaComponent(0.35)
        toggle.accessibilityIdentifier = "parity.ic.toggle"
        stepper.accessibilityIdentifier = "parity.ic.stepper"
        stepper.minimumValue = 0
        stepper.maximumValue = 10
        countLabel.text = "count=0"
        countLabel.accessibilityIdentifier = "parity.ic.count"
        stepper.addAction(UIAction { [weak self] _ in
            guard let self = self else { return }
            self.countLabel.text = "count=\(Int(self.stepper.value))"
            self.onEvent()
        }, for: .valueChanged)
        toggle.addAction(UIAction { [weak self] _ in self?.onEvent() }, for: .valueChanged)
        let stack = UIStackView(arrangedSubviews: [toggle, stepper, countLabel])
        stack.axis = .vertical
        stack.spacing = 18
        stack.alignment = .center
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: view.centerYAnchor, constant: -80),
        ])
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        willAppear += 1
        onEvent()
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        willDisappear += 1
        transitionCoordinator?.notifyWhenInteractionChanges { [weak self] context in
            self?.lastInteractiveCancelled = context.isCancelled
            self?.onEvent()
        }
        onEvent()
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        didDisappear += 1
        onEvent()
    }
}

final class InteractiveCancelNav: UINavigationController {
    let store: ParityReceiptStore
    private weak var detail: InteractiveDetailVC?

    init(store: ParityReceiptStore) {
        self.store = store
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func viewDidLoad() {
        super.viewDidLoad()
        let root = InteractiveRootVC()
        root.onPush = { [weak self] in self?.pushDetail() }
        setViewControllers([root], animated: false)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in self?.measure("appear") }
    }

    private func pushDetail() {
        let detail = InteractiveDetailVC()
        detail.onEvent = { [weak self] in
            DispatchQueue.main.async { self?.measure("event") }
        }
        self.detail = detail
        pushViewController(detail, animated: true)
    }

    private func measure(_ reason: String) {
        var fields: [String: Any] = [
            "reason": reason,
            "depth": viewControllers.count,
            "top": topViewController?.title ?? "",
            "gesture_enabled": interactivePopGestureRecognizer?.isEnabled ?? false,
        ]
        if let detail = detail {
            fields["toggle_on"] = detail.toggle.isOn
            fields["count"] = Int(detail.stepper.value)
            fields["will_appear"] = detail.willAppear
            fields["will_disappear"] = detail.willDisappear
            fields["did_disappear"] = detail.didDisappear
            if let cancelled = detail.lastInteractiveCancelled { fields["cancelled"] = cancelled }
            fields["detail_in_window"] = detail.view.window != nil
        }
        store.merge(fields)
    }
}

struct InteractiveCancelScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.ic.receipt") { store in InteractiveCancelNav(store: store) }
    }
}
