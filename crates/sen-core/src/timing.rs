//! Opt-in process timings. Kept off stdout and outside the CLI receipt / golden contract.

use crate::json::{Obj, Value};
use std::cell::RefCell;
use std::time::Instant;

struct Timings { start: Instant, phases: Obj, edits: Vec<Value> }
thread_local! { static TIMINGS: RefCell<Option<Timings>> = const { RefCell::new(None) }; }

pub fn start() {
    if std::env::var("SEN_TIMING").as_deref() == Ok("1") {
        TIMINGS.with(|t| *t.borrow_mut() = Some(Timings { start: Instant::now(), phases: Obj::new(), edits: Vec::new() }));
    }
}

pub struct Phase { name: &'static str, start: Option<Instant> }
pub fn phase(name: &'static str) -> Phase {
    Phase { name, start: TIMINGS.with(|t| t.borrow().as_ref().map(|_| Instant::now())) }
}
impl Drop for Phase {
    fn drop(&mut self) {
        if let Some(start) = self.start {
            let ms = start.elapsed().as_secs_f64() * 1e3;
            TIMINGS.with(|t| if let Some(t) = t.borrow_mut().as_mut() {
                let old = t.phases.get(self.name).and_then(Value::as_f64).unwrap_or(0.0);
                t.phases.set(self.name, old + ms);
            });
        }
    }
}
pub fn measure<T>(name: &'static str, f: impl FnOnce() -> T) -> T { let _phase = phase(name); f() }

pub struct Edit { last: Option<Instant>, phases: Obj }
impl Default for Edit { fn default() -> Self { Self::new() } }
impl Edit {
    pub fn new() -> Self { Edit { last: TIMINGS.with(|t| t.borrow().as_ref().map(|_| Instant::now())), phases: Obj::new() } }
    pub fn lap(&mut self, name: &'static str) {
        if let Some(last) = self.last {
            let now = Instant::now();
            self.phases.set(name, now.duration_since(last).as_secs_f64() * 1e3);
            self.last = Some(now);
        }
    }
}
impl Drop for Edit {
    fn drop(&mut self) {
        if self.last.is_some() { TIMINGS.with(|t| if let Some(t) = t.borrow_mut().as_mut() { t.edits.push(std::mem::take(&mut self.phases).into()); }); }
    }
}

pub fn finish() {
    TIMINGS.with(|t| if let Some(t) = t.borrow_mut().take() {
        let out = Obj::new().with("schema", "sen-timing/1").with("phasesMs", t.phases).with("stageEdits", Value::Arr(t.edits))
            .with("totalMs", t.start.elapsed().as_secs_f64() * 1e3);
        // A closed diagnostic pipe must not turn a successful drawing write into a failure.
        use std::io::Write;
        let _ = writeln!(std::io::stderr().lock(), "{}", Value::Obj(out).stringify());
    });
}
