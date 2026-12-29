import Foundation
import SwiftSyntax

// MARK: did it run?

/// A patch replaces code; the picture shows it only when that code has run since. A body runs when the views are drawn again. What stands in an
/// `onAppear`, in the branch that is not taken or in a function that only the start of the app calls does not. So every innermost block that
/// holds a change says when it runs: flb_live_mark(number), a function of FLBLive.dylib.
///
/// The mark must not change what the block means. A block of one expression keeps it: the value goes through `flbMark(number, value)`, which gives
/// back what it gets. Before anything else a line `let _ = flbMark(number)` is added, which a result builder allows. A block that
/// stays unclear is left out and counts as not known. No line moves, so the compiler's messages still point into the person's file; the
/// columns may not, and the caller compiles again with --plain before it shows any.
final class Blocks: SyntaxVisitor {
    var found: [(range: Range<AbsolutePosition>, items: CodeBlockItemListSyntax, node: Syntax)] = []
    override func visit(_ n: ClosureExprSyntax) -> SyntaxVisitorContinueKind {
        found.append((n.statements.position..<n.rightBrace.positionAfterSkippingLeadingTrivia, n.statements, Syntax(n)))
        return .visitChildren
    }
    override func visit(_ n: CodeBlockSyntax) -> SyntaxVisitorContinueKind {
        found.append((n.statements.position..<n.rightBrace.positionAfterSkippingLeadingTrivia, n.statements, Syntax(n)))
        return .visitChildren
    }
    override func visit(_ n: SwitchCaseSyntax) -> SyntaxVisitorContinueKind {
        found.append((n.statements.position..<n.endPosition, n.statements, Syntax(n)))
        return .visitChildren
    }
    override func visit(_ n: AccessorBlockSyntax) -> SyntaxVisitorContinueKind {
        if case .getter(let items) = n.accessors { found.append((items.position..<n.rightBrace.positionAfterSkippingLeadingTrivia, items, Syntax(n))) }
        return .visitChildren
    }
}

struct Marks {
    /// (where to write, what), into the text of the new file.
    static func insertions(_ items: CodeBlockItemListSyntax, _ number: Int, value: Bool) -> [(AbsolutePosition, String)]? {
        guard let first = items.first else { return nil }
        let line = [(first.positionAfterSkippingLeadingTrivia, "let _ = flbMark(\(number)); ")]
        guard items.count == 1, value else { return line }
        guard case .expr(var e) = first.item else { return line }  // `return x`, a loop, a declaration
        var start = first.positionAfterSkippingLeadingTrivia
        while true {
            if let t = e.as(TryExprSyntax.self) { e = t.expression } else if let a = e.as(AwaitExprSyntax.self) { e = a.expression } else { break }
            start = e.positionAfterSkippingLeadingTrivia
        }
        if e.is(IfExprSyntax.self) || e.is(SwitchExprSyntax.self) { return line }  // its branches carry their own marks
        if e.tokens(viewMode: .sourceAccurate).contains(where: { $0.text == "=" && $0.parent?.is(AssignmentExprSyntax.self) == true && outside($0, e) }) { return line }
        if let c = e.as(FunctionCallExprSyntax.self), c.calledExpression.trimmedDescription.hasSuffix("fatalError") { return line }
        return [(start, "flbMark(\(number), "), (e.endPositionBeforeTrailingTrivia, ")")]
    }
    /// The assignment is the expression's own and not in a closure inside it.
    static func outside(_ t: TokenSyntax, _ e: ExprSyntax) -> Bool {
        var n = t.parent
        while let x = n, x.id != e.id {
            if x.is(ClosureExprSyntax.self) { return false }
            n = x.parent
        }
        return true
    }
}

