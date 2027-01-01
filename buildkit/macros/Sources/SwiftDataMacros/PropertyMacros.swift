// Property-level SwiftData macros.
//
//   @_PersistedProperty / @_TransformablePersistedProperty (added by @Model to each stored property):
//     accessor: init (storage restrictions) / get / set routed through the model's backing data and its
//               observation registrar;  peer: `_<name>` placeholder storage of type _SwiftDataNoType.
//   @Attribute, @Relationship, @Transient: markers read by @Model; they expand to nothing themselves.
//   #Unique, #Index: read by @Model (schema metadata); expand to nothing themselves.
import FLMacroSupport
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

enum PersistedAccessors {
    /// The first binding (Xcode's plugin also expands only the first; the compiler rejects the rest).
    static func binding(_ declaration: some DeclSyntaxProtocol, macro: String) throws -> (VariableDeclSyntax, PatternBindingSyntax, String) {
        guard let v = declaration.as(VariableDeclSyntax.self), let b = v.bindings.first, let name = b.identifier else {
            throw FLMacroError("@\(macro) can only be applied to a stored property")
        }
        return (v, b, name.identifierText)
    }

    static func accessors(_ v: VariableDeclSyntax, name n: String, transformable: Bool) -> [AccessorDeclSyntax] {
        let getter = transformable ? "getTransformableValue" : "getValue"
        let setter = transformable ? "setTransformableValue" : "setValue"
        var list: [AccessorDeclSyntax] = [
            """
            @storageRestrictions(accesses: _$backingData, initializes: _\(raw: n))
            init(initialValue) {
                _$backingData.\(raw: setter)(forKey: \\.\(raw: n), to: initialValue)
                _\(raw: n) = _SwiftDataNoType()
            }
            """,
            """
            get {
                _$observationRegistrar.access(self, keyPath: \\.\(raw: n))
                return self.\(raw: getter)(forKey: \\.\(raw: n))
            }
            """,
        ]
        if !v.isLet {
            list.append("""
            set {
                _$observationRegistrar.withMutation(of: self, keyPath: \\.\(raw: n)) {
                    self.\(raw: setter)(forKey: \\.\(raw: n), to: newValue)
                }
            }
            """)
        }
        return list
    }

    static func peer(_ b: PatternBindingSyntax, name: String) -> [DeclSyntax] {
        // The placeholder mirrors the property's optionality, and has a value only when the property does.
        var type = "_SwiftDataNoType"
        if let t = b.typeAnnotation?.type {
            if t.is(OptionalTypeSyntax.self) { type += "?" }
            else if t.is(ImplicitlyUnwrappedOptionalTypeSyntax.self) { type += "!" }
        }
        return b.initializer == nil
            ? ["@Transient\nprivate var _\(raw: name): \(raw: type)"]
            : ["@Transient\nprivate var _\(raw: name): \(raw: type) = _SwiftDataNoType()"]
    }
}

public struct PersistedPropertyMacro: AccessorMacro, PeerMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        let (v, b, name) = try PersistedAccessors.binding(declaration, macro: "_PersistedProperty")
        if b.isComputed { return [] }
        return PersistedAccessors.accessors(v, name: name, transformable: false)
    }
    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let (_, b, name) = try PersistedAccessors.binding(declaration, macro: "_PersistedProperty")
        if b.isComputed { return [] }
        return PersistedAccessors.peer(b, name: name)
    }
}

public struct TransformablePersistedPropertyMacro: AccessorMacro, PeerMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        let (v, b, name) = try PersistedAccessors.binding(declaration, macro: "_TransformablePersistedProperty")
        if b.isComputed { return [] }
        return PersistedAccessors.accessors(v, name: name, transformable: true)
    }
    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let (_, b, name) = try PersistedAccessors.binding(declaration, macro: "_TransformablePersistedProperty")
        if b.isComputed { return [] }
        return PersistedAccessors.peer(b, name: name)
    }
}

/// @Attribute(...): schema options for one property; @Model turns the arguments into Schema.Attribute.
public struct AttributePropertyMacro: PeerMacro {
    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        checkUse(of: node, on: declaration, in: context)
        return []
    }
}

/// @Relationship(...): @Model turns the arguments into Schema.Relationship.
public struct RelationshipPropertyMacro: PeerMacro {
    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        checkUse(of: node, on: declaration, in: context)
        return []
    }
}

/// @Transient: @Model leaves the property as plain stored state.
public struct TransientPropertyMacro: PeerMacro {
    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] { [] }
}

/// #Unique<T>(...): @Model reads it into the schema metadata.
public struct UniqueConstraintsMacro: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        checkPlace(of: node, in: context)
        return []
    }
}

/// #Index<T>(...): @Model reads it into the schema metadata.
public struct IndexMacro: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        checkPlace(of: node, in: context)
        return []
    }
}
