import UIKit
import UniformTypeIdentifiers

/// The share extension: shows the text it was given and how many are kept already, and keeps it. It is a program of its own, with its own signature.
@objc(KeepController)
final class KeepController: UIViewController {
    private let label = UILabel()
    private var text = ""

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        label.numberOfLines = 0
        label.textAlignment = .center
        let button = UIButton(configuration: .filled(), primaryAction: UIAction(title: "Keep it") { [weak self] _ in self?.keep() })
        let stack = UIStackView(arrangedSubviews: [label, button])
        stack.axis = .vertical
        stack.spacing = 24
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerYAnchor.constraint(equalTo: view.centerYAnchor),
            stack.leadingAnchor.constraint(equalTo: view.layoutMarginsGuide.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: view.layoutMarginsGuide.trailingAnchor),
        ])
        Task { await read() }
    }

    private func read() async {
        let items = (extensionContext?.inputItems as? [NSExtensionItem] ?? []).flatMap { $0.attachments ?? [] }
        for item in items where item.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
            text = (try? await item.loadItem(forTypeIdentifier: UTType.plainText.identifier)) as? String ?? text
        }
        let kept = (try? Shelf.all().count).map { "\($0) kept already" } ?? "no shared folder"
        label.text = "\(text)\n\(kept)"
    }

    private func keep() {
        do {
            try Shelf.keep(text, from: "the extension")
            extensionContext?.completeRequest(returningItems: nil)
        } catch {
            label.text = error.localizedDescription
        }
    }
}
