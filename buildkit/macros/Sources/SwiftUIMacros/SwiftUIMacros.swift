// Stand-ins for SwiftUIMacros (SwiftUICore's @Entry and @Animatable).
//
// Written from the SDK's public macro declarations and matched against Xcode 26.6's expansions of our
// test inputs. The @Animatable chain works the way those expansions show: the member macro hands a JSON
// description of the animatable properties to `#_SwiftUIAnimatableDataProperty`, whose overload (chosen
// by `_animatableMacroKind()` for the deployment target) builds an AnimatableValues (iOS 26+) or nested
// AnimatablePair (older) value; `_AnimatableData`/`_AnimatablePairData` then give that private variable
// accessors that read and write the properties.
import FLMacroSupport
import Foundation
import SwiftCompilerPlugin
import SwiftDiagnostics
import SwiftSyntax
import SwiftSyntaxBuilder
import SwiftSyntaxMacros

// MARK: - @Entry

/// The key protocol for each container type @Entry supports, as Xcode writes it. FocusedValues keys
/// carry only `typealias Value`; the others carry a `defaultValue`.
private let entryContainers: [String: String] = [
    "EnvironmentValues": "SwiftUICore.EnvironmentKey",
    "Transaction": "SwiftUICore.TransactionKey",
    "ContainerValues": "SwiftUICore.ContainerValueKey",
    "FocusedValues": "SwiftUI.FocusedValueKey",
]

public struct EntryMacro: AccessorMacro, PeerMacro {
    /// The variable, and the name of its key
    static func binding(_ declaration: some DeclSyntaxProtocol) throws -> (VariableDeclSyntax, PatternBindingSyntax, String) {
        guard let v = declaration.as(VariableDeclSyntax.self), let b = v.bindings.first, let name = b.identifier else {
            throw FLMacroError("'@Entry' can only be applied to a 'var' declaration")
        }
        return (v, b, name.prefixed("__Key_"))
    }

    static func containerName(_ context: some MacroExpansionContext) -> String? {
        for node in context.lexicalContext {
            if let ext = node.as(ExtensionDeclSyntax.self) {
                return ext.extendedType.trimmedDescription.split(separator: ".").last.map(String.init)
            }
            if let s = node.as(StructDeclSyntax.self) { return s.name.text }
        }
        return nil
    }

    static func keyProtocol(_ context: some MacroExpansionContext) throws -> String {
        let container = containerName(context) ?? "?"
        guard let proto = entryContainers[container] else {
            throw FLMacroError.notImplemented("@Entry in \(container) (EntryMacro)", module: "SwiftUIMacros",
                                              detail: "only \(entryContainers.keys.sorted().joined(separator: ", ")) are implemented")
        }
        return proto
    }

    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        let (_, _, key) = try binding(declaration)
        _ = try keyProtocol(context)
        return [
            """
            get {
                self[\(raw: key).self]
            }
            """,
            """
            set {
                self[\(raw: key).self] = newValue
            }
            """,
            """
            _modify {
                yield &self[\(raw: key).self]
            }
            """,
        ]
    }

    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let (_, b, key) = try binding(declaration)
        let name = b.identifier!.text
        let proto = try keyProtocol(context)
        let type = b.typeAnnotation?.type.trimmed.storable
        if proto == "SwiftUI.FocusedValueKey" {
            // `@Entry var x: T?` (no default or `= nil`) → `typealias Value = T`. As in Xcode, a
            // non-Optional type is an error and adds no key; an Optional with a non-nil default is an
            // error but still adds the key.
            guard let opt = type?.as(OptionalTypeSyntax.self) else {
                context.diagnose(Diagnostic(node: Syntax(b.typeAnnotation?.type ?? TypeSyntax(IdentifierTypeSyntax(name: .identifier(name)))),
                                            message: FLDiagnostic("custom 'FocusedValues' property must be Optional", id: "focused-optional")))
                return []
            }
            if let value = b.initializer?.value, !value.is(NilLiteralExprSyntax.self) {
                context.diagnose(Diagnostic(node: value, message: FLDiagnostic(
                    "default value for custom 'FocusedValues' property must be 'nil'", id: "focused-nil")))
            }
            return [
                """
                private struct \(raw: key): \(raw: proto) {
                    typealias Value = \(opt.wrappedType.trimmed)
                }
                """,
            ]
        }
        let initial: String
        if let i = b.initializer?.value.trimmedDescription {
            initial = i
        } else if type?.is(OptionalTypeSyntax.self) == true {
            initial = "nil"
        } else {
            throw FLMacroError("'@Entry' requires a default value for '\(name)'")
        }
        // Without a type annotation the key's defaultValue infers its type from the value, as in Xcode.
        let decl = type.map { "static var defaultValue: \($0) = \(initial)" } ?? "static var defaultValue = \(initial)"
        return [
            """
            private struct \(raw: key): \(raw: proto) {
                @SwiftUICore.__EntryDefaultValue
                \(raw: decl)
            }
            """,
        ]
    }
}

