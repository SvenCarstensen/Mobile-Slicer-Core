"""Boundary tests for model and slice uploads."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import protocol


class MeshBudgetTest(unittest.TestCase):
    root = Path("/job")

    def decode(self, request, files):
        metadata = protocol.encode_json({
            "request": request,
            "files": [{"name": name, "size": size} for name, size in files.items()],
        })
        return protocol.decode_envelope(metadata, sum(files.values()), self.root)

    def decode_slice(self, count, objects=None):
        options = {} if objects is None else {"objects": objects}
        return self.decode(
            {"operation": "slice", "profile": "f0.json", "vertices": "f1.bin", "options": options},
            {"f0.json": 2, "f1.bin": count * 36},
        )

    def test_slice_accepts_dense_meshes_and_rejects_one_triangle_above_budget(self):
        for count in (600_001, 1_000_001, 2_097_150):
            with self.subTest(count=count):
                request, files = self.decode_slice(count)
                self.assertEqual(request["vertices"], str(self.root / "inputs" / "f1.bin"))
                self.assertEqual(files["f1.bin"], count * 36)
        with self.assertRaisesRegex(protocol.RequestError, "exceeds 2,097,150 triangles"):
            self.decode_slice(2_097_151)

    def test_slice_limits_total_work_when_objects_reuse_triangle_ranges(self):
        first = {"start": 0, "count": 1_100_000}
        second = {"start": 0, "count": 997_150}
        request, _ = self.decode_slice(first["count"], [first, second])
        self.assertEqual(request["options"]["objects"], [first, second])
        with self.assertRaisesRegex(protocol.RequestError, "exceeds 2,097,150 triangles"):
            self.decode_slice(first["count"], [first, {**second, "count": 997_151}])

    def test_slice_accepts_typed_layer_events(self):
        events = [
            {"z": 2000, "kind": "pause"},
            {"z": 4000, "kind": "filament_change", "color": "#ABCDEF"},
        ]
        request = {
            "operation": "slice", "profile": "f0.json", "vertices": "f1.bin",
            "options": {"layer_events": events},
        }
        localized, _ = self.decode(request, {"f0.json": 2, "f1.bin": 36})
        self.assertEqual(localized["options"]["layer_events"], events)

    def test_slice_rejects_untyped_duplicate_or_unbounded_layer_events(self):
        pause = {"z": 4000, "kind": "pause"}
        change = {"z": 8000, "kind": "filament_change", "color": "#ABCDEF"}
        cases = [
            [], {"0": pause}, [pause, pause], [pause] * (protocol.MAX_LAYER_EVENTS + 1),
            [{**pause, "z": True}], [{**pause, "z": 0}], [{**pause, "z": 100_000_001}],
            [{**pause, "kind": ["pause"]}], [{**pause, "command": "G90"}],
            [{**pause, "color": None}], [{**change, "color": "#ABCDEF\nG90"}],
        ]
        for events in cases:
            request = {
                "operation": "slice", "profile": "f0.json", "vertices": "f1.bin",
                "options": {"layer_events": events},
            }
            with self.subTest(events=events[:2] if isinstance(events, list) else events):
                with self.assertRaisesRegex(protocol.RequestError, "layer event"):
                    self.decode(request, {"f0.json": 2, "f1.bin": 36})

    def test_import_preserves_the_per_file_size_limit(self):
        request = {"operation": "import", "path": "f0.stl"}
        self.decode(request, {"f0.stl": 84 + 50 * 2_097_150})
        with self.assertRaises(protocol.RequestError) as raised:
            self.decode(request, {"f0.stl": 84 + 50 * 2_097_151})
        self.assertEqual(raised.exception.status, 413)
