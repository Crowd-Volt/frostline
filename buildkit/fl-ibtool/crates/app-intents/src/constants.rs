// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/constants.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! What the Swift compiler writes into a `.swiftconstvalues` file: types, their properties, and the
//! values that it knows without running the code.

use std::collections::BTreeMap;

use serde_json::{Map, Value, json};

use super::{Problem, not_constant, unsupported, wrong};

fn text<'a>(object: &'a Value, key: &str) -> &'a str {
    object[key].as_str().unwrap_or_default()
}

fn list<'a>(object: &'a Value, key: &str) -> &'a [Value] {
    object[key].as_array().map_or(&[], Vec::as_slice)
}

fn place(object: &Value) -> String {
    format!("{}:{}", text(object, "file"), object["line"])
}

/// The types in the order of their full names. The compiler writes one entry for each file that has
/// a part of a type, such as an extension, and only what is in that file is in it. Two files can
/// each have a private type with the same name, but the mangled names are different.
pub(super) fn with_all_parts<'a>(
    entries: impl Iterator<Item = &'a Value>,
) -> impl Iterator<Item = Value> {
    let mut all = BTreeMap::<_, Value>::new();
    for entry in entries {
        let name = (text(entry, "typeName"), text(entry, "mangledTypeName"));
        let Some(first) = all.get_mut(&name) else {
            all.insert(name, entry.clone());
            continue;
        };
        for key in ["associatedTypeAliases", "cases", "properties"] {
            let parts = [list(first, key), list(entry, key)].concat();
            first[key] = Value::from(parts);
        }
    }
    all.into_values()
}

/// A type that conforms to a protocol the compiler was asked about.
#[derive(Debug, Clone, Copy)]
pub(super) struct Type<'a>(pub(super) &'a Value);

impl<'a> Type<'a> {
    /// The full name, such as `App.OpenIntent`.
    pub(super) fn name(self) -> &'a str {
        text(self.0, "typeName")
    }

    pub(super) fn mangled_name(self) -> &'a str {
        text(self.0, "mangledTypeName")
    }

    /// Whether the type is in the braces of another one.
    pub(super) fn is_inside(self, other: Type<'_>) -> bool {
        let rest = self.name().strip_prefix(other.name());
        rest.is_some_and(|it| it.starts_with('.'))
    }

    /// The place in the code, for a message.
    pub(super) fn place(self) -> String {
        place(self.0)
    }

    /// The protocols of the App Intents framework, without its name.
    pub(super) fn protocols(self) -> impl Iterator<Item = &'a str> {
        let all = list(self.0, "conformances").iter();
        all.filter_map(|it| it.as_str()?.strip_prefix("AppIntents."))
    }

    pub(super) fn conforms_to(self, protocol: &str) -> bool {
        self.protocols().any(|it| it == protocol)
    }

    /// The query that the entity names itself, and not one that a protocol gives it.
    pub(super) fn default_query(self) -> Option<Associated<'a>> {
        self.property("defaultQuery")?;
        self.associated("DefaultQuery")
    }

    /// Whether other apps can get the value as a text or a file.
    pub(super) fn is_transferable(self) -> bool {
        list(self.0, "conformances")
            .iter()
            .any(|it| it.as_str() == Some("CoreTransferable.Transferable"))
    }

    pub(super) fn is_for_app_intents(self) -> bool {
        self.protocols().next().is_some()
    }

    /// The name without the types and the module that it is in.
    pub(super) fn own_name(self) -> &'a str {
        self.name().rsplit('.').next().unwrap_or_default()
    }

    /// The name that the system knows the type by.
    pub(super) fn identifier(self) -> Result<&'a str, Problem> {
        let own = self.own_name();
        let Some(property) = self.property("persistentIdentifier") else {
            return Ok(own);
        };
        property.read(|value| match value.known(property.name())?.kind() {
            "RawLiteral" => Ok(text(value.0, "value")),
            // Apple's tool does not say that it did not follow the name of a constant.
            "MemberReference" => Ok(own),
            "InterpolatedStringLiteral" => {
                unsupported("a persistentIdentifier with a value in it is not supported")
            }
            _ => wrong("Expected a literal, but got unrecognized value instead"),
        })
    }

    /// The name of the class in an intent definition file that an intent takes the place of.
    pub(super) fn old_class(self) -> Result<Option<&'a str>, Problem> {
        if !self.conforms_to("CustomIntentMigratedAppIntent") {
            return Ok(None);
        }
        let property = self.property("intentClassName");
        let Some(property) = property.filter(|it| it.value().is_text()) else {
            return Ok(None);
        };
        property.read(|value| match value.literal() {
            Some(name) => Ok(Some(name)),
            None => unsupported("an intentClassName with a value in it is not supported"),
        })
    }

    /// The same for an intent. Apple's tool takes the name of the type when the other one is not a
    /// text in the code.
    pub(super) fn identifier_of_intent(self) -> Result<&'a str, Problem> {
        if let Some(name) = self.old_class()? {
            return Ok(name);
        }
        let given = self.property("persistentIdentifier");
        if given.is_some_and(|it| it.value().is_text()) {
            return self.identifier();
        }
        Ok(self.own_name())
    }

    /// The name of each case of an enum, and its `rawValue`. An enum without a raw type has the name
    /// for both.
    pub(super) fn cases(self) -> impl Iterator<Item = (&'a str, &'a str)> {
        let all = list(self.0, "cases").iter();
        all.map(|it| {
            let name = text(it, "name");
            (name, it["rawValue"].as_str().unwrap_or(name))
        })
    }

    /// The type that the code gives an associated type of a protocol.
    pub(super) fn associated(self, name: &str) -> Option<Associated<'a>> {
        let mut all = list(self.0, "associatedTypeAliases").iter();
        all.find(|it| text(it, "typeAliasName") == name)
            .map(Associated)
    }

    pub(super) fn availability(self) -> &'a [Value] {
        list(self.0, "availabilityAttributes")
    }

    pub(super) fn properties(self) -> impl Iterator<Item = Property<'a>> {
        list(self.0, "properties").iter().map(Property)
    }

    /// A `static` property.
    pub(super) fn property(self, name: &str) -> Option<Property<'a>> {
        self.properties()
            .find(|it| it.name() == name && text(it.0, "isStatic") == "true")
    }
}

