// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/conformance.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The checks of the types with one of Apple's schemas. Siri cannot use a type that is not what its
//! schema needs, so Apple's tool stops then.

use std::collections::BTreeMap;
use std::fmt::{self, Display, Formatter};

use serde_json::Value;

use super::constants::{Constant, Type};
use super::modules::Modules;
use super::schema_rules::{self as rules, Finders};
use super::schemas::{Kind, Schema, have_names};
use super::system_types::SystemType;
use super::types::{self as values, OPTIONAL, Shape, ValueType, inside, split};
use super::{Target, entities, enums, protocols};

/// The errors about types that are not what their schemas need, and about two types with one schema.
pub(super) fn check(types: &[Type<'_>], modules: &Modules, target: Target<'_>) -> Vec<String> {
    let known = Types {
        own: types.iter().map(|it| (it.name(), *it)).collect(),
        others: ["entities", "enums"].map(|kind| modules.types(kind)),
    };
    let finders = Finders::new(types, modules);
    let has_names = have_names(target);
    let mut errors = Vec::new();
    let mut right = BTreeMap::new();
    for &it in types {
        for kind in [Kind::Intent, Kind::Entity, Kind::Enum] {
            // The description of the type says when there is a problem with its schema.
            let Ok(Some(schema)) = Schema::of(it, kind) else {
                continue;
            };
            let mut mistakes = parts(it, kind, schema, &known, &finders);
            mistakes.extend(rules::protocols(it, kind, schema).map(|what| (it.place(), what)));
            match kind {
                Kind::Intent => {
                    mistakes.extend(more_parameters(it, schema));
                    mistakes.extend(rules::modes(it, schema));
                }
                Kind::Enum if has_names => mistakes.extend(enums::without_name(it, schema)),
                _ => {}
            }
            if mistakes.is_empty() {
                let same: &mut Vec<_> = right.entry((kind, schema.system_name)).or_default();
                same.push(format!("'{}'", identifier(it, kind)));
            }
            mistakes.extend(result(it, schema, &known).map(|what| (it.place(), what)));
            let mistakes = mistakes.into_iter();
            errors.extend(mistakes.map(|(place, what)| format!("{place}: error: {what}")));
        }
    }
    for ((_, name), mut types) in right {
        types.sort_unstable();
        // There is another message about two types with one identifier.
        types.dedup();
        if types.len() > 1 {
            let types = protocols::in_words(&types, "and");
            errors.push(format!(
                "error: Only 1 type per app is allowed to conform to Assistant schema identifier \
                 '{name}' with version '1.0.0', but found multiple: {types}"
            ));
        }
    }
    errors
}

/// The name of the type in a message.
fn identifier(it: Type<'_>, kind: Kind) -> &str {
    let identifier = if kind == Kind::Intent {
        it.identifier_of_intent()
    } else {
        it.identifier()
    };
    // The description of the type says when there is a problem with its identifier.
    identifier.unwrap_or(it.own_name())
}

/// A mistake with its place in the code.
type Mistake = (String, String);

/// The parameters, properties or cases that the type does not have, or that have another type.
fn parts(
    it: Type<'_>,
    kind: Kind,
    schema: Schema,
    known: &Types<'_>,
    finders: &Finders<'_>,
) -> Vec<Mistake> {
    let mut mistakes = Vec::new();
    for part in schema.parts() {
        let name = part.name;
        let (what, found) = match kind {
            Kind::Intent => {
                let mut all = it.properties().filter(|it| it.wrapper().is_some());
                let found = all.find(|it| it.name() == name);
                ("parameter", found.map(|it| (it.type_name(), it.place())))
            }
            Kind::Entity => ("property", entities::type_of_property(it, name)),
            Kind::Enum => {
                // Apple's tool looks at the raw values.
                if !it.cases().any(|(_, value)| value == name) {
                    let message = format!(
                        "Type '{}' is missing case '{name}' required by AppSchemaEnum '{}'",
                        identifier(it, kind),
                        schema.name
                    );
                    mistakes.push((it.place(), message));
                }
                continue;
            }
        };
        let supported = found.as_ref().filter(|it| known.has(it.0));
        let Some((given, place)) = supported else {
            let message = format!(
                "Missing required {what} '{name}' from AppSchema{kind} '{}'",
                schema.name
            );
            mistakes.push((it.place(), message));
            if let Some((given, place)) = found {
                let message = if kind == Kind::Entity {
                    format!(
                        "Property '{name}' of type '{given}' is not a type supported by App Intents"
                    )
                } else {
                    format!("Unable to determine value type for type '{given}'")
                };
                mistakes.push((place, message));
            }
            continue;
        };
        if kind == Kind::Entity {
            let message = rules::spotlight_key(it, schema, part);
            mistakes.extend(message.map(|it| (place.clone(), it)));
        }
        let Some(wanted) = part.of else {
            continue;
        };
        let mut wrong = |must: &str| {
            let message = format!(
                "AppSchema{kind} '{}' requires type of {what} '{name}' to be {must}",
                schema.name
            );
            mistakes.push((place.clone(), message));
        };
        let value = inside(given, OPTIONAL);
        match (value, wanted.strip_suffix('?')) {
            (Some(_), None) => wrong("non-optional"),
            (None, Some(_)) => wrong("optional"),
            _ => {}
        }
        let wanted = Wanted::parse(wanted.trim_end_matches('?'));
        let value = value.unwrap_or(given);
        if let Err(must) = known.fits(value, &wanted) {
            wrong(&must);
            continue;
        }
        if kind == Kind::Entity {
            continue;
        }
        let mut add = |message| mistakes.push((place.clone(), message));
        let parameter = it.properties().find(|it| it.name() == name);
        parameter
            .and_then(|it| rules::files(it, part))
            .map(&mut add);
        cannot_be_found(value, schema, known, finders).for_each(&mut add);
    }
    mistakes
}

/// The messages about the entities in the type of a parameter that Siri cannot find.
fn cannot_be_found<'a>(
    value: &'a str,
    schema: Schema,
    known: &'a Types<'_>,
    finders: &'a Finders<'_>,
) -> impl Iterator<Item = String> + 'a {
    let (_, member) = split(value);
    let cases = known.cases(member);
    let case = if cases.is_some() {
        "@UnionValue case "
    } else {
        ""
    };
    let itself = cases.is_none().then_some(member);
    // Apple's tool does not look into a list in a union.
    let all = cases.into_iter().flatten().chain(itself);
    all.filter_map(move |one| {
        let ways = finders.problem(one)?;
        let one = known.name(one);
        Some(format!(
            "AppSchemaIntent '{}' requires {case}'{one}' {ways}",
            schema.name
        ))
    })
}

