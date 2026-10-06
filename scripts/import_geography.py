"""Import a reviewed, versioned geography JSON document."""

import argparse
import asyncio
from pathlib import Path

from app.database import SessionLocal, dispose_engine
from app.services.shipping import import_geography, read_geography_document


async def _run(path: Path) -> None:
    document = read_geography_document(path)
    async with SessionLocal() as db:
        version = await import_geography(db, document)
        await db.commit()
        print(f"Imported geography {version.source}/{version.version_code} ({version.id})")
    await dispose_engine()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    asyncio.run(_run(args.path))


if __name__ == "__main__":
    main()
