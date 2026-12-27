// Stand-ins for FoundationModelsMacros: @Generable and @Guide.
//
// Written from FoundationModels' public macro declarations and matched against Xcode 26.6's expansions
// of our inputs. Shapes covered: structs (stored properties, @Guide descriptions/guides, optionals,
// representNilExplicitlyInGeneratedContent, public), enums without payloads, and enums whose cases have
// no payload, unlabeled payloads (value, value1, ...) or labeled payloads, in any mix. A case mixing
// labeled and unlabeled payloads fails with a diagnostic naming it.
import FLMacroSupport
import SwiftCompilerPlugin
import SwiftDiagnostics
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

struct GenerableProperty {
    var name: String
    var type: String
    var description: String?   // @Guide(description:) expression text
    var guides: [String]       // @Guide unlabeled arguments
}

enum Generable {
    static func macroArgs(_ node: AttributeSyntax) -> (description: String?, explicitNil: String?) {
        var d: String?, n: String?
        for a in node.argumentList ?? [] {
            if a.label?.text == "description" { d = a.expression.trimmedDescription }
            if a.label?.text == "representNilExplicitlyInGeneratedContent" { n = a.expression.trimmedDescription }
        }
        return (d, n)
    }

    static func properties(_ decl: some DeclGroupSyntax) throws -> [GenerableProperty] {
        var out: [GenerableProperty] = []
        for item in decl.memberBlock.members {
            guard let v = item.decl.as(VariableDeclSyntax.self), !v.isStatic else { continue }
            for b in v.bindings where !b.isComputed {
                guard let name = b.identifier?.text else { continue }
                guard let type = b.typeAnnotation?.type.trimmedDescription ?? v.bindings.last?.typeAnnotation?.type.trimmedDescription else {
                    throw FLMacroError("Frostline stand-in FoundationModelsMacros: @Generable property '\(name)' needs an explicit type")
                }
                var p = GenerableProperty(name: name, type: type, description: nil, guides: [])
                if let g = v.attributes.attribute(named: "Guide") {
                    for a in g.argumentList ?? [] {
                        if a.label?.text == "description" { p.description = a.expression.trimmedDescription }
                        else { p.guides.append(a.expression.trimmedDescription) }
                    }
                }
                out.append(p)
            }
        }
        return out
    }

    static func schemaProperty(_ p: GenerableProperty) -> String {
        var s = "FoundationModels.GenerationSchema.Property(name: \"\(p.name)\""
        if let d = p.description { s += ", description: \(d)" }
        s += ", type: \(p.type).self"
        if !p.guides.isEmpty { s += ", guides: [\(p.guides.joined(separator: ", "))]" }
        return s + ")"
    }

    /// `generationSchema`, `generatedContent` for a struct-like set of properties.
    static func structMembers(_ props: [GenerableProperty], description: String?, explicitNil: String?,
                              pub: String, indent: String = "") -> [String] {
        var head = ["        type: Self.self"]
        if let description { head.append("        description: \(description)") }
        if let explicitNil { head.append("        representNilExplicitlyInGeneratedContent: \(explicitNil)") }
        let propList = props.map { "            " + schemaProperty($0) }.joined(separator: ",\n")
        let schema = """
        nonisolated \(pub)static var generationSchema: FoundationModels.GenerationSchema {
            FoundationModels.GenerationSchema(
        \(head.joined(separator: ",\n")),
                properties: [
        \(propList)
                ]
            )
        }
        """
        let adds = props.map { "    addProperty(name: \"\($0.name)\", value: self.\($0.name))" }.joined(separator: "\n")
        let content = """
        nonisolated \(pub)var generatedContent: GeneratedContent {
            let explicitNil = \(explicitNil ?? "false")
            var properties = [(name: String, value: any ConvertibleToGeneratedContent)]()
        \(adds)
            return GeneratedContent(
                properties: properties,
                uniquingKeysWith: { _, second in
                    second
                }
            )
            func addProperty(name: String, value: some Generable) {
              properties.append((name: name, value: value))
            }
            func addProperty(name: String, value: (some Generable)?) {
              if explicitNil || value != nil {
                properties.append((name: name, value: value))
              }
            }
        }
        """
        return [schema, content]
    }

    static func assignments(_ props: [GenerableProperty]) -> String {
        props.map { "        self.\($0.name) = try content.value(forProperty: \"\($0.name)\")" }.joined(separator: "\n")
    }

