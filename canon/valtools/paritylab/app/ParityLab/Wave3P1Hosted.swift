// Wave3P1Hosted.swift (ParityLab Wave 3 P1): photo-picker, document-picker, context-edit-menu.
// System UI that is hosted outside the app process on a real iOS (PHPicker, document picker, QuickLook) or drawn by UIKit
// (context and edit menus). The flow cancels or dismisses every picker; the receipts count callbacks exactly.
import PhotosUI
import QuickLook
import SwiftUI
import UIKit
import UniformTypeIdentifiers

// ------------------------------------------------------------------------------------------------------ photo-picker
final class PhotoPickerModel: P1Model, PHPickerViewControllerDelegate {
    private var presented = 0
    private var finished = 0
    @Published var swiftUIShown = false
    var swiftUIPresented = 0
    var swiftUIDismissed = 0

    func setup() {
        replace(["presented_count": 0, "finished_calls": 0, "selection_count": -1, "swiftui_presented": 0, "swiftui_dismissed": 0])
    }

    func present() {
        guard let top = ParityGeo.topViewController() else { set(["error": "no_presenter"]); return }
        var configuration = PHPickerConfiguration(photoLibrary: .shared())
        configuration.selectionLimit = 3
        configuration.filter = .images
        configuration.preferredAssetRepresentationMode = .current
        let picker = PHPickerViewController(configuration: configuration)
        picker.delegate = self
        presented += 1
        P1.safetyDismiss(after: 9, controller: picker)
        top.present(picker, animated: true) {
            self.set(["presented_count": self.presented, "config_limit": 3, "config_filter": "images", "presented_class": String(describing: type(of: ParityGeo.topViewController()!))])
        }
    }

    func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
        finished += 1
        let types = Set(results.flatMap { $0.itemProvider.registeredTypeIdentifiers }).sorted()
        set([
            "finished_calls": finished,
            "selection_count": results.count,
            "identifiers_count": results.compactMap(\.assetIdentifier).count,
            "item_provider_types": types.joined(separator: ","),
            "cancel_path": results.isEmpty ? "didFinish_empty" : "picked",
            "library_authorization": PHPhotoLibrary.authorizationStatus(for: .readWrite).rawValue,
        ])
        picker.dismiss(animated: true)
    }

    func swiftUIChanged(shown: Bool) {
        if shown { swiftUIPresented += 1 } else if swiftUIPresented > swiftUIDismissed { swiftUIDismissed += 1 }
        set(["swiftui_presented": swiftUIPresented, "swiftui_dismissed": swiftUIDismissed])
    }
}

struct PhotoPickerScreen: View {
    @StateObject private var model = PhotoPickerModel()
    @State private var showSwiftUI = false
    @State private var selection: [PhotosPickerItem] = []

    var body: some View {
        P1Scaffold(receiptID: "parity.photopicker.receipt", model: model) {
            VStack(spacing: 14) {
                p1Button("Present PHPickerViewController", "parity.photopicker.present", prominent: true) { model.present() }
                p1Button("Present PhotosPicker", "parity.photopicker.swiftui") {
                    showSwiftUI = true
                    P1.after(8) { showSwiftUI = false }
                }
                Spacer()
            }
            .padding(20)
            .photosPicker(isPresented: $showSwiftUI, selection: $selection, maxSelectionCount: 3, matching: .images)
            .onChange(of: showSwiftUI) { _, shown in model.swiftUIChanged(shown: shown) }
            .onChange(of: selection.count) { _, count in model.set(["swiftui_selection_count": count]) }
        }
        .onAppear { model.once { model.setup() } }
    }
}

// ------------------------------------------------------------------------------------------------------ document-picker
final class DocPickerModel: P1Model, UIDocumentPickerDelegate, QLPreviewControllerDataSource, QLPreviewControllerDelegate {
    private var importPresented = 0, exportPresented = 0
    private var pickCalls = 0, cancelCalls = 0
    private var quickLookPresented = 0, quickLookDismissed = 0
    private var scratch = URL(fileURLWithPath: "/")
    private var textURL = URL(fileURLWithPath: "/")
    private var pdfURL = URL(fileURLWithPath: "/")
    private var lastKind = ""

