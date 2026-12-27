// @Model: makes a class a SwiftData PersistentModel.
//
// Written from the macro's public declaration in the SDK (roles, conformances, introduced names) and
// matched against the expansions Xcode 26.6's plugin produces for inputs of our own.
//
//   member:          _$backingData, persistentBackingData (root classes), schemaMetadata,
//                    init(backingData:), _$observationRegistrar, access/withMutation, _SwiftDataNoType
//   memberAttribute: @_PersistedProperty (or @_TransformablePersistedProperty) on each stored property
//   extension:       nonisolated PersistentModel / Observable, and an unavailable Sendable conformance
//
// Subclasses of a @Model class (iOS 26 model inheritance) are recognised the way the compiler tells
// us: the member role is asked to add PersistentModel only when the class does not inherit it.
import FLMacroSupport
import SwiftDiagnostics
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

/// A stored property @Model persists.
struct PersistedProperty {
    var name: String                     // without backticks
    var initializer: ExprSyntax?
    var attribute: AttributeSyntax?      // @Attribute(...)
    var relationship: AttributeSyntax?   // @Relationship(...)

    /// The `metadata:` argument of the property's Schema.PropertyMetadata.
    var schemaMetadataExpr: String {
        if let attribute {
            return "SwiftData.Schema.Attribute(\(attribute.argumentList?.trimmedDescription ?? ""))"
        }
        if let relationship {
            return "SwiftData.Schema.Relationship(\(relationship.argumentList?.trimmedDescription ?? ""))"
        }
        return "nil"
    }
}

enum ModelAnalysis {
    /// True for a stored instance property @Model manages (everything but static, computed and @Transient).
    static func isPersisted(_ v: VariableDeclSyntax) -> Bool {
        if v.isStatic || v.attributes.has("Transient") { return false }
        guard let b = v.bindings.first, b.identifier != nil else { return false }
        if b.isComputed { return false }
        if let n = b.identifier?.text, n.hasPrefix("_$") { return false }
        return true
    }

    static func isTransformable(_ v: VariableDeclSyntax) -> Bool {
        guard let args = v.attributes.attribute(named: "Attribute")?.argumentList else { return false }
        return args.contains { arg in
            arg.label == nil && arg.expression.as(FunctionCallExprSyntax.self).map {
                $0.calledExpression.as(MemberAccessExprSyntax.self)?.declName.baseName.text == "transformable"
            } == true
        }
    }

    /// Stored properties of a @Model class, in declaration order.
    static func persistedProperties(of members: MemberBlockItemListSyntax) -> [PersistedProperty] {
        var result: [PersistedProperty] = []
        for item in members {
            guard let v = item.decl.as(VariableDeclSyntax.self), isPersisted(v) else { continue }
            // Only the first binding of `var a = 1, b = 2`, as Xcode does (the compiler rejects the rest).
            for binding in v.bindings.prefix(1) {
                guard let name = binding.identifier else { continue }
                result.append(PersistedProperty(
                    name: name.identifierText,
                    initializer: binding.initializer?.value.trimmed,
                    attribute: v.attributes.attribute(named: "Attribute"),
                    relationship: v.attributes.attribute(named: "Relationship")))
            }
        }
        return result
    }

    /// `#Index<T>(...)` then `#Unique<T>(...)` written in the class body (the order Xcode emits them).
    static func schemaMacros(of members: MemberBlockItemListSyntax) -> [MacroExpansionDeclSyntax] {
        let all = members.compactMap { $0.decl.as(MacroExpansionDeclSyntax.self) }
        return all.filter { $0.macroName.text == "Index" } + all.filter { $0.macroName.text == "Unique" }
    }

    /// `@Transient var x: T` with neither a default value nor an optional type.
    static func transientWithoutDefault(_ members: MemberBlockItemListSyntax) -> [(VariableDeclSyntax, String)] {
        members.compactMap { item in
            guard let v = item.decl.as(VariableDeclSyntax.self), !v.isStatic, v.attributes.has("Transient"),
                  let b = v.bindings.first, let name = b.identifier, !b.isComputed, b.initializer == nil else { return nil }
            if let t = b.typeAnnotation?.type,
               t.is(OptionalTypeSyntax.self) || t.is(ImplicitlyUnwrappedOptionalTypeSyntax.self) { return nil }
            return (v, name.identifierText)
        }
    }
}

