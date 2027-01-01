// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/protocols.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The protocols with which an intent says where the system can use it, such as in a widget.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::{Value, json};

use super::availability::is_at_least;
use super::constants::{Associated, Constant, Property, Type};
use super::known::{Known, Others};
use super::types::ValueType;
use super::{Described, PACKAGE, Problem, SHORTCUTS_PROVIDER, Target, unsupported, wrong};

/// The protocols that add nothing to the description, or that another part of it is about.
const PLAIN: [&str; 10] = [
    "AppIntent",
    "AssistantSchemaIntent",
    "CustomIntentMigratedAppIntent",
    "DeprecatedAppIntent",
    "InstanceDisplayRepresentable",
    "PersistentlyIdentifiable",
    "PredictableIntent",
    "SystemIntent",
    "TargetContentProvidingIntent",
    "_SupportsAppDependencies",
];

/// The other ones, with their names in the description.
const NAMES: [(&str, &str); 26] = [
    ("AssistantIntent", "AssistantIntent"),
    ("AudioPlaybackIntent", "AudioStarting"),
    ("AudioRecordingIntent", "AudioRecording"),
    ("AudioStartingIntent", "AudioStarting"),
    ("CameraCaptureIntent", "CameraCapture"),
    ("CancellableIntent", "Cancellable"),
    ("ControlConfigurationIntent", "ControlConfiguration"),
    ("DeleteIntent", "DeleteEntity"),
    ("ForegroundContinuableIntent", CONTINUES_IN_APP),
    ("LiveActivityIntent", "SessionStarting"),
    ("LiveActivityStartingIntent", "SessionStarting"),
    ("LongRunningIntent", "LongRunning"),
    ("OpenIntent", "OpenEntity"),
    ("PauseWorkoutIntent", "PauseWorkout"),
    ("PlayVideoIntent", "PlayVideo"),
    ("ProgressReportingIntent", "ProgressReporting"),
    ("PushToTalkTransmissionIntent", "PushToTalkTransmission"),
    ("ResumeWorkoutIntent", "ResumeWorkout"),
    ("SetFocusFilterIntent", "FocusConfiguration"),
    ("SetValueIntent", "SetValue"),
    (
        "ShowInAppSearchResultsIntent",
        "ShowInAppStringSearchResults",
    ),
    ("SnippetIntent", "Snippet"),
    ("StartWorkoutIntent", "StartWorkout"),
    ("URLRepresentableIntent", "URLRepresentable"),
    ("UndoableIntent", "Undoable"),
    ("WidgetConfigurationIntent", "WidgetConfiguration"),
];

/// An intent that opens the app while it runs.
const CONTINUES_IN_APP: &str = "ForegroundContinuable";

/// The intents that only work in the app.
const IN_APP: [&str; 4] = [
    "CameraCaptureIntent",
    "PlayVideoIntent",
    "ShowInAppSearchResultsIntent",
    "StartWorkoutIntent",
];

/// The protocols that only one type of an app can have.
const ONLY_ONE: [&str; 4] = [
    PACKAGE,
    SHORTCUTS_PROVIDER,
    "CameraCaptureIntent",
    "SetFocusFilterIntent",
];

/// The properties that must be a parameter.
const PARAMETERS: [(&str, &str); 3] = [
    ("DeleteIntent", "entities"),
    ("OpenIntent", "target"),
    ("SetValueIntent", "value"),
];

