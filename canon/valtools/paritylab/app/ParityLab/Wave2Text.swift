// Wave2Text.swift (Lab 2, ParityLab Wave 2): correction, secure-field, ime-composition.
// Every action publishes a structured receipt so a keyboard/text-system divergence is a diff, not a screenshot.
import SwiftUI
import UIKit

// -------------------------------------------------------------------------------------------------------------- correction
final class CorrectionVC: ParityBaseVC, UITextFieldDelegate, UITextViewDelegate {
    private let field = UITextField()
    private let textView = UITextView()
    private var fieldChanges = 0
    private var viewChanges = 0
    private var lastReplacement = ""
    private let original = "hello world again"

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        field.borderStyle = .roundedRect
        field.placeholder = "Type here"
        field.autocorrectionType = .yes
        field.spellCheckingType = .yes
        field.autocapitalizationType = .none
        field.delegate = self
        field.accessibilityIdentifier = "parity.corr.field"
        field.translatesAutoresizingMaskIntoConstraints = false

        textView.text = original
        textView.font = UIFont.preferredFont(forTextStyle: .body)
        textView.layer.borderWidth = 1
        textView.layer.borderColor = UIColor.separator.cgColor
        textView.layer.cornerRadius = 8
        textView.autocorrectionType = .yes
        textView.delegate = self
        textView.accessibilityIdentifier = "parity.corr.view"
        textView.translatesAutoresizingMaskIntoConstraints = false

        let row1 = makeButtonRow([
            makeButton("Select", id: "parity.corr.select") { [weak self] in self?.select() },
            makeButton("Replace", id: "parity.corr.replace") { [weak self] in self?.replace() },
            makeButton("Undo", id: "parity.corr.undo") { [weak self] in self?.undo() },
            makeButton("Redo", id: "parity.corr.redo") { [weak self] in self?.redo() },
        ])
        let row2 = makeButtonRow([
            makeButton("Reset Text", id: "parity.corr.reset") { [weak self] in self?.resetText() },
            makeButton("Dismiss KB", id: "parity.corr.dismiss") { [weak self] in
                self?.view.endEditing(true)
                self?.snapshot("dismiss")
            },
        ])
        for sub in [field, textView, row1, row2] { view.addSubview(sub) }
        NSLayoutConstraint.activate([
            field.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 8),
            field.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 12),
            field.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -12),
            textView.topAnchor.constraint(equalTo: field.bottomAnchor, constant: 8),
            textView.leadingAnchor.constraint(equalTo: field.leadingAnchor),
            textView.trailingAnchor.constraint(equalTo: field.trailingAnchor),
            textView.heightAnchor.constraint(equalToConstant: 96),
            row1.topAnchor.constraint(equalTo: textView.bottomAnchor, constant: 8),
            row1.leadingAnchor.constraint(equalTo: field.leadingAnchor),
            row2.topAnchor.constraint(equalTo: row1.bottomAnchor, constant: 6),
            row2.leadingAnchor.constraint(equalTo: field.leadingAnchor),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        snapshot("appear")
    }

    private func select() {
        textView.becomeFirstResponder()
        textView.selectedRange = NSRange(location: 6, length: 5)
        snapshot("select")
    }

    private func replace() {
        textView.becomeFirstResponder()
        guard let start = textView.position(from: textView.beginningOfDocument, offset: 6),
              let end = textView.position(from: start, offset: 5),
              let range = textView.textRange(from: start, to: end) else {
            publish(["error": "no_text_range"])
            return
        }
        lastReplacement = "Earth"
        textView.replace(range, withText: "Earth")
        snapshot("replace")
    }

    private func undo() {
        textView.undoManager?.undo()
        snapshot("undo")
    }

    private func redo() {
        textView.undoManager?.redo()
        snapshot("redo")
    }

    private func resetText() {
        textView.undoManager?.removeAllActions()
        textView.text = original
        field.text = ""
        fieldChanges = 0
        viewChanges = 0
        lastReplacement = ""
        snapshot("reset")
    }

    private func snapshot(_ reason: String) {
        let undo = textView.undoManager
        let sel = textView.selectedRange
        publish([
            "reason": reason,
            "view_text": textView.text ?? "",
            "field_text": field.text ?? "",
            "sel_loc": sel.location,
            "sel_len": sel.length,
            "can_undo": undo?.canUndo ?? false,
            "can_redo": undo?.canRedo ?? false,
            "view_changes": viewChanges,
            "field_changes": fieldChanges,
            "last_replacement": lastReplacement,
            "autocorrect": field.autocorrectionType.rawValue,
            "view_focus": textView.isFirstResponder,
            "field_focus": field.isFirstResponder,
        ])
    }

    func textFieldDidEndEditing(_ textField: UITextField) { snapshot("field_end") }

    func textField(_ textField: UITextField, shouldChangeCharactersIn range: NSRange, replacementString string: String) -> Bool {
        fieldChanges += 1
        DispatchQueue.main.async { [weak self] in self?.snapshot("field_change") }
        return true
    }

    func textViewDidChange(_ textView: UITextView) {
        viewChanges += 1
        snapshot("view_change")
    }

    func textViewDidChangeSelection(_ textView: UITextView) {
        if textView.isFirstResponder { snapshot("view_selection") }
    }
}

