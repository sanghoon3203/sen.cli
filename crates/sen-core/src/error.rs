//! `{ code, detail }` errors, as the JS `fail(code, detail)` throws them. `message()` is the JS `error.message`.

#[derive(Clone, Debug, PartialEq)]
pub struct Fail {
    pub code: String,
    pub detail: Option<String>,
}

impl Fail {
    pub fn new(code: &str) -> Self { Fail { code: code.into(), detail: None } }
    pub fn with(code: &str, detail: impl Into<String>) -> Self { Fail { code: code.into(), detail: Some(detail.into()) } }
    pub fn message(&self) -> String {
        match &self.detail { Some(d) => format!("{}: {}", self.code, d), None => self.code.clone() }
    }
}

impl std::fmt::Display for Fail {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result { f.write_str(&self.message()) }
}

pub type R<T> = Result<T, Fail>;

pub fn fail<T>(code: &str) -> R<T> { Err(Fail::new(code)) }
pub fn fail_with<T>(code: &str, detail: impl Into<String>) -> R<T> { Err(Fail::with(code, detail)) }