public struct PersistentModelMacro: MemberMacro, MemberAttributeMacro, ExtensionMacro {

    /// Name, kind word, modifiers and members of the declaration @Model is attached to.
    static func parts(_ decl: some DeclGroupSyntax) -> (name: String, kind: String, modifiers: DeclModifierListSyntax)? {
        if let c = decl.as(ClassDeclSyntax.self) { return (c.name.text, "class", c.modifiers) }
        if let s = decl.as(StructDeclSyntax.self) { return (s.name.text, "struct", s.modifiers) }
        if let e = decl.as(EnumDeclSyntax.self) { return (e.name.text, "enum", e.modifiers) }
        if let a = decl.as(ActorDeclSyntax.self) { return (a.name.text, "actor", a.modifiers) }
        return nil
    }

    // MARK: member

    public static func expansion(of node: AttributeSyntax, providingMembersOf declaration: some DeclGroupSyntax,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        guard let (typeName, kind, modifiers) = parts(declaration) else {
            throw FLMacroError("'@Model' can only be applied to a class")
        }
        let members = declaration.memberBlock.members
        if kind != "class" {
            context.diagnose(Diagnostic(node: node, message: FLDiagnostic(
                "'@Model' cannot be applied to \(kind) type '\(typeName)'", id: "model-not-class")))
        }
        if !members.contains(where: { $0.decl.is(InitializerDeclSyntax.self) }) {
            context.diagnose(Diagnostic(node: node, message: FLDiagnostic(
                "@Model requires an initializer be provided for '\(typeName)'", id: "model-no-init")))
        }
        for (v, name) in ModelAnalysis.transientWithoutDefault(members) {
            context.diagnose(Diagnostic(node: v, message: FLDiagnostic(
                "@Transient requires non-optional property '\(name)' to have a default value", id: "transient-default")))
        }

        let isFinal = modifiers.has(.final)
        // `public` and `package` carry over; `open` (and everything else) gets no modifier, so
        // Xcode's own expansion does not compile for an open class. We match it.
        let accessWord: String
        switch modifiers.accessLevel {
        case .public?: accessWord = "public "
        case .package?: accessWord = "package "
        default: accessWord = ""
        }
        // The compiler asks us to add PersistentModel only when the class does not already inherit it.
        let isSubclass = !protocols.isEmpty || kind != "class"
            ? false
            : declaration.inheritanceClause != nil
        let pub = accessWord

        let props = ModelAnalysis.persistedProperties(of: members)
        let stored = props.map { p in
            "SwiftData.Schema.PropertyMetadata(name: \"\(p.name)\", keypath: \\\(typeName).\(p.name), defaultValue: \(p.initializer?.trimmedDescription ?? "nil"), metadata: \(p.schemaMetadataExpr))"
        }
        let storedList = "[\n    " + stored.joined(separator: ",\n    ") + "\n  ]"
        let schemaMacros = ModelAnalysis.schemaMacros(of: members)
        let metadataBody: String
        if schemaMacros.isEmpty {
            metadataBody = "  return \(storedList)"
        } else {
            var lines = ["  let storedProperties = \(storedList)",
                         "  var otherProperties = [SwiftData.Schema.PropertyMetadata]()"]
            for m in schemaMacros {
                let k = m.macroName.text
                let generic = m.genericArgumentClause?.trimmedDescription ?? "<\(typeName)>"
                lines.append("""
                  if #available(macOS 15, iOS 18, tvOS 18, watchOS 11, visionOS 2, *) {
                    otherProperties.append(
                      SwiftData.Schema.PropertyMetadata(name: "SwiftData.Schema.\(k)", keypath: \\SwiftData.Schema.encodingVersion, defaultValue: nil, metadata: SwiftData.Schema.\(k)\(generic)(\(m.arguments.trimmedDescription))))
                  }
                """)
            }
            lines.append("  return storedProperties + otherProperties")
            metadataBody = lines.joined(separator: "\n")
        }
        let storageInits = props.map { "  _\($0.name) = _SwiftDataNoType()" }.joined(separator: "\n")

        var decls: [DeclSyntax] = [
            """
            @Transient
            private var _$backingData: any SwiftData.BackingData<\(raw: typeName)> = \(raw: typeName).createBackingData()
            """,
        ]
        if !isSubclass {
            decls.append("""
            public var persistentBackingData: any SwiftData.BackingData<\(raw: typeName)> {
                get {
                    return _$backingData
                }
                set {
                    _$backingData = newValue
                }
            }
            """)
        }
        decls.append("""
        \(raw: isSubclass ? "override " : "")\(raw: pub)class var schemaMetadata: [SwiftData.Schema.PropertyMetadata] {
        \(raw: metadataBody)
        }
        """)
        if isSubclass {
            decls.append("""
            required \(raw: pub)init(backingData: any SwiftData.BackingData<Root>) {
            \(raw: storageInits)
              _$backingData = backingData._generateCurrentClassBackingData()
              super.init(backingData: backingData._superClassBackingData(of: \(raw: typeName).self))
            }
            """)
        } else {
            decls.append("""
            \(raw: isFinal ? "" : "required ")\(raw: pub)init(backingData: any SwiftData.BackingData<\(raw: typeName)>) {
            \(raw: storageInits)
              self.persistentBackingData = backingData
            }
            """)
        }
        decls += [
            "@Transient private let _$observationRegistrar = Observation.ObservationRegistrar()",
            """
            internal nonisolated func access<_M>(
                keyPath: KeyPath<\(raw: typeName), _M>
            ) {
              _$observationRegistrar.access(self, keyPath: keyPath)
            }
            """,
            """
            internal nonisolated func withMutation<_M, _MR>(
              keyPath: KeyPath<\(raw: typeName), _M>,
              _ mutation: () throws -> _MR
            ) rethrows -> _MR {
              try _$observationRegistrar.withMutation(of: self, keyPath: keyPath, mutation)
            }
            """,
            """
            struct _SwiftDataNoType {
            }
            """,
        ]
        return decls
    }

