// Wave2Layout.swift (Lab 2, ParityLab Wave 2): table-footer, glass-toolbar.
import SwiftUI
import UIKit

// ---------------------------------------------------------------------------------------------------------- table-footer
final class TableFooterCell: UITableViewCell {
    let body = UILabel()

    override init(style: UITableViewCell.CellStyle, reuseIdentifier: String?) {
        super.init(style: style, reuseIdentifier: reuseIdentifier)
        body.numberOfLines = 0
        body.font = UIFont.preferredFont(forTextStyle: .body)
        body.adjustsFontForContentSizeCategory = true
        body.translatesAutoresizingMaskIntoConstraints = false
        contentView.addSubview(body)
        NSLayoutConstraint.activate([
            body.topAnchor.constraint(equalTo: contentView.topAnchor, constant: 10),
            body.bottomAnchor.constraint(equalTo: contentView.bottomAnchor, constant: -10),
            body.leadingAnchor.constraint(equalTo: contentView.leadingAnchor, constant: 16),
            body.trailingAnchor.constraint(equalTo: contentView.trailingAnchor, constant: -16),
        ])
        isAccessibilityElement = true
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }
}

/// UITableView with sticky section headers, self-sizing rows of deterministic height and a footer inset.
final class TableFooterVC: ParityBaseVC, UITableViewDataSource, UITableViewDelegate {
    private let table = UITableView(frame: .zero, style: .plain)
    private var lineCounts: [[Int]] = []
    private var taps = 0
    private var lastTapped = "none"
    private let footerView = UIView(frame: CGRect(x: 0, y: 0, width: 320, height: 88))
    private let sections = 3
    private let rowsPerSection = 14

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        var rng = ParityPRNG()
        lineCounts = (0..<sections).map { _ in (0..<rowsPerSection).map { _ in 1 + Int(rng.next() % 4) } }

        table.translatesAutoresizingMaskIntoConstraints = false
        table.dataSource = self
        table.delegate = self
        table.register(TableFooterCell.self, forCellReuseIdentifier: "cell")
        table.rowHeight = UITableView.automaticDimension
        table.estimatedRowHeight = 60
        table.sectionHeaderHeight = 32
        table.contentInset = UIEdgeInsets(top: 0, left: 0, bottom: 24, right: 0)
        table.accessibilityIdentifier = "parity.table.list"

        let footerLabel = UILabel(frame: footerView.bounds)
        footerLabel.text = "End of list"
        footerLabel.textAlignment = .center
        footerLabel.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        footerLabel.isAccessibilityElement = true
        footerLabel.accessibilityIdentifier = "parity.table.footer"
        footerView.backgroundColor = .systemGray6
        footerView.addSubview(footerLabel)
        footerView.autoresizingMask = [.flexibleWidth]
        table.tableFooterView = footerView

