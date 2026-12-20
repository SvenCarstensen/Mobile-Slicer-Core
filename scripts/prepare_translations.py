#!/usr/bin/env python3
"""Extract plain-text slicer strings from the pinned OrcaSlicer gettext catalogs."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "Vendor/OrcaSlicer/localization/i18n"
OUTPUT = ROOT / "resources/assets/l10n"


def catalog(path):
    # Ignore headers, obsolete, fuzzy, plural and contextual entries.
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8-sig")):
        if re.search(r"^(?:#,.*fuzzy|msgctxt |msgid_plural |#~)", block, re.M):
            continue
        entry = {}
        for line in block.splitlines():
            if line.startswith(("msgid ", "msgstr ")):
                key, value = line.split(" ", 1)
                entry[key] = json.loads(value)
            elif line.startswith('"') and entry:
                entry[key] += json.loads(line)
        if entry.get("msgid") and entry.get("msgstr"):
            yield entry["msgid"], entry["msgstr"]


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for code in ("de", "fr", "es"):
        messages = dict(catalog(UPSTREAM / code / f"OrcaSlicer_{code}.po"))
        if "Layer height" not in messages or len(messages) < 1000:
            raise RuntimeError(f"Incomplete catalog for {code}")
        dest = OUTPUT / f"orca_{code}.json"
        dest.write_text(json.dumps(messages, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
        print(code, len(messages))


if __name__ == "__main__":
    main()
