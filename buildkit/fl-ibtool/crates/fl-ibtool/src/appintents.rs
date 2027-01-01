//! `fl-ibtool appintents`: the description of a module's App Intents, from what the Swift compiler says of its types.
//! The work is done by ../../app-intents. This reads the files and writes one JSON object to the standard output:
//! `actions` (the content of extract.actionsdata) and `package` (of extract.packagedata), each null when there is
//! none, `warnings` (what is left out) and `errors` (what Xcode's tool refuses too; there is no description then).
//!
//! `fl-ibtool appintents --phrases-of FILE`: what is wrong with the translated phrases of App Shortcuts, for the
//! description in FILE. They come on the standard input, as [[phrase, [[language or null, translation], ...]], ...],
//! and the answer is a list in the form of Xcode's appshortcutstringsprocessor, without the places.
use std::fs;
use std::process::ExitCode;

use app_intents::{Modules, NameRule, Target, Translation, check_translations, describe, read_old_schemas};
use serde_json::{Value, json};

const USAGE: &str = "usage: fl-ibtool appintents --deployment-target VERSION [--app-name-optional] [--phrases-translated] \
[--library FILE]... [--framework FILE]... [FILE.swiftconstvalues]...
       fl-ibtool appintents --phrases-of FILE [--app-name-optional] [--framework FILE]... < PHRASES";

fn read(path: &str) -> Result<Value, String> {
    let data = fs::read(path).map_err(|error| format!("{path}: {error}"))?;
    serde_json::from_slice(&data).map_err(|error| format!("{path}: {error}"))
}

/// The phrases on the standard input
fn translations() -> Result<Vec<Translation>, String> {
    let said: Vec<(String, Vec<(Option<String>, String)>)> =
        serde_json::from_reader(std::io::stdin()).map_err(|error| format!("the phrases: {error}"))?;
    Ok(said.into_iter().map(|(key, texts)| Translation { key, texts }).collect())
}

fn answer(args: &[String]) -> Result<Value, String> {
    let mut modules = Modules::default();
    let (mut minimum_os, mut phrases_of, mut files) = (None, None, Vec::new());
    let (mut app_name, mut has_translated_phrases) = (NameRule::Needed, false);
    let mut args = args.iter();
    while let Some(arg) = args.next() {
        let mut value = || args.next().ok_or_else(|| format!("{arg} has no value\n{USAGE}"));
        match arg.as_str() {
            "--deployment-target" => minimum_os = Some(value()?),
            "--phrases-of" => phrases_of = Some(read(value()?)?),
            "--app-name-optional" => app_name = NameRule::Optional,
            "--phrases-translated" => has_translated_phrases = true,
            "--library" => modules.libraries.push(read(value()?)?),
            "--framework" => modules.frameworks.push(read(value()?)?),
            _ if arg.starts_with("--") => return Err(format!("{arg} is not known\n{USAGE}")),
            _ => {
                let mut types = read(arg)?;
                // The compiler does not say the schema that an older macro names. The code does.
                read_old_schemas(&mut types, |code| fs::read_to_string(code).ok());
                files.push(types);
            }
        }
    }
    if let Some(description) = phrases_of {
        return Ok(check_translations(&translations()?, &description, &modules.frameworks, app_name).into());
    }
    let target = Target {
        minimum_os: minimum_os.ok_or(USAGE)?,
        xcode: "",
        has_translated_phrases,
        app_name,
    };
    let made = describe(&files, &modules, target);
    Ok(json!({
        "actions": made.actions,
        "package": made.package,
        "warnings": made.warnings,
        "errors": made.errors,
    }))
}

pub fn main(args: &[String]) -> ExitCode {
    match answer(args) {
        Ok(answer) => {
            println!("{answer}");
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("fl-ibtool: {error}");
            ExitCode::from(2)
        }
    }
}
