// Wave2Alerts.swift (Lab 2, ParityLab Wave 2): sheet-detent, popover-dismiss, tcc-roundtrip.
import AVFoundation
import Contacts
import CoreLocation
import SwiftUI
import UIKit
import UserNotifications

// -------------------------------------------------------------------------------------------------------------- sheet-detent
final class SheetContentVC: UIViewController {
    var onLarge: () -> Void = {}
    var onMedium: () -> Void = {}
    var onClose: () -> Void = {}

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        let title = UILabel()
        title.text = "Sheet Content"
        title.font = UIFont.preferredFont(forTextStyle: .title2)
        title.isAccessibilityElement = true
        title.accessibilityIdentifier = "parity.sheet.content"
        var large = UIButton.Configuration.bordered(); large.title = "To Large"
        var medium = UIButton.Configuration.bordered(); medium.title = "To Medium"
        var close = UIButton.Configuration.borderedProminent(); close.title = "Close Sheet"
        let largeButton = UIButton(configuration: large, primaryAction: UIAction { [weak self] _ in self?.onLarge() })
        let mediumButton = UIButton(configuration: medium, primaryAction: UIAction { [weak self] _ in self?.onMedium() })
        let closeButton = UIButton(configuration: close, primaryAction: UIAction { [weak self] _ in self?.onClose() })
        largeButton.accessibilityIdentifier = "parity.sheet.to_large"
        mediumButton.accessibilityIdentifier = "parity.sheet.to_medium"
        closeButton.accessibilityIdentifier = "parity.sheet.close"
        let stack = UIStackView(arrangedSubviews: [title, largeButton, mediumButton, closeButton])
        stack.axis = .vertical
        stack.spacing = 12
        stack.alignment = .center
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: view.topAnchor, constant: 36),
            stack.centerXAnchor.constraint(equalTo: view.centerXAnchor),
        ])
    }
}

final class SheetDetentVC: ParityBaseVC, UISheetPresentationControllerDelegate {
    private var trapTaps = 0
    private var dismissEvents = 0
    private var detentChanges = 0
    private weak var sheetVC: SheetContentVC?

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor.systemTeal.withAlphaComponent(0.25)
        let open = makeButton("Present Sheet", id: "parity.sheet.open") { [weak self] in self?.presentSheet() }
        let trap = makeButton("Underlying Trap", id: "parity.sheet.trap") { [weak self] in
            self?.trapTaps += 1
            self?.snapshot("trap")
        }
        let stack = UIStackView(arrangedSubviews: [open, trap])
        stack.axis = .vertical
        stack.spacing = 10
        stack.alignment = .center
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 12),
            stack.centerXAnchor.constraint(equalTo: view.centerXAnchor),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        snapshot("appear")
    }

    private func presentSheet() {
        let content = SheetContentVC()
        content.modalPresentationStyle = .pageSheet
        if let sheet = content.sheetPresentationController {
            sheet.detents = [.medium(), .large()]
            sheet.selectedDetentIdentifier = .medium
            sheet.prefersGrabberVisible = true
            sheet.largestUndimmedDetentIdentifier = .medium
            sheet.delegate = self
        }
        content.onLarge = { [weak self, weak content] in
            content?.sheetPresentationController?.animateChanges {
                content?.sheetPresentationController?.selectedDetentIdentifier = .large
            }
            self?.settle("to_large")
        }
        content.onMedium = { [weak self, weak content] in
            content?.sheetPresentationController?.animateChanges {
                content?.sheetPresentationController?.selectedDetentIdentifier = .medium
            }
            self?.settle("to_medium")
        }
        content.onClose = { [weak self] in
            self?.dismiss(animated: true)
            self?.settle("close")
        }
        sheetVC = content
        present(content, animated: true)
        settle("present")
    }

    private func settle(_ reason: String) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.9) { [weak self] in self?.snapshot(reason) }
    }

    private func snapshot(_ reason: String) {
        var detent = "none"
        var frame: [Double] = []
        if let sheetVC = sheetVC, presentedViewController === sheetVC {
            detent = Self.name(sheetVC.sheetPresentationController?.selectedDetentIdentifier)
            let host: UIView = sheetVC.view.superview ?? sheetVC.view
            frame = ParityReceipt.windowRect(host)
        }
        publish([
            "reason": reason,
            "presented": presentedViewController != nil,
            "detent": detent,
            "sheet_frame": frame,
            "trap_taps": trapTaps,
            "dismiss_events": dismissEvents,
            "detent_changes": detentChanges,
        ])
    }

    private static func name(_ id: UISheetPresentationController.Detent.Identifier?) -> String {
        guard let id = id else { return "nil" }
        if id == .medium { return "medium" }
        if id == .large { return "large" }
        return id.rawValue
    }

    func presentationControllerDidDismiss(_ presentationController: UIPresentationController) {
        dismissEvents += 1
        snapshot("did_dismiss")
    }

    func sheetPresentationControllerDidChangeSelectedDetentIdentifier(_ sheetPresentationController: UISheetPresentationController) {
        detentChanges += 1
        snapshot("detent_changed")
    }
}

struct SheetDetentScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.sheet.receipt") { store in SheetDetentVC(store: store) }
    }
}

// ----------------------------------------------------------------------------------------------------------- popover-dismiss
final class PopoverContentVC: UIViewController {
    var onInside: () -> Void = {}

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        var configuration = UIButton.Configuration.borderedProminent()
        configuration.title = "Inside Button"
        let button = UIButton(configuration: configuration, primaryAction: UIAction { [weak self] _ in self?.onInside() })
        button.accessibilityIdentifier = "parity.popover.inside"
        let label = UILabel()
        label.text = "Anchored Popover"
        label.isAccessibilityElement = true
        label.accessibilityIdentifier = "parity.popover.content"
        let stack = UIStackView(arrangedSubviews: [label, button])
        stack.axis = .vertical
        stack.spacing = 14
        stack.alignment = .center
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: view.centerYAnchor),
        ])
        preferredContentSize = CGSize(width: 240, height: 140)
    }
}

