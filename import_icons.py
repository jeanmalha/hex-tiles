"""Import AWS Architecture service icons for the web app.

Download the "Icon package" zip from https://aws.amazon.com/architecture/icons/
then run:

    uv run import_icons.py path/to/Icon-package_XXXX.zip

Copies every 64 px service SVG to icons/aws/<category>/ and writes
icons/aws/index.json. Each icon is test-built as a skeleton tile so the UI can
flag the ones that don't convert cleanly (pass --no-check to skip, ~1 min).
"""
from __future__ import annotations

import argparse
import json
import re
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

OUT = Path(__file__).parent / "icons" / "aws"
SERVICE_SVG = re.compile(r"^Architecture-Service-Icons_[^/]+/Arch_([^/]+)/64/(Arch_[^/]+_64)\.svg$")

# Nicer display names for category folders.
CATEGORY_NAMES = {
    "Networking-Content-Delivery": "Networking & Content Delivery",
    "Security-Identity": "Security, Identity & Compliance",
    "Front-End-Web-Mobile": "Front-End Web & Mobile",
    "Migration-Modernization": "Migration & Modernization",
    "Internet-of-Things": "Internet of Things",
}


def pretty(slug: str) -> str:
    return CATEGORY_NAMES.get(slug, slug.replace("-", " "))


def check(path: str) -> dict:
    from hex_tiles import build_tile  # imported in the worker

    try:
        t = build_tile(Path(path))
        return {"ok": t.pieces == 1, "pieces": t.pieces}
    except Exception as e:  # noqa: BLE001 - report any failure to the UI
        return {"ok": False, "error": str(e)[:200]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zip", type=Path)
    ap.add_argument("--no-check", action="store_true")
    a = ap.parse_args()

    entries = []
    with zipfile.ZipFile(a.zip) as z:
        for name in sorted(z.namelist()):
            m = SERVICE_SVG.match(name)
            if not m or "__MACOSX" in name:
                continue
            cat, stem = m.groups()
            sid = stem.removeprefix("Arch_").removesuffix("_64")
            if any(e["id"] == sid for e in entries):
                continue  # a few services are filed under two categories
            data = z.read(name)
            dest = OUT / cat / f"{stem}.svg"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            colors = [c for c in re.findall(rb"#[0-9A-Fa-f]{6}", data) if c.upper() != b"#FFFFFF"]
            entries.append({
                "id": sid,
                "name": sid.replace("-", " "),
                "category": pretty(cat),
                "color": colors[0].decode() if colors else "#232F3E",
                "file": str(dest.relative_to(OUT)),
            })

    if not a.no_check:
        with ProcessPoolExecutor() as ex:
            for e, res in zip(entries, ex.map(check, [str(OUT / e["file"]) for e in entries])):
                e.update(res)
        bad = [e for e in entries if not e.get("ok")]
        print(f"{len(entries) - len(bad)}/{len(entries)} icons build cleanly")
        for e in bad:
            print(f"  ! {e['id']}: {e.get('error') or str(e.get('pieces')) + ' pieces'}")

    (OUT / "index.json").write_text(json.dumps(entries, indent=1))
    print(f"wrote {len(entries)} icons to {OUT}")


if __name__ == "__main__":
    main()
