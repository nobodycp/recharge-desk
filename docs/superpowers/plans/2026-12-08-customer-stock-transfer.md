# Customer-to-customer SIM stock transfer — Implementation Plan

**Goal:** Let management move SIM stock directly from one customer to another (shortage cover, distribution from hub customers) with one audited, reversible movement.

**Architecture:** One new movement type and one nullable FK on `SimStockMovement`, one new service function next to `allocate_to_customer`, one new form, one extra POST branch in the existing customer stock view, one new panel partial. Everything is additive and lives in the `inventory` app.

**Tech Stack:** Django 4.2, htmx `hx-boost` shells, Pearl kit (`rd-*`), gettext Arabic.

**Spec:** docs/superpowers/specs/2026-12-08-customer-stock-transfer-design.md

## Global Constraints

- Additive only: no existing service signature, URL name, GET/POST field name, element id or template context key changes.
- No change in apps `customers`, `sales`, `companies`, `reports`.
- All stock writes go through `inventory/services.py`, inside `transaction.atomic`, with `select_for_update`.
- Errors raised as `ValueError` with a translated message; views turn them into `messages.error` (toasts).
- UI: extend a shell, `{% trans %}` everywhere, `rd-*` components, no raw hex, no `alert-*` boxes, no `location.href`, no bind-once guards in the new script.
- New msgids get Arabic in `locale/ar/LC_MESSAGES/django.po` and `tools/fill_ar_translations.py`; rebuild the tracked `django.mo`.
- Baseline before the work: `manage.py test` → 2061 tests OK. Same suite must stay green after every task.

## Risk map (what could break, and the guard)

| Risk | Guard |
|---|---|
| Migration breaks production data | Nullable FK + choices only; no data migration; `makemigrations --check` |
| Existing movement rows render differently | Template branch only for `movement_type == "customer_transfer"`; existing `test_movements_page_labels_main_stock_source` stays green |
| Movements customer filter changes results | `Q(customer…) \| Q(to_customer…)`; old rows have `to_customer NULL`, so results are identical; existing `test_movements_customer_filter_is_text_search` stays green |
| `delete_movement` regression | New branch keyed on the new type only; existing `DeleteMovementReversesStockTests` stay green |
| "Allocate from main" autocomplete breaks when the script moves | Function body moved verbatim; ids unchanged; kit tests assert the ids and script tag; browser check |
| Row "Actions" popover breaks | One extra `if (d.invTransferUrl)` item; attribute absent on main-stock rows; browser check |
| Deadlock between opposite transfers | Lock order by customer pk |
| Stock leak on partial failure | Single `atomic` block; test asserts balances and movement count after a failed transfer |
| Wrong receiver picked silently | Name/id match check in the form; toast names both customers; movement is deletable |

## File Structure

| File | Change |
|---|---|
| `inventory/models.py` | `MovementType.CUSTOMER_TRANSFER`, `SimStockMovement.to_customer` |
| `inventory/migrations/0006_customer_transfer.py` | create |
| `inventory/services.py` | `_record_movement(to_customer=)`, `_move_cards_between_customers`, `transfer_between_customers`, transfer branch in `delete_movement` |
| `inventory/forms.py` | `TransferToCustomerForm` |
| `inventory/views.py` | `action=transfer` branch + context in `inventory_customer_detail`; `to_customer` in movement queries/filter |
| `inventory/admin.py` | show `to_customer` |
| `templates/inventory/_transfer_to_customer.html` | create (panel) |
| `templates/inventory/customer_detail.html` | include panel + script |
| `templates/inventory/_balance_actions.html` | `data-inv-transfer-url` / label (customer scope) |
| `templates/inventory/movements.html`, `line_detail.html` | From / To for transfers |
| `templates/inventory/customer_list.html`, `_allocate_from_main.html` | use the shared autocomplete script |
| `static/js/inventory-customer-ac.js` | create (moved code) |
| `static/js/inventory-actions.js` | popover link item |
| `inventory/tests_transfer.py` | create |
| `locale/ar/LC_MESSAGES/django.po`, `django.mo`, `tools/fill_ar_translations.py` | new strings |

---

### Task 1: Model + migration

**Interfaces — produces:** `SimStockMovement.MovementType.CUSTOMER_TRANSFER`, `SimStockMovement.to_customer`.

- [ ] Write failing test `TransferModelTests.test_movement_type_and_receiver_field_exist`.
- [ ] Add the enum member (after `RETURN_FROM_CUSTOMER`) and the FK; `makemigrations inventory -n customer_transfer`.
- [ ] `manage.py makemigrations --check`, `manage.py test inventory` → PASS.
- [ ] Commit `feat(inventory): add customer transfer movement type`.

