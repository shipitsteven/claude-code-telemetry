// Accepts exactly what Python's json.loads accepts (NaN, Infinity, lone surrogate escapes), so the
// transcript lines it skips with ValueError are the lines skipped here.
use crate::{Fail, R};

// Python 3.12.13 raises RecursionError (not ValueError) from 9998 nesting levels (measured), which ends the run.
const MAX_DEPTH: u32 = 9997;
// int() refuses longer digit strings with ValueError (sys.int_info.default_max_str_digits).
const MAX_INT_DIGITS: usize = 4300;

enum Bad {
    Value,
    Recursion,
}

enum Kind {
    Falsy,
    Str(String, bool),
    OtherTruthy,
}

struct P<'a> {
    b: &'a [u8],
    i: usize,
    depth: u32,
}

/// `json.loads(line).get("timestamp")` when truthy. Ok(None) covers ValueError and falsy values.
pub fn top_timestamp(line: &str) -> R<Option<String>> {
    let mut p = P {
        b: line.as_bytes(),
        i: 0,
        depth: 0,
    };
    p.ws();
    let parsed = if p.peek() == Some(b'{') {
        p.object(true).map(|(_, ts)| Some(ts))
    } else {
        p.value().map(|_| None)
    };
    let ts = match parsed {
        Err(Bad::Value) => return Ok(None),
        Err(Bad::Recursion) => {
            return Err(Fail::Err(
                "maximum recursion depth exceeded while decoding a JSON object".into(),
            ));
        }
        Ok(ts) => {
            p.ws();
            if p.i != p.b.len() {
                return Ok(None);
            }
            match ts {
                None => {
                    return Err(Fail::Err(
                        "transcript line is JSON but not an object".into(),
                    ));
                }
                Some(ts) => ts,
            }
        }
    };
    match ts {
        None | Some(Kind::Falsy) => Ok(None),
        Some(Kind::Str(s, false)) => Ok(Some(s)),
        Some(Kind::Str(_, true)) => Err(Fail::Err(
            "transcript timestamp holds a lone surrogate".into(),
        )),
        Some(Kind::OtherTruthy) => Err(Fail::Err("transcript timestamp is not a string".into())),
    }
}

