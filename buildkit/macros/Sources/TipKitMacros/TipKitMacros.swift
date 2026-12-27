// Stand-ins for TipKitMacros: @Parameter and #Rule.
//
// Written from TipKit's public macro declarations and matched against Xcode 26.6's expansions of our
// inputs. #Rule's closure becomes PredicateExpressions exactly as #Predicate's does, so this module
// compiles swift-foundation's PredicateMacro.swift (setup.sh copies it from ../FoundationMacros; Darwin mode)
// and runs its public PredicateMacro on a synthesized `#Predicate { ... }`.
import FLMacroSupport
import SwiftCompilerPlugin
internal import SwiftDiagnostics
import SwiftOperators
import SwiftSyntax
internal import SwiftSyntaxBuilder
import SwiftSyntaxMacros

/// @Parameter static var x: T = v  →  accessors over `static var $x: Tips.Parameter<T>`.
public struct ParameterMacro: AccessorMacro, PeerMacro {
    static func parts(_ declaration: some DeclSyntaxProtocol) throws -> (VariableDeclSyntax, PatternBindingSyntax, String) {
        guard let v = declaration.as(VariableDeclSyntax.self), let b = v.bindings.first, let name = b.identifier else {
            throw FLMacroError("@Parameter can only be applied to a static variable")
        }
        guard v.isStatic else {
            throw FLMacroError("Frostline stand-in TipKitMacros: @Parameter on an instance property is not implemented (only 'static var')")
        }
        return (v, b, name.text)
    }

    public static func expansion(of node: AttributeSyntax, providingAccessorsOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [AccessorDeclSyntax] {
        let (_, _, name) = try parts(declaration)
        return [
            "get {\n    $\(raw: name).wrappedValue\n}",
            "set {\n    $\(raw: name).wrappedValue = newValue\n}",
        ]
    }

    public static func expansion(of node: AttributeSyntax, providingPeersOf declaration: some DeclSyntaxProtocol,
                                 in context: some MacroExpansionContext) throws -> [DeclSyntax] {
        let (v, b, name) = try parts(declaration)
        guard let type = b.typeAnnotation?.type.trimmed else {
            throw FLMacroError("Frostline stand-in TipKitMacros: @Parameter without a type annotation is not implemented")
        }
        guard let initial = b.initializer?.value.trimmed else {
            throw FLMacroError("@Parameter requires a default value for '\(name)'")
        }
        let access = v.modifiers.accessLevel.map { "\($0) " } ?? ""
        var args = ["Self.self", "\"+\(name)\"", initial.description]
        if let opts = node.argumentList { args += opts.map { $0.expression.trimmedDescription } }
        return ["\(raw: access)static nonisolated(unsafe) var $\(raw: name): Tips.Parameter<\(type)> = Tips.Parameter(\(raw: args.joined(separator: ", ")))"]
    }
}

/// #Rule(input...) { closure }  →  Tips.Rule(input) { PredicateExpressions... }; with several inputs,
/// the closure's top-level `&&` (or `||`) terms become one rule per term under `.conjunction`
/// (`.disjunction`).
public struct RuleMacro: SwiftSyntaxMacros.ExpressionMacro {
    public static var formatMode: FormatMode { .disabled }

    /// The closure as #Predicate would translate it: `{ PredicateExpressions... }`.
    static func translate(_ closure: ClosureExprSyntax, in context: some MacroExpansionContext) throws -> ExprSyntax {
        let fake = MacroExpansionExprSyntax(macroName: .identifier("Predicate"), arguments: [],
                                            trailingClosure: closure)
        let out = try PredicateMacro.expansion(of: fake, in: context)
        guard let call = out.as(FunctionCallExprSyntax.self), let arg = call.arguments.first?.expression else {
            throw FLMacroError("#Rule: unexpected predicate translation")
        }
        return arg
    }

    /// The single expression the closure body consists of.
    static func bodyExpr(_ closure: ClosureExprSyntax) throws -> ExprSyntax {
        guard closure.statements.count == 1, let item = closure.statements.first else {
            throw FLMacroError("Frostline stand-in TipKitMacros: #Rule with several inputs needs a single-expression body")
        }
        if let e = item.item.as(ExprSyntax.self) { return e }
        if let r = item.item.as(ReturnStmtSyntax.self), let e = r.expression { return e }
        throw FLMacroError("Frostline stand-in TipKitMacros: #Rule with several inputs needs a single-expression body")
    }

