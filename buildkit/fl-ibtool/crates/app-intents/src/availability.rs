// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/availability.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! From which version of a system on a type is there.

use serde_json::{Map, Value, json};

use super::constants::Type;

/// The first two numbers of a version. One with three is for another rule in Apple's tool.
fn major_and_minor(version: &str) -> Option<(u32, u32)> {
    let mut parts = version.split('.');
    let major = parts.next()?.parse().ok()?;
    let minor = parts.next().map_or(Some(0), |it| it.parse().ok())?;
    parts.next().is_none().then_some((major, minor))
}

/// Whether the oldest iOS of the app is this version or a later one.
pub(super) fn is_at_least(minimum_os: &str, version: (u32, u32)) -> bool {
    let mut parts = minimum_os.split('.').map(|it| it.parse().unwrap_or(0));
    (parts.next().unwrap_or(0), parts.next().unwrap_or(0)) >= version
}

/// Whether the oldest iOS of the app does not have a type.
fn is_newer(introduced: Option<&str>, minimum_os: &str) -> bool {
    // Apple's tool compares the two as decimal numbers: 17.10 is 17.1, and with 16.6.1 no type is
    // newer.
    let number = |it: &str| it.parse::<f64>().ok();
    let major = minimum_os.split('.').next().and_then(number);
    // It counts from iOS 16, the first one with App Intents.
    let minimum = if major < Some(16.0) {
        Some(16.0)
    } else {
        number(minimum_os)
    };
    // From 17.2 on, which is before 17.10 here, no type is newer.
    let has_all = major_and_minor(minimum_os) >= Some((17, 2));
    match (introduced.and_then(number), minimum) {
        (Some(introduced), Some(minimum)) => !has_all && introduced > minimum,
        _ => false,
    }
}

/// The lowest version for a system, when the type has more than one `@available` for it.
fn introduced<'a>(it: Type<'a>, platform: &str) -> Option<&'a str> {
    let all = it.availability().iter();
    all.filter(|it| it["platform"] == platform)
        .filter_map(|it| it["introducedVersion"].as_str())
        .min_by_key(|it| {
            let parts = it.split('.').map(|it| it.parse().unwrap_or(0));
            parts.collect::<Vec<u32>>()
        })
}

/// The name of a system in the description, and the version from which on it finds a type that an
/// older one does not have.
fn system(platform: &str) -> Option<(&'static str, Option<(u32, u32)>)> {
    Some(match platform {
        "iOS" => ("LNPlatformNameIOS", Some((17, 2))),
        "macOS" => ("LNPlatformNameMACOS", Some((14, 2))),
        "tvOS" => ("LNPlatformNameTVOS", Some((17, 2))),
        "watchOS" => ("LNPlatformNameWATCHOS", Some((10, 2))),
        "visionOS" => ("LNPlatformNameVISIONOS", None),
        "*" => (ANY_SYSTEM, None),
        _ => return None,
    })
}

const ANY_SYSTEM: &str = "LNPlatformNameWildcard";

/// The versions in the `@available` of a type, and whether the type is newer than the oldest iOS of
/// the app.
pub(super) fn availability(it: Type<'_>, minimum_os: &str) -> (Value, bool) {
    let is_newer = is_newer(introduced(it, "iOS"), minimum_os);
    (annotations(it, is_newer), is_newer)
}

/// The versions in the `@available` of a type, as they are in the code.
pub(super) fn versions(it: Type<'_>) -> Value {
    annotations(it, false)
}

/// The versions in an `if #available`.
pub(super) fn conditions(systems: &[Value]) -> Value {
    let mut out = json!({ ANY_SYSTEM: { "introducedVersion": "*" } });
    for it in systems {
        if let Some((name, _)) = it["platform"].as_str().and_then(system) {
            out[name] = json!({ "introducedVersion": it["minVersion"] });
        }
    }
    out
}

fn annotations(it: Type<'_>, is_newer: bool) -> Value {
    let version = |it: &Value, key: &str| it[key].as_str().map(str::to_string);
    let mut out = json!({ ANY_SYSTEM: { "introducedVersion": "*" } });
    for line in it.availability() {
        let platform = line["platform"].as_str().unwrap_or_default();
        let Some((name, first)) = system(platform) else {
            continue;
        };
        let mut versions = Map::new();
        if let Some(introduced) = introduced(it, platform) {
            let raised = first.filter(|first| {
                let given = major_and_minor(introduced);
                is_newer && given.is_some_and(|it| it.0 == first.0 && it < *first)
            });
            let introduced =
                raised.map_or(introduced.to_string(), |it| format!("{}.{}", it.0, it.1));
            versions.insert("introducedVersion".into(), json!(introduced));
        }
        let ends = [
            ("deprecatedVersion", "isDeprecated"),
            ("obsoletedVersion", "isUnavailable"),
        ];
        for (key, always) in ends {
            let from_the_start = || (line[always] == true).then(|| "*".to_string());
            if let Some(version) = version(line, key).or_else(from_the_start) {
                versions.insert(key.into(), json!(version));
            }
        }
        let all = &mut out[name];
        if name == ANY_SYSTEM || all.is_null() {
            *all = json!({});
        }
        for (key, version) in versions {
            all[key] = version;
        }
    }
    out
}