/// `static var defaultValue: T = expr` becomes a computed property returning a fresh `expr`.
public struct EntryDefaultValueMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        guard let v = declaration.as(VariableDeclSyntax.self), let value = v.bindings.first?.initializer?.value else {
            throw FLMacroError("__EntryDefaultValue requires an initial value")
        }
        return ["get {\n    \(value.trimmed)\n}"]
    }
}

// MARK: - @Animatable

struct AnimatableVar { var name: String; var line: String }

enum AnimatableModel {
    static func storedVars(_ decl: some DeclGroupSyntax) -> [VariableDeclSyntax] {
        decl.memberBlock.members.compactMap { $0.decl.as(VariableDeclSyntax.self) }.filter { v in
            !v.isStatic && !v.isLet && !v.modifiers.has(.lazy) && !v.attributes.has("AnimatableIgnored")
                && v.bindings.allSatisfy { !$0.isComputed && $0.identifier != nil }
        }
    }

    /// The context string. Apple serialises a dictionary (its key order varies between runs); we write a
    /// fixed order. Slashes are escaped as JSONEncoder does.
    static func json(selfName: String, dataName: String, file: String, vars: [AnimatableVar]) -> String {
        func esc(_ s: String) -> String {
            var o = ""
            for c in s {
                switch c {
                case "\"": o += "\\\""
                case "\\": o += "\\\\"
                case "/": o += "\\/"
                default: o.append(c)
                }
            }
            return o
        }
        let decls = vars.map { "{\"name\":\"\(esc($0.name))\",\"line\":\"\($0.line)\"}" }.joined(separator: ",")
        return "{\"selfName\":\"\(esc(selfName))\",\"animatableDataName\":\"\(esc(dataName))\",\"fileName\":\"\(esc(file))\",\"varDecls\":[\(decls)]}"
    }

    struct Context { var selfName: String; var dataName: String; var file: String; var vars: [AnimatableVar] }

    static func parse(_ node: some FreestandingMacroExpansionSyntax) throws -> Context {
        guard let arg = node.arguments.first(where: { $0.label?.text == "animatableMacroContext" }),
              let lit = arg.expression.as(StringLiteralExprSyntax.self) else {
            throw FLMacroError("_SwiftUIAnimatableDataProperty needs an animatableMacroContext string literal")
        }
        let text = lit.segments.compactMap { $0.as(StringSegmentSyntax.self)?.content.text }.joined()
        guard let obj = try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any] else {
            throw FLMacroError("_SwiftUIAnimatableDataProperty: malformed animatableMacroContext")
        }
        let vars = (obj["varDecls"] as? [[String: String]] ?? []).map {
            AnimatableVar(name: $0["name"] ?? "", line: $0["line"] ?? "1")
        }
        return Context(selfName: obj["selfName"] as? String ?? "Self",
                       dataName: obj["animatableDataName"] as? String ?? "",
                       file: obj["fileName"] as? String ?? "\"\"", vars: vars)
    }

    /// `let x = #_SwiftUIAnimatableProperty(Self[_animatableType: \.x])`, each under its source location.
    static func lets(_ c: Context) -> String {
        c.vars.map { v in
            """
                #sourceLocation(file: \(c.file), line: \(v.line))
                let \(v.name) = #_SwiftUIAnimatableProperty(Self[_animatableType: \\.\(v.name)])
                #sourceLocation()

            """
        }.joined()
    }
}

