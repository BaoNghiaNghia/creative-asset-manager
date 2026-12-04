//! Bounded deterministic pixel kernel, no network or file access.
use std::panic::{catch_unwind, AssertUnwindSafe};
const MAX_PIXELS: usize = 1_048_576;
const MAX_SHAPES: usize = 3000;
const RECORD: usize = 5;

fn shapes(mask: &[u8], w: usize, h: usize) -> Vec<[u32; RECORD]> {
    let mut visited = vec![false; mask.len()];
    let mut output = Vec::new();
    let mut stack = Vec::new();
    let mut seen = 0;
    for start in 0..mask.len() {
        if mask[start] == 0 || visited[start] { continue; }
        stack.push(start);
        visited[start] = true;
        let (mut x0, mut y0) = (start % w, start / w);
        let (mut x1, mut y1) = (x0, y0);
        let mut area = 0usize;
        while let Some(point) = stack.pop() {
            let (x, y) = (point % w, point / w);
            area += 1;
            x0 = x0.min(x); x1 = x1.max(x);
            y0 = y0.min(y); y1 = y1.max(y);
            for ny in y.saturating_sub(1)..=(y + 1).min(h - 1) {
                for nx in x.saturating_sub(1)..=(x + 1).min(w - 1) {
                    if nx == x && ny == y { continue; }
                    let other = ny * w + nx;
                    if mask[other] != 0 && !visited[other] {
                        visited[other] = true;
                        stack.push(other);
                    }
                }
            }
        }
        seen += 1;
        if seen > MAX_SHAPES { break; }
        let (sx, sy) = (x1 - x0 + 1, y1 - y0 + 1);
        if area >= 2 && sx <= 5.max(w / 7) && sy <= 5.max(h / 7)
            && sx <= sy * 3 && sy <= sx * 8 && sy >= 2
            && (area as f64) / ((sx * sy) as f64) <= 0.73 {
            output.push([x0 as u32, y0 as u32, x1 as u32, y1 as u32, area as u32]);
        }
    }
    output
}
#[no_mangle]
pub extern "C" fn cam_native_abi_version() -> u32 { 1 }

/// Returns record count or negative error.
/// Safety: caller owns valid, non-overlapping buffers of the supplied lengths.
#[no_mangle]
pub unsafe extern "C" fn cam_native_shapes(
    mask: *const u8, len: usize, width: u32, height: u32,
    out: *mut u32, out_len: usize,
) -> i32 {
    let (w, h) = (width as usize, height as usize);
    if mask.is_null() || out.is_null() || w == 0 || h == 0
        || w.checked_mul(h) != Some(len) || len > MAX_PIXELS
        || out_len < MAX_SHAPES * RECORD
        || (out as usize) % std::mem::align_of::<u32>() != 0 { return -1; }
    match catch_unwind(AssertUnwindSafe(|| {
        let input = unsafe { std::slice::from_raw_parts(mask, len) };
        let records = shapes(input, w, h);
        let target = unsafe { std::slice::from_raw_parts_mut(out, MAX_SHAPES * RECORD) };
        for (i, row) in records.iter().enumerate() {
            target[i * RECORD..(i + 1) * RECORD].copy_from_slice(row);
        }
        records.len() as i32
    })) { Ok(count) => count, Err(_) => -2 }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn empty() { assert!(shapes(&[0; 64], 8, 8).is_empty()); }
    #[test] fn diagonal_is_connected() {
        let mut m = vec![0; 100]; m[11] = 1; m[22] = 1;
        assert_eq!(shapes(&m, 10, 10), vec![[1,1,2,2,2]]);
    }
    #[test] fn bad_dimensions_rejected() {
        let mut out = [0u32; MAX_SHAPES * RECORD];
        assert_eq!(unsafe { cam_native_shapes([1u8].as_ptr(), 1, 2, 2, out.as_mut_ptr(), out.len()) }, -1);
    }
}