    // MARK: memberAttribute

    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingAttributesFor member: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AttributeSyntax] {
        guard let v = member.as(VariableDeclSyntax.self), ModelAnalysis.isPersisted(v) else { return [] }
        if v.attributes.has("_PersistedProperty") || v.attributes.has("_TransformablePersistedProperty") { return [] }
        return [ModelAnalysis.isTransformable(v) ? "@_TransformablePersistedProperty" : "@_PersistedProperty"]
    }

    // MARK: extension

    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingExtensionsOf type: some TypeSyntaxProtocol,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [ExtensionDeclSyntax] {
        let t = type.trimmedDescription
        // The class's @available attributes carry over to the conformance extensions (not to Sendable).
        let availability = declaration.attributes.compactMap { el -> String? in
            guard case .attribute(let a) = el, a.simpleName == "available" else { return nil }
            return a.trimmedDescription + "\n"
        }.joined()
        var result: [DeclSyntax] = []
        // Xcode emits them in this order whatever order the compiler lists them in.
        let rank = ["PersistentModel": 0, "Observable": 1, "Sendable": 2]
        let ordered = protocols.sorted {
            (rank[$0.trimmedDescription.split(separator: ".").last.map(String.init) ?? ""] ?? 9)
                < (rank[$1.trimmedDescription.split(separator: ".").last.map(String.init) ?? ""] ?? 9)
        }
        for proto in ordered {
            let last = proto.trimmedDescription.split(separator: ".").last.map(String.init) ?? ""
            switch last {
            case "PersistentModel":
                result.append("\(raw: availability)extension \(raw: t): nonisolated SwiftData.PersistentModel {\n}")
            case "Observable":
                result.append("\(raw: availability)extension \(raw: t): nonisolated Observation.Observable {\n}")
            case "Sendable":
                let msg = "PersistentModels are not Sendable, consider utilizing a ModelActor or use \(t)'s persistentModelID instead"
                result.append("""
                @available(swift, deprecated: 5.9, message: "\(raw: msg)")
                @available(*, unavailable, message: "\(raw: msg)")
                extension \(raw: t): Sendable {
                }
                """)
            default:
                result.append("extension \(raw: t): \(proto.trimmed) {\n}")
            }
        }
        return result.compactMap { $0.as(ExtensionDeclSyntax.self) }
    }
}

extension TokenSyntax {
    /// The identifier without backticks, as a schema property name.
    var identifierText: String {
        let t = text
        return t.hasPrefix("`") && t.hasSuffix("`") && t.count > 1 ? String(t.dropFirst().dropLast()) : t
    }
}
