// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/summary.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The description of a `parameterSummary`, the sentence with the parameters of an intent.

use serde_json::{Value, json};

use super::constants::Constant;
use super::known::Known;
use super::types::{Kind, ValueType, decimal};
use super::{Problem, not_constant, unsupported, wrong};

/// A `Summary`, or the choice between several with `When` or `Switch`.
pub(super) fn describe(value: Constant<'_>, known: &Known<'_>) -> Result<Value, Problem> {
    let Some(made) = value.made_type() else {
        return not_constant("parameterSummary");
    };
    match made.split('<').next() {
        Some("AppIntents.IntentParameterSummary") => sentence(value),
        Some("AppIntents.ParameterSummaryWhenCondition") => when(value, known),
        Some("AppIntents.ParameterSummarySwitchCondition") => switch(value, known),
        _ => unsupported(format!("{made} is not supported")),
    }
}

/// `Summary("Add \(\.$text)") { \.$times }`.
fn sentence(value: Constant<'_>) -> Result<Value, Problem> {
    let mut out = json!({ "otherParameterIdentifiers": [] });
    for (label, value) in value.arguments() {
        if label == "table" {
            if let Some(name) = value.literal() {
                out["table"] = json!(name);
            }
        } else if let Some(members) = value.members() {
            let names = members.map(|it| parameter(it?).map(|it| it.0));
            out["otherParameterIdentifiers"] = names.collect::<Result<_, _>>()?;
        } else {
            let names = value.segments().filter_map(Constant::name_of_parameter);
            out["summaryString"] = json!({
                "formatString": value.words()?,
                "parameterIdentifiers": names.collect::<Vec<_>>(),
            });
        }
    }
    Ok(json!({ "actionSummary": { "wrapper": out } }))
}

/// `When(\.$isUrgent, .equalTo, true) { … } otherwise: { … }`.
fn when(value: Constant<'_>, known: &Known<'_>) -> Result<Value, Problem> {
    const OPERATORS: [&str; 9] = [
        "hasAnyValue",
        "notEqualTo",
        "equalTo",
        "lessThan",
        "lessThanOrEqualTo",
        "greaterThan",
        "greaterThanOrEqualTo",
        "oneOf",
        "hasNoValue",
    ];
    let mut arguments = value.arguments().peekable();
    let subject = if arguments.peek().is_some_and(|it| it.0 == "widgetFamily") {
        Subject::WidgetFamily
    } else {
        Subject::parameter(arguments.next().map(|it| it.1), known)?
    };
    let mut arguments = arguments.map(|it| it.1);
    let operator = arguments.next().and_then(Constant::member);
    let Some(operator) = OPERATORS.iter().position(|it| Some(*it) == operator) else {
        return unsupported("its comparison is not supported");
    };
    let mut condition =
        json!({ "comparisonOperator": operator, "parameterIdentifier": subject.name() });
    let mut summaries = Vec::new();
    for value in arguments {
        if value.members().is_some() {
            summaries.push(only_summary(value, known)?);
        } else if let Some(value) = subject.compared(value)? {
            condition["value"] = value;
        }
    }
    if matches!(subject, Subject::WidgetFamily) && condition.get("value").is_none() {
        return wrong("Unable to parse values from 'When(_:values:)'");
    }
    let [when, otherwise] = &*summaries else {
        return unsupported("a condition without two summaries is not supported");
    };
    let all = json!({ "condition": condition, "otherwise": otherwise, "when": when });
    Ok(json!({ "whenClause": { "wrapper": all } }))
}

/// `Switch(\.$size) { Case(.small) { … } DefaultCase { … } }`.
fn switch(value: Constant<'_>, known: &Known<'_>) -> Result<Value, Problem> {
    let mut arguments = value.arguments().map(|it| it.1);
    let subject = match arguments.next() {
        Some(value) if value.case() == Some("widgetFamily") => Subject::WidgetFamily,
        value => Subject::parameter(value, known)?,
    };
    let Some(cases) = arguments.next().and_then(Constant::members) else {
        return unsupported("its cases are not supported");
    };
    let mut described = Vec::new();
    for case in cases {
        let case = case?;
        let made = case.made_type().unwrap_or_default();
        let mut is_default = made.starts_with("AppIntents.ParameterSummaryDefaultCaseCondition<");
        let mut is_known = is_default;
        let mut out = json!({});
        for (_, value) in case.arguments() {
            if value.members().is_some() {
                out["configuration"] = only_summary(value, known)?;
            } else if let Some(value) = subject.compared_in_case(value)? {
                out["value"] = value;
                is_known = true;
            } else if value.elements().is_some() || value.case() == Some(FAMILY_OF_WATCH) {
                // Apple's tool does this with a list that has a value it does not know.
                is_default = true;
                is_known = true;
            }
        }
        out["isDefaultCase"] = json!(is_default);
        // It leaves out a case whose only value it does not know.
        if is_known {
            described.push(out);
        }
    }
    let all = json!({ "cases": described, "parameterIdentifier": subject.name() });
    Ok(json!({ "switchStatement": { "wrapper": all } }))
}

/// What a condition is about.
enum Subject<'a> {
    Parameter {
        name: &'a str,
        kind: Kind<'a>,
    },
    /// The size of the widget that the intent is for.
    WidgetFamily,
}

