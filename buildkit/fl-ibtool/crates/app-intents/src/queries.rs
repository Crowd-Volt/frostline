// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/queries.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The description of a query, which finds the entities of one type.

use std::collections::BTreeSet;

use serde_json::{Value, json};

use super::availability::availability;
use super::constants::{Associated, Constant, Type};
use super::display::description;
use super::known::{Entity, Known};
use super::system_types::SystemType;
use super::types::{OPTIONAL, ValueType, inside};
use super::{Problem, Target, execution_targets, not_generic, protocols, unsupported, wrong};

/// The protocols that add nothing to the description.
const PLAIN_PROTOCOLS: [&str; 4] = [
    "DynamicOptionsProvider",
    "PersistentlyIdentifiable",
    "UniqueAppEntityQuery",
    "_SupportsAppDependencies",
];

/// What a query can do more, with its bit in the description.
const CAPABILITIES: [(&str, u16); 6] = [
    ("EnumerableEntityQuery", 1),
    // Apple's tool writes two bits for it.
    ("EntityQuery", 2 + 64),
    ("EntityStringQuery", 4),
    ("EntityPropertyQuery", 8),
    ("IntentValueQuery", 32),
    ("IndexedEntityQuery", 256),
];

/// Whether the query with this description, of another module, searches for a text.
pub(super) fn can_search(description: &Value) -> bool {
    let bits = description["capabilities"].as_u64().unwrap_or_default();
    let mut all = CAPABILITIES.iter();
    all.any(|(name, bit)| *name == "EntityStringQuery" && bits & u64::from(*bit) != 0)
}

/// The comparisons of a property, each at the place of its number.
const COMPARATORS: [&str; 10] = [
    "EqualTo",
    "NotEqualTo",
    "GreaterThan",
    "GreaterThanOrEqualTo",
    "LessThan",
    "LessThanOrEqualTo",
    "Contains",
    "HasPrefix",
    "HasSuffix",
    "IsBetween",
];

/// What the system reads about a query.
pub(super) fn describe(
    it: Type<'_>,
    target: Target<'_>,
    known: &Known<'_>,
) -> Result<Value, Problem> {
    not_generic(it)?;
    let is_known =
        |name: &str| PLAIN_PROTOCOLS.contains(&name) || CAPABILITIES.iter().any(|it| it.0 == name);
    if let Some(other) = it.protocols().find(|it| !is_known(it)) {
        return unsupported(format!("the protocol {other} is not supported"));
    }
    let found = it.associated("Entity");
    let Some(found) = found.or_else(|| it.associated("ResultValue")) else {
        return unsupported("the compiler does not say what it finds");
    };
    let result = ValueType::of(found.name(), known)?;
    let is_from_value = it.conforms_to("IntentValueQuery");
    let found = inside(found.name(), OPTIONAL).unwrap_or(found.name());
    let entity = known.entity(found);
    let entity_type = entity.map_or(Ok(""), Entity::identifier)?;
    let capabilities = CAPABILITIES.iter().filter(|(name, _)| it.conforms_to(name));
    // An entity with a query that also takes a value says so itself.
    let is_default = !is_from_value && entity.and_then(Entity::default_query) == Some(it.name());
    let identifier = it.identifier()?;
    let mut out = json!({
        "availabilityAnnotations": availability(it, target.minimum_os).0,
        "capabilities": capabilities.fold(0, |all, (_, bit)| all | bit),
        "defaultQueryForEntity": is_default,
        "effectiveBundleIdentifiers": [],
        "entityType": entity_type,
        "fullyQualifiedIdentifier": it.name(),
        "identifier": identifier,
        "mangledTypeName": it.mangled_name(),
        "mangledTypeNameByBundleIdentifier": {},
        "parameters": [],
        "queryType": identifier,
        "resultValueType": result.describe(),
        "sortingOptions": [],
        "visibilityMetadata": { "assistantOnly": false, "isDiscoverable": true },
    });
    execution_targets::add(&mut out, it)?;
    if let Some(text) = description(it, "findIntentDescription")? {
        out["descriptionMetadata"] = text;
    }
    if let Some(input) = it.associated("Input") {
        out["inputValueType"] = ValueType::of(input.name(), known)?.describe();
    }
    if let Some(entity) = entity
        && it.conforms_to("EntityPropertyQuery")
        && !is_from_value
    {
        if let Some(property) = it.property("properties") {
            out["parameters"] = property.read(|value| parameters(value, entity, known))?;
        }
        if let Some(property) = it.property("sortingOptions") {
            out["sortingOptions"] =
                property.read(|value| sorting(value, entity, entity_type, known))?;
        }
    }
    Ok(out)
}

/// The kinds of data from which the system makes an entity with this query, such as a text from
/// another app. `None` when the query does not take a value.
pub(super) fn importable_types(it: Type<'_>) -> Option<Value> {
    let input = it.associated("Input")?.name();
    let input = ValueType::name_of_member(input);
    let types: &[&str] = match input {
        "Swift.String" => &["public.utf8-plain-text"],
        "Foundation.URL" => &["public.url"],
        "Foundation.AttributedString" => &[
            "com.apple.flat-rtfd",
            "public.rtf",
            "public.html",
            "public.utf8-plain-text",
        ],
        "AppIntents.IntentPerson" => &["com.apple.appintents.IntentPerson"],
        _ => &[],
    };
    let of_the_system = SystemType::of(input).and_then(SystemType::content_type);
    let types = types.iter().map(ToString::to_string).chain(of_the_system);
    let types: Vec<_> = types.map(|it| json!({ "contentType": it })).collect();
    Some(json!({ "exportableTypes": [], "importableTypes": types }))
}

