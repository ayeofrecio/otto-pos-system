# BIR POS Compliance Review: Shoe Retail POS (VAT-registered)

## Context
Review of this POS against the "Philippines BIR POS Software Compliance Checklist (VAT)" (prepared 17 Oct 2026). The POS is built for a **shoe store, not a restaurant**. Reviewed 2026-10-17 on branch `feature/audit-logging`. Findings come from reading the code; nothing was run.

**Verdict: NOT READY.**
- The cashier flow, the invoice series, the X/Z printouts and the audit log are a reasonable base.
- But most backend reports are missing.
- Several defects make the VAT and grand-total figures wrong.
- The invoice cannot be reproduced reliably.

The plan below covers the gaps in priority order.

### Shoe-store scoping (what we can mark N/A or simplify)
- **SC/PWD 20% VAT-exempt discount.**
  - RA 9994 and RA 10754 make this discount mandatory for medicines, restaurants, hotels, transport, recreation and funeral services.
  - Footwear and apparel are not covered, so for a shoe store it is generally **N/A**.
  - The POS currently has SC and PWD 20% buttons. If the store gives these voluntarily, they are ordinary promo discounts with VAT still applied, not VAT-exempt sales. Labelling them "SC/PWD" invites audit questions.
  - *Confirm with the RDO or a tax adviser.*
- **Zero-rated sales:** N/A unless the store sells to PEZA/BOI-registered or export customers.
- **VAT-exempt sales:** rarely applies to footwear. Keep the plumbing but expect zeros.
- **Restaurant items** (service charge, dine-in/takeout, tables, kitchen voids): N/A. None of these exist in the code, which is good.
- **Shoe-specific risk: returns and size exchanges** happen far more often than in restaurants. The return/exchange controls below therefore matter most.

## Checklist scorecard

