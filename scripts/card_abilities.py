"""A printing's abilities, one at a time, each with the printing that has it disabled: how
scripts/card_audit.py asks whether a test depends on the ability."""

import json
import re
import uuid

NOOP = "You gain 0 life."
MODAL = re.compile(r"choose (one|two|three|four|any number|up to|x|one or)\b.*[—:.]$", re.I)
TRIGGER = re.compile(r"^(?:[^\"—•]{1,40} — )?(when|whenever|at)\b", re.I)
CHAPTER = re.compile(r"^(?:[IVX]+(?:, )?)+ — ")
ACTIVATED = re.compile(
    r"^(?:[^\"—•]{1,40} — )?(?P<cost>[^\".]*?(?:\{[^}]+\}|^[+−-]?\d+|^[+−-]X|Sacrifice|Discard|Pay"
    r"|Tap|Exile|Remove|Return)[^\".]*?): (?P<effect>.+)$"
)
REMINDER = re.compile(r"\s*\([^()]*\)")
#: CR 305.6: the basic land types, each with its intrinsic mana ability.
LAND_MANA = {"Plains": "W", "Island": "U", "Swamp": "B", "Mountain": "R", "Forest": "G"}


def faces(data: dict) -> list[dict]:
    return data.get("card_faces") or [data]


def units(card, data: dict) -> list[dict]:
    """The printed abilities, one per line, bullet or keyword, each with the neutralised line
    (None: the line is dropped), and a land's intrinsic mana ability per basic land type."""
    from magic_cards_model.machines.abilities import (
        ActivatedAbility,
        TriggeredAbility,
        parse_abilities,
    )

    keywords = tuple(k.lower() for k in data.get("keywords", []))
    out: list[dict] = []
    for f, face in enumerate(faces(data)):
        lines = (face.get("oracle_text") or "").split("\n")
        type_line = face.get("type_line", "")
        spell = any(t in type_line for t in ("Instant", "Sorcery"))
        card_types, _, subtypes = type_line.partition("—")
        for subtype in subtypes.split() if "Land" in card_types else []:
            if subtype in LAND_MANA:
                text = f"{{T}}: Add {{{LAND_MANA[subtype]}}}. ({subtype})"
                out.append({"face": f, "kind": "intrinsic", "text": text, "subtype": subtype})
        for i, line in enumerate(lines):
            bare = REMINDER.sub("", line).strip()
            trigger, activated = TRIGGER.match(bare), ACTIVATED.match(bare)
            modal = MODAL.search(bare) and any(x.startswith("•") for x in lines[i + 1 :])
            if not bare or (modal and not trigger and not activated):
                continue

            def add(kind: str, text: str, new: str | None, f: int = f, i: int = i) -> None:
                if kind != "keyword" or not any(u["text"] == text for u in out):
                    out.append({"face": f, "line": i, "kind": kind, "text": text, "new": new})

            parts = [p.strip() for p in re.split(r"[,;]", bare)]
            keyword = bare.lower().startswith(keywords)
            if bare.startswith("•"):
                add("mode", bare, "• " + NOOP)
            elif chapter := CHAPTER.match(bare):
                add("chapter", bare, chapter.group(0) + NOOP)
            elif trigger or activated:
                kind = TriggeredAbility if trigger else ActivatedAbility
                update = {"id": uuid.uuid4(), "oracle_text": bare, "card_faces": None}
                try:
                    parsed = parse_abilities(card.model_copy(update=update))
                    effect = next((a.effect for a in parsed if isinstance(a, kind)), None)
                except Exception:  # noqa: BLE001 - fall back on dropping the line
                    effect = None
                if effect and effect in bare:
                    new = bare.replace(effect, NOOP)
                else:
                    new = None if trigger else f"{activated.group('cost')}: {NOOP}"
                add("triggered" if trigger else "activated", bare, new)
            elif keyword and re.match(r"^[^,.]*—", bare):
                add("keyword", bare, None)
            elif all(p.lower().startswith(keywords) for p in parts) and not bare.endswith("."):
                for p in parts:
                    add("keyword", p, ", ".join(q for q in parts if q != p) or None)
            elif keyword and not bare.endswith("."):
                add("keyword", bare, None)
            else:
                add("spell" if spell else "static", bare, NOOP if spell else None)
    return out


def copy(data: dict) -> dict:
    """The printing unchanged but for its id, which the engine caches parses by."""
    return json.loads(json.dumps(data)) | {"id": str(uuid.uuid4())}


def mutate(data: dict, unit: dict) -> dict:
    """The printing with one ability disabled."""
    data = copy(data)
    face = faces(data)[unit["face"]]
    if unit["kind"] == "intrinsic":
        for holder in (data, face):
            line = re.sub(rf" {unit['subtype']}\b", "", holder["type_line"])
            holder["type_line"] = re.sub(r" —(?= //|$)", "", line)
        return data
    lines = face["oracle_text"].split("\n")
    if unit["new"] is None:
        del lines[unit["line"]]
    else:
        lines[unit["line"]] = unit["new"]
    face["oracle_text"] = "\n".join(lines)
    if unit["kind"] == "keyword":
        if len(faces(data)) > 1:  # Fuse and the like are printed on both halves
            for other in faces(data):
                kept = (other.get("oracle_text") or "").split("\n")
                kept = [x for x in kept if REMINDER.sub("", x).strip() != unit["text"]]
                other["oracle_text"] = "\n".join(kept)
        for holder in (data, face):
            if holder.get("keywords"):
                text = unit["text"].lower()
                holder["keywords"] = [
                    k for k in holder["keywords"] if not text.startswith(k.lower())
                ]
        if unit["text"].startswith("Devoid"):  # CR 702.114a: Scryfall stores the result
            for holder in (data, face):
                if "colors" in holder:
                    cost = holder.get("mana_cost") or ""
                    holder["colors"] = [c for c in "WUBRG" if c in cost]
    return data