    /// A case and its payload fields: none, one unlabeled field (named "value"), or labeled fields.
    struct EnumCase {
        var name: String
        var fields: [(name: String, type: String)]
        var labeled: Bool
        var payload: String? { fields.isEmpty ? nil : fields[0].type }
        /// `.some(Int.PartiallyGenerated?)` / `.point(x: Int.PartiallyGenerated?, y: ...)` / `none`.
        var partialCase: String {
            if fields.isEmpty { return name }
            if !labeled { return "\(name)(" + fields.map { "\($0.type).PartiallyGenerated?" }.joined(separator: ", ") + ")" }
            return "\(name)(" + fields.map { "\($0.name): \($0.type).PartiallyGenerated?" }.joined(separator: ", ") + ")"
        }
        /// The right-hand side of `self = ...` when decoding.
        var decode: String {
            if fields.isEmpty { return ".\(name)" }
            if !labeled && fields.count == 1 { return ".\(name)(try content.value(forProperty: \"value\"))" }
            if !labeled {
                return ".\(name)(\n" + fields.map { "                try content.value(forProperty: \"\($0.name)\")" }.joined(separator: ",\n") + "\n            )"
            }
            return ".\(name)(\n" + fields.map { "                \($0.name): try content.value(forProperty: \"\($0.name)\")" }.joined(separator: ",\n") + "\n            )"
        }
        /// The pattern for `generatedContent`'s switch.
        var pattern: String {
            fields.isEmpty ? ".\(name)" : ".\(name)(" + fields.map { "let \($0.name)" }.joined(separator: ", ") + ")"
        }
    }

    static func enumCases(_ e: EnumDeclSyntax) throws -> [EnumCase] {
        var out: [EnumCase] = []
        for item in e.memberBlock.members {
            guard let c = item.decl.as(EnumCaseDeclSyntax.self) else { continue }
            for el in c.elements {
                guard let params = el.parameterClause?.parameters, !params.isEmpty else {
                    out.append(EnumCase(name: el.name.text, fields: [], labeled: false)); continue
                }
                let labeled = params.allSatisfy { $0.firstName != nil }
                guard labeled || params.allSatisfy({ $0.firstName == nil }) else {
                    throw FLMacroError.notImplemented("@Generable (GenerableMacro)", module: "FoundationModelsMacros",
                                                      detail: "enum case '\(el.name.text)' mixing labeled and unlabeled associated values")
                }
                // Unlabeled payloads are named value, value1, value2, ....
                let fields = params.enumerated().map { i, p in
                    (name: p.firstName?.text ?? (i == 0 ? "value" : "value\(i)"), type: p.type.trimmedDescription)
                }
                out.append(EnumCase(name: el.name.text, fields: fields, labeled: labeled))
            }
        }
        return out
    }

    static let decodingFailure = "FoundationModels.LanguageModelSession.GenerationError.decodingFailure(FoundationModels.LanguageModelSession.GenerationError.Context(debugDescription:"
}

public struct GenerableMacro: ExtensionMacro, MemberMacro {
    static func pub(_ decl: some DeclGroupSyntax) -> String {
        let m: DeclModifierListSyntax
        if let s = decl.as(StructDeclSyntax.self) { m = s.modifiers }
        else if let e = decl.as(EnumDeclSyntax.self) { m = e.modifiers }
        else { return "" }
        return m.accessLevel == .public || m.accessLevel == .open ? "public " : ""
    }

