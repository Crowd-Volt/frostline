import Foundation
import SwiftSyntax

// MARK: a page whose stored properties changed

/// What a page keeps cannot change in a running app: the values that exist have the old shape. But a page is drawn by its `body` alone, and that can be
/// replaced. So the new text of the whole page goes into the patch as a type of its own, `NAME__live`, and the old page's `body` gives
/// `NAME__live(__flb: self)`: every such page, wherever it stands and whoever made it, shows the new one. The rest of the app does not notice, so nothing
/// else has to be compiled.
///
/// Where a value of the new page comes from:
///   its declaration is the same as before    the old page's: what the caller gave, and state by a binding to the old page's own, so that it is kept, also over later patches
///   it is new, or anything of it changed     its own initial value, as after a new start. Without one its callers would have to give it: refused
/// Everything that others can see of the page must be the same, for they go on using the old one: its `init`s, and every member that is not private and changed may
/// be named by nobody outside of it (`elsewhere`).
/// What this does not know it refuses, and what it gets wrong does not compile: the caller then refuses too.
struct StandIn {
    let differ: Differ, old: StructDeclSyntax, new: StructDeclSyntax
    init(_ differ: Differ, _ old: StructDeclSyntax, _ new: StructDeclSyntax) {
        self.differ = differ
        self.old = old
        self.new = new
    }
    var name: String { new.name.text }
    var live: String { name + "__live" }

    enum Drawn { case view, modifier }
    var draws: Drawn? {
        let kinds = new.inheritanceClause?.inheritedTypes.map { $0.type.trimmedDescription.replacingOccurrences(of: "SwiftUI.", with: "") } ?? []
        guard kinds.allSatisfy({ ["View", "ViewModifier", "Sendable"].contains($0) }) else { return nil }
        return kinds.contains("View") ? .view : kinds.contains("ViewModifier") ? .modifier : nil
    }

    /// A stored property as the page declares it.
    struct Stored {
        let decl: VariableDeclSyntax, name: String, type: String?, initial: ExprSyntax?, wrapper: AttributeSyntax?, isLet: Bool, isStatic: Bool, privately: Bool
        var kind: String? { wrapper?.attributeName.trimmedDescription.split(separator: "<").first.map { $0.replacingOccurrences(of: "SwiftUI.", with: "") } }
    }
    func words(_ s: Syntax) -> [String] { s.asProtocol(WithModifiersSyntax.self)?.modifiers.map { $0.trimmedDescription } ?? [] }
    func hidden(_ s: Syntax) -> Bool { words(s).contains { $0 == "private" || $0 == "fileprivate" } }
    func isStatic(_ s: Syntax) -> Bool { words(s).contains { $0 == "static" || $0 == "class" } }

    func stored(_ s: Syntax) throws -> Stored? {
        guard let v = s.as(VariableDeclSyntax.self) else { return nil }
        let computed = v.bindings.allSatisfy { b in
            guard let block = b.accessorBlock, b.initializer == nil else { return false }
            guard case .accessors(let list) = block.accessors else { return true }
            return !list.contains { ["willSet", "didSet"].contains($0.accessorSpecifier.text) }
        }
        if computed { return nil }
        guard v.bindings.count == 1, let b = v.bindings.first, let n = b.pattern.as(IdentifierPatternSyntax.self) else {
            throw no("`\(v.trimmedDescription.prefix(40))` declares several names")
        }
        var wrapper: AttributeSyntax?
        for a in v.attributes {
            guard let x = a.as(AttributeSyntax.self) else { throw no("\(n.identifier.text) has a conditional attribute") }
            if ["MainActor", "available", "nonisolated"].contains(x.attributeName.trimmedDescription) { continue }
            if wrapper != nil { throw no("\(n.identifier.text) has two property wrappers") }
            wrapper = x
        }
        return Stored(
            decl: v, name: n.identifier.text, type: b.typeAnnotation?.type.trimmedDescription, initial: b.initializer?.value, wrapper: wrapper,
            isLet: v.bindingSpecifier.text == "let",
            isStatic: isStatic(s), privately: hidden(s))
    }

