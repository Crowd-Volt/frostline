// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0. Changed: it is a library of its own here, without its tests.
//! The description of App Intents, `Metadata.appintents`, from which Siri, Shortcuts and Spotlight
//! know what an app can do.
//!
//! The Swift compiler writes the values of each intent that are fixed in the code into
//! `.swiftconstvalues` files. This makes the description of them, with the content that Apple's
//! `appintentsmetadataprocessor` gives it. What is not supported here is left out with a warning.

mod addresses;
mod availability;
mod conformance;
mod constants;
mod content_types;
mod defaults;
mod display;
mod entities;
mod enums;
mod execution_targets;
mod intents;
mod known;
mod measurements;
mod modules;
mod names;
mod phrases;
mod protocols;
mod queries;
mod schema_rules;
mod schemas;
mod shortcuts;
mod summary;
mod system_types;
mod types;
mod unions;

use std::collections::BTreeMap;

use serde_json::{Map, Value, json};

use constants::Type;
use known::{Known, is_entity, is_query};
pub use modules::Modules;
pub use phrases::{Translation, check_translations};
use protocols::OpenIntents;
pub use schemas::read_old_schemas;

/// What the build says about the target of the intents.
#[derive(Debug, Clone, Copy)]
pub struct Target<'a> {
    /// The oldest iOS that the app runs on, such as `17.0`.
    pub minimum_os: &'a str,
    /// The build of Xcode, such as `27B52`.
    pub xcode: &'a str,
    /// The app has translations of the phrases of its App Shortcuts, which are checked with them.
    pub has_translated_phrases: bool,
    pub app_name: NameRule,
}

/// Whether each phrase of an App Shortcut must have the name of the app in it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NameRule {
    Needed,
    Optional,
}

/// What came out for a target.
#[derive(Debug, Default)]
pub struct Description {
    /// The content of `extract.actionsdata`. It is `None` when the target has no intents.
    pub actions: Option<Value>,
    /// The content of `extract.packagedata`, for a target with an `AppIntentsPackage`.
    pub package: Option<Value>,
    /// What is left out, each with its place in the code.
    pub warnings: Vec<String>,
    /// What Apple's tool refuses too. There is no description then.
    pub errors: Vec<String>,
}

/// Why there is no description of a type.
#[derive(Debug)]
struct Problem {
    /// Apple's tool gives this error too. If not, only this library does not know what to write.
    is_error: bool,
    message: String,
    /// The line in the code, if it is not the one of the type.
    place: Option<String>,
}

fn problem<T>(is_error: bool, message: impl Into<String>) -> Result<T, Problem> {
    Err(Problem {
        is_error,
        message: message.into(),
        place: None,
    })
}

/// Apple's tool stops with this message.
fn wrong<T>(message: impl Into<String>) -> Result<T, Problem> {
    problem(true, message)
}

/// Apple's tool knows this, and this library does not yet.
fn unsupported<T>(what: impl Into<String>) -> Result<T, Problem> {
    problem(false, what)
}

fn not_generic(it: Type<'_>) -> Result<(), Problem> {
    if it.name().contains('<') {
        return unsupported("a generic type is not supported");
    }
    Ok(())
}

/// Apple's tool only takes a property whose value it can read in the code.
fn not_constant<T>(property: &str) -> Result<T, Problem> {
    wrong(format!(
        "The property '{property}' must be static, have a compile-time constant value, and cannot \
         be computed or dynamic"
    ))
}

/// The content of `version.json`, as Apple's tool writes it.
pub fn version(target: Target<'_>) -> String {
    let xcode = json!(target.xcode);
    format!("{{\n  \"toolsVersion\" : {xcode},\n  \"version\" : \"3.0\"\n}}")
}

