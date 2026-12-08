# Customer-to-customer SIM stock transfer — design

**Date:** 2026-12-08
**Status:** Proposed and implemented in the same PR (cloud agent run; assumptions listed below for review)

## الملخص (للمالك)

إضافة عملية واحدة جديدة: **نقل مخزون شرائح من زبون إلى زبون آخر**، بدون المرور بالمخزون الرئيسي.
تغطّي الحالتين: زبون عنده عجز فيأخذ من زبون ثاني، وزبون يعمل كنقطة توزيع رئيسية ويُوزَّع من عنده.
كل التغييرات داخل تطبيق `inventory` فقط؛ لا تغيير على المبيعات أو ديون الزبائن أو أرصدة الشركات.

## Intent

Management can move SIM stock straight from one customer to another. Two real cases:

1. **Shortage cover** — customer B runs out, so B is sent to take SIMs from customer A.
2. **Distribution points** — some customers hold bulk stock and other customers are supplied from them.

Both are the same stock operation: quantity leaves A's balance and lands in B's balance for one product line.
Today this takes two steps (return A → main, allocate main → B), which misstates main stock history and is easy to get half-done.

## What stays exactly as it is

- `SimStockBalance` (schema, constraints) and every existing movement type.
- `receive_main_stock`, `allocate_to_customer`, `return_from_customer`, `set_balance_quantity`, `adjust_balance`, `mark_damaged`, `record_manual_sale`, `consume_sim_for_sale`, `reverse_sim_for_cancelled_sale`: no signature or behaviour change.
- Sales flow: a New SIM sale still deducts from the payer's customer stock when it has any, otherwise from main. After a transfer the receiving customer simply has stock.
- Customer money: stock held by a customer is consignment (allocation never touched `CustomerLedger` / `current_balance`), so a transfer writes **no** ledger rows and changes no balance.
- URLs, URL names, GET/POST field names and element ids of every existing inventory page.
- Employees stay read-only in inventory.
- Apps `customers`, `sales`, `companies`, `reports`: no code change.

## Data model (additive only)

`inventory.SimStockMovement`:

- New movement type `CUSTOMER_TRANSFER = "customer_transfer"` — label "Transfer between customers".
- New nullable FK `to_customer → customers.Customer` (`SET_NULL`, `related_name="sim_stock_movements_received"`): the receiving customer.

For a transfer row: `from_balance` = source customer balance, `to_balance` = receiving customer balance, `customer` = source customer, `to_customer` = receiving customer.
`to_customer` is stored (not derived from `to_balance`) because `delete_balance_row` nulls the balance FKs, and history must still say who received the stock.

Migration `inventory/0006`: `AlterField(movement_type choices)` + `AddField(to_customer)`. No data migration; existing rows get `NULL`.

## Service

`inventory.services.transfer_between_customers(*, from_customer, to_customer, product_line, qty, notes, user, serials=None) -> SimStockMovement` (`@transaction.atomic`):

- `qty >= 1`; source and receiver must differ.
- Uses the canonical product line (shared pool per line name), like every other stock write.
- Locks both balance rows with `select_for_update` in ascending customer-pk order (no deadlock between A→B and B→A).
- The source row must already exist with `quantity >= qty`; otherwise `ValueError` naming the customer, what is available and what was asked. No empty source row is created.
- The receiving row is created on demand (`get_or_create`), same as allocation.
- Writes exactly one `SimStockMovement` (+ audit row through `_record_movement`).
- Optional serials (count must equal `qty`, no duplicates): each card must be `WITH_CUSTOMER` at the source for that line; it is re-pointed to the receiver and linked to the movement. Unknown serial → `ValueError`, whole transfer rolls back.
- Main stock and total stock per line are unchanged.

`delete_movement` (existing undo) learns the new type:

- Balances: generic reversal already works (source credited, receiver debited, refused when the receiver no longer holds that quantity).
- A transfer can only be undone when both sides resolve: a missing source row is re-created from `movement.customer`; a missing receiver row means the stock is gone, so the delete is refused with a clear message instead of inventing stock.
- Cards linked to the movement go back to the source customer.

## UI

Entry point: the customer stock page (`inventory:customer_detail`), management only.

- New collapsible panel **"Transfer to another customer"** above "Return to main", shown only when the customer has stock.
  - Receiving customer: name autocomplete (same component and endpoint as "Allocate from main").
  - Product line: only lines this customer holds, each labelled with the available quantity.
  - Quantity, notes, optional serials.
  - POST `action=transfer` to the same URL (existing `action=return` untouched).
- After success: toast "Moved N × line from A to B", redirect back to the same page with the panel still open and the same line selected (`?transfer_line=<line>`) so several customers can be supplied in a row.
- Errors: form-wide → toast; field errors under their field (receiver not picked, typed name does not match the picked customer, same customer, quantity above available).
- Row "Actions" menu on customer balances (stock page and customer stock list) gains **"Transfer to customer"**, a link to the stock page with the panel open and the line preselected (`?transfer_line=<line id>`). Hidden for zero balances.
- Movements page and the line page "Recent movements": a transfer row shows "From A / To B". The movements customer filter matches either side. The movement-type filter lists the new type automatically.
- The customer-name autocomplete script moves from an inline `<script>` in `customer_list.html` to `static/js/inventory-customer-ac.js` (same code, initialised from `data-*` attributes) so both pages share it.

## Server-side guard against a wrong receiver

The picker posts a hidden customer id plus the visible name. If the visible name no longer matches the picked customer (user edited the text after picking), the form is rejected. The success toast always names both customers, and the movement can be deleted to undo.

## Assumptions (change on request)

1. Transfers are management-only, like every other stock write.
2. No money moves with a transfer.
3. A source customer may be inactive (stock must be recoverable); the receiver must be active.
4. No "main point" flag on customers yet. Distribution from a hub customer is the same transfer, started from that customer's stock page. A flag (badge, sort first) can be added later without touching this work.

## Out of scope

- Multi-destination transfer in one submit.
- Employee-initiated transfers or approval flow.
- Changing how sales pick the stock source.
- Fixing the pre-existing unhandled `DoesNotExist` when "Return to main" is given an unknown serial.

## Success criteria

- New tests in `inventory/tests_transfer.py` green; full suite green (baseline: 2061 tests OK).
- `makemigrations --check` clean; `manage.py check` clean.
- UI convention tests (`core/tests_ui_conventions.py`) green.
- Browser check, Arabic RTL + mobile width: transfer happy path, validation errors, undo from movements, and the existing "Allocate from main" autocomplete still works after the script move.
