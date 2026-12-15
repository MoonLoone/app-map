import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import startup
import build


class DeeplinkTests(unittest.TestCase):
    def test_only_full_uri(self):
        for uri in ("myapp://tasks", "https://example.org/tasks/detail?id={id}"):
            self.assertTrue(startup.is_full_uri(uri))
        for value in ("Route.Detail", "/tasks", "https://", "myapp://tasks a", None):
            self.assertFalse(startup.is_full_uri(value))

    def fixture(self, root):
        source = root / "source.kt"
        source.write_text("example\n", encoding="utf-8")
        out = root / "map"
        out.mkdir()
        g = root / "_startup_graph"
        g.mkdir()
        meta = {"commit": "abc", "branch": "main", "profile": "test", "scope": ["all"], "factsHash": "global"}
        facts = {"meta": dict(meta, scope=["tasks"]), "nodes": [
            {"id": "A", "kind": "screen", "inScope": True, "title": "First"},
            {"id": "B", "kind": "screen", "inScope": True, "title": "Detail",
             "deeplinks": [{"uri": "Route.Detail", "file": "source.kt", "line": 1}]}],
            "edges": []}
        (g / "facts.json").write_text(json.dumps(dict(facts, meta=meta)), encoding="utf-8")
        data = {"commit": "abc", "branch": "main", "globalFactsHash": "global",
                "roots": [{"id": "A", "condition": "start", "sources": ["source.kt:1"]}],
                "edges": [{"from": "A", "to": "B", "type": "forward", "label": "detail", "sources": ["source.kt:1"]}],
                "ways": [], "limitations": [],
                "deeplinks": [{"id": "B", "uri": "myapp://tasks/detail?id={id}",
                               "route": "Route.Detail", "condition": "id required",
                               "sources": ["source.kt:1"]}]}
        return facts, data, out

    def integrate(self, change=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            facts, data, out = self.fixture(root)
            if change:
                change(data)
            (out / "startup.json").write_text(json.dumps(data), encoding="utf-8")
            cwd = Path.cwd()
            try:
                os.chdir(root)
                startup.integrate(facts, out)
            finally:
                os.chdir(cwd)
            return facts

    def test_verified_uri_keeps_raw_candidate(self):
        facts = self.integrate()
        node = facts["nodes"][1]
        self.assertEqual(node["deeplinks"][0]["uri"], "myapp://tasks/detail?id={id}")
        self.assertEqual(node["deeplinks"][0]["route"], "Route.Detail")
        self.assertEqual(node["deeplinkCandidates"][0]["uri"], "Route.Detail")
        self.assertEqual(node["deeplinks"][0]["sources"], ["source.kt:1"])

    def test_reject_route_name(self):
        with self.assertRaises(ValueError):
            self.integrate(lambda d: d["deeplinks"][0].update(uri="Route.Detail"))

    def test_reject_unreachable_target(self):
        with self.assertRaises(ValueError):
            self.integrate(lambda d: d["deeplinks"][0].update(id="Missing"))

    def test_reject_duplicate(self):
        with self.assertRaises(ValueError):
            self.integrate(lambda d: d["deeplinks"].append(d["deeplinks"][0].copy()))

    def test_public_view_hides_incomplete_uri(self):
        facts = self.integrate()
        facts["meta"].update(roots=[{"id":"A","kind":"app"}], stats={})
        for n in facts["nodes"]:
            n.setdefault("events", [])
        facts["nodes"][0]["deeplinks"] = [{"uri":"Route.Host"}]
        public = build.public_view(facts)
        self.assertEqual(public["nodes"][0]["deeplinks"], [])
        self.assertNotIn("deeplinkCandidates", public["nodes"][1])
        self.assertEqual(public["meta"]["stats"]["deeplinks"], 1)
        self.assertEqual(facts["nodes"][0]["deeplinks"][0]["uri"], "Route.Host")


if __name__ == "__main__":
    unittest.main()