/// Describe the types in the `.swiftconstvalues` files of a target.
pub fn describe(files: &[Value], modules: &Modules, target: Target<'_>) -> Description {
    let mut out = Description::default();
    let parts = files.iter().filter_map(Value::as_array).flatten();
    let all_types: Vec<_> = constants::with_all_parts(parts).collect();
    let types = all_types.iter().map(Type);
    let types: Vec<_> = types.filter(|it| it.is_for_app_intents()).collect();
    for same in types.chunk_by(|a, b| a.name() == b.name()) {
        if same.len() > 1 {
            out.errors.extend(same.iter().map(|it| {
                format!(
                    "{}: error: More than one type has the name '{}', and App Intents \
                     cannot tell them apart. Give each type its own name",
                    it.place(),
                    it.name()
                )
            }));
        }
    }
    if !out.errors.is_empty() {
        return out;
    }
    out.errors
        .extend(conformance::check(&types, modules, target));
    // An intent can have an enum from another file.
    let (all_enums, others): (Vec<_>, Vec<_>) =
        types.into_iter().partition(|it| it.conforms_to("AppEnum"));
    let (all_unions, others): (Vec<_>, Vec<_>) = others
        .into_iter()
        .partition(|it| it.conforms_to("AppUnionValue"));
    let mut known = Known::new(modules, target);
    let mut described_enums = Described::new();
    for it in all_enums {
        let mut unions = all_unions.iter().copied();
        let union = unions.find(|union| unions::cases(*union) == Some(it.name()));
        match enums::describe(it, union, target) {
            Ok((one, value)) => {
                out.add(&mut described_enums, "AppEnum", one.identifier, it, value);
                known.enums.insert(it.name(), one);
            }
            Err(problem) => out.leave_out(it, problem),
        }
    }
    let (parts, others): (Vec<_>, Vec<_>) = others
        .into_iter()
        .partition(|it| is_entity(*it) || is_query(*it));
    let (entities, queries) = out.add_entities(parts, &all_unions, target, &mut known);
    let intents = others.iter().filter(|it| it.conforms_to("AppIntent"));
    known.intents = intents.map(|it| (it.name(), *it)).collect();
    out.errors.extend(protocols::only_one(&others));
    let mut actions = Described::new();
    let mut open_intents = OpenIntents::new();
    let provider = others.iter().find(|it| it.conforms_to(SHORTCUTS_PROVIDER));
    for &it in &others {
        let done = if it.conforms_to("AppIntent") {
            intents::describe(it, target, &known).and_then(|(identifier, mut intent)| {
                let targets = [&entities, &described_enums];
                let intent_of = (identifier, &mut intent);
                protocols::add_target(intent_of, it, targets, &known.others, &mut open_intents)?;
                protocols::check_properties(it)?;
                Ok((identifier, intent))
            })
        } else if it.conforms_to(PACKAGE) {
            match modules::package(it) {
                Ok(package) => out.package = Some(package),
                Err(problem) => out.leave_out(it, problem),
            }
            continue;
        } else if it.conforms_to("DynamicOptionsProvider")
            || it.conforms_to(SHORTCUTS_PROVIDER)
            || all_unions.iter().any(|union| it.is_inside(*union))
        {
            // Another part of the description is about it.
            continue;
        } else {
            unsupported("only intents, enums, entities and queries are supported yet")
        };
        match done {
            Ok((identifier, mut intent)) => {
                if let Err(problem) = intents::add_summary(&mut intent, it, &known) {
                    out.leave_out_summary(it, problem);
                }
                out.add(&mut actions, "AppIntent", identifier, it, intent);
            }
            Err(problem) => out.leave_out(it, problem),
        }
    }
    out.errors.extend(protocols::duplicates(&open_intents));
    out.errors.extend(queries::check_visual_search(&known));
    let shortcuts = out.add_shortcuts(provider.copied(), &actions, &known, target);
    let [actions, enums, entities, queries] = [
        (actions, "AppIntent", "actions", "identifier"),
        (described_enums, "AppEnum", "enums", "identifier"),
        (entities, "AppEntity", "entities", "typeName"),
        (queries, "", "queries", "identifier"),
    ]
    .map(|(own, protocol, kind, identifier)| {
        let own = own.into_iter();
        let mut all = own.map(|(name, (_, it))| (name.into(), it)).collect();
        let twice = modules.add_libraries(&mut all, kind, identifier);
        // Apple's tool does not look at the queries.
        if !twice.is_empty() && !protocol.is_empty() {
            out.errors.push(format!(
                "error: {protocol} names from dependencies must not conflict with {kind} in the \
                 module being built, but a static dependency conflicts with: {}",
                protocols::in_words(&twice, "and")
            ));
        }
        all
    });
    let is_empty = [&actions, &enums, &entities, &queries]
        .iter()
        .all(|it| it.is_empty());
    if out.errors.is_empty() && !(is_empty && out.package.is_none()) {
        // They are in the order of their identifiers.
        let enums: Vec<_> = enums.into_values().collect();
        let mut description = json!({
            "actions": actions,
            "assistantEntities": [],
            "assistantIntentNegativePhrases": [],
            "assistantIntents": [],
            "entities": entities,
            "enums": enums,
            "generator": { "name": "xcode-tools", "version": target.xcode },
            "queries": queries,
            "version": 1,
        });
        for (key, value) in shortcuts {
            description[key] = value;
        }
        out.actions = Some(description);
    }
    out
}