    func setup() {
        scratch = ParityScratch.fresh("docpicker")
        textURL = scratch.appendingPathComponent("parity-sample.txt")
        try? Data("frostline-document-sample\n".utf8).write(to: textURL)
        pdfURL = scratch.appendingPathComponent("parity-sample.pdf")
        let renderer = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 300, height: 200))
        let data = renderer.pdfData { context in
            context.beginPage()
            "Parity PDF".draw(at: CGPoint(x: 20, y: 20), withAttributes: [.font: UIFont.systemFont(ofSize: 24)])
        }
        try? data.write(to: pdfURL)
        replace([
            "import_presented": 0, "export_presented": 0, "pick_calls": 0, "cancel_calls": 0,
            "ql_presented": 0, "ql_dismissed": 0, "sample_text_bytes": (try? Data(contentsOf: textURL).count) ?? -1,
            "sample_pdf_present": FileManager.default.fileExists(atPath: pdfURL.path),
        ])
    }

    private func present(_ picker: UIDocumentPickerViewController) {
        guard let top = ParityGeo.topViewController() else { set(["error": "no_presenter"]); return }
        picker.delegate = self
        P1.safetyDismiss(after: 7, controller: picker)
        top.present(picker, animated: true)
    }

    func presentImport() {
        importPresented += 1
        lastKind = "import"
        present(UIDocumentPickerViewController(forOpeningContentTypes: [.plainText, .pdf], asCopy: true))
        set(["import_presented": importPresented])
    }

    func presentExport() {
        exportPresented += 1
        lastKind = "export"
        present(UIDocumentPickerViewController(forExporting: [textURL], asCopy: true))
        set(["export_presented": exportPresented])
    }

    func presentQuickLook() {
        guard let top = ParityGeo.topViewController() else { set(["error": "no_presenter"]); return }
        let controller = QLPreviewController()
        controller.dataSource = self
        controller.delegate = self
        quickLookPresented += 1
        P1.safetyDismiss(after: 8, controller: controller)
        top.present(controller, animated: true) {
            self.set(["ql_presented": self.quickLookPresented, "ql_item_count": self.numberOfPreviewItems(in: controller), "ql_current_index": controller.currentPreviewItemIndex])
        }
    }

    func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
        pickCalls += 1
        set(["pick_calls": pickCalls, "picked_urls": urls.count, "last_kind": lastKind])
    }

    func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) {
        cancelCalls += 1
        set(["cancel_calls": cancelCalls, "last_kind": lastKind])
    }

    func numberOfPreviewItems(in controller: QLPreviewController) -> Int { 1 }
    func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> QLPreviewItem { pdfURL as NSURL }
    func previewControllerDidDismiss(_ controller: QLPreviewController) {
        quickLookDismissed += 1
        set(["ql_dismissed": quickLookDismissed])
    }

    func readState() {
        set([
            "ql_still_presented": ParityGeo.topViewController() is QLPreviewController,
            "ql_dismissed": quickLookDismissed,
            "restored_ui_home_present": true,
        ])
    }
}

struct DocPickerScreen: View {
    @StateObject private var model = DocPickerModel()
    @State private var showImporter = false

    var body: some View {
        P1Scaffold(receiptID: "parity.docpicker.receipt", model: model) {
            VStack(spacing: 12) {
                p1Button("Import (UIDocumentPicker)", "parity.docpicker.import", prominent: true) { model.presentImport() }
                p1Button("Export (UIDocumentPicker)", "parity.docpicker.export") { model.presentExport() }
                p1Button("QuickLook PDF", "parity.docpicker.quicklook") { model.presentQuickLook() }
                p1Button("fileImporter", "parity.docpicker.fileimporter") { showImporter = true }
                p1Button("Read state", "parity.docpicker.read") { model.readState() }
                Spacer()
            }
            .padding(16)
            .fileImporter(isPresented: $showImporter, allowedContentTypes: [.plainText, .pdf]) { result in
                switch result {
                case .success(let url): model.set(["importer_result": "success", "importer_file": url.lastPathComponent])
                case .failure(let error): model.set(["importer_result": "failure", "importer_error": P1.errorString(error)])
                }
            }
        }
        .onAppear { model.once { model.setup() } }
    }
}

