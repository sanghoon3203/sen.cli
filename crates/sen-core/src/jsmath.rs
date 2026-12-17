//! Math the way V8 computes it, where Rust's platform libm may differ in the last bit: Math.hypot (Kahan-compensated sum of
//! squares scaled by the largest value), Math.round (half up, -0 kept), and the fdlibm sin/cos/atan2/acos/tan.

pub fn hypot(a: f64, b: f64) -> f64 { hypot_n(&[a, b]) }

pub fn hypot_n(v: &[f64]) -> f64 {
    let mut max = 0.0f64;
    let mut nan = false;
    for x in v {
        let x = x.abs();
        if x == f64::INFINITY { return f64::INFINITY; }
        if x.is_nan() { nan = true; } else if x > max { max = x; }
    }
    if nan { return f64::NAN; }
    if max == 0.0 { return 0.0; }
    let (mut sum, mut comp) = (0.0f64, 0.0f64);
    for x in v {
        let n = x.abs() / max;
        let summand = n * n - comp;
        let pre = sum + summand;
        comp = (pre - sum) - summand;
        sum = pre;
    }
    sum.sqrt() * max
}

/// Math.round: the nearest integer, halves toward +Infinity; -0.5 <= x < 0 gives -0.
pub fn round(x: f64) -> f64 {
    if !x.is_finite() || x == 0.0 { return x; }
    let r = x.floor();
    let v = if x - r >= 0.5 { r + 1.0 } else { r };
    if v == 0.0 && x < 0.0 { -0.0 } else { v }
}

pub fn sin(x: f64) -> f64 { libm::sin(x) }
pub fn cos(x: f64) -> f64 { libm::cos(x) }
pub fn tan(x: f64) -> f64 { libm::tan(x) }
pub fn acos(x: f64) -> f64 { libm::acos(x) }
pub fn atan2(y: f64, x: f64) -> f64 { libm::atan2(y, x) }

/// Math.sign
pub fn sign(x: f64) -> f64 { if x > 0.0 { 1.0 } else if x < 0.0 { -1.0 } else { x } }
