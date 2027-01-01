// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/execution_targets.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The parts of an app in which the system may run an intent, or find a value for it:
//! `allowedExecutionTargets`.

use serde_json::{Value, json};

use super::constants::{Constant, Type};
use super::{Problem, wrong};

const PROPERTY: &str = "allowedExecutionTargets";

/// Add the parts that the code names. Without them, the system chooses.
pub(super) fn add(out: &mut Value, it: Type<'_>) -> Result<(), Problem> {
    if let Some(property) = it.property(PROPERTY) {
        out["allowedTargets"] = property.read(|value| match value.elements() {
            Some(all) if value.is_array() => all.map(describe).collect(),
            _ => Ok(json!([describe(value)?])),
        })?;
    }
    Ok(())
}

fn describe(value: Constant<'_>) -> Result<Value, Problem> {
    let extension = |of| json!({ "extensionPointIdentifier": of, "type": 3 });
    let Some((_, name)) = value.reference() else {
        return wrong(if value.is_call_of_static_function() {
            "Unsupported function call, use '.bundleIdentifier()'".into()
        } else if value.known(PROPERTY).is_ok() {
            format!("Unexpected value in '{PROPERTY}'")
        } else {
            format!("Unexpected value in '{PROPERTY}': runtimeValue")
        });
    };
    Ok(match name {
        "default" => json!({ "type": 0 }),
        "main" => json!({ "type": 1 }),
        "appIntentsExtension" => extension("com.apple.appintents-extension"),
        "widgetKitExtension" => extension("com.apple.widgetkit-extension"),
        _ => {
            return wrong(format!(
                "Unsupported constant value '{name}' in '{PROPERTY}'"
            ));
        }
    })
}
