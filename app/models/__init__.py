"""Import all model modules so SQLAlchemy and Alembic can discover them."""

from .base import Base
from . import (
    catalog_inventory,
    configuration,
    engagement,
    finance,
    governance,
    identity,
    orders_shipping,
    returns,
)

__all__ = ["Base"]