public struct AnimatableValuesMacro: MemberMacro, ExtensionMacro {
    public static func expansion(of node: AttributeSyntax, providingMembersOf declaration: some DeclGroupSyntax,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        if declaration.is(ActorDeclSyntax.self) {
            context.say(declaration, "'@Animatable' macro cannot attach to actors.")
            return []
        }
        let names = declaration.memberBlock.members.compactMap { $0.decl.as(VariableDeclSyntax.self) }.flatMap { $0.bindings.map(\.pattern.trimmedDescription) }
        if names.contains("animatableData") {
            context.say(declaration, "'@Animatable' macro has no effect on types with 'animatableData' property.", .warning)
            return []
        }
        if AnimatableModel.storedVars(declaration).isEmpty {
            context.say(declaration, "'@Animatable' macro has no effect; it can only attach to types with animatable properties.")
            return []
        }
        let dataName = context.makeUniqueName("_animatableData").text
        var vars: [AnimatableVar] = []
        var file = "\"\""
        for v in AnimatableModel.storedVars(declaration) {
            for b in v.bindings {
                let loc = context.location(of: b, at: .afterLeadingTrivia, filePathMode: .filePath)
                file = loc.map { $0.file.trimmedDescription } ?? file
                vars.append(AnimatableVar(name: b.identifier!.text, line: loc?.line.trimmedDescription ?? "1"))
            }
        }
        if file == "\"\"", let loc = context.location(of: node, at: .afterLeadingTrivia, filePathMode: .filePath) {
            file = loc.file.trimmedDescription
        }
        // As in Xcode, a class puts its own name in the context; the generated code still says Self.
        let selfName = declaration.as(ClassDeclSyntax.self)?.name.text ?? "Self"
        let json = AnimatableModel.json(selfName: selfName, dataName: dataName, file: file, vars: vars)
        let mods = declaration.as(StructDeclSyntax.self)?.modifiers ?? declaration.as(ClassDeclSyntax.self)?.modifiers
        let access = switch mods?.accessLevel { case .public, .open: "public "; case .package: "package "; default: "" }
        return [
            "#_SwiftUIAnimatableDataProperty(animatableMacroContext: #\"\(raw: json)\"#, kind: SwiftUICore._animatableMacroKind())",
            """
            \(raw: access)nonisolated var animatableData: some VectorArithmetic {
                get {
                    \(raw: dataName)
                }
                set {
                    nonisolated func inferType<T, U>(_ t: T) -> U {
                        t as! U
                    }
                    \(raw: dataName) = inferType(newValue)
                }
            }
            """,
        ]
    }

    public static func expansion(of node: AttributeSyntax, attachedTo declaration: some DeclGroupSyntax,
                                 providingExtensionsOf type: some TypeSyntaxProtocol,
                                 conformingTo protocols: [TypeSyntax],
                                 in context: some MacroExpansionContext) throws -> [ExtensionDeclSyntax] {
        // As in Xcode: `extension T: nonisolated SwiftUICore.Animatable {}` when T does not declare it.
        protocols.isEmpty ? [] : [("extension \(type.trimmed): nonisolated SwiftUICore.Animatable {\n}" as DeclSyntax).cast(ExtensionDeclSyntax.self)]
    }
}

/// @AnimatableIgnored: a marker read by @Animatable; adds no accessors.
public struct AnimatableIgnoredMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        if context.lexicalContext.first?.asProtocol(WithAttributesSyntax.self)?.attributes.has("Animatable") != true {
            context.say(declaration, "'@AnimatableIgnored' macro has no effect outside of an '@Animatable' type.", .warning)
        }
        return []
    }
}

/// iOS 26+: `AnimatableValues(x, y, ...)`.
public struct AnimatableValuesDataPropertyMacro: DeclarationMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let c = try AnimatableModel.parse(node)
        return ["""
        @SwiftUICore._AnimatableData
        private nonisolated var \(raw: c.dataName) = {
        \(raw: AnimatableModel.lets(c))    return SwiftUICore.AnimatableValues(\(raw: c.vars.map(\.name).joined(separator: ", ")))
        }()
        """]
    }
}

/// Before iOS 26: nested AnimatablePair. As Xcode 26.6 expands it, two properties give
/// `AnimatablePair(x, y)`; one gives `x.zero`; three give `AnimatablePair(a.zero, AnimatablePair(b, c))`,
/// so every element outside the innermost pair is `.zero` of its type. Four or more follow the same
/// recursion; that is our reading of the rule.
public struct AnimatablePairDataPropertyMacro: DeclarationMacro {
    /// Balanced split: one name is `x.zero`, two are `AnimatablePair(x, y)`, more are
    /// `AnimatablePair(left, right)` with the first n/2 names on the left (3: `a.zero, (b, c)`;
    /// 4: `(a, b), (c, d)`; seen for 1 to 4, the same rule beyond).
    static func initial(_ names: [String], indent: String) -> String {
        if names.isEmpty { return "SwiftUICore.EmptyAnimatableData()" }
        if names.count == 1 { return "\(names[0]).zero" }
        if names.count == 2 { return pair(names, indent: indent) }
        let k = names.count / 2
        return "SwiftUICore.AnimatablePair(\n\(indent)    \(initial(Array(names[..<k]), indent: indent + "    ")),\n\(indent)    \(initial(Array(names[k...]), indent: indent + "    "))\n\(indent))"
    }
    /// The accessor form: the same tree, no `.zero`.
    static func pair(_ names: [String], indent: String) -> String {
        if names.isEmpty { return "SwiftUICore.EmptyAnimatableData()" }
        if names.count == 1 { return names[0] }
        let k = names.count / 2
        return "SwiftUICore.AnimatablePair(\n\(indent)    \(pair(Array(names[..<k]), indent: indent + "    ")),\n\(indent)    \(pair(Array(names[k...]), indent: indent + "    "))\n\(indent))"
    }
    /// `newValue.first.second` style paths matching `pair`'s tree.
    static func paths(_ names: [String], prefix: String = "newValue") -> [String] {
        if names.count <= 1 { return names.map { _ in prefix } }
        let k = names.count / 2
        return paths(Array(names[..<k]), prefix: prefix + ".first") + paths(Array(names[k...]), prefix: prefix + ".second")
    }
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let c = try AnimatableModel.parse(node)
        return ["""
        @SwiftUICore._AnimatablePairData
        private nonisolated var \(raw: c.dataName) = {
        \(raw: AnimatableModel.lets(c))    return \(raw: initial(c.vars.map(\.name), indent: "    "))
        }()
        """]
    }
}