        let buttons = makeButtonRow([
            makeButton("Top", id: "parity.table.scroll_top") { [weak self] in self?.scroll(to: .top) },
            makeButton("Mid", id: "parity.table.scroll_mid") { [weak self] in self?.scroll(to: .mid) },
            makeButton("End", id: "parity.table.scroll_end") { [weak self] in self?.scroll(to: .end) },
        ])
        view.addSubview(buttons)
        view.addSubview(table)
        NSLayoutConstraint.activate([
            buttons.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 4),
            buttons.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 8),
            table.topAnchor.constraint(equalTo: buttons.bottomAnchor, constant: 4),
            table.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            table.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            table.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in self?.measure("appear") }
    }

    private enum Target { case top, mid, end }

    private func scroll(to target: Target) {
        table.layoutIfNeeded()
        let inset = table.adjustedContentInset
        let minY = -inset.top
        let maxY = max(minY, table.contentSize.height - table.bounds.height + inset.bottom)
        let y: CGFloat
        switch target {
        case .top: y = minY
        case .mid: y = min(maxY, minY + 600)
        case .end: y = maxY
        }
        table.setContentOffset(CGPoint(x: 0, y: y), animated: false)
        table.layoutIfNeeded()
        measure("scroll_\(target)")
    }

    private static func findView(in root: UIView, id: String) -> UIView? {
        if root.accessibilityIdentifier == id { return root }
        for sub in root.subviews { if let hit = findView(in: sub, id: id) { return hit } }
        return nil
    }

    private func measure(_ reason: String) {
        table.layoutIfNeeded()
        let inset = table.adjustedContentInset
        var pinned = -1
        for s in 0..<sections {
            // viewForHeaderInSection returns a plain UIView, which headerView(forSection:) never returns (it only
            // vends UITableViewHeaderFooterView), so find the header by its identifier and measure it in table space.
            if let header = Self.findView(in: table, id: "parity.table.header.\(s)") {
                let screenTop = header.convert(header.bounds, to: table).minY - table.contentOffset.y - inset.top
                if abs(screenTop) < 0.5 { pinned = s }
            }
        }
        let visible = (table.indexPathsForVisibleRows ?? []).prefix(6)
        let heights = visible.map { ParityReceipt.r(table.rectForRow(at: $0).height) }
        let first = visible.first
        publish([
            "reason": reason,
            "rows": sections * rowsPerSection,
            "offset_y": ParityReceipt.r(table.contentOffset.y),
            "content_h": ParityReceipt.r(table.contentSize.height),
            "inset_bottom": ParityReceipt.r(table.contentInset.bottom),
            "adjusted_top": ParityReceipt.r(inset.top),
            "footer_minY": ParityReceipt.r(table.tableFooterView?.frame.minY ?? -1),
            "footer_h": ParityReceipt.r(table.tableFooterView?.frame.height ?? -1),
            "pinned_section": pinned,
            "first_visible": first.map { "\($0.section).\($0.row)" } ?? "none",
            "visible_heights": heights,
            "taps": taps,
            "tapped": lastTapped,
            "scale": ParityReceipt.r(UIScreen.main.scale),
        ])
    }

    func numberOfSections(in tableView: UITableView) -> Int { sections }

    func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { rowsPerSection }

    func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        guard let cell = tableView.dequeueReusableCell(withIdentifier: "cell", for: indexPath) as? TableFooterCell else {
            return UITableViewCell()
        }
        let lines = lineCounts[indexPath.section][indexPath.row]
        let rows = (1...lines).map { "Row \(indexPath.section).\(indexPath.row) line \($0) deterministic wrap" }
        let text = rows.joined(separator: "\n")
        cell.body.text = text
        cell.accessibilityLabel = text
        cell.accessibilityIdentifier = "parity.table.row.\(indexPath.section).\(indexPath.row)"
        return cell
    }

    func tableView(_ tableView: UITableView, viewForHeaderInSection section: Int) -> UIView? {
        let container = UIView()
        container.backgroundColor = .systemGray5
        let label = UILabel()
        label.text = "Section \(section)"
        label.font = UIFont.preferredFont(forTextStyle: .headline)
        label.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(label)
        NSLayoutConstraint.activate([
            label.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 16),
            label.centerYAnchor.constraint(equalTo: container.centerYAnchor),
        ])
        container.isAccessibilityElement = true
        container.accessibilityLabel = "Section \(section)"
        container.accessibilityIdentifier = "parity.table.header.\(section)"
        container.accessibilityTraits = .header
        return container
    }

    func tableView(_ tableView: UITableView, heightForHeaderInSection section: Int) -> CGFloat { 32 }

    func tableView(_ tableView: UITableView, didSelectRowAt indexPath: IndexPath) {
        taps += 1
        lastTapped = "\(indexPath.section).\(indexPath.row)"
        tableView.deselectRow(at: indexPath, animated: false)
        measure("tap")
    }

    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { measure("decel") }

    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) {
        if !decelerate { measure("drag") }
    }
}

struct TableFooterScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.table.receipt") { store in TableFooterVC(store: store) }
    }
}

// --------------------------------------------------------------------------------------------------------- glass-toolbar
final class GradientBandView: UIView {
    override class var layerClass: AnyClass { CAGradientLayer.self }

    init(colors: [UIColor], height: CGFloat) {
        super.init(frame: CGRect(x: 0, y: 0, width: 100, height: height))
        if let gradient = layer as? CAGradientLayer {
            gradient.colors = colors.map { $0.cgColor }
            gradient.startPoint = CGPoint(x: 0, y: 0)
            gradient.endPoint = CGPoint(x: 1, y: 1)
        }
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }
}

/// Vivid scrolling gradients with layered cards: the backdrop the glass bars must sample.
final class GlassBackdropVC: ParityBaseVC, UIScrollViewDelegate {
    private let scroll = UIScrollView()
    private let content = UIView()
    private let bandHeight: CGFloat = 320
    private let palettes: [[UIColor]] = [
        [UIColor(red: 1.0, green: 0.15, blue: 0.35, alpha: 1), UIColor(red: 1.0, green: 0.75, blue: 0.0, alpha: 1)],
        [UIColor(red: 0.0, green: 0.85, blue: 0.55, alpha: 1), UIColor(red: 0.0, green: 0.35, blue: 1.0, alpha: 1)],
        [UIColor(red: 0.65, green: 0.0, blue: 1.0, alpha: 1), UIColor(red: 1.0, green: 0.2, blue: 0.7, alpha: 1)],
        [UIColor(red: 0.05, green: 0.05, blue: 0.1, alpha: 1), UIColor(red: 0.95, green: 0.95, blue: 1.0, alpha: 1)],
        [UIColor(red: 1.0, green: 0.4, blue: 0.0, alpha: 1), UIColor(red: 0.0, green: 0.9, blue: 0.9, alpha: 1)],
    ]
    private let tabIndex: Int
    private let showNavigation: Bool

