// The walk through two versions of a file, side by side: what differs, and the text that takes its place in the running app.
import Foundation
import SwiftSyntax

struct Member {
    let id: String
    let context: [String]
    let code: String
    let kind: String
}

final class Differ {
    let file: String, module: String, touched: Set<String>
    var members: [Member] = [], changed: [String] = [], fresh: [Member] = [], news: [String] = []
    var elsewhere: Set<String> = [], came: Set<String> = [], went: Set<String> = [], shared: Set<String> = [], statics: Set<String> = []
    var newCode: [[String: Any]] = []
    var parts: [[String: Any]] = [], marks = false, firstMark = 0, anew: [String] = []
    var standIns: [String: String] = [:]  // a page that needs one, and what changed in it
    let oldText: String, newText: String, newTypes: Set<String>
    lazy var lines = newText.split(separator: "\n", omittingEmptySubsequences: false)
    let old: SourceLocationConverter, new: SourceLocationConverter
    init(file: String, module: String, touched: Set<String>, old: SourceFileSyntax, new: SourceFileSyntax) {
        oldText = old.description
        newText = new.description
        self.file = file
        self.module = module
        self.touched = touched
        let types = { (f: SourceFileSyntax) in
            Set(f.statements.compactMap { s in s.item.asProtocol(DeclGroupSyntax.self) == nil ? nil : s.item.asProtocol(NamedDeclSyntax.self)?.name.text })
        }
        newTypes = types(new).subtracting(types(old))
        self.old = SourceLocationConverter(fileName: file, tree: old)
        self.new = SourceLocationConverter(fileName: file, tree: new)
    }
    func line(_ s: some SyntaxProtocol) -> Int { new.location(for: s.positionAfterSkippingLeadingTrivia).line }

    // MARK: walking

    /// `static let` in a type or `let` in the file, with its value: it is made when it is first used, wherever that is. In each later patch of the file it is made again.
    func constant(_ s: Syntax, _ context: [String]) -> Bool {
        guard let v = s.as(VariableDeclSyntax.self), v.bindingSpecifier.text == "let", v.bindings.count == 1, let b = v.bindings.first, b.initializer != nil,
            b.pattern.is(IdentifierPatternSyntax.self)
        else { return false }
        return context.isEmpty || isStatic(s) && v.modifiers.contains { $0.name.text == "static" }
    }

    /// May stand anywhere among its neighbours, and may come and go: nothing depends on its place.
    func free(_ s: Syntax, _ context: [String]) -> Bool {
        if constant(s, context) { return true }
        if let e = s.as(ExtensionDeclSyntax.self) { return e.inheritanceClause == nil && e.genericWhereClause == nil && e.attributes.isEmpty || ofNew(e) }
        return ["function", "computed", "type"].contains(kind(s))
    }

    /// An extension of a type that came with this file: whoever does not know the type does not know it either, so it may hold what an extension can.
    func ofNew(_ e: ExtensionDeclSyntax) -> Bool { newTypes.contains(e.extendedType.trimmedDescription) }

