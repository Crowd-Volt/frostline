// Wave2Scroll.swift (Lab 2, ParityLab Wave 2): drag-coast, bounce-inset, nested-pan, scroll-under-load.
// Real UIScrollView/UIKit physics only: the receipt records the exact numbers a Frostline run must reproduce.
import SwiftUI
import UIKit

private func tickedContent(in scroll: UIScrollView, rows: Int, rowHeight: CGFloat, prefix: String) -> UIView {
    let content = UIView()
    content.translatesAutoresizingMaskIntoConstraints = false
    scroll.addSubview(content)
    NSLayoutConstraint.activate([
        content.topAnchor.constraint(equalTo: scroll.contentLayoutGuide.topAnchor),
        content.bottomAnchor.constraint(equalTo: scroll.contentLayoutGuide.bottomAnchor),
        content.leadingAnchor.constraint(equalTo: scroll.contentLayoutGuide.leadingAnchor),
        content.trailingAnchor.constraint(equalTo: scroll.contentLayoutGuide.trailingAnchor),
        content.widthAnchor.constraint(equalTo: scroll.frameLayoutGuide.widthAnchor),
        content.heightAnchor.constraint(equalToConstant: rowHeight * CGFloat(rows)),
    ])
    for i in 0..<rows {
        let label = UILabel()
        label.text = "\(prefix) tick \(i)"
        label.font = UIFont.monospacedSystemFont(ofSize: 14, weight: .regular)
        label.backgroundColor = i % 2 == 0 ? UIColor.systemGray6 : UIColor.systemGray5
        label.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(label)
        NSLayoutConstraint.activate([
            label.topAnchor.constraint(equalTo: content.topAnchor, constant: rowHeight * CGFloat(i)),
            label.heightAnchor.constraint(equalToConstant: rowHeight),
            label.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            label.trailingAnchor.constraint(equalTo: content.trailingAnchor),
        ])
    }
    return content
}

// ------------------------------------------------------------------------------------------------------------- drag-coast
final class DragCoastVC: ParityBaseVC, UIScrollViewDelegate {
    private let scroll = UIScrollView()
    private var events: [String] = []
    private var dragStartY: Double = 0
    private var releaseVelocity: Double = 0
    private var targetY: Double = 0
    private var scrollCallbacksAfterRelease = 0
    private var released = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.delegate = self
        scroll.decelerationRate = .normal
        scroll.accessibilityIdentifier = "parity.coast.scroll"
        view.addSubview(scroll)
        NSLayoutConstraint.activate([
            scroll.topAnchor.constraint(equalTo: view.topAnchor),
            scroll.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            scroll.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: view.trailingAnchor),
        ])
        _ = tickedContent(in: scroll, rows: 400, rowHeight: 50, prefix: "coast")
        let reset = makeButton("Top", id: "parity.coast.top") { [weak self] in
            guard let self = self else { return }
            self.scroll.setContentOffset(CGPoint(x: 0, y: -self.scroll.adjustedContentInset.top), animated: false)
            self.events = []
            self.snapshot("reset")
        }
        reset.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(reset)
        NSLayoutConstraint.activate([
            reset.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -8),
            reset.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -8),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        snapshot("appear")
    }

    private func snapshot(_ reason: String) {
        publish([
            "reason": reason,
            "events": events.joined(separator: ","),
            "offset_y": ParityReceipt.r(scroll.contentOffset.y),
            "drag_start_y": ParityReceipt.r(dragStartY),
            "release_velocity": ParityReceipt.r(releaseVelocity),
            "target_y": ParityReceipt.r(targetY),
            "scrolls_after_release": scrollCallbacksAfterRelease,
            "content_h": ParityReceipt.r(scroll.contentSize.height),
            "decel_rate": ParityReceipt.r(scroll.decelerationRate.rawValue),
            "scale": ParityReceipt.r(UIScreen.main.scale),
        ])
    }

    func scrollViewWillBeginDragging(_ scrollView: UIScrollView) {
        events = ["begin"]
        dragStartY = Double(scrollView.contentOffset.y)
        scrollCallbacksAfterRelease = 0
        released = false
    }

    func scrollViewWillEndDragging(_ scrollView: UIScrollView, withVelocity velocity: CGPoint, targetContentOffset: UnsafeMutablePointer<CGPoint>) {
        events.append("end")
        releaseVelocity = Double(velocity.y)
        targetY = Double(targetContentOffset.pointee.y)
        released = true
    }

    func scrollViewDidScroll(_ scrollView: UIScrollView) {
        if released { scrollCallbacksAfterRelease += 1 }
    }

    func scrollViewWillBeginDecelerating(_ scrollView: UIScrollView) { events.append("decelBegin") }

    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) {
        events.append("decelEnd")
        snapshot("settled")
    }

    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) {
        if !decelerate { snapshot("settled_nodecel") }
    }
}

