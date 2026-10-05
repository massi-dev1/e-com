"""The required Day 2 endpoint matrix stays present in generated OpenAPI."""

from app.main import app


def test_required_day2_gap_routes_are_in_openapi() -> None:
    paths = app.openapi()["paths"]
    required = {
        "/api/v1/store": {"get"},
        "/api/v1/catalog/categories": {"get"},
        "/api/v1/me": {"get", "patch"},
        "/api/v1/admin/policies": {"get", "post"},
        "/api/v1/admin/policies/{policy_id}": {"get", "patch"},
        "/api/v1/admin/catalog/categories": {"get", "post"},
        "/api/v1/admin/catalog/categories/{category_id}": {"get", "patch"},
        "/api/v1/admin/catalog/products": {"get", "post"},
        "/api/v1/admin/catalog/products/{product_id}": {"get", "patch"},
        "/api/v1/admin/catalog/variants": {"get", "post"},
        "/api/v1/admin/catalog/variants/{variant_id}": {"get", "patch"},
        "/api/v1/admin/catalog/media/{media_id}/scan-result": {"post"},
        "/api/v1/admin/catalog/media/{media_id}/archive": {"post"},
        "/api/v1/admin/inventory/locations": {"get", "post"},
        "/api/v1/admin/inventory/locations/{location_id}": {"get"},
        "/api/v1/admin/inventory": {"get"},
        "/api/v1/admin/inventory/movements": {"get"},
        "/api/v1/admin/inventory/adjustments": {"post"},
        "/api/v1/admin/inventory/transfers": {"post"},
        "/api/v1/admin/reservations": {"get"},
        "/api/v1/admin/expenses": {"get", "post"},
    }
    for path, methods in required.items():
        assert path in paths
        assert methods <= set(paths[path])
