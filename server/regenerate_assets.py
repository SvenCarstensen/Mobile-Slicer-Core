"""Regenerate server catalogs from an archive without repository metadata."""

import json
from pathlib import Path
import re
from types import SimpleNamespace

from scripts import prepare_profile_fields, prepare_profiles, prepare_translations


def main():
    root = Path(__file__).resolve().parents[1]
    metadata = json.loads((root / "resources/assets/profiles/sources.json").read_text())
    revisions = {
        str(root / "Vendor/OrcaSlicer"): metadata["commit"],
        str(root / "Vendor/BambuStudio"): metadata["supplementalSource"]["commit"],
    }
    if any(
        not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision)
        for revision in revisions.values()
    ):
        raise ValueError("Profile provenance must include both full upstream commit hashes.")

    def recorded_revision(command, *, text):
        # The profile generator only asks Git for the provenance recorded in sources.json.
        if (
            not text
            or command[:2] != ["git", "-C"]
            or command[3:] != ["rev-parse", "HEAD"]
        ):
            raise ValueError("Unexpected profile generator subprocess.")
        return revisions[command[2]] + "\n"

    (root / "resources/lib/domain").mkdir(parents=True, exist_ok=True)
    (root / "resources/lib/services").mkdir(parents=True, exist_ok=True)
    subprocess = prepare_profiles.subprocess
    try:
        prepare_profiles.subprocess = SimpleNamespace(check_output=recorded_revision)
        prepare_profiles.main()
    finally:
        prepare_profiles.subprocess = subprocess
    prepare_translations.main()
    prepare_profile_fields.main()


if __name__ == "__main__":
    main()
