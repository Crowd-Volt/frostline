// The iOS 27 SDK: SwiftUICore declares `@State` as a macro (SwiftUIMacros.StateMacro) beside the
// State property wrapper, and the compiler resolves the attribute to the macro. Xcode's own expansion is not
// known to us; this one gives exactly the property wrapper's semantics, which every SwiftUI runtime
// understands (iOS 26.5 included, which has no macro-era storage):
//
//   @State <access> [static] var x[: T] [= e]   (static: no init accessor, static peers, plain set)
//     x   : init accessor (initializes _x), get { _x.wrappedValue }, nonmutating set { _x.wrappedValue = newValue }
//     _x  : private var _x: SwiftUICore.State<T> = .init(initialValue: e)   (no T: SwiftUICore.State._kind(e),
//           the SDK's own type-inference helper)
//     $x  : <access> var $x: SwiftUICore.Binding<T> { _x.projectedValue }  (no T: typed by an initializer that is
//           only type-checked, through @SwiftUICore._StateProjectedValue, the SDK's accessor macro for it)
//
// `@State(initialValue: e)` and `@State(wrappedValue: e)` take e as the initial value. The SDK's other State
// helper macros are only reached from Xcode's expansion, never from this one; they fail with a named diagnostic.
import FLMacroSupport
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

struct StateBinding {
    /// The names of the storage (`_x`) and of the binding (`$x`)
    var storage: String
    var projection: String
    var name: String
    var type: TypeSyntax?
    var initial: ExprSyntax?
    var access: String
    /// `static ` for `@State static var` (PreviewProviders use it): no init accessor, static peers, plain `set`.
    var statics: String
    var willSet: (String, String)?
    var didSet: (String, String)?

    /// The setter: observers (if any) around the write to the State storage.
    var setter: String {
        guard willSet != nil || didSet != nil else { return "\(storage).wrappedValue = newValue" }
        var out = ""
        if let (p, body) = willSet { out += "do {\n    let \(p) = newValue\n    \(body)\n}\n" }
        if let (p, _) = didSet { out += "let \(p) = \(storage).wrappedValue\n" }
        out += "\(storage).wrappedValue = newValue\n"
        if let (_, body) = didSet { out += "do {\n    \(body)\n}" }
        return out
    }

    init(_ node: AttributeSyntax, _ declaration: some DeclSyntaxProtocol) throws {
        guard let v = declaration.as(VariableDeclSyntax.self), !v.isLet, v.bindings.count == 1, let b = v.bindings.first,
              let id = b.identifier, !b.isComputed else {
            throw FLMacroError("'@State' can only be applied to a single stored 'var' declaration")
        }
        statics = v.isStatic ? "static " : ""
        name = id.text
        storage = id.prefixed("_")
        projection = id.prefixed("$")
        // willSet/didSet on a @State property (allowed with the property wrapper): their bodies run in our setter.
        if case .accessors(let list)? = b.accessorBlock?.accessors {
            for a in list {
                let body = a.body?.statements.trimmedDescription ?? ""
                let param = a.parameters?.name.text
                switch a.accessorSpecifier.tokenKind {
                case .keyword(.willSet): willSet = (param ?? "newValue", body)
                case .keyword(.didSet): didSet = (param ?? "oldValue", body)
                default: break
                }
            }
        }
        type = b.typeAnnotation?.type.trimmed.storable
        initial = b.initializer?.value.trimmed
        if let arg = node.argumentList?.first, ["initialValue", "wrappedValue"].contains(arg.label?.text ?? "") {
            guard initial == nil else { throw FLMacroError("'@State(\(arg.label!.text):)' and an initial value cannot both be given") }
            initial = arg.expression.trimmed
        }
        if initial == nil, let t = type, t.is(OptionalTypeSyntax.self) {
            initial = "nil"
        }
        access = v.modifiers.accessLevel.map { TokenSyntax.keyword($0).text + " " } ?? ""
        if access == "open " { access = "public " }
    }
}

