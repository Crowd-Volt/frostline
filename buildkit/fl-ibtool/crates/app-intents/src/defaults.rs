// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/defaults.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The default value of a parameter, `default:`.

use serde_json::{Map, Value, json};

use super::addresses;
use super::constants::Constant;
use super::known::Known;
use super::system_types::SystemType;
use super::types::{Kind, Shape, ValueType, decimal, metadata};
use super::{Problem, unions, unsupported, wrong};

pub(super) const HAS_DEFAULT: u8 = 1;
/// There is a default value, and the description does not always say which.
const HAS_OTHER_DEFAULT: u8 = 2;

pub(super) const DEFAULT: &str = "LNValueTypeSpecificMetadataKeyDefaultValue";

/// Add what the description says about the value, and give the capability of the parameter.
pub(super) fn add(
    details: &mut Map<String, Value>,
    value: Constant<'_>,
    of: ValueType<'_>,
    known: &Known<'_>,
) -> Result<u8, Problem> {
    let is_empty = value.elements().is_some_and(|mut it| it.next().is_none());
    let default = match of.kind {
        Kind::Union { .. } => {
            if value.case().is_none() && value.elements().is_none() {
                return wrong(format!(
                    "Expected a @UnionValue case or an array of @UnionValue cases for the \
                     default value of parameter 'default' of type '{}'",
                    value.own_type()
                ));
            }
            unions::default_value(value, of.kind, known)
        }
        Kind::Link => {
            details.insert(DEFAULT.into(), links(value)?);
            return Ok(HAS_OTHER_DEFAULT);
        }
        Kind::System(SystemType::Duration) if of.shape == Shape::One => {
            let Some((unit, number)) = duration(value)? else {
                return Ok(HAS_OTHER_DEFAULT);
            };
            let key = "LNValueTypeMetadataKeyMeasurementUnitType";
            details.insert(key.into(), unit);
            Some(number)
        }
        Kind::System(SystemType::Measurement(_)) => match value.elements() {
            Some(mut elements) => match elements.next() {
                None => Some(list(vec![])),
                Some(_) => {
                    return wrong(
                        "Expected a literal value in list of literals, but got unrecognized value \
                         instead",
                    );
                }
            },
            None => {
                return wrong(
                    "Expected either a literal or array of literals, but got unexpected value \
                     instead",
                );
            }
        },
        Kind::Date | Kind::System(_) | Kind::Entity { .. } => {
            let says_so = match of.kind {
                Kind::System(it) => it.has_empty_default(),
                Kind::Entity { .. } => true,
                _ => false,
            };
            (is_empty && says_so).then(|| list(vec![]))
        }
        Kind::Text
        | Kind::Boolean
        | Kind::Integer
        | Kind::Decimal
        | Kind::Search
        | Kind::Enum(_) => {
            if let Some(value) = metadata(value, of.kind)? {
                details.insert(DEFAULT.into(), value);
            }
            return Ok(HAS_DEFAULT);
        }
    };
    Ok(match default {
        Some(value) => {
            details.insert(DEFAULT.into(), value);
            HAS_DEFAULT
        }
        None => HAS_OTHER_DEFAULT,
    })
}

/// Add the default value of a schema. Apple's tool only says it for a list and a set.
pub(super) fn add_of_schema(details: &mut Map<String, Value>, of: ValueType<'_>) {
    let name = match of.shape {
        Shape::One => return,
        Shape::List => "array",
        Shape::Set => "set",
    };
    details.insert(DEFAULT.into(), json!({ name: { "elements": [] } }));
}

fn list(elements: Vec<Value>) -> Value {
    json!({ "array": { "elements": elements } })
}

/// The addresses in `URL(string: "https://example.com")!`, or in a list of such values. Apple's tool
/// writes a single one without the list, and an empty list for any other value.
fn links(value: Constant<'_>) -> Result<Value, Problem> {
    let mut all = Vec::new();
    if let Some(elements) = value.elements() {
        for it in elements {
            if it.is_call_of_function() {
                return wrong("Expected an initializer for a 'URL' object");
            }
            all.extend(link(it)?);
        }
    } else {
        all.extend(link(value)?);
    }
    Ok(match <[Value; 1]>::try_from(all) {
        Ok([only]) => only,
        Err(all) => list(all),
    })
}

fn link(value: Constant<'_>) -> Result<Option<Value>, Problem> {
    if value.made_type().is_none() {
        return Ok(None);
    }
    match value.arguments().next().and_then(|it| it.1.literal()) {
        Some(text) => {
            let address = addresses::address(text)?;
            Ok(address.map(|it| json!({ "url": { "wrapper": it } })))
        }
        None => wrong("Expected a literal string to initialize 'URL' object"),
    }
}

/// The unit and the number of `.seconds(5)`.
fn duration(value: Constant<'_>) -> Result<Option<(Value, Value)>, Problem> {
    let is_call = value.made_type().is_some() || value.is_call_of_static_function();
    if is_call && !value.has_plain_arguments() {
        return wrong(
            "Expected either a literal or array of literals, but got unexpected value instead",
        );
    }
    let arguments: Vec<_> = value.arguments().collect();
    let unit = |it: &str| json!({ "string": { "wrapper": it } });
    let number = |it| match decimal(it) {
        Some(it) => Ok(json!({ "double": { "wrapper": it } })),
        None => unsupported("a default value that is not a number is not supported"),
    };
    Ok(match (value.member(), arguments.as_slice()) {
        (Some(name @ ("seconds" | "milliseconds" | "microseconds")), [(_, it)]) => {
            Some((unit(name), number(*it)?))
        }
        (
            None,
            [
                ("secondsComponent", seconds),
                ("attosecondsComponent", attoseconds),
            ],
        ) => Some((
            list(vec![unit("seconds"), unit("attoseconds")]),
            list(vec![number(*seconds)?, number(*attoseconds)?]),
        )),
        _ => None,
    })
}