struct DragCoastScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.coast.receipt") { store in DragCoastVC(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------------ bounce-inset
final class BounceInsetVC: ParityBaseVC, UIScrollViewDelegate {
    private let scroll = UIScrollView()
    private var minY: CGFloat = 0
    private var maxOver: CGFloat = 0
    private var bounced = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.delegate = self
        scroll.alwaysBounceVertical = true
        scroll.bounces = true
        scroll.contentInsetAdjustmentBehavior = .always
        scroll.contentInset = UIEdgeInsets(top: 40, left: 0, bottom: 60, right: 0)
        scroll.accessibilityIdentifier = "parity.bounce.scroll"
        view.addSubview(scroll)
        NSLayoutConstraint.activate([
            scroll.topAnchor.constraint(equalTo: view.topAnchor),
            scroll.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            scroll.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: view.trailingAnchor),
        ])
        _ = tickedContent(in: scroll, rows: 24, rowHeight: 60, prefix: "bounce")
        let reset = makeButton("Reset", id: "parity.bounce.reset") { [weak self] in
            guard let self = self else { return }
            self.minY = 0
            self.maxOver = 0
            self.bounced = false
            self.scroll.setContentOffset(CGPoint(x: 0, y: -self.scroll.adjustedContentInset.top), animated: false)
            self.snapshot("reset")
        }
        reset.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(reset)
        NSLayoutConstraint.activate([
            reset.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -8),
            reset.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -8),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        scroll.setContentOffset(CGPoint(x: 0, y: -scroll.adjustedContentInset.top), animated: false)
        snapshot("appear")
    }

    private func snapshot(_ reason: String) {
        let adjusted = scroll.adjustedContentInset
        let restTop = -adjusted.top
        let restBottom = max(restTop, scroll.contentSize.height - scroll.bounds.height + adjusted.bottom)
        publish([
            "reason": reason,
            "offset_y": ParityReceipt.r(scroll.contentOffset.y),
            "rest_top_y": ParityReceipt.r(restTop),
            "rest_bottom_y": ParityReceipt.r(restBottom),
            "adjusted_top": ParityReceipt.r(adjusted.top),
            "adjusted_bottom": ParityReceipt.r(adjusted.bottom),
            "inset_top": ParityReceipt.r(scroll.contentInset.top),
            "safe_top": ParityReceipt.r(scroll.safeAreaInsets.top),
            "min_y": ParityReceipt.r(minY),
            "max_over": ParityReceipt.r(maxOver),
            "overscrolled": bounced,
            "at_rest": abs(scroll.contentOffset.y - restTop) < 0.5 || abs(scroll.contentOffset.y - restBottom) < 0.5,
            "scale": ParityReceipt.r(UIScreen.main.scale),
        ])
    }

    func scrollViewDidScroll(_ scrollView: UIScrollView) {
        let adjusted = scrollView.adjustedContentInset
        let restTop = -adjusted.top
        let restBottom = max(restTop, scrollView.contentSize.height - scrollView.bounds.height + adjusted.bottom)
        minY = min(minY, scrollView.contentOffset.y)
        let over = max(restTop - scrollView.contentOffset.y, scrollView.contentOffset.y - restBottom)
        if over > maxOver { maxOver = over }
        if over > 1 { bounced = true }
    }

    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { snapshot("settled") }

    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) {
        if !decelerate { snapshot("settled_nodecel") }
    }
}

struct BounceInsetScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.bounce.receipt") { store in BounceInsetVC(store: store) }
    }
}

