// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/intents.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0. Changed: no `if let` in the guard of a match, which Rust 1.92 does not know.
//! The description of an intent and of its parameters.

use serde_json::{Map, Value, json};

use super::availability::availability;
use super::constants::{Constant, NEVER, Property, Type, Wrapper};
use super::entities::query;
use super::known::{Known, OPTIONS};
use super::schemas::{self, Schema};
use super::system_types::SystemType;
use super::types::{Kind, Shape, ValueType, decimal, integer, is_nested, metadata};
use super::{
    Problem, Target, content_types, defaults, display, execution_targets, measurements, names,
    not_generic, protocols, summary, unsupported, wrong,
};

/// The sentence with the parameters, if the code has one.
pub(super) fn add_summary(out: &mut Value, it: Type<'_>, known: &Known<'_>) -> Result<(), Problem> {
    if let Some(property) = it.property("parameterSummary") {
        out["actionConfiguration"] = property.read(|value| summary::describe(value, known))?;
    }
    Ok(())
}

/// The identifier of an intent, and what the system reads about it.
pub(super) fn describe<'a>(
    it: Type<'a>,
    target: Target<'_>,
    known: &Known<'_>,
) -> Result<(&'a str, Value), Problem> {
    not_generic(it)?;
    let identifier = it.identifier_of_intent()?;
    let schema = Schema::of(it, schemas::Kind::Intent)?;
    let is_discoverable = match it.property("isDiscoverable") {
        Some(property) => property.boolean()?,
        None => !it.conforms_to("SnippetIntent"),
    };
    let opens_app = protocols::opens_app(it)?;
    let modes = match (it.property("supportedModes"), opens_app) {
        (Some(property), _) => property.read(modes)?,
        (None, true) if protocols::continues_in_app(it) => FOREGROUND_LATER,
        (None, false) if protocols::continues_in_app(it) => FOREGROUND_IF_NEEDED,
        (None, true) => FOREGROUND,
        (None, false) => BACKGROUND,
    };
    let policy = it.property("authenticationPolicy");
    let mut parameters = Vec::new();
    for property in it.properties() {
        let name = property.name();
        let Some(wrapper) = property.wrapper() else {
            continue;
        };
        match wrapper.name() {
            "IntentParameter" => {
                let has_default = wrapper.arguments().any(|it| it.0 == "default");
                parameters.push(property.read(|_| {
                    protocols::check_parameter(it, property, has_default, target)?;
                    parameter(property, wrapper, schema, known)
                })?);
            }
            // The app gives itself the value.
            "AppDependency" => {}
            _ => {
                return unsupported(format!("the property wrapper of '{name}' is not supported"));
            }
        }
    }
    let (availability, is_newer) = availability(it, target.minimum_os);
    // The system cannot look for a type by its name on a version that does not have the type.
    let old_mangled_name = if is_newer { "" } else { it.mangled_name() };
    let title = it.property("title");
    if title.is_none() && schema.is_none() {
        return unsupported("the compiler does not say what its title is");
    }
    let is_assistant_only = schemas::is_assistant_only(it, schema)?;
    let mut out = json!({
        "assistantDefinedSchemaTraits": [],
        "assistantDefinedSchemas": schema.map_or_else(|| json!([]), Schema::describe),
        "authenticationPolicy": match policy {
            Some(property) => property.read(authentication)?,
            None => 0,
        },
        "availabilityAnnotations": availability,
        "effectiveBundleIdentifiers": [],
        "fullyQualifiedTypeName": it.name(),
        "identifier": identifier,
        "isAuthPolExplicit": policy.is_some(),
        "isDiscoverable": is_discoverable && !is_assistant_only,
        "mangledTypeName": old_mangled_name,
        "mangledTypeNameByBundleIdentifier": {},
        "mangledTypeNameByBundleIdentifierV2": {},
        "mangledTypeNameV2": it.mangled_name(),
        "openAppWhenRun": modes & (FOREGROUND | FOREGROUND_LATER) != 0,
        "outputFlags": 0,
        "parameters": parameters,
        "presentationStyle": 0,
        "requiredCapabilities": [],
        "supportedModes": modes,
        "typeSpecificMetadata": [],
        "visibilityMetadata": {
            "assistantOnly": is_assistant_only,
            "isDiscoverable": is_discoverable,
        },
    });
    if let Some(title) = title {
        out["title"] = title.read(Constant::localized)?;
    }
    if let Some(name) = schema.and_then(Schema::trait_of_target)
        && let Some(target) = it.properties().find(|it| it.name() == "target")
        && let Kind::Entity { identifier, .. } = ValueType::of(target.type_name(), known)?.kind
    {
        out["assistantDefinedSchemaTraits"] = json!([{ name: { "entityIdentifier": identifier } }]);
    }
    let continues_in_app = modes & (FOREGROUND_LATER | FOREGROUND_IF_NEEDED) != 0;
    protocols::add(&mut out, it, continues_in_app, target)?;
    if let Some(name) = it.old_class()? {
        out["customIntentClassName"] = json!(name);
    }
    if it.conforms_to("DeprecatedAppIntent") {
        out["deprecationMetadata"] = protocols::deprecation(it, known)?;
    }
    if let Some(text) = display::description(it, "description")? {
        out["descriptionMetadata"] = text;
    }
    execution_targets::add(&mut out, it)?;
    add_result(&mut out, it, known)?;
    Ok((identifier, out))
}