    init(store: ParityReceiptStore, tabIndex: Int, showNavigation: Bool) {
        self.tabIndex = tabIndex
        self.showNavigation = showNavigation
        super.init(store: store)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        title = tabIndex == 0 ? "Glass Bars" : "Cards"
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.contentInsetAdjustmentBehavior = .always
        scroll.delegate = self
        scroll.accessibilityIdentifier = "parity.glassbars.scroll.\(tabIndex)"
        view.addSubview(scroll)
        NSLayoutConstraint.activate([
            scroll.topAnchor.constraint(equalTo: view.topAnchor),
            scroll.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            scroll.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: view.trailingAnchor),
        ])
        content.translatesAutoresizingMaskIntoConstraints = false
        scroll.addSubview(content)
        NSLayoutConstraint.activate([
            content.topAnchor.constraint(equalTo: scroll.contentLayoutGuide.topAnchor),
            content.bottomAnchor.constraint(equalTo: scroll.contentLayoutGuide.bottomAnchor),
            content.leadingAnchor.constraint(equalTo: scroll.contentLayoutGuide.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: scroll.contentLayoutGuide.trailingAnchor),
            content.widthAnchor.constraint(equalTo: scroll.frameLayoutGuide.widthAnchor),
            content.heightAnchor.constraint(equalToConstant: bandHeight * CGFloat(palettes.count)),
        ])
        for (index, colors) in palettes.enumerated() {
            let band = GradientBandView(colors: colors, height: bandHeight)
            band.translatesAutoresizingMaskIntoConstraints = false
            content.addSubview(band)
            NSLayoutConstraint.activate([
                band.topAnchor.constraint(equalTo: content.topAnchor, constant: bandHeight * CGFloat(index)),
                band.heightAnchor.constraint(equalToConstant: bandHeight),
                band.leadingAnchor.constraint(equalTo: content.leadingAnchor),
                band.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            ])
            let card = UIView()
            card.translatesAutoresizingMaskIntoConstraints = false
            card.backgroundColor = UIColor.white.withAlphaComponent(0.78)
            card.layer.cornerRadius = 20
            let label = UILabel()
            label.text = "Card \(index)"
            label.font = UIFont.preferredFont(forTextStyle: .title2)
            label.textColor = .black
            label.translatesAutoresizingMaskIntoConstraints = false
            card.addSubview(label)
            content.addSubview(card)
            NSLayoutConstraint.activate([
                card.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 24 + CGFloat(index % 3) * 18),
                card.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -24),
                card.centerYAnchor.constraint(equalTo: band.centerYAnchor),
                card.heightAnchor.constraint(equalToConstant: 140),
                label.centerXAnchor.constraint(equalTo: card.centerXAnchor),
                label.centerYAnchor.constraint(equalTo: card.centerYAnchor),
            ])
        }
        guard showNavigation else { return }
        navigationItem.leftBarButtonItem = UIBarButtonItem(title: "Push", image: nil, primaryAction: UIAction { [weak self] _ in self?.pushDetail() })
        navigationItem.leftBarButtonItem?.accessibilityIdentifier = "parity.glassbars.push"
        navigationItem.rightBarButtonItem = UIBarButtonItem(title: "Present", image: nil, primaryAction: UIAction { [weak self] _ in self?.presentModal() })
        navigationItem.rightBarButtonItem?.accessibilityIdentifier = "parity.glassbars.present"
        func tool(_ title: String, _ id: String) -> UIBarButtonItem {
            let item = UIBarButtonItem(title: title, image: nil, primaryAction: UIAction { _ in })
            item.accessibilityIdentifier = id
            return item
        }
        toolbarItems = [
            tool("Tool A", "parity.glassbars.tool.a"),
            UIBarButtonItem(systemItem: .flexibleSpace, primaryAction: nil, menu: nil),
            tool("Tool B", "parity.glassbars.tool.b"),
            UIBarButtonItem(systemItem: .flexibleSpace, primaryAction: nil, menu: nil),
            tool("Tool C", "parity.glassbars.tool.c"),
        ]
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in self?.measure("appear") }
    }

    private func pushDetail() {
        let detail = UIViewController()
        detail.title = "Pushed"
        detail.view.backgroundColor = UIColor(red: 0.1, green: 0.4, blue: 0.9, alpha: 1)
        let item = UIBarButtonItem(title: "Info", image: nil, primaryAction: UIAction { _ in })
        item.accessibilityIdentifier = "parity.glassbars.pushed.info"
        detail.navigationItem.rightBarButtonItem = item
        detail.toolbarItems = [UIBarButtonItem(title: "Pushed Tool", image: nil, primaryAction: UIAction { _ in })]
        navigationController?.pushViewController(detail, animated: true)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in self?.measure("pushed") }
    }

    private func presentModal() {
        let modal = UIViewController()
        modal.title = "Presented"
        modal.view.backgroundColor = UIColor(red: 0.9, green: 0.3, blue: 0.1, alpha: 1)
        let done = UIBarButtonItem(title: "Done", image: nil, primaryAction: UIAction { [weak self] _ in
            self?.dismiss(animated: true)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { self?.measure("dismissed") }
        })
        done.accessibilityIdentifier = "parity.glassbars.modal.done"
        modal.navigationItem.rightBarButtonItem = done
        let nav = UINavigationController(rootViewController: modal)
        nav.modalPresentationStyle = .fullScreen
        present(nav, animated: true)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
            guard let self = self else { return }
            var extra: [String: Any] = [:]
            extra["modal_bar_items"] = nav.navigationBar.items?.last?.rightBarButtonItems?.count ?? -1
            extra["modal_nav_bar"] = ParityReceipt.windowRect(nav.navigationBar)
            self.publish(extra)
            self.measure("presented")
        }
    }

    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { measure("decel") }

    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) {
        if !decelerate { measure("drag") }
    }

    private func measure(_ reason: String) {
        guard let tab = tabBarController else { return }
        let nav = navigationController
        var fields: [String: Any] = [
            "reason": reason,
            "tab": tab.selectedIndex,
            "tab_items": tab.tabBar.items?.count ?? -1,
            "tab_bar": ParityReceipt.windowRect(tab.tabBar),
            "scroll_y": ParityReceipt.r(scroll.contentOffset.y),
            "presented": presentedViewController != nil,
        ]
        if let nav = nav {
            fields["depth"] = nav.viewControllers.count
            fields["top_title"] = nav.topViewController?.title ?? ""
            fields["nav_bar"] = ParityReceipt.windowRect(nav.navigationBar)
            fields["nav_items_right"] = nav.navigationBar.items?.last?.rightBarButtonItems?.count ?? 0
            fields["toolbar_hidden"] = nav.isToolbarHidden
            fields["toolbar"] = ParityReceipt.windowRect(nav.toolbar)
            fields["toolbar_items"] = nav.topViewController?.toolbarItems?.count ?? 0
        }
        publish(fields)
    }
}

