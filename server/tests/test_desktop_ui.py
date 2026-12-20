"""Check localized labels without opening a desktop window."""

import importlib.util
import os
from pathlib import Path
from string import Formatter
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if not all(importlib.util.find_spec(dependency) for dependency in ("_tkinter", "PIL", "qrcode")):
    raise unittest.SkipTest("The UI dependencies are optional in the Docker service environment.")

from desktop_ui import STRINGS, system_strings


class DesktopLocalizationTest(unittest.TestCase):
    def test_translations_have_all_labels_and_matching_format_fields(self):
        self.assertEqual(STRINGS.keys(), {"en", "de", "fr", "es"})
        english = STRINGS["en"]
        for language, translations in STRINGS.items():
            with self.subTest(language=language):
                self.assertEqual(translations.keys(), english.keys())
                for key, text in translations.items():
                    self.assertTrue(text.strip(), key)
                    self.assertEqual(
                        [field for _, field, _, _ in Formatter().parse(text) if field is not None],
                        [field for _, field, _, _ in Formatter().parse(english[key]) if field is not None],
                        key,
                    )

    def test_language_selection_uses_region_and_falls_back_to_english(self):
        for locale, language in (("en_US", "en"), ("de-DE", "de"), ("fr_CA.UTF-8", "fr"),
                                 ("es_419", "es"), ("it_IT", "en")):
            with self.subTest(locale=locale), patch.dict(os.environ, {"LANGUAGE": locale}):
                self.assertIs(system_strings(), STRINGS[language])


if __name__ == "__main__":
    unittest.main()