// -------------------------------------------------------------------------------------------------------------- nested-pan
final class NestedPanVC: ParityBaseVC, UIScrollViewDelegate {
    private let outer = UIScrollView()
    private let carousel = UIScrollView()
    private let pageWidth: CGFloat = 300
    private var events: [String] = []

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        outer.translatesAutoresizingMaskIntoConstraints = false
        outer.delegate = self
        outer.alwaysBounceVertical = true
        outer.accessibilityIdentifier = "parity.nested.outer"
        view.addSubview(outer)
        NSLayoutConstraint.activate([
            outer.topAnchor.constraint(equalTo: view.topAnchor),
            outer.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            outer.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            outer.trailingAnchor.constraint(equalTo: view.trailingAnchor),
        ])
        let content = UIView()
        content.translatesAutoresizingMaskIntoConstraints = false
        outer.addSubview(content)
        NSLayoutConstraint.activate([
            content.topAnchor.constraint(equalTo: outer.contentLayoutGuide.topAnchor),
            content.bottomAnchor.constraint(equalTo: outer.contentLayoutGuide.bottomAnchor),
            content.leadingAnchor.constraint(equalTo: outer.contentLayoutGuide.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: outer.contentLayoutGuide.trailingAnchor),
            content.widthAnchor.constraint(equalTo: outer.frameLayoutGuide.widthAnchor),
            content.heightAnchor.constraint(equalToConstant: 1400),
        ])
        carousel.translatesAutoresizingMaskIntoConstraints = false
        carousel.isPagingEnabled = true
        carousel.showsHorizontalScrollIndicator = false
        carousel.bounces = false
        carousel.delegate = self
        carousel.accessibilityIdentifier = "parity.nested.carousel"
        content.addSubview(carousel)
        NSLayoutConstraint.activate([
            carousel.topAnchor.constraint(equalTo: content.topAnchor, constant: 40),
            carousel.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            carousel.widthAnchor.constraint(equalToConstant: pageWidth),
            carousel.heightAnchor.constraint(equalToConstant: 180),
        ])
        let colors: [UIColor] = [.systemRed, .systemOrange, .systemGreen, .systemBlue, .systemPurple]
        for (i, color) in colors.enumerated() {
            let page = UILabel()
            page.text = "Page \(i)"
            page.textAlignment = .center
            page.backgroundColor = color
            page.textColor = .white
            page.font = UIFont.preferredFont(forTextStyle: .title1)
            page.frame = CGRect(x: CGFloat(i) * pageWidth, y: 0, width: pageWidth, height: 180)
            page.isAccessibilityElement = true
            page.accessibilityIdentifier = "parity.nested.page.\(i)"
            carousel.addSubview(page)
        }
        carousel.contentSize = CGSize(width: pageWidth * CGFloat(colors.count), height: 180)
        var previous: UIView = carousel
        for i in 0..<12 {
            let card = UILabel()
            card.text = "Vertical card \(i)"
            card.backgroundColor = UIColor.systemGray5
            card.translatesAutoresizingMaskIntoConstraints = false
            content.addSubview(card)
            NSLayoutConstraint.activate([
                card.topAnchor.constraint(equalTo: previous.bottomAnchor, constant: 16),
                card.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 12),
                card.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -12),
                card.heightAnchor.constraint(equalToConstant: 70),
            ])
            previous = card
        }
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        snapshot("appear")
    }

    private func snapshot(_ reason: String) {
        let page = Int((carousel.contentOffset.x / pageWidth).rounded())
        publish([
            "reason": reason,
            "page": page,
            "h_x": ParityReceipt.r(carousel.contentOffset.x),
            "v_y": ParityReceipt.r(outer.contentOffset.y),
            "v_scrolled": outer.contentOffset.y > 1,
            "events": events.suffix(10).joined(separator: ","),
        ])
    }

    func scrollViewWillBeginDragging(_ scrollView: UIScrollView) {
        events.append(scrollView === carousel ? "h-begin" : "v-begin")
    }

    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) {
        events.append(scrollView === carousel ? "h-end" : "v-end")
        snapshot("settled")
    }

    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) {
        if !decelerate {
            events.append(scrollView === carousel ? "h-end" : "v-end")
            snapshot("settled_nodecel")
        }
    }
}

struct NestedPanScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.nested.receipt") { store in NestedPanVC(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------- scroll-under-load
final class LoadCell: UITableViewCell {
    let title = UILabel()
    var boundRow = -1

    override init(style: UITableViewCell.CellStyle, reuseIdentifier: String?) {
        super.init(style: style, reuseIdentifier: reuseIdentifier)
        title.font = UIFont.monospacedSystemFont(ofSize: 13, weight: .regular)
        title.translatesAutoresizingMaskIntoConstraints = false
        contentView.addSubview(title)
        NSLayoutConstraint.activate([
            title.leadingAnchor.constraint(equalTo: contentView.leadingAnchor, constant: 12),
            title.trailingAnchor.constraint(equalTo: contentView.trailingAnchor, constant: -12),
            title.centerYAnchor.constraint(equalTo: contentView.centerYAnchor),
        ])
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }
}

