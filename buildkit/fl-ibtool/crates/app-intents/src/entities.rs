// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/entities.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The description of an entity: a thing in the app, such as a note, that an intent works with.

use serde_json::{Value, json};

use super::availability::availability;
use super::constants::{Associated, Constant, Property, Type};
use super::display::add_type_name;
use super::known::Known;
use super::schemas::{self, Schema};
use super::types::ValueType;
use super::{
    Problem, Target, content_types, execution_targets, names, not_generic, queries, unsupported,
    wrong,
};

/// The protocols that add nothing to the description.
const PLAIN_PROTOCOLS: [&str; 10] = [
    "AppEntity",
    "AppValue",
    "AssistantSchemaEntity",
    "CustomURLRepresentationParameterConvertible",
    "DisplayRepresentable",
    "InstanceDisplayRepresentable",
    "PersistentlyIdentifiable",
    "TransientAppEntity",
    "TypeDisplayRepresentable",
    "_IntentValue",
];

/// The protocols that the description names, in its order.
const SYSTEM_PROTOCOLS: [(&str, &str); 5] = [
    ("AssistantEntity", "AssistantEntity"),
    ("UniqueAppEntity", "SingleEntity"),
    ("FileEntity", "PersistentFileIdentifiable"),
    ("URLRepresentableEntity", "URLRepresentable"),
    ("IndexedEntity", "Indexed"),
];

/// What the system reads about an entity, and why a property is not in it.
pub(super) fn describe(
    it: Type<'_>,
    target: Target<'_>,
    known: &Known<'_>,
) -> Result<(Value, Vec<Problem>), Problem> {
    not_generic(it)?;
    let is_known = |name: &str| {
        PLAIN_PROTOCOLS.contains(&name) || SYSTEM_PROTOCOLS.iter().any(|it| it.0 == name)
    };
    if let Some(other) = it.protocols().find(|it| !is_known(it)) {
        return unsupported(format!("the protocol {other} is not supported"));
    }
    let schema = Schema::of(it, schemas::Kind::Entity)?;
    let name = it.property("typeDisplayRepresentation");
    if name.is_none() && schema.is_none() {
        return unsupported("the compiler does not say how it is displayed");
    }
    let mut described = Vec::new();
    let mut left_out = Vec::new();
    for property in properties(it) {
        match describe_property(it, property, schema, known) {
            Ok(value) => described.push(value),
            Err(problem) if problem.is_error => return Err(problem),
            Err(problem) => left_out.push(problem),
        }
    }
    let file_types = match it.property("supportedContentTypes") {
        Some(property) if it.conforms_to("FileEntity") => {
            Some(property.read(content_types::describe)?)
        }
        _ => None,
    };
    let system_protocols = |file_types: Option<&Value>| -> Value {
        let all = SYSTEM_PROTOCOLS
            .iter()
            .filter(|(name, _)| it.conforms_to(name));
        all.flat_map(|(protocol, name)| {
            let details = match file_types {
                Some(types) if *protocol == "FileEntity" => json!({
                    "persistentFileIdentifiableEntity": { "supportedContentTypes": types },
                }),
                _ => json!({ "empty": {} }),
            };
            let name = format!("com.apple.appintents.entity.{name}");
            [json!(name), details]
        })
        .collect()
    };
    let identifier = it.identifier()?;
    let has_name = schema.is_some() && known.has_names_of_schemas;
    let mut out = json!({
        "assistantDefinedSchemas": schema.map_or_else(|| json!([]), Schema::describe),
        "availabilityAnnotations": availability(it, target.minimum_os).0,
        "displayTypeName": { "alternatives": [], "key": if has_name { "" } else { identifier } },
        "effectiveBundleIdentifiers": [],
        "entitySyncMetadata": { "entitySyncType": 0 },
        "fullyQualifiedTypeName": it.name(),
        "mangledTypeName": it.mangled_name(),
        "mangledTypeNameByBundleIdentifier": {},
        "properties": described,
        "requiredCapabilities": [],
        "systemProtocolMetadata": system_protocols(None),
        "systemProtocolMetadataV2": system_protocols(file_types.as_ref()),
        "transient": it.conforms_to("TransientAppEntity"),
        "typeName": identifier,
        "typeSpecificMetadata": [],
        "visibilityMetadata": {
            "assistantOnly": schemas::is_assistant_only(it, schema)?,
            "isDiscoverable": true,
        },
    });
    if let Some(name) = name {
        // The name of the schema counts then, but the code must still be right.
        let shown = if has_name { &mut json!({}) } else { &mut out };
        name.read(|value| add_type_name(shown, value))?;
    }
    if let Some(query) = default_query(it, known)? {
        out["defaultQueryIdentifier"] = json!(query);
        if let Some(query) = known.types.get(query) {
            if let Some(types) = queries::importable_types(*query) {
                out["transferableContentTypes"] = types;
            }
            // A mistake there is in the errors of the query.
            let _ = execution_targets::add(&mut out, *query);
        }
    }
    execution_targets::add(&mut out, it)?;
    Ok((out, left_out))
}