const BACKGROUND: u8 = 1;
pub(super) const FOREGROUND: u8 = 2;
const FOREGROUND_LATER: u8 = 4;
const FOREGROUND_IF_NEEDED: u8 = 8;

/// The bits of `supportedModes`, such as `[.background, .foreground(.dynamic)]`.
pub(super) fn modes(value: Constant<'_>) -> Result<u8, Problem> {
    if let Some(elements) = value.elements() {
        let mut all = 0;
        for one in elements {
            if one.is_made() || one.elements().is_some() {
                return wrong("Unknown value in 'supportedModes'");
            }
            let mode = modes(one)?;
            let foreground = (all | mode) & !BACKGROUND;
            if foreground.count_ones() > 1 {
                return wrong("Distinct foreground values cannot be combined in 'supportedModes'");
            }
            all |= mode;
        }
        return Ok(if all == 0 { BACKGROUND } else { all });
    }
    if value.is_made() {
        return wrong("Property 'supportedModes' requires an 'IntentModes' literal");
    }
    let value = value.known("supportedModes")?;
    let argument = value.arguments().next().and_then(|(_, it)| it.member());
    match (value.member(), argument) {
        (Some("background"), None) => Ok(BACKGROUND),
        (Some("foreground"), None | Some("immediate")) => Ok(FOREGROUND),
        (Some("foreground"), Some("deferred")) => Ok(FOREGROUND_LATER),
        (Some("foreground"), Some("dynamic")) => Ok(FOREGROUND_IF_NEEDED),
        _ => unsupported("this value of supportedModes is not supported"),
    }
}

fn authentication(value: Constant<'_>) -> Result<usize, Problem> {
    const POLICIES: [&str; 3] = [
        "alwaysAllowed",
        "requiresAuthentication",
        "requiresLocalDeviceAuthentication",
    ];
    let name = "authenticationPolicy";
    number_of(value.known(name)?, &POLICIES, name)
}

/// The place of a case in the list of all cases, which is its number in the description.
fn number_of(value: Constant<'_>, cases: &[&str], what: &str) -> Result<usize, Problem> {
    let place = value
        .member()
        .and_then(|name| cases.iter().position(|it| *it == name));
    place.map_or_else(
        || unsupported(format!("this value of {what} is not supported")),
        Ok,
    )
}

// The bits of what `perform()` gives back beside a value.
const OPENS_INTENT: u8 = 1;
const SHOWS_VIEW: u8 = 2;
const HAS_DIALOG: u8 = 4;

