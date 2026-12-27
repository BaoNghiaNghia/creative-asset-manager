# Visible ink fit for separated designs

## Scope

Offline candidate for CAM and the Windows C1717 stock renderer. Keep the source SHA, PNG, native dimensions, rights and manual review policy unchanged. A private fitted view is available with `?fit=ink` on a verified native master's original route. The plain URL still returns the immutable master. Only the full gallery and hover view use the fitted URL. The small thumbnail and error fallback can still show the old margins.

The renderer measures on decoded RGBA. The server independently measures the same master and validates every output pixel against the supplier photo. Both paths use the existing 80% fit once, the existing chest or center placement, the collar clearance and the existing no-upscale limit. The normal front envelope is 700 × 900 px on a 2000 × 2000 canvas. A smaller source can still be smaller than this envelope. Physical print dimensions require separate calibration.

## Detection and failure cases

Use an alpha mask relative to the peak opacity, with an 8/255 support threshold for an opaque design. Start with the stronger strokes, then include the nearby low-opacity strokes. A distant region can be ignored only if it is fainter than or equal to one third of peak opacity, at least one twelfth of the main span away (minimum 8 px), no larger than one twelfth of that span on either axis and at most 0.2% of supported alpha mass. Keep two pixels of adjacent soft edges when supported at 3/255. Detection uses opacity alone. It does not treat light ink as background. The crop retains exact source pixels within the fitted rectangle, without recoloring or warping them.

A tiny detached translucent decoration may resemble background residue. Conversely, a detached opaque dot remains in the frame. Inspect the original next to the fitted view for these cases. Do not replace the original or certify a design automatically. Plans with changed preflight evidence must be measured again.

## Offline checks

For the cabin master at 864 × 1152, raw nonzero alpha spans 862 × 1151. Both implementations returned [11, 263, 852, 892) in source pixels, or 841 × 629. The front destination starts at (650, 528) and spans 700 × 524. A stock front with the usual collar clearance previously placed the main visible region around (672, 621) at 658 × 492. Ivory used a different minimum top edge. These are calculated mockup pixels, not a physical print approval.

The native master was read in memory. The fitted pixels matched the corresponding source for all three padding trials. A synthetic stock render with those dimensions gave byte-identical output under three translations, with zero differences under the independent forward check. Automated regression coverage includes test_ink_bounds.py, test_picked_stock.py and ink-bounds.test.mjs. No assets, credentials or live jobs belong in this test set.

## Release and rollback

1. Release the API before the workers. It validates legacy C1717_STOCK_INK_1 and new C1717_STOCK_INK_2 receipts against their exact renderer identity. It also identifies a V2 Main to subsequent roles. Preserve the reviewed source and palette checks.
2. Ship the separate Etsy DesignCell client change with the same API. Old clients still receive original bytes. Confirm a fitted full preview, a late or failed image load, and the unchanged source resolution.
3. On the Windows host use the existing paired agent installation with the approved supplier files and codecs. Wait for any pending stock dispatch to finish. Stage ink-bounds.mjs, stock-main-1221.mjs and stock-proof-1221.mjs together under workers/picked-fleet-v2, with backups. Keep the installed dispatcher, stock pipeline, file bindings, schedule and local journals intact. Verify a private offline render and the independent server pixel check before activating the group. The earlier dispatcher in the Linux source tree is not the current Windows dispatcher.
4. For rollback drain V2 dispatches and galleries first. Restore all three worker files as a group. Keep the compatible API for any V2 receipts and anchors still in use. Removing the client change restores the original preview. No database migration, new dependency, change to access rules or bulk rewrite is required.

## Top-aligned 68% fit (`C1717_STOCK_INK_3`)

`C1717_STOCK_INK_3` keeps the same visible-ink detector (`visible_ink_bounds` and `visibleInkRect`) while reducing the printed graphic by 15% from the `C1717_STOCK_INK_2` footprint (`0.8 * 0.85 = 0.68`, capped at `0.85` so smaller masters also shrink by 15% without upscaling) and locking top-edge vertical alignment:

- **Front envelope**: max `595 × 765 px` on the `2000 × 2000` canvas, horizontally centered around `x = 1000` (`x = floor(1000 - W/2 + 0.5)`) and top-aligned at `y = 416` on standard stock (`y = 435` on Ivory), giving a uniform `81 px` collar-to-first-ink clearance across tall, square, and wide designs.
- **Left and right chest envelope**: max `218 × 245 px`, horizontally centered around `x = 1260` (`left_chest`) or `x = 740` (`right_chest`) and top-aligned at `y = 482` on standard stock (`y = 501` on Ivory).
- **Compatibility**: the API continues validating legacy `C1717_STOCK_INK_1` and `C1717_STOCK_INK_2` receipts against their original geometry and propagates `stock_renderer` through `picked_main_anchor.grant()` for both `C1717_STOCK_INK_2` and `C1717_STOCK_INK_3`.

## Expanded collar clearance (`C1717_STOCK_INK_4`)

`C1717_STOCK_INK_4` retains the exact `68%` visible-ink footprint (`scale = min(0.85, 0.68 * ...)`) and horizontal centering of `C1717_STOCK_INK_3` while lowering the top-aligned anchor so printed designs sit at standard commercial POD collar clearance (`~6.3 cm` / `~2.5 in`, `14%` of shirt torso width) instead of crowding the ribbed collar seam:

- **Front envelope**: max `595 × 765 px` on the `2000 × 2000` canvas, horizontally centered around `x = 1000` and top-aligned at `y = 488` on standard stock (`y = 507` on Ivory), providing a uniform `153 px` (`~14%` torso-width) gap below the lower collar rib (`y = 335` standard / `354` Ivory) while keeping tall `765 px` designs at `y + H <= 1272` (well above the `1650` hem guard).
- **Left and right chest envelope**: max `218 × 245 px`, horizontally centered around `x = 1260` (`left_chest`) or `x = 740` (`right_chest`) and top-aligned at `y = 554` on standard stock (`y = 573` on Ivory).
- **Compatibility**: `RENDERERS` and `picked_main_anchor.grant()` continue supporting `C1717_STOCK_INK_1`, `C1717_STOCK_INK_2`, `C1717_STOCK_INK_3`, and `C1717_STOCK_INK_4` so in-flight packs finish without pixel mismatch.
