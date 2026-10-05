"""Generate a deterministic OpenAPI document from app.main:app."""

import argparse
import json
from pathlib import Path

from app.main import app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="openapi.json")
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.write_text(
        json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(output)


if __name__ == "__main__":
    main()
