// Wave3P1Input.swift (ParityLab Wave 3 P1): multitouch-gestures, list-editing-dnd.
// Gesture recognizers and table editing driven through real XCUITest gestures (pinch, rotate, swipe, press-and-drag).
// Recognizer state logs collapse repeated `changed` entries so the receipt stays short and exact.
import SwiftUI
import UIKit

// ------------------------------------------------------------------------------------------------------ multitouch-gestures
final class MultitouchViewController: ParityProbeVC, UIGestureRecognizerDelegate {
    private let canvas = UIView()
    private var log: [String] = []
    private var scale = 1.0, rotation = 0.0
    private var twoFinger = CGPoint.zero
    private var dragTranslation = CGPoint.zero
    private var longPressFired = false
    private var edgeStarted = false

    private func state(_ name: String, _ recognizer: UIGestureRecognizer) {
        let word: String
        switch recognizer.state {
        case .began: word = "began"
        case .changed: word = "changed"
        case .ended: word = "ended"
        case .cancelled: word = "cancelled"
        case .failed: word = "failed"
        default: return
        }
        let entry = "\(name):\(word)"
        if log.last != entry { log.append(entry) }
        publish()
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        canvas.backgroundColor = .systemIndigo.withAlphaComponent(0.25)
        canvas.isAccessibilityElement = true
        canvas.accessibilityLabel = "Gesture canvas"
        canvas.accessibilityIdentifier = "parity.mt.canvas"
        canvas.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(canvas)
        NSLayoutConstraint.activate([
            canvas.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            canvas.centerYAnchor.constraint(equalTo: view.centerYAnchor, constant: -40),
            canvas.widthAnchor.constraint(equalToConstant: 280),
            canvas.heightAnchor.constraint(equalToConstant: 280),
        ])
        let pinch = UIPinchGestureRecognizer(target: self, action: #selector(pinched(_:)))
        let rotate = UIRotationGestureRecognizer(target: self, action: #selector(rotated(_:)))
        let pan = UIPanGestureRecognizer(target: self, action: #selector(twoFingerPan(_:)))
        pan.minimumNumberOfTouches = 2
        let hold = UILongPressGestureRecognizer(target: self, action: #selector(held(_:)))
        hold.minimumPressDuration = 0.6
        hold.allowableMovement = 400
        let edge = UIScreenEdgePanGestureRecognizer(target: self, action: #selector(edged(_:)))
        edge.edges = .left
        for recognizer in [pinch, rotate, pan, hold] as [UIGestureRecognizer] {
            recognizer.delegate = self
            canvas.addGestureRecognizer(recognizer)
        }
        edge.delegate = self
        view.addGestureRecognizer(edge)
        publish()
    }

    func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool { true }

    @objc private func pinched(_ recognizer: UIPinchGestureRecognizer) { scale = Double(recognizer.scale); state("pinch", recognizer) }
    @objc private func rotated(_ recognizer: UIRotationGestureRecognizer) { rotation = Double(recognizer.rotation); state("rotate", recognizer) }
    @objc private func twoFingerPan(_ recognizer: UIPanGestureRecognizer) {
        twoFinger = recognizer.translation(in: canvas)
        state("pan2", recognizer)
    }
    @objc private func held(_ recognizer: UILongPressGestureRecognizer) {
        if recognizer.state == .began { longPressFired = true }
        if recognizer.state == .changed || recognizer.state == .ended {
            let point = recognizer.location(in: canvas)
            dragTranslation = CGPoint(x: point.x, y: point.y)
        }
        state("hold", recognizer)
    }
    @objc private func edged(_ recognizer: UIScreenEdgePanGestureRecognizer) {
        if recognizer.state == .began { edgeStarted = true }
        state("edge", recognizer)
    }

    private func publish() {
        publishDeduped([
            "recognizer_states_order": log.joined(separator: ","),
            "pinch_scale": ParityReceipt.r(scale),
            "rotation_rad": ParityReceipt.r(rotation),
            "two_finger_pan": [ParityReceipt.r(twoFinger.x), ParityReceipt.r(twoFinger.y)],
            "hold_fired": longPressFired,
            "hold_drag_point": [ParityReceipt.r(dragTranslation.x), ParityReceipt.r(dragTranslation.y)],
            "edge_pan_started": edgeStarted,
            "two_finger_pan_driveable": false,
        ])
    }
}

struct MultitouchScreen: View {
    var body: some View {
        p1HostScreen("parity.multitouch.receipt", initial: ["recognizer_states_order": ""]) { store in MultitouchViewController(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------ list-editing-dnd
final class ListEditViewController: ParityProbeVC, UITableViewDataSource, UITableViewDelegate, UITableViewDragDelegate, UITableViewDropDelegate {
    private let table = UITableView(frame: .zero, style: .plain)
    private var items = ["Item 0", "Item 1", "Item 2", "Item 3", "Item 4", "Item 5"]
    private var actions: [String] = []
    private var dropProposals = 0
    private var dropPerformed = 0
    private var dragStarts = 0
    private var movedByEdit = 0
    private var proposalOps: [String] = []

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        table.accessibilityIdentifier = "parity.listedit.table"
        table.dataSource = self
        table.delegate = self
        table.dragDelegate = self
        table.dropDelegate = self
        table.dragInteractionEnabled = true
        table.rowHeight = 56
        table.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(table)
        let edit = makeButton("Toggle edit", id: "parity.listedit.edit") { [weak self] in
            guard let self = self else { return }
            self.table.setEditing(!self.table.isEditing, animated: false)
            self.table.dragInteractionEnabled = !self.table.isEditing
            self.publish()
        }
        edit.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(edit)
        NSLayoutConstraint.activate([
            edit.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 4),
            edit.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            table.topAnchor.constraint(equalTo: edit.bottomAnchor, constant: 4),
            table.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            table.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            table.heightAnchor.constraint(equalToConstant: 56 * 6),
        ])
        publish()
    }

    private func publish() {
        publishDeduped([
            "final_order": items.map { String($0.dropFirst(5)) }.joined(separator: ","),
            "action_receipts": actions.joined(separator: ","),
            "editing": table.isEditing,
            "drop_proposals": dropProposals,
            "drop_proposal_ops": Array(Set(proposalOps)).sorted().joined(separator: ","),
            "drop_performed": dropPerformed,
            "drag_starts": dragStarts,
            "edit_moves": movedByEdit,
            "swiftui_onmove_covered": false,
        ])
    }

    func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { items.count }
    func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        let cell = UITableViewCell(style: .default, reuseIdentifier: nil)
        cell.textLabel?.text = items[indexPath.row]
        cell.isAccessibilityElement = true
        cell.accessibilityLabel = items[indexPath.row]
        cell.accessibilityIdentifier = "parity.listedit.row.\(items[indexPath.row].dropFirst(5))"
        return cell
    }

    func tableView(_ tableView: UITableView, trailingSwipeActionsConfigurationForRowAt indexPath: IndexPath) -> UISwipeActionsConfiguration? {
        let name = String(items[indexPath.row].dropFirst(5))
        let flag = UIContextualAction(style: .normal, title: "Flag") { [weak self] _, _, done in
            self?.actions.append("trailing:flag:\(name)")
            self?.publish()
            done(true)
        }
        let delete = UIContextualAction(style: .destructive, title: "Delete") { [weak self] _, _, done in
            self?.actions.append("trailing:delete:\(name)")
            self?.publish()
            done(false)
        }
        let configuration = UISwipeActionsConfiguration(actions: [delete, flag])
        configuration.performsFirstActionWithFullSwipe = false
        return configuration
    }

    func tableView(_ tableView: UITableView, leadingSwipeActionsConfigurationForRowAt indexPath: IndexPath) -> UISwipeActionsConfiguration? {
        let name = String(items[indexPath.row].dropFirst(5))
        let pin = UIContextualAction(style: .normal, title: "Pin") { [weak self] _, _, done in
            self?.actions.append("leading:pin:\(name)")
            self?.publish()
            done(true)
        }
        pin.backgroundColor = .systemOrange
        return UISwipeActionsConfiguration(actions: [pin])
    }

    func tableView(_ tableView: UITableView, canMoveRowAt indexPath: IndexPath) -> Bool { true }
    func tableView(_ tableView: UITableView, moveRowAt source: IndexPath, to destination: IndexPath) {
        let item = items.remove(at: source.row)
        items.insert(item, at: destination.row)
        movedByEdit += 1
        publish()
    }
    func tableView(_ tableView: UITableView, editingStyleForRowAt indexPath: IndexPath) -> UITableViewCell.EditingStyle { .none }
    func tableView(_ tableView: UITableView, shouldIndentWhileEditingRowAt indexPath: IndexPath) -> Bool { false }

    func tableView(_ tableView: UITableView, itemsForBeginning session: UIDragSession, at indexPath: IndexPath) -> [UIDragItem] {
        dragStarts += 1
        publish()
        let provider = NSItemProvider(object: items[indexPath.row] as NSString)
        let item = UIDragItem(itemProvider: provider)
        item.localObject = items[indexPath.row]
        return [item]
    }

    func tableView(_ tableView: UITableView, dropSessionDidUpdate session: UIDropSession, withDestinationIndexPath destinationIndexPath: IndexPath?) -> UITableViewDropProposal {
        dropProposals += 1
        proposalOps.append("move")
        publish()
        return UITableViewDropProposal(operation: .move, intent: .insertAtDestinationIndexPath)
    }

    func tableView(_ tableView: UITableView, canHandle session: UIDropSession) -> Bool { session.localDragSession != nil }

    func tableView(_ tableView: UITableView, performDropWith coordinator: UITableViewDropCoordinator) {
        guard let destination = coordinator.destinationIndexPath ?? Optional(IndexPath(row: items.count - 1, section: 0)),
              let dragged = coordinator.items.first?.dragItem.localObject as? String,
              let source = items.firstIndex(of: dragged) else { return }
        let target = min(destination.row, items.count - 1)
        items.remove(at: source)
        items.insert(dragged, at: target)
        table.reloadData()
        dropPerformed += 1
        publish()
    }
}

struct ListEditScreen: View {
    var body: some View {
        p1HostScreen("parity.listedit.receipt", initial: ["final_order": "0,1,2,3,4,5"]) { store in ListEditViewController(store: store) }
    }
}
