//! Native placement and execution-receipt selection for the Python ordermatcher.
//!
//! Build standalone with rustc --edition=2021 --crate-type=cdylib -O. The Python
//! orchestration owns book slice lifetimes, canonical mirror keys and result serialization.

mod ordermatch_attribution;

#[repr(C)]
pub struct Level {
    venue_ms: i64,
    receipt_ns: i64,
    delta: f64,
}

#[repr(C)]
pub struct Placement {
    lo_ms: i64,
    hi_ms: i64,
    cutoff_ms: i64,
    cutoff_ns: i64,
    size: f64,
    tolerance: f64,
    has_fill: u8,
}

/// # Safety
/// For a nonzero length, levels and selected must designate separate arrays of length n.
/// rejected must designate a writable counter. A zero count requires no input/output arrays.
#[no_mangle]
pub unsafe extern "C" fn om_placement_candidates(
    levels: *const Level,
    n: usize,
    bounds: *const Placement,
    selected: *mut usize,
    rejected: *mut usize,
) -> usize {
    let bounds = unsafe { &*bounds };
    unsafe { *rejected = 0 };
    if n == 0 {
        return 0;
    }
    let levels = unsafe { std::slice::from_raw_parts(levels, n) };
    let selected = unsafe { std::slice::from_raw_parts_mut(selected, n) };
    scan_candidates(levels, bounds, selected, unsafe { &mut *rejected })
}

fn scan_candidates(levels: &[Level], bounds: &Placement, selected: &mut [usize], rejected: &mut usize) -> usize {
    let mut written = 0;
    for (i, level) in levels.iter().enumerate() {
        if level.venue_ms < bounds.lo_ms
            || level.venue_ms > bounds.hi_ms
            || level.delta <= 0.0
            || !((level.delta - bounds.size).abs() <= bounds.tolerance)
        {
            continue;
        }
        if bounds.has_fill != 0 && (level.venue_ms > bounds.cutoff_ms || level.receipt_ns >= bounds.cutoff_ns) {
            *rejected += 1;
        } else {
            selected[written] = i;
            written += 1;
        }
    }
    written
}

#[repr(C)]
pub struct Execution {
    venue_ms: i64,
    receipt_ns: i64,
    size: f64,
    terms_match: u8,
}

#[repr(C)]
pub struct SignedFill {
    block_ms: i64,
    window_ms: i64,
    size: f64,
    tolerance: f64,
    check_size: u8,
}

/// Select the earliest-received report iff every report is compatible and has
/// the same venue timestamp. The first input wins an exact receipt tie.
///
/// # Safety
/// For a nonzero length, reports must designate n initialized Execution values.
/// fill must designate one initialized SignedFill.
#[no_mangle]
pub unsafe extern "C" fn om_bind_execution(reports: *const Execution, n: usize, fill: *const SignedFill) -> usize {
    if n == 0 {
        return usize::MAX;
    }
    let reports = unsafe { std::slice::from_raw_parts(reports, n) };
    bind_execution(reports, unsafe { &*fill }).unwrap_or(usize::MAX)
}

fn bind_execution(reports: &[Execution], fill: &SignedFill) -> Option<usize> {
    let first = reports.first()?;
    let mut earliest = 0;
    for (i, report) in reports.iter().enumerate() {
        if report.venue_ms != first.venue_ms || report.venue_ms.abs_diff(fill.block_ms) > fill.window_ms as u64 || report.terms_match == 0 {
            return None;
        }
        if fill.check_size != 0 && !((fill.size - report.size).abs() <= fill.tolerance) {
            return None;
        }
        if report.receipt_ns < reports[earliest].receipt_ns {
            earliest = i;
        }
    }
    Some(earliest)
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Pair {
    distance: u64,
    order_rank: usize,
    key_rank: usize,
    event_index: usize,
    physical_rank: usize,
    source_index: usize,
}

/// # Safety
/// For a nonzero length, pairs and selected must designate nonaliasing writable arrays of length n.
/// An empty input consumes no pointers.
#[no_mangle]
pub unsafe extern "C" fn om_claim_placements(
    pairs: *mut Pair,
    n: usize,
    n_orders: usize,
    n_physical: usize,
    selected: *mut usize,
) -> usize {
    if n == 0 {
        return 0;
    }
    let pairs = unsafe { std::slice::from_raw_parts_mut(pairs, n) };
    let selected = unsafe { std::slice::from_raw_parts_mut(selected, n) };
    pairs.sort_unstable_by_key(|pair| {
        (pair.distance, pair.order_rank, pair.key_rank, pair.event_index, pair.physical_rank, pair.source_index)
    });
    let mut claimed_order = vec![false; n_orders];
    let mut claimed_level = vec![false; n_physical];
    let mut written = 0;
    for pair in pairs {
        if !claimed_order[pair.order_rank] && !claimed_level[pair.physical_rank] {
            claimed_order[pair.order_rank] = true;
            claimed_level[pair.physical_rank] = true;
            selected[written] = pair.source_index;
            written += 1;
        }
    }
    written
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn placement_checks_both_clocks_and_keeps_scan_order() {
        let levels = [
            Level { venue_ms: 10, receipt_ns: 22, delta: 7.0 },
            Level { venue_ms: 11, receipt_ns: 20, delta: 7.0 },
            Level { venue_ms: 9, receipt_ns: 10, delta: 7.0 },
            Level { venue_ms: 14, receipt_ns: 21, delta: 7.0 },
            Level { venue_ms: 12, receipt_ns: 20, delta: 7.0 },
            Level { venue_ms: 12, receipt_ns: 20, delta: f64::NAN },
        ];
        let mut output = [0; 6];
        let mut rejected = 0;
        let bounds = Placement { lo_ms: 10, hi_ms: 20, cutoff_ms: 12, cutoff_ns: 22, size: 7.0, tolerance: 0.02, has_fill: 1 };
        let n = scan_candidates(&levels, &bounds, &mut output, &mut rejected);
        assert_eq!(&output[..n], &[1, 4]);
        assert_eq!(rejected, 2);
    }

    #[test]
    fn claims_one_physical_level_and_uses_the_lexical_tie_break() {
        let mut pairs = [
            Pair { distance: 1, order_rank: 1, key_rank: 0, event_index: 0, physical_rank: 0, source_index: 0 },
            Pair { distance: 1, order_rank: 0, key_rank: 1, event_index: 0, physical_rank: 0, source_index: 1 },
            Pair { distance: 2, order_rank: 1, key_rank: 0, event_index: 1, physical_rank: 1, source_index: 2 },
        ];
        let mut selected = [0; 3];
        let count = unsafe { om_claim_placements(pairs.as_mut_ptr(), pairs.len(), 2, 2, selected.as_mut_ptr()) };
        assert_eq!(&selected[..count], &[1, 2]);
    }

    #[test]
    fn execution_requires_agreement_and_uses_earliest_receipt() {
        let fill = SignedFill { block_ms: 50, window_ms: 100, size: 7.0, tolerance: 0.02, check_size: 1 };
        let mut reports = [
            Execution { venue_ms: 48, receipt_ns: 20, size: 7.0, terms_match: 1 },
            Execution { venue_ms: 48, receipt_ns: 19, size: 7.0, terms_match: 1 },
        ];
        assert_eq!(bind_execution(&reports, &fill), Some(1));
        reports[1].venue_ms = 49;
        assert_eq!(bind_execution(&reports, &fill), None);
        reports[1].venue_ms = 48;
        reports[0].size = f64::INFINITY;
        assert_eq!(bind_execution(&reports, &fill), None);
    }
}
