from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from api.msg91_sms import MSG91SendError
from customer.models import OTPVerification


class VerifyOTPAPIViewTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.phone = "9876543210"
        self.user = User.objects.create_user(
            email=f"otp-test-{uuid4().hex}@example.invalid",
            password="TestPassword123!",
            name="OTP Test Customer",
            phone=self.phone,
        )
        self.url = reverse("api-verify-otp")
        self.otp = OTPVerification.objects.create(
            user=self.user,
            phone=self.phone,
            code="123456",
            expires_at=timezone.now() + timedelta(minutes=5),
        )

    def test_active_user_can_verify_valid_otp(self):
        response = self.client.post(
            self.url,
            {"phone": self.phone, "otp": "123456"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("token", response.data)
        self.otp.refresh_from_db()
        self.assertTrue(self.otp.is_used)

    def test_inactive_user_cannot_verify_otp(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        response = self.client.post(
            self.url,
            {"phone": self.phone, "otp": "123456"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Token.objects.filter(user=self.user).exists())

    def test_third_incorrect_attempt_closes_otp(self):
        for _ in range(3):
            response = self.client.post(
                self.url,
                {"phone": self.phone, "otp": "654321"},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.otp.refresh_from_db()
        self.assertEqual(self.otp.attempts, 3)
        self.assertTrue(self.otp.is_used)

        response = self.client.post(
            self.url,
            {"phone": self.phone, "otp": "123456"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Token.objects.filter(user=self.user).exists())


from decimal import Decimal

from rest_framework.test import APITestCase

from customer.models import Brand, Category, Product, Shop, ShopProduct


class PublicCatalogAPISecurityTests(APITestCase):
    def setUp(self):
        token = uuid4().hex[:10]

        self.category = Category.objects.create(
            name=f"API Category {token}",
            slug=f"api-category-{token}",
            is_active=True,
        )

        self.brand = Brand.objects.create(
            name=f"API Brand {token}",
            slug=f"api-brand-{token}",
            is_active=True,
        )

        self.shop = Shop.objects.create(
            name=f"API Shop {token}",
            legal_name="Private Legal Name",
            shop_type="GENERAL",
            slug=f"api-shop-{token}",
            address="Test Market, Raebareli",
            phone="9000000000",
            gstin="PRIVATEGST12345",
            fssai_number="PRIVATE12345678",
            auto_accept_orders=True,
            is_active=True,
        )

        self.product = Product.objects.create(
            shop=self.shop,
            category=self.category,
            brand=self.brand,
            name=f"API Product {token}",
            slug=f"api-product-{token}",
            description="Public catalogue test product",
            price=Decimal("80.00"),
            mrp=Decimal("100.00"),
            stock_quantity=10,
            is_active=True,
        )

        self.listing = ShopProduct.objects.create(
            product=self.product,
            shop=self.shop,
            selling_price=Decimal("75.00"),
            mrp=Decimal("100.00"),
            stock_quantity=5,
            is_active=True,
        )

    def make_product(self, suffix, shop=None, category=None,
                     active=True, stock=5):
        return Product.objects.create(
            shop=shop or self.shop,
            category=category or self.category,
            name=f"Hidden API Product {suffix}",
            slug=f"hidden-api-product-{suffix}",
            price=Decimal("50.00"),
            mrp=Decimal("60.00"),
            stock_quantity=stock,
            is_active=active,
        )

    def test_shop_api_hides_internal_business_fields(self):
        response = self.client.get(
            reverse("shop-detail", kwargs={"pk": self.shop.pk})
        )

        self.assertEqual(response.status_code, 200)

        for private_field in (
            "owner",
            "legal_name",
            "gstin",
            "fssai_number",
            "auto_accept_orders",
        ):
            self.assertNotIn(private_field, response.data)

        self.assertIn("name", response.data)
        self.assertIn("address", response.data)
        self.assertIn("phone", response.data)

    def test_product_api_does_not_expose_cost_price(self):
        response = self.client.get(
            reverse("product-detail", kwargs={"pk": self.product.pk})
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("price", response.data)
        self.assertNotIn("cost_price", response.data)

    def test_public_catalog_hides_inactive_records(self):
        token = uuid4().hex[:10]

        inactive_category = Category.objects.create(
            name=f"Inactive Category {token}",
            slug=f"inactive-category-{token}",
            is_active=False,
        )
        inactive_brand = Brand.objects.create(
            name=f"Inactive Brand {token}",
            slug=f"inactive-brand-{token}",
            is_active=False,
        )
        inactive_shop = Shop.objects.create(
            name=f"Inactive Shop {token}",
            address="Hidden Address",
            phone="9000000001",
            is_active=False,
        )

        hidden_products = [
            self.make_product(
                f"category-{token}",
                category=inactive_category,
            ),
            self.make_product(
                f"shop-{token}",
                shop=inactive_shop,
            ),
            self.make_product(
                f"inactive-{token}",
                active=False,
            ),
            self.make_product(
                f"stock-{token}",
                stock=0,
            ),
        ]

        for index, product in enumerate(hidden_products):
            ShopProduct.objects.create(
                product=product,
                shop=product.shop,
                selling_price=Decimal("45.00"),
                mrp=Decimal("60.00"),
                stock_quantity=5,
                is_active=True,
            )

        hidden_listing_product = self.make_product(f"listing-{token}")
        ShopProduct.objects.create(
            product=hidden_listing_product,
            shop=self.shop,
            selling_price=Decimal("45.00"),
            mrp=Decimal("60.00"),
            stock_quantity=5,
            is_active=False,
        )

        category_response = self.client.get(reverse("category-list"))
        brand_response = self.client.get(reverse("brand-list"))
        shop_response = self.client.get(reverse("shop-list"))
        product_response = self.client.get(reverse("product-list"))
        listing_response = self.client.get(reverse("shop-product-list"))

        self.assertEqual(category_response.status_code, 200)
        self.assertEqual(brand_response.status_code, 200)
        self.assertEqual(shop_response.status_code, 200)
        self.assertEqual(product_response.status_code, 200)
        self.assertEqual(listing_response.status_code, 200)

        self.assertEqual(
            [item["id"] for item in category_response.data],
            [self.category.pk],
        )
        self.assertEqual(
            [item["id"] for item in brand_response.data],
            [self.brand.pk],
        )
        self.assertEqual(
            [item["id"] for item in shop_response.data],
            [self.shop.pk],
        )
        self.assertCountEqual(
            [item["id"] for item in product_response.data],
            [self.product.pk, hidden_listing_product.pk],
        )
        self.assertNotIn(
            hidden_listing_product.pk,
            [item["product"] for item in listing_response.data],
        )
        self.assertEqual(
            [item["id"] for item in listing_response.data],
            [self.listing.pk],
        )


class RequestOTPDatabaseRateLimitTests(APITestCase):
    def setUp(self):
        self.phone = "9812345678"
        self.url = reverse("api-request-otp")

    @override_settings(DEBUG=True)
    def test_three_requests_allowed_and_fourth_blocked(self):
        for _ in range(3):
            response = self.client.post(
                self.url,
                {"phone": self.phone},
                format="json",
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)

        response = self.client.post(
            self.url,
            {"phone": self.phone},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(
            OTPVerification.objects.filter(phone=self.phone).count(),
            3,
        )

    @override_settings(DEBUG=True)
    def test_daily_limit_blocks_eleventh_request(self):
        User = get_user_model()
        user = User.objects.create_user(
            email=f"otp-daily-{uuid4().hex}@example.invalid",
            password="TestPassword123!",
            name="OTP Daily Limit Customer",
            phone=self.phone,
        )

        now = timezone.now()
        OTPVerification.objects.bulk_create([
            OTPVerification(
                user=user,
                phone=self.phone,
                code="123456",
                expires_at=now + timedelta(minutes=5),
                is_used=True,
            )
            for _ in range(10)
        ])

        OTPVerification.objects.filter(user=user).update(
            created_at=now - timedelta(minutes=20)
        )

        response = self.client.post(
            self.url,
            {"phone": self.phone},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(
            OTPVerification.objects.filter(phone=self.phone).count(),
            10,
        )

class RequestOTPMSG91DeliveryTests(APITestCase):
    def setUp(self):
        self.phone = "9898765432"
        self.url = reverse("api-request-otp")

    @override_settings(
        DEBUG=False,
        SECURE_SSL_REDIRECT=False,
        MSG91_AUTHKEY="test-auth-key",
        MSG91_FLOW_ID="test-flow-id",
    )
    def test_successful_msg91_send_does_not_expose_demo_otp(self):
        with patch("api.auth_views.send_login_otp") as send_mock:
            response = self.client.post(
                self.url,
                {"phone": self.phone},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertNotIn("demo_otp", response.data)

        otp = OTPVerification.objects.get(phone=self.phone)
        self.assertFalse(otp.is_used)
        send_mock.assert_called_once_with(self.phone, otp.code)

    @override_settings(
        DEBUG=False,
        SECURE_SSL_REDIRECT=False,
        MSG91_AUTHKEY="test-auth-key",
        MSG91_FLOW_ID="test-flow-id",
    )
    def test_msg91_failure_invalidates_otp(self):
        with patch(
            "api.auth_views.send_login_otp",
            side_effect=MSG91SendError("Simulated SMS failure"),
        ) as send_mock:
            response = self.client.post(
                self.url,
                {"phone": self.phone},
                format="json",
            )

        self.assertEqual(
            response.status_code,
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )

        otp = OTPVerification.objects.get(phone=self.phone)
        self.assertTrue(otp.is_used)
        self.assertNotIn("demo_otp", response.data)
        send_mock.assert_called_once_with(self.phone, otp.code)

    @override_settings(
        DEBUG=False,
        SECURE_SSL_REDIRECT=False,
        MSG91_AUTHKEY="",
        MSG91_FLOW_ID="",
    )
    def test_missing_msg91_configuration_invalidates_otp(self):
        with patch("api.auth_views.send_login_otp") as send_mock:
            response = self.client.post(
                self.url,
                {"phone": self.phone},
                format="json",
            )

        self.assertEqual(
            response.status_code,
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )

        otp = OTPVerification.objects.get(phone=self.phone)
        self.assertTrue(otp.is_used)
        send_mock.assert_not_called()

