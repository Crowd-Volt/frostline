// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/enums.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The description of an enum that the user chooses a case of.

use std::collections::BTreeMap;

use serde_json::{Value, json};

use super::availability::availability;
use super::constants::{Constant, Type};
use super::display::{add_type_name, representation};
use super::schemas::{self, Schema};
use super::{Problem, Target, execution_targets, names, unsupported, wrong};

/// The protocols that each `AppEnum` has.
const PLAIN_PROTOCOLS: [&str; 10] = [
    "AppEnum",
    "AppUnionValueCasesProviding",
    "AppValue",
    "AssistantEnum",
    "AssistantSchemaEnum",
    "CaseDisplayRepresentable",
    "PersistentlyIdentifiable",
    "StaticDisplayRepresentable",
    "TypeDisplayRepresentable",
    "_IntentValue",
];

/// What the description of an intent needs to know about an enum.
#[derive(Debug)]
pub(super) struct Enum<'a> {
    pub(super) identifier: &'a str,
    /// The name of each case, and its value for a default. For an enum of this target, it is the
    /// `rawValue`.
    cases: Vec<(&'a str, &'a str)>,
    /// The enum is from the description of another module, which has the `rawValue` of each case and
    /// not its name.
    is_other: bool,
}

/// The enums in the description, with their full names.
pub(super) type Enums<'a> = BTreeMap<&'a str, Enum<'a>>;

impl<'a> Enum<'a> {
    /// An enum of another module, from its description. As in Apple's tool, the value of a case is
    /// its title when the `rawValue` is also the name, and else the name.
    pub(super) fn other(description: &'a Value) -> Self {
        let cases = description["cases"].as_array().into_iter().flatten();
        let cases = cases.filter_map(|it| {
            let title = &it["displayRepresentation"]["title"]["key"];
            Some((it["identifier"].as_str()?, title.as_str()?))
        });
        Self {
            identifier: description["identifier"].as_str().unwrap_or_default(),
            cases: cases.collect(),
            is_other: true,
        }
    }

    pub(super) fn position(&self, case: &str) -> Option<usize> {
        self.cases.iter().position(|it| it.0 == case)
    }

    /// The name and the value of a case such as `.small`. Another static member has none.
    pub(super) fn case<'b>(&'b self, value: Constant<'b>) -> Option<(&'b str, &'b str)> {
        let name = value.member()?;
        let known = self.cases.iter().find(|it| it.0 == name).copied();
        known.or_else(|| self.is_other.then_some((name, name)))
    }
}

/// What the system reads about an enum. When it has the cases of a union, the union has the titles in
/// the code, and it can have none.
pub(super) fn describe<'a>(
    it: Type<'a>,
    union: Option<Type<'a>>,
    target: Target<'_>,
) -> Result<(Enum<'a>, Value), Problem> {
    if let Some(other) = it.protocols().find(|it| !PLAIN_PROTOCOLS.contains(it)) {
        return unsupported(format!("the protocol {other} is not supported"));
    }
    let identifier = it.identifier()?;
    let shown = union.unwrap_or(it);
    let name = shown.property("typeDisplayRepresentation");
    let titles = shown.property("caseDisplayRepresentations");
    let schema = Schema::of(it, schemas::Kind::Enum)?;
    if union.is_none() && ((name.is_none() && schema.is_none()) || titles.is_none()) {
        return unsupported("the compiler does not say how it is displayed");
    }
    let cases: Vec<_> = it.cases().collect();
    let has_name =
        schema.is_some_and(|schema| schemas::have_names(target) || misses_case(it, schema));
    let describe_cases = |titles: BTreeMap<&str, Constant<'_>>| {
        let described = cases.iter().map(|(case, raw_value)| {
            let title = match titles.get(case) {
                Some(title) => representation(*title, case)?,
                None if union.is_some() => json!({ "title": plain_text(&names::title(case)) }),
                // The system has names for the cases of a schema. There is another message about one
                // that is not in the schema, or that is missing.
                None if has_name => json!({ "title": plain_text("") }),
                None => {
                    return wrong(
                        "Protocol 'AppEnum' requires 'caseDisplayRepresentations' to be exhaustive",
                    );
                }
            };
            Ok(json!({ "displayRepresentation": title, "identifier": raw_value }))
        });
        described.collect::<Result<Vec<_>, _>>()
    };
    let titles = match titles {
        Some(titles) => titles.read(|value| {
            let Some(entries) = value.known(titles.name())?.entries() else {
                return wrong(format!("Value of '{}' must be a dictionary", titles.name()));
            };
            let entries = entries.filter_map(|(case, title)| Some((case.member()?, title)));
            describe_cases(entries.collect())
        })?,
        None => describe_cases(BTreeMap::new())?,
    };
    let mut out = json!({
        "assistantDefinedSchemas": schema.map_or_else(|| json!([]), Schema::describe),
        "availabilityAnnotations": availability(it, target.minimum_os).0,
        "cases": titles,
        "displayTypeName": plain_text(if has_name { "" } else { identifier }),
        "effectiveBundleIdentifiers": [],
        "fullyQualifiedTypeName": it.name(),
        "identifier": identifier,
        "isSystem": false,
        "mangledTypeName": it.mangled_name(),
        "mangledTypeNameByBundleIdentifier": {},
        "systemProtocolMetadata": [],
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
    execution_targets::add(&mut out, it)?;
    Ok((
        Enum {
            identifier,
            cases,
            is_other: false,
        },
        out,
    ))
}

/// Whether a case of the schema is missing. Apple's tool does not look at the names of the others then.
fn misses_case(it: Type<'_>, schema: Schema) -> bool {
    let has_case = |name| it.cases().any(|(_, value)| value == name);
    !schema.parts().all(|part| has_case(part.name))
}

/// The cases that have no name and are not in the schema, each with its place.
pub(super) fn without_name(it: Type<'_>, schema: Schema) -> Vec<(String, String)> {
    let names = it.property("caseDisplayRepresentations");
    let Some(names) = names.filter(|_| !misses_case(it, schema)) else {
        return vec![];
    };
    let entries: Vec<_> = names.value().entries().into_iter().flatten().collect();
    let has_name = |case| entries.iter().any(|(key, _)| key.member() == Some(case));
    let cases = it.cases();
    let cases = cases.filter(|(case, value)| !has_name(case) && !schema.has_property(value));
    let messages = cases.map(|(case, _)| {
        let message = format!(
            "Case '{case}' is not defined by AppSchemaEnum '{}' and must be given a localized name \
             in 'caseDisplayRepresentations'",
            schema.name
        );
        (names.place(), message)
    });
    messages.collect()
}

fn plain_text(key: &str) -> Value {
    json!({ "alternatives": [], "key": key })
}
