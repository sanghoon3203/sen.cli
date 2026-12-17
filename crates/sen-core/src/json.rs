//! JSON with JavaScript semantics: objects keep insertion order (a repeated key keeps its first position and takes the
//! last value, as JSON.parse does) and numbers print as Number#toString does, so output matches JSON.stringify byte for byte.

use std::fmt::Write as _;

#[derive(Clone, Debug, PartialEq)]
pub enum Value {
    Null,
    Bool(bool),
    Num(f64),
    Str(String),
    Arr(Vec<Value>),
    Obj(Obj),
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Obj(pub Vec<(String, Value)>);

impl Obj {
    pub fn new() -> Self { Obj(Vec::new()) }
    pub fn get(&self, k: &str) -> Option<&Value> { self.0.iter().find(|(n, _)| n == k).map(|(_, v)| v) }
    pub fn has(&self, k: &str) -> bool { self.0.iter().any(|(n, _)| n == k) }
    /// Set like a JS property assignment: an existing key keeps its position.
    pub fn set(&mut self, k: impl Into<String>, v: impl Into<Value>) {
        let k = k.into();
        let v = v.into();
        match self.0.iter_mut().find(|(n, _)| *n == k) { Some(slot) => slot.1 = v, None => self.0.push((k, v)) }
    }
    pub fn with(mut self, k: impl Into<String>, v: impl Into<Value>) -> Self { self.set(k, v); self }
    pub fn remove(&mut self, k: &str) -> Option<Value> { self.0.iter().position(|(n, _)| n == k).map(|i| self.0.remove(i).1) }
}

impl From<bool> for Value { fn from(v: bool) -> Self { Value::Bool(v) } }
impl From<f64> for Value { fn from(v: f64) -> Self { Value::Num(v) } }
impl From<i64> for Value { fn from(v: i64) -> Self { Value::Num(v as f64) } }
impl From<u64> for Value { fn from(v: u64) -> Self { Value::Num(v as f64) } }
impl From<u32> for Value { fn from(v: u32) -> Self { Value::Num(v as f64) } }
impl From<i32> for Value { fn from(v: i32) -> Self { Value::Num(v as f64) } }
impl From<u16> for Value { fn from(v: u16) -> Self { Value::Num(v as f64) } }
impl From<u8> for Value { fn from(v: u8) -> Self { Value::Num(v as f64) } }
impl From<usize> for Value { fn from(v: usize) -> Self { Value::Num(v as f64) } }
impl From<&str> for Value { fn from(v: &str) -> Self { Value::Str(v.to_owned()) } }
impl From<String> for Value { fn from(v: String) -> Self { Value::Str(v) } }
impl From<Obj> for Value { fn from(v: Obj) -> Self { Value::Obj(v) } }
impl From<Vec<Value>> for Value { fn from(v: Vec<Value>) -> Self { Value::Arr(v) } }
impl<T: Into<Value>> From<Option<T>> for Value { fn from(v: Option<T>) -> Self { v.map_or(Value::Null, Into::into) } }

impl Value {
    pub fn as_obj(&self) -> Option<&Obj> { if let Value::Obj(o) = self { Some(o) } else { None } }
    pub fn as_arr(&self) -> Option<&[Value]> { if let Value::Arr(a) = self { Some(a) } else { None } }
    pub fn as_str(&self) -> Option<&str> { if let Value::Str(s) = self { Some(s) } else { None } }
    pub fn as_f64(&self) -> Option<f64> { if let Value::Num(n) = self { Some(*n) } else { None } }
    pub fn get(&self, k: &str) -> Option<&Value> { self.as_obj().and_then(|o| o.get(k)) }
    pub fn is_null(&self) -> bool { matches!(self, Value::Null) }
    /// JSON.stringify(value) (no indentation).
    pub fn stringify(&self) -> String { let mut s = String::new(); write_value(&mut s, self, None, 0); s }
    /// JSON.stringify(value, null, indent).
    pub fn stringify_pretty(&self, indent: usize) -> String { let mut s = String::new(); write_value(&mut s, self, Some(indent), 0); s }
}

/// Number#toString for finite numbers (non-finite values are written as null by the caller, like JSON.stringify).
pub fn js_number(v: f64) -> String {
    if v == 0.0 { return "0".into(); }
    if !v.is_finite() { return if v.is_nan() { "NaN".into() } else if v > 0.0 { "Infinity".into() } else { "-Infinity".into() }; }
    // Rust's LowerExp prints the shortest round-trip digits, the same digit string ECMAScript picks.
    let e = format!("{:e}", v.abs());
    let (mant, exp) = e.split_once('e').unwrap();
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let k = digits.len() as i32;
    let n = exp.parse::<i32>().unwrap() + 1;
    let mut out = String::new();
    if v < 0.0 { out.push('-'); }
    if k <= n && n <= 21 {
        out.push_str(&digits);
        for _ in 0..(n - k) { out.push('0'); }
    } else if 0 < n && n <= 21 {
        out.push_str(&digits[..n as usize]);
        out.push('.');
        out.push_str(&digits[n as usize..]);
    } else if -6 < n && n <= 0 {
        out.push_str("0.");
        for _ in 0..(-n) { out.push('0'); }
        out.push_str(&digits);
    } else {
        out.push_str(&digits[..1]);
        if k > 1 { out.push('.'); out.push_str(&digits[1..]); }
        let _ = write!(out, "e{}{}", if n - 1 >= 0 { "+" } else { "-" }, (n - 1).abs());
    }
    out
}

pub fn quote(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => { let _ = write!(out, "\\u{:04x}", c as u32); }
            c => out.push(c),
        }
    }
    out.push('"');
}