/// The errors about the query that finds what the camera sees. The user opens what it finds, so there
/// must be an `OpenIntent` for each type.
pub(super) fn check_visual_search(known: &Known<'_>) -> Vec<String> {
    let own = known.intents.values().filter_map(|it| {
        let target = it
            .associated("Value")
            .filter(|_| it.conforms_to("OpenIntent"));
        ValueType::of(target?.name(), known)
            .ok()?
            .identifiers(known)
    });
    let others = known.others.intents.values();
    let others = others.filter_map(|it| protocols::opened_type(it));
    let openable: BTreeSet<_> = own.flatten().chain(others).collect();
    let all = known.types.values().filter(|it| {
        let input = it.associated("Input").map_or("", Associated::name);
        let input = inside(input, OPTIONAL).unwrap_or(input);
        input == "VisualIntelligence.SemanticContentDescriptor"
    });
    let mut all: Vec<_> = all.collect();
    all.sort_by_key(|it| it.name().to_lowercase());
    let mut errors = Vec::new();
    for (index, it) in all.into_iter().enumerate() {
        let mut wrong = |what: String| errors.push(format!("{}: error: {what}", it.place()));
        if index > 0 {
            wrong(format!(
                "IntentValueQuery type '{}' with associated 'Input' type \
                 'SemanticContentDescriptor' must be unique",
                it.name()
            ));
            continue;
        }
        let found = it.associated("ResultValue").map_or("", Associated::name);
        // The description of the query says when a type is not supported.
        let Ok(found) = ValueType::of(found, known) else {
            continue;
        };
        let Some(types) = found.identifiers(known) else {
            wrong(format!(
                "IntentValueQuery '{}' with 'SemanticContentDescriptor' input has a result type \
                 that is not an openable 'AppEnum', 'AppEntity', or 'UnionValue' of enums and \
                 entities",
                it.name()
            ));
            continue;
        };
        for name in types.into_iter().filter(|it| !openable.contains(it)) {
            wrong(format!(
                "IntentValueQuery '{}' with SemanticContentDescriptor input has a result type \
                 '{name}' that is not openable; 'AppEnum', 'AppEntity', or 'UnionValue' of enums \
                 and entities returned by visual search queries must be associated with an \
                 OpenIntent",
                it.name()
            ));
        }
    }
    errors
}

/// What is in the braces of a call such as `QueryProperties { … }`. The compiler writes nothing for
/// empty ones.
fn in_braces(value: Constant<'_>) -> Result<Vec<Constant<'_>>, Problem> {
    let mut arguments = value.arguments();
    let members = arguments.find_map(|(_, it)| it.members());
    members.into_iter().flatten().collect()
}

/// The name of the property in `\.$text`.
fn property_name(value: Constant<'_>) -> Result<&str, Problem> {
    let mut arguments = value.arguments();
    match arguments.find_map(|(_, it)| it.path_to("EntityProperty")) {
        Some((name, _)) => Ok(name),
        None => unsupported("a property of another entity in it is not supported"),
    }
}

/// `QueryProperties { Property(\.$text) { EqualToComparator { … } } }`.
fn parameters(
    value: Constant<'_>,
    entity: Entity<'_>,
    known: &Known<'_>,
) -> Result<Value, Problem> {
    let mut out = Vec::new();
    let all = in_braces(value)?;
    if all.is_empty() {
        return wrong("Invalid builder syntax for query properties definition");
    }
    for one in all {
        let name = property_name(one)?;
        let comparators = in_braces(one)?;
        if comparators.is_empty() {
            return wrong("Expected nested comparators with 'Property' declaration");
        }
        if !entity.has_property(name) {
            return wrong(format!(
                "Entity '{}' does not contain a property named '{name}', ensure that the property \
                 has an `@Property` property wrapper",
                entity.identifier()?
            ));
        }
        // The warning of the entity names a property that is not in the description.
        let Some(property) = entity.property(name, known) else {
            continue;
        };
        let Some(title) = property.get("title") else {
            return wrong(format!(
                "Property at KeyPath '${name}' has no extractable localized title"
            ));
        };
        let comparators = comparators.into_iter().map(|it| {
            let made = it.made_type().unwrap_or_default();
            let name = made.split('<').next().unwrap_or_default();
            let name = name.strip_prefix("AppIntents.");
            let name = name.and_then(|it| it.strip_suffix("Comparator"));
            let Some(number) = COMPARATORS.iter().position(|it| Some(*it) == name) else {
                return unsupported("a comparator in it is not supported");
            };
            Ok(json!({
                "comparatorTypeValue": number,
                "resolvableInputTypes": [],
                "valueType": property["valueType"],
            }))
        });
        out.push(json!({
            "comparators": comparators.collect::<Result<Vec<_>, _>>()?,
            "localizedTitle": title,
            "propertyIdentifier": name,
        }));
    }
    Ok(json!(out))
}

/// `SortingOptions { SortableBy(\.$text) }`.
fn sorting(
    value: Constant<'_>,
    entity: Entity<'_>,
    entity_type: &str,
    known: &Known<'_>,
) -> Result<Value, Problem> {
    if value.made_type().is_none() {
        return wrong("Invalid builder syntax for query 'sortingOptions' definition");
    }
    let names = in_braces(value)?.into_iter().map(property_name);
    let names = names.collect::<Result<Vec<_>, _>>()?;
    let names = names
        .into_iter()
        .filter(|name| entity.property(name, known).is_some());
    Ok(names
        .map(|name| {
            json!({
                "entityType": entity_type,
                "propertyIdentifier": name,
                "title": { "alternatives": [], "key": "" },
            })
        })
        .collect())
}
