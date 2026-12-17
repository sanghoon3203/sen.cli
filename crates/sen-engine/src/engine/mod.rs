//! The document engine as `run` and `plan` use it (engine/document.mjs open/stage/commit/bytes, application/edit.mjs stageEdit).
//! One decoded drawing, file order as a slot array (a delete leaves a hole, adds append), record bodies as source slices until
//! a record changes, record-level L2 on every changed record, and bytes() as a rope of the source header, regenerated class
//! tags and bodies. Undo/redo, scene deltas and wire effects are Studio session features and stay in the JS host.


pub mod ops;
pub mod plan;

use sen_codec::archive::Writer;
use sen_codec::record::{Cls, Rec};
use sen_codec::{count_len, tag_length, view, Doc, Entity};
use sen_core::error::{fail_with, Fail, R};
use crate::patch::{self, NewEnt, Op};
use plan::{dll_props, Planner, Props};
use std::collections::{HashMap, HashSet};

#[derive(Clone, Debug)]
struct Slot { e: Entity, body: Option<Box<[u8]>> }

pub struct Document<'s> {
    src: &'s [u8],
    pub doc: Doc,
    slots: Vec<Option<Slot>>,
    slot_of: HashMap<String, usize>,
    initial_ids: usize,
    pub next_seq: u64,
    tombs: Vec<u64>,
    fonts: Vec<(String, i64)>,
    live: usize,
    layer_ids: HashSet<String>,
}

fn seq_of(id: &str) -> Option<u64> {
    let d = id.strip_prefix('e')?;
    if d.is_empty() || (d.len() > 1 && d.starts_with('0')) || d.len() > 15 || !d.bytes().all(|c| c.is_ascii_digit()) { return None; }
    d.parse().ok()
}

fn bump_font(fonts: &mut Vec<(String, i64)>, rec: &Rec, d: i64) {
    if let Rec::Moji(m) = rec {
        match fonts.iter_mut().find(|x| x.0 == m.font.text) { Some(x) => x.1 += d, None => fonts.push((m.font.text.clone(), d)) }
    }
}

pub struct Change { pub id: String, pub before: Option<usize>, pub after: Option<(Entity, Box<[u8]>)>, pub slot: usize }

pub struct Staged { pub changes: Vec<Change>, next: u64, pub created: Vec<(String, String)> }
impl Staged {
    pub fn removed(&self) -> Vec<&str> { self.changes.iter().filter(|c| c.after.is_none()).map(|c| c.id.as_str()).collect() }
    pub fn added(&self) -> Vec<&str> { self.changes.iter().filter(|c| c.before.is_none()).map(|c| c.id.as_str()).collect() }
}

impl<'s> Document<'s> {
    /// openDocument(bytes): ids `e<i>`, counter at the entity count. A partially decoded drawing cannot be edited.
    pub fn open(src: &'s [u8], decoded: Doc) -> R<Self> {
        if let Some(p) = &decoded.partial { return fail_with("E_ENGINE_PARTIAL", p.message.clone()); }
        if decoded.source_length != src.len() { return fail_with("E_ENGINE_DECODED", "decoded document of other bytes"); }
        let mut doc = decoded;
        let entities = std::mem::take(&mut doc.entities);
        let mut fonts = Vec::new();
        // decode's e<i> IDs already name their slots. Keep the map for custom IDs and later adds.
        let initial_ids = if entities.iter().enumerate().all(|(i, e)| seq_of(&e.id) == Some(i as u64)) { entities.len() } else { 0 };
        let mut slot_of = HashMap::with_capacity(if initial_ids == 0 { entities.len() } else { 0 });
        let mut slots = Vec::with_capacity(entities.len() + 1024);
        for (i, e) in entities.into_iter().enumerate() {
            bump_font(&mut fonts, &e.rec, 1);
            if initial_ids == 0 { slot_of.insert(e.id.clone(), i); }
            slots.push(Some(Slot { e, body: None }));
        }
        let live = slots.len();
        let layer_ids = (0..16).flat_map(|g| (0..16).map(move |l| view::layer_key(g, l))).collect();
        Ok(Document { src, doc, next_seq: live as u64, slots, slot_of, initial_ids, tombs: Vec::new(), fonts, live, layer_ids })
    }

