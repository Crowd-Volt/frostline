// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/unions.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! A `@UnionValue`: a value that has one of several types. The macro also makes an enum of its cases,
//! which is in the description like another enum.

use std::collections::BTreeMap;

use serde_json::{Value, json};
use unicode_normalization::UnicodeNormalization;
use unicode_normalization::char::is_combining_mark;

use super::constants::{Constant, Type};
use super::known::Known;
use super::types::{Kind, Shape, ValueType, metadata};

#[derive(Debug)]
pub(super) struct Union<'a> {
    /// The full name of the enum of its cases.
    pub(super) cases: &'a str,
    /// The full name of the type of each case.
    pub(super) types: Vec<&'a str>,
    /// The type of a parameter with such a value.
    pub(super) value_type: Value,
}

/// The unions with their full names. One without a description has a type that is not supported.
pub(super) type Unions<'a> = BTreeMap<&'a str, Option<Union<'a>>>;

/// The enum of the cases of a union.
pub(super) fn cases(union: Type<'_>) -> Option<&str> {
    Some(union.associated("Cases")?.name())
}

/// Describe the unions. Apple's tool does it in the order of their names and leaves out a type that is
/// a later union, so that a union never has itself in it.
pub(super) fn describe<'a>(all: &[Type<'a>], known: &mut Known<'a>) {
    let mut all = all.to_vec();
    all.sort_by_cached_key(|it| sort_key(it.name()));
    known.unions = Unions::new();
    for (index, it) in all.iter().enumerate() {
        let described = union(*it, &all[index..], known);
        known.unions.insert(it.name(), described);
    }
}

fn union<'a>(it: Type<'a>, later: &[Type<'_>], known: &Known<'_>) -> Option<Union<'a>> {
    let cases = cases(it)?;
    let identifier = known.enums.get(cases)?.identifier;
    let types = it.property("allIntentValueTypes")?.value().elements()?;
    let types: Vec<_> = types.map(Constant::type_name).collect();
    let earlier = types.iter().filter(|name| {
        let member = ValueType::name_of_member(name);
        later.iter().all(|it| it.name() != member)
    });
    let described = earlier.map(|name| Some(ValueType::of(name, known).ok()?.describe()));
    let value_type = json!({ "alternative": { "wrapper": {
        "appEnumIdentifier": identifier,
        "memberValueTypes": described.collect::<Option<Vec<_>>>()?,
    } } });
    Some(Union {
        cases,
        types,
        value_type,
    })
}

/// The value of `default: .text("Hello")`. It is only its content, so Apple's tool leaves out one that
/// another case can have too: a number for a union with an `Int` and a `Bool`, or a text for one with
/// a `String` and an enum.
pub(super) fn default_value(value: Constant<'_>, of: Kind<'_>, known: &Known<'_>) -> Option<Value> {
    if let Some(elements) = value.elements() {
        let elements = elements.map(|it| default_value(it, of, known));
        let elements = elements.collect::<Option<Vec<_>>>()?;
        return Some(json!({ "array": { "elements": elements } }));
    }
    let Kind::Union { union, cases } = of else {
        return None;
    };
    let types = union.types.iter();
    let types: Vec<_> = types.map(|it| ValueType::of(it, known).ok()).collect();
    let own = types[cases.position(value.case()?)?]?;
    let mut same = types
        .iter()
        .flatten()
        .filter(|it| content(**it) == content(own));
    if content(own).is_none() || own.is_optional || same.nth(1).is_some() {
        return None;
    }
    metadata(value.arguments().next()?.1, own.kind).ok()?
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Content {
    Text,
    Number,
}

/// What a default value of this type is in the description.
fn content(it: ValueType<'_>) -> Option<Content> {
    match it.kind {
        _ if it.shape != Shape::One => None,
        Kind::Text | Kind::Enum(_) => Some(Content::Text),
        Kind::Boolean | Kind::Integer | Kind::Decimal => Some(Content::Number),
        _ => None,
    }
}

/// What to sort a name by, as in the Finder. What comes first here counts first, for the whole name.
/// Two names that only differ in the kind of an accent, or a letter such as `Ø`, can be in another
/// order than in the Finder.
#[derive(Debug, Default, PartialEq, Eq, PartialOrd, Ord)]
struct SortKey {
    parts: Vec<Part>,
    /// The accents of each letter.
    accents: Vec<String>,
    /// 1 for each capital letter, and the number of zeros in front of each number.
    details: Vec<usize>,
}

/// A part of a name: signs come first, then numbers by their value, then letters.
#[derive(Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Part {
    Underscore,
    Dot,
    Number(usize, String),
    Letter(String),
}

fn sort_key(name: &str) -> SortKey {
    let mut key = SortKey::default();
    let mut rest = name.nfd().peekable();
    while let Some(first) = rest.next() {
        match first {
            '_' => key.parts.push(Part::Underscore),
            '.' => key.parts.push(Part::Dot),
            '0'..='9' => {
                let mut digits = String::from(first);
                while let Some(digit) = rest.next_if(char::is_ascii_digit) {
                    digits.push(digit);
                }
                let number = digits.trim_start_matches('0');
                key.details.push(digits.len() - number.len());
                key.parts.push(Part::Number(number.len(), number.into()));
            }
            _ => {
                let mut accents = String::new();
                while let Some(accent) = rest.next_if(|it| is_combining_mark(*it)) {
                    accents.push(accent);
                }
                key.accents.push(accents);
                key.details.push(usize::from(first.is_uppercase()));
                key.parts.push(Part::Letter(first.to_lowercase().collect()));
            }
        }
    }
    key
}

#[test]
fn the_names_are_in_the_order_of_apples_tool() {
    // Each union had a list of each other one, and Apple's tool wrote the earlier ones.
    for names in [
        "m._A m.A m.A_b m.A2 m.A10 m.aB m.Abc m.E m.f m.K1 m.Ou m.Out.b m.Out.Q m.OutA m.Z m.z9 m.Z10",
        "A1 A01 A001 A01a A1b A2 A02 A10 bb bB Bb BB",
        "Ac AC Aç AÇ Acb Açb Acc Ae AE Aé AÉ Af",
        "a1 a01 A1 A01 b1B1 b01b1 B1B01 B01b1 e1 e01 E1 é1 É01",
        "a_b a_B ab1 ab01 aB01 Ab1 AB1 äb1 ae_01 aé_1 Ae01 aé1 Aé1",
    ] {
        let names: Vec<_> = names.split(' ').collect();
        assert!(
            names.is_sorted_by(|a, b| sort_key(a) < sort_key(b)),
            "{names:?}"
        );
    }
}
