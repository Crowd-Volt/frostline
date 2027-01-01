// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/modules.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0. Changed: what the library gives is public.
//! The App Intents of the other modules that a target uses, such as a framework or a package.

use std::collections::BTreeMap;

use serde_json::{Map, Value, json};

use super::constants::Type;
use super::{Problem, not_constant, wrong};

/// The descriptions of the other modules.
#[derive(Debug, Default)]
pub struct Modules {
    /// The code of a static library is in the app, so its description goes into the one of the app.
    pub libraries: Vec<Value>,
    /// A framework has its description in its own folder.
    pub frameworks: Vec<Value>,
}

/// The parts of a description that name types, and the key with the full name of a type.
const KINDS: [(&str, &str); 4] = [
    ("actions", "fullyQualifiedTypeName"),
    ("entities", "fullyQualifiedTypeName"),
    ("enums", "fullyQualifiedTypeName"),
    ("queries", "fullyQualifiedIdentifier"),
];

/// The descriptions of one kind of type. The enums are in a list, and the others have their
/// identifiers as keys.
fn members<'a>(description: &'a Value, kind: &str) -> impl Iterator<Item = &'a Value> {
    let all = &description[kind];
    let listed = all.as_array().into_iter().flatten();
    let named = all.as_object().into_iter().flat_map(Map::values);
    listed.chain(named)
}

impl Modules {
    /// The types of one kind in all modules, with their full names.
    pub(super) fn types(&self, kind: &str) -> BTreeMap<&str, &Value> {
        let key = KINDS.iter().find(|it| it.0 == kind).map_or("", |it| it.1);
        let all = self.libraries.iter().chain(&self.frameworks);
        let all = all.flat_map(|it| members(it, kind));
        all.filter_map(|it| Some((it[key].as_str()?, it))).collect()
    }

    /// Add the types of the libraries. With the same identifier in two libraries, Apple's tool takes
    /// the last enum and the last entity, but the first intent and the first query. The answer has
    /// the identifiers that the target has too.
    pub(super) fn add_libraries(
        &self,
        out: &mut BTreeMap<String, Value>,
        kind: &str,
        identifier: &str,
    ) -> Vec<String> {
        let own: Vec<_> = out.keys().cloned().collect();
        let all = self.libraries.iter().flat_map(|it| members(it, kind));
        let last_counts = matches!(kind, "enums" | "entities");
        let mut twice = Vec::new();
        for it in all {
            let name = it[identifier].as_str().unwrap_or_default().to_string();
            if own.contains(&name) {
                twice.push(name);
            } else if last_counts || !out.contains_key(&name) {
                out.insert(name, it.clone());
            }
        }
        twice.sort();
        twice.dedup();
        twice
    }
}

/// The content of `extract.packagedata`: the modules whose intents the system also looks for.
pub(super) fn package(it: Type<'_>) -> Result<Value, Problem> {
    let includes = it.property("includedPackages").map(|property| {
        property.read(|value| {
            let Some(all) = value.elements() else {
                return not_constant(property.name());
            };
            let names = all.map(|it| match it.mangled_type() {
                Some(name) => Ok(name),
                None => wrong("Expected a type literal, got unexpected value instead"),
            });
            names.collect::<Result<Vec<_>, _>>()
        })
    });
    let includes = includes.transpose()?.unwrap_or_default();
    Ok(json!({ "includes": includes, "version": 1 }))
}
