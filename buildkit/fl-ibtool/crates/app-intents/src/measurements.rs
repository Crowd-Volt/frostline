// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/measurements.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The kinds of measurements, such as lengths, with their units.

use serde_json::{Value, json};

use super::constants::Constant;
use super::types::{Shape, integer};
use super::{Problem, unsupported};

/// The units, made by `scripts/record-app-intents.sh`. Each line has the kind, its number, the name
/// of the unit in Swift, and the symbol, which can have a space in it.
const UNITS: &str = include_str!("units.txt");

struct Unit {
    kind: &'static str,
    number: u8,
    name: &'static str,
    symbol: &'static str,
}

fn units() -> impl Iterator<Item = Unit> {
    let lines = UNITS.lines().filter(|it| !it.starts_with('#'));
    lines.filter_map(|it| {
        let mut parts = it.splitn(4, ' ');
        Some(Unit {
            kind: parts.next()?,
            number: parts.next()?.parse().ok()?,
            name: parts.next()?,
            symbol: parts.next()?,
        })
    })
}

/// The kind in `Foundation.Measurement<Foundation.UnitLength>`, which is `Length`.
pub(super) fn name(type_name: &str) -> Option<&str> {
    let name = type_name.strip_prefix("Foundation.Measurement<Foundation.Unit")?;
    name.strip_suffix('>')
}

/// The number of the kind in the name of a type.
pub(super) fn kind(type_name: &str) -> Option<u8> {
    let name = name(type_name)?;
    units().find(|it| it.kind == name).map(|it| it.number)
}

const ADJUSTS_FOR_LOCALE: &str = "LNValueTypeMetadataKeyMeasurementUnitAdjustsForLocale";

/// What the description says about each parameter of this kind.
pub(super) fn details(kind: u8) -> [(String, Value); 2] {
    let key = "LNValueTypeMetadataKeyMeasurementUnitType";
    [
        (key.into(), integer(kind.into())),
        (ADJUSTS_FOR_LOCALE.into(), integer(0)),
    ]
}

/// What the description says about an argument that only a measurement has, such as
/// `unit: .meters`.
pub(super) fn argument(
    (kind, shape): (u8, Shape),
    label: &str,
    value: Constant<'_>,
) -> Result<Option<(&'static str, Value)>, Problem> {
    let unit = || unit(kind, shape, value.case().unwrap_or_default());
    let yes_or_no = || Ok::<_, Problem>(integer(value.boolean()?.into()));
    Ok(Some(match label {
        "unit" => ("LNValueTypeMetadataKeyMeasurementUnitSymbol", unit()?),
        "defaultUnit" => (
            "LNValueTypeMetadataKeyMeasurementDefaultUnitSymbol",
            unit()?,
        ),
        "unitAdjustForLocale" | "defaultUnitAdjustForLocale" => (ADJUSTS_FOR_LOCALE, yes_or_no()?),
        "supportsNegativeNumbers" => (
            "LNValueTypeMetadataKeyMeasurementSupportsNegativeNumbers",
            yes_or_no()?,
        ),
        _ => return Ok(None),
    }))
}

/// A unit, as the description has it: its symbol for one value, and its name in Swift for a list or a
/// set.
fn unit(kind: u8, shape: Shape, name: &str) -> Result<Value, Problem> {
    let Some(unit) = units().find(|it| it.number == kind && it.name == name) else {
        return unsupported(format!("the unit '{name}' is not supported"));
    };
    let text = match shape {
        Shape::One => unit.symbol,
        _ => unit.name,
    };
    Ok(json!({ "string": { "wrapper": text } }))
}

#[test]
fn a_unit_that_is_not_known_is_refused() {
    let length = |name| unit(1, Shape::One, name).ok();
    assert!(length("meters").is_some());
    // It is the unit of another kind.
    assert!(length("kilograms").is_none());
}
