//! Internal lockstep field-tick pilot, not a complete race driver.
//!
//! Callers supply separate fields and RNGs. A tick
//! advances each active field through the same production field phase in lane
//! order. Scoring, frames, finish detection, and result construction remain
//! the responsibility of a future resumable race driver.

use crate::race_field::RaceField;

pub(crate) struct FieldBatch {
    fields: Vec<RaceField>,
    indices: Vec<Vec<usize>>,
}

impl FieldBatch {
    pub(crate) fn new(fields: Vec<RaceField>) -> Self {
        let indices = fields.iter().map(|field| (0..field.n).collect()).collect();
        Self { fields, indices }
    }

    /// Advance the chosen retail fields once. Callers stop individual lanes
    /// after their own race completes. The caller must not share mutable RNGs
    /// or callback state between fields.
    pub(crate) fn step(&self, dt: f64, active: &[bool]) {
        assert_eq!(self.fields.len(), active.len());
        for ((field, indices), &enabled) in self.fields.iter().zip(&self.indices).zip(active) {
            if enabled { field.step_all(dt, indices); }
        }
    }

    #[cfg(test)]
    pub(crate) fn fields(&self) -> &[RaceField] { &self.fields }
}