fn newline(out: &mut String, indent: Option<usize>, depth: usize) {
    if let Some(n) = indent { out.push('\n'); for _ in 0..n * depth { out.push(' '); } }
}

fn write_value(out: &mut String, v: &Value, indent: Option<usize>, depth: usize) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Num(n) => if n.is_finite() { out.push_str(&js_number(*n)) } else { out.push_str("null") },
        Value::Str(s) => quote(s, out),
        Value::Arr(a) => {
            if a.is_empty() { out.push_str("[]"); return; }
            out.push('[');
            for (i, x) in a.iter().enumerate() {
                if i > 0 { out.push(','); }
                newline(out, indent, depth + 1);
                write_value(out, x, indent, depth + 1);
            }
            newline(out, indent, depth);
            out.push(']');
        }
        Value::Obj(o) => {
            if o.0.is_empty() { out.push_str("{}"); return; }
            out.push('{');
            for (i, (k, x)) in o.0.iter().enumerate() {
                if i > 0 { out.push(','); }
                newline(out, indent, depth + 1);
                quote(k, out);
                out.push(':');
                if indent.is_some() { out.push(' '); }
                write_value(out, x, indent, depth + 1);
            }
            newline(out, indent, depth);
            out.push('}');
        }
    }
}

// ---- parse (JSON.parse) -------------------------------------------------------------------------------------------------

pub fn parse(text: &str) -> Result<Value, String> {
    let mut p = Parser { s: text.as_bytes(), i: 0 };
    p.ws();
    let v = p.value(0)?;
    p.ws();
    if p.i != p.s.len() { return Err(format!("unexpected data at {}", p.i)); }
    Ok(v)
}

struct Parser<'a> { s: &'a [u8], i: usize }

