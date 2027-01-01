// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/phrases.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0. Changed: what the library gives is public.
//! The rules for the phrases of App Shortcuts, in the code and in their translations.

use serde_json::{Value, json};

use super::NameRule;

/// What a phrase has in the place of the name of the app.
const APP_NAME: &str = "applicationName";

const UNUSED: &str = "This phrase is not used in any App Shortcut or as a Negative Phrase";

/// The names in `${…}`, without the one of the app.
fn parameters(phrase: &str) -> impl Iterator<Item = &str> {
    let parts = phrase.split("${").skip(1);
    let names = parts.filter_map(|it| Some(it.split_once('}')?.0));
    names.filter(|it| *it != APP_NAME)
}

/// What is wrong with a phrase for an intent, which is one of the description.
pub(super) fn mistake(phrase: &str, intent: &Value, rule: NameRule) -> Option<String> {
    let app_name = format!("${{{APP_NAME}}}");
    if rule == NameRule::Needed && !phrase.contains(&app_name) {
        return Some(format!(
            "Every App Shortcut utterance should contain '{app_name}'"
        ));
    }
    let mut names = parameters(phrase);
    let name = names.next()?;
    if names.next().is_some() {
        return Some("A single phrase can only use a single parameter".into());
    }
    let mut all = intent["parameters"].as_array().into_iter().flatten();
    let Some(parameter) = all.find(|it| it["name"] == name) else {
        let intent = intent["identifier"].as_str().unwrap_or_default();
        return Some(format!("Parameter named {name} not found in {intent}"));
    };
    let kind = &parameter["valueType"];
    let has_known_values = kind.get("entity").or(kind.get("linkEnumeration")).is_some();
    (!has_known_values)
        .then(|| format!("'AppEntity' and 'AppEnum' are the only allowed types for '{name}'"))
}

/// What is wrong with a phrase that is not for the app.
fn negative_mistake(phrase: &str) -> Option<String> {
    let name = parameters(phrase).next()?;
    let message = format!("Invalid negative phrase, found parameter named '{name}'");
    Some(message)
}

/// The translations of one phrase, or of all phrases of one App Shortcut.
#[derive(Debug)]
pub struct Translation {
    /// The phrase in the code. For all phrases it is the first one.
    pub key: String,
    /// Each with its language, which only a string catalogue says.
    pub texts: Vec<(Option<String>, String)>,
}

/// What Apple's `appshortcutstringsprocessor` says about translations, for the description of the
/// app that they are in. An App Shortcut can have an intent of a framework.
pub fn check_translations(
    translations: &[Translation],
    description: &Value,
    frameworks: &[Value],
    rule: NameRule,
) -> Vec<Value> {
    fn phrases(shortcut: &Value) -> impl Iterator<Item = &str> + Clone {
        let all = shortcut["phraseTemplates"].as_array().into_iter().flatten();
        all.filter_map(|it| it["key"].as_str())
    }
    let list = |key: &str| description[key].as_array().into_iter().flatten();
    let mut out = Vec::new();
    for Translation { key, texts } in translations {
        let shortcuts = list("autoShortcuts").filter(|it| phrases(it).any(|it| it == key));
        let shortcuts: Vec<_> = shortcuts.collect();
        let is_negative = list("negativePhrases").any(|it| it["phrase"]["key"] == **key);
        let mut say = |status: &str, language: Option<&String>, message: String| {
            let mut one = json!({ "key": key, "message": message, "status": status });
            if let Some(language) = language {
                one["languageCode"] = json!(language);
            }
            // The same phrase can be in the code and in the translation.
            if !out.contains(&one) {
                out.push(one);
            }
        };
        // The key of all phrases together is the first one. Of several App Shortcuts with the same
        // phrase, the intent of the first one counts.
        let own = shortcuts.iter().map(|it| phrases(it));
        let own = own.filter(|it| it.clone().next() == Some(key)).flatten();
        let own = own.map(|it| (None, it));
        let texts = texts
            .iter()
            .map(|(language, it)| (language.as_ref(), &**it));
        let intent = shortcuts.first().map(|shortcut| {
            let intent = shortcut["actionIdentifier"].as_str().unwrap_or_default();
            let mut all = std::iter::once(description).chain(frameworks);
            all.find_map(|it| it["actions"].get(intent))
        });
        for (language, text) in own.chain(texts) {
            let (status, message) = match intent {
                _ if is_negative => ("error", negative_mistake(text)),
                Some(intent) => ("error", intent.and_then(|it| mistake(text, it, rule))),
                None => ("warning", Some(UNUSED.into())),
            };
            if let Some(message) = message {
                say(status, language, message);
            }
        }
    }
    out
}
