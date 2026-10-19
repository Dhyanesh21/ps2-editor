"""Write openapi.yaml from the running app's own description. `make openapi` runs this."""

import argparse
from pathlib import Path

from app.api.main import app
from app.api.openapi import render_openapi

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "openapi.yaml")
    args = parser.parse_args()
    args.out.write_text(render_openapi(app))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