final class GlassTabBarController: UITabBarController, UITabBarControllerDelegate {
    let store: ParityReceiptStore

    init(store: ParityReceiptStore) {
        self.store = store
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func viewDidLoad() {
        super.viewDidLoad()
        delegate = self
        let first = GlassBackdropVC(store: store, tabIndex: 0, showNavigation: true)
        let firstNav = UINavigationController(rootViewController: first)
        firstNav.isToolbarHidden = false
        firstNav.tabBarItem = UITabBarItem(title: "Bars", image: UIImage(systemName: "rectangle.stack.fill"), tag: 0)
        firstNav.tabBarItem.accessibilityIdentifier = "parity.glassbars.tab.0"
        let second = GlassBackdropVC(store: store, tabIndex: 1, showNavigation: false)
        let secondNav = UINavigationController(rootViewController: second)
        secondNav.tabBarItem = UITabBarItem(title: "Cards", image: UIImage(systemName: "square.stack.3d.up.fill"), tag: 1)
        secondNav.tabBarItem.accessibilityIdentifier = "parity.glassbars.tab.1"
        viewControllers = [firstNav, secondNav]
    }

    func tabBarController(_ tabBarController: UITabBarController, didSelect viewController: UIViewController) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
            guard let self = self else { return }
            self.store.merge([
                "reason": "tab_select",
                "tab": self.selectedIndex,
                "tab_bar": ParityReceipt.windowRect(self.tabBar),
            ])
        }
    }
}

struct GlassToolbarScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.glassbars.receipt") { store in GlassTabBarController(store: store) }
    }
}