    func items(_ allA: [Syntax], _ allB: [Syntax], _ context: [String], replaceable: String?, scope: Added.Context) throws {
        func key(_ s: Syntax) -> String { (isStatic(s) ? "static " : "") + title(s) }
        let once = { (l: [Syntax]) in Set(Dictionary(grouping: l.filter { self.free($0, context) }, by: key).filter { $0.value.count == 1 }.keys) }
        let onceA = once(allA), onceB = once(allB), namesA = Set(allA.map(key)), namesB = Set(allB.map(key))
        // Pairs by name where a name stands once on both sides; what is only on one side came or went, also several of one name (two extensions of a type).
        let pairs = onceA.intersection(onceB)
        let went = allA.filter { free($0, context) && !namesB.contains(key($0)) }, came = allB.filter { free($0, context) && !namesA.contains(key($0)) }
        if replaceable == nil || (went.isEmpty && came.isEmpty) {
            let gone = Set(went.map(key)), arrived = Set(came.map(key))
            let a = allA.filter { !pairs.contains(key($0)) && !gone.contains(key($0)) }, b = allB.filter { !pairs.contains(key($0)) && !arrived.contains(key($0)) }
            if a.count == b.count {
                let before = Dictionary(allA.filter { pairs.contains(key($0)) }.map { (key($0), $0) }, uniquingKeysWith: { x, _ in x })
                for y in allB { if let x = before[key(y)] { try item(x, y, context, replaceable: replaceable) } }
                for (x, y) in zip(a, b) { try item(x, y, context, replaceable: replaceable) }
                for x in went { try move(x, came: false, context, scope) }
                for y in came { try move(y, came: true, context, scope) }
                return
            }
        }
        let a = allA, b = allB
        guard a.count == b.count else {
            // What came and went, by kind: the numbers behind "which edits could be allowed next".
            let before = Dictionary(a.map { (title($0), $0) }, uniquingKeysWith: { x, _ in x }),
                after = Dictionary(b.map { (title($0), $0) }, uniquingKeysWith: { x, _ in x })
            let added = after.filter { before[$0.key] == nil }, removed = before.filter { after[$0.key] == nil }
            let kinds = Set(added.values.map { "+" + kind($0) } + removed.values.map { "-" + kind($0) }).sorted().joined(separator: " ")
            throw Relaunch(reason: "a declaration was added or removed [\(kinds)]" + ((added.keys.sorted().first ?? removed.keys.sorted().first).map { ": " + $0 } ?? ""))
        }
        for (x, y) in zip(a, b) { try item(x, y, context, replaceable: replaceable) }
    }

    func isStatic(_ s: Syntax) -> Bool { s.asProtocol(WithModifiersSyntax.self)?.modifiers.contains { ["static", "class"].contains($0.name.text) } ?? false }

    func move(_ s: Syntax, came: Bool, _ context: [String], _ scope: Added.Context) throws {
        let verb = came ? "added" : "removed"
        func refuse(_ why: String) -> Relaunch {
            Relaunch(reason: "a declaration was added or removed [\(came ? "+" : "-")\(kind(s))]: \(title(s)) was \(verb), and \(why)")
        }
        if let e = s.as(ExtensionDeclSyntax.self), came, ofNew(e) {
            let l = Exact(viewMode: .sourceAccurate)
            l.walk(s)
            if let no = l.no { throw refuse(no) }
            news.append("+" + title(s))
            note(e.extendedType.trimmedDescription, s)
            fresh.append(Member(id: title(s), context: [], code: "#sourceLocation(file: \"\(file)\", line: \(line(s)))\n" + s.trimmedDescription, kind: "new extension"))
            return
        }
        if let e = s.as(ExtensionDeclSyntax.self) {  // each of its members on its own
            for m in e.memberBlock.members {
                guard free(Syntax(m.decl), context + [e.extendedType.trimmedDescription]) else {
                    throw refuse("it holds more than functions, computed properties, constants and types")
                }
                try move(Syntax(m.decl), came: came, context + [e.extendedType.trimmedDescription], .other)
            }
            return
        }
        guard let mods = s.asProtocol(WithModifiersSyntax.self)?.modifiers, let attrs = s.asProtocol(WithAttributesSyntax.self)?.attributes else {
            throw refuse("its kind is not known")
        }
        let words = mods.map(\.name.text)
        for w in words
        where !["private", "fileprivate", "internal", "package", "public", "final", "static", "mutating", "nonmutating", "nonisolated", "indirect"].contains(w) {
            throw refuse("it is declared `\(w)`")
        }
        let isType = kind(s) == "type"
        for a in attrs {
            guard let n = a.as(AttributeSyntax.self)?.attributeName.trimmedDescription,
                ["ViewBuilder", "MainActor", "available", "discardableResult", "ToolbarContentBuilder", "Sendable", "Observable"].contains(n)
            else { throw refuse("it has an attribute whose meaning in a running app is not known") }
        }
        let name: String
        if let f = s.as(FunctionDeclSyntax.self) {
            name = f.name.text
        } else if let v = s.as(VariableDeclSyntax.self) {
            guard v.bindings.count == 1, let p = v.bindings.first?.pattern.as(IdentifierPatternSyntax.self) else { throw refuse("it declares several names") }
            name = p.identifier.text
        } else if let t = s.asProtocol(NamedDeclSyntax.self) {
            name = t.name.text
        } else {
            throw refuse("its kind is not known")
        }
        if isType, let i = s.asProtocol(DeclGroupSyntax.self)?.inheritanceClause?.trimmedDescription,
            ["Intent", "AppEntity", "AppEnum", "AppShortcuts", "Widget", "Test"].contains(where: i.contains)
        {
            throw refuse("the system finds such types when the app is installed")
        }
        let hidden = words.contains("private") || words.contains("fileprivate")
        if let no = Added(name: name, privately: hidden, type: isType, context: scope).no { throw refuse(no) }
        // The other side of the edit must not name it at all: before, nothing meant it; after, nothing means it any more.
        if mentions(came ? oldText : newText, name) { throw refuse("the file \(came ? "named" : "still names") `\(name)` \(came ? "before" : "")") }
        if !hidden && !alone(s) {
            let long = (scope == .value ? context.last.map { $0 + "." } ?? "" : "") + name
            if came { self.came.insert(long) } else { went.insert(long) }
            if outward(s) { shared.insert(long) }
            if isStatic(s) || kind(s) == "type" { statics.insert(long) }
        }
        news.append((came ? "+" : "-") + (context + [name]).joined(separator: "."))
        guard came else { return }
        let l = Exact(viewMode: .sourceAccurate)
        l.walk(s)
        if let no = l.no { throw refuse(no) }
        note(name, s)
        fresh.append(
            Member(
                id: (context + [name]).joined(separator: "."), context: context, code: "#sourceLocation(file: \"\(file)\", line: \(line(s)))\n" + s.trimmedDescription,
                kind: "new " + kind(s)))
    }