/// The full name of the query that finds an entity by its identifier.
fn default_query<'a>(it: Type<'a>, known: &Known<'_>) -> Result<Option<&'a str>, Problem> {
    if let Some(property) = it.property("defaultQuery") {
        property.read(query)?;
    }
    match it.default_query().map(Associated::name) {
        Some(query) if !known.has_query(query) => {
            unsupported(format!("the query {query} is not supported"))
        }
        query => Ok(query),
    }
}

/// The type of a query that the code makes.
pub(super) fn query(value: Constant<'_>) -> Result<&str, Problem> {
    value.made_type().map_or_else(
        || wrong("'query' must be initialized with a type conforming to 'AppQuery'"),
        Ok,
    )
}

/// The storage of each `@Property`, `@ComputedProperty` and `@DeferredProperty`. Only it has a value
/// for all of them.
fn properties(it: Type<'_>) -> impl Iterator<Item = Property<'_>> {
    it.properties().filter(|it| {
        it.name().starts_with('_') && it.type_name().starts_with("AppIntents.EntityProperty<")
    })
}

fn name_of(property: Property<'_>) -> &str {
    let name = property.name();
    name.strip_prefix('_').unwrap_or(name)
}

/// Whether the entity has a `@Property` with this name.
pub(super) fn has_property(it: Type<'_>, name: &str) -> bool {
    properties(it).any(|it| name_of(it) == name)
}

/// The type of the `@Property` with this name, and its place in the code.
pub(super) fn type_of_property<'a>(it: Type<'a>, name: &str) -> Option<(&'a str, String)> {
    let property = properties(it).find(|it| name_of(*it) == name)?;
    Some((type_of(property), place(it, property)))
}

/// The attribute that the code gives the `@Property` with this name, for Spotlight.
pub(super) fn spotlight_key<'a>(it: Type<'a>, name: &str) -> Option<&'a str> {
    let property = properties(it).find(|it| name_of(*it) == name)?;
    let mut arguments = property.value().arguments();
    let (_, key) = arguments.find(|it| it.0 == "indexingKey")?;
    Some(key.path())
}

fn type_of(property: Property<'_>) -> &str {
    let of = property
        .type_name()
        .strip_prefix("AppIntents.EntityProperty<");
    of.and_then(|it| it.strip_suffix('>')).unwrap_or_default()
}

/// The description of the property with this name, if it is in the one of the entity.
pub(super) fn property(it: Type<'_>, name: &str, known: &Known<'_>) -> Option<Value> {
    let property = properties(it).find(|it| name_of(*it) == name)?;
    let schema = Schema::of(it, schemas::Kind::Entity).ok()?;
    describe_property(it, property, schema, known).ok()
}

/// The place of a property in the code. The storage of a `@ComputedProperty` is in the code that its
/// macro makes.
fn place(it: Type<'_>, storage: Property<'_>) -> String {
    let property = it.properties().find(|it| it.name() == name_of(storage));
    property.unwrap_or(storage).place()
}

fn describe_property(
    it: Type<'_>,
    property: Property<'_>,
    schema: Option<Schema>,
    known: &Known<'_>,
) -> Result<Value, Problem> {
    let name = name_of(property);
    let described = property.read(|value| {
        let of = ValueType::of(type_of(property), known)?;
        let mut out = json!({
            "capabilities": if value.has_argument("asyncGetter") { 2 } else { 0 },
            "identifier": name,
            "isOptional": of.is_optional,
            "valueType": of.describe(),
        });
        let title = match schema {
            None => Some(names::title(name)),
            Some(schema) => {
                let has_name = known.has_names_of_schemas && schema.has_property(name);
                has_name.then(String::new)
            }
        };
        if let Some(title) = title {
            out["title"] = json!({ "alternatives": [], "key": title });
        }
        if let Some(key) = schema.and_then(|it| it.spotlight_key(name)) {
            out["spotlightAttributeKey"] = json!(key);
        }
        // Apple's tool does not take the title of a property with a getter then.
        let has_getter = value.has_argument("getter") || value.has_argument("asyncGetter");
        let is_without_title = schema.is_some() && has_getter;
        for (label, value) in value.arguments() {
            match label {
                "title" if is_without_title => {}
                "title" => out["title"] = value.localized()?,
                "indexingKey" => out["spotlightAttributeKey"] = json!(value.path()),
                "customIndexingKey" => {
                    let name = value.arguments().find(|it| it.0 == "keyName");
                    let Some(name) = name.and_then(|it| it.1.literal()) else {
                        return unsupported("this customIndexingKey is not supported");
                    };
                    out["spotlightCustomAttributeKey"] = json!(name);
                }
                // The system uses the name of the property.
                "identifier" | "getter" => {}
                _ => return unsupported(format!("the argument '{label}' is not supported")),
            }
        }
        Ok(out)
    });
    described.map_err(|problem| Problem {
        place: Some(place(it, property)),
        ..problem
    })
}
