//! Stage-1 Deterministic Rust Toxicity Shield.
//!
//! Zero-allocation fixed-ring VPIN + `<5 ms` lead-lag cancel-on-spike + Donor Radar
//! behavioral-surplus regime classification.

const VPIN_BUCKETS: usize = 16;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FlowRegime {
    /// Normal balanced flow; standard selective maker quoting allowed.
    Normal,
    /// Persistent donor flow detected; safe to tighten passive spreads.
    DonorSurplus,
    /// Toxic lead jump or extreme VPIN imbalance; pull all passive quotes immediately.
    ToxicVeto,
}

#[derive(Clone, Copy, Debug)]
pub struct ToxicityConfig {
    /// Volume per VPIN bucket (contracts).
    pub bucket_volume: f64,
    /// VPIN threshold in `[0, 1]` above which passive quoting is vetoed.
    pub vpin_veto_threshold: f64,
    /// Absolute probability move in cents on a lead feed (Kalshi/BRTI/Perp) that triggers instant cancel.
    pub lead_jump_veto_c: f64,
    /// Cooldown duration (ns) after a toxic lead jump before re-quoting.
    pub toxic_cooldown_ns: i64,
    /// Duration (ns) a donor-flow print keeps the book in `DonorSurplus` regime.
    pub donor_window_ns: i64,
}

impl Default for ToxicityConfig {
    fn default() -> Self {
        Self {
            bucket_volume: 100.0,
            vpin_veto_threshold: 0.72,
            lead_jump_veto_c: 1.25,
            toxic_cooldown_ns: 1_500_000_000, // 1.5 s
            donor_window_ns: 3_000_000_000,   // 3.0 s
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct ToxicityShield {
    cfg: ToxicityConfig,
    // Fixed-size ring buffer of completed bucket |buy - sell| / bucket_vol ratios.
    ring: [f64; VPIN_BUCKETS],
    ring_head: usize,
    ring_len: usize,
    cur_buy: f64,
    cur_sell: f64,
    last_lead_c: f64,
    has_lead: bool,
    toxic_until_ns: i64,
    donor_until_ns: i64,
}

impl ToxicityShield {
    pub fn new(cfg: ToxicityConfig) -> Self {
        Self {
            cfg,
            ring: [0.0; VPIN_BUCKETS],
            ring_head: 0,
            ring_len: 0,
            cur_buy: 0.0,
            cur_sell: 0.0,
            last_lead_c: 0.0,
            has_lead: false,
            toxic_until_ns: 0,
            donor_until_ns: 0,
        }
    }

    /// Record a public trade print (`is_buy_up`: true if buyer-initiated Up, `is_donor`: Donor Radar hit).
    #[inline]
    pub fn on_trade(&mut self, ts_ns: i64, qty: f64, is_buy_up: bool, is_donor: bool) {
        if !qty.is_finite() || qty <= 0.0 {
            return;
        }
        if is_donor {
            self.donor_until_ns = self.donor_until_ns.max(ts_ns + self.cfg.donor_window_ns);
            // Donor flow is behavioral surplus, not informed toxicity; do not poison VPIN.
            return;
        }
        let mut rem = qty;
        let bvol = self.cfg.bucket_volume.max(1e-6);
        let full_ring = bvol * (VPIN_BUCKETS as f64);
        if rem >= full_ring {
            // O(VPIN_BUCKETS) fast-path for huge trade prints (prevents DoS loop).
            self.ring = [1.0; VPIN_BUCKETS];
            self.ring_len = VPIN_BUCKETS;
            self.ring_head = 0;
            self.cur_buy = 0.0;
            self.cur_sell = 0.0;
            rem %= bvol;
        }
        while rem > 0.0 {
            let space = (bvol - (self.cur_buy + self.cur_sell)).max(0.0);
            let take = rem.min(space);
            if is_buy_up {
                self.cur_buy += take;
            } else {
                self.cur_sell += take;
            }
            rem -= take;
            if self.cur_buy + self.cur_sell >= bvol - 1e-9 {
                let imb = (self.cur_buy - self.cur_sell).abs() / bvol;
                self.ring[self.ring_head] = imb.clamp(0.0, 1.0);
                self.ring_head = (self.ring_head + 1) % VPIN_BUCKETS;
                if self.ring_len < VPIN_BUCKETS {
                    self.ring_len += 1;
                }
                self.cur_buy = 0.0;
                self.cur_sell = 0.0;
            }
        }
    }

    /// Record a sub-millisecond lead-feed update (Kalshi WS mid, live Rust BRTI fair, or Perp implied prob in cents).
    /// Returns `true` if this tick immediately triggers an emergency `CancelAll` veto.
    #[inline]
    pub fn on_lead_tick(&mut self, ts_ns: i64, lead_prob_c: f64) -> bool {
        if !lead_prob_c.is_finite() {
            return false;
        }
        let mut jumped = false;
        if self.has_lead && (lead_prob_c - self.last_lead_c).abs() >= self.cfg.lead_jump_veto_c {
            self.toxic_until_ns = self.toxic_until_ns.max(ts_ns + self.cfg.toxic_cooldown_ns);
            jumped = true;
        }
        self.last_lead_c = lead_prob_c;
        self.has_lead = true;
        jumped
    }

    /// Current VPIN estimate in `[0, 1]` over completed buckets.
    #[inline]
    pub fn vpin(&self) -> f64 {
        if self.ring_len == 0 {
            return 0.0;
        }
        let mut sum = 0.0;
        for i in 0..self.ring_len {
            sum += self.ring[i];
        }
        sum / self.ring_len as f64
    }

    /// Classify the live flow regime at `now_ns` in `<100 ns`.
    #[inline]
    pub fn regime(&self, now_ns: i64) -> FlowRegime {
        if now_ns < self.toxic_until_ns || self.vpin() >= self.cfg.vpin_veto_threshold {
            return FlowRegime::ToxicVeto;
        }
        if now_ns < self.donor_until_ns {
            return FlowRegime::DonorSurplus;
        }
        FlowRegime::Normal
    }
}
