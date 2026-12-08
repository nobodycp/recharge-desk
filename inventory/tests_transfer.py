"""Customer-to-customer SIM stock transfers."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import UserProfile
from companies.models import Company, Product, ProductLine
from customers.models import Customer
from inventory.models import SimCard, SimStockBalance, SimStockMovement
from inventory.services import (
    allocate_to_customer,
    delete_balance_row,
    delete_movement,
    receive_main_stock,
    transfer_between_customers,
)
from sales.models import PaymentMethod, Sale
from sales.services import create_sale, mark_sale_paid

User = get_user_model()

TRANSFER = SimStockMovement.MovementType.CUSTOMER_TRANSFER


class TransferTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(
            name="Co",
            opening_balance=Decimal("1000"),
            current_balance=Decimal("1000"),
        )
        cls.line = ProductLine.objects.create(company=cls.company, name="Hot")
        cls.mgmt = User.objects.create_user("mgmt_transfer", password="x")
        UserProfile.objects.update_or_create(
            user=cls.mgmt,
            defaults={"role": UserProfile.Role.MANAGEMENT, "is_active_profile": True},
        )
        cls.emp = User.objects.create_user("emp_transfer", password="x")
        UserProfile.objects.update_or_create(
            user=cls.emp,
            defaults={"role": UserProfile.Role.EMPLOYEE, "is_active_profile": True},
        )
        cls.hub = Customer.objects.create(name="Hub Dealer", created_by=cls.mgmt)
        cls.shop = Customer.objects.create(name="Short Shop", created_by=cls.mgmt)

    def _stock_hub(self, qty=10, *, main=20, serials=None):
        receive_main_stock(
            product_line=self.line, qty=main, notes="", user=self.mgmt, serials=serials
        )
        allocate_to_customer(
            customer=self.hub,
            product_line=self.line,
            qty=qty,
            notes="",
            user=self.mgmt,
            serials=serials,
        )

    def _qty(self, customer, line=None):
        row = SimStockBalance.objects.filter(
            location=SimStockBalance.Location.CUSTOMER,
            product_line=line or self.line,
            customer=customer,
        ).first()
        return row.quantity if row else None

    def _main_qty(self, line=None):
        return SimStockBalance.objects.get(
            location=SimStockBalance.Location.MAIN, product_line=line or self.line
        ).quantity

    def _transfer(self, qty=4, **kwargs):
        params = {
            "from_customer": self.hub,
            "to_customer": self.shop,
            "product_line": self.line,
            "qty": qty,
            "notes": "",
            "user": self.mgmt,
        }
        params.update(kwargs)
        return transfer_between_customers(**params)


class TransferServiceTests(TransferTestBase):
    def test_moves_quantity_and_records_one_movement(self):
        self._stock_hub(qty=10, main=20)
        movement = self._transfer(qty=4, notes="Shortage cover")

        self.assertEqual(self._qty(self.hub), 6)
        self.assertEqual(self._qty(self.shop), 4)
        self.assertEqual(self._main_qty(), 10)

        self.assertEqual(SimStockMovement.objects.filter(movement_type=TRANSFER).count(), 1)
        self.assertEqual(movement.movement_type, TRANSFER)
        self.assertEqual(movement.quantity, 4)
        self.assertEqual(movement.product_line_id, self.line.pk)
        self.assertEqual(movement.customer_id, self.hub.pk)
        self.assertEqual(movement.to_customer_id, self.shop.pk)
        self.assertEqual(movement.from_balance.customer_id, self.hub.pk)
        self.assertEqual(movement.to_balance.customer_id, self.shop.pk)
        self.assertEqual(movement.notes, "Shortage cover")
        self.assertEqual(movement.created_by_id, self.mgmt.pk)

    def test_adds_to_existing_receiver_stock(self):
        self._stock_hub(qty=10, main=20)
        allocate_to_customer(
            customer=self.shop, product_line=self.line, qty=3, notes="", user=self.mgmt
        )
        self._transfer(qty=2)
        self.assertEqual(self._qty(self.hub), 8)
        self.assertEqual(self._qty(self.shop), 5)
        self.assertEqual(
            SimStockBalance.objects.filter(
                location=SimStockBalance.Location.CUSTOMER, customer=self.shop
            ).count(),
            1,
        )

    def test_works_in_both_directions(self):
        self._stock_hub(qty=10, main=20)
        self._transfer(qty=4)
        self._transfer(qty=1, from_customer=self.shop, to_customer=self.hub)
        self.assertEqual(self._qty(self.hub), 7)
        self.assertEqual(self._qty(self.shop), 3)

    def test_can_move_everything_the_source_holds(self):
        self._stock_hub(qty=10, main=20)
        self._transfer(qty=10)
        self.assertEqual(self._qty(self.hub), 0)
        self.assertEqual(self._qty(self.shop), 10)

    def test_rejects_quantity_below_one(self):
        self._stock_hub()
        with self.assertRaises(ValueError):
            self._transfer(qty=0)
        self.assertEqual(self._qty(self.hub), 10)

    def test_rejects_same_customer(self):
        self._stock_hub()
        with self.assertRaises(ValueError):
            self._transfer(qty=1, to_customer=self.hub)
        self.assertEqual(self._qty(self.hub), 10)
        self.assertFalse(SimStockMovement.objects.filter(movement_type=TRANSFER).exists())

    def test_rejects_more_than_available_and_changes_nothing(self):
        self._stock_hub(qty=3, main=20)
        with self.assertRaises(ValueError) as ctx:
            self._transfer(qty=4)
        self.assertIn("Hub Dealer", str(ctx.exception))
        self.assertEqual(self._qty(self.hub), 3)
        self.assertIsNone(self._qty(self.shop))
        self.assertFalse(SimStockMovement.objects.filter(movement_type=TRANSFER).exists())

    def test_rejects_source_without_stock_row_and_creates_none(self):
        receive_main_stock(product_line=self.line, qty=5, notes="", user=self.mgmt)
        with self.assertRaises(ValueError):
            self._transfer(qty=1)
        self.assertIsNone(self._qty(self.hub))
        self.assertIsNone(self._qty(self.shop))
        self.assertEqual(self._main_qty(), 5)

    def test_rejection_holds_whichever_customer_was_created_first(self):
        # Balances are locked in customer-pk order, so cover the case where the
        # receiver's row is touched before the source is found short.
        self._stock_hub(qty=2, main=20)
        allocate_to_customer(
            customer=self.shop, product_line=self.line, qty=1, notes="", user=self.mgmt
        )
        with self.assertRaises(ValueError):
            self._transfer(qty=5, from_customer=self.shop, to_customer=self.hub)
        self.assertEqual(self._qty(self.hub), 2)
        self.assertEqual(self._qty(self.shop), 1)

    def test_uses_the_shared_pool_for_same_name_lines(self):
        other_company = Company.objects.create(name="Other Co", current_balance=Decimal("0"))
        twin_line = ProductLine.objects.create(company=other_company, name="hot")
        self._stock_hub(qty=6, main=10)
        self._transfer(qty=2, product_line=twin_line)
        self.assertEqual(self._qty(self.hub), 4)
        self.assertEqual(self._qty(self.shop), 2)
        self.assertIsNone(self._qty(self.shop, line=twin_line))

    def test_serials_move_cards_to_the_receiver(self):
        self._stock_hub(qty=2, main=2, serials=["8900001", "8900002"])
        movement = self._transfer(qty=1, serials=["8900002"])

        moved = SimCard.objects.get(serial_or_iccid="8900002")
        self.assertEqual(moved.status, SimCard.Status.WITH_CUSTOMER)
        self.assertEqual(moved.customer_id, self.shop.pk)
        self.assertEqual(moved.movement_id, movement.pk)
        kept = SimCard.objects.get(serial_or_iccid="8900001")
        self.assertEqual(kept.customer_id, self.hub.pk)

    def test_unknown_serial_rolls_the_transfer_back(self):
        self._stock_hub(qty=2, main=2, serials=["8900001", "8900002"])
        with self.assertRaises(ValueError):
            self._transfer(qty=1, serials=["not-here"])
        self.assertEqual(self._qty(self.hub), 2)
        self.assertIsNone(self._qty(self.shop))
        self.assertFalse(SimStockMovement.objects.filter(movement_type=TRANSFER).exists())

    def test_serial_held_by_another_customer_is_rejected(self):
        self._stock_hub(qty=1, main=3, serials=None)
        other = Customer.objects.create(name="Third Dealer", created_by=self.mgmt)
        receive_main_stock(
            product_line=self.line, qty=1, notes="", user=self.mgmt, serials=["777"]
        )
        allocate_to_customer(
            customer=other,
            product_line=self.line,
            qty=1,
            notes="",
            user=self.mgmt,
            serials=["777"],
        )
        with self.assertRaises(ValueError):
            self._transfer(qty=1, serials=["777"])
        self.assertEqual(SimCard.objects.get(serial_or_iccid="777").customer_id, other.pk)
        self.assertEqual(self._qty(self.hub), 1)

    def test_serial_count_must_match_quantity(self):
        self._stock_hub(qty=2, main=2, serials=["8900001", "8900002"])
        with self.assertRaises(ValueError):
            self._transfer(qty=2, serials=["8900001"])
        self.assertEqual(self._qty(self.hub), 2)

    def test_new_sim_sale_consumes_the_receivers_transferred_stock(self):
        self._stock_hub(qty=5, main=10)
        self._transfer(qty=2)
        product = Product.objects.create(
            line=self.line,
            variant_label="P",
            cost_price=Decimal("5"),
            default_sell_price=Decimal("10"),
        )
        sale = create_sale(
            company=self.company,
            product=product,
            reference_number="0590000001",
            payer_name=self.shop.name,
            payment_method=PaymentMethod.objects.create(name="Cash"),
            sell_price_actual=Decimal("10"),
            notes="",
            user=self.emp,
            is_new_sim=True,
        )
        mark_sale_paid(sale=sale, user=self.mgmt)
        sale.refresh_from_db()
        self.assertEqual(sale.sim_deducted_from, Sale.SimDeductedFrom.CUSTOMER)
        self.assertEqual(self._qty(self.shop), 1)
        self.assertEqual(self._qty(self.hub), 3)
        self.assertEqual(self._main_qty(), 5)


class TransferDeleteTests(TransferTestBase):
    def test_delete_reverses_both_balances(self):
        self._stock_hub(qty=10, main=20)
        movement = self._transfer(qty=4)
        delete_movement(movement=movement, user=self.mgmt)
        self.assertEqual(self._qty(self.hub), 10)
        self.assertEqual(self._qty(self.shop), 0)
        self.assertEqual(self._main_qty(), 10)
        self.assertFalse(SimStockMovement.objects.filter(movement_type=TRANSFER).exists())

    def test_delete_returns_cards_to_the_source(self):
        self._stock_hub(qty=1, main=1, serials=["4242"])
        movement = self._transfer(qty=1, serials=["4242"])
        delete_movement(movement=movement, user=self.mgmt)
        card = SimCard.objects.get(serial_or_iccid="4242")
        self.assertEqual(card.status, SimCard.Status.WITH_CUSTOMER)
        self.assertEqual(card.customer_id, self.hub.pk)
        self.assertIsNone(card.movement_id)

    def test_delete_refused_when_receiver_no_longer_holds_the_quantity(self):
        self._stock_hub(qty=10, main=20)
        movement = self._transfer(qty=4)
        self._transfer(qty=3, from_customer=self.shop, to_customer=self.hub)
        with self.assertRaises(ValueError):
            delete_movement(movement=movement, user=self.mgmt)
        self.assertEqual(self._qty(self.hub), 9)
        self.assertEqual(self._qty(self.shop), 1)
        self.assertTrue(SimStockMovement.objects.filter(pk=movement.pk).exists())

    def test_delete_recreates_a_removed_source_row(self):
        self._stock_hub(qty=4, main=4)
        movement = self._transfer(qty=4)
        source_row = SimStockBalance.objects.get(
            location=SimStockBalance.Location.CUSTOMER, customer=self.hub
        )
        delete_balance_row(balance=source_row, user=self.mgmt)
        movement.refresh_from_db()
        self.assertIsNone(movement.from_balance_id)

        delete_movement(movement=movement, user=self.mgmt)
        self.assertEqual(self._qty(self.hub), 4)
        self.assertEqual(self._qty(self.shop), 0)

    def test_delete_refused_when_receiver_row_is_gone(self):
        self._stock_hub(qty=4, main=4)
        movement = self._transfer(qty=4)
        back = self._transfer(qty=4, from_customer=self.shop, to_customer=self.hub)
        receiver_row = SimStockBalance.objects.get(
            location=SimStockBalance.Location.CUSTOMER, customer=self.shop
        )
        delete_balance_row(balance=receiver_row, user=self.mgmt)
        movement.refresh_from_db()
        self.assertIsNone(movement.to_balance_id)

        with self.assertRaises(ValueError):
            delete_movement(movement=movement, user=self.mgmt)
        self.assertEqual(self._qty(self.hub), 4)
        self.assertTrue(SimStockMovement.objects.filter(pk=movement.pk).exists())
        self.assertTrue(SimStockMovement.objects.filter(pk=back.pk).exists())


class SharedCustomerAutocompleteTests(TransferTestBase):
    def test_allocate_picker_keeps_its_ids_and_loads_the_shared_script(self):
        self.client.force_login(self.mgmt)
        resp = self.client.get(reverse("inventory:customers"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "js/inventory-customer-ac.js")
        self.assertNotContains(resp, "function initCustomerAc")
        body = resp.content.decode()
        self.assertRegex(
            body,
            r'id="rd-allocate-customer-ac-root"[^>]*\bdata-rd-customer-ac\b',
        )
        for attr in (
            'data-ac-input="id_allocate_customer_search"',
            'data-ac-list="rd-allocate-customer-ac-list"',
            'data-ac-hidden="id_allocate_customer"',
            'id="id_allocate_customer_search"',
            'id="rd-allocate-customer-ac-list"',
            'id="id_allocate_customer"',
        ):
            self.assertIn(attr, body)
        self.assertContains(resp, reverse("customers:api_customer_lookup"))

    def test_employee_list_does_not_load_the_picker_script(self):
        self.client.force_login(self.emp)
        resp = self.client.get(reverse("inventory:employee_customers"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "js/inventory-customer-ac.js")


class TransferViewTests(TransferTestBase):
    def setUp(self):
        self._stock_hub(qty=10, main=20)
        self.client.force_login(self.mgmt)
        self.url = reverse("inventory:customer_detail", args=[self.hub.pk])

    def _post(self, **overrides):
        data = {
            "action": "transfer",
            "to_customer": self.shop.pk,
            "to_customer_name": self.shop.name,
            "product_line": self.line.pk,
            "quantity": 4,
            "notes": "",
            "serials": "",
        }
        data.update(overrides)
        return self.client.post(self.url, data)

    def _transfers(self):
        return SimStockMovement.objects.filter(movement_type=TRANSFER)

    def test_panel_is_rendered_closed_for_management(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="rd-transfer-panel"')
        self.assertContains(resp, 'name="action" value="transfer"')
        self.assertContains(resp, 'id="id_transfer_to_customer"')
        self.assertContains(resp, 'id="id_transfer_to_customer_search"')
        self.assertContains(resp, "js/inventory-customer-ac.js")
        self.assertContains(resp, f'data-ac-exclude="{self.hub.pk}"')
        self.assertFalse(resp.context["transfer_panel_open"])
        # The line picker lists only what this customer holds, with the quantity.
        self.assertContains(resp, "Hot (10)")
        # The existing return panel is still there.
        self.assertContains(resp, 'name="action" value="return"')

    def test_panel_is_absent_for_employees(self):
        self.client.force_login(self.emp)
        resp = self.client.get(reverse("inventory:employee_customer_detail", args=[self.hub.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'id="rd-transfer-panel"')
        self.assertNotContains(resp, "js/inventory-customer-ac.js")

    def test_panel_is_absent_when_the_customer_holds_nothing(self):
        resp = self.client.get(reverse("inventory:customer_detail", args=[self.shop.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'id="rd-transfer-panel"')

    def test_post_moves_stock_and_returns_to_the_open_panel(self):
        resp = self._post(notes="Shortage cover")
        self.assertRedirects(
            resp, f"{self.url}?transfer_line={self.line.pk}", fetch_redirect_response=False
        )
        self.assertEqual(self._qty(self.hub), 6)
        self.assertEqual(self._qty(self.shop), 4)
        movement = self._transfers().get()
        self.assertEqual(movement.notes, "Shortage cover")
        self.assertEqual(movement.created_by_id, self.mgmt.pk)

        page = self.client.get(resp["Location"])
        self.assertTrue(page.context["transfer_panel_open"])
        self.assertContains(page, "Moved 4 × Hot from “Hub Dealer” to “Short Shop”.")
        self.assertContains(page, "Hot (6)")

    def test_the_line_stays_selected_after_a_transfer(self):
        other_line = ProductLine.objects.create(company=self.company, name="Partner")
        receive_main_stock(product_line=other_line, qty=5, notes="", user=self.mgmt)
        allocate_to_customer(
            customer=self.hub, product_line=other_line, qty=3, notes="", user=self.mgmt
        )
        resp = self._post(product_line=other_line.pk, quantity=1)
        page = self.client.get(resp["Location"])
        self.assertContains(
            page, f'<option value="{other_line.pk}" selected>Partner (2)</option>', html=True
        )

    def test_moving_the_last_of_a_line_leaves_the_page_usable(self):
        other_line = ProductLine.objects.create(company=self.company, name="Partner")
        receive_main_stock(product_line=other_line, qty=5, notes="", user=self.mgmt)
        allocate_to_customer(
            customer=self.hub, product_line=other_line, qty=3, notes="", user=self.mgmt
        )
        resp = self._post(product_line=other_line.pk, quantity=3)
        page = self.client.get(resp["Location"])
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["transfer_panel_open"])
        self.assertNotContains(page, "Partner (")
        self.assertContains(
            page, f'<option value="{self.line.pk}" selected>Hot (10)</option>', html=True
        )

    def test_moving_everything_returns_to_a_page_without_the_panel(self):
        resp = self._post(quantity=10)
        page = self.client.get(resp["Location"])
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'id="rd-transfer-panel"')

    def test_post_with_serials_moves_the_cards(self):
        receive_main_stock(
            product_line=self.line, qty=1, notes="", user=self.mgmt, serials=["5551"]
        )
        allocate_to_customer(
            customer=self.hub,
            product_line=self.line,
            qty=1,
            notes="",
            user=self.mgmt,
            serials=["5551"],
        )
        resp = self._post(quantity=1, serials="5551\n")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(SimCard.objects.get(serial_or_iccid="5551").customer_id, self.shop.pk)

    def test_post_without_a_picked_customer_is_rejected(self):
        resp = self._post(to_customer="", to_customer_name="Short")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Choose the receiving customer from the suggestions.")
        self.assertTrue(resp.context["transfer_panel_open"])
        # What the user typed is kept so they can pick again.
        self.assertContains(resp, 'value="Short"')
        self.assertFalse(self._transfers().exists())
        self.assertEqual(self._qty(self.hub), 10)

    def test_post_with_a_name_that_no_longer_matches_the_pick_is_rejected(self):
        resp = self._post(to_customer_name="Somebody Else")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Choose the receiving customer from the suggestions.")
        self.assertFalse(self._transfers().exists())
        self.assertIsNone(self._qty(self.shop))

    def test_post_accepts_the_picked_name_in_any_case_or_spacing(self):
        resp = self._post(to_customer_name="  short shop ")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._qty(self.shop), 4)

    def test_post_to_the_same_customer_is_rejected(self):
        resp = self._post(to_customer=self.hub.pk, to_customer_name=self.hub.name)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Choose a different customer")
        self.assertFalse(self._transfers().exists())
        self.assertEqual(self._qty(self.hub), 10)

    def test_post_to_an_inactive_customer_is_rejected(self):
        self.shop.is_active = False
        self.shop.save(update_fields=["is_active"])
        resp = self._post()
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(self._transfers().exists())
        self.assertEqual(self._qty(self.hub), 10)

    def test_post_above_available_shows_the_limit_under_quantity(self):
        resp = self._post(quantity=11)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Only 10 available.")
        self.assertFalse(self._transfers().exists())
        self.assertEqual(self._qty(self.hub), 10)

    def test_post_for_a_line_the_customer_does_not_hold_is_rejected(self):
        other_line = ProductLine.objects.create(company=self.company, name="Partner")
        receive_main_stock(product_line=other_line, qty=5, notes="", user=self.mgmt)
        resp = self._post(product_line=other_line.pk)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(self._transfers().exists())
        self.assertEqual(self._main_qty(other_line), 5)

    def test_employee_post_changes_nothing(self):
        self.client.force_login(self.emp)
        url = reverse("inventory:employee_customer_detail", args=[self.hub.pk])
        resp = self.client.post(
            url,
            {
                "action": "transfer",
                "to_customer": self.shop.pk,
                "product_line": self.line.pk,
                "quantity": 4,
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(self._transfers().exists())
        self.assertEqual(self._qty(self.hub), 10)

        management_url_resp = self.client.post(
            self.url,
            {
                "action": "transfer",
                "to_customer": self.shop.pk,
                "product_line": self.line.pk,
                "quantity": 4,
            },
        )
        self.assertNotEqual(management_url_resp.status_code, 302)
        self.assertEqual(self._qty(self.hub), 10)

    def test_transfer_line_query_opens_the_panel_with_the_line_selected(self):
        other_line = ProductLine.objects.create(company=self.company, name="Partner")
        receive_main_stock(product_line=other_line, qty=5, notes="", user=self.mgmt)
        allocate_to_customer(
            customer=self.hub, product_line=other_line, qty=3, notes="", user=self.mgmt
        )
        resp = self.client.get(self.url, {"transfer_line": other_line.pk})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["transfer_panel_open"])
        self.assertContains(
            resp, f'<option value="{other_line.pk}" selected>Partner (3)</option>', html=True
        )

    def test_unknown_transfer_line_query_is_ignored(self):
        for value in ("abc", "999999"):
            with self.subTest(value=value):
                resp = self.client.get(self.url, {"transfer_line": value})
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.context["transfer_panel_open"])

    def test_single_line_is_preselected(self):
        resp = self.client.get(self.url)
        self.assertContains(
            resp, f'<option value="{self.line.pk}" selected>Hot (10)</option>', html=True
        )

    def test_return_to_main_still_works_on_the_same_page(self):
        resp = self.client.post(
            self.url,
            {"action": "return", "product_line": self.line.pk, "quantity": 2, "notes": ""},
        )
        self.assertRedirects(resp, self.url, fetch_redirect_response=False)
        self.assertEqual(self._qty(self.hub), 8)
        self.assertEqual(self._main_qty(), 12)
        self.assertFalse(self._transfers().exists())


class TransferRowActionTests(TransferTestBase):
    def setUp(self):
        self._stock_hub(qty=10, main=20)
        self.client.force_login(self.mgmt)
        self.transfer_url = (
            f"{reverse('inventory:customer_detail', args=[self.hub.pk])}"
            f"?transfer_line={self.line.pk}"
        )

    def test_customer_rows_offer_transfer_on_the_list_and_the_stock_page(self):
        for url in (
            reverse("inventory:customers"),
            reverse("inventory:customer_detail", args=[self.hub.pk]),
        ):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertContains(resp, f'data-inv-transfer-url="{self.transfer_url}"')
                self.assertContains(resp, 'data-inv-label-transfer="Transfer to customer"')

    def test_empty_customer_rows_do_not_offer_transfer(self):
        balance = SimStockBalance.objects.get(
            location=SimStockBalance.Location.CUSTOMER, customer=self.hub
        )
        balance.quantity = 0
        balance.save(update_fields=["quantity"])
        resp = self.client.get(reverse("inventory:customer_detail", args=[self.hub.pk]))
        self.assertContains(resp, "rd-inv-actions-toggle")
        self.assertNotContains(resp, "data-inv-transfer-url")

    def test_main_stock_rows_do_not_offer_transfer(self):
        resp = self.client.get(reverse("inventory:main"))
        self.assertContains(resp, "rd-inv-actions-toggle")
        self.assertNotContains(resp, "data-inv-transfer-url")

    def test_actions_script_renders_the_transfer_item_as_a_link(self):
        from django.contrib.staticfiles import finders

        source = open(finders.find("js/inventory-actions.js"), encoding="utf-8").read()
        self.assertIn("d.invTransferUrl", source)
        self.assertIn("d.invLabelTransfer", source)


class TransferHistoryTests(TransferTestBase):
    def setUp(self):
        self._stock_hub(qty=10, main=20)
        self.movement = self._transfer(qty=4, notes="Shortage cover")
        self.client.force_login(self.mgmt)

    def test_movements_page_names_both_customers(self):
        resp = self.client.get(
            reverse("inventory:movements"), {"movement_type": TRANSFER}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([m.pk for m in resp.context["page_obj"]], [self.movement.pk])
        self.assertContains(resp, "Transfer between customers")
        self.assertContains(resp, '<span class="rd-text-muted small">From</span>', html=True)
        self.assertContains(resp, '<span class="rd-text-muted small">To</span>', html=True)
        self.assertContains(resp, "Hub Dealer")
        self.assertContains(resp, "Short Shop")
        self.assertContains(resp, "Shortage cover")

    def test_movements_filter_finds_a_transfer_by_either_customer(self):
        url = reverse("inventory:movements")
        by_receiver = self.client.get(url, {"customer": "Short"})
        self.assertIn(self.movement.pk, [m.pk for m in by_receiver.context["page_obj"]])
        by_source = self.client.get(url, {"customer": "Hub", "movement_type": TRANSFER})
        self.assertEqual([m.pk for m in by_source.context["page_obj"]], [self.movement.pk])
        unrelated = self.client.get(url, {"customer": "zzz-no-match"})
        self.assertEqual(list(unrelated.context["page_obj"]), [])

    def test_movements_filter_does_not_duplicate_rows(self):
        resp = self.client.get(reverse("inventory:movements"), {"customer": "Dealer"})
        ids = [m.pk for m in resp.context["page_obj"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_employee_sees_the_transfer_read_only(self):
        self.client.force_login(self.emp)
        resp = self.client.get(reverse("inventory:employee_movements"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Short Shop")
        self.assertNotContains(resp, reverse("inventory:movement_delete", args=[self.movement.pk]))

    def test_line_page_names_both_customers(self):
        resp = self.client.get(reverse("inventory:line_detail", args=[self.line.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Transfer between customers")
        self.assertContains(resp, '<span class="rd-text-muted small">To</span>', html=True)
        self.assertContains(resp, "Short Shop")

    def test_deleting_from_the_movements_page_undoes_the_transfer(self):
        resp = self.client.post(
            reverse("inventory:movement_delete", args=[self.movement.pk]), follow=True
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Movement deleted.")
        self.assertEqual(self._qty(self.hub), 10)
        self.assertEqual(self._qty(self.shop), 0)

    def test_movements_page_query_count_does_not_grow_per_transfer(self):
        url = reverse("inventory:movements")
        self._count_queries(url)  # warm caches (session, content types)
        baseline = self._count_queries(url)
        self._transfer(qty=1)
        self._transfer(qty=1)
        self.assertEqual(self._count_queries(url), baseline)

    def _count_queries(self, url):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            self.client.get(url)
        return len(ctx)


class TransferArabicTests(TransferTestBase):
    def test_transfer_flow_reads_in_arabic(self):
        from django.conf import settings
        from django.utils import translation

        self._stock_hub(qty=10, main=20)
        self.client.force_login(self.mgmt)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
        with translation.override("ar"):
            url = reverse("inventory:customer_detail", args=[self.hub.pk])
            page = self.client.get(url)
            self.assertContains(page, "نقل لزبون آخر")
            self.assertContains(page, "الزبون المستلم")
            self.assertContains(page, 'data-inv-label-transfer="نقل لزبون"')

            rejected = self.client.post(
                url,
                {
                    "action": "transfer",
                    "to_customer": "",
                    "product_line": self.line.pk,
                    "quantity": 2,
                },
            )
            self.assertContains(rejected, "اختر الزبون المستلم من قائمة الاقتراحات.")

            done = self.client.post(
                url,
                {
                    "action": "transfer",
                    "to_customer": self.shop.pk,
                    "to_customer_name": self.shop.name,
                    "product_line": self.line.pk,
                    "quantity": 2,
                },
                follow=True,
            )
            self.assertContains(done, "تم نقل 2 × Hot من «Hub Dealer» إلى «Short Shop».")

            movements = self.client.get(reverse("inventory:movements"))
            self.assertContains(movements, "نقل بين الزبائن")
            self.assertContains(
                movements, '<span class="rd-text-muted small">إلى</span>', html=True
            )
