// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/shortcuts.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The description of an `AppShortcutsProvider`: the intents that people can use without making a
//! shortcut first, with the phrases for Siri.

use serde_json::{Map, Value, json};

use super::availability::{conditions, versions};
use super::constants::{Constant, Type};
use super::known::Known;
use super::{Described, Problem, Target, phrases, unsupported, wrong};

/// The colours of the tile, in the order of their numbers.
const COLORS: [&str; 15] = [
    "red",
    "orange",
    "tangerine",
    "yellow",
    "lime",
    "teal",
    "lightBlue",
    "blue",
    "navy",
    "grape",
    "purple",
    "pink",
    "grayBlue",
    "grayGreen",
    "grayBrown",
];

const MOST: usize = 10;

/// The parts of a description about App Shortcuts, for an app that has none.
pub(super) fn none() -> Map<String, Value> {
    Map::from_iter([
        ("autoShortcuts".to_string(), json!([])),
        ("negativePhrases".to_string(), json!([])),
        ("shortcutTileColor".to_string(), json!(COLORS.len() - 1)),
    ])
}

/// Describe the App Shortcuts of an app, and say what is left out or wrong.
pub(super) fn describe(
    it: Type<'_>,
    actions: &Described<'_>,
    known: &Known<'_>,
    target: Target<'_>,
) -> (Map<String, Value>, Vec<Problem>) {
    let mut out = none();
    let name = it.mangled_name();
    out.insert("autoShortcutProviderMangledName".into(), json!(name));
    let mut problems = Vec::new();
    let Some(property) = it.property("appShortcuts") else {
        problems.extend(unsupported::<()>("the compiler does not say what they are").err());
        return (out, problems);
    };
    let all = property.read(|value| shortcuts(value, it, (actions, known, target), &mut problems));
    for problem in &mut problems {
        problem.place.get_or_insert_with(|| property.place());
    }
    // A mistake in the code of one stops the build, so do not look at the rest.
    match all {
        Ok(all) => out["autoShortcuts"] = all.into(),
        Err(problem) => {
            problems.push(problem);
            return (out, problems);
        }
    }
    let color = it.property("shortcutTileColor").map(|it| it.read(color));
    let phrases = it.property("negativePhrases");
    let phrases = phrases.map(|it| it.read(negative_phrases));
    for (key, value) in [("shortcutTileColor", color), ("negativePhrases", phrases)] {
        match value {
            Some(Ok(value)) => out[key] = value,
            Some(Err(problem)) => problems.push(problem),
            None => {}
        }
    }
    (out, problems)
}

fn shortcuts(
    value: Constant<'_>,
    it: Type<'_>,
    (actions, known, target): (&Described<'_>, &Known<'_>, Target<'_>),
    problems: &mut Vec<Problem>,
) -> Result<Vec<Value>, Problem> {
    let Some(members) = value.guarded_members() else {
        return wrong("'AppShortcutsProvider' property 'appShortcuts' requires builder syntax");
    };
    let count = members.len();
    let mut availability = versions(it);
    let mut all = Vec::new();
    for (member, systems) in members {
        // As in Apple's tool, an `if #available` is also for what comes after it.
        if !systems.is_empty() {
            availability = conditions(systems);
        }
        match shortcut(member, actions, known) {
            Ok((mut one, intent)) => {
                one["availabilityAnnotations"] = availability.clone();
                problems.extend(mistakes(&one, intent, target));
                all.push(one);
            }
            Err(problem) if problem.is_error => return Err(problem),
            Err(problem) => problems.push(problem),
        }
    }
    if count > MOST {
        return wrong(format!(
            "Found {count} App Shortcuts, but each app may have at most {MOST}"
        ));
    }
    Ok(all)
}

/// An `AppShortcut`, and the description of its intent.
fn shortcut<'a>(
    value: Constant<'_>,
    actions: &'a Described<'_>,
    known: &Known<'a>,
) -> Result<(Value, &'a Value), Problem> {
    if value.made_type() != Some("AppIntents.AppShortcut") {
        return wrong("Expected an 'AppShortcut' initialization call");
    }
    let Some(name) = value.argument("intent").and_then(Constant::made_type) else {
        return wrong("Expected an initialization of an 'AppIntent'");
    };
    let intent = match known.intents.get(name) {
        Some(own) => actions.get(own.identifier_of_intent()?).map(|it| &it.1),
        None => known.others.intents.get(name).copied(),
    };
    let Some(intent) = intent else {
        return unsupported(format!(
            "the intent {name} is not in a description of App Intents"
        ));
    };
    let mut out = json!({
        "actionIdentifier": intent["identifier"],
        "phraseTemplates": value.argument("phrases").map(texts).transpose()?,
        "systemImageName": value.argument("systemImageName").and_then(Constant::literal).unwrap_or(""),
    });
    if let Some(title) = value.argument("shortTitle").filter(|it| !it.is_nil()) {
        out["shortTitle"] = title.localized()?;
    }
    if let Some(presentation) = value.argument("parameterPresentation")
        && let Some(presentation) = parameter_presentation(presentation)?
    {
        out["parameterPresentation"] = presentation;
    }
    Ok((out, intent))
}