### Task 2: Service `transfer_between_customers`

**Interfaces — consumes:** Task 1. **Produces:** `transfer_between_customers(*, from_customer, to_customer, product_line, qty, notes, user, serials=None) -> SimStockMovement`.

- [ ] Failing tests (`TransferServiceTests`):
  - moves quantity, one movement with `from_balance`, `to_balance`, `customer`, `to_customer`, notes; main stock and line total unchanged
  - rejects `qty < 1`, same customer, more than available, source with no row (no empty row left, no movement, receiver untouched)
  - receiver row created on demand; adds to an existing receiver row
  - shared line pool: transfer on a same-name line of another company hits the canonical balance
  - serials: cards re-pointed to the receiver; unknown serial / wrong count rolls everything back
  - New SIM sale for the receiver after a transfer consumes the receiver's stock
- [ ] Implement next to `return_from_customer`; add `to_customer=None` to `_record_movement`.
- [ ] `manage.py test inventory` → PASS. Commit `feat(inventory): transfer SIM stock between customers`.

### Task 3: Undo (`delete_movement`)

- [ ] Failing tests (`TransferDeleteTests`): reverses both balances; card returns to the source; refused when the receiver holds less than the moved quantity; source row re-created when it was deleted; refused when the receiver row was deleted.
- [ ] Implement the transfer branch (balance resolution + card handling).
- [ ] `manage.py test inventory` → PASS. Commit `feat(inventory): undo customer transfers from the movement log`.

### Task 4: Form + view + panel

**Interfaces — produces:** `TransferToCustomerForm(data=None, *, source, initial=None)` with fields `to_customer` (hidden, id `id_transfer_to_customer`), `to_customer_name` (id `id_transfer_to_customer_search`), `product_line`, `quantity`, `notes`, `serials`, and property `has_stock`; context keys `transfer_form`, `transfer_panel_open`.

- [ ] Failing tests (`TransferViewTests`):
  - panel rendered for management when the customer has stock; absent for employees and for customers without stock
  - POST happy path → 302 to `…?transfer_line=<line>`, balances moved, toast text names both customers
  - POST without receiver / with mismatching name / same customer / quantity above available → 200, no movement, error shown, panel open
  - POST on the employee route does nothing
  - `?transfer_line=<id>` opens the panel with the line selected
  - "Return to main" POST still works on the same page
- [ ] Implement form, view branch, `_transfer_to_customer.html`, include in `customer_detail.html`.
- [ ] `manage.py test inventory core` → PASS. Commit `feat(inventory): transfer panel on the customer stock page`.

### Task 5: Shared autocomplete script + row action

- [ ] Failing tests: customer stock list and stock page load `inventory-customer-ac.js`; list keeps ids `rd-allocate-customer-ac-root`, `id_allocate_customer_search`, `rd-allocate-customer-ac-list`, `id_allocate_customer`; customer-scope action button carries `data-inv-transfer-url` (and not for a zero balance, not on main stock).
- [ ] Move `initCustomerAc` verbatim to `static/js/inventory-customer-ac.js` (roots marked `data-rd-customer-ac`), drop the inline copy, add the popover link item in `inventory-actions.js`.
- [ ] `manage.py test inventory core` → PASS. Commit `feat(inventory): start a transfer from the row actions menu`.

### Task 6: Movement history display + filter

- [ ] Failing tests: movements page shows both names with From / To for a transfer; customer filter finds a transfer by the receiver's name; line page lists the transfer with both names; existing main-stock labelling unchanged.
- [ ] Implement template branches, `select_related("to_customer")`, filter `Q`, admin column.
- [ ] `manage.py test inventory` → PASS. Commit `feat(inventory): show both customers on transfer movements`.

### Task 7: Arabic + full verification

- [ ] Add msgids/msgstrs, rebuild `django.mo`, test one Arabic response (`Accept-Language: ar`).
- [ ] `manage.py check`, `manage.py makemigrations --check`, `manage.py test` (full) → PASS.
- [ ] Browser check (Arabic RTL, desktop + 375px): allocate autocomplete, transfer happy path, validation, row action link, movements From / To, undo.
- [ ] Commit `i18n(inventory): Arabic for customer transfers`.

## Rollback

Revert the PR. Migration `0006` is reversible (`migrate inventory 0005` drops the nullable column); transfer movements created meanwhile should be deleted from the movements page first so balances return to their previous values.