    pub fn size(&self) -> usize { self.live }
    fn find_slot(&self, id: &str) -> Option<usize> {
        if let Some(&s) = self.slot_of.get(id) { return Some(s); }
        let n = seq_of(id)?;
        if n < self.initial_ids as u64 && self.slots[n as usize].as_ref().is_some_and(|s| s.e.id == id) { Some(n as usize) } else { None }
    }
    pub fn entity(&self, id: &str) -> Option<&Entity> { self.find_slot(id).and_then(|s| self.slots[s].as_ref()).map(|s| &s.e) }
    pub fn has(&self, id: &str) -> bool { self.find_slot(id).is_some() }
    /// Live entities in file order.
    pub fn entities(&self) -> impl Iterator<Item = &Entity> { self.slots.iter().flatten().map(|s| &s.e) }
    pub fn layers(&self) -> Vec<sen_core::json::Value> { view::layers(&self.doc) }

    fn body_of<'a>(&'a self, slot: &'a Slot) -> &'a [u8] {
        match &slot.body { Some(b) => b, None => { let sp = slot.e.span.unwrap(); &self.src[sp.start + tag_length(self.src, sp.start)..sp.end] } }
    }

    // Font of a new text: the most common font at this point of the transaction, first to reach the top count in file order on a tie.
    fn font_for(&self, fonts: &[(String, i64)], work: &Work, gone: &HashSet<String>, adds: &[String]) -> String {
        let (mut best, mut n, mut tied) = (None::<&str>, 0i64, false);
        for (f, c) in fonts { if *c > n { best = Some(f); n = *c; tied = false; } else if *c == n && *c > 0 { tied = true; } }
        if n == 0 { return ops::DEFAULT_FONT.to_owned(); }
        if !tied { return best.unwrap().to_owned(); }
        let mut counts: HashMap<String, i64> = HashMap::new();
        let (mut best, mut n) = (ops::DEFAULT_FONT.to_owned(), 0i64);
        let order = self.slots.iter().flatten().filter(|s| !gone.contains(&s.e.id)).map(|s| Some(work.get(&s.e.id).unwrap_or(&s.e.rec)))
            .chain(adds.iter().filter(|id| !gone.contains(*id)).map(|id| work.get(id)));
        for rec in order {
            if let Some(Rec::Moji(m)) = rec {
                let c = counts.entry(m.font.text.clone()).or_insert(0);
                *c += 1;
                if *c > n { best = m.font.text.clone(); n = *c; }
            }
        }
        best
    }