    func no(_ why: String) -> Relaunch { Relaunch(reason: (differ.standIns[name] ?? "\(name) changed") + ", and it cannot be drawn anew: " + why) }

    /// The type of an initial value where its text alone says it; nil when it does not.
    func typed(_ e: ExprSyntax?) -> String? {
        guard let e else { return nil }
        if e.is(BooleanLiteralExprSyntax.self) { return "Bool" }
        if e.is(IntegerLiteralExprSyntax.self) { return "Int" }
        if e.is(FloatLiteralExprSyntax.self) { return "Double" }
        if e.is(StringLiteralExprSyntax.self) { return "String" }
        // `Thing()`, `Thing<A, B> { }`, `Thing.shared`: where that is not a Thing, the patch does not compile
        func type(_ x: ExprSyntax) -> String? {
            let t = x.trimmedDescription
            return t.first?.isUppercase == true && t.allSatisfy { $0.isLetter || $0.isNumber || " _.<>,?[]".contains($0) } ? t : nil
        }
        if let c = e.as(FunctionCallExprSyntax.self), let t = type(c.calledExpression) { return t.split(separator: ".").last?.first?.isUppercase == true ? t : nil }
        if let m = e.as(MemberAccessExprSyntax.self), ["shared", "default", "standard", "main"].contains(m.declName.baseName.text), let base = m.base {
            return type(base)
        }
        return nil
    }

    /// Whether a value is the same each time it is made: literals, and lists of them.
    func fixed(_ e: ExprSyntax) -> Bool {
        if let s = e.as(StringLiteralExprSyntax.self) { return s.segments.allSatisfy { $0.is(StringSegmentSyntax.self) } }
        if let p = e.as(PrefixOperatorExprSyntax.self) { return p.operator.text == "-" && fixed(p.expression) }
        if let a = e.as(ArrayExprSyntax.self) { return a.elements.allSatisfy { fixed($0.expression) } }
        return [.booleanLiteralExpr, .integerLiteralExpr, .floatLiteralExpr, .nilLiteralExpr].contains(e.kind)
    }