/// What `perform()` gives back.
fn add_result(out: &mut Value, it: Type<'_>, known: &Known<'_>) -> Result<(), Problem> {
    let Some(result) = it.associated("PerformResult") else {
        return unsupported("the compiler does not say what perform() returns");
    };
    // The system never runs an intent that is only the settings of a widget.
    if result.name() == NEVER {
        out["outputFlags"] = json!(8);
        // The system opens the address of such an intent, so it needs no perform().
        if !it.conforms_to("URLRepresentableIntent") {
            out["isDiscoverable"] = json!(false);
        }
        return Ok(());
    }
    let mut flags = 0;
    if let Some([_, parts @ ..]) = result.result_container() {
        let parts = parts.iter().zip([OPENS_INTENT, SHOWS_VIEW, HAS_DIALOG]);
        flags = parts.filter(|(it, _)| **it != NEVER).map(|it| it.1).sum();
    } else if !result.name().starts_with("some ") {
        return unsupported(format!(
            "perform() returns {}, which is not supported",
            result.name()
        ));
    }
    for protocol in result.protocols() {
        flags |= match protocol.strip_prefix("AppIntents.") {
            Some("IntentResult" | "ReturnsValue") => 0,
            Some("OpensIntent") => OPENS_INTENT,
            Some("ShowsSnippetView") => SHOWS_VIEW,
            Some("ProvidesDialog") => HAS_DIALOG,
            Some("ShowsSnippetIntent") => 32,
            _ => {
                return unsupported(format!(
                    "perform() returns {protocol}, which is not supported"
                ));
            }
        };
    }
    out["outputFlags"] = json!(flags);
    if let Some(value) = result.value_of_result() {
        if is_nested(value) {
            return wrong("Nested collections cannot be used in ReturnsValue");
        }
        out["outputType"] = ValueType::of(value, known)?.describe();
    }
    Ok(())
}

const HAS_QUERY: u8 = 4;
const HAS_OPTIONS: u8 = 8;

const FILE_TYPES: &str = "LNValueTypeMetadataKeyFileSupportedTypes";

