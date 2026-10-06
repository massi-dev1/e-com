"""The contract-required Day 3 API matrix remains present."""

from app.main import app


def test_required_day3_routes_are_in_openapi() -> None:
    paths = app.openapi()["paths"]
    required = {
        "/api/v1/guest-sessions": {"post"},
        "/api/v1/me/contact-changes": {"post"},
        "/api/v1/me/recovery-requests": {"post"},
        "/api/v1/me/deletion-requests": {"post"},
        "/api/v1/admin/roles": {"get", "post"},
        "/api/v1/admin/roles/{role_id}": {"get", "patch"},
        "/api/v1/admin/permissions": {"get"},
        "/api/v1/admin/staff-invitations": {"post"},
        "/api/v1/staff-invitations/{token}": {"get"},
        "/api/v1/staff-invitations/{token}/accept": {"post"},
        "/api/v1/admin/staff": {"get"},
        "/api/v1/admin/staff/{user_id}": {"patch"},
        "/api/v1/admin/ownership-transfers": {"post"},
        "/api/v1/carts": {"post"},
        "/api/v1/carts/{cart_id}": {"get"},
        "/api/v1/carts/{cart_id}/lines/{variant_id}": {"put", "delete"},
        "/api/v1/carts/{cart_id}/merge": {"post"},
        "/api/v1/carts/{cart_id}/quote": {"post"},
        "/api/v1/locations/wilayas": {"get"},
        "/api/v1/locations/communes": {"get"},
        "/api/v1/shipping/pickup-points": {"get"},
        "/api/v1/admin/courier-accounts": {"get", "post"},
        "/api/v1/admin/shipping-rates": {"get", "post"},
        "/api/v1/admin/serviceability": {"get", "post"},
        "/api/v1/admin/location-mappings": {"get", "post"},
    }
    for path, methods in required.items():
        assert path in paths
        assert methods <= set(paths[path])


def test_guest_and_authenticated_cookie_schemes_are_documented() -> None:
    security = app.openapi()["components"]["securitySchemes"]
    assert security["SessionCookie"]["name"] == "ecom_session"