public struct StateMacro: AccessorMacro, PeerMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        let s = try StateBinding(node, declaration)
        // No explicit generic arguments: `Set` in `var x: Set = Set<String>()` is completed by inference, and so is this.
        let wrapped = "SwiftUICore.State"
        if !s.statics.isEmpty {
            return ["get {\n    \(raw: s.storage).wrappedValue\n}", "set {\n\(raw: s.setter)\n}"]
        }
        // A setter in a class is never `nonmutating`.
        let isInClass = context.lexicalContext.first.map { $0.is(ClassDeclSyntax.self) || $0.is(ActorDeclSyntax.self) } ?? false
        return [
            """
            @storageRestrictions(initializes: \(raw: s.storage))
            init(initialValue) {
                \(raw: s.storage) = \(raw: wrapped)(initialValue: initialValue)
            }
            """,
            "get {\n    \(raw: s.storage).wrappedValue\n}",
            "\(raw: isInClass ? "" : "nonmutating ")set {\n\(raw: s.setter)\n}",
        ]
    }

    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let s = try StateBinding(node, declaration)
        let storage: DeclSyntax
        let projected: DeclSyntax
        switch (s.type, s.initial) {
        case let (t?, e?):
            // The annotation may leave generic arguments to inference (`var tags: Set = Set<String>()`
            // does): type the storage and the binding through the value converted to it, never by spelling `t` alone.
            // The conversion is a typed binding, not `as`: `as` allows no implicit conversion, so a CGFloat property
            // initialised from a Double (`= Sizes.start`, `static let start = 120.0`)
            // failed to compile, as it never does with Apple's macro.
            let typed = "{ let __flValue: \(t.trimmed) = (\(e.trimmed)); return __flValue }()"
            storage = "private \(raw: s.statics)var \(raw: s.storage) = SwiftUICore.State._kind(\(raw: typed))"
            projected = """
                @SwiftUICore._StateProjectedValue
                \(raw: s.access)\(raw: s.statics)var \(raw: s.projection) = SwiftUICore.State._kind(\(raw: typed)).projectedValue
                """
        case let (t?, nil) where !s.statics.isEmpty:
            throw FLMacroError("'@State static' property '\(s.name)' needs an initial value (\(t))")
        case let (t?, nil):
            storage = "private \(raw: s.statics)var \(raw: s.storage): SwiftUICore.State<\(t)>"
            projected = "\(raw: s.access)\(raw: s.statics)var \(raw: s.projection): SwiftUICore.Binding<\(t)> {\n    \(raw: s.storage).projectedValue\n}"
        case let (nil, e?):
            storage = "private \(raw: s.statics)var \(raw: s.storage) = SwiftUICore.State._kind(\(e))"
            projected = """
                @SwiftUICore._StateProjectedValue
                \(raw: s.access)\(raw: s.statics)var \(raw: s.projection) = SwiftUICore.State._kind(\(e)).projectedValue
                """
        case (nil, nil):
            throw FLMacroError("'@State' property '\(s.name)' needs a type annotation or an initial value")
        }
        return [storage, projected]
    }
}

/// `@_StateProjectedValue var $x = <expr>` (from StateMacro): the initializer only gives the type; reads go to
/// the State storage `_x`.
public struct StateProjectedValueMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        guard let v = declaration.as(VariableDeclSyntax.self), let id = v.bindings.first?.identifier,
              id.text.hasPrefix("$") || id.text.hasPrefix("`$") else {
            throw FLMacroError("'@_StateProjectedValue' applies to the '$' property StateMacro writes")
        }
        // `$x` or, in backticks, `$default`
        let storage = id.text.replacing("$", with: "_", maxReplacements: 1)
        return ["get {\n    \(raw: storage).projectedValue\n}"]
    }
}

/// SDK-declared helpers that only Xcode's own expansions use. Present so a use names itself.
private func unused(_ name: String) -> FLMacroError {
    FLMacroError.notImplemented(name, module: "SwiftUIMacros", detail: "only reached from Xcode's own expansions")
}
public struct StatePropertyWrapperStorageMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] { throw unused("_StatePropertyWrapperStorage") }
}
public struct StateInitialStoredValueMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] { throw unused("_StateInitialStoredValue") }
}
public struct StateTypeMacro: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] { throw unused("#_SwiftUIState") }
}
public struct ProjectedValueMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] { throw unused("_PropertyWrapperProjectedValue") }
}
public struct SendableEntryDefaultMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] { throw unused("_EntryDefaultValue (Sendable)") }
}
public struct UnsafeEntryDefaultMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] { throw unused("_EntryDefaultValue (unsafe)") }
}
public struct EntryTypeCheckMacro: ExpressionMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> ExprSyntax { throw unused("#_SwiftUIEntryTypeCheck") }
}
public struct EntryTypeCheckClassMacro: ExpressionMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> ExprSyntax { throw unused("#_SwiftUIEntryTypeCheck (class)") }
}

/// What the iOS 27 SDK names in SwiftUIMacros beside @Entry and @Animatable; the plugin in SwiftUIMacros.swift gives them out.
let lineMacros: [Macro.Type] = [
    StateMacro.self, StateProjectedValueMacro.self, StatePropertyWrapperStorageMacro.self, StateInitialStoredValueMacro.self,
    StateTypeMacro.self, ProjectedValueMacro.self, SendableEntryDefaultMacro.self, UnsafeEntryDefaultMacro.self,
    EntryTypeCheckMacro.self, EntryTypeCheckClassMacro.self,
]