/// A type such as `some IntentResult & ReturnsValue<Int>`.
#[derive(Debug, Clone, Copy)]
pub(super) struct Associated<'a>(&'a Value);

impl<'a> Associated<'a> {
    pub(super) fn name(self) -> &'a str {
        text(self.0, "substitutedTypeName")
    }

    /// The protocols after `some`.
    pub(super) fn protocols(self) -> impl Iterator<Item = &'a str> {
        let all = list(self.0, "opaqueTypeProtocolRequirements").iter();
        all.filter_map(Value::as_str)
    }

    /// The type of the value that `perform()` gives back.
    pub(super) fn value_of_result(self) -> Option<&'a str> {
        if let Some([value, ..]) = self.result_container() {
            return (value != NEVER).then_some(value);
        }
        let mut all = list(self.0, "opaqueTypeSameTypeRequirements").iter();
        all.find(|it| text(it, "typeAliasName") == "AppIntents.IntentResult.Value")
            .map(|it| text(it, "substitutedTypeName"))
    }

    /// The value, the next intent, the view and the dialog of a result whose type is written in full,
    /// `IntentResultContainer<…>`. A part that it does not have is `NEVER`.
    pub(super) fn result_container(self) -> Option<[&'a str; 4]> {
        let all = self
            .name()
            .strip_prefix("AppIntents.IntentResultContainer<")?;
        let mut depth = 0;
        let parts = all.strip_suffix('>')?.split(|it| {
            match it {
                '<' | '(' => depth += 1,
                '>' | ')' => depth -= 1,
                _ => {}
            }
            it == ',' && depth == 0
        });
        let parts: Vec<_> = parts.map(str::trim).collect();
        parts.try_into().ok()
    }
}

/// The type of something that is never there.
pub(super) const NEVER: &str = "Swift.Never";

/// The arguments of a call that the code gives a value.
fn arguments(call: &Value) -> impl Iterator<Item = (&str, Constant<'_>)> {
    let all = list(call, "arguments").iter();
    all.filter_map(|it| Some((text(it, "label"), Constant(it).given()?)))
}

/// The attribute of a property, such as `@Parameter(title: "Name")`.
#[derive(Debug, Clone, Copy)]
pub(super) struct Wrapper<'a>(&'a Value);

