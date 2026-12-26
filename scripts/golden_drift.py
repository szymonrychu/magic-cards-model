#!/usr/bin/env python
"""Name every staged golden that changed or vanished, grouped by what differs; exit 1 if any."""

from __future__ import annotations

import json
import subprocess
from collections import defaultdict


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def differences(old: object, new: object, path: str = "") -> list[str]:
    if old == new:
        return []
    if isinstance(old, dict) and isinstance(new, dict):
        return [
            found
            for key in sorted(set(old) | set(new))
            for found in differences(old.get(key), new.get(key), f"{path}.{key}".lstrip("."))
        ]
    if path.endswith("fields_changed"):
        added = sorted(set(new or []) - set(old or []))
        removed = sorted(set(old or []) - set(new or []))
        return [f"{path} +{added} -{removed}"]
    return [path]


def main() -> int:
    groups: dict[str, list[str]] = defaultdict(list)
    staged = git(
        "diff",
        "--cached",
        "--name-status",
        "--no-renames",
        "--diff-filter=MD",
        "--",
        "tests/golden",
    )
    for line in staged.splitlines():
        status, path = line.split("\t")
        if status == "D":
            groups["deleted"].append(path)
            continue
        old, new = (json.loads(git("show", f"{rev}:{path}")) for rev in ("HEAD", ""))
        groups["; ".join(differences(old, new))].append(path)
    if not groups:
        return 0
    print(f"### {sum(map(len, groups.values()))} goldens changed or deleted")
    for kind, paths in sorted(groups.items(), key=lambda g: -len(g[1])):
        print(f"\n{len(paths)}: {kind}")
        print("\n".join(f"- {path}" for path in paths))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
