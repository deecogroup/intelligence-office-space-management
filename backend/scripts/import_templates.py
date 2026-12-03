"""Write the data import templates (#79) to frontend/public/templates/.

Run from backend/ after changing an import sheet's columns or hints:

    uv run --locked python scripts/import_templates.py

The templates are built from the same sheet specs the import reads, so their headers always
match it; `tests/modules/imports/test_templates.py` fails while the files are out of date.
"""

from pathlib import Path

from deeco.modules.imports.templates import build_templates

TARGET = Path(__file__).resolve().parents[2] / "frontend" / "public" / "templates"


def main() -> None:
    TARGET.mkdir(parents=True, exist_ok=True)
    for name, content in build_templates().items():
        (TARGET / name).write_bytes(content)
        print(f"wrote {TARGET / name} ({len(content):,} bytes)")


if __name__ == "__main__":
    main()
