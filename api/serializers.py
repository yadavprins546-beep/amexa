from rest_framework import serializers

from customer.models import Brand, Category, Product, Shop, ShopProduct


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = [
            "id", "name", "slug", "image", "is_active", "created_at",
        ]


class BrandSerializer(serializers.ModelSerializer):
    class Meta:
        model = Brand
        fields = [
            "id", "name", "slug", "logo", "is_active", "created_at",
        ]


class ProductSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(
        source="category.name",
        read_only=True,
    )
    shop_name = serializers.CharField(
        source="shop.name",
        read_only=True,
    )
    brand_name = serializers.CharField(
        source="brand.name",
        read_only=True,
    )

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "slug",
            "description",
            "pack_size",
            "price",
            "mrp",
            "gst_rate",
            "stock_quantity",
            "image",
            "is_active",
            "shop",
            "shop_name",
            "category",
            "category_name",
            "brand",
            "brand_name",
        ]


class ShopSerializer(serializers.ModelSerializer):
    class Meta:
        model = Shop
        fields = [
            "id",
            "name",
            "shop_type",
            "slug",
            "address",
            "phone",
            "latitude",
            "longitude",
            "rating",
            "is_active",
            "is_online",
            "minimum_order_value",
            "opening_time",
            "closing_time",
            "created_at",
        ]


class ShopProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShopProduct
        fields = [
            "id",
            "product",
            "shop",
            "selling_price",
            "mrp",
            "stock_quantity",
            "is_active",
            "created_at",
            "updated_at",
        ]