    func make(_ why: String) throws {
        guard let draws else { throw no("it is no page") }
        for a in new.attributes {
            guard a.as(AttributeSyntax.self).map({ ["MainActor", "available"].contains($0.attributeName.trimmedDescription) }) == true else {
                throw no("it has the attribute \(a.trimmedDescription)")
            }
        }
        let before = old.memberBlock.members.map { Syntax($0.decl) }, after = new.memberBlock.members.map { Syntax($0.decl) }
        func inits(_ l: [Syntax]) -> [InitializerDeclSyntax] { l.compactMap { $0.as(InitializerDeclSyntax.self) } }
        guard inits(before).map({ text($0) }) == inits(after).map({ text($0) }) else { throw no("its `init` changed, and who makes such a page calls the old one") }
        let set = Set(inits(before).flatMap { text($0) })  // what an `init` names it may set
        // Under #if only what did not change, and nothing that the page keeps: which side counts, the compiler knows as well for the stand-in.
        func conditions(_ l: [Syntax]) -> [IfConfigDeclSyntax] { l.compactMap { $0.as(IfConfigDeclSyntax.self) } }
        guard conditions(before).map({ text($0) }) == conditions(after).map({ text($0) }) else { throw no("something under #if changed in it") }
        for clause in conditions(after).flatMap({ Array($0.clauses) }) {
            guard let held = clause.elements?.as(MemberBlockItemListSyntax.self) else {
                if clause.elements == nil { continue }
                throw no("it has something under #if that is not known")
            }
            for m in held where !["function", "computed"].contains(differ.kind(Syntax(m.decl))) {
                throw no("it has more than functions and computed properties under #if")
            }
        }
        for s in before + after where s.is(SubscriptDeclSyntax.self) || s.is(MacroExpansionDeclSyntax.self) {
            throw no("it has a declaration whose meaning in a stand-in is not known")
        }

        // What others can see of it.
        func key(_ s: Syntax) -> String { (isStatic(s) ? "static " : "") + differ.title(s) }
        func named(_ s: Syntax) -> String? {
            s.as(FunctionDeclSyntax.self)?.name.text ?? s.as(VariableDeclSyntax.self)?.bindings.first?.pattern.trimmedDescription
                ?? s.asProtocol(NamedDeclSyntax.self)?.name.text
        }
        let was = Dictionary(grouping: before, by: key), isNow = Dictionary(grouping: after, by: key)
        let outside = differ.around(old, in: differ.oldText) + " " + differ.around(new, in: differ.newText)
        var changedTypes: Set<String> = []
        for s in before + after where !s.is(InitializerDeclSyntax.self) && !s.is(IfConfigDeclSyntax.self) {
            guard let n = named(s) else { throw no("it has a declaration of a kind that is not known") }
            let x = was[key(s)] ?? [], y = isNow[key(s)] ?? []
            if x.count == y.count, zip(x, y).allSatisfy({ same($0, $1) }) { continue }
            if differ.kind(s) == "type" { changedTypes.insert(n) }
            // a type inside the page that stays the old one goes on with old pages
            if let inner = after.first(where: { differ.kind($0) == "type" && same_($0, was[key($0)]) && differ.reaches($0.trimmedDescription, name, n) }) {
                throw no("its `\(named(inner) ?? "")` names its `\(n)`")
            }
            if x.isEmpty { differ.note(n, s) }
            if n == "body" || hidden(s) && !differ.extended(name) { continue }
            if differ.extended(name) ? differ.mentions(outside, n) : differ.reaches(outside, name, n, isStatic: isStatic(s) || differ.kind(s) == "type") {
                throw no("other code of the file names its `\(n)`")
            }
            if !hidden(s) && !differ.alone(s) {
                differ.elsewhere.insert(name + "." + n)
                if differ.outward(s) { differ.shared.insert(name + "." + n) }
                if isStatic(s) || differ.kind(s) == "type" { differ.statics.insert(name + "." + n) }
            }
        }

        let generics = new.genericParameterClause, given = generics.map { "<" + $0.parameters.map(\.name.text).joined(separator: ", ") + ">" } ?? ""
        var lines: [String] = [], fills: [String] = [], reasons: [String] = [], anew: [String] = []
        func place(_ s: some SyntaxProtocol) -> String { "#sourceLocation(file: \"\(differ.file)\", line: \(differ.line(s)))\n" }
        for s in after {
            if s.is(InitializerDeclSyntax.self) { continue }  // nobody makes the stand-in but the old page
            if s.is(IfConfigDeclSyntax.self) {
                lines.append(place(s) + s.trimmedDescription)
                continue
            }
            let same_ = (was[key(s)] ?? []).count == 1 && (isNow[key(s)] ?? []).count == 1 && same(was[key(s)]![0], s)
            if differ.kind(s) == "type" {
                // A type inside the page stays the one that the old page's values have; a changed one is new, and nothing of the old kind goes into it.
                if same_, let n = named(s) {
                    lines.append("fileprivate typealias \(n) = \(name)\(given).\(n)")
                } else {
                    lines.append(place(s) + s.trimmedDescription)
                    if let n = named(s) { reasons.append(n) }
                }
                continue
            }
            guard let p = try stored(s) else {
                lines.append(place(s) + code(s, was[key(s)]?.first))
                continue
            }
            let mentioned = set.contains(p.name) || set.contains("_" + p.name)
            let kept = same_ && !changedTypes.contains { t in text(p.decl).contains(t) }
            if p.isStatic {
                if !p.isLet { throw no("it keeps `\(p.name)` for all its pages together") }
                lines.append(place(s) + s.trimmedDescription)
                if !kept { reasons.append(p.name) }
                continue
            }
            if !kept {
                if mentioned { throw no("its `init` sets `\(p.name)`, which changed") }
                let optional = p.type?.hasSuffix("?") == true && !p.isLet
                guard
                    p.initial != nil || optional
                        || [
                            "Environment", "EnvironmentObject", "AppStorage", "SceneStorage", "Query", "FetchRequest", "SectionedFetchRequest", "GestureState",
                            "ScaledMetric", "Namespace", "FocusState",
                        ].contains(p.kind ?? "")
                else {
                    throw no("who makes such a page has to give it `\(p.name)`")
                }
                lines.append(place(s) + s.trimmedDescription)
                reasons.append(p.name)
                continue
            }
            let type = p.type ?? typed(p.initial), mods = p.decl.modifiers.map { $0.trimmedDescription }.filter { $0 != "nonisolated" }.joined(separator: " ") + " "
            switch p.kind {
            case nil:
                if let initial = p.initial, p.isLet || p.privately && !mentioned {
                    // A number, a word: the same text, the same value. Anything else (`UUID()`, `Int.random(in:)`, a timer) is another one each time it is made, and the old page makes a
                    // stand-in whenever it is drawn: so it is taken from the old page, or named where its type is not written down.
                    if fixed(initial) {
                        lines.append(place(s) + s.trimmedDescription)
                    } else if let type, p.decl.attributes.isEmpty {
                        lines.append("\(mods)\(p.isLet ? "let" : "var") \(p.name): \(type)")
                        fills.append("self.\(p.name) = old.\(p.name)")
                    } else {
                        lines.append(place(s) + s.trimmedDescription)
                        anew.append(p.name)
                    }
                    continue
                }
                lines.append(place(s) + s.trimmedDescription)
                fills.append("self.\(p.name) = old.\(p.name)")
            case "State":
                guard let type else {
                    lines.append(place(s) + s.trimmedDescription)
                    anew.append(p.name)
                    if mentioned { throw no("its `init` sets `\(p.name)`, and its type is not written down") }
                    continue
                }
                lines.append("@SwiftUI.Binding \(mods)var \(p.name): \(type)")
                fills.append("self._\(p.name) = old._\(p.name).projectedValue")
            case "FocusState":
                guard let type else {
                    lines.append(place(s) + s.trimmedDescription)
                    anew.append(p.name)
                    continue
                }
                lines.append("@SwiftUI.FocusState<\(type)>.Binding \(mods)var \(p.name): \(type)")
                fills.append("self._\(p.name) = old._\(p.name).projectedValue")
            case "StateObject":
                guard let type else { throw no("the type of `\(p.name)` is not written down") }
                lines.append("@SwiftUI.ObservedObject \(mods)var \(p.name): \(type)")
                fills.append("self._\(p.name) = SwiftUI.ObservedObject(wrappedValue: old.\(p.name))")
            case "Binding", "Bindable", "ObservedObject":
                lines.append(place(s) + s.trimmedDescription)
                fills.append("self._\(p.name) = old._\(p.name)")
            case "Environment", "EnvironmentObject", "AppStorage", "SceneStorage", "Query", "FetchRequest", "SectionedFetchRequest", "ScaledMetric":
                if mentioned { throw no("its `init` sets `\(p.name)`") }
                lines.append(place(s) + s.trimmedDescription)  // looks up again what it stands for
            case "GestureState", "Namespace":
                lines.append(place(s) + s.trimmedDescription)
                anew.append(p.name)
            default: throw no("`\(p.name)` has the wrapper @\(p.kind!), whose meaning in a stand-in is not known")
            }
        }

        let body = "\(name).body"
        guard let drawn = after.first(where: { named($0) == "body" && !isStatic($0) }), before.contains(where: { named($0) == "body" && !isStatic($0) }) else {
            throw no("it has no `body` of its own")
        }
        let at = differ.attributes(drawn.asProtocol(WithAttributesSyntax.self)!.attributes), number = differ.marks ? differ.firstMark + differ.parts.count : -1
        if let why = at.no { throw no("its body cannot be replaced: " + why) }
        // The picture has the change when the old page's body has run (it gives the new page) and every changed block of the new page has.
        let shown = after.first { s in !same_(s, was[key(s)]) && named(s) != "body" } ?? drawn
        differ.parts.append([
            "id": number, "part": name, "block": differ.hash(name + "\0" + text(new).joined(separator: " ")), "words": differ.named(new), "when": "this page is drawn",
            "file": differ.file, "line": differ.line(shown),
            "text": String(differ.lines[differ.line(shown) - 1].trimmingCharacters(in: .whitespaces).prefix(80)),
        ])
        let one = differ.marks ? "flbMark(\(number), \(live)(__flb: self))" : "\(live)(__flb: self)"
        let replaced: String
        switch draws {
        case .view:
            guard let v = drawn.as(VariableDeclSyntax.self), differ.isView(v.bindings.first?.typeAnnotation?.type) else { throw no("its body is not `some View`") }
            replaced = "@_dynamicReplacement(for: body) fileprivate var __live_body: some View { \(one) }"
        case .modifier:
            guard let f = drawn.as(FunctionDeclSyntax.self), differ.isView(f.signature.returnClause?.type), differ.name(f) == "body(content:)" else {
                throw no("its body is not `body(content:) -> some View`")
            }
            replaced = "@_dynamicReplacement(for: body(content:)) fileprivate func __live_body(content: Content) -> some View { content.modifier(\(one)) }"
        }
        let head = [
            new.attributes.trimmedDescription, "fileprivate struct \(live)" + (generics?.trimmedDescription ?? "") + (new.inheritanceClause?.trimmedDescription ?? ""),
            new.genericWhereClause?.trimmedDescription ?? "",
        ].filter { !$0.isEmpty }.joined(separator: " ")
        let fill = "@inline(never) fileprivate init(__flb old: \(name)\(given)) {\n" + fills.joined(separator: "\n") + "\n}"
        differ.fresh.append(Member(id: live, context: [], code: head + " {\n" + (lines + [fill]).map(closed).joined(separator: "\n") + "\n}", kind: "stand-in"))
        differ.members.append(Member(id: body, context: [name], code: replaced, kind: "view"))
        differ.changed.append(name)
        differ.anew += anew.map { name + "." + $0 }
    }

