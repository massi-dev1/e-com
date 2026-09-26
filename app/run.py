"""Local API launcher with the event loop required by async psycopg on Windows."""

import asyncio
import sys

import uvicorn

from .config import settings


def main() -> None:
    if sys.platform == "win32":
        config = uvicorn.Config("app.main:app", host="127.0.0.1", port=8000)
        server = uvicorn.Server(config)
        try:
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(server.serve())
        except KeyboardInterrupt:
            pass
        return
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=settings.debug)


if __name__ == "__main__":
    main()
