// What may come and go in a running app, and what a body may hold.
import Foundation
import SwiftSyntax

struct Relaunch: Error { let reason: String }
struct Again: Error {}  // a stand-in was found to be needed: the comparison starts over and knows it

func text(_ s: some SyntaxProtocol) -> [String] { s.tokens(viewMode: .sourceAccurate).map(\.text) }
func same(_ a: some SyntaxProtocol, _ b: some SyntaxProtocol) -> Bool { text(a) == text(b) }

/// The tokens of `node` without those of `parts`.
func shell(_ node: some SyntaxProtocol, without parts: [Syntax?]) -> [String] {
    let skip = parts.compactMap { $0 }.map { $0.position..<$0.endPosition }
    return node.tokens(viewMode: .sourceAccurate).filter { t in !skip.contains { $0.contains(t.position) && t.position < $0.upperBound } }.map(\.text)
}

final class Look: SyntaxVisitor {
    var no: String?
    override func visit(_ n: StructDeclSyntax) -> SyntaxVisitorContinueKind {
        no = "its body declares the type \(n.name.text)"
        return .skipChildren
    }
    override func visit(_ n: ClassDeclSyntax) -> SyntaxVisitorContinueKind {
        no = "its body declares the type \(n.name.text)"
        return .skipChildren
    }
    override func visit(_ n: EnumDeclSyntax) -> SyntaxVisitorContinueKind {
        no = "its body declares the type \(n.name.text)"
        return .skipChildren
    }
    override func visit(_ n: ActorDeclSyntax) -> SyntaxVisitorContinueKind {
        no = "its body declares the type \(n.name.text)"
        return .skipChildren
    }
    override func visit(_ n: SuperExprSyntax) -> SyntaxVisitorContinueKind {
        no = "its body calls super"
        return .skipChildren
    }
    override func visit(_ n: MacroExpansionExprSyntax) -> SyntaxVisitorContinueKind {
        if !["selector", "keyPath", "file", "fileID", "filePath", "line", "column", "function", "available"].contains(n.macroName.text) {
            no = "its body uses the macro #\(n.macroName.text)"
        }
        return .visitChildren
    }
}

/// A declaration that came or went. Nothing unchanged may notice it. Two ways it could: a line that names it (another overload,
/// or a framework's type of the same name, would be meant), and a protocol or the compiler that asks for it by name.
final class Exact: SyntaxVisitor {  // in a new declaration: names fixed in Objective-C would clash when it is loaded again
    var no: String?
    override func visit(_ n: AttributeSyntax) -> SyntaxVisitorContinueKind {
        if n.attributeName.trimmedDescription == "objc" && n.arguments != nil { no = "it has a fixed Objective-C name" }
        if ["main", "UIApplicationMain", "NSApplicationMain"].contains(n.attributeName.trimmedDescription) { no = "it is where the app starts" }
        return .visitChildren
    }
    override func visit(_ n: MacroExpansionDeclSyntax) -> SyntaxVisitorContinueKind {
        no = "it uses the macro #\(n.macroName.text)"
        return .skipChildren
    }
}

final class Asked: SyntaxVisitor {  // the names of everything the protocols of a file ask for
    var names: Set<String> = []
    override func visit(_ n: ProtocolDeclSyntax) -> SyntaxVisitorContinueKind {
        for m in n.memberBlock.members { add(Syntax(m.decl)) }
        return .skipChildren
    }
    func add(_ d: Syntax) {
        if let f = d.as(FunctionDeclSyntax.self) { names.insert(f.name.text) }
        if let v = d.as(VariableDeclSyntax.self) { for b in v.bindings { names.insert(b.pattern.trimmedDescription) } }
        if let t = d.as(AssociatedTypeDeclSyntax.self) { names.insert(t.name.text) }
        if let c = d.as(IfConfigDeclSyntax.self) { for x in c.clauses { if case .decls(let l)? = x.elements { for m in l { add(Syntax(m.decl)) } } } }
    }
}

struct Added {
    static var asked: Set<String> = [], askedObjC: [String] = []
    static let compiler: Set<String> = ["wrappedValue", "projectedValue", "callAsFunction", "dynamicallyCall", "appendInterpolation", "main", "CodingKeys", "_"]
    let name: String, privately: Bool, type: Bool, context: Context
    enum Context { case file, value, other }
    /// Why it cannot come or go in a running app; nil when it can, if no other line names it.
    var no: String? {
        guard let first = name.first, first.isLetter || first == "_" else { return "it is an operator" }
        if Self.compiler.contains(name) || name.hasPrefix("build") && context != .file { return "the compiler itself looks for that name" }
        if context == .file { return nil }
        if Self.asked.isEmpty { return "the names protocols ask for are not known" }
        if context == .value && privately && !type { return nil }  // a private member never fulfils a protocol
        if Self.asked.contains(name) { return "a protocol may ask for it by that name" }
        if context == .value { return nil }
        if privately && !type { return nil }
        // Objective-C names are shortened at a word (numberOfSectionsInTableView: is numberOfSections(in:))
        if Self.askedObjC.contains(where: { $0.hasPrefix(name) && ($0.count == name.count || !$0.dropFirst(name.count).first!.isLowercase) }) {
            return "an Objective-C protocol may ask for it by that name"
        }
        return nil
    }
}
