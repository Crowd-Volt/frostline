// @ModelActor and @Query.
import FLMacroSupport
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

/// @ModelActor: an actor whose executor is a DefaultSerialModelExecutor over a fresh ModelContext.
public struct PersistentModelActorMacro: MemberMacro, ExtensionMacro {
    public static func expansion(of node: AttributeSyntax, providingMembersOf declaration: some DeclGroupSyntax,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        guard let actor = declaration.as(ActorDeclSyntax.self) else {
            throw FLMacroError("@ModelActor can only be applied to an actor")
        }
        let access: String
        switch actor.modifiers.accessLevel {
        case .public?, .open?: access = "public "
        case .package?: access = "package "
        default: access = ""
        }
        return [
            "\(raw: access)nonisolated let modelExecutor: any SwiftData.ModelExecutor",
            "\(raw: access)nonisolated let modelContainer: SwiftData.ModelContainer",
            """
            \(raw: access)init(modelContainer: SwiftData.ModelContainer) {
                let modelContext = ModelContext(modelContainer)
                self.modelExecutor = DefaultSerialModelExecutor(modelContext: modelContext)
                self.modelContainer = modelContainer
            }
            """,
        ]
    }

    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingExtensionsOf type: some TypeSyntaxProtocol,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [ExtensionDeclSyntax] {
        let ext: DeclSyntax = "extension \(type.trimmed): SwiftData.ModelActor {\n}"
        return protocols.isEmpty ? [] : [ext.cast(ExtensionDeclSyntax.self)]
    }
}

/// @Query(...) var name: [Model]: a SwiftUI Query dynamic property in `_name`, read through `name`.
public struct QueryMacro: AccessorMacro, PeerMacro {
    static func parts(_ declaration: some DeclSyntaxProtocol) throws -> (TokenSyntax, TypeSyntax) {
        guard let v = declaration.as(VariableDeclSyntax.self), v.bindings.count == 1,
              let b = v.bindings.first, let name = b.identifier else {
            throw FLMacroError("@Query can only be applied to a single stored property")
        }
        guard let type = b.typeAnnotation?.type else {
            throw FLMacroError("@Query requires an explicit type annotation, such as [Model]")
        }
        return (name.trimmed, type.trimmed)
    }

    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        let (name, _) = try parts(declaration)
        return [
            """
            get {
                \(raw: name.prefixed("_")).wrappedValue
            }
            """,
        ]
    }

    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let (name, type) = try parts(declaration)
        let args = node.argumentList?.trimmedDescription ?? ""
        // The rows of a result in sections are of the type that is named first.
        var element = "\(type).Element"
        if let sections = type.as(IdentifierTypeSyntax.self), sections.name.text == "SectionedResults", let first = sections.genericArgumentClause?.arguments.first {
            element = first.argument.trimmedDescription
        }
        return ["private(set) var \(raw: name.prefixed("_")): SwiftData.Query<\(raw: element), \(type)> = .init(\(raw: args))"]
    }
}
