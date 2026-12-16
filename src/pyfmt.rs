use crate::{Fail, R};
use rusqlite::types::Value;

pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Integer(i) => *i != 0,
        Value::Real(f) => *f != 0.0,
        Value::Text(s) => !s.is_empty(),
        Value::Blob(b) => !b.is_empty(),
    }
}

pub fn text(v: &Value) -> R<&str> {
    match v {
        Value::Text(s) => Ok(s),
        other => Err(Fail::Err(format!(
            "unsupported format string for {}",
            py_str(other)?
        ))),
    }
}

pub fn py_str(v: &Value) -> R<String> {
    Ok(match v {
        Value::Null => "None".into(),
        Value::Integer(i) => i.to_string(),
        Value::Real(f) => py_repr(*f),
        Value::Text(s) => s.clone(),
        Value::Blob(_) => return Err(Fail::Err("unsupported BLOB value".into())),
    })
}

pub fn py_repr(v: f64) -> String {
    if v.is_nan() {
        return "nan".into();
    }
    if v.is_infinite() {
        return if v > 0.0 { "inf" } else { "-inf" }.into();
    }
    let sign = if v.is_sign_negative() { "-" } else { "" };
    let a = v.abs();
    if a == 0.0 {
        return format!("{sign}0.0");
    }
    let sci = format!("{a:e}");
    let (mant, exp) = sci.split_once('e').unwrap_or((&sci, "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let n = digits.len() as i32;
    let body = if (-4..16).contains(&exp) {
        if exp < 0 {
            format!("0.{}{digits}", "0".repeat((-exp - 1) as usize))
        } else if n > exp + 1 {
            let (int, frac) = digits.split_at((exp + 1) as usize);
            format!("{int}.{frac}")
        } else {
            format!("{digits}{}.0", "0".repeat((exp + 1 - n) as usize))
        }
    } else {
        let (first, rest) = digits.split_at(1);
        let m = if rest.is_empty() {
            first.to_string()
        } else {
            format!("{first}.{rest}")
        };
        format!("{m}e{}{:02}", if exp < 0 { '-' } else { '+' }, exp.abs())
    };
    format!("{sign}{body}")
}

// json.dumps with ensure_ascii=True.
pub fn json_value(v: &Value) -> R<String> {
    Ok(match v {
        Value::Null => "null".into(),
        Value::Integer(i) => i.to_string(),
        Value::Real(f) if f.is_nan() => "NaN".into(),
        Value::Real(f) if f.is_infinite() => if *f > 0.0 { "Infinity" } else { "-Infinity" }.into(),
        Value::Real(f) => py_repr(*f),
        Value::Text(s) => {
            let mut o = String::with_capacity(s.len() + 2);
            o.push('"');
            for c in s.chars() {
                match c {
                    '"' => o.push_str("\\\""),
                    '\\' => o.push_str("\\\\"),
                    '\n' => o.push_str("\\n"),
                    '\r' => o.push_str("\\r"),
                    '\t' => o.push_str("\\t"),
                    '\u{8}' => o.push_str("\\b"),
                    '\u{c}' => o.push_str("\\f"),
                    ' '..='~' => o.push(c),
                    _ => {
                        let mut units = [0u16; 2];
                        for u in c.encode_utf16(&mut units) {
                            o.push_str(&format!("\\u{u:04x}"));
                        }
                    }
                }
            }
            o.push('"');
            o
        }
        Value::Blob(_) => {
            return Err(Fail::Err(
                "Object of type bytes is not JSON serializable".into(),
            ));
        }
    })
}

// Python float(str): surrounding whitespace, underscores between digits, inf/nan words.
pub fn py_float(s: &str) -> Option<f64> {
    let s = s.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c));
    let b = s.as_bytes();
    if b.contains(&b'_') {
        for (i, &c) in b.iter().enumerate() {
            if c == b'_'
                && !(i > 0
                    && b[i - 1].is_ascii_digit()
                    && b.get(i + 1).is_some_and(u8::is_ascii_digit))
            {
                return None;
            }
        }
    }
    s.replace('_', "").parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repr_matches_python() {
        let cases: [(f64, &str); 18] = [
            (0.5, "0.5"),
            (0.1, "0.1"),
            (1e-05, "1e-05"),
            (0.0001, "0.0001"),
            (1e16, "1e+16"),
            (1.5e16, "1.5e+16"),
            (1e15, "1000000000000000.0"),
            (123.4, "123.4"),
            (5.0, "5.0"),
            (-0.0, "-0.0"),
            (1.0 / 3.0, "0.3333333333333333"),
            (5e-324, "5e-324"),
            (f64::MAX, "1.7976931348623157e+308"),
            (2.5e-05, "2.5e-05"),
            (9999999999999998.0, "9999999999999998.0"),
            (1e100, "1e+100"),
            (-12.25, "-12.25"),
            (0.3, "0.3"),
        ];
        for (v, want) in cases {
            assert_eq!(py_repr(v), want, "{v:e}");
        }
        assert_eq!(py_repr(f64::NAN), "nan");
        assert_eq!(py_repr(f64::NEG_INFINITY), "-inf");
    }

    #[test]
    fn fixed_formats_round_half_even_like_python() {
        assert_eq!(format!("{:4.0}", 12.5), "  12");
        assert_eq!(format!("{:4.0}", 13.5), "  14");
        assert_eq!(format!("{:4.0}", 0.5), "   0");
        assert_eq!(format!("{:6.1}", 0.25), "   0.2");
        assert_eq!(format!("{:6.1}", 0.35), "   0.3");
        assert_eq!(format!("{:6.1}", -0.0), "  -0.0");
        assert_eq!(format!("{:4.0}", 0.0), "   0");
    }

    #[test]
    fn float_parse_matches_python() {
        for (s, want) in [
            (" 0.5 ", Some(0.5)),
            ("1_0.5", Some(10.5)),
            ("1e1_0", Some(1e10)),
            ("inf", Some(f64::INFINITY)),
            ("+.5", Some(0.5)),
            ("5.", Some(5.0)),
        ] {
            assert_eq!(py_float(s), want, "{s}");
        }
        for s in ["", "_1", "1_", "1__0", "1_.5", "0x10", "abc", "1e", "."] {
            assert_eq!(py_float(s), None, "{s}");
        }
        assert!(py_float("-nan").is_some_and(f64::is_nan));
    }

    #[test]
    fn json_escapes_like_ensure_ascii() {
        let v = Value::Text("a\"\\\n\u{7f}\u{e9}\u{1F600}\u{1}".into());
        assert_eq!(
            json_value(&v).ok().as_deref(),
            Some("\"a\\\"\\\\\\n\\u007f\\u00e9\\ud83d\\ude00\\u0001\"")
        );
        assert_eq!(json_value(&Value::Real(1.5)).ok().as_deref(), Some("1.5"));
        assert_eq!(
            json_value(&Value::Real(f64::INFINITY)).ok().as_deref(),
            Some("Infinity")
        );
    }
}