final class PopoverDismissVC: ParityBaseVC, UIPopoverPresentationControllerDelegate {
    private var trapTaps = 0
    private var insideTaps = 0
    private var dismissEvents = 0
    private var openButton: UIButton?

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        let open = makeButton("Open Popover", id: "parity.popover.open") { [weak self] in self?.openPopover() }
        let trap = makeButton("Underlying Trap", id: "parity.popover.trap") { [weak self] in
            self?.trapTaps += 1
            self?.snapshot("trap")
        }
        openButton = open
        open.translatesAutoresizingMaskIntoConstraints = false
        trap.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(open)
        view.addSubview(trap)
        NSLayoutConstraint.activate([
            open.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 16),
            open.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 16),
            trap.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            trap.centerYAnchor.constraint(equalTo: view.centerYAnchor, constant: 80),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        snapshot("appear")
    }

    private func openPopover() {
        let content = PopoverContentVC()
        content.modalPresentationStyle = .popover
        content.onInside = { [weak self] in
            self?.insideTaps += 1
            self?.snapshot("inside")
        }
        if let popover = content.popoverPresentationController {
            popover.sourceView = openButton
            popover.sourceRect = openButton?.bounds ?? .zero
            popover.permittedArrowDirections = .up
            popover.delegate = self
        }
        present(content, animated: true)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) { [weak self] in self?.snapshot("present") }
    }

    private func snapshot(_ reason: String) {
        var frame: [Double] = []
        if let presented = presentedViewController {
            frame = ParityReceipt.windowRect(presented.view)
        }
        publish([
            "reason": reason,
            "presented": presentedViewController != nil,
            "popover_frame": frame,
            "trap_taps": trapTaps,
            "inside_taps": insideTaps,
            "dismiss_events": dismissEvents,
        ])
    }

    func adaptivePresentationStyle(for controller: UIPresentationController) -> UIModalPresentationStyle { .none }

    func popoverPresentationControllerDidDismissPopover(_ popoverPresentationController: UIPopoverPresentationController) {
        dismissEvents += 1
        snapshot("did_dismiss")
    }
}

struct PopoverDismissScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.popover.receipt") { store in PopoverDismissVC(store: store) }
    }
}

// ----------------------------------------------------------------------------------------------------------- tcc-roundtrip
private func contactsStatusName(_ status: CNAuthorizationStatus) -> String {
    switch status {
    case .notDetermined: return "notDetermined"
    case .restricted: return "restricted"
    case .denied: return "denied"
    case .authorized: return "authorized"
    @unknown default: return "limited_or_future"
    }
}

private func avStatusName(_ status: AVAuthorizationStatus) -> String {
    switch status {
    case .notDetermined: return "notDetermined"
    case .restricted: return "restricted"
    case .denied: return "denied"
    case .authorized: return "authorized"
    @unknown default: return "future"
    }
}

private func locationStatusName(_ status: CLAuthorizationStatus) -> String {
    switch status {
    case .notDetermined: return "notDetermined"
    case .restricted: return "restricted"
    case .denied: return "denied"
    case .authorizedAlways: return "always"
    case .authorizedWhenInUse: return "whenInUse"
    @unknown default: return "future"
    }
}

/// Requests Contacts (a real SpringBoard-hosted prompt) and reads back camera/microphone/location/notification
/// states, which are read-only so they never prompt. The prompt is answered by the harness (`tap_any` in springboard).
struct TCCRoundtripScreen: View {
    @StateObject private var store = ParityReceiptStore()
    @State private var requests = 0
    private let contacts = CNContactStore()

    var body: some View {
        ParityReceiptScaffold(receiptID: "parity.tcc.receipt", store: store) {
            VStack(spacing: 14) {
                Button("Request Contacts") { requestContacts() }
                    .buttonStyle(.borderedProminent)
                    .accessibilityIdentifier("parity.tcc.request")
                Button("Refresh States") { refresh("refresh", extra: [:]) }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.tcc.refresh")
                Button("Underlying Trap") { store.merge(["trap_taps": ((store.fields["trap_taps"] as? Int) ?? 0) + 1]) }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("parity.tcc.trap")
                Spacer()
            }
            .padding(20)
        }
        .onAppear {
            requests = 0
            store.reset(["trap_taps": 0, "requested": false])
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { refresh("appear", extra: [:]) }
        }
    }

    private func requestContacts() {
        requests += 1
        let before = contactsStatusName(CNContactStore.authorizationStatus(for: .contacts))
        store.merge(["requested": true, "request_count": requests, "contacts_before": before])
        contacts.requestAccess(for: .contacts) { granted, error in
            refresh("callback", extra: [
                "granted": granted,
                "error": error.map { "\(($0 as NSError).domain)#\(($0 as NSError).code)" } ?? "none",
            ])
        }
    }

    private func refresh(_ reason: String, extra: [String: Any]) {
        var fields: [String: Any] = extra
        fields["reason"] = reason
        fields["contacts_status"] = contactsStatusName(CNContactStore.authorizationStatus(for: .contacts))
        fields["camera_status"] = avStatusName(AVCaptureDevice.authorizationStatus(for: .video))
        fields["mic_status"] = avStatusName(AVCaptureDevice.authorizationStatus(for: .audio))
        fields["location_status"] = locationStatusName(CLLocationManager().authorizationStatus)
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            var merged = fields
            merged["notif_status"] = "\(settings.authorizationStatus.rawValue)"
            store.merge(merged)
        }
    }
}