| # | Control | Status | Key evidence |
|---|---|---|---|
| 1.1 | Setup matches BIR registration/PTU | **FAIL** | No TIN/MIN/serial/PTU/accreditation fields; free text only in `TerminalReceiptHeader` ([sales/models.py:976-1019](../sales/models.py#L976-L1019)) |
| 1.2 | Invoice shows seller, TIN, date, serial, particulars | **PARTIAL** | "SALES INVOICE" and SI# print. Branch is not printed. PTU/accreditation footers are seeded as `record` type and never print ([sales/views.py:3363-3370](../sales/views.py#L3363-L3370)). Customer name/TIN/address fields are missing. |
| 1.3 | Sequential, unique invoice numbers | **FAIL** | No row lock in `_get_next_transaction_no` ([sales/views.py:421-432](../sales/views.py#L421-L432)) and no unique constraint, so duplicate numbers are possible. Abandoned/suspended carts leave gaps. The counter can be rewound by `init_posnbr --force`, the admin and the Z-read. |
| 1.4 | VATable/exempt/zero-rated shown, VAT correct | **FAIL** | Seed `vat=12.0000` is read as 1200% ([sales/views.py:480-481](../sales/views.py#L480-L481)). `cart_add` never copies `Item.tax_code`. VAT is computed **before** the transaction discount ([sales/views.py:2630-2648](../sales/views.py#L2630-L2648)). The HTML receipt reads the wrong key `vat_exempt_amount` ([templates/sales/receipt.html:87](../templates/sales/receipt.html#L87)). |
| 1.5 | SC/PWD itemized with ID details | **N/A (shoes)\*** | If kept, these must become plain promo discounts. Currently 20% off the VAT-inclusive price with no ID capture. |
| 1.6 | Voids/refunds with reason, approver, no silent erase | **FAIL** | Line void needs no PIN or reason. `cart_void_previous` edits the original sale in place ([sales/views.py:1114-1214](../sales/views.py#L1114-L1214)). `cart_remove`/`cart_new` delete without an audit entry. Returns have no reason and can be refunded twice. Admin allows deleting sales. |
| 2.1 | BIR Sales Summary Report (VATable/exempt/zero) | **FAIL** | Only a per-session "Series Sales" PDF exists ([reports/](../reports/)) |
| 2.2 | Report identifies date, branch, MIN | **FAIL** | No date range, no MIN, store/terminal hard-coded to "001" |
| 2.3 | VATable net of VAT, output VAT separate | **FAIL** | VAT figures are wrong (see 1.4) |
| 2.4 | Accounts for discounts/refunds/voids | **PARTIAL** | Only on the Z printout. Transaction discounts are left out of the Z. |
| 2.5 | Totals reconcile | **FAIL** | X gross and Z gross use different formulas. Z gross includes voided transactions ([sales/views.py:3614-3617](../sales/views.py#L3614-L3617)). |
| 2.6 | SC/PWD books, Void report | **FAIL** (Void) / N/A (SC/PWD\*) | No void, refund or discount reports |
| 2.7 | Reprint reports without changing data | **FAIL** | Z cannot be reprinted after close. Receipt reprint is not marked REPRINT and happens on every GET of `/pos/receipt/`. |
| 3.1 | X/Z readings | **PARTIAL** | Both exist. Z has no Z-counter or reset counter, and VAT-exempt is hard-coded to 0. |
| 3.2 | Z closes the day, no backdating | **FAIL** | A new session can be opened on a day that already had a Z ([sales/views.py:489-524](../sales/views.py#L489-L524)). The guard middleware fails open. The session date and sale dates can differ. |
| 3.3 | Grand total preserved, cannot be reset | **FAIL** | The printed OLD grand total is always 0 because the attribute name is wrong ([sales/views.py:3650-3663](../sales/views.py#L3650-L3663)). `grand_tot` can be edited in admin. |
| 3.4 | Backup/recovery | **FAIL** | No backup at all. "Cloud sync" is a random mock ([static/sales/cloud-sync.js](../static/sales/cloud-sync.js)). The setup doc tells users to `DROP DATABASE`. |
| 3.5 | Roles/audit for voids, overrides, reprints | **PARTIAL** | The audit log is good. Gaps: PIN = login password, self-approval, no PIN for discounts or price override, reprints not logged, price override not saved on `TransactionItem`. |
| 3.6 | E-journal retention | **FAIL** | No e-journal. `purge_logs` deletes audit rows after 730 days (BIR retention is 10 yrs). |
| 4.x | Monthly eSales per MIN | **FAIL** | No monthly aggregation, no MIN |
| 5.x | Testing & sign-off | **FAIL** | No tests for VAT, refunds, voids or Z-read |

Other risk found: **full card numbers are stored** in `Payment.card_number` ([sales/models.py:145](../sales/models.py#L145)). This is a PCI-DSS issue, not a BIR one, but it should be fixed.

## Remediation plan (phased)

### Phase 1: Correctness of money and numbers (must fix first)
1. **VAT rate:** store it as a fraction (data migration to change 12 → 0.12). Read it per request from `TerminalConfiguration`, not at import time. Use one helper everywhere, replacing the hard-coded 0.12 in [sales/helper.py:34](../sales/helper.py#L34), [sales/views.py:3668](../sales/views.py#L3668) and [sales/views.py:4017](../sales/views.py#L4017).
2. **Tax code:**
   - Copy `Item.tax_code` into `TempTransaction.item_tax_code` in `cart_add`.
   - Add `tax_code`, `vatable_amount`, `vat_amount`, `old_price` and `price_override` to `TransactionItem` (migration).
3. **VAT after discount:** allocate the transaction discount pro rata to lines, then compute VAT on the net amount. Round each line to 2 places (ROUND_HALF_UP). The header totals are the sum of the lines.
4. **Invoice numbers:**
   - Draw the number atomically (`select_for_update` on `POSTransNumber`).
   - Add a unique constraint on (`terminal`, `transaction_no`) for sale-type headers.
   - Assign the number **at payment**, not on the first scan, so abandoned carts leave no gaps.
   - Remove rewind paths: `init_posnbr --force` may only move forward, the counter is read-only in admin, and the Z-read stops writing `transaction_no`.
5. **Grand total:**
   - Fix the attribute lookup (`grand_tot`).
   - Add `z_counter` and `reset_counter`.
   - Make `POSTransNumber` and `AccountingSummary` read-only and non-deletable in admin.
6. **Z/X figures:**
   - One shared aggregation function for X, Z and reports. It excludes voids from gross, includes transaction discounts, and reads stored VAT figures instead of recomputing them.
   - Fix the receipt key `vat_exempt`.

### Phase 2: Audit controls (voids / returns / exchanges)
1. **Void previous:**
   - Route `cart_void_previous2`, which creates a separate void document referencing the original. Delete the in-place-edit version and the duplicate function definitions (returns at 1692/1820/1885, price override at 1597).
2. **Line void, discounts, price override, return un-flag:** require a reason code plus a supervisor PIN.
3. **Approver checks:**
   - Reject self-approval.
   - Add a lockout after failed attempts.
   - Use a separate supervisor PIN field instead of the login password.
4. **Returns:**
   - Track `returned_qty` against the original line to block refunding the same item twice.
   - Store the reason and approver on the header.
   - Model a **size exchange** as a return plus a new sale in one transaction.
5. **`cart_remove` / `cart_new`:** audit-log them. Once numbers are assigned at payment, these no longer burn numbers.
6. **Admin:** block deleting or adding sales, payments and summaries. Change `TransactionHeader.session` to `on_delete=PROTECT`.
7. **Retention and receipts:**
   - Raise `purge_logs` retention to 10 years and disable purging of transaction tables.
   - Add an explicit, PIN-gated receipt reprint marked "REPRINT" and audited. Stop auto-printing on GET.

### Phase 3: Day close
1. **One Z per business day per terminal:** block `open_session` on a day that already has a Z. Use `get_business_date` for both the session and its sales.
2. **POS guard:** make `POSGuardMiddleware` fail closed for sale POSTs when a Z is due.
3. **Before Z:** refuse to close the day while suspended carts exist.
4. **Store the Z:** save a full Z snapshot (JSON of the printed figures plus the Z-counter) so it can be reprinted ("REPRINT") after close. This also gives a recovery path when printing fails.
5. **Cash in/out:** include it in expected cash and in the Z.

### Phase 4: BIR identity and invoice layout
1. **Terminal fields:** add structured fields to `TerminalConfiguration`: registered name, address, VAT REG TIN, branch code, MIN, serial no., PTU no. + date, accreditation no. + date, supplier name/TIN/address. Edit them through admin only, with changes audited.
2. **Receipt and printer output:**
   - Print these fields in both the HTML receipt and the thermal receipt instead of free text.
   - Print zero-rated, and print branch.
   - Add a customer name/TIN/address block (needed for B2B invoices).
3. **SC/PWD buttons:** relabel or remove them according to the decision below.

### Phase 5: Backend reports (new `reports/services/bir_*.py`, reusing the Phase 1 aggregation)
1. **BIR Sales Summary Report (RMO 24-2023 Annex E-1 columns):**
   - Columns: date, beginning/ending SI, beginning/ending grand total, gross, VATable (net), VAT, exempt, zero-rated, discounts by type, returns, voids, net, Z-counter, reset counter.
   - Filter by date range and terminal. Export PDF + CSV/Excel.
2. **Other reports:** Void report, Return/Refund report, Discount report, transaction listing/e-journal export.
3. **Monthly eSales sheet per MIN:** gross, VATable, exempt, zero-rated, last SI of the month.
4. **Access:** protect all report views with `manager_required`.

### Phase 6: Backup and tests
1. **Backup:**
   - Management command `backup_db` (mysqldump to a dated file plus a copy off the machine) and a Windows Task Scheduler how-to.
   - Restore doc tested once.
   - Remove the `DROP DATABASE` line from the setup doc.
   - Remove or label the mock cloud sync.
2. **Tests** in `sales/tests.py`:
   - Sale types: VATable sale, exempt sale, transaction discount with VAT reconciliation, return/exchange, double-return blocked, void previous.
   - Numbering: concurrent invoice numbers are unique.
   - Day close: Z totals = sum of invoices = Sales Summary, grand total accumulates, Z blocks reopen.

## Verification
- `python manage.py test sales auditlog` (new tests above) passes.
- **Manual end-to-end** on the dev DB:
  - Ring up a VATable sale, a discounted sale, a size exchange and a void-previous.
  - Run X then Z.
  - Generate the Sales Summary for the day.
  - Check that invoice, Z, Summary and transaction listing totals agree to the centavo.
  - Check that the reprinted Z shows "REPRINT".
- Backup: run `backup_db`, restore into a scratch DB, and confirm the invoice counter and grand total match.

## Open decision
- **SC/PWD buttons on a shoe POS:**
  - The recommended option is to remove them, or to rename them to promo discounts that keep VAT.
  - The other option is to keep them as statutory VAT-exempt discounts. That requires ID capture and SC/PWD sales books, and it only applies if the store's tax adviser says the store must give them.
