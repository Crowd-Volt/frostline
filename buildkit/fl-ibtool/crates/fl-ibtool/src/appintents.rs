//! `fl-ibtool appintents`: the description of a module's App Intents, from what the Swift compiler says of its types.
//! The work is done by ../../app-intents. This reads the files and writes one JSON object to the standard output:
//! `actions` (the content of extract.actionsdata) and `package` (of extract.packagedata), each null when there is
//! none, `warnings` (what is left out) and `errors` (what Xcode's tool refuses too; there is no description then).
use std::fs;
use std::process::ExitCode;

use app_intents::{Modules, NameRule, Target, describe, read_old_schemas};
use serde_json::{Value, json};

const USAGE: &str = "usage: fl-ibtool appintents --deployment-target VERSION [--app-name-optional] [--phrases-translated] \
[--library FILE]... [--framework FILE]... [FILE.swiftconstvalues]...";

fn read(path: &str) -> Result<Value, String> {
    let data = fs::read(path).map_err(|error| format!("{path}: {error}"))?;
    serde_json::from_slice(&data).map_err(|error| format!("{path}: {error}"))
}

fn answer(args: &[String]) -> Result<Value, String> {
    let mut modules = Modules::default();
    let (mut minimum_os, mut files) = (None, Vec::new());
    let (mut app_name, mut has_translated_phrases) = (NameRule::Needed, false);
    let mut args = args.iter();
    while let Some(arg) = args.next() {
        let mut value = || args.next().ok_or_else(|| format!("{arg} has no value\n{USAGE}"));
        match arg.as_str() {
            "--deployment-target" => minimum_os = Some(value()?),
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
