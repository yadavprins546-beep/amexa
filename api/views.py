from rest_framework import permissions, viewsets

from customer.models import Brand, Category, Product, Shop, ShopProduct

from .serializers import (
    BrandSerializer,
    CategorySerializer,
    ProductSerializer,
    ShopProductSerializer,
    ShopSerializer,
)


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Category.objects.filter(is_active=True)
    serializer_class = CategorySerializer
    permission_classes = [permissions.AllowAny]


class BrandViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Brand.objects.filter(is_active=True)
    serializer_class = BrandSerializer
    permission_classes = [permissions.AllowAny]


class ProductViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = (
        Product.objects
        .filter(
            is_active=True,
            stock_quantity__gt=0,
            shop__is_active=True,
            category__is_active=True,
        )
        .select_related("shop", "category", "brand")
    )
    serializer_class = ProductSerializer
    permission_classes = [permissions.AllowAny]


class ShopViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Shop.objects.filter(is_active=True)
    serializer_class = ShopSerializer
    permission_classes = [permissions.AllowAny]


class ShopProductViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = (
        ShopProduct.objects
        .filter(
            is_active=True,
            stock_quantity__gt=0,
            shop__is_active=True,
            product__is_active=True,
            product__stock_quantity__gt=0,
            product__shop__is_active=True,
            product__category__is_active=True,
        )
        .select_related(
            "shop",
            "product",
            "product__shop",
            "product__category",
            "product__brand",
        )
    )
    serializer_class = ShopProductSerializer
    permission_classes = [permissions.AllowAny]