    /// Whether another module can name it: it says so itself, or the extension around it does.
    func outward(_ s: some SyntaxProtocol) -> Bool {
        var n: Syntax? = Syntax(s)
        while let x = n, x.id == s.id || !(x.asProtocol(DeclGroupSyntax.self) != nil && !x.is(ExtensionDeclSyntax.self)) {
            if x.asProtocol(WithModifiersSyntax.self)?.modifiers.contains(where: { ["public", "package", "open"].contains($0.name.text) }) == true { return true }
            n = x.parent
        }
        return false
    }

    /// Whether no other file can reach `s`: the type it is declared in is private to this one, and no protocol that others know lets them at it.
    func alone(_ s: some SyntaxProtocol) -> Bool {
        var around = s.parent
        while let n = around {
            if let type = n.asProtocol(DeclGroupSyntax.self), let name = n.asProtocol(NamedDeclSyntax.self)?.name.text,
                let mods = n.asProtocol(WithModifiersSyntax.self)?.modifiers,
                mods.contains(where: { ["private", "fileprivate"].contains($0.name.text) }), !extended(name),
                type.inheritanceClause?.inheritedTypes.allSatisfy({
                    ["View", "SwiftUI.View", "ViewModifier", "SwiftUI.ViewModifier", "Sendable"].contains($0.type.trimmedDescription)
                }) ?? true
            {
                return true
            }
            around = n.parent
        }
        return false
    }

    func mentions(_ text: String, _ name: String) -> Bool {
        var from = text.startIndex
        func part(_ c: Character) -> Bool { c.isLetter || c.isNumber || c == "_" }
        while let r = text.range(of: name, range: from..<text.endIndex) {
            if (r.lowerBound == text.startIndex || !part(text[text.index(before: r.lowerBound)])) && (r.upperBound == text.endIndex || !part(text[r.upperBound])) {
                return true
            }
            from = text.index(after: r.lowerBound)
        }
        return false
    }