/// The mistakes of an app with two types of a kind that it can only have once.
pub(super) fn only_one(all: &[Type<'_>]) -> Vec<String> {
    let mistakes = ONLY_ONE.iter().flat_map(|protocol| {
        let all = all.iter().filter(|it| it.conforms_to(protocol));
        let all: Vec<_> = all.map(|it| (it.place(), it.name())).collect();
        let is_wrong = all.len() > 1;
        let all = all.into_iter().filter(move |_| is_wrong);
        all.map(move |(place, name)| {
            format!(
                "{place}: error: Only 1 'AppIntents.{protocol}' conformance is allowed, but found: \
                 '{name}'"
            )
        })
    });
    let mut mistakes: Vec<_> = mistakes.collect();
    let packages = all.iter().filter(|it| it.conforms_to(PACKAGE));
    let packages: Vec<_> = packages.map(|it| format!("'{}'", it.name())).collect();
    if packages.len() > 1 {
        mistakes.push(format!(
            "error: Each target must have only one symbol conforming to '{PACKAGE}', but found {}",
            in_words(&packages, "and")
        ));
    }
    mistakes
}

/// Whether the values that the system gives to an intent are parameters.
pub(super) fn check_properties(it: Type<'_>) -> Result<(), Problem> {
    for (protocol, name) in PARAMETERS {
        let mut others = it.properties().filter(|it| {
            it.wrapper()
                .is_none_or(|wrapper| wrapper.name() != "IntentParameter")
        });
        let property = others.find(|it| it.name() == name);
        let Some(property) = property.filter(|_| it.conforms_to(protocol)) else {
            continue;
        };
        return property.read(|_| {
            wrong(format!(
                "The property '{name}' must be wrapped by @Parameter, as required by conformance \
                 to '(key: \"AppIntents.{protocol}\", value: Set([\"{name}\"]))'"
            ))
        });
    }
    Ok(())
}

/// Add what the protocols of an intent say.
pub(super) fn add(
    out: &mut Value,
    it: Type<'_>,
    continues_in_app: bool,
    target: Target<'_>,
) -> Result<(), Problem> {
    let mut all = BTreeMap::new();
    if continues_in_app {
        all.insert(CONTINUES_IN_APP, json!({ "empty": {} }));
    }
    for protocol in it.protocols().filter(|it| !PLAIN.contains(it)) {
        let Some((_, name)) = NAMES.iter().find(|(of, _)| *of == protocol) else {
            return unsupported(format!("the protocol {protocol} is not supported"));
        };
        let content = match protocol {
            "PlayVideoIntent" => video_categories(it),
            "ShowInAppSearchResultsIntent" => search_scopes(it)?,
            _ => json!({ "empty": {} }),
        };
        all.insert(name, content);
    }
    let full = |name: &str| json!(format!("com.apple.link.systemProtocol.{name}"));
    out["systemProtocols"] = all.keys().map(|name| full(name)).collect();
    // A system before iOS 17.2 only reads the first list, and only knows the names.
    let reads_all = is_at_least(target.minimum_os, (17, 2));
    for (key, has_contents) in [
        ("systemProtocolMetadata", reads_all),
        ("systemProtocolMetadataV2", true),
    ] {
        let contents = all.iter().flat_map(|(name, content)| {
            let empty = json!({ "empty": {} });
            [
                full(name),
                if has_contents { content.clone() } else { empty },
            ]
        });
        out[key] = contents.collect();
    }
    Ok(())
}

/// The names of the cases in a list. Apple's tool leaves out what is not a case.
fn cases(value: Constant<'_>) -> Option<Vec<&str>> {
    let elements = value.elements()?;
    Some(elements.filter_map(Constant::case).collect())
}

fn video_categories(it: Type<'_>) -> Value {
    let value = it.property("supportedCategories");
    match value.and_then(|it| cases(it.value())) {
        Some(names) => json!({ "playVideo": { "supportedCategories": names } }),
        None => json!({ "empty": {} }),
    }
}

fn search_scopes(it: Type<'_>) -> Result<Value, Problem> {
    let names = match it.property("searchScopes").map(Property::value) {
        // The protocol has a value of its own.
        None => vec![],
        Some(value) if value.reference() == Some(("AppIntents.StringSearchScope", "allCases")) => {
            vec!["general", "movies", "tv", "freeformVideo"]
        }
        Some(value) => match cases(value) {
            Some(names) => names,
            None => {
                return wrong(
                    "'searchScopes' should be an array of 'StringSearchScope' enum cases or \
                     'AppIntents.StringSearchScope.allCases'",
                );
            }
        },
    };
    let names = if names.is_empty() {
        vec!["general"]
    } else {
        names
    };
    Ok(json!({ "showInAppStringSearchResults": { "searchScopes": names } }))
}

/// Whether the intent opens the app when the code does not say so, or an error when the code says
/// that it does not and it must.
pub(super) fn opens_app(it: Type<'_>) -> Result<bool, Problem> {
    let must_open = it.protocols().find(|it| IN_APP.contains(it));
    let Some(property) = it.property("openAppWhenRun") else {
        return Ok(must_open.is_some() || it.conforms_to("OpenIntent"));
    };
    property.read(
        |value| match (value.known(property.name())?.boolean()?, must_open) {
            (false, Some(protocol)) => wrong(format!(
                "'AppIntents.{protocol}' requires that 'openAppWhenRun' be true"
            )),
            (opens, _) => Ok(opens),
        },
    )
}

/// Whether an intent opens the app at a time that it chooses.
pub(super) fn continues_in_app(it: Type<'_>) -> bool {
    it.conforms_to("ForegroundContinuableIntent")
}

/// The system does not ask for the values of some intents, so their parameters have rules.
pub(super) fn check_parameter(
    it: Type<'_>,
    property: Property<'_>,
    has_default: bool,
    target: Target<'_>,
) -> Result<(), Problem> {
    const WITHOUT_QUESTIONS: [&str; 3] = [
        "SetFocusFilterIntent",
        "ControlConfigurationIntent",
        "WidgetConfigurationIntent",
    ];
    let name = property.name();
    if ValueType::is_optional(property.type_name()) {
        return Ok(());
    }
    if it.conforms_to("OpenIntent") && name != "target" {
        return wrong("'OpenIntent' must have 'target' as the only required parameter");
    }
    if it.conforms_to("ShowInAppSearchResultsIntent") && name != "criteria" {
        return wrong("'ShowInAppSearchResultsIntent' must only have a 'criteria' parameter");
    }
    // Apple's tool lets an app for an older iOS do this.
    let is_strict = is_at_least(target.minimum_os, (18, 0));
    if is_strict && !has_default && it.protocols().any(|it| WITHOUT_QUESTIONS.contains(&it)) {
        let [focus, control, widget] = WITHOUT_QUESTIONS;
        return wrong(format!(
            "Encountered a non-optional type for parameter '{name}', but all parameter types must \
             be optional for the following protocols: AppIntents.{focus}, AppIntents.{control}, \
             and AppIntents.{widget}"
        ));
    }
    Ok(())
}

/// What the system says about an intent that people should not use any longer.
pub(super) fn deprecation(it: Type<'_>, known: &Known<'_>) -> Result<Value, Problem> {
    let mut out = json!({ "messageText": { "alternatives": [], "key": "Deprecated" } });
    let Some(property) = it.property("deprecation") else {
        return Ok(out);
    };
    property.read(|value| {
        let made = value.known("deprecation")?.made_type();
        if !made.is_some_and(|it| it.starts_with("AppIntents.IntentDeprecation<")) {
            return wrong(
                "'IntentDeprecation' must be initialized with a call to its initializer or a \
                 string literal",
            );
        }
        for (label, value) in value.arguments() {
            if label == "message" {
                if value.is_text() {
                    out["messageText"] = value.localized()?;
                } else if !value.is_reference() {
                    return wrong("Expected a literal, but got unrecognized value instead");
                }
            } else {
                let name = value.type_name();
                let other = match known.intents.get(name) {
                    Some(it) => Some(it.identifier_of_intent()?),
                    None => {
                        let other = known.others.intents.get(name);
                        other.and_then(|it| it["identifier"].as_str())
                    }
                };
                let Some(other) = other else {
                    let module = |name: &str| name.split('.').next() == it.name().split('.').next();
                    if !module(name) && !name.starts_with("AppIntents.") {
                        return unsupported(format!(
                            "the intent {name} is not in a description of App Intents"
                        ));
                    }
                    return wrong(format!(
                        "'IntentDeprecation' specifies a replacement type of '{name}', but no \
                         identifier by that class can be found"
                    ));
                };
                out["replacedByIntentIdentifier"] = json!(other);
            }
        }
        Ok(out)
    })
}

/// `'A'`, `'A' and 'B'`, or `'A', 'B', and 'C'`.
pub(super) fn in_words(names: &[String], word: &str) -> String {
    match names {
        [others @ .., last] if others.len() > 1 => format!("{}, {word} {last}", others.join(", ")),
        _ => names.join(&format!(" {word} ")),
    }
}

/// The intents that open each entity or enum, by its identifier.
pub(super) type OpenIntents<'a> = BTreeMap<&'a str, BTreeSet<&'a str>>;

/// The identifier of what an `OpenIntent` with this description, of another module, opens.
pub(super) fn opened_type(description: &Value) -> Option<&str> {
    let mut all = description["systemProtocols"].as_array()?.iter();
    all.find(|it| *it == "com.apple.link.systemProtocol.OpenEntity")?;
    description["typeSpecificMetadata"][3]["string"]["wrapper"].as_str()
}

/// Describe the entity or the enum that an intent opens or deletes, once more in the intent.
pub(super) fn add_target<'a>(
    (identifier, intent): (&'a str, &mut Value),
    it: Type<'_>,
    [entities, enums]: [&Described<'a>; 2],
    others: &Others<'a>,
    open_intents: &mut OpenIntents<'a>,
) -> Result<(), Problem> {
    let is_open = it.conforms_to("OpenIntent");
    let of = match it.conforms_to("DeleteIntent") {
        _ if is_open => it.associated("Value"),
        true => it.associated("Entity"),
        false => return Ok(()),
    };
    let of = of.map_or("", Associated::name);
    let find = |all: &Described<'a>, others: &BTreeMap<&'a str, &'a Value>, identifier: &str| {
        let mut all = all.iter();
        let own =
            all.find_map(|(target, (name, value))| (*name == of).then(|| (*target, value.clone())));
        own.or_else(|| {
            let other = *others.get(of)?;
            Some((other[identifier].as_str()?, other.clone()))
        })
    };
    let (target, content) =
        if let Some((target, value)) = find(entities, &others.entities, "typeName") {
            (target, json!({ "entityMetadata": { "wrapper": value } }))
        } else if let Some((target, value)) = find(enums, &others.enums, "identifier") {
            (target, json!({ "enumMetadata": { "wrapper": value } }))
        } else {
            return unsupported(format!("the type {of} is not supported"));
        };
    intent["typeSpecificMetadata"] = json!([
        "LNActionTypeMetadataKeyEntityMetadata",
        content,
        "LNActionTypeMetadataKeyEntityType",
        { "string": { "wrapper": target } },
    ]);
    if is_open {
        open_intents.entry(target).or_default().insert(identifier);
    }
    Ok(())
}

/// Two intents that open the same entity are an error, because the system would not know which one
/// to use.
pub(super) fn duplicates(open_intents: &OpenIntents<'_>) -> impl Iterator<Item = String> {
    let duplicates = open_intents.iter().filter(|(_, all)| all.len() > 1);
    duplicates.map(|(target, all)| {
        let names: Vec<_> = all.iter().map(|it| format!("'{it}'")).collect();
        let names = in_words(&names, "and");
        format!(
            "error: OpenIntent targets should be unique, but these all have '{target}' as their \
             target: {names}"
        )
    })
}