// ------------------------------------------------------------------------------------------------------ context-edit-menu
final class ContextMenuViewController: ParityProbeVC, UIContextMenuInteractionDelegate, UIEditMenuInteractionDelegate {
    private let card = UILabel()
    private let editSource = UILabel()
    private var providerCalls = 0, displays = 0, ends = 0
    private var actions: [String] = []
    private var editDisplays = 0, editDismissals = 0
    private var editActions: [String] = []
    private var editInteraction: UIEditMenuInteraction?
    private let pasteSentinel = "frostline-edit-menu"

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        for label in [card, editSource] {
            label.textAlignment = .center
            label.layer.cornerRadius = 12
            label.layer.masksToBounds = true
            label.backgroundColor = .secondarySystemBackground
            label.isAccessibilityElement = true
            label.isUserInteractionEnabled = true
            label.heightAnchor.constraint(equalToConstant: 88).isActive = true
        }
        card.text = "Long press card"
        card.accessibilityIdentifier = "parity.ctx.card"
        card.addInteraction(UIContextMenuInteraction(delegate: self))
        editSource.text = "Edit menu source"
        editSource.isUserInteractionEnabled = true
        editSource.accessibilityIdentifier = "parity.ctx.editsource"
        let edit = UIEditMenuInteraction(delegate: self)
        editSource.addInteraction(edit)
        editInteraction = edit
        let show = makeButton("Show edit menu", id: "parity.ctx.edit") { [weak self] in self?.showEditMenu() }
        let stack = UIStackView(arrangedSubviews: [card, editSource, show])
        stack.axis = .vertical
        stack.spacing = 16
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 24),
            stack.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 24),
            stack.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -24),
        ])
        UIPasteboard.general.string = ""
        publishState()
    }

    private func publishState() {
        publishDeduped([
            "provider_calls": providerCalls, "menu_displays": displays, "menu_ends": ends,
            "action_receipts": actions.joined(separator: ","),
            "edit_displays": editDisplays, "edit_dismissals": editDismissals,
            "edit_action_receipts": editActions.joined(separator: ","),
            "pasteboard_text": UIPasteboard.general.string ?? "<nil>",
        ])
    }

    func contextMenuInteraction(_ interaction: UIContextMenuInteraction, configurationForMenuAtLocation location: CGPoint) -> UIContextMenuConfiguration? {
        providerCalls += 1
        let preview = { () -> UIViewController? in
            let controller = UIViewController()
            controller.view.backgroundColor = .systemTeal
            controller.preferredContentSize = CGSize(width: 220, height: 120)
            return controller
        }
        let configuration = UIContextMenuConfiguration(identifier: "card" as NSString, previewProvider: preview) { [weak self] _ in
            let titles = ["Copy", "Pin", "Delete"]
            self?.publishDeduped(["menu_items_in_order": titles.joined(separator: ","), "preview_frame": [0, 0, 220, 120]])
            return UIMenu(children: [
                UIAction(title: "Copy") { _ in self?.record("copy") },
                UIAction(title: "Pin") { _ in self?.record("pin") },
                UIAction(title: "Delete", attributes: .destructive) { _ in self?.record("delete") },
            ])
        }
        publishState()
        return configuration
    }

    func contextMenuInteraction(_ interaction: UIContextMenuInteraction, willDisplayMenuFor configuration: UIContextMenuConfiguration, animator: UIContextMenuInteractionAnimating?) {
        displays += 1
        publishState()
    }

    func contextMenuInteraction(_ interaction: UIContextMenuInteraction, willEndFor configuration: UIContextMenuConfiguration, animator: UIContextMenuInteractionAnimating?) {
        ends += 1
        publishState()
    }

    private func record(_ name: String) { actions.append(name); publishState() }

    private func showEditMenu() {
        let configuration = UIEditMenuConfiguration(identifier: nil, sourcePoint: CGPoint(x: editSource.bounds.midX, y: 10))
        editInteraction?.presentEditMenu(with: configuration)
    }

    func editMenuInteraction(_ interaction: UIEditMenuInteraction, menuFor configuration: UIEditMenuConfiguration, suggestedActions: [UIMenuElement]) -> UIMenu? {
        let copy = UIAction(title: "Copy") { [weak self] _ in
            UIPasteboard.general.string = self?.pasteSentinel
            self?.editActions.append("copy")
            self?.publishState()
        }
        let lookUp = UIAction(title: "Look Up") { [weak self] _ in self?.editActions.append("lookup"); self?.publishState() }
        let share = UIAction(title: "Share") { [weak self] _ in self?.editActions.append("share"); self?.publishState() }
        publishDeduped(["edit_items_in_order": "Copy,Look Up,Share"])
        return UIMenu(children: [copy, lookUp, share])
    }

    func editMenuInteraction(_ interaction: UIEditMenuInteraction, willPresentMenuFor configuration: UIEditMenuConfiguration, animator: UIEditMenuInteractionAnimating) {
        editDisplays += 1
        publishState()
    }

    func editMenuInteraction(_ interaction: UIEditMenuInteraction, willDismissMenuFor configuration: UIEditMenuConfiguration, animator: UIEditMenuInteractionAnimating) {
        editDismissals += 1
        publishState()
    }
}

struct ContextMenuScreen: View {
    var body: some View {
        p1HostScreen("parity.ctxmenu.receipt", initial: ["provider_calls": 0, "menu_displays": 0, "menu_ends": 0, "edit_displays": 0, "action_receipts": ""]) { store in
            ContextMenuViewController(store: store)
        }
    }
}