    func kind(_ s: Syntax) -> String {
        if s.is(FunctionDeclSyntax.self) { return "function" }
        if let v = s.as(VariableDeclSyntax.self) { return v.bindings.allSatisfy { $0.accessorBlock != nil && $0.initializer == nil } ? "computed" : "stored" }
        if s.is(ImportDeclSyntax.self) { return "import" }
        if s.asProtocol(DeclGroupSyntax.self) != nil { return s.is(ExtensionDeclSyntax.self) ? "extension" : "type" }
        if s.is(EnumCaseDeclSyntax.self) { return "case" }
        return "other"
    }

    func title(_ s: Syntax) -> String {
        if let f = s.as(FunctionDeclSyntax.self) { return "func " + name(f) }
        if let v = s.as(VariableDeclSyntax.self) { return v.bindingSpecifier.text + " " + (v.bindings.first?.pattern.trimmedDescription ?? "") }
        if let t = s.asProtocol(NamedDeclSyntax.self) { return t.name.text }
        if s.is(InitializerDeclSyntax.self) { return "init" }
        if let e = s.as(ExtensionDeclSyntax.self) { return "extension " + e.extendedType.trimmedDescription }
        if let i = s.as(ImportDeclSyntax.self) { return i.trimmedDescription }
        return String(s.trimmedDescription.prefix(40))
    }

    func name(_ f: FunctionDeclSyntax) -> String {
        f.name.text + "(" + f.signature.parameterClause.parameters.map { $0.firstName.text + ":" }.joined() + ")"
    }

    /// `replaceable` is nil, or why nothing in here may be replaced.
    func item(_ a: Syntax, _ b: Syntax, _ context: [String], replaceable no: String?) throws {
        if let x = a.asProtocol(DeclGroupSyntax.self), let y = b.asProtocol(DeclGroupSyntax.self), a.kind == b.kind {
            guard shell(a, without: [Syntax(x.memberBlock)]) == shell(b, without: [Syntax(y.memberBlock)]) else {
                throw Relaunch(reason: "the declaration of \(title(b)) changed")
            }
            var inner = no, path = context
            if let e = b.as(ExtensionDeclSyntax.self) {
                path.append(e.extendedType.trimmedDescription)
                if e.genericWhereClause != nil { inner = inner ?? "it is in an extension with a where clause" }
            } else if let n = b.asProtocol(NamedDeclSyntax.self) {
                path.append(n.name.text)
            }
            if b.is(ProtocolDeclSyntax.self) { inner = inner ?? "it is in a protocol" }
            if b.is(ActorDeclSyntax.self) { inner = inner ?? "it is in an actor" }
            let scope: Added.Context = b.is(StructDeclSyntax.self) || b.is(EnumDeclSyntax.self) ? .value : .other
            let page = context.isEmpty ? b.as(StructDeclSyntax.self).flatMap { new in a.as(StructDeclSyntax.self).map { StandIn(self, $0, new) } } : nil
            if let page, let why = standIns[page.name] { return try page.make(why) }
            do {
                return try items(x.memberBlock.members.map { Syntax($0.decl) }, y.memberBlock.members.map { Syntax($0.decl) }, path, replaceable: inner, scope: scope)
            } catch let r as Relaunch where page?.draws != nil {
                standIns[page!.name] = r.reason
                throw Again()
            }
        }
        if let f = b.as(FunctionDeclSyntax.self), let g = a.as(FunctionDeclSyntax.self) { return try function(g, f, context, no) }
        if let v = b.as(VariableDeclSyntax.self), let w = a.as(VariableDeclSyntax.self) { return try property(w, v, context, no) }
        if !same(a, b) { throw Relaunch(reason: "\(title(b)) changed, and it is not the body of a function or computed property") }
    }

    // MARK: what can be replaced

