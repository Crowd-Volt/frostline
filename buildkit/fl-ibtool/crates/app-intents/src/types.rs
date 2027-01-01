// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/types.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The types that a parameter or a result can have, and their values.

use serde_json::{Value, json};

use super::constants::Constant;
use super::enums::Enum;
use super::known::Known;
use super::system_types::SystemType;
use super::unions::Union;
use super::{Problem, unsupported};

/// A type without `Optional`, `Array` and `Set`.
#[derive(Debug, Clone, Copy)]
pub(super) enum Kind<'a> {
    Text,
    Boolean,
    Integer,
    Decimal,
    Date,
    Link,
    /// What the user looks for in the app.
    Search,
    Enum(&'a Enum<'a>),
    Entity {
        identifier: &'a str,
        /// The full name of its query.
        query: &'a str,
    },
    /// One of several types.
    Union {
        union: &'a Union<'a>,
        cases: &'a Enum<'a>,
    },
    System(SystemType),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Shape {
    One,
    List,
    Set,
}

/// The type of a parameter or a result, such as `[Int]?`.
#[derive(Debug, Clone, Copy)]
pub(super) struct ValueType<'a> {
    pub(super) is_optional: bool,
    pub(super) shape: Shape,
    pub(super) kind: Kind<'a>,
}

pub(super) const OPTIONAL: &str = "Swift.Optional<";
const ARRAY: &str = "Swift.Array<";
const SET: &str = "Swift.Set<";

/// The type in `Swift.Optional<…>`, `Swift.Array<…>` or `Swift.Set<…>`.
pub(super) fn inside<'a>(name: &'a str, outer: &str) -> Option<&'a str> {
    name.strip_prefix(outer)?.strip_suffix('>')
}

/// Whether the type is a list or a set, and the type of its elements.
pub(super) fn split(name: &str) -> (Shape, &str) {
    if let Some(member) = inside(name, ARRAY) {
        (Shape::List, member)
    } else if let Some(member) = inside(name, SET) {
        (Shape::Set, member)
    } else {
        (Shape::One, name)
    }
}

/// Whether this is a list or a set of such types.
pub(super) fn is_nested(name: &str) -> bool {
    let member = ValueType::name_of_member(name);
    split(member).0 != Shape::One
}

impl<'a> ValueType<'a> {
    pub(super) fn of(name: &str, known: &'a Known<'a>) -> Result<Self, Problem> {
        let value = inside(name, OPTIONAL).unwrap_or(name);
        Ok(Self {
            is_optional: value != name,
            shape: split(value).0,
            kind: Kind::of(Self::name_of_member(name), known)?,
        })
    }

    /// The type without `Optional`, `Array` and `Set`.
    pub(super) fn name_of_member(name: &str) -> &str {
        let value = inside(name, OPTIONAL).unwrap_or(name);
        let member = split(value).1;
        inside(member, OPTIONAL).unwrap_or(member)
    }

    /// Whether a value of the type with this name can be `nil`.
    pub(super) fn is_optional(name: &str) -> bool {
        inside(name, OPTIONAL).is_some()
    }

    pub(super) fn describe(self) -> Value {
        match self.shape {
            Shape::One => self.kind.describe(),
            Shape::List => many(&self.kind.describe(), 3),
            Shape::Set => many(&self.kind.describe(), 0),
        }
    }

    /// The identifier of the entity or the enum, or the ones of all cases of a union. `None` when a
    /// value can be something else.
    pub(super) fn identifiers(&self, known: &'a Known<'a>) -> Option<Vec<&'a str>> {
        match self.kind {
            _ if self.shape != Shape::One => None,
            Kind::Enum(it) => Some(vec![it.identifier]),
            Kind::Entity { identifier, .. } => Some(vec![identifier]),
            Kind::Union { union, .. } => {
                let types = union.types.iter();
                let types = types.map(|it| ValueType::of(it, known).ok()?.identifiers(known));
                Some(types.collect::<Option<Vec<_>>>()?.concat())
            }
            _ => None,
        }
    }

    /// The types from which the system makes a value of this type.
    pub(super) fn sources(self) -> Value {
        let all = match self.kind {
            _ if self.shape != Shape::One => vec![],
            Kind::Text => vec![
                Kind::Integer.describe(),
                many(&Kind::Integer.describe(), 3),
                Kind::Text.describe(),
            ],
            Kind::Integer | Kind::Decimal => [Kind::Integer, Kind::Decimal, Kind::Text]
                .map(Kind::describe)
                .to_vec(),
            Kind::Link => [Kind::Link, Kind::Text].map(Kind::describe).to_vec(),
            Kind::System(SystemType::StyledText) => {
                vec![Kind::Text.describe(), self.kind.describe()]
            }
            Kind::Boolean
            | Kind::Date
            // The first kinds of measurements, such as lengths. The later ones are not here.
            | Kind::System(
                SystemType::DateParts
                | SystemType::Placemark
                | SystemType::File
                | SystemType::Measurement(..=7),
            ) => {
                vec![self.kind.describe()]
            }
            Kind::Search
            | Kind::Enum(_)
            | Kind::Entity { .. }
            | Kind::Union { .. }
            | Kind::System(_) => vec![],
        };
        let all = all.into_iter();
        all.map(|it| json!({ "kindValue": 0, "valueType": it }))
            .collect()
    }
}

