import UIKit

/// The kept texts, with who kept them. "Add" keeps one here; "Share" hands one to the share sheet, where the extension Keep takes it.
final class ListController: UITableViewController {
    private var clippings: [Shelf.Clipping] = []
    private var trouble: String?

    override func viewDidLoad() {
        super.viewDidLoad()
        title = "Clippings"
        tableView.register(UITableViewCell.self, forCellReuseIdentifier: "clipping")
        navigationItem.leftBarButtonItem = UIBarButtonItem(title: "Add", primaryAction: UIAction { [weak self] _ in self?.add() })
        navigationItem.rightBarButtonItem = UIBarButtonItem(title: "Share", primaryAction: UIAction { [weak self] _ in self?.share() })
        NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.read() }
        }
        read()
    }

    private func read() {
        do {
            clippings = try Shelf.all()
            trouble = nil
        } catch {
            clippings = []
            trouble = error.localizedDescription
        }
        tableView.reloadData()
    }

    private func add() {
        do {
            try Shelf.keep("Text \(clippings.count + 1)", from: "the app")
        } catch {
            NSLog("clippings: %@", error.localizedDescription)
        }
        read()
    }

    private func share() {
        let sheet = UIActivityViewController(activityItems: ["Shared text \(clippings.count + 1)"], applicationActivities: nil)
        sheet.completionWithItemsHandler = { [weak self] _, _, _, _ in self?.read() }
        sheet.popoverPresentationController?.barButtonItem = navigationItem.rightBarButtonItem
        present(sheet, animated: true)
    }

    override func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { clippings.count }

    override func tableView(_ tableView: UITableView, titleForHeaderInSection section: Int) -> String? {
        trouble ?? (clippings.isEmpty ? "Nothing kept yet" : "\(clippings.count) kept")
    }

    override func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        let cell = tableView.dequeueReusableCell(withIdentifier: "clipping", for: indexPath)
        var content = cell.defaultContentConfiguration()
        content.text = clippings[indexPath.row].text
        content.secondaryText = "Kept by \(clippings[indexPath.row].from)"
        cell.contentConfiguration = content
        return cell
    }
}