    func attributes(_ list: AttributeListSyntax) -> (keep: String, no: String?) {
        // Known to keep their meaning on a replacement; any other attribute may be a macro, or decide how callers reach the member.
        let fine: Set<String> = ["ViewBuilder", "MainActor", "available", "discardableResult", "ToolbarContentBuilder", "Sendable", "escaping"]
        for a in list {
            guard let x = a.as(AttributeSyntax.self) else { return ("", "it has a conditional attribute") }
            let n = x.attributeName.trimmedDescription
            if !fine.contains(n) { return ("", "it has the attribute @\(n)") }
        }
        return (list.trimmedDescription, nil)
    }

    func modifiers(_ list: DeclModifierListSyntax) -> (keep: String, no: String?) {
        var keep: [String] = []
        for m in list {
            switch m.name.text {
            case "private", "fileprivate", "internal", "public", "final": break  // the replacement has its own
            case "static", "mutating", "nonmutating", "nonisolated": keep.append(m.trimmedDescription)
            default: return ("", "it is declared `\(m.name.text)`")
            }
        }
        return (keep.joined(separator: " "), nil)
    }

    /// A hidden result type is fixed in the running app (its size and its conformances are cached). Only `some View` is erased to AnyView by the compiler when the function is replaceable.
    func result(_ t: TypeSyntax?, _ was: some SyntaxProtocol, _ now: some SyntaxProtocol) -> String? {
        guard let t, t.tokens(viewMode: .sourceAccurate).contains(where: { $0.text == "some" }), !literally(was, now) else { return nil }
        let words = text(t)
        return words == ["some", "View"] || words == ["some", "SwiftUI", ".", "View"]
            ? nil : "it returns `\(t.trimmedDescription)`, whose real type may not change in a running app"
    }

    /// The two differ in the text of strings, in numbers, or in `true` and `false` alone. No type depends on such a value, only on its kind.
    func literally(_ a: some SyntaxProtocol, _ b: some SyntaxProtocol) -> Bool {
        let x = Array(a.tokens(viewMode: .sourceAccurate)), y = Array(b.tokens(viewMode: .sourceAccurate))
        guard x.count == y.count else { return false }
        return zip(x, y).allSatisfy { p, q in
            if p.text == q.text { return true }
            switch (p.tokenKind, q.tokenKind) {
            case (.stringSegment, .stringSegment), (.integerLiteral, .integerLiteral), (.floatLiteral, .floatLiteral), (.keyword(.true), .keyword(.false)),
                (.keyword(.false), .keyword(.true)):
                return true
            default: return false
            }
        }
    }

    func body(_ s: some SyntaxProtocol) -> String? {
        let l = Look(viewMode: .sourceAccurate)
        l.walk(s)
        return l.no
    }

    /// A block `{ ... }` whose lines keep their place in the real file, for the compiler's messages and the debugger. The brace stays on the declaration's line.
    func placed(_ s: some SyntaxProtocol, _ code: String) -> String { "{\n" + place(s) + code.dropFirst() }

    /// What follows stands on the line of `s` in the real file. The line of a declaration has it too: some mistakes in a body the compiler finds "in the declaration".
    func place(_ s: some SyntaxProtocol) -> String { "#sourceLocation(file: \"\(file)\", line: \(line(s)))\n" }

    func add(_ id: String, _ context: [String], _ kind: String, differs: Bool, _ no: String?, _ code: () -> String) throws {
        if differs { changed.append(id) }
        guard differs || touched.contains(id) else { return }
        if let no { throw Relaunch(reason: "\(id) changed, and \(no)") }
        members.append(Member(id: id, context: context, code: code(), kind: kind))
    }

