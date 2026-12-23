// The rows in UIKit. The new page is one big button, so a finger that lands on it is always seen.
import UIKit

final class Page: UIViewController, Stage, UITableViewDataSource, UITableViewDelegate {
    let row: Row
    var main: UIButton?, table: UITableView?, rows = (1...8).map { "Item \($0)" }
    let said = UILabel()
    var count = 0
    init(_ row: Row) { self.row = row; super.init(nibName: nil, bundle: nil); title = "Old" }
    required init?(coder: NSCoder) { fatalError() }

    func button(_ label: String, _ frame: CGRect, _ act: @escaping @MainActor () -> Void) -> UIButton {
        var c = UIButton.Configuration.filled(); c.title = label
        let b = UIButton(configuration: c, primaryAction: UIAction { _ in act() }); b.frame = frame; view.addSubview(b); return b
    }
    override func viewDidLoad() {
        super.viewDidLoad(); view.backgroundColor = .systemBackground
        said.frame = CGRect(x: 40, y: 160, width: 322, height: 40); said.text = "Ready \(row.id)"; view.addSubview(said)
        let place = CGRect(x: 101, y: 470, width: 200, height: 56)
        switch row.name.split(separator: "-").first.map(String.init) ?? "" {
        case "count":
            for (i, label) in ["Add", "Take"].enumerated() {
                _ = button(label, CGRect(x: 41 + 170 * i, y: 470, width: 150, height: 56)) { [unowned self] in
                    row.log("press", label); count += i == 0 ? 1 : -1; said.text = "Total \(count)"
                }
            }
        case "keypad":
            for (i, label) in ["1", "2", "3", "4"].enumerated() {
                _ = button(label, CGRect(x: 101 + (i % 2) * 68, y: 470 + i / 2 * 68, width: 60, height: 60)) { [unowned self] in row.log("press", label); row.presses += 1; say("Pressed \(row.presses)") }
            }
            let two = UITapGestureRecognizer(target: self, action: #selector(double)); two.numberOfTapsRequired = 2; two.cancelsTouchesInView = false
            view.addGestureRecognizer(two)
        case "double":
            let v = UIView(frame: place); v.backgroundColor = .systemTeal; view.addSubview(v)
            v.isAccessibilityElement = true; v.accessibilityLabel = "Photo"; v.accessibilityTraits = .button
            let two = UITapGestureRecognizer(target: self, action: #selector(double)); two.numberOfTapsRequired = 2
            let one = UITapGestureRecognizer(target: self, action: #selector(single)); one.require(toFail: two)
            v.addGestureRecognizer(one); v.addGestureRecognizer(two)
        case "text":
            let f = UITextField(frame: CGRect(x: 41, y: 260, width: 320, height: 44)); f.borderStyle = .roundedRect; f.text = "hello world again"
            f.accessibilityLabel = "Name"; view.addSubview(f)
        case "list":
            let t = UITableView(frame: CGRect(x: 0, y: 220, width: 402, height: 500)); t.dataSource = self; t.delegate = self; t.rowHeight = 52
            t.register(UITableViewCell.self, forCellReuseIdentifier: "c"); view.addSubview(t); table = t
        case "behind":
            _ = button("Show", CGRect(x: 101, y: 560, width: 200, height: 56)) { [unowned self] in
                say("Pressed 1"); row.log("show"); row.pending = true; row.opened = true; open("page"); row.log("open")
            }
            main = button("Open", place) { [unowned self] in row.log("press", "Open") }
        default:
            let label = row.name.hasPrefix("buy") ? "Buy" : "Open"
            main = button(label, place) { [unowned self] in pressed(self, label) }
        }
    }
    func say(_ what: String) { said.text = what }
    @objc func double() { row.log("double") }
    @objc func single() { row.log("single") }

    func open(_ how: String) {
        switch how {
        case "sheet": present(Fresh(row), animated: true)
        case "alert":
            let a = UIAlertController(title: "New", message: "It came late", preferredStyle: .alert)
            a.addAction(UIAlertAction(title: "Delete", style: .destructive) { [row] _ in row.log("press", "Delete") })
            present(a, animated: true) { [row] in row.pending = false; row.log("shown") }
        default: navigationController?.pushViewController(Fresh(row), animated: true)
        }
    }
    func change(_ what: String) {
        switch what {
        case "moves":
            UIView.animate(withDuration: 0.25) { self.main?.frame.origin.y += 130 }
            _ = button("Sell", CGRect(x: 101, y: 470, width: 200, height: 56)) { [unowned self] in row.log("press", "Sell") }
        case "gone": main?.removeFromSuperview()
        case "label": main?.configuration?.title = "Bought"
        case "shifts": rows.insert("New item", at: 0); table?.insertRows(at: [IndexPath(row: 0, section: 0)], with: .automatic)
        default: break
        }
    }
    func animate(_ seconds: Double, then: @escaping @MainActor () -> Void) {
        UIView.animate(withDuration: seconds, animations: { self.main?.transform = CGAffineTransform(scaleX: 1.08, y: 1.08) }) { _ in then() }
    }
    func tableView(_ t: UITableView, numberOfRowsInSection s: Int) -> Int { rows.count }
    func tableView(_ t: UITableView, cellForRowAt p: IndexPath) -> UITableViewCell {
        let c = t.dequeueReusableCell(withIdentifier: "c", for: p); c.textLabel?.text = rows[p.row]; return c
    }
    func tableView(_ t: UITableView, didSelectRowAt p: IndexPath) { t.deselectRow(at: p, animated: true); pressed(self, rows[p.row]) }
}

/// The page that comes in: all of it is one button.
final class Fresh: UIViewController {
    let row: Row
    init(_ row: Row) { self.row = row; super.init(nibName: nil, bundle: nil); title = "New" }
    required init?(coder: NSCoder) { fatalError() }
    override func viewDidLoad() {
        super.viewDidLoad(); view.backgroundColor = .systemYellow
        var c = UIButton.Configuration.plain(); c.title = "Delete"
        let b = UIButton(configuration: c, primaryAction: UIAction { [row] _ in row.log("press", "Delete") })
        b.frame = view.bounds; b.autoresizingMask = [.flexibleWidth, .flexibleHeight]; view.addSubview(b)
    }
    override func viewDidAppear(_ animated: Bool) { super.viewDidAppear(animated); row.pending = false; row.log("shown") }
}