/// Siri does not know the parameters that are not in the schema, so it cannot give them a value.
fn more_parameters(it: Type<'_>, schema: Schema) -> impl Iterator<Item = Mistake> {
    let all = it.properties().filter(move |it| {
        it.wrapper()
            .is_some_and(|it| it.name() == "IntentParameter")
            && !schema.has_property(it.name())
            && inside(it.type_name(), OPTIONAL).is_none()
    });
    all.map(move |it| {
        let message = format!(
            "Intent parameters not defined by AppSchemaIntent '{}' must be optional",
            schema.name
        );
        (it.place(), message)
    })
}

/// The message about what an intent gives back.
fn result(it: Type<'_>, schema: Schema, known: &Types<'_>) -> Option<String> {
    let wanted = Wanted::parse(schema.result?);
    let given = it.associated("PerformResult")?;
    let must = match given.value_of_result() {
        Some(given) => {
            let value = inside(given, OPTIONAL).unwrap_or(given);
            let must = known.fits(value, &wanted).err()?;
            match &wanted {
                // Apple's tool only names the list then, and not for a parameter.
                Wanted::Many(shape @ Shape::List, member)
                    if matches!(**member, Wanted::Union(_)) && split(value).0 == *shape =>
                {
                    format!("an array of {must}")
                }
                _ => must,
            }
        }
        None => wanted.to_string(),
    };
    Some(format!(
        "AppSchemaIntent '{}' requires that 'perform()' must return {must}",
        schema.name
    ))
}

/// The types of the target and of its modules, with their full names.
struct Types<'a> {
    own: BTreeMap<&'a str, Type<'a>>,
    others: [BTreeMap<&'a str, &'a Value>; 2],
}