impl Parser<'_> {
    fn ws(&mut self) { while self.i < self.s.len() && matches!(self.s[self.i], b' ' | b'\t' | b'\n' | b'\r') { self.i += 1; } }
    fn err<T>(&self) -> Result<T, String> { Err(format!("bad JSON at {}", self.i)) }
    fn lit(&mut self, w: &str, v: Value) -> Result<Value, String> {
        if self.s[self.i..].starts_with(w.as_bytes()) { self.i += w.len(); Ok(v) } else { self.err() }
    }
    fn value(&mut self, depth: usize) -> Result<Value, String> {
        if depth > 512 { return self.err(); }
        match self.s.get(self.i) {
            Some(b'{') => {
                self.i += 1;
                let mut o = Obj::new();
                self.ws();
                if self.s.get(self.i) == Some(&b'}') { self.i += 1; return Ok(Value::Obj(o)); }
                loop {
                    self.ws();
                    if self.s.get(self.i) != Some(&b'"') { return self.err(); }
                    let k = self.string()?;
                    self.ws();
                    if self.s.get(self.i) != Some(&b':') { return self.err(); }
                    self.i += 1;
                    self.ws();
                    let v = self.value(depth + 1)?;
                    o.set(k, v);
                    self.ws();
                    match self.s.get(self.i) { Some(b',') => self.i += 1, Some(b'}') => { self.i += 1; return Ok(Value::Obj(o)); } _ => return self.err() }
                }
            }
            Some(b'[') => {
                self.i += 1;
                let mut a = Vec::new();
                self.ws();
                if self.s.get(self.i) == Some(&b']') { self.i += 1; return Ok(Value::Arr(a)); }
                loop {
                    self.ws();
                    a.push(self.value(depth + 1)?);
                    self.ws();
                    match self.s.get(self.i) { Some(b',') => self.i += 1, Some(b']') => { self.i += 1; return Ok(Value::Arr(a)); } _ => return self.err() }
                }
            }
            Some(b'"') => Ok(Value::Str(self.string()?)),
            Some(b't') => self.lit("true", Value::Bool(true)),
            Some(b'f') => self.lit("false", Value::Bool(false)),
            Some(b'n') => self.lit("null", Value::Null),
            Some(b'-' | b'0'..=b'9') => self.number(),
            _ => self.err(),
        }
    }
    fn number(&mut self) -> Result<Value, String> {
        let start = self.i;
        if self.s[self.i] == b'-' { self.i += 1; }
        match self.s.get(self.i) {
            Some(b'0') => self.i += 1,
            Some(b'1'..=b'9') => while matches!(self.s.get(self.i), Some(b'0'..=b'9')) { self.i += 1; },
            _ => return self.err(),
        }
        if self.s.get(self.i) == Some(&b'.') {
            self.i += 1;
            if !matches!(self.s.get(self.i), Some(b'0'..=b'9')) { return self.err(); }
            while matches!(self.s.get(self.i), Some(b'0'..=b'9')) { self.i += 1; }
        }
        if matches!(self.s.get(self.i), Some(b'e' | b'E')) {
            self.i += 1;
            if matches!(self.s.get(self.i), Some(b'+' | b'-')) { self.i += 1; }
            if !matches!(self.s.get(self.i), Some(b'0'..=b'9')) { return self.err(); }
            while matches!(self.s.get(self.i), Some(b'0'..=b'9')) { self.i += 1; }
        }
        let t = std::str::from_utf8(&self.s[start..self.i]).unwrap();
        t.parse::<f64>().map(Value::Num).map_err(|e| e.to_string())
    }
    fn hex4(&mut self) -> Result<u32, String> {
        let h = self.s.get(self.i..self.i + 4).ok_or("bad escape")?;
        let v = u32::from_str_radix(std::str::from_utf8(h).map_err(|e| e.to_string())?, 16).map_err(|e| e.to_string())?;
        self.i += 4;
        Ok(v)
    }
    fn string(&mut self) -> Result<String, String> {
        self.i += 1;
        let mut out = String::new();
        loop {
            let start = self.i;
            while self.i < self.s.len() && self.s[self.i] != b'"' && self.s[self.i] != b'\\' && self.s[self.i] >= 0x20 { self.i += 1; }
            out.push_str(std::str::from_utf8(&self.s[start..self.i]).map_err(|e| e.to_string())?);
            match self.s.get(self.i) {
                Some(b'"') => { self.i += 1; return Ok(out); }
                Some(b'\\') => {
                    self.i += 1;
                    let c = *self.s.get(self.i).ok_or("bad escape")?;
                    self.i += 1;
                    match c {
                        b'"' => out.push('"'), b'\\' => out.push('\\'), b'/' => out.push('/'),
                        b'b' => out.push('\u{8}'), b'f' => out.push('\u{c}'), b'n' => out.push('\n'), b'r' => out.push('\r'), b't' => out.push('\t'),
                        b'u' => {
                            let mut cp = self.hex4()?;
                            if (0xd800..0xdc00).contains(&cp) && self.s.get(self.i..self.i + 2) == Some(b"\\u") {
                                let save = self.i;
                                self.i += 2;
                                let lo = self.hex4()?;
                                if (0xdc00..0xe000).contains(&lo) { cp = 0x10000 + ((cp - 0xd800) << 10) + (lo - 0xdc00); } else { self.i = save; }
                            }
                            out.push(char::from_u32(cp).unwrap_or('\u{fffd}'));
                        }
                        _ => return self.err(),
                    }
                }
                _ => return self.err(),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn numbers_print_like_javascript() {
        for (v, s) in [(5.0, "5"), (-0.0, "0"), (0.1, "0.1"), (1e21, "1e+21"), (1e20, "100000000000000000000"), (1.5e-7, "1.5e-7"),
            (0.000001, "0.000001"), (123.456, "123.456"), (-3640.0, "-3640"), (2f64.powi(53), "9007199254740992"), (1.7976931348623157e308, "1.7976931348623157e+308")] {
            assert_eq!(js_number(v), s);
        }
    }
    #[test]
    fn parse_keeps_order() {
        let v = parse(r#"{"b":1,"a":[true,null,"xé"],"b":2}"#).unwrap();
        assert_eq!(v.stringify(), r#"{"b":2,"a":[true,null,"xé"]}"#);
    }
}
