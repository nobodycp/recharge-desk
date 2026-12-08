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
