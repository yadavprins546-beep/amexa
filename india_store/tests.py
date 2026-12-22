
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from customer.models import Address, MasterOrder, Payment

from .models import (
    FinanceTransaction,
    IndiaCategory,
    IndiaProduct,
    IndiaCart,
    IndiaCartItem,
    IndiaOrder,
    IndiaOrderItem,
    IndiaProductReview,
    ResellingProduct,
)
from .finance_services import record_customer_payment
from .stock_services import release_order_stock, release_order_item_stock


class ShoppingIndiaPurchaseFlowTests(TestCase):
    """
    Isolated Shopping India purchase-flow tests.

    Django TestCase uses a separate test database.
    No existing customer, order or product is required.
    """

    @classmethod
    def setUpTestData(cls):
        cls.token = uuid4().hex[:12]

        User = get_user_model()

        cls.user = User.objects.create_user(
            email=f"byxom-test-{cls.token}@example.invalid",
            password="TestPassword123!",
            name="BYXOM Test Customer",
            phone="9000000000",
        )

        cls.address = Address.objects.create(
            user=cls.user,
            full_name="BYXOM Test Customer",
            mobile="9000000000",
            address_line="Test House, Test Road",
            city="Raebareli",
            state="Uttar Pradesh",
            pincode="229001",
            is_default=True,
        )

        cls.category = IndiaCategory.objects.create(
            name=f"Test Category {cls.token}",
            slug=f"test-category-{cls.token}",
            is_active=True,
        )

        cls.reseller_product = ResellingProduct.objects.create(
            category=cls.category,
            name="BYXOM Test Reselling Product",
            slug=f"test-reselling-{cls.token}",
            description="Automated test catalogue item.",
            source_name="Test Source",
            source_url="",
            sourcing_cost=Decimal("70.00"),
            mrp=Decimal("150.00"),
            selling_price=Decimal("125.00"),
            listing_status="active",
            source_status="available",
            fulfillment_method="byxom",
            inventory_quantity=5,
            source_quantity=5,
            stock_checked_at=timezone.now(),
        )

        cls.own_product = IndiaProduct.objects.create(
            category=cls.category,
            name="BYXOM Test Own Stock Product",
            slug=f"test-own-product-{cls.token}",
            description="Automated own-inventory test item.",
            mrp=Decimal("100.00"),
            selling_price=Decimal("80.00"),
            stock=5,
            is_active=True,
        )

    def setUp(self):
        self.client.force_login(self.user)

        self.cart = IndiaCart.objects.create(user=self.user)

    def add_reseller_item(self, quantity=1):
        return IndiaCartItem.objects.create(
            cart=self.cart,
            product=self.reseller_product,
            quantity=quantity,
            price=self.reseller_product.selling_price,
        )

    def add_own_item(self, quantity=1):
        return IndiaCartItem.objects.create(
            cart=self.cart,
            own_product=self.own_product,
            quantity=quantity,
            price=self.own_product.selling_price,
        )

    def checkout_cod(self):
        return self.client.post(
            reverse("india_store:checkout"),
            {
                "address_id": self.address.pk,
                "payment_method": "COD",
            },
        )

    def test_cod_checkout_deducts_byxom_inventory(self):
        self.add_reseller_item(quantity=2)

        response = self.checkout_cod()

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            "india_store/order_success.html",
        )

        order = IndiaOrder.objects.get(user=self.user)
        line = order.items.get()

        self.reseller_product.refresh_from_db()

        self.assertEqual(order.status, "Pending")
        self.assertEqual(order.payment_method, "COD")
        self.assertEqual(order.payment_status, "Pending")
        self.assertEqual(order.subtotal, Decimal("250.00"))

        self.assertEqual(line.stock_pool, "byxom")
        self.assertTrue(line.stock_deducted)
        self.assertFalse(line.stock_restored)

        self.assertEqual(
            self.reseller_product.inventory_quantity,
            3,
        )
        self.assertEqual(self.cart.items.count(), 0)

    def test_mixed_cart_deducts_both_inventory_types(self):
        self.add_reseller_item(quantity=1)
        self.add_own_item(quantity=1)

        response = self.checkout_cod()

        self.assertEqual(response.status_code, 200)

        order = IndiaOrder.objects.get(user=self.user)

        reseller_line = order.items.get(
            product=self.reseller_product,
        )
        own_line = order.items.get(
            own_product=self.own_product,
        )

        self.reseller_product.refresh_from_db()
        self.own_product.refresh_from_db()

        self.assertEqual(reseller_line.stock_pool, "byxom")
        self.assertEqual(own_line.stock_pool, "own")

        self.assertTrue(reseller_line.stock_deducted)
        self.assertTrue(own_line.stock_deducted)

        self.assertEqual(self.reseller_product.inventory_quantity, 4)
        self.assertEqual(self.own_product.stock, 4)

    def test_fresh_supplier_stock_is_reserved(self):
        self.reseller_product.fulfillment_method = "supplier"
        self.reseller_product.source_status = "available"
        self.reseller_product.source_quantity = 4
        self.reseller_product.stock_checked_at = (
            timezone.now() - timedelta(minutes=30)
        )
        self.reseller_product.save()

        self.add_reseller_item(quantity=2)

        response = self.checkout_cod()

        self.assertEqual(response.status_code, 200)

        line = IndiaOrder.objects.get(
            user=self.user,
        ).items.get()

        self.reseller_product.refresh_from_db()

        self.assertEqual(line.stock_pool, "supplier")
        self.assertTrue(line.stock_deducted)
        self.assertEqual(self.reseller_product.source_quantity, 2)

    def test_stale_supplier_stock_is_rejected(self):
        self.reseller_product.fulfillment_method = "supplier"
        self.reseller_product.source_status = "available"
        self.reseller_product.source_quantity = 4
        self.reseller_product.stock_checked_at = (
            timezone.now() - timedelta(hours=25)
        )
        self.reseller_product.save()

        self.add_reseller_item(quantity=1)

        response = self.checkout_cod()

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse("india_store:cart"),
            fetch_redirect_response=False,
        )

        self.reseller_product.refresh_from_db()

        self.assertEqual(self.reseller_product.source_quantity, 4)
        self.assertFalse(
            IndiaOrder.objects.filter(user=self.user).exists()
        )
        self.assertEqual(self.cart.items.count(), 1)

    def test_insufficient_mixed_stock_causes_no_partial_deduction(self):
        self.own_product.stock = 0
        self.own_product.save(update_fields=["stock", "updated_at"])

        self.add_reseller_item(quantity=2)
        self.add_own_item(quantity=1)

        response = self.checkout_cod()

        self.assertEqual(response.status_code, 302)

        self.reseller_product.refresh_from_db()
        self.own_product.refresh_from_db()

        self.assertEqual(self.reseller_product.inventory_quantity, 5)
        self.assertEqual(self.own_product.stock, 0)

        self.assertFalse(
            IndiaOrder.objects.filter(user=self.user).exists()
        )
        self.assertEqual(self.cart.items.count(), 2)

    def test_customer_cancellation_restores_stock_only_once(self):
        self.add_reseller_item(quantity=2)

        response = self.checkout_cod()
        self.assertEqual(response.status_code, 200)

        order = IndiaOrder.objects.get(user=self.user)
        line = order.items.get()

        self.reseller_product.refresh_from_db()
        self.assertEqual(self.reseller_product.inventory_quantity, 3)

        response = self.client.post(
            reverse(
                "india_store:order_cancel",
                kwargs={"order_number": order.order_number},
            )
        )

        self.assertEqual(response.status_code, 302)

        order.refresh_from_db()
        line.refresh_from_db()
        self.reseller_product.refresh_from_db()

        self.assertEqual(order.status, "Cancelled")
        self.assertTrue(line.stock_restored)
        self.assertIsNotNone(line.stock_restored_at)
        self.assertEqual(self.reseller_product.inventory_quantity, 5)

        with transaction.atomic():
            restored_again = release_order_stock(order)

        self.reseller_product.refresh_from_db()

        self.assertEqual(restored_again, 0)
        self.assertEqual(self.reseller_product.inventory_quantity, 5)

    @override_settings(INDIA_ONLINE_CHECKOUT_ENABLED=True)
    def test_online_checkout_remains_safely_paused(self):
        self.add_reseller_item(quantity=1)

        response = self.client.post(
            reverse("india_store:checkout"),
            {
                "address_id": self.address.pk,
                "payment_method": "ONLINE",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse("india_store:checkout"),
            fetch_redirect_response=False,
        )

        self.reseller_product.refresh_from_db()

        self.assertFalse(
            IndiaOrder.objects.filter(user=self.user).exists()
        )
        self.assertEqual(self.reseller_product.inventory_quantity, 5)
        self.assertEqual(self.cart.items.count(), 1)


    def test_checkout_captures_separate_policy_snapshots_for_mixed_products(self):
        self.reseller_product.customer_cancellation_enabled = False
        self.reseller_product.cancellation_window_hours = 12
        self.reseller_product.post_delivery_resolution = "replacement"
        self.reseller_product.damage_reporting_window_hours = 48
        self.reseller_product.save()

        self.own_product.customer_cancellation_enabled = True
        self.own_product.cancellation_window_hours = 24
        self.own_product.post_delivery_resolution = "both"
        self.own_product.damage_reporting_window_hours = 72
        self.own_product.save()

        self.add_reseller_item(quantity=1)
        self.add_own_item(quantity=1)

        response = self.checkout_cod()
        self.assertEqual(response.status_code, 200)

        order = IndiaOrder.objects.get(user=self.user)
        reseller_line = order.items.get(product=self.reseller_product)
        own_line = order.items.get(own_product=self.own_product)

        self.assertFalse(reseller_line.cancellation_enabled_snapshot)
        self.assertEqual(reseller_line.cancellation_window_hours_snapshot, 12)
        self.assertEqual(reseller_line.post_delivery_resolution_snapshot, "replacement")
        self.assertEqual(reseller_line.damage_reporting_window_hours_snapshot, 48)

        self.assertTrue(own_line.cancellation_enabled_snapshot)
        self.assertEqual(own_line.cancellation_window_hours_snapshot, 24)
        self.assertEqual(own_line.post_delivery_resolution_snapshot, "both")
        self.assertEqual(own_line.damage_reporting_window_hours_snapshot, 72)

        self.assertEqual(reseller_line.item_status, "ACTIVE")
        self.assertEqual(own_line.item_status, "ACTIVE")

    def test_product_policy_changes_do_not_change_existing_order_snapshot(self):
        self.reseller_product.customer_cancellation_enabled = False
        self.reseller_product.cancellation_window_hours = 12
        self.reseller_product.post_delivery_resolution = "replacement"
        self.reseller_product.damage_reporting_window_hours = 48
        self.reseller_product.save()

        self.add_reseller_item(quantity=1)

        response = self.checkout_cod()
        self.assertEqual(response.status_code, 200)

        order = IndiaOrder.objects.get(user=self.user)
        line = order.items.get(product=self.reseller_product)

        self.reseller_product.customer_cancellation_enabled = True
        self.reseller_product.cancellation_window_hours = 72
        self.reseller_product.post_delivery_resolution = "refund"
        self.reseller_product.damage_reporting_window_hours = 120
        self.reseller_product.save()

        line.refresh_from_db()

        self.assertFalse(line.cancellation_enabled_snapshot)
        self.assertEqual(line.cancellation_window_hours_snapshot, 12)
        self.assertEqual(line.post_delivery_resolution_snapshot, "replacement")
        self.assertEqual(line.damage_reporting_window_hours_snapshot, 48)


    def test_unified_search_includes_both_product_catalogs(self):
        response = self.client.get(reverse("india_store:search"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["result_count"], 2)

        results = response.context["products"]
        inventory_types = {
            item["is_own_inventory"] for item in results
        }

        self.assertEqual(inventory_types, {True, False})

        product_names = {
            item["product"].name for item in results
        }
        self.assertIn(self.own_product.name, product_names)
        self.assertIn(self.reseller_product.name, product_names)

    def test_unified_search_uses_correct_detail_and_cart_urls(self):
        response = self.client.get(reverse("india_store:search"))
        results = response.context["products"]

        own_item = next(
            item for item in results if item["is_own_inventory"]
        )
        reseller_item = next(
            item for item in results if not item["is_own_inventory"]
        )

        self.assertEqual(
            own_item["detail_url"],
            reverse(
                "india_store:stock_product_detail",
                kwargs={"product_id": self.own_product.pk},
            ),
        )
        self.assertEqual(
            own_item["cart_url"],
            reverse(
                "india_store:stock_cart_add",
                kwargs={"product_id": self.own_product.pk},
            ),
        )
        self.assertEqual(
            reseller_item["detail_url"],
            reverse(
                "india_store:product_detail",
                kwargs={"product_id": self.reseller_product.pk},
            ),
        )
        self.assertEqual(
            reseller_item["cart_url"],
            reverse(
                "india_store:cart_add",
                kwargs={"product_id": self.reseller_product.pk},
            ),
        )

    def test_unified_search_applies_query_category_and_price_filters(self):
        response = self.client.get(
            reverse("india_store:search"),
            {
                "q": "BYXOM Test",
                "category": self.category.slug,
                "min_price": "100",
                "max_price": "130",
                "sort": "price-low",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["result_count"], 1)

        result = response.context["products"][0]
        self.assertEqual(result["product"].pk, self.reseller_product.pk)
        self.assertFalse(result["is_own_inventory"])


from .models import IndiaReturnRequest, IndiaShoppingSettings





class ShoppingIndiaReturnRequestTests(TestCase):
    """
    Isolated tests for customer return requests in Shopping India.
    These tests do not require live customer or order records.
    """

    @classmethod
    def setUpTestData(cls):
        cls.token = uuid4().hex[:12]
        User = get_user_model()

        cls.user = User.objects.create_user(
            email=f"byxom-return-{cls.token}@example.invalid",
            password="TestPassword123!",
            name="BYXOM Return Customer",
            phone="9000000000",
        )

        cls.other_user = User.objects.create_user(
            email=f"byxom-other-{cls.token}@example.invalid",
            password="TestPassword123!",
            name="Other Test Customer",
            phone="9000000001",
        )

        cls.address = Address.objects.create(
            user=cls.user,
            full_name="BYXOM Return Customer",
            mobile="9000000000",
            address_line="Test House, Test Road",
            city="Raebareli",
            state="Uttar Pradesh",
            pincode="229001",
            is_default=True,
        )

        cls.category = IndiaCategory.objects.create(
            name=f"Return Test Category {cls.token}",
            slug=f"return-category-{cls.token}",
            is_active=True,
        )

        cls.product = ResellingProduct.objects.create(
            category=cls.category,
            name="BYXOM Return Test Product",
            slug=f"return-product-{cls.token}",
            description="Product for automated return tests.",
            sourcing_cost=Decimal("70.00"),
            mrp=Decimal("150.00"),
            selling_price=Decimal("125.00"),
            listing_status="active",
            source_status="available",
            fulfillment_method="byxom",
            inventory_quantity=10,
            source_quantity=10,
            stock_checked_at=timezone.now(),
        )

    def setUp(self):
        self.client.force_login(self.user)

        self.policy = IndiaShoppingSettings.get_settings()
        self.policy.return_window_days = 7
        self.policy.save()

        self.order = IndiaOrder.objects.create(
            user=self.user,
            address=self.address,
            order_number=f"BYXOM-RET-{uuid4().hex[:12]}",
            status="Delivered",
            payment_method="COD",
            payment_status="Paid",
            subtotal=Decimal("250.00"),
            delivery_fee=Decimal("0.00"),
            total_amount=Decimal("250.00"),
            delivered_at=timezone.now(),
        )

        self.item = IndiaOrderItem.objects.create(
            order=self.order,
            product=self.product,
            product_name=self.product.name,
            quantity=2,
            price=Decimal("125.00"),
            stock_pool="byxom",
            stock_deducted=True,
        )

    def test_active_delivered_item_can_submit_review(self):
        response = self.client.post(
            reverse(
                "india_store:review_add",
                kwargs={"product_id": self.product.pk},
            ),
            {
                "rating": "5",
                "title": "Excellent product",
                "body": "This product was delivered and works very well.",
            },
        )

        self.assertEqual(response.status_code, 302)
        review = IndiaProductReview.objects.get(
            user=self.user,
            product=self.product,
        )
        self.assertEqual(review.order_item, self.item)
        self.assertFalse(review.is_approved)

    def test_cancelled_delivered_item_cannot_submit_review(self):
        self.item.item_status = "CANCELLED"
        self.item.save(update_fields=["item_status"])

        response = self.client.post(
            reverse(
                "india_store:review_add",
                kwargs={"product_id": self.product.pk},
            ),
            {
                "rating": "5",
                "title": "Excellent product",
                "body": "This product was delivered and works very well.",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            IndiaProductReview.objects.filter(
                user=self.user,
                product=self.product,
            ).exists()
        )

    def test_review_model_rejects_cancelled_order_item(self):
        self.item.item_status = "CANCELLED"
        self.item.save(update_fields=["item_status"])

        review = IndiaProductReview(
            user=self.user,
            product=self.product,
            order_item=self.item,
            rating=5,
            title="Excellent product",
            body="This product was delivered and works very well.",
        )

        with self.assertRaises(ValidationError):
            review.full_clean()

    def submit_return(self, quantity="1", reason="Product quality issue"):
        return self.client.post(
            reverse(
                "india_store:return_request",
                kwargs={
                    "order_number": self.order.order_number,
                    "item_id": self.item.pk,
                },
            ),
            {
                "quantity": quantity,
                "reason": reason,
            },
        )

    def assert_return_redirect(self, response):
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(
            response,
            reverse(
                "india_store:order_detail",
                kwargs={"order_number": self.order.order_number},
            ),
            fetch_redirect_response=False,
        )

    def test_valid_delivered_order_return_is_created(self):
        response = self.submit_return(quantity="1")

        self.assert_return_redirect(response)

        return_request = IndiaReturnRequest.objects.get(
            order_item=self.item
        )

        self.assertEqual(return_request.user, self.user)
        self.assertEqual(return_request.order, self.order)
        self.assertEqual(return_request.quantity, 1)
        self.assertEqual(return_request.status, "REQUESTED")

    def test_return_is_rejected_before_delivery(self):
        self.order.status = "Shipped"
        self.order.save(update_fields=["status"])

        response = self.submit_return()

        self.assert_return_redirect(response)
        self.assertFalse(
            IndiaReturnRequest.objects.filter(order=self.order).exists()
        )

    def test_return_is_rejected_when_delivery_date_is_missing(self):
        self.order.delivered_at = None
        self.order.save(update_fields=["delivered_at"])

        response = self.submit_return()

        self.assert_return_redirect(response)
        self.assertFalse(
            IndiaReturnRequest.objects.filter(order=self.order).exists()
        )

    def test_return_is_rejected_after_return_window_expires(self):
        self.order.delivered_at = timezone.now() - timedelta(days=8)
        self.order.save(update_fields=["delivered_at"])

        response = self.submit_return()

        self.assert_return_redirect(response)
        self.assertFalse(
            IndiaReturnRequest.objects.filter(order=self.order).exists()
        )

    def test_duplicate_active_return_request_is_blocked(self):
        IndiaReturnRequest.objects.create(
            order=self.order,
            order_item=self.item,
            user=self.user,
            quantity=1,
            reason="First return request",
            status="REQUESTED",
        )

        response = self.submit_return(quantity="1")

        self.assert_return_redirect(response)
        self.assertEqual(
            IndiaReturnRequest.objects.filter(
                order_item=self.item,
                status="REQUESTED",
            ).count(),
            1,
        )

    def test_closed_return_quantity_is_not_available_again(self):
        IndiaReturnRequest.objects.create(
            order=self.order,
            order_item=self.item,
            user=self.user,
            quantity=1,
            reason="Previously completed return",
            status="CLOSED",
        )

        response = self.submit_return(quantity="2")

        self.assert_return_redirect(response)
        self.assertEqual(
            IndiaReturnRequest.objects.filter(order_item=self.item).count(),
            1,
        )

    def test_rejected_return_quantity_becomes_available_again(self):
        IndiaReturnRequest.objects.create(
            order=self.order,
            order_item=self.item,
            user=self.user,
            quantity=2,
            reason="Previously rejected request",
            status="REJECTED",
        )

        response = self.submit_return(quantity="2")

        self.assert_return_redirect(response)

        self.assertEqual(
            IndiaReturnRequest.objects.filter(
                order_item=self.item,
                status="REQUESTED",
            ).count(),
            1,
        )

    def test_another_customer_cannot_request_return(self):
        self.client.force_login(self.other_user)

        response = self.client.post(
            reverse(
                "india_store:return_request",
                kwargs={
                    "order_number": self.order.order_number,
                    "item_id": self.item.pk,
                },
            ),
            {
                "quantity": "1",
                "reason": "Product quality issue",
            },
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(
            IndiaReturnRequest.objects.filter(order=self.order).exists()
        )

    def test_invalid_quantity_and_reason_are_rejected(self):
        invalid_inputs = [
            ("abc", "Valid return reason"),
            ("0", "Valid return reason"),
            ("1", "No"),
        ]

        for quantity, reason in invalid_inputs:
            with self.subTest(quantity=quantity, reason=reason):
                response = self.submit_return(
                    quantity=quantity,
                    reason=reason,
                )

                self.assert_return_redirect(response)

        self.assertFalse(
            IndiaReturnRequest.objects.filter(order=self.order).exists()
        )

    def test_quantity_cannot_exceed_remaining_purchased_quantity(self):
        response = self.submit_return(quantity="3")

        self.assert_return_redirect(response)
        self.assertFalse(
            IndiaReturnRequest.objects.filter(order=self.order).exists()
        )

    def test_return_endpoint_rejects_get_requests(self):
        response = self.client.get(
            reverse(
                "india_store:return_request",
                kwargs={
                    "order_number": self.order.order_number,
                    "item_id": self.item.pk,
                },
            )
        )

        self.assertEqual(response.status_code, 405)


class ShoppingIndiaItemStockRestorationTests(TestCase):
    """Tests for restoring stock of one selected order item only."""

    @classmethod
    def setUpTestData(cls):
        cls.token = uuid4().hex[:12]
        User = get_user_model()

        cls.user = User.objects.create_user(
            email=f"byxom-item-stock-{cls.token}@example.invalid",
            password="TestPassword123!",
            name="BYXOM Item Cancellation Customer",
            phone="9000000000",
        )

        cls.address = Address.objects.create(
            user=cls.user,
            full_name="BYXOM Item Cancellation Customer",
            mobile="9000000000",
            address_line="Test House, Test Road",
            city="Raebareli",
            state="Uttar Pradesh",
            pincode="229001",
            is_default=True,
        )

        cls.category = IndiaCategory.objects.create(
            name=f"Item Stock Category {cls.token}",
            slug=f"item-stock-category-{cls.token}",
            is_active=True,
        )

        cls.reseller_product = ResellingProduct.objects.create(
            category=cls.category,
            name="BYXOM Item Stock Test Product",
            slug=f"item-stock-reseller-{cls.token}",
            description="Item-level stock restoration test.",
            sourcing_cost=Decimal("70.00"),
            mrp=Decimal("150.00"),
            selling_price=Decimal("125.00"),
            listing_status="active",
            source_status="available",
            fulfillment_method="byxom",
            inventory_quantity=3,
            source_quantity=5,
            stock_checked_at=timezone.now(),
        )

        cls.own_product = IndiaProduct.objects.create(
            category=cls.category,
            name="BYXOM Item Stock Own Product",
            slug=f"item-stock-own-{cls.token}",
            description="Own inventory restoration test.",
            mrp=Decimal("100.00"),
            selling_price=Decimal("80.00"),
            stock=4,
            is_active=True,
        )

    def setUp(self):
        self.order = self.create_order()

        # These quantities represent stock remaining after checkout reservation.
        self.reseller_item = IndiaOrderItem.objects.create(
            order=self.order,
            product=self.reseller_product,
            product_name=self.reseller_product.name,
            quantity=2,
            price=Decimal("125.00"),
            stock_pool="byxom",
            stock_deducted=True,
        )

        self.own_item = IndiaOrderItem.objects.create(
            order=self.order,
            own_product=self.own_product,
            product_name=self.own_product.name,
            quantity=1,
            price=Decimal("80.00"),
            stock_pool="own",
            stock_deducted=True,
        )

    def create_order(self):
        return IndiaOrder.objects.create(
            user=self.user,
            address=self.address,
            order_number=f"BYX-ITEM-{uuid4().hex[:12].upper()}",
            status="Pending",
            payment_method="COD",
            payment_status="Pending",
            subtotal=Decimal("330.00"),
            delivery_fee=Decimal("0.00"),
            total_amount=Decimal("330.00"),
        )

    def test_reseller_item_restoration_does_not_restore_other_item(self):
        with transaction.atomic():
            restored = release_order_item_stock(
                self.order,
                self.reseller_item,
            )

        self.assertTrue(restored)

        self.reseller_product.refresh_from_db()
        self.own_product.refresh_from_db()
        self.reseller_item.refresh_from_db()
        self.own_item.refresh_from_db()

        self.assertEqual(self.reseller_product.inventory_quantity, 5)
        self.assertEqual(self.own_product.stock, 4)

        self.assertTrue(self.reseller_item.stock_restored)
        self.assertFalse(self.own_item.stock_restored)

    def test_own_item_restoration_does_not_restore_reseller_item(self):
        with transaction.atomic():
            restored = release_order_item_stock(
                self.order,
                self.own_item,
            )

        self.assertTrue(restored)

        self.reseller_product.refresh_from_db()
        self.own_product.refresh_from_db()
        self.reseller_item.refresh_from_db()
        self.own_item.refresh_from_db()

        self.assertEqual(self.reseller_product.inventory_quantity, 3)
        self.assertEqual(self.own_product.stock, 5)

        self.assertFalse(self.reseller_item.stock_restored)
        self.assertTrue(self.own_item.stock_restored)

    def test_repeated_restoration_does_not_increase_stock_twice(self):
        with transaction.atomic():
            first_result = release_order_item_stock(
                self.order,
                self.reseller_item,
            )

        with transaction.atomic():
            second_result = release_order_item_stock(
                self.order,
                self.reseller_item,
            )

        self.reseller_product.refresh_from_db()

        self.assertTrue(first_result)
        self.assertFalse(second_result)
        self.assertEqual(self.reseller_product.inventory_quantity, 5)

    def test_supplier_stock_is_not_restored_when_supplier_order_exists(self):
        self.reseller_product.fulfillment_method = "supplier"
        self.reseller_product.save(update_fields=["fulfillment_method"])

        self.order.supplier_order_id = "SUPPLIER-RETURN-TEST-123"
        self.order.save(update_fields=["supplier_order_id"])

        self.reseller_item.stock_pool = "supplier"
        self.reseller_item.save(update_fields=["stock_pool"])

        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                release_order_item_stock(
                    self.order,
                    self.reseller_item,
                )

        self.reseller_product.refresh_from_db()
        self.reseller_item.refresh_from_db()

        self.assertEqual(self.reseller_product.source_quantity, 5)
        self.assertFalse(self.reseller_item.stock_restored)

    def test_item_from_another_order_is_rejected(self):
        another_order = self.create_order()

        with self.assertRaises(ValueError):
            with transaction.atomic():
                release_order_item_stock(
                    another_order,
                    self.reseller_item,
                )

        self.reseller_product.refresh_from_db()
        self.assertEqual(self.reseller_product.inventory_quantity, 3)

    def test_item_without_stock_deduction_is_ignored(self):
        self.reseller_item.stock_deducted = False
        self.reseller_item.save(update_fields=["stock_deducted"])

        with transaction.atomic():
            restored = release_order_item_stock(
                self.order,
                self.reseller_item,
            )

        self.reseller_product.refresh_from_db()

        self.assertFalse(restored)
        self.assertEqual(self.reseller_product.inventory_quantity, 3)

    def _enable_item_cancellation(self, item):
        item.cancellation_enabled_snapshot = True
        item.cancellation_window_hours_snapshot = 24
        item.post_delivery_resolution_snapshot = "replacement"
        item.save(update_fields=[
            "cancellation_enabled_snapshot",
            "cancellation_window_hours_snapshot",
            "post_delivery_resolution_snapshot",
        ])

    def _post_item_cancellation(self, item):
        self.client.force_login(self.user)
        return self.client.post(
            reverse(
                "india_store:item_cancel",
                kwargs={
                    "order_number": self.order.order_number,
                    "item_id": item.pk,
                },
            ),
            {"reason": "Test cancellation"},
        )

    def test_customer_can_cancel_one_item_in_a_mixed_order(self):
        self._enable_item_cancellation(self.reseller_item)

        response = self._post_item_cancellation(self.reseller_item)
        self.assertEqual(response.status_code, 302)

        self.order.refresh_from_db()
        self.reseller_item.refresh_from_db()
        self.own_item.refresh_from_db()
        self.reseller_product.refresh_from_db()
        self.own_product.refresh_from_db()

        self.assertEqual(self.order.status, "Pending")
        self.assertEqual(self.reseller_item.item_status, "CANCELLED")
        self.assertTrue(self.reseller_item.stock_restored)

        self.assertEqual(self.own_item.item_status, "ACTIVE")
        self.assertFalse(self.own_item.stock_restored)

        self.assertEqual(self.reseller_product.inventory_quantity, 5)
        self.assertEqual(self.own_product.stock, 4)

        self.assertEqual(self.order.subtotal, Decimal("80.00"))
        self.assertEqual(self.order.total_amount, Decimal("80.00"))

    def test_repeating_item_cancellation_does_not_restore_stock_twice(self):
        self._enable_item_cancellation(self.reseller_item)

        first_response = self._post_item_cancellation(self.reseller_item)
        self.assertEqual(first_response.status_code, 302)

        second_response = self._post_item_cancellation(self.reseller_item)
        self.assertEqual(second_response.status_code, 302)

        self.reseller_item.refresh_from_db()
        self.reseller_product.refresh_from_db()

        self.assertEqual(self.reseller_item.item_status, "CANCELLED")
        self.assertTrue(self.reseller_item.stock_restored)
        self.assertEqual(self.reseller_product.inventory_quantity, 5)

    def test_product_with_cancellation_disabled_cannot_be_cancelled(self):
        self.reseller_item.cancellation_enabled_snapshot = False
        self.reseller_item.cancellation_window_hours_snapshot = 24
        self.reseller_item.post_delivery_resolution_snapshot = "replacement"
        self.reseller_item.save(update_fields=[
            "cancellation_enabled_snapshot",
            "cancellation_window_hours_snapshot",
            "post_delivery_resolution_snapshot",
        ])

        response = self._post_item_cancellation(self.reseller_item)
        self.assertEqual(response.status_code, 302)

        self.reseller_item.refresh_from_db()
        self.reseller_product.refresh_from_db()

        self.assertEqual(self.reseller_item.item_status, "ACTIVE")
        self.assertFalse(self.reseller_item.stock_restored)
        self.assertEqual(self.reseller_product.inventory_quantity, 3)

    def test_paid_online_order_cannot_use_item_self_cancellation(self):
        self._enable_item_cancellation(self.reseller_item)
        self.order.payment_method = "ONLINE"
        self.order.payment_status = "Paid"
        self.order.save(update_fields=["payment_method", "payment_status"])

        response = self._post_item_cancellation(self.reseller_item)
        self.assertEqual(response.status_code, 302)

        self.reseller_item.refresh_from_db()
        self.reseller_product.refresh_from_db()

        self.assertEqual(self.reseller_item.item_status, "ACTIVE")
        self.assertFalse(self.reseller_item.stock_restored)
        self.assertEqual(self.reseller_product.inventory_quantity, 3)

    def test_supplier_item_is_blocked_after_supplier_order_is_placed(self):
        self._enable_item_cancellation(self.reseller_item)
        self.reseller_item.stock_pool = "supplier"
        self.reseller_item.save(update_fields=["stock_pool"])

        self.order.supplier_order_id = "SUPPLIER-TEST-ORDER-123"
        self.order.save(update_fields=["supplier_order_id"])

        response = self._post_item_cancellation(self.reseller_item)
        self.assertEqual(response.status_code, 302)

        self.reseller_item.refresh_from_db()
        self.reseller_product.refresh_from_db()

        self.assertEqual(self.reseller_item.item_status, "ACTIVE")
        self.assertFalse(self.reseller_item.stock_restored)
        self.assertEqual(self.reseller_product.source_quantity, 5)

    def test_cancelling_last_active_item_cancels_remaining_order(self):
        self._enable_item_cancellation(self.reseller_item)
        self._enable_item_cancellation(self.own_item)

        first_response = self._post_item_cancellation(self.reseller_item)
        self.assertEqual(first_response.status_code, 302)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "Pending")
        self.assertEqual(self.order.subtotal, Decimal("80.00"))

        second_response = self._post_item_cancellation(self.own_item)
        self.assertEqual(second_response.status_code, 302)

        self.order.refresh_from_db()
        self.reseller_item.refresh_from_db()
        self.own_item.refresh_from_db()
        self.reseller_product.refresh_from_db()
        self.own_product.refresh_from_db()

        self.assertEqual(self.order.status, "Cancelled")
        self.assertEqual(self.order.subtotal, Decimal("0.00"))
        self.assertEqual(self.order.delivery_fee, Decimal("0.00"))
        self.assertEqual(self.order.total_amount, Decimal("0.00"))

        self.assertEqual(self.reseller_item.item_status, "CANCELLED")
        self.assertEqual(self.own_item.item_status, "CANCELLED")
        self.assertEqual(self.reseller_product.inventory_quantity, 5)
        self.assertEqual(self.own_product.stock, 5)

    def test_cancelled_item_cannot_submit_return_request(self):
        self.order.status = "Delivered"
        self.order.delivered_at = timezone.now()
        self.order.save(update_fields=["status", "delivered_at"])

        self.reseller_item.item_status = "CANCELLED"
        self.reseller_item.save(update_fields=["item_status"])

        self.client.force_login(self.user)
        response = self.client.post(
            reverse(
                "india_store:return_request",
                kwargs={
                    "order_number": self.order.order_number,
                    "item_id": self.reseller_item.pk,
                },
            ),
            {"quantity": "1", "reason": "Testing cancelled item"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.reseller_item.return_requests.count(), 0)

    def test_admin_can_process_active_own_item_after_reseller_item_cancelled(self):
        from unittest.mock import patch
        from django.contrib import admin as django_admin
        from django.test import RequestFactory
        from india_store.admin import IndiaOrderAdmin

        self.order.status = "Confirmed"
        self.order.save(update_fields=["status", "updated_at"])

        self.reseller_item.item_status = "CANCELLED"
        self.reseller_item.stock_restored = True
        self.reseller_item.save(update_fields=["item_status", "stock_restored"])

        model_admin = IndiaOrderAdmin(IndiaOrder, django_admin.site)
        request = RequestFactory().post("/admin/")

        with patch.object(model_admin, "message_user"), \
             patch("india_store.admin.notify_order_status"):
            model_admin.start_processing_orders(
                request,
                IndiaOrder.objects.filter(pk=self.order.pk),
            )

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "Processing")

    def test_admin_does_not_process_order_with_no_active_items(self):
        from unittest.mock import patch
        from django.contrib import admin as django_admin
        from django.test import RequestFactory
        from india_store.admin import IndiaOrderAdmin

        self.order.status = "Confirmed"
        self.order.save(update_fields=["status", "updated_at"])

        for item in (self.reseller_item, self.own_item):
            item.item_status = "CANCELLED"
            item.stock_restored = True
            item.save(update_fields=["item_status", "stock_restored"])

        model_admin = IndiaOrderAdmin(IndiaOrder, django_admin.site)
        request = RequestFactory().post("/admin/")

        with patch.object(model_admin, "message_user"), \
             patch("india_store.admin.notify_order_status"):
            model_admin.start_processing_orders(
                request,
                IndiaOrder.objects.filter(pk=self.order.pk),
            )

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "Confirmed")

    def test_delivery_rewards_exclude_cancelled_items_and_remain_idempotent(self):
        from customer.models import Wallet
        from india_store.models import IndiaCoinTransaction, IndiaShoppingSettings
        from india_store.rewards import grant_delivery_rewards

        self.reseller_item.item_status = "CANCELLED"
        self.reseller_item.save(update_fields=["item_status"])

        active_reseller_item = IndiaOrderItem.objects.create(
            order=self.order,
            product=self.reseller_product,
            product_name=self.reseller_product.name,
            quantity=3,
            price=Decimal("125.00"),
            stock_pool="byxom",
            stock_deducted=True,
        )

        self.assertGreater(int(self.reseller_product.reward_coins or 0), 0)

        settings = IndiaShoppingSettings.get_settings()
        settings.coins_enabled = True
        settings.save()

        self.order.status = "Delivered"
        self.order.delivered_at = timezone.now()
        self.order.save(update_fields=["status", "delivered_at", "updated_at"])

        expected_coins = int(self.reseller_product.reward_coins) * 3

        reward = grant_delivery_rewards(self.order)

        wallet = Wallet.objects.get(user=self.user)
        ledger = IndiaCoinTransaction.objects.get(order=self.order)

        self.assertEqual(reward.coins_awarded, expected_coins)
        self.assertEqual(ledger.coins, expected_coins)
        self.assertEqual(wallet.coin_balance, expected_coins)
        self.assertEqual(wallet.lifetime_earned, expected_coins)

        # A repeat call must not credit the same order twice.
        grant_delivery_rewards(self.order)

        wallet.refresh_from_db()
        reward.refresh_from_db()

        self.assertEqual(reward.coins_awarded, expected_coins)
        self.assertEqual(wallet.coin_balance, expected_coins)
        self.assertEqual(
            IndiaCoinTransaction.objects.filter(order=self.order).count(),
            1,
        )

class FinancePaymentSyncTests(TestCase):
    def setUp(self):
        self.token = uuid4().hex[:12]
        User = get_user_model()

        self.user = User.objects.create_user(
            email=f"finance-test-{self.token}@example.invalid",
            password="TestPassword123!",
            name="BYXOM Finance Test",
            phone="9000000001",
        )

        self.address = Address.objects.create(
            user=self.user,
            full_name="BYXOM Finance Test",
            mobile="9000000001",
            address_line="Test Finance House",
            city="Raebareli",
            state="Uttar Pradesh",
            pincode="229001",
            is_default=True,
        )

        self.master_order = MasterOrder.objects.create(
            user=self.user,
            address=self.address,
            master_order_number=f"BYXOM-FIN-{self.token}",
            subtotal=Decimal("250.00"),
            total_amount=Decimal("250.00"),
        )

        self.payment = Payment.objects.create(
            master_order=self.master_order,
            user=self.user,
            payment_method="UPI",
            payment_status="Pending",
            amount=Decimal("250.00"),
            transaction_id=f"FIN-TXN-{self.token}",
            gateway_name="TestGateway",
        )

    def test_paid_payment_creates_unverified_finance_record(self):
        self.payment.payment_status = "Paid"
        self.payment.paid_at = timezone.now()
        self.payment.save(update_fields=["payment_status", "paid_at"])

        record, created = record_customer_payment(self.payment)

        self.assertTrue(created)
        self.assertIsNotNone(record)
        self.assertEqual(record.source_payment_id, self.payment.pk)
        self.assertEqual(record.direction, "incoming")
        self.assertEqual(record.transaction_type, "customer_payment")
        self.assertEqual(record.status, "successful")
        self.assertEqual(record.amount, Decimal("250.00"))
        self.assertFalse(record.is_verified)

    def test_repeated_sync_reuses_existing_finance_record(self):
        self.payment.payment_status = "Paid"
        self.payment.paid_at = timezone.now()
        self.payment.save(update_fields=["payment_status", "paid_at"])

        first_record, first_created = record_customer_payment(self.payment)
        second_record, second_created = record_customer_payment(self.payment)

        self.assertTrue(first_created)
        self.assertFalse(second_created)
        self.assertEqual(first_record.pk, second_record.pk)
        self.assertEqual(
            FinanceTransaction.objects.filter(
                source_payment=self.payment
            ).count(),
            1,
        )

    def test_unpaid_payment_does_not_create_finance_record(self):
        record, created = record_customer_payment(self.payment)

        self.assertIsNone(record)
        self.assertFalse(created)
        self.assertFalse(
            FinanceTransaction.objects.filter(
                source_payment=self.payment
            ).exists()
        )