/// Accessors for the AnimatableValues variable: read and write each property through SwiftUI's subscripts.
public struct AnimatableValuesDataMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        let names = try AnimatableDataNames.from(declaration)
        let reads = names.map { "        self[_animatableValue: \\.\($0)]" }.joined(separator: ",\n")
        let writes = names.count == 1
            ? "    self[_animatableValue: \\.\(names[0])] = newValue.value"
            : names.enumerated().map { "    self[_animatableValue: \\.\($1)] = newValue.value.\($0)" }.joined(separator: "\n")
        return [
            "get {\n    SwiftUICore.AnimatableValues(\n\(raw: reads)\n    )\n}",
            "set {\n\(raw: writes)\n}",
        ]
    }
}

/// Accessors for the AnimatablePair variable (`.first`, `.second.first`, ...).
public struct AnimatablePairDataMacro: AccessorMacro {
    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        let names = try AnimatableDataNames.from(declaration)
        let reads = AnimatablePairDataPropertyMacro.pair(names.map { "self[_animatableValue: \\.\($0)]" }, indent: "    ")
        let writes = zip(names, AnimatablePairDataPropertyMacro.paths(names)).map { "    self[_animatableValue: \\.\($0)] = \($1)" }
        return ["get {\n    \(raw: reads)\n}", "set {\n\(raw: writes.joined(separator: "\n"))\n}"]
    }
}

enum AnimatableDataNames {
    /// The property names, read back from the `let x = ...` lines of the variable's initializer closure.
    static func from(_ declaration: some DeclSyntaxProtocol) throws -> [String] {
        guard let v = declaration.as(VariableDeclSyntax.self),
              let closure = v.bindings.first?.initializer?.value.as(FunctionCallExprSyntax.self)?
                .calledExpression.as(ClosureExprSyntax.self) else {
            throw FLMacroError("_AnimatableData expects the variable written by #_SwiftUIAnimatableDataProperty")
        }
        return closure.statements.compactMap { item in
            item.item.as(VariableDeclSyntax.self)?.bindings.first?.identifier?.text
        }
    }
}

/// `#_SwiftUIAnimatableProperty(T.self)` for a VectorArithmetic property type: the type itself.
public struct AnimatablePropertyMacro: ExpressionMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> ExprSyntax {
        guard let arg = node.arguments.first?.expression else { throw FLMacroError("_SwiftUIAnimatableProperty needs an argument") }
        return arg.trimmed
    }
}

/// The overload picked when a property's type is not VectorArithmetic.
public struct InvalidAnimatablePropertyMacro: ExpressionMacro {
    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> ExprSyntax {
        context.diagnose(Diagnostic(node: node, message: FLDiagnostic(
            "Cannot automatically synthesize 'animatableData'.", id: "animatable-nonvector")))
        return "EmptyAnimatableData.self"
    }
}

@main
struct SwiftUIMacrosPlugin: CompilerPlugin {
    let providingMacros: [Macro.Type] = [
        EntryMacro.self, EntryDefaultValueMacro.self,
        AnimatableValuesMacro.self, AnimatableIgnoredMacro.self,
        AnimatableValuesDataPropertyMacro.self, AnimatablePairDataPropertyMacro.self,
        AnimatableValuesDataMacro.self, AnimatablePairDataMacro.self,
        AnimatablePropertyMacro.self, InvalidAnimatablePropertyMacro.self,
    ] + lineMacros
}
