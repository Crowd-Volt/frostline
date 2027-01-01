// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/schema_rules.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The rules of Apple's schemas that are not about the type of a value. Each function gives the
//! messages of Apple's tool.

use std::collections::BTreeMap;

use serde_json::Value;

use super::constants::{Associated, Property, Type};
use super::known::{is_entity, is_query};
use super::modules::Modules;
use super::schemas::{Kind, Part, Schema};
use super::types::{OPTIONAL, inside};
use super::{content_types, entities, intents, queries};

/// The protocols that the schema needs. The new macros add them, and the ones from before iOS 27 do
/// not.
pub(super) fn protocols(it: Type<'_>, kind: Kind, schema: Schema) -> impl Iterator<Item = String> {
    let missing = schema.protocols().filter(move |name| !it.conforms_to(name));
    missing.map(move |name| {
        let does_not_conform = if kind == Kind::Intent {
            "Intent does not conform to SystemIntent"
        } else {
            "Entity does not conform to system entity protocol"
        };
        format!(
            "{does_not_conform} 'AppIntents.{name}' required by AppSchema{kind} '{}'",
            schema.name
        )
    })
}

/// Only the app can start the assistant.
pub(super) fn modes(it: Type<'_>, schema: Schema) -> Option<(String, String)> {
    if schema.name != "assistant.activate" {
        return None;
    }
    let modes = it.property("supportedModes");
    let is_right = match modes {
        // The description of the intent says when there is a problem with the value.
        Some(modes) => modes
            .read(intents::modes)
            .map_or(true, |it| it == intents::FOREGROUND),
        None => false,
    };
    let message = format!(
        "AppSchemaIntent '{}' requires 'supportedModes = .foreground'",
        schema.name
    );
    let place = modes.map_or_else(|| it.place(), Property::place);
    (!is_right).then_some((place, message))
}

/// Spotlight finds a property of a schema by one attribute. The code can only give the same one.
pub(super) fn spotlight_key(it: Type<'_>, schema: Schema, part: Part) -> Option<String> {
    let wanted = schema.spotlight_key(part.name)?;
    let given = entities::spotlight_key(it, part.name)?;
    (given != wanted).then(|| {
        format!(
            "AppSchemaEntity '{}' property '{}' requires an indexing key '\\.{wanted}'",
            schema.name, part.name
        )
    })
}

/// A parameter for files takes some that the schema is about.
pub(super) fn files(parameter: Property<'_>, part: Part) -> Option<String> {
    if part.files.is_empty() {
        return None;
    }
    let mut kinds: Vec<_> = part.files.split(',').collect();
    kinds.sort_unstable();
    let arguments = parameter.wrapper().into_iter();
    let mut given =
        arguments
            .flat_map(|it| it.arguments())
            .flat_map(|(label, value)| match label {
                // The description of the parameter says when there is a problem with a value.
                "supportedContentTypes" => content_types::identifiers(value).unwrap_or_default(),
                "supportedTypeIdentifiers" => {
                    let all = value.elements().into_iter().flatten();
                    all.filter_map(|it| it.literal()).collect()
                }
                _ => vec![],
            });
    // Without a line in the table, nobody knows here what the type is.
    if given.any(|it| content_types::is_one_of(it, &kinds) != Some(false)) {
        return None;
    }
    let kinds: Vec<_> = kinds.iter().map(|it| format!("'public.{it}'")).collect();
    Some(format!(
        "The 'supportedTypeIdentifiers' argument of parameter '{}' must specify at least one UTType \
         subtype of the following supertypes: {}",
        part.name,
        kinds.join(", ")
    ))
}

/// The ways in which Siri finds an entity by the words of the user.
#[derive(Debug)]
pub(super) struct Finders<'a> {
    own: BTreeMap<&'a str, Type<'a>>,
    /// The entities and the queries of other modules.
    entities: BTreeMap<&'a str, &'a Value>,
    queries: BTreeMap<&'a str, &'a Value>,
}

/// The protocols of an entity that Siri can find, and their names in a description.
const FINDABLE: [(&str, &str); 2] = [
    ("IndexedEntity", "com.apple.appintents.entity.Indexed"),
    (
        "UniqueAppEntity",
        "com.apple.appintents.entity.SingleEntity",
    ),
];

impl<'a> Finders<'a> {
    pub(super) fn new(types: &[Type<'a>], modules: &'a Modules) -> Self {
        let own = types.iter().filter(|it| is_entity(**it) || is_query(**it));
        Self {
            own: own.map(|it| (it.name(), *it)).collect(),
            entities: modules.types("entities"),
            queries: modules.types("queries"),
        }
    }

    /// The rest of a message about an entity that Siri cannot find. An enum has no such rule.
    pub(super) fn problem(&self, name: &str) -> Option<&'static str> {
        const WAYS: &str = "to conform to 'IndexedEntity', 'UniqueAppEntity', \
                            'TransientAppEntity', provide a default 'EntityStringQuery', or provide \
                            an 'IntentValueQuery'";
        let (is_findable, query, identifier) = match (self.own.get(name), self.entities.get(name)) {
            (Some(it), _) => (
                it.conforms_to("TransientAppEntity")
                    || FINDABLE.iter().any(|(name, _)| it.conforms_to(name)),
                it.default_query().map(Associated::name),
                None,
            ),
            (None, Some(it)) => {
                let protocols = it["systemProtocolMetadata"].as_array();
                let mut protocols = protocols.into_iter().flatten();
                let has_protocol =
                    protocols.any(|one| FINDABLE.iter().any(|(_, name)| one == name));
                (
                    it["transient"] == true || has_protocol,
                    it["defaultQueryIdentifier"].as_str(),
                    it["typeName"].as_str(),
                )
            }
            (None, None) => return None,
        };
        let mut own = self.own.values();
        let mut others = self.queries.values();
        let can_be_found = is_findable
            || query.is_some_and(|it| self.can_search(it))
            || own.any(|it| {
                let found = it.associated("ResultValue").map_or("", Associated::name);
                it.conforms_to("IntentValueQuery")
                    && inside(found, OPTIONAL).unwrap_or(found) == name
            })
            || others.any(|it| {
                let found = &it["resultValueType"]["entity"]["wrapper"]["typeName"];
                it["inputValueType"].is_object() && found.as_str() == identifier
            });
        (!can_be_found).then_some(WAYS)
    }

    fn can_search(&self, query: &str) -> bool {
        match self.own.get(query) {
            Some(it) => it.conforms_to("EntityStringQuery"),
            None => self
                .queries
                .get(query)
                .is_some_and(|it| queries::can_search(it)),
        }
    }
}
