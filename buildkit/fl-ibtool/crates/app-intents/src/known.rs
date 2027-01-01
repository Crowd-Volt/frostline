// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/known.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The types of a target that the description of another type names.

use std::collections::BTreeMap;

use serde_json::Value;

use super::constants::{Associated, Type};
use super::enums::{Enum, Enums};
use super::modules::Modules;
use super::unions::Unions;
use super::{Problem, Target, entities, queries, schemas};

#[derive(Debug)]
pub(super) struct Known<'a> {
    /// Also the ones of other modules.
    pub(super) enums: Enums<'a>,
    pub(super) unions: Unions<'a>,
    /// The entities and their queries, with their full names.
    pub(super) types: BTreeMap<&'a str, Type<'a>>,
    /// The intents, with their full names.
    pub(super) intents: BTreeMap<&'a str, Type<'a>>,
    /// Whether each iOS that the app runs on has names for the schemas.
    pub(super) has_names_of_schemas: bool,
    /// The descriptions of the types of other modules, with their full names.
    pub(super) others: Others<'a>,
}

#[derive(Debug)]
pub(super) struct Others<'a> {
    pub(super) enums: BTreeMap<&'a str, &'a Value>,
    pub(super) entities: BTreeMap<&'a str, &'a Value>,
    pub(super) queries: BTreeMap<&'a str, &'a Value>,
    pub(super) intents: BTreeMap<&'a str, &'a Value>,
}

/// An entity of this target or of another module.
#[derive(Debug, Clone, Copy)]
pub(super) enum Entity<'a> {
    Own(Type<'a>),
    Other(&'a Value),
}

/// The app gives the values that the user can choose.
pub(super) const OPTIONS: u8 = 1;
/// It also searches them for a text.
const SEARCH: u8 = 2;

impl<'a> Known<'a> {
    pub(super) fn new(modules: &'a Modules, target: Target<'_>) -> Self {
        let enums = modules.types("enums");
        let others = enums.iter().map(|(name, it)| (*name, Enum::other(it)));
        Self {
            enums: others.collect(),
            unions: Unions::new(),
            types: BTreeMap::new(),
            intents: BTreeMap::new(),
            has_names_of_schemas: schemas::have_names(target),
            others: Others {
                enums,
                entities: modules.types("entities"),
                queries: modules.types("queries"),
                intents: modules.types("actions"),
            },
        }
    }

    pub(super) fn entity(&self, name: &str) -> Option<Entity<'a>> {
        let own = self.types.get(name).copied().filter(|it| is_entity(*it));
        let other = || self.others.entities.get(name).copied();
        own.map(Entity::Own).or_else(|| other().map(Entity::Other))
    }

    /// Whether the description has this query, or another module or the system has it.
    pub(super) fn has_query(&self, name: &str) -> bool {
        name.starts_with("AppIntents.")
            || self.types.get(name).is_some_and(|it| is_query(*it))
            || self.others.queries.contains_key(name)
    }

    /// How a query finds the values of a parameter. The one of the system finds none.
    pub(super) fn options(&self, query: &str) -> u8 {
        match self.types.get(query) {
            Some(it) if it.conforms_to("EntityStringQuery") => SEARCH,
            Some(_) => OPTIONS,
            None => match self.others.queries.get(query) {
                Some(it) if queries::can_search(it) => SEARCH,
                Some(_) => OPTIONS,
                None => 0,
            },
        }
    }
}

impl<'a> Entity<'a> {
    pub(super) fn identifier(self) -> Result<&'a str, Problem> {
        match self {
            Self::Own(it) => it.identifier(),
            Self::Other(it) => Ok(it["typeName"].as_str().unwrap_or_default()),
        }
    }

    /// The full name of the query that finds the entity by its identifier.
    pub(super) fn default_query(self) -> Option<&'a str> {
        match self {
            Self::Own(it) => it.default_query().map(Associated::name),
            Self::Other(it) => it["defaultQueryIdentifier"].as_str(),
        }
    }

    /// Whether the code has a `@Property` with this name. The description of another module can miss
    /// one, and there was a warning for it.
    pub(super) fn has_property(self, name: &str) -> bool {
        match self {
            Self::Own(it) => entities::has_property(it, name),
            Self::Other(_) => true,
        }
    }

    /// The description of the property with this name, if it is in the one of the entity.
    pub(super) fn property(self, name: &str, known: &Known<'_>) -> Option<Value> {
        match self {
            Self::Own(it) => entities::property(it, name, known),
            Self::Other(it) => {
                let mut all = it["properties"].as_array()?.iter();
                all.find(|it| it["identifier"] == name).cloned()
            }
        }
    }
}

pub(super) fn is_entity(it: Type<'_>) -> bool {
    it.conforms_to("AppEntity") || it.conforms_to("TransientAppEntity")
}

pub(super) fn is_query(it: Type<'_>) -> bool {
    it.conforms_to("EntityQuery") || it.conforms_to("IntentValueQuery")
}