/// `@Parameter(title: "Name", default: "x") var name: String`.
fn parameter(
    property: Property<'_>,
    wrapper: Wrapper<'_>,
    schema: Option<Schema>,
    known: &Known<'_>,
) -> Result<Value, Problem> {
    let name = property.name();
    let refuse =
        |what: &str| unsupported(format!("{what} of the parameter '{name}' is not supported"));
    let of = ValueType::of(property.type_name(), known)?;
    let mut out = json!({
        "dynamicOptionsSupport": 0,
        "inputConnectionBehavior": 0,
        "isInput": false,
        "isOptional": of.is_optional,
        "name": name,
        "resolvableInputTypes": of.sources(),
        "valueType": of.describe(),
    });
    // The system has titles for a schema.
    if schema.is_none() {
        out["title"] = json!({ "alternatives": [], "key": names::title(name) });
    }
    if let Kind::Entity { query, .. } = of.kind {
        out["dynamicOptionsSupport"] = json!(known.options(query));
    }
    if wrapper.has_unknown("size") {
        return wrong(
            "Expected a dictionary literal or direct initialization of 'IntentCollectionSize'",
        );
    }
    let mut capabilities = 0;
    let mut details = Map::new();
    if schema.is_some_and(|it| it.has_default(name)) {
        capabilities |= defaults::HAS_DEFAULT;
        defaults::add_of_schema(&mut details, of);
    }
    if let (Kind::System(SystemType::Measurement(kind)), Shape::One) = (of.kind, of.shape) {
        details.extend(measurements::details(kind));
    }
    for (label, value) in wrapper.arguments() {
        let measured = match of.kind {
            Kind::System(SystemType::Measurement(kind))
                if !matches!(label, "title" | "description" | "defaultValue") =>
            {
                measurements::argument((kind, of.shape), label, value)?
            }
            _ => None,
        };
        match label {
            "title" => out["title"] = value.localized()?,
            "description" => out["parameterDescription"] = value.localized()?,
            "defaultValue" => {
                let Some(number) = decimal(value) else {
                    return refuse("the defaultValue");
                };
                capabilities |= defaults::HAS_DEFAULT;
                let number = json!({ "double": { "wrapper": number } });
                details.insert(defaults::DEFAULT.into(), number);
            }
            _ if measured.is_some() => {
                details.extend(measured.map(|(key, value)| (key.into(), value)));
            }
            "default" => capabilities |= defaults::add(&mut details, value, of, known)?,
            "inclusiveRange" => add_range(&mut details, value)?,
            "size" => {
                let sizes = json!({ "collectionSizes": { "sizes": sizes(value)? } });
                details.insert("LNValueTypeMetadataKeyCollectionSizes".into(), sizes);
            }
            "controlStyle" => {
                let style = number_of(value, &["stepper", "field", "slider"], label)?;
                details.insert(
                    "LNValueTypeMetadataKeyNumberControlStyle".into(),
                    integer(style),
                );
            }
            "kind" => {
                let kind = number_of(value, &["date", "time", "dateTime"], label)?;
                details.insert("LNValueTypeMetadataKeyDateFormat".into(), integer(kind));
            }
            "displayStyle" => {
                let style = number_of(value, &["name", "address", "city"], label)?;
                details.insert(
                    "LNValueTypeMetadataKeyCLPlacemarkDisplayStyle".into(),
                    integer(style),
                );
            }
            "defaultUnit" if matches!(of.kind, Kind::System(_)) && value.case().is_some() => {
                details.insert(
                    "LNValueTypeMetadataKeyMeasurementDefaultUnitSymbol".into(),
                    json!({ "string": { "wrapper": value.case() } }),
                );
            }
            "mode" if value.case().is_some() => {
                details.insert(
                    "LNValueTypeMetadataKeyPersonParameterMode".into(),
                    json!({ "string": { "wrapper": value.case() } }),
                );
            }
            "currencyCodes" => {
                let codes = metadata(value, Kind::Text)?;
                let key = "LNValueTypeMetadataKeyCurrencyAmountCurrencyCodes";
                details.extend(codes.map(|it| (key.into(), it)));
            }
            "supportedTypeIdentifiers" => {
                let types = metadata(value, Kind::Text)?;
                details.extend(types.map(|it| (FILE_TYPES.into(), it)));
            }
            "supportedContentTypes" => {
                let mut types = Vec::new();
                for it in content_types::identifiers(value)? {
                    let it = json!({ "string": { "wrapper": it } });
                    if !types.contains(&it) {
                        types.push(it);
                    }
                }
                if !types.is_empty() {
                    let types = json!({ "array": { "elements": types } });
                    details.insert(FILE_TYPES.into(), types);
                }
            }
            "displayName" => {
                for (label, value) in value.arguments() {
                    let key = match label {
                        "true" => "LNValueTypeMetadataKeyBoolTrueDisplayName",
                        "false" => "LNValueTypeMetadataKeyBoolFalseDisplayName",
                        _ => return refuse("the displayName"),
                    };
                    let text = json!({
                        "staticDeferredLocalizedString": { "wrapper": value.localized()? }
                    });
                    details.insert(key.to_string(), text);
                }
            }
            "inputOptions" => add_text_options(&mut details, value)?,
            "inputConnectionBehavior" => {
                let cases = ["default", "never", "connectToPreviousIntentResult"];
                let behavior = number_of(value, &cases, label)?;
                out["inputConnectionBehavior"] = json!(behavior);
                out["isInput"] = json!(behavior == 2);
            }
            "supportedValues" if matches!(of.kind, Kind::Enum(_)) => {
                let Kind::Enum(of_enum) = of.kind else {
                    continue;
                };
                let mut values = value.elements().into_iter().flatten();
                if values.any(|it| of_enum.case(it).is_none()) {
                    return wrong("Expected an enum, but got unrecognized value instead");
                }
                if let Some(values) = metadata(value, of.kind)? {
                    let key = "LNValueTypeMetadataKeyLinkEnumerationSupportedValues";
                    details.insert(key.into(), values);
                }
            }
            "query" => {
                capabilities |= HAS_QUERY;
                let query = find_query(value, known)?;
                out["queryIdentifier"] = json!(query);
                out["dynamicOptionsSupport"] = json!(known.options(query));
            }
            "optionsProvider" => {
                capabilities |= HAS_OPTIONS;
                out["dynamicOptionsSupport"] = json!(OPTIONS);
            }
            // The app itself asks with these texts.
            "requestValueDialog" | "requestDisambiguationDialog" => {}
            _ => return refuse(&format!("the argument '{label}'")),
        }
    }
    out["capabilities"] = json!(capabilities);
    let details = details.into_iter();
    out["typeSpecificMetadata"] = details
        .flat_map(|(key, value)| [json!(key), value])
        .collect();
    Ok(out)
}