impl P<'_> {
    fn peek(&self) -> Option<u8> {
        self.b.get(self.i).copied()
    }

    fn ws(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.i += 1;
        }
    }

    fn enter(&mut self) -> Result<(), Bad> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            Err(Bad::Recursion)
        } else {
            Ok(())
        }
    }

    fn lit(&mut self, word: &[u8], kind: Kind) -> Result<Kind, Bad> {
        if self.b[self.i..].starts_with(word) {
            self.i += word.len();
            Ok(kind)
        } else {
            Err(Bad::Value)
        }
    }

    fn value(&mut self) -> Result<Kind, Bad> {
        match self.peek() {
            Some(b'{') => self.object(false).map(|(nonempty, _)| {
                if nonempty {
                    Kind::OtherTruthy
                } else {
                    Kind::Falsy
                }
            }),
            Some(b'[') => self.array(),
            Some(b'"') => {
                self.i += 1;
                let (s, lone) = self.string()?;
                Ok(if s.is_empty() && !lone {
                    Kind::Falsy
                } else {
                    Kind::Str(s, lone)
                })
            }
            Some(b'n') => self.lit(b"null", Kind::Falsy),
            Some(b't') => self.lit(b"true", Kind::OtherTruthy),
            Some(b'f') => self.lit(b"false", Kind::Falsy),
            Some(b'N') => self.lit(b"NaN", Kind::OtherTruthy),
            Some(b'I') => self.lit(b"Infinity", Kind::OtherTruthy),
            Some(b'-') if self.b[self.i + 1..].starts_with(b"Infinity") => {
                self.lit(b"-Infinity", Kind::OtherTruthy)
            }
            _ => self.number(),
        }
    }

    fn digits(&mut self) {
        while matches!(self.peek(), Some(b'0'..=b'9')) {
            self.i += 1;
        }
    }

    fn number(&mut self) -> Result<Kind, Bad> {
        let start = self.i;
        if self.peek() == Some(b'-') {
            self.i += 1;
        }
        let int_start = self.i;
        match self.peek() {
            Some(b'1'..=b'9') => self.digits(),
            Some(b'0') => self.i += 1,
            _ => return Err(Bad::Value),
        }
        let int_digits = self.i - int_start;
        let mut is_float = false;
        if self.peek() == Some(b'.') && matches!(self.b.get(self.i + 1), Some(b'0'..=b'9')) {
            self.i += 1;
            self.digits();
            is_float = true;
        }
        if matches!(self.peek(), Some(b'e' | b'E')) {
            let save = self.i;
            self.i += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.i += 1;
            }
            let exp_start = self.i;
            self.digits();
            if self.i == exp_start {
                self.i = save;
            } else {
                is_float = true;
            }
        }
        let text = &self.b[start..self.i];
        if is_float {
            let v: f64 = std::str::from_utf8(text)
                .ok()
                .and_then(|t| t.parse().ok())
                .ok_or(Bad::Value)?;
            Ok(if v == 0.0 {
                Kind::Falsy
            } else {
                Kind::OtherTruthy
            })
        } else if int_digits > MAX_INT_DIGITS {
            Err(Bad::Value)
        } else if text.iter().any(|c| (b'1'..=b'9').contains(c)) {
            Ok(Kind::OtherTruthy)
        } else {
            Ok(Kind::Falsy)
        }
    }

    fn hex4(&self, at: usize) -> Result<u32, Bad> {
        let h = self.b.get(at..at + 4).ok_or(Bad::Value)?;
        if !h.iter().all(u8::is_ascii_hexdigit) {
            return Err(Bad::Value);
        }
        u32::from_str_radix(std::str::from_utf8(h).map_err(|_| Bad::Value)?, 16)
            .map_err(|_| Bad::Value)
    }

    fn string(&mut self) -> Result<(String, bool), Bad> {
        let mut out = String::new();
        let mut lone = false;
        loop {
            let run = self.i;
            while matches!(self.peek(), Some(c) if c != b'"' && c != b'\\' && c >= 0x20) {
                self.i += 1;
            }
            out.push_str(std::str::from_utf8(&self.b[run..self.i]).map_err(|_| Bad::Value)?);
            match self.peek() {
                Some(b'"') => {
                    self.i += 1;
                    return Ok((out, lone));
                }
                Some(b'\\') => {
                    self.i += 1;
                    let esc = match self.peek() {
                        Some(b'"') => '"',
                        Some(b'\\') => '\\',
                        Some(b'/') => '/',
                        Some(b'b') => '\u{8}',
                        Some(b'f') => '\u{c}',
                        Some(b'n') => '\n',
                        Some(b'r') => '\r',
                        Some(b't') => '\t',
                        Some(b'u') => {
                            let c = self.hex4(self.i + 1)?;
                            self.i += 4;
                            let mut joined = None;
                            if (0xD800..0xDC00).contains(&c)
                                && self.b.get(self.i + 1) == Some(&b'\\')
                                && self.b.get(self.i + 2) == Some(&b'u')
                            {
                                let c2 = self.hex4(self.i + 3)?;
                                if (0xDC00..0xE000).contains(&c2) {
                                    self.i += 6;
                                    joined = char::from_u32(
                                        0x10000 + ((c - 0xD800) << 10) + (c2 - 0xDC00),
                                    );
                                }
                            }
                            match joined.or_else(|| char::from_u32(c)) {
                                Some(ch) => ch,
                                None => {
                                    lone = true;
                                    self.i += 1;
                                    continue;
                                }
                            }
                        }
                        _ => return Err(Bad::Value),
                    };
                    out.push(esc);
                    self.i += 1;
                }
                _ => return Err(Bad::Value),
            }
        }
    }

    fn array(&mut self) -> Result<Kind, Bad> {
        self.enter()?;
        self.i += 1;
        self.ws();
        let mut nonempty = false;
        if self.peek() == Some(b']') {
            self.i += 1;
        } else {
            nonempty = true;
            loop {
                self.value()?;
                self.ws();
                match self.peek() {
                    Some(b']') => {
                        self.i += 1;
                        break;
                    }
                    Some(b',') => {
                        self.i += 1;
                        self.ws();
                    }
                    _ => return Err(Bad::Value),
                }
            }
        }
        self.depth -= 1;
        Ok(if nonempty {
            Kind::OtherTruthy
        } else {
            Kind::Falsy
        })
    }

    fn object(&mut self, top: bool) -> Result<(bool, Option<Kind>), Bad> {
        self.enter()?;
        self.i += 1;
        self.ws();
        let mut ts = None;
        let nonempty = self.peek() != Some(b'}');
        if !nonempty {
            self.i += 1;
        } else {
            loop {
                if self.peek() != Some(b'"') {
                    return Err(Bad::Value);
                }
                self.i += 1;
                let (key, key_lone) = self.string()?;
                self.ws();
                if self.peek() != Some(b':') {
                    return Err(Bad::Value);
                }
                self.i += 1;
                self.ws();
                let v = self.value()?;
                if top && !key_lone && key == "timestamp" {
                    ts = Some(v);
                }
                self.ws();
                match self.peek() {
                    Some(b'}') => {
                        self.i += 1;
                        break;
                    }
                    Some(b',') => {
                        self.i += 1;
                        self.ws();
                    }
                    _ => return Err(Bad::Value),
                }
            }
        }
        self.depth -= 1;
        Ok((nonempty, ts))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ts(line: &str) -> Result<Option<String>, String> {
        top_timestamp(line).map_err(|e| match e {
            Fail::Err(m) => m,
            _ => "other".into(),
        })
    }

    #[test]
    fn takes_top_level_string_timestamp() {
        assert_eq!(
            ts("{\"timestamp\": \"2026-01-01T00:00:00Z\"}\n"),
            Ok(Some("2026-01-01T00:00:00Z".into()))
        );
        assert_eq!(
            ts("{\"a\":{\"timestamp\":\"x\"},\"timestamp\":\"y\",\"timestamp\":\"z\"}"),
            Ok(Some("z".into()))
        );
        assert_eq!(
            ts("{\"time\\u0073tamp\":\"\\ud83d\\ude00\"}"),
            Ok(Some("\u{1F600}".into()))
        );
    }

    #[test]
    fn skips_value_errors_and_falsy() {
        for line in [
            "",
            "\n",
            "{\"timestamp\":\"x\"} extra",
            "{\"timestamp\":\"\"}",
            "{\"timestamp\":null}",
            "{\"timestamp\":0}",
            "{\"timestamp\":0.0e5}",
            "{\"timestamp\":1e-400}",
            "{\"timestamp\":[]}",
            "{\"a\":1,}",
            "[1,]",
            "{'a':1}",
            "\u{feff}{\"timestamp\":\"x\"}",
            "{\"timestamp\":\"a\tb\"}",
            "{\"timestamp\":\"\\x\"}",
            "{\"timestamp\":01}",
            "{\"time\\ud800stamp\":\"x\"}",
        ] {
            assert_eq!(ts(line), Ok(None), "{line:?}");
        }
        let long = format!("{{\"n\":{},\"timestamp\":\"x\"}}", "1".repeat(4301));
        assert_eq!(ts(&long), Ok(None));
        let ok = format!("{{\"n\":{},\"timestamp\":\"x\"}}", "1".repeat(4300));
        assert_eq!(ts(&ok), Ok(Some("x".into())));
    }

    #[test]
    fn accepts_python_extensions() {
        assert_eq!(
            ts("{\"a\":NaN,\"b\":-Infinity,\"c\":\"\\udc00\",\"timestamp\":\"t\"}"),
            Ok(Some("t".into()))
        );
    }

    #[test]
    fn fails_where_python_raises_outside_value_error() {
        std::thread::Builder::new()
            .stack_size(64 << 20)
            .spawn(raises_cases)
            .unwrap()
            .join()
            .unwrap();
    }

    fn raises_cases() {
        assert!(ts("[1]").is_err());
        assert!(ts("\"s\"").is_err());
        assert!(ts("{\"timestamp\":5}").is_err());
        assert!(ts("{\"timestamp\":\"\\ud800\"}").is_err());
        let nested = |n: usize| {
            format!(
                "{{\"a\":{}{},\"timestamp\":\"x\"}}",
                "[".repeat(n),
                "]".repeat(n)
            )
        };
        assert_eq!(ts(&nested(9996)), Ok(Some("x".into())));
        assert!(ts(&nested(9997)).is_err());
        assert_eq!(ts(&"[".repeat(2000)), Ok(None));
    }
}