    func same_(_ s: Syntax, _ others: [Syntax]?) -> Bool { others?.count == 1 && same(others![0], s) }

    /// A function or computed property of the new page, with a mark in each block that changed.
    func code(_ s: Syntax, _ before: Syntax?) -> String {
        guard differ.marks, let before, !same(before, s) else { return s.trimmedDescription }
        func with(_ block: Syntax, _ was: Syntax, value: Bool, view: Bool) -> String {
            let whole = s.trimmedDescription, from = block.positionAfterSkippingLeadingTrivia.utf8Offset - s.positionAfterSkippingLeadingTrivia.utf8Offset,
                bytes = Array(whole.utf8), length = block.trimmedDescription.utf8.count
            let marked = differ.marked(
                was, block, name + "." + (s.as(FunctionDeclSyntax.self).map(differ.name) ?? differ.title(s).replacingOccurrences(of: "var ", with: "")), isValue: value,
                view: view)
            return String(decoding: bytes[..<from], as: UTF8.self) + marked + String(decoding: bytes[(from + length)...], as: UTF8.self)
        }
        if let f = s.as(FunctionDeclSyntax.self), let g = before.as(FunctionDeclSyntax.self), let x = g.body, let y = f.body, !same(x, y) {
            return with(Syntax(y), Syntax(x), value: f.signature.returnClause != nil, view: differ.isView(f.signature.returnClause?.type))
        }
        if let v = s.as(VariableDeclSyntax.self), let w = before.as(VariableDeclSyntax.self), v.bindings.count == 1, let x = w.bindings.first?.accessorBlock,
            let y = v.bindings.first?.accessorBlock, !same(x, y)
        {
            return with(Syntax(y), Syntax(x), value: true, view: differ.isView(v.bindings.first?.typeAnnotation?.type))
        }
        return s.trimmedDescription
    }
}