struct CorrectionScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.corr.receipt") { store in CorrectionVC(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------------ secure-field
final class SecureFieldVC: ParityBaseVC, UITextFieldDelegate {
    private let secret = UITextField()
    private let plain = UITextField()
    private var events: [String] = []
    private var toggles = 0

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        for (field, id, placeholder) in [(plain, "parity.secure.plain", "Username"), (secret, "parity.secure.field", "Password")] {
            field.borderStyle = .roundedRect
            field.placeholder = placeholder
            field.autocorrectionType = .no
            field.autocapitalizationType = .none
            field.delegate = self
            field.addTarget(self, action: #selector(editingChanged), for: .editingChanged)
            field.accessibilityIdentifier = id
            field.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(field)
        }
        secret.isSecureTextEntry = true
        let row = makeButtonRow([
            makeButton("Toggle Secure", id: "parity.secure.toggle") { [weak self] in self?.toggle() },
            makeButton("Focus Secret", id: "parity.secure.focus") { [weak self] in
                self?.secret.becomeFirstResponder()
                self?.snapshot("focus")
            },
            makeButton("Dismiss", id: "parity.secure.dismiss") { [weak self] in
                self?.view.endEditing(true)
                self?.snapshot("dismiss")
            },
        ])
        view.addSubview(row)
        NSLayoutConstraint.activate([
            plain.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 8),
            plain.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 12),
            plain.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -12),
            secret.topAnchor.constraint(equalTo: plain.bottomAnchor, constant: 8),
            secret.leadingAnchor.constraint(equalTo: plain.leadingAnchor),
            secret.trailingAnchor.constraint(equalTo: plain.trailingAnchor),
            row.topAnchor.constraint(equalTo: secret.bottomAnchor, constant: 8),
            row.leadingAnchor.constraint(equalTo: plain.leadingAnchor),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        snapshot("appear")
    }

    private func toggle() {
        toggles += 1
        secret.isSecureTextEntry.toggle()
        snapshot("toggle")
    }

    private func snapshot(_ reason: String) {
        let text = secret.text ?? ""
        let axValue = secret.accessibilityValue ?? ""
        publish([
            "reason": reason,
            "secure": secret.isSecureTextEntry,
            "secret_len": text.count,
            "ax_value_len": axValue.count,
            "ax_value_redacted": !axValue.isEmpty && !axValue.contains(where: { $0.isLetter || $0.isNumber }),
            "secret_focus": secret.isFirstResponder,
            "plain_focus": plain.isFirstResponder,
            "toggles": toggles,
            "events": events.suffix(8).joined(separator: ","),
        ])
    }

    func textFieldDidBeginEditing(_ textField: UITextField) {
        events.append("begin:\(textField === secret ? "secret" : "plain")")
        snapshot("begin")
    }

    func textFieldDidEndEditing(_ textField: UITextField) {
        events.append("end:\(textField === secret ? "secret" : "plain")")
        snapshot("end")
    }

    @objc private func editingChanged() {
        snapshot("change")
    }
}

struct SecureFieldScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.secure.receipt") { store in SecureFieldVC(store: store) }
    }
}

// ------------------------------------------------------------------------------------------------------- ime-composition
/// Drives UITextInput marked text through a CJK-style multi-stage composition (romaji → kana → kanji) and commit.
final class IMECompositionVC: ParityBaseVC, UITextViewDelegate {
    private let textView = UITextView()
    private var changeEvents = 0
    private var changesWhileMarked = 0
    private var stage = "idle"
    private let stages = ["に", "にほ", "日本"]

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        textView.font = UIFont.preferredFont(forTextStyle: .title3)
        textView.layer.borderWidth = 1
        textView.layer.borderColor = UIColor.separator.cgColor
        textView.layer.cornerRadius = 8
        textView.delegate = self
        textView.text = "ab"
        textView.accessibilityIdentifier = "parity.ime.view"
        textView.translatesAutoresizingMaskIntoConstraints = false
        let row = makeButtonRow([
            makeButton("Stage 1", id: "parity.ime.stage1") { [weak self] in self?.compose(0) },
            makeButton("Stage 2", id: "parity.ime.stage2") { [weak self] in self?.compose(1) },
            makeButton("Stage 3", id: "parity.ime.stage3") { [weak self] in self?.compose(2) },
            makeButton("Commit", id: "parity.ime.commit") { [weak self] in self?.commit() },
        ])
        view.addSubview(textView)
        view.addSubview(row)
        NSLayoutConstraint.activate([
            textView.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 8),
            textView.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 12),
            textView.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -12),
            textView.heightAnchor.constraint(equalToConstant: 88),
            row.topAnchor.constraint(equalTo: textView.bottomAnchor, constant: 8),
            row.leadingAnchor.constraint(equalTo: textView.leadingAnchor),
        ])
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        snapshot("appear")
    }

    private func compose(_ index: Int) {
        textView.becomeFirstResponder()
        if index == 0 {
            textView.selectedRange = NSRange(location: 2, length: 0)
        }
        let text = stages[index]
        textView.setMarkedText(text, selectedRange: NSRange(location: text.utf16.count, length: 0))
        stage = "stage\(index + 1)"
        snapshot(stage)
    }

    private func commit() {
        textView.unmarkText()
        stage = "committed"
        snapshot("commit")
    }

    private func snapshot(_ reason: String) {
        var markedText = ""
        if let range = textView.markedTextRange {
            markedText = textView.text(in: range) ?? ""
        }
        let sel = textView.selectedRange
        publish([
            "reason": reason,
            "stage": stage,
            "marked": textView.markedTextRange != nil,
            "marked_text": markedText,
            "text": textView.text ?? "",
            "sel_loc": sel.location,
            "sel_len": sel.length,
            "change_events": changeEvents,
            "changes_while_marked": changesWhileMarked,
            "focus": textView.isFirstResponder,
        ])
    }

    func textViewDidChange(_ textView: UITextView) {
        changeEvents += 1
        if textView.markedTextRange != nil { changesWhileMarked += 1 }
    }
}

struct IMECompositionScreen: View {
    var body: some View {
        ParityUIKitScreen(receiptID: "parity.ime.receipt") { store in IMECompositionVC(store: store) }
    }
}