    /// A transaction of normalized ops, applied to copies and checked record by record (engine/document.mjs #stage).
    pub fn stage(&self, ops_list: &[Op]) -> R<Staged> {
        if ops_list.is_empty() { return Err(Fail::new("E_ENGINE_OPS")); }
        let h = &self.doc.header;
        let mut work = Work::default();
        let mut gone: HashSet<String> = HashSet::new();
        let mut temps: HashMap<String, String> = HashMap::new();
        let mut adds: Vec<String> = Vec::new();
        let mut fonts = self.fonts.clone();
        let mut next = self.next_seq;
        for (i, op) in ops_list.iter().enumerate() {
            let at = format!("ops[{i}]");
            let r = (|| -> R<()> {
                let resolve = |id: &str, w: &str, work: &mut Work, temps: &HashMap<String, String>, gone: &HashSet<String>| -> R<String> {
                    let t = temps.get(id).cloned().unwrap_or_else(|| id.to_owned());
                    if gone.contains(&t) { return fail_with("E_ENGINE_TARGET", format!("{w}={id} (deleted)")); }
                    if !work.has(&t) {
                        match self.entity(&t) { Some(e) => work.set(&t, e.rec.clone()), None => return fail_with("E_ENGINE_TARGET", format!("{w}={id}")) }
                    }
                    Ok(t)
                };
                match op {
                    Op::Translate { ids, dx, dy } => for id in ids { let t = resolve(id, &format!("{at}.ids"), &mut work, &temps, &gone)?; ops::translate(h, work.get_mut(&t), *dx, *dy)?; },
                    Op::Modify { id, set } => {
                        let t = resolve(id, &format!("{at}.id"), &mut work, &temps, &gone)?;
                        let source = self.entity(&t).map(|e| e.rec.clone()).unwrap_or_else(|| work.get(&t).unwrap().clone());
                        ops::modify(h, work.get_mut(&t), &source, &t, set)?;
                    }
                    Op::SetLayer { ids, layer } => for id in ids { let t = resolve(id, &format!("{at}.ids"), &mut work, &temps, &gone)?; ops::set_layer(h, work.get_mut(&t), &t, layer)?; },
                    Op::SetPen { ids, pen } => for id in ids { let t = resolve(id, &format!("{at}.ids"), &mut work, &temps, &gone)?; ops::set_pen(self.doc.version, work.get_mut(&t), &t, pen)?; },
                    Op::Delete { ids } => for id in ids {
                        let t = resolve(id, &format!("{at}.ids"), &mut work, &temps, &gone)?;
                        if let Some(rec) = work.get(&t) { bump_font(&mut fonts, rec, -1); }
                        work.remove(&t); gone.insert(t);
                    },
                    Op::Add { temp_id, entity } => {
                        if let Some(tid) = temp_id { if temps.contains_key(tid) || self.has(tid) { return fail_with("E_ENGINE_TEMP_ID", format!("{at}.tempId")); } }
                        let id = format!("e{next}");
                        if self.has(&id) || work.has(&id) || adds.contains(&id) { return fail_with("E_IDS_ADD", format!("{id} already used")); }
                        if self.tombs.contains(&next) && next < self.next_seq { return fail_with("E_IDS_ADD", format!("{id} already used")); }
                        next += 1;
                        let font = if entity.is_text() { self.font_for(&fonts, &work, &gone, &adds) } else { String::new() };
                        let rec = ops::make(self.doc.version, h, entity, &id, &font)?;
                        bump_font(&mut fonts, &rec, 1);
                        work.set(&id, rec);
                        adds.push(id.clone());
                        if let Some(tid) = temp_id { temps.insert(tid.clone(), id); }
                    }
                }
                Ok(())
            })();
            if let Err(mut e) = r {
                // the step names the op: detail = "ops[i] <detail>"
                e.detail = Some(match &e.detail { Some(d) => format!("{at} {d}"), None => at.clone() });
                return Err(e);
            }
        }
        // record-level L2 of every new or changed record before anything is committed
        let mut changes = Vec::new();
        let mut problems: Vec<String> = Vec::new();
        for (id, rec) in work.items() {
            let Some(rec) = rec else { continue };
            let old = self.find_slot(id).filter(|s| self.slots[*s].is_some());
            if old.is_none() && !adds.contains(id) { continue; }
            let body = sen_codec::encode_record(&self.doc, rec)?;
            if let Some(s) = old {
                let o = self.slots[s].as_ref().unwrap();
                if o.e.cls() == rec.cls() && self.body_of(o) == &body[..] { continue; }
            }
            let source = old.map(|s| &self.slots[s].as_ref().unwrap().e.rec);
            if let Some(back) = self.verify_record(id, rec, source, &body, &mut problems) {
                changes.push(Change { id: id.clone(), before: old, after: Some((Entity { id: id.clone(), rec: back, span: None, children: None }, body.into_boxed_slice())), slot: old.unwrap_or(usize::MAX) });
            }
        }
        for id in &gone {
            if let Some(s) = self.find_slot(id) { changes.push(Change { id: id.clone(), before: Some(s), after: None, slot: s }); }
        }
        // `gone` is a Set in insertion order in the JS; keep the delete order of the ops
        let order: Vec<&String> = gone_order(ops_list, &temps);
        changes.sort_by_key(|c| if c.after.is_none() { order.iter().position(|x| **x == c.id).unwrap_or(usize::MAX) } else { 0 });
        if !problems.is_empty() { problems.truncate(20); return fail_with("E_ENGINE_L2_RECORD", problems.join("; ")); }
        let mut slot = self.slots.len();
        for c in changes.iter_mut() { if c.before.is_none() { c.slot = slot; slot += 1; } }
        let created = temps.into_iter().filter(|(_, id)| work.has(id)).collect();
        Ok(Staged { changes, next, created })
    }

