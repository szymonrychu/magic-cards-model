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
from scripts.add_card import strip_dropped  # noqa: E402
from scripts.card_coverage import DEFAULT_CACHE_DIR, download_bulk, load_bulk_json  # noqa: E402

PRINTINGS = ROOT / "src/magic_cards_model/data/printings"
#: What a card says and the engine reads, on the card and on each face. Art, price and
#: set fields are not card text.
FIELDS = (
    "name",
    "layout",
    "oracle_text",
    "keywords",
    "type_line",
    "mana_cost",
    "cmc",
    "colors",
    "color_indicator",
    "power",
    "toughness",
    "loyalty",
    "defense",
)


def oracle_id(data: dict) -> str | None:
    """A reversible card carries it on its faces only."""
    return data.get("oracle_id") or (data.get("card_faces") or [{}])[0].get("oracle_id")


def differs(stored: dict, now: dict, field: str) -> bool:
    """A field only one side has counts; the order of a list does not."""
    a, b = stored.get(field), now.get(field)
    if isinstance(a, list) and isinstance(b, list):
        return sorted(a) != sorted(b)
    return a != b


def refreshed(stored: dict, now: dict) -> dict:
    """The stored printing with Scryfall's card text."""
    out = json.loads(json.dumps(stored))
    pairs = [(out, now)]
    faces, current = out.get("card_faces") or [], now.get("card_faces") or []
    if len(faces) == len(current):
        pairs += zip(faces, current, strict=True)
    elif current:
        out["card_faces"] = strip_dropped(json.loads(json.dumps(current)))
    else:
        del out["card_faces"]
    for mine, theirs in pairs:
        for field in FIELDS:
            if not differs(mine, theirs, field):
                continue
            if field in theirs:
                mine[field] = theirs[field]
            else:
                del mine[field]
    return out


def changed_fields(stored: dict, new: dict) -> list[str]:
    faces, current = stored.get("card_faces") or [], new.get("card_faces") or []
    pairs = [(stored, new)]
    changed = set()
    if len(faces) == len(current):
        pairs += zip(faces, current, strict=True)
    else:
        changed.add("card_faces")
    changed.update(f for a, b in pairs for f in FIELDS if differs(a, b, f))
    return sorted(changed)


def compare(printings: Path, cards: list[dict]) -> tuple[list[tuple[Path, dict, dict]], list[str]]:
    """(file, stored, refreshed) for every printing whose text is not Scryfall's, and the
    names of the printings that `cards` has nothing for."""
    current = {
        oracle_id(c): c for c in cards if c.get("layout") not in ("art_series", "reversible_card")
    }
    stale, unmatched = [], []
    for path in sorted(printings.glob("*.json")):
        stored = json.loads(path.read_text())
        if (now := current.get(oracle_id(stored))) is None:
            unmatched.append(stored["name"])
        elif (new := refreshed(stored, now)) != stored:
            stale.append((path, stored, new))
    return stale, unmatched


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
    found, unmatched = compare(PRINTINGS, load_bulk_json(bulk))
    lines = [f"### Card text: {len(found)} stored printings differ from Scryfall"]
    for path, stored, new in found:
        lines.append(f"- {stored['name']}: {', '.join(changed_fields(stored, new))}")
        if args.write:
            path.write_text(json.dumps(new, indent=2) + "\n")
    if unmatched:
        lines.append(f"### Card text: {len(unmatched)} stored printings are not in the bulk data")
        lines += [f"- {name}" for name in unmatched]
    report = "\n".join(lines) + "\n"
    print(report)
    if args.summary:
        with args.summary.open("a") as sink:
            sink.write(report)
    return int(bool(unmatched) or (bool(found) and not args.write))


if __name__ == "__main__":
    sys.exit(main())