    /// The top-level operator (`&&` → .conjunction, `||` → .disjunction) and its flattened terms.
    static func split(_ e: ExprSyntax) -> (kind: String, terms: [ExprSyntax]) {
        var e = e
        while let t = e.as(TupleExprSyntax.self), t.elements.count == 1, let inner = t.elements.first?.expression { e = inner }
        for (op, kind) in [("||", "disjunction"), ("&&", "conjunction")] {
            if let inf = e.as(InfixOperatorExprSyntax.self), inf.operator.as(BinaryOperatorExprSyntax.self)?.operator.text == op {
                return (kind, flatten(e, op))
            }
        }
        return ("conjunction", [e.trimmed])
    }
    static func flatten(_ e: ExprSyntax, _ op: String) -> [ExprSyntax] {
        if let inf = e.as(InfixOperatorExprSyntax.self), inf.operator.as(BinaryOperatorExprSyntax.self)?.operator.text == op {
            return flatten(inf.leftOperand, op) + flatten(inf.rightOperand, op)
        }
        return [e.trimmed]
    }

    final class Renamer: SyntaxRewriter {
        let from: String; let to: String
        init(from: String, to: String) { self.from = from; self.to = to }
        override func visit(_ token: TokenSyntax) -> TokenSyntax {
            token.text == from ? token.with(\.tokenKind, to.hasPrefix("$") ? .dollarIdentifier(to) : .identifier(to)) : token
        }
    }
    final class Uses: SyntaxVisitor {
        let names: [String]; var used = Set<Int>()
        init(_ names: [String]) { self.names = names; super.init(viewMode: .sourceAccurate) }
        override func visit(_ token: TokenSyntax) -> SyntaxVisitorContinueKind {
            if let i = names.firstIndex(of: token.text) { used.insert(i) }
            return .visitChildren
        }
    }

    public static func expansion(of node: some FreestandingMacroExpansionSyntax,
                                 in context: some MacroExpansionContext) throws -> ExprSyntax {
        guard let closure = node.trailingClosure else { throw FLMacroError("#Rule requires a trailing closure") }
        let inputs = node.arguments.map { $0.expression.trimmed }
        if inputs.count == 1 {
            return "Tips.Rule(\(inputs[0])) \(try translate(closure, in: context))"
        }
        // Parameter names: explicit `a, b in` or $0, $1, ...
        var named: [String]? = nil
        if let sig = closure.signature?.parameterClause {
            switch sig {
            case .simpleInput(let list): named = list.map { $0.name.text }
            case .parameterClause(let clause): named = clause.parameters.map { ($0.secondName ?? $0.firstName).text }
            }
        }
        let names = named ?? inputs.indices.map { "$\($0)" }
        // As in Xcode, the operator tree becomes nested rules: each `||` level a .disjunction,
        // each `&&` level a .conjunction, and each leaf (one input) a predicate rule on that input.
        func rule(_ e: ExprSyntax) throws -> String {
            let (kind, terms) = split(e)
            if terms.count > 1 {
                return "Tips.Rule(.\(kind), [\n" + (try terms.map { "        " + (try rule($0)) }).joined(separator: ",\n") + "\n    ])"
            }
            let term = terms[0]
            let uses = Uses(names); uses.walk(term)
            guard uses.used.count == 1, let i = uses.used.first else {
                throw FLMacroError("Frostline stand-in TipKitMacros: each term of a multi-input #Rule must use exactly one input; '\(term.trimmedDescription)' uses \(uses.used.count)")
            }
            var sub: ClosureExprSyntax
            if named != nil {
                sub = ExprSyntax("{ (\(raw: names[i])) in \(term) }").cast(ClosureExprSyntax.self)
            } else {
                let renamed = Renamer(from: names[i], to: "$0").rewrite(term).cast(ExprSyntax.self)
                sub = ExprSyntax("{ \(renamed) }").cast(ClosureExprSyntax.self)
            }
            // Re-parsed text is unfolded; fold operators as the compiler does before calling a macro.
            sub = try OperatorTable.standardOperators.foldAll(sub).cast(ClosureExprSyntax.self)
            return "Tips.Rule(\(inputs[i].trimmedDescription)) \(try translate(sub, in: context).trimmedDescription)"
        }
        let body = try bodyExpr(closure)
        let top = try rule(body)
        // A single-term body with several inputs is still wrapped as a one-element conjunction.
        return split(body).terms.count > 1 ? "\(raw: top)" : "Tips.Rule(.conjunction, [\n        \(raw: top)\n    ])"
    }
}

@main
struct TipKitMacrosPlugin: CompilerPlugin {
    let providingMacros: [Macro.Type] = [ParameterMacro.self, RuleMacro.self]
}