    fn verify_record(&self, id: &str, rec: &Rec, source: Option<&Rec>, body: &[u8], problems: &mut Vec<String>) -> Option<Rec> {
        let back = match sen_codec::decode_record(&self.doc, rec.cls(), body) { Ok(b) => b, Err(e) => { problems.push(format!("{id}: {}", e.code)); return None; } };
        let before = problems.len();
        let src = source.map(ops::floats).unwrap_or_default();
        for ((k, a), (_, b)) in ops::floats(rec).into_iter().zip(ops::floats(&back)) {
            if a.is_nan() { if !(b.is_nan() && src.iter().any(|(n, s)| *n == k && s.is_nan())) { problems.push(format!("{id}.{k}: NaN without its source bytes")); } continue; }
            if !a.is_finite() { problems.push(format!("{id}.{k}: not finite")); continue; }
            if a != b { problems.push(format!("{id}.{k}: {} -> {}", sen_core::json::js_number(a), sen_core::json::js_number(b))); }
        }
        if let (Rec::Moji(a), Rec::Moji(b)) = (rec, &back) {
            if a.text.text != b.text.text { problems.push(format!("{id}.m_string: {} -> {}", a.text.text, b.text.text)); }
            if a.font.text != b.font.text { problems.push(format!("{id}.m_strFontName: {} -> {}", a.font.text, b.font.text)); }
        }
        if problems.len() == before {
            match sen_codec::encode_record(&self.doc, &back) { Ok(again) if again == body => {}, _ => problems.push(format!("{id}: re-encode differs")) }
        }
        if problems.len() == before { Some(back) } else { None }
    }

    /// The entity `id` would be after the staged transaction (None: removed or unknown).
    pub fn staged_entity<'a>(&'a self, st: &'a Staged, id: &str) -> Option<&'a Rec> {
        match st.changes.iter().find(|c| c.id == id) { Some(c) => c.after.as_ref().map(|a| &a.0.rec), None => self.entity(id).map(|e| &e.rec) }
    }

    pub fn commit(&mut self, st: Staged) {
        self.next_seq = self.next_seq.max(st.next);
        for c in st.changes {
            if let Some(s) = c.before { if let Some(old) = self.slots[s].take() { bump_font(&mut self.fonts, &old.e.rec, -1); self.live -= 1; } }
            match c.after {
                Some((e, body)) => {
                    bump_font(&mut self.fonts, &e.rec, 1);
                    if c.slot >= self.slots.len() { self.slots.resize_with(c.slot + 1, || None); }
                    self.slot_of.insert(c.id.clone(), c.slot);
                    self.slots[c.slot] = Some(Slot { e, body: Some(body) });
                    self.live += 1;
                }
                None => { self.slot_of.remove(&c.id); if let Some(n) = seq_of(&c.id) { self.tombs.push(n); } }
            }
        }
    }

    /// JWW bytes of the current revision: source header + regenerated class tags + record bodies + source blocks and tail.
    pub fn bytes(&self) -> Vec<u8> {
        let src = self.src;
        let mut w = Writer::new(src.len() + 65536);
        w.bytes(&src[..self.doc.spans.header.1]);
        w.count(self.live as u64);
        for s in self.slots.iter().flatten() {
            w.begin_object(s.e.cls().name(), self.doc.class_schema(s.e.cls()));
            w.bytes(self.body_of(s));
        }
        w.count(self.doc.blocks.len() as u64);
        for b in &self.doc.blocks { self.write_source_record(&mut w, b); }
        w.bytes(&src[self.doc.spans.blocks.unwrap().1..]);
        w.b
    }
    fn write_source_record(&self, w: &mut Writer, e: &Entity) {
        let sp = e.span.unwrap();
        let from = sp.start + tag_length(self.src, sp.start);
        w.begin_object(e.cls().name(), self.doc.class_schema(e.cls()));
        match &e.children {
            None => w.bytes(&self.src[from..sp.end]),
            Some(ch) => {
                let n = ch.len();
                let head_end = if n > 0 { ch[0].span.unwrap().start } else { sp.end } - count_len(n);
                w.bytes(&self.src[from..head_end]);
                w.count(n as u64);
                for c in ch { self.write_source_record(w, c); }
            }
        }
    }

    // ---- application/edit.mjs stageEdit: Patch v2 -> L1 plan -> stage -> L2 semantic -> commit ----------------------------------