/// What makes a block run, in words for a person. Only what the names around it say; a name that is not known gives the plain answer.
func when(_ block: Syntax, member: String, view: Bool) -> String {
    let calls = [
        "onAppear": "this page appears again", "task": "this page appears again", "onDisappear": "this page goes away", "onTapGesture": "it is tapped",
        "onLongPressGesture": "it is pressed long",
        "onChange": "the value it watches changes", "onReceive": "the next message comes", "refreshable": "the list is pulled down", "onSubmit": "the text is sent",
        "onOpenURL": "the app is opened with a link",
        "swipeActions": "the row is swiped", "contextMenu": "the menu opens", "sheet": "the sheet opens", "fullScreenCover": "the page opens",
        "popover": "the popover opens", "alert": "the alert opens",
        "confirmationDialog": "the dialog opens", "onDelete": "a row is deleted", "onMove": "a row is moved", "onEnded": "the gesture ends",
        "onChanged": "the gesture goes on", "ForEach": "such a row is drawn",
        "List": "such a row is drawn", "navigationDestination": "that page opens", "NavigationLink": "that page opens", "Task": "the task is started again",
        "withAnimation": "that animation starts",
    ]
    if block.is(ClosureExprSyntax.self) {
        var labelled: String?, trailing = false, n = block.parent
        if let a = n?.as(LabeledExprSyntax.self) {
            labelled = a.label?.text
            n = a.parent?.parent
        } else if let a = n?.as(MultipleTrailingClosureElementSyntax.self) {
            labelled = a.label.text
            n = a.parent?.parent
        } else {
            trailing = true
        }
        if let call = n?.as(FunctionCallExprSyntax.self) {
            let name = call.calledExpression.as(MemberAccessExprSyntax.self)?.declName.baseName.text ?? call.calledExpression.trimmedDescription
            if name == "Button" || name == "Toggle" || name == "Menu" || name.hasSuffix("Button") {
                // `Button("Go") { }`, `Button { } label: { }` and `Button(action: { })`; the other blocks are the label
                if labelled == "action" || labelled == nil && trailing && !call.arguments.contains(where: { $0.label?.text == "action" }) {
                    return "the button is pressed"
                }
            } else if name == "NavigationLink", labelled == "label" {
                return "it is drawn"
            } else if let said = calls[name] {
                return said
            }
        }
        return "this block runs"
    }
    if block.is(CodeBlockSyntax.self) || block.is(SwitchCaseSyntax.self), let around = block.parent {
        if around.is(IfExprSyntax.self) || around.is(GuardStmtSyntax.self) || block.is(SwitchCaseSyntax.self) { return "its condition holds" }
        if around.is(ForStmtSyntax.self) || around.is(WhileStmtSyntax.self) || around.is(RepeatStmtSyntax.self) { return "its loop runs" }
        if around.is(CatchClauseSyntax.self) { return "that error comes" }
    }
    return view ? "this view is drawn" : "\(member) is called"
}

extension Differ {
    /// The code of `new`, a body, with a mark in each innermost block that holds a change against `old`, and what those blocks are.
    func marked(_ old: Syntax, _ new: Syntax, _ id: String, isValue: Bool, view: Bool) -> String {
        let plain = new.trimmedDescription
        guard marks else { return plain }
        let a = old.tokens(viewMode: .sourceAccurate).map(\.text), tokens = Array(new.tokens(viewMode: .sourceAccurate)), b = tokens.map(\.text)
        var at = Set<Int>()
        // The common start and end are taken off first; what is left is compared in full only when it is small.
        var from = 0
        while from < min(a.count, b.count), a[from] == b[from] { from += 1 }
        var end = 0
        while end < min(a.count, b.count) - from, a[a.count - 1 - end] == b[b.count - 1 - end] { end += 1 }
        let x = Array(a[from..<(a.count - end)]), y = Array(b[from..<(b.count - end)])
        if x.count + y.count > 6000 {
            at.formUnion(from..<max(from + 1, b.count - end))
        } else {
            // A token that went is counted where the next one stands now.
            for c in y.difference(from: x) {
                switch c {
                case .insert(let o, _, _): at.insert(from + o)
                case .remove(let o, _, _): at.insert(min(b.count - 1, from + min(o, y.count)))
                }
            }
        }
        let blocks = Blocks(viewMode: .sourceAccurate)
        blocks.walk(new)
        var chosen: [Int: Int] = [:]  // a block, and the first change in it
        for i in at.sorted() where i < tokens.count {
            let p = tokens[i].positionAfterSkippingLeadingTrivia
            // the innermost block around it; at the end of a block (its last line went) the brace itself
            let inside = blocks.found.indices.filter { blocks.found[$0].range.lowerBound <= p && p <= blocks.found[$0].range.upperBound }
            if let best = inside.min(by: {
                blocks.found[$0].range.upperBound.utf8Offset - blocks.found[$0].range.lowerBound.utf8Offset < blocks.found[$1].range.upperBound.utf8Offset
                    - blocks.found[$1].range.lowerBound.utf8Offset
            }) {
                chosen[best] = chosen[best] ?? i
            }
        }
        if chosen.isEmpty, let outer = blocks.found.indices.first { chosen[outer] = 0 }
        var inserts: [(Int, String)] = []
        let start = new.positionAfterSkippingLeadingTrivia.utf8Offset
        for i in chosen.keys.sorted() {
            let block = blocks.found[i], outermost = i == blocks.found.indices.first, number = firstMark + parts.count
            let made = Marks.insertions(block.items, number, value: outermost ? isValue : true)
            // the same block in a later patch has another number: whoever keeps the list knows it by this
            let same = hash(id + "\0" + text(block.items).joined(separator: " "))
            parts.append([
                "id": made == nil ? -1 : number, "part": id, "block": same, "words": named(block.items), "when": when(block.node, member: id, view: view), "file": file,
                "line": line(tokens[chosen[i]!]), "text": String(lines[line(tokens[chosen[i]!]) - 1].trimmingCharacters(in: .whitespaces).prefix(80)),
            ])
            for (p, t) in made ?? [] { inserts.append((p.utf8Offset - start, t)) }
        }
        var bytes = Array(plain.utf8)
        for (offset, t) in inserts.enumerated().sorted(by: { ($0.element.0, $0.offset) > ($1.element.0, $1.offset) }).map(\.element) {
            bytes.insert(contentsOf: Array(t.utf8), at: offset)
        }
        return String(decoding: bytes, as: UTF8.self)
    }
}