extension Differ {
    /// The text of the file without one of its declarations.
    func around(_ s: some SyntaxProtocol, in whole: String) -> String {
        let bytes = Array(whole.utf8)
        return String(decoding: bytes[..<s.position.utf8Offset], as: UTF8.self) + " " + String(decoding: bytes[s.endPosition.utf8Offset...], as: UTF8.self)
    }
    /// Whether `text`, code outside of the type `type` and without an extension of it, can mean the member `name`: as `x.name`, or as a value given to it, `Type(name: 1)`.
    /// Only a member of the type itself is ever written without an x: `f(.name)`. A dot that begins a line may go on with the line before.
    /// The same word for something else does not count. engine.py has the same rule for the other files.
    func reaches(_ text: String, _ type: String, _ name: String, isStatic: Bool = true) -> Bool {
        guard mentions(text, name) else { return false }
        func find(_ pattern: String, _ s: String) -> [Range<String.Index>] {
            (try! NSRegularExpression(pattern: pattern)).matches(in: s, range: NSRange(s.startIndex..., in: s)).compactMap { Range($0.range, in: s) }
        }
        let t = NSRegularExpression.escapedPattern(for: type), n = NSRegularExpression.escapedPattern(for: name)
        if !find("=\\s*\(t)\\b(?!\\s*[(<])", text).isEmpty { return true }  // another name for the type
        let others = (try! NSRegularExpression(pattern: "(?<![\\w.])self\\s*\\.\\s*\(n)\\b")).stringByReplacingMatches(
            in: text, range: NSRange(text.startIndex..., in: text), withTemplate: "")
        if !find((isStatic ? "" : "(?m)([\\w)\\]}\">!`\\\\/]\\s*|\\?|^\\s*)") + "\\.\\s*`?\(n)\\b", others).isEmpty { return true }
        for call in find("(\\b\(t)\\s*(<[^()]*>)?|\\.init)\\s*\\(", text) {
            var depth = 1, at = call.upperBound
            while at < text.endIndex, depth > 0 {
                if text[at] == "(" { depth += 1 } else if text[at] == ")" { depth -= 1 }
                at = text.index(after: at)
            }
            if !find("\\b\(n)`?\\s*:", String(text[call.upperBound..<at])).isEmpty { return true }
        }
        return false
    }
    /// Whether the file has an extension of the page: it sees private members.
    func extended(_ name: String) -> Bool { (oldText + newText).contains("extension \(name)") }
    /// New code has no mark of its own. Whoever keeps the list of what ran finds it by the names in a block that has one, and knows by `hash` whether it is still the same.
    func note(_ name: String, _ s: some SyntaxProtocol) { newCode.append(["name": name, "hash": hash(text(s).joined(separator: " ")), "words": named(s)]) }
    func named(_ s: some SyntaxProtocol) -> [String] {
        Set(s.tokens(viewMode: .sourceAccurate).compactMap { if case .identifier(let n) = $0.tokenKind { n } else { nil } }).sorted()
    }
    func hash(_ s: String) -> String {
        var h: UInt64 = 0xcbf29ce484222325
        for byte in s.utf8 { h = (h ^ UInt64(byte)) &* 0x100000001b3 }
        return String(h, radix: 16)
    }
}
