// Shared helpers for the Frostline macro stand-ins.
import SwiftDiagnostics
import SwiftSyntax
import SwiftSyntaxMacros

/// An error whose text becomes the compiler diagnostic for the macro use.
public struct FLMacroError: Error, CustomStringConvertible {
    public let description: String
    public init(_ description: String) { self.description = description }

    /// The diagnostic for a declaration the SDK names that this stand-in does not implement. Never expand
    /// to something silently wrong: the build stops here and names the macro.
    public static func notImplemented(_ macro: String, module: String, detail: String = "") -> FLMacroError {
        FLMacroError("Frostline stand-in \(module): \(macro) is not implemented yet"
            + (detail.isEmpty ? "" : " (\(detail))")
            + "; see buildkit/macros/README.md")
    }
}

public struct FLDiagnostic: DiagnosticMessage {
    public let message: String
    public let diagnosticID: MessageID
    public let severity: DiagnosticSeverity
    public init(_ message: String, id: String, severity: DiagnosticSeverity = .error) {
        self.message = message
        self.diagnosticID = MessageID(domain: "Frostline", id: id)
        self.severity = severity
    }
}

extension MacroExpansionContext {
    /// A message of the compiler at `node`
    public func say(_ node: some SyntaxProtocol, _ message: String, _ severity: DiagnosticSeverity = .error) {
        diagnose(Diagnostic(node: node, message: FLDiagnostic(message, id: "said", severity: severity)))
    }

    /// What `work` makes. An `FLMacroError` in it is told at `node`, and not at the macro.
    public func telling<Made>(at node: some SyntaxProtocol, _ work: () throws -> Made) throws -> Made {
        do { return try work() } catch let wrong as FLMacroError {
            throw DiagnosticsError(diagnostics: [Diagnostic(node: node, message: FLDiagnostic(wrong.description, id: "said"))])
        }
    }
}

extension AttributeListSyntax {
    /// The attribute named `name` (last component, so `SwiftData.Attribute` matches `Attribute`).
    public func attribute(named name: String) -> AttributeSyntax? {
        for element in self {
            if case .attribute(let attr) = element, attr.simpleName == name { return attr }
        }
        return nil
    }
    public func has(_ name: String) -> Bool { attribute(named: name) != nil }
}

extension AttributeSyntax {
    public var simpleName: String {
        if let id = attributeName.as(IdentifierTypeSyntax.self) { return id.name.text }
        if let m = attributeName.as(MemberTypeSyntax.self) { return m.name.text }
        return attributeName.trimmedDescription
    }
    public var argumentList: LabeledExprListSyntax? { arguments?.as(LabeledExprListSyntax.self) }
}

extension DeclModifierListSyntax {
    public func has(_ keyword: Keyword) -> Bool {
        contains { $0.name.tokenKind == .keyword(keyword) }
    }
    /// The declared access level, ignoring `private(set)`-style setter modifiers.
    public var accessLevel: Keyword? {
        for m in self where m.detail == nil {
            switch m.name.tokenKind {
            case .keyword(.open), .keyword(.public), .keyword(.package), .keyword(.internal),
                 .keyword(.fileprivate), .keyword(.private):
                if case .keyword(let k) = m.name.tokenKind { return k }
            default: break
            }
        }
        return nil
    }
}

extension VariableDeclSyntax {
    public var isStatic: Bool { modifiers.has(.static) || modifiers.has(.class) }
    public var isLet: Bool { bindingSpecifier.tokenKind == .keyword(.let) }
}

extension TokenSyntax {
    /// The name with `prefix` in front, in backticks where the name has them (`default` gives `_default`).
    public func prefixed(_ prefix: String) -> String {
        text.hasPrefix("`") ? "`\(prefix)\(text.dropFirst())" : prefix + text
    }
}

extension TypeSyntax {
    /// `T?` for `T!`, which only a variable may be; any other type as it is.
    public var storable: TypeSyntax {
        guard let unwrapped = self.as(ImplicitlyUnwrappedOptionalTypeSyntax.self) else { return self }
        return TypeSyntax(OptionalTypeSyntax(wrappedType: unwrapped.wrappedType.trimmed))
    }
}

extension PatternBindingSyntax {
    public var identifier: TokenSyntax? { pattern.as(IdentifierPatternSyntax.self)?.identifier }
    /// True when the binding has a getter (computed property), not only willSet/didSet observers.
    public var isComputed: Bool {
        guard let block = accessorBlock else { return false }
        switch block.accessors {
        case .getter: return true
        case .accessors(let list):
            return list.contains { a in
                switch a.accessorSpecifier.tokenKind {
                case .keyword(.willSet), .keyword(.didSet): return false
                default: return true
                }
            }
        }
    }
    public var hasObservers: Bool {
        guard case .accessors(let list)? = accessorBlock?.accessors else { return false }
        return list.contains { [.keyword(.willSet), .keyword(.didSet)].contains($0.accessorSpecifier.tokenKind) }
    }
}