/// Fast scroll while cells hydrate on a background queue and are recycled underneath the pending work.
final class ScrollUnderLoadVC: ParityBaseVC, UITableViewDataSource, UITableViewDelegate {
    private let table = UITableView(frame: .zero, style: .plain)
    private let totalRows = 3000
    private var hydrated = 0
    private var discarded = 0
    private var requested = 0
    private var link: CADisplayLink?
    private var lastTick: CFTimeInterval = 0
    private var frames = 0
    private var gapsOver50ms = 0
    private var maxGapMs = 0.0
    private let lock = NSLock()

    /// Deterministic payload for a row index; hydration must produce exactly this.
    static func checksum(_ row: Int) -> Int {
        var h: UInt64 = 1469598103934665603
        for byte in "row-\(row)".utf8 { h = (h ^ UInt64(byte)) &* 1099511628211 }
        return Int(h % 1_000_003)
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        table.translatesAutoresizingMaskIntoConstraints = false
        table.dataSource = self
        table.delegate = self
        table.rowHeight = 44
        table.register(LoadCell.self, forCellReuseIdentifier: "load")
        table.accessibilityIdentifier = "parity.load.table"
        view.addSubview(table)
        let measure = makeButton("Measure", id: "parity.load.measure") { [weak self] in self?.snapshot("measure") }
        measure.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(measure)
        NSLayoutConstraint.activate([
            table.topAnchor.constraint(equalTo: view.topAnchor),
            table.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            table.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            table.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            measure.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -8),
            measure.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -8),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        let link = CADisplayLink(target: self, selector: #selector(tick(_:)))
        link.add(to: .main, forMode: .common)
        self.link = link
        snapshot("appear")
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        link?.invalidate()
        link = nil
    }

    @objc private func tick(_ displayLink: CADisplayLink) {
        let now = displayLink.timestamp
        if lastTick > 0 {
            let gapMs = (now - lastTick) * 1000
            frames += 1
            if gapMs > 50 { gapsOver50ms += 1 }
            if gapMs > maxGapMs { maxGapMs = gapMs }
        }
        lastTick = now
    }

    func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { totalRows }

    func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        guard let cell = tableView.dequeueReusableCell(withIdentifier: "load", for: indexPath) as? LoadCell else {
            return UITableViewCell()
        }
        let row = indexPath.row
        cell.boundRow = row
        cell.title.text = "row \(row) hydrating"
        cell.accessibilityIdentifier = "parity.load.row.\(row)"
        requested += 1
        DispatchQueue.global(qos: .userInitiated).async { [weak self, weak cell] in
            // Deterministic CPU work standing in for decode/format: ~1 ms.
            var value = 0
            for _ in 0..<2000 { value = ScrollUnderLoadVC.checksum(row) }
            DispatchQueue.main.async {
                guard let self = self, let cell = cell else { return }
                if cell.boundRow == row {
                    cell.title.text = "row \(row) = \(value)"
                    self.hydrated += 1
                } else {
                    self.discarded += 1
                }
            }
        }
        return cell
    }

    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { settle("settled") }

    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate decelerate: Bool) {
        if !decelerate { settle("settled_nodecel") }
    }

    private func settle(_ reason: String) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in self?.snapshot(reason) }
    }

    private func snapshot(_ reason: String) {
        var visibleCount = 0
        var wrong = 0
        var pending = 0
        for case let cell as LoadCell in table.visibleCells {
            visibleCount += 1
            let expected = "row \(cell.boundRow) = \(ScrollUnderLoadVC.checksum(cell.boundRow))"
            if cell.title.text != expected {
                if cell.title.text?.hasSuffix("hydrating") == true { pending += 1 } else { wrong += 1 }
            }
        }
        publish([
            "reason": reason,
            "offset_y": ParityReceipt.r(table.contentOffset.y),
            "visible": visibleCount,
            "visible_wrong": wrong,
            "visible_pending": pending,
            "visible_all_hydrated": wrong == 0 && pending == 0 && visibleCount > 0,
            "requested": requested,
            "hydrated": hydrated,
            "discarded": discarded,
            "frames": frames,
            "gaps_over_50ms": gapsOver50ms,
            "max_gap_ms": ParityReceipt.r(maxGapMs),
            "total_rows": totalRows,
        ])
    }
}

struct ScrollUnderLoadScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.load.receipt") { store in ScrollUnderLoadVC(store: store) }
    }
}