impl<'a> Wrapper<'a> {
    pub(super) fn name(self) -> &'a str {
        let name = text(self.0, "type");
        name.strip_prefix("AppIntents.").unwrap_or(name)
    }

    pub(super) fn arguments(self) -> impl Iterator<Item = (&'a str, Constant<'a>)> {
        arguments(self.0)
    }

    /// Whether the compiler does not know the value of an argument in the code.
    pub(super) fn has_unknown(self, label: &str) -> bool {
        let mut all = list(self.0, "arguments").iter();
        all.any(|it| text(it, "label") == label && Constant(it).kind() == "Runtime")
    }
}

#[derive(Debug, Clone, Copy)]
pub(super) struct Property<'a>(&'a Value);

impl<'a> Property<'a> {
    pub(super) fn name(self) -> &'a str {
        text(self.0, "label")
    }

    /// The place in the code, for a message.
    pub(super) fn place(self) -> String {
        place(self.0)
    }

    /// The property wrapper of the App Intents framework, such as `IntentParameter`, which is
    /// `@Parameter` in the code.
    pub(super) fn wrapper(self) -> Option<Wrapper<'a>> {
        let mut all = list(self.0, "propertyWrappers").iter();
        all.find(|it| text(it, "type").starts_with("AppIntents."))
            .map(Wrapper)
    }

    /// The type in the code, such as `Swift.Optional<Swift.Int>`.
    pub(super) fn type_name(self) -> &'a str {
        text(self.0, "type")
    }

    pub(super) fn value(self) -> Constant<'a> {
        Constant(self.0)
    }

    /// Make something of the value. A problem gets the line of the property.
    pub(super) fn read<T>(
        self,
        make: impl FnOnce(Constant<'a>) -> Result<T, Problem>,
    ) -> Result<T, Problem> {
        make(self.value()).map_err(|problem| Problem {
            place: Some(self.place()),
            ..problem
        })
    }

    pub(super) fn boolean(self) -> Result<bool, Problem> {
        self.read(|value| value.known(self.name())?.boolean())
    }
}

/// A value in the code.
#[derive(Debug, Clone, Copy)]
pub(super) struct Constant<'a>(&'a Value);