const PACKAGE: &str = "AppIntentsPackage";
const SHORTCUTS_PROVIDER: &str = "AppShortcutsProvider";

/// The types of one kind by their identifier, each with its full name and its description.
type Described<'a> = BTreeMap<&'a str, (&'a str, Value)>;

impl Description {
    /// Describe the entities and their queries. They name each other, so when one of them is left
    /// out, the rest is described again without it.
    fn add_entities<'a>(
        &mut self,
        mut types: Vec<Type<'a>>,
        all_unions: &[Type<'a>],
        target: Target<'_>,
        known: &mut Known<'a>,
    ) -> (Described<'a>, Described<'a>) {
        loop {
            known.types = types.iter().map(|it| (it.name(), *it)).collect();
            unions::describe(all_unions, known);
            let count = types.len();
            let mut described = Vec::new();
            types.retain(|&it| {
                let done = it.identifier().and_then(|identifier| {
                    let (value, left_out) = if is_entity(it) {
                        entities::describe(it, target, known)?
                    } else {
                        (queries::describe(it, target, known)?, vec![])
                    };
                    Ok((identifier, it, value, left_out))
                });
                done.map(|it| described.push(it))
                    .map_err(|problem| self.leave_out(it, problem))
                    .is_ok()
            });
            // With an error there is no description, and the others may only miss this one.
            if types.len() < count && self.errors.is_empty() {
                continue;
            }
            let mut entities = Described::new();
            let mut queries = Described::new();
            for (identifier, it, value, left_out) in described {
                if is_entity(it) {
                    if it.is_transferable() {
                        self.leave_out_transfer(it);
                    }
                    self.add(&mut entities, "AppEntity", identifier, it, value);
                } else {
                    self.add(&mut queries, "EntityQuery", identifier, it, value);
                }
                for problem in left_out {
                    self.leave_out_property(it, problem);
                }
            }
            return (entities, queries);
        }
    }

    fn add_shortcuts(
        &mut self,
        it: Option<Type<'_>>,
        actions: &Described<'_>,
        known: &Known<'_>,
        target: Target<'_>,
    ) -> Map<String, Value> {
        let Some(it) = it else {
            return shortcuts::none();
        };
        let (described, mut problems) = shortcuts::describe(it, actions, known, target);
        // With an error there is no description, and a shortcut may only miss its intent.
        problems.retain(|it| it.is_error || self.errors.is_empty());
        for problem in problems {
            let without = format!(
                "an App Shortcut of '{}' is left out, so Siri and Spotlight do not have it",
                it.name()
            );
            self.report(it, problem, &without);
        }
        described
    }

    fn add<'a>(
        &mut self,
        all: &mut Described<'a>,
        kind: &str,
        identifier: &'a str,
        it: Type<'a>,
        value: Value,
    ) {
        if let Some((other, _)) = all.insert(identifier, (it.name(), value)) {
            self.errors.push(format!(
                "{}: error: Duplicate {kind} identifier '{identifier}' already exists in \
                 '{other}', add a unique persistentIdentifier to avoid this conflict",
                it.place()
            ));
        }
    }

    fn leave_out(&mut self, it: Type<'_>, problem: Problem) {
        let without = format!(
            "'{}' is not in the description of App Intents, so the system does not find it",
            it.name()
        );
        self.report(it, problem, &without);
    }

    fn leave_out_property(&mut self, it: Type<'_>, problem: Problem) {
        let without = format!(
            "this property of '{}' is left out, so Shortcuts does not show it or search by it",
            it.name()
        );
        self.report(it, problem, &without);
    }

    fn leave_out_transfer(&mut self, it: Type<'_>) {
        let without = format!(
            "the transferRepresentation of '{}' is left out, so Shortcuts cannot give it to other \
             apps as a text or a file",
            it.name()
        );
        let problem = Problem {
            is_error: false,
            message: "Transferable is not supported".into(),
            place: None,
        };
        self.report(it, problem, &without);
    }

    fn leave_out_summary(&mut self, it: Type<'_>, problem: Problem) {
        let without = format!(
            "the parameterSummary of '{}' is left out, so Shortcuts shows the parameters in a list",
            it.name()
        );
        self.report(it, problem, &without);
    }

    fn report(&mut self, it: Type<'_>, problem: Problem, without: &str) {
        let place = problem.place.unwrap_or_else(|| it.place());
        let what = problem.message;
        if problem.is_error {
            self.errors.push(format!("{place}: error: {what}"));
        } else {
            self.warnings
                .push(format!("{place}: warning: {without}: {what}"));
        }
    }
}