    pub fn stage_edit(&mut self, patch: &sen_core::json::Value, source_hash: &str) -> R<usize> {
        let mut timing = sen_core::timing::Edit::new();
        let ops_list = patch::validate(patch, &Resolver { doc: self, hash: source_hash })?;
        if ops_list.is_empty() { return Err(Fail::new("E_PATCH_EMPTY")); }
        timing.lap("validate");
        // planStep: the independent planner over the entities the ops name
        let mut seen = HashSet::new();
        let targets: Vec<(String, &Rec)> = ops_list.iter().flat_map(Op::named).filter(|id| seen.insert(id.to_string()))
            .filter_map(|id| self.entity(id).map(|e| (e.id.clone(), &e.rec))).collect();
        let carriers = if ops_list.iter().any(|o| matches!(o, Op::Add { entity: NewEnt::Text { .. }, .. })) { self.common_font() } else { None };
        let mut scales = [0.0; 16];
        for (g, s) in scales.iter_mut().enumerate() { *s = self.doc.header.scale(g); }
        let has = |id: &str| self.has(id);
        let planner = Planner { header: &self.doc.header, scales, next: self.next_seq, has: &has };
        let plan = planner.plan(&targets, carriers.as_deref(), &ops_list)?;
        let target_ids: Vec<String> = targets.iter().map(|t| t.0.clone()).collect();
        timing.lap("plan");
        let staged = self.stage(&ops_list)?;
        timing.lap("stage");
        let removed: HashSet<&str> = staged.removed().into_iter().collect();
        let ids: Vec<String> = target_ids.iter().filter(|id| !removed.contains(id.as_str())).cloned().chain(staged.added().into_iter().map(str::to_owned)).collect();
        let after: Vec<(String, &'static str, Props)> = ids.iter().filter_map(|id| self.staged_entity(&staged, id).map(|r| (id.clone(), r.cls().type_name(), dll_props(r)))).collect();
        let problems = plan::verify_rewrite(&plan.expected, &after);
        if !problems.is_empty() { return fail_with("E_JWW_EDIT_VERIFY", format!("L2 semantic: {}", problems.join("; "))); }
        timing.lap("verify");
        let n = ops_list.len();
        self.commit(staged);
        timing.lap("commit");
        Ok(n)
    }

    /// fontOf(e.entities()): the most common text font, the first to appear on a tie; None without texts.
    fn common_font(&self) -> Option<String> {
        let mut fonts: Vec<(&str, usize)> = Vec::new();
        for e in self.entities() {
            if let Rec::Moji(m) = &e.rec {
                if m.font.text.is_empty() { continue; }
                match fonts.iter_mut().find(|x| x.0 == m.font.text) { Some(x) => x.1 += 1, None => fonts.push((&m.font.text, 1)) }
            }
        }
        fonts.iter().fold(None::<&(&str, usize)>, |b, x| match b { Some(b) if b.1 >= x.1 => Some(b), _ => Some(x) }).map(|x| x.0.to_owned())
    }
}

fn gone_order<'a>(ops_list: &'a [Op], temps: &HashMap<String, String>) -> Vec<&'a String> {
    let _ = temps;
    ops_list.iter().filter_map(|o| if let Op::Delete { ids } = o { Some(ids.iter()) } else { None }).flatten().collect()
}

struct Resolver<'a, 's> { doc: &'a Document<'s>, hash: &'a str }
impl patch::Resolver for Resolver<'_, '_> {
    fn source_hash(&self) -> &str { self.hash }
    fn has(&self, id: &str) -> bool { self.doc.has(id) }
    fn has_layer(&self, id: &str) -> bool { self.doc.layer_ids.contains(id) }
}

/// The working copies of a transaction, in first-touch order (a JS Map).
#[derive(Default)]
struct Work { order: Vec<String>, map: HashMap<String, Option<Rec>> }
impl Work {
    fn has(&self, id: &str) -> bool { matches!(self.map.get(id), Some(Some(_))) }
    fn get(&self, id: &str) -> Option<&Rec> { self.map.get(id).and_then(Option::as_ref) }
    fn get_mut(&mut self, id: &str) -> &mut Rec { self.map.get_mut(id).unwrap().as_mut().unwrap() }
    fn set(&mut self, id: &str, rec: Rec) {
        match self.map.get_mut(id) { Some(slot) => { if slot.is_none() { self.order.retain(|x| x != id); self.order.push(id.to_owned()); } *slot = Some(rec); } None => { self.order.push(id.to_owned()); self.map.insert(id.to_owned(), Some(rec)); } }
    }
    fn remove(&mut self, id: &str) { if let Some(s) = self.map.get_mut(id) { *s = None; } }
    fn items(&self) -> impl Iterator<Item = (&String, Option<&Rec>)> { self.order.iter().map(move |id| (id, self.map[id].as_ref())) }
}

pub fn cls_name(c: Cls) -> &'static str { c.name() }