/// The phrases of an App Shortcut in the code.
fn texts(value: Constant<'_>) -> Result<Value, Problem> {
    let Some(elements) = value.elements() else {
        return Constant::not_a_text();
    };
    elements.map(Constant::localized).collect()
}

/// What is wrong with an App Shortcut that Apple's tool can read. When the app has translations of
/// the phrases, another tool checks both.
fn mistakes(shortcut: &Value, intent: &Value, target: Target<'_>) -> impl Iterator<Item = Problem> {
    let is_hidden = intent["isDiscoverable"] == false;
    let hidden = is_hidden.then(|| {
        let name = intent["identifier"].as_str().unwrap_or_default();
        format!("App Intent '{name}' must be visible for App Shortcuts use")
    });
    let phrases = shortcut["phraseTemplates"].as_array();
    let phrases = phrases.filter(|_| !target.has_translated_phrases);
    let phrases = phrases.into_iter().flatten();
    let phrases = phrases.filter_map(|it| it["key"].as_str());
    let wrong_phrases = phrases.filter_map(move |it| phrases::mistake(it, intent, target.app_name));
    let all = hidden.into_iter().chain(wrong_phrases);
    all.filter_map(|it| wrong::<()>(it).err())
}

/// A part of a `parameterPresentation`, which can also come from a constant.
fn part<'a>(of: Constant<'a>, label: &str) -> Result<Constant<'a>, Problem> {
    match of.argument(label) {
        Some(value) => Ok(value),
        None => unsupported("a parameterPresentation that is not in the code is not supported"),
    }
}

/// How the choices for a parameter are shown, such as in Spotlight. Without a parameter in the
/// sentence there is nothing to show.
fn parameter_presentation(value: Constant<'_>) -> Result<Option<Value>, Problem> {
    let summary = part(value, "summary")?;
    let sentence = part(summary, "")?;
    let names = sentence.segments().filter_map(Constant::key_path);
    let names: Vec<_> = names.map(|it| it.0).collect();
    let Some((parameter, _)) = part(value, "for")?.key_path() else {
        return unsupported("the parameter of a parameterPresentation is not known");
    };
    let sentence = sentence.words()?;
    let Some(members) = part(value, "optionsCollections")?.members() else {
        return unsupported("optionsCollections that are not in the code are not supported");
    };
    let collections = members.map(|it| {
        let it = it?;
        let mut out = json!({ "title": part(it, "title")?.localized()? });
        if let Some(name) = part(it, "systemImageName")?.literal() {
            out["systemImageName"] = json!(name);
        }
        Ok(out)
    });
    let mut out = json!({
        "genericTitle": "",
        "optionsCollection": collections.collect::<Result<Vec<_>, _>>()?,
        "parameterIdentifier": parameter,
        "specificTitle": { "formatString": sentence, "parameterIdentifiers": names },
    });
    if let Some(table) = summary.argument("table").and_then(Constant::literal) {
        out["localizationTable"] = json!(table);
    }
    Ok((!names.is_empty()).then_some(out))
}

/// The phrases that are not for the app.
fn negative_phrases(value: Constant<'_>) -> Result<Value, Problem> {
    if value.made_type() != Some("AppIntents.NegativeAppShortcutPhrases") {
        return wrong("Expected an 'NegativeAppShortcutPhrases' initialization call");
    }
    let Some(phrases) = value.argument("phrases").and_then(Constant::elements) else {
        return wrong(
            "Expected array to be passed into 'phrases' within 'NegativeAppShortcutPhrases'",
        );
    };
    let phrases = phrases.map(|it| {
        if !it.is_text() {
            return wrong("Unexpected value passed into 'phrases'");
        }
        Ok(json!({ "phrase": it.localized()? }))
    });
    phrases.collect()
}

fn color(value: Constant<'_>) -> Result<Value, Problem> {
    let Some(name) = value.known("shortcutTileColor")?.case() else {
        return wrong("'AppShortcutsProvider' requires a literal 'shortcutTileColor' value");
    };
    let place = COLORS.iter().position(|it| *it == name);
    match place {
        Some(place) => Ok(json!(place)),
        None => unsupported(format!("the colour {name} is not known")),
    }
}