impl<'a> Subject<'a> {
    fn parameter(value: Option<Constant<'a>>, known: &'a Known<'a>) -> Result<Self, Problem> {
        let (name, of) = parameter(value)?;
        let kind = match ValueType::of(of, known)?.kind {
            Kind::Union { cases, .. } => Kind::Enum(cases),
            kind => kind,
        };
        Ok(Self::Parameter { name, kind })
    }

    fn name(&self) -> &'a str {
        match self {
            Self::Parameter { name, .. } => name,
            Self::WidgetFamily => "system.widgetFamily",
        }
    }

    fn compared(&self, value: Constant<'_>) -> Result<Option<Value>, Problem> {
        match self {
            Self::Parameter { kind, .. } => compared(value, *kind),
            Self::WidgetFamily => match families(value) {
                Some(names) if names.is_empty() => {
                    unsupported("a comparison without a family of iOS is not supported")
                }
                names => Ok(names.and_then(|it| one_or_more(&it))),
            },
        }
    }

    fn compared_in_case(&self, value: Constant<'_>) -> Result<Option<Value>, Problem> {
        match self {
            Self::Parameter { kind, .. } => compared_with_list(value, *kind),
            Self::WidgetFamily => Ok(families(value).and_then(|it| one_or_more(&it))),
        }
    }
}

/// Only a watch has it, and Apple's tool leaves it out.
const FAMILY_OF_WATCH: &str = "accessoryCorner";

/// `.systemSmall`, or `[.systemSmall, .systemLarge]`.
fn families(value: Constant<'_>) -> Option<Vec<&str>> {
    let mut names: Vec<_> = match value.elements() {
        Some(elements) => elements.map(Constant::case).collect::<Option<_>>()?,
        None => vec![value.case()?],
    };
    names.retain(|it| *it != FAMILY_OF_WATCH);
    Some(names)
}

fn one_or_more(names: &[&str]) -> Option<Value> {
    let text = |name: &&str| json!({ "string": { "value": name } });
    match names {
        [] => None,
        [only] => Some(text(only)),
        all => Some(array_of(
            Kind::Text,
            &all.iter().map(text).collect::<Vec<_>>(),
        )),
    }
}

/// The summary in the braces of a condition.
fn only_summary(value: Constant<'_>, known: &Known<'_>) -> Result<Value, Problem> {
    let mut members = value.members().into_iter().flatten();
    match (members.next(), members.next()) {
        (Some(only), None) => describe(only?, known),
        _ => unsupported("a condition with more than one summary is not supported"),
    }
}

/// The name of the parameter in `\.$name`, and its type.
fn parameter<'a>(value: impl Into<Option<Constant<'a>>>) -> Result<(&'a str, &'a str), Problem> {
    let path = value.into().and_then(Constant::key_path);
    path.map_or_else(
        || unsupported("a condition without a parameter is not supported"),
        Ok,
    )
}

/// The value that a parameter is compared with. Apple's tool leaves out one that is not a literal.
fn compared(value: Constant<'_>, kind: Kind<'_>) -> Result<Option<Value>, Problem> {
    if let (Kind::Text, Some(texts)) = (kind, value.elements()) {
        // Only here, a text can have a literal in `\(…)`.
        let texts: Option<Vec<_>> = texts
            .map(|it| Some(json!({ "string": { "value": it.plain_text()? } })))
            .collect();
        return Ok(texts.map(|it| array_of(kind, &it)));
    }
    if value.elements().is_some() {
        return compared_with_list(value, kind);
    }
    if let Kind::Enum(it) = kind {
        return Ok(it.case(value).map(
            |(name, _)| json!({ "enumeration": { "identifier": it.identifier, "value": name } }),
        ));
    }
    let Some(text) = value.literal() else {
        return Ok(None);
    };
    let (name, of, value) = match kind {
        Kind::Text => ("string", "String", Some(json!(text))),
        Kind::Boolean => ("bool", "Bool", value.boolean().ok().map(Value::from)),
        Kind::Integer => ("int", "Int", text.parse::<i64>().ok().map(Value::from)),
        Kind::Decimal => ("double", "Double", decimal(value)),
        Kind::Enum(_)
        | Kind::Entity { .. }
        | Kind::Date
        | Kind::Link
        | Kind::Search
        | Kind::Union { .. }
        | Kind::System(_) => {
            return Ok(None);
        }
    };
    match value {
        Some(value) => Ok(Some(json!({ name: { "value": value } }))),
        None => wrong(format!(
            "Unable to encode value for string '{text}' with type '{of}'"
        )),
    }
}

fn compared_with_list(value: Constant<'_>, kind: Kind<'_>) -> Result<Option<Value>, Problem> {
    let values = match value.elements() {
        Some(elements) => elements.map(|it| compared(it, kind)).collect(),
        None => compared(value, kind).map(|it| Some(vec![it?])),
    };
    Ok(values?.map(|it: Vec<_>| array_of(kind, &it)))
}

fn array_of(kind: Kind<'_>, values: &[Value]) -> Value {
    json!({ "array": { "valueType": kind.describe(), "values": values } })
}
