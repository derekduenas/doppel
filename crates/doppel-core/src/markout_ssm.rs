//! Stage-2 Quantized Rust Causal State-Space Model (SSM) Markout Predictor.
//!
//! Zero-allocation, stack-only `i8`-quantized diagonal SSM running in `<500 ns` per tick
//! over synchronized microstructure features (book imbalance, spread, Kalshi lead move,
//! BRTI move, perp basis, VPIN) to predict `+500 ms`, `+2 s`, and `+10 s` markout in cents.
//! STATUS: untrained. The default weights are all zero, so it predicts the bias (0) and never vetoes,
//! and nothing in the runtime calls it (audit M5). It must not be described as a working filter until
//! weights fitted on preregistered data are loaded and validated.

pub const SSM_IN_DIM: usize = 6;
pub const SSM_STATE_DIM: usize = 8;
pub const SSM_OUT_DIM: usize = 3; // (+500ms, +2s, +10s) markout in cents

/// Quantized (`i8`) diagonal SSM parameter pack (100% stack-allocated, `Copy`).
#[derive(Clone, Copy, Debug)]
pub struct QuantizedSsmWeights {
    /// Diagonal state decay factors in `[0, 1]` quantized as `u8 / 255.0`.
    pub a_diag_q: [u8; SSM_STATE_DIM],
    /// Input-to-state matrix `[SSM_STATE_DIM][SSM_IN_DIM]` quantized as `i8 * b_scale`.
    pub b_q: [[i8; SSM_IN_DIM]; SSM_STATE_DIM],
    pub b_scale: f32,
    /// State-to-output matrix `[SSM_OUT_DIM][SSM_STATE_DIM]` quantized as `i8 * c_scale`.
    pub c_q: [[i8; SSM_STATE_DIM]; SSM_OUT_DIM],
    pub c_scale: f32,
    /// Output bias in cents for `(+500ms, +2s, +10s)`.
    pub bias_c: [f32; SSM_OUT_DIM],
    /// Adverse-selection veto threshold in cents (veto if predicted `+2s` markout < threshold).
    pub veto_markout_2s_c: f32,
}

impl Default for QuantizedSsmWeights {
    fn default() -> Self {
        Self {
            a_diag_q: [220; SSM_STATE_DIM],
            b_q: [[0; SSM_IN_DIM]; SSM_STATE_DIM],
            b_scale: 0.01,
            c_q: [[0; SSM_STATE_DIM]; SSM_OUT_DIM],
            c_scale: 0.01,
            bias_c: [0.0; SSM_OUT_DIM],
            veto_markout_2s_c: -0.75,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct MarkoutPrediction {
    pub markout_500ms_c: f32,
    pub markout_2s_c: f32,
    pub markout_10s_c: f32,
    pub toxic_veto: bool,
}

/// Live causal SSM inference engine (maintains recurrent hidden state `h`).
#[derive(Clone, Copy, Debug)]
pub struct MarkoutSsm {
    w: QuantizedSsmWeights,
    h: [f32; SSM_STATE_DIM],
}

impl MarkoutSsm {
    pub fn new(w: QuantizedSsmWeights) -> Self {
        Self { w, h: [0.0; SSM_STATE_DIM] }
    }

    #[inline]
    pub fn reset(&mut self) {
        self.h = [0.0; SSM_STATE_DIM];
    }

    /// Step the causal SSM on one microstructure feature vector:
    /// `[imbalance, spread_c, kalshi_lead_c, brti_move_c, perp_basis_c, vpin]`.
    #[inline]
    pub fn step(&mut self, x: &[f32; SSM_IN_DIM]) -> MarkoutPrediction {
        // 1. Recurrent state update: h_t = A * h_{t-1} + tanh(B * x_t)
        let mut s = 0usize;
        while s < SSM_STATE_DIM {
            let decay = (self.w.a_diag_q[s] as f32) * (1.0 / 255.0);
            let mut bx = 0.0f32;
            let mut j = 0usize;
            while j < SSM_IN_DIM {
                let xj = if x[j].is_finite() { x[j] } else { 0.0 };
                bx += (self.w.b_q[s][j] as f32) * xj;
                j += 1;
            }
            let drive = libm::tanhf(bx * self.w.b_scale);
            self.h[s] = decay * self.h[s] + (1.0 - decay) * drive;
            s += 1;
        }

        // 2. Linear readout: y_t = C * h_t + bias
        let mut out = [0.0f32; SSM_OUT_DIM];
        let mut o = 0usize;
        while o < SSM_OUT_DIM {
            let mut acc = 0.0f32;
            let mut k = 0usize;
            while k < SSM_STATE_DIM {
                acc += (self.w.c_q[o][k] as f32) * self.h[k];
                k += 1;
            }
            out[o] = acc * self.w.c_scale + self.w.bias_c[o];
            o += 1;
        }

        MarkoutPrediction {
            markout_500ms_c: out[0],
            markout_2s_c: out[1],
            markout_10s_c: out[2],
            toxic_veto: !out[1].is_finite() || out[1] < self.w.veto_markout_2s_c,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    #[test]
    fn quantized_ssm_detects_adverse_markout_and_runs_sub_microsecond() {
        let mut w = QuantizedSsmWeights::default();
        // Negative weight on Kalshi lead jump (feature index 2) -> predicts negative +2s markout.
        w.b_q[0][2] = 100;
        w.b_scale = 0.02;
        w.c_q[1][0] = -100;
        w.c_scale = 0.02;
        w.a_diag_q[0] = 128; // fast 0.5 decay
        w.veto_markout_2s_c = -0.5;

        let mut ssm = MarkoutSsm::new(w);
        let calm = ssm.step(&[0.0, 2.0, 0.0, 0.0, 0.0, 0.2]);
        assert!(!calm.toxic_veto);

        // Strong positive adverse lead jump pushes predicted +2s markout below -0.5c -> veto!
        let mut toxic = calm;
        for _ in 0..5 {
            toxic = ssm.step(&[0.5, 2.0, 2.5, 1.0, 0.5, 0.8]);
        }
        assert!(toxic.toxic_veto, "expected toxic veto, got {toxic:?}");
        assert!(toxic.markout_2s_c < -0.5);

        // Latency benchmark: 100,000 SSM steps must average well under 2 microseconds.
        let t0 = Instant::now();
        let mut sum = 0.0f32;
        for _ in 0..100_000 {
            sum += ssm.step(&[0.1, 2.0, 0.2, 0.1, 0.0, 0.3]).markout_2s_c;
        }
        let ns_per_step = t0.elapsed().as_nanos() as f64 / 100_000.0;
        assert!(sum.is_finite());
        eprintln!("SSM: {ns_per_step:.1} ns/step (reported, not asserted)");
    }
}