/// The query in `query: OldNotes()`.
fn find_query<'a>(value: Constant<'a>, known: &Known<'_>) -> Result<&'a str, Problem> {
    let name = query(value)?;
    if known.has_query(name) {
        return Ok(name);
    }
    unsupported(format!("the query {name} is not supported"))
}

/// `size: 3`, or `size: [.systemSmall: 2, .systemLarge: 6]` for each size of a widget.
fn sizes(value: Constant<'_>) -> Result<Value, Problem> {
    let Some(entries) = value.entries() else {
        return Ok(json!({ "*": size(value)? }));
    };
    let sizes = entries.map(|(family, value)| match family.case() {
        Some(name) => Ok((name.to_string(), size(value)?)),
        None => unsupported("a size for a widget that is not a case is not supported"),
    });
    sizes.collect::<Result<Map<_, _>, _>>().map(Value::Object)
}

/// `3`, or `IntentCollectionSize(min: 1, max: 3)`.
fn size(value: Constant<'_>) -> Result<Value, Problem> {
    if let Some(text) = value.literal() {
        return match text.parse::<i64>() {
            Ok(exactly) => Ok(json!({ "min": exactly, "max": exactly })),
            Err(_) => wrong(format!("Expected an Int literal, but got '{text}'")),
        };
    }
    if value.made_type() != Some("AppIntents.IntentCollectionSize") {
        return wrong(
            "Expected an Int literal, or direct initialization of 'IntentCollectionSize'",
        );
    }
    let argument = |name: &str| {
        let value = value.arguments().find(|it| it.0 == name)?.1;
        value.literal()?.parse::<i64>().ok()
    };
    let exactly = argument("exactly");
    match (argument("min").or(exactly), argument("max").or(exactly)) {
        (Some(min), Some(max)) => Ok(json!({ "min": min, "max": max })),
        _ => wrong("Expected 'min' and 'max' parameters, or 'exactly' parameter to be defined"),
    }
}

/// `inclusiveRange: (1, 9)`.
fn add_range(details: &mut Map<String, Value>, value: Constant<'_>) -> Result<(), Problem> {
    let ends: Option<Vec<_>> = value
        .elements()
        .and_then(|elements| elements.map(decimal).collect());
    let Some([low, high]) = ends.as_deref() else {
        return unsupported("an inclusiveRange that is not two numbers is not supported");
    };
    let names = ["RangeType", "LowerBound", "UpperBound"];
    let number = |it: &Value| json!({ "double": { "wrapper": it } });
    for (name, value) in names.iter().zip([integer(0), number(low), number(high)]) {
        details.insert(format!("LNValueTypeMetadataKeyNumber{name}"), value);
    }
    Ok(())
}

/// `inputOptions: String.IntentInputOptions(keyboardType: .URL, multiline: true)`.
fn add_text_options(details: &mut Map<String, Value>, value: Constant<'_>) -> Result<(), Problem> {
    const KEYBOARDS: [&str; 5] = [
        "asciiCapable",
        "numbersAndPunctuation",
        "URL",
        "numberPad",
        "default",
    ];
    const CAPITALS: [&str; 4] = ["none", "words", "sentences", "allCharacters"];
    if value.made_type() != Some("Swift.String.IntentInputOptions") {
        return unsupported("these inputOptions are not supported");
    }
    for (label, value) in value.arguments() {
        let (name, value) = match label {
            "keyboardType" => ("KeyboardType", number_of(value, &KEYBOARDS, label)?),
            "capitalizationType" => ("CapitalizationType", number_of(value, &CAPITALS, label)?),
            "multiline" => ("Multiline", usize::from(value.boolean()?)),
            "autocorrect" => ("Autocorrect", usize::from(value.boolean()?)),
            "smartQuotes" => ("SmartQuotes", usize::from(value.boolean()?)),
            "smartDashes" => ("SmartDashes", usize::from(value.boolean()?)),
            _ => return unsupported(format!("'{label}' in inputOptions is not supported")),
        };
        details.insert(
            format!("LNValueTypeMetadataKeyString{name}"),
            integer(value),
        );
    }
    Ok(())
}