impl Types<'_> {
    /// Whether App Intents know the type of a value. They do not know a union of another module.
    fn has(&self, name: &str) -> bool {
        let name = ValueType::name_of_member(name);
        self.own.contains_key(name)
            || self.others.iter().any(|all| all.contains_key(name))
            || values::Kind::of_the_system(name).is_some()
    }

    /// What the type must be when it is not what the schema needs.
    fn fits(&self, given: &str, wanted: &Wanted<'_>) -> Result<(), String> {
        let is_right = match wanted {
            Wanted::Many(shape, wanted) => {
                let (given_shape, member) = split(given);
                if given_shape == *shape {
                    return self.fits(member, wanted);
                }
                false
            }
            Wanted::Union(all) => match self.cases(given) {
                Some(mut cases) => {
                    let wrong = cases.find(|it| all.iter().all(|one| self.fits(it, one).is_err()));
                    if let Some(wrong) = wrong {
                        let wrong = self.name(wrong);
                        return Err(format!("{wanted}, but one case has type {wrong}"));
                    }
                    true
                }
                None => false,
            },
            Wanted::Schema(name) => self.schema(given) == Some(name),
            Wanted::Other(name) => {
                let given = self.name(given);
                given == *name || NEAR.contains(&(name, &given))
            }
        };
        is_right.then_some(()).ok_or_else(|| wanted.to_string())
    }

    /// The types of the cases of a union.
    fn cases(&self, name: &str) -> Option<impl Iterator<Item = &str>> {
        let union = self.own.get(name)?.property("allIntentValueTypes")?;
        let types = union.value().elements()?.map(Constant::type_name);
        Some(types.map(|it| inside(it, OPTIONAL).unwrap_or(it)))
    }

    /// The name of the schema of an entity or an enum.
    fn schema(&self, name: &str) -> Option<&str> {
        if let Some(it) = self.own.get(name) {
            let mut kinds = [Kind::Entity, Kind::Enum].into_iter();
            return kinds.find_map(|kind| Some(Schema::of(*it, kind).ok()??.name));
        }
        let other = self.others.iter().find_map(|all| all.get(name))?;
        other["assistantDefinedSchemas"][0]["publicIdentifier"].as_str()
    }

    /// How a message of Apple's tool names a type.
    fn name(&self, name: &str) -> String {
        match (split(name), self.own.get(name)) {
            ((Shape::List, member), _) => format!("an array of {}", self.name(member)),
            ((Shape::Set, member), _) => format!("a set of {}", self.name(member)),
            (_, Some(own)) => identifier(*own, Kind::Entity).into(),
            _ => SystemType::name(name),
        }
    }
}

/// The types that Apple's tool takes for another one.
const NEAR: [(&str, &str); 3] = [
    ("AttributedString", "String"),
    ("Codable<Swift.Duration>", "Duration"),
    ("GeoToolbox.PlaceDescriptorEntity", "CLPlacemark"),
];

/// The type that a schema needs, from the table.
enum Wanted<'a> {
    /// `[photos.asset]` or `Set<String>`.
    Many(Shape, Box<Self>),
    /// `Person|String`.
    Union(Vec<Self>),
    /// An entity or an enum with this schema, such as `photos.asset`.
    Schema(&'a str),
    Other(&'a str),
}

impl<'a> Wanted<'a> {
    fn parse(text: &'a str) -> Self {
        let mut open = 0;
        let parts = text.split(|it| {
            match it {
                '[' => open += 1,
                ']' => open -= 1,
                _ => {}
            }
            it == '|' && open == 0
        });
        let parts: Vec<_> = parts.collect();
        if parts.len() > 1 {
            return Self::Union(parts.into_iter().map(Self::parse).collect());
        }
        let many = |shape, member| Self::Many(shape, Box::new(Self::parse(member)));
        if let Some(member) = text.strip_prefix('[').and_then(|it| it.strip_suffix(']')) {
            many(Shape::List, member)
        } else if let Some(member) = inside(text, "Set<") {
            many(Shape::Set, member)
        } else if text.starts_with(char::is_lowercase) {
            Self::Schema(text)
        } else {
            Self::Other(text)
        }
    }
}

/// The words of Apple's messages.
impl Display for Wanted<'_> {
    fn fmt(&self, f: &mut Formatter<'_>) -> fmt::Result {
        match self {
            Self::Many(Shape::Set, member) => write!(f, "a set of {member}"),
            Self::Many(_, member) => write!(f, "an array of {member}"),
            Self::Union(all) => {
                let all: Vec<_> = all.iter().map(Self::to_string).collect();
                let all = protocols::in_words(&all, "or");
                write!(f, "a @UnionValue with cases limited to the types {all}")
            }
            Self::Schema(name) => {
                let kind = if Schema::find(Kind::Entity, name).is_some() {
                    Kind::Entity
                } else {
                    Kind::Enum
                };
                write!(f, "@App{kind}(schema: .{name})")
            }
            Self::Other(name) => f.write_str(name),
        }
    }
}