impl<'a> Kind<'a> {
    fn of(name: &str, known: &'a Known<'a>) -> Result<Self, Problem> {
        Ok(if let Some(it) = known.enums.get(name) {
            Self::Enum(it)
        } else if let Some(it) = known.entity(name) {
            Self::Entity {
                identifier: it.identifier()?,
                query: it.default_query().unwrap_or_default(),
            }
        } else if let Some(it) = known.unions.get(name) {
            let cases = it.as_ref().and_then(|it| known.enums.get(it.cases));
            let (Some(it), Some(cases)) = (it, cases) else {
                return unsupported(format!("the union {name} has a type that is not supported"));
            };
            Self::Union { union: it, cases }
        } else if let Some(it) = Self::of_the_system(name) {
            it
        } else {
            return unsupported(format!("the type {name} is not supported"));
        })
    }

    pub(super) fn of_the_system(name: &str) -> Option<Self> {
        Some(match name {
            "Swift.String" => Self::Text,
            "Swift.Bool" => Self::Boolean,
            "Swift.Int" => Self::Integer,
            "Swift.Double" => Self::Decimal,
            "Foundation.Date" => Self::Date,
            "Foundation.URL" => Self::Link,
            "AppIntents.StringSearchCriteria" => Self::Search,
            _ => Self::System(SystemType::of(name)?),
        })
    }

    pub(super) fn describe(self) -> Value {
        let number = match self {
            Self::Text => 0,
            Self::Boolean => 1,
            Self::Integer => 2,
            Self::Decimal => 7,
            Self::Date => 8,
            Self::Link => 11,
            Self::Search => {
                return json!({ "searchCriteria": { "wrapper": { "typeIdentifier": 0 } } });
            }
            Self::Enum(it) => {
                return json!({ "linkEnumeration": { "wrapper": { "identifier": it.identifier } } });
            }
            Self::Entity { identifier, .. } => {
                return json!({ "entity": { "wrapper": { "typeName": identifier } } });
            }
            Self::Union { union, .. } => return union.value_type.clone(),
            Self::System(it) => return it.describe(),
        };
        json!({ "primitive": { "wrapper": { "typeIdentifier": number } } })
    }
}

fn many(member: &Value, capabilities: u8) -> Value {
    json!({ "array": { "wrapper": { "capabilities": capabilities, "memberValueType": member } } })
}

pub(super) fn integer(value: usize) -> Value {
    json!({ "int": { "wrapper": value } })
}

/// A number with a fraction. Apple's tool writes a whole one without `.0`.
pub(super) fn decimal(value: Constant<'_>) -> Option<Value> {
    const EXACT: f64 = 9_007_199_254_740_992.0;
    let text = value.literal()?;
    let value: f64 = text.parse().ok().or_else(|| hexadecimal(text))?;
    // A number that is too large, such as `1e400`, has no place in JSON.
    if value.is_infinite() {
        return None;
    }
    Some(if value.fract() == 0.0 && value.abs() < EXACT {
        json!(value as i64)
    } else {
        json!(value)
    })
}

/// The value of a text such as `-0x1.8p3`.
fn hexadecimal(text: &str) -> Option<f64> {
    let (sign, digits) = match text.strip_prefix('-') {
        Some(digits) => (-1.0, digits),
        None => (1.0, text),
    };
    let digits = digits.strip_prefix("0x")?;
    let (digits, power) = digits.split_once(['p', 'P']).unwrap_or((digits, "0"));
    let (whole, fraction) = digits.split_once('.').unwrap_or((digits, ""));
    let digits = whole.chars().chain(fraction.chars());
    let digits = digits.map(|it| it.to_digit(16).map(f64::from));
    let digits = digits.reduce(|all, it| Some(all? * 16.0 + it?))??;
    let power = power.parse::<i32>().ok()? - 4 * i32::try_from(fraction.len()).ok()?;
    Some(sign * digits * 2f64.powi(power))
}

/// The value of an argument such as `default:`. Apple's tool leaves out an `Int` in a form such as
/// `0x10`, also in a list.
pub(super) fn metadata(value: Constant<'_>, kind: Kind<'_>) -> Result<Option<Value>, Problem> {
    if let Some(elements) = value.elements() {
        let elements = elements.map(|it| metadata(it, kind));
        let elements: Vec<_> = elements
            .filter_map(Result::transpose)
            .collect::<Result<_, _>>()?;
        return Ok(Some(json!({ "array": { "elements": elements } })));
    }
    if let Kind::Enum(it) = kind
        && let Some((_, raw_value)) = it.case(value)
    {
        return Ok(Some(json!({ "string": { "wrapper": raw_value } })));
    }
    let Some(text) = value.literal() else {
        return unsupported("a default value that is not a literal is not supported");
    };
    Ok(match kind {
        Kind::Text => Some(json!({ "string": { "wrapper": text } })),
        Kind::Boolean => Some(integer(usize::from(value.boolean()?))),
        Kind::Integer => text
            .parse::<i64>()
            .ok()
            .map(|it| json!({ "int": { "wrapper": it } })),
        Kind::Decimal => decimal(value).map(|it| json!({ "double": { "wrapper": it } })),
        _ => return unsupported("a default value of this type is not supported"),
    })
}
