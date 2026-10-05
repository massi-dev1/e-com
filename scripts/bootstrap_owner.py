"""Interactive one-time owner bootstrap; secrets never appear in command arguments."""

import asyncio
import sys
from getpass import getpass

from app.database import SessionLocal, dispose_engine
from app.services.bootstrap import bootstrap_initial_owner


async def run() -> None:
    email = input("Owner email: ").strip()
    phone = input("Verified Algerian owner phone: ").strip()
    password = getpass("Owner password: ")
    confirmation = getpass("Confirm password: ")
    if password != confirmation:
        raise SystemExit("Passwords do not match")
    try:
        async with SessionLocal() as session:
            owner_id = await bootstrap_initial_owner(
                session,
                email=email,
                password=password,
                phone=phone,
            )
        print(f"Initial owner created: {owner_id}")
    finally:
        await dispose_engine()


if __name__ == "__main__":
    if sys.platform == "win32":
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(run())
    else:
        asyncio.run(run())