    func function(_ a: FunctionDeclSyntax, _ b: FunctionDeclSyntax, _ context: [String], _ outer: String?) throws {
        let id = (context + [name(b)]).joined(separator: ".")
        guard shell(a, without: [a.body.map(Syntax.init)]) == shell(b, without: [b.body.map(Syntax.init)]) else {
            throw Relaunch(reason: "the signature of \(id) changed")
        }
        guard let x = a.body, let y = b.body else {
            if (a.body == nil) != (b.body == nil) { throw Relaunch(reason: "\(id) gained or lost its body") }
            return
        }
        let at = attributes(b.attributes), mo = modifiers(b.modifiers)
        try add(
            id, context, isView(b.signature.returnClause?.type) ? "view" : "function", differs: !same(x, y),
            outer ?? at.no ?? mo.no ?? result(b.signature.returnClause?.type, x, y) ?? body(y)
        ) {
            let labels = b.signature.parameterClause.parameters.map { $0.firstName.text + ":" }.joined()
            let head = [at.keep, "@_dynamicReplacement(for: \(b.name.text)(\(labels)))", "fileprivate", mo.keep].filter { !$0.isEmpty }.joined(separator: " ")
            let where_ = b.genericWhereClause.map { " " + $0.trimmedDescription } ?? ""
            return place(b.signature) + head + " func __live_\(b.name.text)" + (b.genericParameterClause?.trimmedDescription ?? "") + b.signature.trimmedDescription
                + where_ + " "
                + placed(
                    y,
                    same(x, y)
                        ? y.trimmedDescription : marked(Syntax(x), Syntax(y), id, isValue: b.signature.returnClause != nil, view: isView(b.signature.returnClause?.type)))
        }
    }

    func isView(_ t: TypeSyntax?) -> Bool { t.map { text($0).contains("View") && text($0).first == "some" } ?? false }

    func property(_ a: VariableDeclSyntax, _ b: VariableDeclSyntax, _ context: [String], _ outer: String?) throws {
        if same(a, b) && b.bindings.count != 1 { return }
        guard a.bindings.count == 1, b.bindings.count == 1, let p = a.bindings.first, let q = b.bindings.first, let n = q.pattern.as(IdentifierPatternSyntax.self) else {
            if same(a, b) { return }
            throw Relaunch(reason: "\(title(Syntax(b))) changed")
        }
        let id = (context + [n.identifier.text]).joined(separator: ".")
        guard let x = p.accessorBlock, let y = q.accessorBlock else {
            if same(a, b) { return }
            throw Relaunch(reason: "the stored property \(id) changed")
        }
        guard shell(a, without: [Syntax(x)]) == shell(b, without: [Syntax(y)]) else { throw Relaunch(reason: "the declaration of \(id) changed") }
        var no: String?
        func shape(_ block: AccessorBlockSyntax) -> [String] {
            guard case .accessors(let list) = block.accessors else { return ["get"] }
            return list.map { shell($0, without: [$0.body.map(Syntax.init)]).joined(separator: " ") }
        }
        let kinds = shape(y)
        if shape(x) != kinds { throw Relaunch(reason: "the accessors of \(id) changed") }
        if q.initializer != nil || !kinds.allSatisfy({ $0 == "get" || $0 == "set" || $0.hasPrefix("set (") }) {
            no = "it is a stored property, or has other accessors than get and set"
        }
        let at = attributes(b.attributes), mo = modifiers(b.modifiers)
        guard let type = q.typeAnnotation?.type else {
            if same(x, y) { return }
            throw Relaunch(reason: "\(id) changed and names no type")
        }
        try add(id, context, isView(type) ? "view" : "property", differs: !same(x, y), outer ?? no ?? at.no ?? mo.no ?? result(type, x, y) ?? body(y)) {
            let head = [at.keep, "@_dynamicReplacement(for: \(n.identifier.text))", "fileprivate", mo.keep].filter { !$0.isEmpty }.joined(separator: " ")
            return place(q) + head + " var __live_\(n.identifier.text): \(type.trimmedDescription) "
                + placed(y, same(x, y) ? y.trimmedDescription : marked(Syntax(x), Syntax(y), id, isValue: true, view: isView(type)))
        }
    }
}

/// Code that ends the lines of the person's file where it began them: the compiler takes no end without a beginning.
func closed(_ code: String) -> String {
    guard let last = code.range(of: "#sourceLocation(", options: .backwards), !code[last.upperBound...].hasPrefix(")") else { return code }
    return code + "\n#sourceLocation()"
}
