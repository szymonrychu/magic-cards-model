#!/usr/bin/env python
"""Every stored printing's text against Scryfall's oracle-cards bulk data (docs/card-text.md).

mise run card:text              # exit 1 when a stored text is no longer Scryfall's
mise run card:text -- --write   # take Scryfall's text into the stale printings
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.card_coverage import DEFAULT_CACHE_DIR, download_bulk, load_bulk_json  # noqa: E402

PRINTINGS = ROOT / "src/magic_cards_model/data/printings"
#: What a card says, on the card and on each face. Art, price and set fields are not card text.
FIELDS = ("oracle_text", "type_line", "mana_cost", "power", "toughness", "loyalty", "defense")


def oracle_id(data: dict) -> str | None:
    """A reversible card carries it on its faces only."""
    return data.get("oracle_id") or (data.get("card_faces") or [{}])[0].get("oracle_id")


def refreshed(stored: dict, now: dict) -> dict:
    """The stored printing with Scryfall's card text."""
    out = json.loads(json.dumps(stored))
    pairs = [(out, now)]
    faces, current = out.get("card_faces") or [], now.get("card_faces") or []
    if len(faces) == len(current):
        pairs += zip(faces, current, strict=True)
    for mine, theirs in pairs:
        for field in FIELDS:
            if field in theirs:
                mine[field] = theirs[field]
    if "keywords" in now and out != stored:  # Scryfall derives them from the text
        out["keywords"] = now["keywords"]
    return out


def changed_fields(stored: dict, new: dict) -> list[str]:
    faces = zip(stored.get("card_faces") or [], new.get("card_faces") or [], strict=False)
    pairs = [(stored, new), *faces]
    return sorted({f for a, b in pairs for f in FIELDS if a.get(f) != b.get(f)})


def stale(printings: Path, cards: list[dict]) -> list[tuple[Path, dict, dict]]:
    """(file, stored, refreshed) for every printing whose text is not Scryfall's."""
    current = {oracle_id(c): c for c in cards if c.get("layout") != "art_series"}
    out = []
    for path in sorted(printings.glob("*.json")):
        stored = json.loads(path.read_text())
        if (now := current.get(oracle_id(stored))) is None:
            continue
        if (new := refreshed(stored, now)) != stored:
            out.append((path, stored, new))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--write", action="store_true", help="update the stale printings")
    parser.add_argument("--bulk", type=Path, help="an oracle-cards file; downloaded when not given")
    parser.add_argument("--summary", type=Path, help="append the report to this file too")
    args = parser.parse_args(argv)
    bulk = args.bulk or download_bulk(
        "oracle-cards", cache_dir=ROOT / DEFAULT_CACHE_DIR, force=True
    )
    found = stale(PRINTINGS, load_bulk_json(bulk))
    lines = [f"### Card text: {len(found)} stored printings differ from Scryfall"]
    for path, stored, new in found:
        lines.append(f"- {stored['name']}: {', '.join(changed_fields(stored, new))}")
        if args.write:
            path.write_text(json.dumps(new, indent=2) + "\n")
    report = "\n".join(lines) + "\n"
    print(report)
    if args.summary:
        with args.summary.open("a") as sink:
            sink.write(report)
    return int(bool(found) and not args.write)


if __name__ == "__main__":
    sys.exit(main())