impl<'a> Constant<'a> {
    fn kind(self) -> &'a str {
        text(self.0, "valueKind")
    }

    /// The value, unless it is `nil` or an argument that the code leaves out.
    pub(super) fn given(self) -> Option<Self> {
        (!matches!(self.kind(), "NilLiteral" | "Runtime")).then_some(self)
    }

    pub(super) fn is_nil(self) -> bool {
        self.kind() == "NilLiteral"
    }

    /// Refuse the value of a property that the compiler does not know.
    pub(super) fn known(self, property: &str) -> Result<Self, Problem> {
        if self.kind() == "Runtime" {
            return not_constant(property);
        }
        Ok(self)
    }

    /// A literal, as text. A number has no `_` in it, and is decimal unless the code says otherwise.
    pub(super) fn literal(self) -> Option<&'a str> {
        (self.kind() == "RawLiteral").then(|| text(self.0, "value"))
    }

    pub(super) fn boolean(self) -> Result<bool, Problem> {
        match self.literal() {
            Some("true") => Ok(true),
            Some("false") => Ok(false),
            _ => wrong("Expected a boolean true/false literal value"),
        }
    }

    pub(super) fn is_array(self) -> bool {
        self.kind() == "Array"
    }

    /// The elements of an array or a tuple.
    pub(super) fn elements(self) -> Option<impl Iterator<Item = Self>> {
        let is_list = matches!(self.kind(), "Array" | "Tuple");
        is_list.then(|| list(self.0, "value").iter().map(Constant))
    }

    /// The name after the dot in `.background`.
    pub(super) fn member(self) -> Option<&'a str> {
        let value = &self.0["value"];
        match self.kind() {
            "Enum" => Some(text(value, "name")),
            "MemberReference" | "StaticFunctionCall" => Some(text(value, "memberLabel")),
            _ => None,
        }
    }

    /// The name of the case of an enum.
    pub(super) fn case(self) -> Option<&'a str> {
        (self.kind() == "Enum").then(|| text(&self.0["value"], "name"))
    }

    /// The type and the name of a constant, such as `Color` and `red` in `Color.red`.
    pub(super) fn reference(self) -> Option<(&'a str, &'a str)> {
        let value = &self.0["value"];
        self.is_reference()
            .then(|| (text(value, "baseType"), text(value, "memberLabel")))
    }

    /// The type of an argument, such as `Swift.Optional<Swift.Int>`.
    pub(super) fn own_type(self) -> &'a str {
        text(self.0, "type")
    }

    /// The name of the type in `OpenNote.self`.
    pub(super) fn type_name(self) -> &'a str {
        text(&self.0["value"], "type")
    }

    /// The mangled name of the type in `Notes.self`.
    pub(super) fn mangled_type(self) -> Option<&'a str> {
        (self.kind() == "Type").then(|| text(&self.0["value"], "mangledName"))
    }

    /// The type of the value that an initializer makes.
    pub(super) fn made_type(self) -> Option<&'a str> {
        (self.kind() == "InitCall").then(|| text(&self.0["value"], "type"))
    }

    /// Whether this is a call such as `.seconds(5)`.
    pub(super) fn is_call_of_static_function(self) -> bool {
        self.kind() == "StaticFunctionCall"
    }

    /// Whether this is a call such as `makeAddress()`.
    pub(super) fn is_call_of_function(self) -> bool {
        self.kind() == "FunctionCall"
    }

    /// Whether each argument of the call is a literal or a list.
    pub(super) fn has_plain_arguments(self) -> bool {
        let mut all = list(&self.0["value"], "arguments").iter().map(Constant);
        all.all(|it| it.literal().is_some() || it.elements().is_some())
    }

    /// Whether this is the name of a constant.
    pub(super) fn is_reference(self) -> bool {
        self.kind() == "MemberReference"
    }

    /// Whether the value comes from an initializer or from a method of another value.
    pub(super) fn is_made(self) -> bool {
        matches!(self.kind(), "InitCall" | "MemberFunctionCall")
    }

    /// The arguments of a call that the code gives a value.
    pub(super) fn arguments(self) -> impl Iterator<Item = (&'a str, Self)> {
        arguments(&self.0["value"])
    }

    /// The keys and values of a dictionary.
    pub(super) fn entries(self) -> Option<impl Iterator<Item = (Self, Self)>> {
        let all = list(self.0, "value").iter();
        (self.kind() == "Dictionary")
            .then(|| all.map(|it| (Constant(&it["key"]), Constant(&it["value"]))))
    }

    /// What is in the braces of a result builder, one after the other.
    pub(super) fn members(self) -> Option<impl Iterator<Item = Result<Self, Problem>>> {
        let all = list(&self.0["value"], "members").iter();
        let all = all.map(|it| match text(it, "kind") {
            "buildExpression" => Ok(Constant(&it["element"])),
            _ => unsupported("an `if` in it is not supported"),
        });
        (self.kind() == "Builder").then_some(all)
    }

    /// The same, each with the systems of the `if #available` that it is in. An `if` in another one
    /// is not in the values of the compiler. The code can also have an array in the place of the
    /// braces.
    pub(super) fn guarded_members(self) -> Option<Vec<(Self, &'a [Value])>> {
        let all = list(&self.0["value"], "members").iter();
        let all = all.flat_map(|it| {
            let inner = list(it, "ifElements").iter();
            let one = it.get("element").map(Constant);
            let inner = inner.map(|it| Constant(&it["element"]));
            let inner = inner.filter(|it| !it.kind().is_empty());
            let systems = list(it, "availabilityAttributes");
            one.into_iter().chain(inner).map(move |it| (it, systems))
        });
        match self.kind() {
            "Builder" => Some(all.collect()),
            "Array" => Some(self.elements()?.map(|it| (it, &[][..])).collect()),
            _ => None,
        }
    }

    /// An argument of a call, also when the compiler does not know its value.
    pub(super) fn argument(self, label: &str) -> Option<Self> {
        let mut all = list(&self.0["value"], "arguments").iter();
        all.find(|it| text(it, "label") == label).map(Constant)
    }

    /// Whether the code gives the call this argument, also when the compiler does not know its value.
    pub(super) fn has_argument(self, label: &str) -> bool {
        self.argument(label).is_some()
    }

    /// The names in `\.title`.
    pub(super) fn path(self) -> &'a str {
        text(&self.0["value"], "path")
    }

    /// The name and the type of the parameter in `\.$name`.
    pub(super) fn key_path(self) -> Option<(&'a str, &'a str)> {
        self.path_to("IntentParameter")
    }

    /// The name in `\.$name`, or in `\.$name.type` for a part of a union.
    pub(super) fn name_of_parameter(self) -> Option<&'a str> {
        let is_part = list(&self.0["value"], "components")
            .last()
            .is_some_and(|it| text(it, "type").ends_with(".AppUnionValueComponent"));
        if is_part {
            self.path().strip_prefix('$')
        } else {
            self.key_path().map(|it| it.0)
        }
    }

    /// The same for a property with another wrapper.
    pub(super) fn path_to(self, wrapper: &str) -> Option<(&'a str, &'a str)> {
        let [parameter] = list(&self.0["value"], "components") else {
            return None;
        };
        let name = text(parameter, "label").strip_prefix('$')?;
        let of = text(parameter, "type").strip_prefix("AppIntents.")?;
        let of = of.strip_prefix(wrapper)?.strip_prefix('<')?;
        Some((name, of.strip_suffix('>')?))
    }

    /// The parts of a text with `\(…)` in it.
    pub(super) fn segments(self) -> impl Iterator<Item = Self> {
        let all = list(&self.0["value"], "segments").iter();
        all.map(Constant)
    }

    /// Whether this is a text without a call around it.
    pub(super) fn is_text(self) -> bool {
        matches!(self.kind(), "RawLiteral" | "InterpolatedStringLiteral")
    }

    /// A text with nothing but literals in it, such as `"a\(1)"`.
    pub(super) fn plain_text(self) -> Option<String> {
        let words = self.literal().map(str::to_string);
        words.or_else(|| {
            let segments = self.is_text().then(|| self.segments());
            segments?.map(Self::literal).collect()
        })
    }

    /// A text, which can have `\(…)` in it with a value that the compiler knows. A parameter and the
    /// case of an enum are in it as `${name}`.
    pub(super) fn words(self) -> Result<String, Problem> {
        if let Some(text) = self.literal() {
            return Ok(text.to_string());
        }
        if self.kind() != "InterpolatedStringLiteral" {
            return wrong(NOT_A_TEXT);
        }
        let words = self.segments().map(|it| {
            let name = it.name_of_parameter().or_else(|| it.member());
            match (it.literal(), name) {
                (Some(text), _) => Ok(text.to_string()),
                (None, Some(name)) => Ok(format!("${{{name}}}")),
                (None, None) => wrong("Unsupported value for interpolated string segment"),
            }
        });
        words.collect()
    }

    pub(super) fn not_a_text<T>() -> Result<T, Problem> {
        wrong(NOT_A_TEXT)
    }

    /// The texts in a list.
    pub(super) fn texts(self, label: &str) -> Result<Value, Problem> {
        let Some(texts) = self.elements() else {
            return unsupported(format!("its {label} are not a list in the code"));
        };
        texts.map(Self::localized).collect()
    }

    /// A `LocalizedStringResource`: the key of a text, and what the code says about it.
    pub(super) fn localized(self) -> Result<Value, Problem> {
        let mut out = Map::from_iter([("alternatives".to_string(), json!([]))]);
        if self.made_type() != Some("Foundation.LocalizedStringResource") {
            out.insert("key".to_string(), json!(self.words()?));
            return Ok(Value::Object(out));
        }
        for (label, value) in self.arguments() {
            let key = match label {
                "" | "stringLiteral" => "key",
                "defaultValue" | "table" => label,
                "bundle" => {
                    value.check_bundle()?;
                    continue;
                }
                // They are for the translators, and for the app itself.
                "comment" | "locale" => continue,
                _ => return unsupported(format!("a text with the argument '{label}'")),
            };
            out.insert(key.to_string(), json!(value.words()?));
        }
        if !out.contains_key("key") {
            return wrong(NOT_A_TEXT);
        }
        Ok(Value::Object(out))
    }

    /// Only `Bundle.main` needs nothing in the description.
    fn check_bundle(self) -> Result<(), Problem> {
        if self.made_type() == Some("Foundation.Bundle") {
            return unsupported("a text from the bundle of a framework");
        }
        if self.kind() == "MemberReference" && self.member() == Some("main") {
            return Ok(());
        }
        wrong(
            "AppIntents only supports 'bundle: .main' or 'bundle: Bundle(for: SomeClass.self)' \
             where 'SomeClass' is declared in the framework that owns the strings",
        )
    }
}

const NOT_A_TEXT: &str = "'LocalizedStringResource' must be initialized with a call to its \
                          initializer or a string literal";
