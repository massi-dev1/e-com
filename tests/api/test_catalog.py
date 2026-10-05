from uuid import uuid4

from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.routes import catalog
from app.schemas.catalog import PublicProduct


def test_products_route_maps_cursor_and_returns_page(monkeypatch) -> None:
    product_id = uuid4()
    received: dict[str, object] = {}

    async def fake_get_db():
        yield None

    async def fake_list_public_products(
        db,
        *,
        locale: str,
        limit: int,
        after_id,
    ):
        received.update(
            {
                "db": db,
                "locale": locale,
                "limit": limit,
                "after_id": after_id,
            }
        )
        return [
            PublicProduct(
                id=product_id,
                category_id=uuid4(),
                title="Test product",
                description="Description",
                variants=[],
            )
        ]

    app.dependency_overrides[get_db] = fake_get_db
    monkeypatch.setattr(catalog, "list_public_products", fake_list_public_products)

    try:
        response = TestClient(app).get(
            "/api/v1/catalog/products",
            params={"cursor": str(uuid4()), "limit": 1},
        )
    finally:
        app.dependency_overrides.pop(get_db)

    assert response.status_code == 200
    assert received["locale"] == "ar"
    assert received["limit"] == 1
    assert received["after_id"] is not None
    assert response.json()["items"][0]["id"] == str(product_id)
    assert response.json()["next_cursor"] == str(product_id)