    public static func expansion(of node: AttributeSyntax, providingMembersOf declaration: some DeclGroupSyntax,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let (description, explicitNil) = Generable.macroArgs(node)
        let pub = pub(declaration)
        if declaration.is(StructDeclSyntax.self) {
            let props = try Generable.properties(declaration)
            let partialProps = props.map { "    \(pub)var \($0.name): \($0.type).PartiallyGenerated?" }.joined(separator: "\n")
            let partial = """
            nonisolated \(pub)struct PartiallyGenerated: Identifiable, nonisolated FoundationModels.ConvertibleFromGeneratedContent {
                \(pub)var id: GenerationID
            \(partialProps)
                nonisolated \(pub)init(_ content: FoundationModels.GeneratedContent) throws {
                    self.id = content.id ?? GenerationID()
            \(Generable.assignments(props))
                }
            }
            """
            return (Generable.structMembers(props, description: description, explicitNil: explicitNil, pub: pub) + [partial])
                .map { DeclSyntax(stringLiteral: $0) }
        }
        guard let e = declaration.as(EnumDeclSyntax.self) else {
            throw FLMacroError("@Generable can only be applied to a struct or an enum")
        }
        let cases = try Generable.enumCases(e)
        if cases.allSatisfy({ $0.payload == nil }) {
            var args = ["type: Self.self"]
            if let description { args.append("description: \(description)") }
            args.append("anyOf: [\(cases.map { "\"\($0.name)\"" }.joined(separator: ", "))]")
            let content = cases.map { "    case .\($0.name):\n        \"\($0.name)\".generatedContent" }.joined(separator: "\n")
            return [
                "nonisolated \(raw: pub)static var generationSchema: FoundationModels.GenerationSchema {\n    FoundationModels.GenerationSchema(\(raw: args.joined(separator: ", ")))\n}",
                "nonisolated \(raw: pub)var generatedContent: GeneratedContent {\n    switch self {\n\(raw: content)\n    }\n}",
            ]
        }
        // Some case has a payload: a discriminated union of {type, payload fields...}.
        let partialCases = cases.map { "    case \($0.partialCase)" }.joined(separator: "\n")
        let partialSwitch = cases.map { "        case \"\($0.name)\":\n            self = \($0.decode)" }.joined(separator: "\n")
        var decls: [String] = ["""
        nonisolated \(pub)enum PartiallyGenerated: nonisolated FoundationModels.ConvertibleFromGeneratedContent {
        \(partialCases)
            nonisolated \(pub)init(_ content: FoundationModels.GeneratedContent) throws {
                let type: String = try content.value(forProperty: "type")
                switch type {
        \(partialSwitch)
                default:
                    throw \(Generable.decodingFailure) "Unexpected type \\"\\(type)\\" for \\(Self.self)"))
                }
            }
        }
        """]
        var head = ["        type: Self.self"]
        if let description { head.append("        description: \(description)") }
        let names = cases.map { "Discriminated" + $0.name.prefix(1).uppercased() + $0.name.dropFirst() }
        decls.append("""
        nonisolated \(pub)static var generationSchema: FoundationModels.GenerationSchema {
            FoundationModels.GenerationSchema(
        \(head.joined(separator: ",\n")),
                anyOf: [
        \(names.map { "            \($0).self" }.joined(separator: ",\n"))
                ]
            )
        }
        """)
        for (c, n) in zip(cases, names) {
            let props = [GenerableProperty(name: "type", type: "String", description: nil, guides: [".constant(\"\(c.name)\")"])]
                + c.fields.map { GenerableProperty(name: $0.name, type: $0.type, description: nil, guides: []) }
            let lets = c.fields.map { "    let \($0.name): \($0.type)\n" }.joined()
            let assigns = c.fields.map { "        self.\($0.name) = try content.value(forProperty: \"\($0.name)\")\n" }.joined()
            let inner = Generable.structMembers(props, description: nil, explicitNil: nil, pub: "")
                .map { $0.split(separator: "\n", omittingEmptySubsequences: false).map { "    " + $0 }.joined(separator: "\n") }
                .joined(separator: "\n")
            decls.append("""
            private nonisolated struct \(n): nonisolated FoundationModels.Generable {
                @Guide(.constant("\(c.name)"))
                let type: String
            \(lets)    nonisolated init(_ content: FoundationModels.GeneratedContent) throws {
                    self.type = try content.value(forProperty: "type")
            \(assigns)    }
            \(inner)
            }
            """)
        }
        let content = cases.map { c in
            let entries = c.fields.map { "                \"\($0.name)\": \($0.name)" }.joined(separator: ",\n")
            return "    case \(c.pattern):\n        GeneratedContent(\n            properties: [\n                \"type\": \"\(c.name)\",\n\(entries)\n            ]\n        )"
        }.joined(separator: "\n")
        decls.append("nonisolated \(pub)var generatedContent: GeneratedContent {\n    switch self {\n\(content)\n    }\n}")
        return decls.map { DeclSyntax(stringLiteral: $0) }
    }

    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingExtensionsOf type: some TypeSyntaxProtocol,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [ExtensionDeclSyntax] {
        if protocols.isEmpty { return [] }
        let pub = pub(declaration)
        let body: String
        if declaration.is(StructDeclSyntax.self) {
            body = Generable.assignments(try Generable.properties(declaration))
        } else if let e = declaration.as(EnumDeclSyntax.self) {
            let cases = try Generable.enumCases(e)
            if cases.allSatisfy({ $0.payload == nil }) {
                let sw = cases.map { "        case \"\($0.name)\":\n            self = .\($0.name)" }.joined(separator: "\n")
                body = """
                        let rawValue = try content.value(String.self)
                        switch rawValue {
                \(sw)
                        default:
                            throw \(Generable.decodingFailure) "Unexpected value \\"\\(rawValue)\\" for \\(Self.self)"))
                        }
                """
            } else {
                let sw = cases.map { "        case \"\($0.name)\":\n            self = \($0.decode)" }.joined(separator: "\n")
                body = """
                        let type: String = try content.value(forProperty: "type")
                        switch type {
                \(sw)
                        default:
                            throw \(Generable.decodingFailure) "Unexpected type \\"\\(type)\\" for \\(Self.self)"))
                        }
                """
            }
        } else {
            throw FLMacroError("@Generable can only be applied to a struct or an enum")
        }
        let ext: DeclSyntax = """
        extension \(type.trimmed): nonisolated FoundationModels.Generable {
            nonisolated \(raw: pub)init(_ content: FoundationModels.GeneratedContent) throws {
        \(raw: body)
            }
        }
        """
        return [ext.cast(ExtensionDeclSyntax.self)]
    }
}

/// @Guide: read by @Generable; expands to nothing itself.
public struct GuideMacro: PeerMacro {
    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] { [] }
}

@main
struct FoundationModelsMacrosPlugin: CompilerPlugin {
    let providingMacros: [Macro.Type] = [GenerableMacro.self, GuideMacro.self]
}
