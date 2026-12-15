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

    def integrate(self, change=None, candidate_uri=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            facts, data, out = self.fixture(root)
            if candidate_uri is not None:
                facts["nodes"][1]["deeplinks"][0]["uri"] = candidate_uri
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

    @staticmethod
    def coverage(data):
        data["deeplinkCoverage"] = {"mechanisms": [
            {"id": "new", "title": "Resolver", "condition": "first",
             "status": "reviewed", "sources": ["source.kt:1"]},
            {"id": "legacy", "title": "Legacy router", "condition": "fallback",
             "status": "partial", "sources": ["source.kt:1"],
             "limitations": ["Not all routes traced"]}],
            "limitations": ["Only selected scope checked"]}
        data["deeplinks"][0]["mechanisms"] = ["new"]

    def test_inventory_accepts_parallel_mechanisms(self):
        def change(data):
            self.coverage(data)
            data["deeplinks"].append({"id":"B", "uri":"legacy://detail",
                                      "condition":"fallback", "mechanisms":["legacy"],
                                      "sources":["source.kt:1"]})
        facts = self.integrate(change)
        self.assertEqual(len(facts["meta"]["startup"]["deeplinkCoverage"]["mechanisms"]), 2)
        self.assertEqual(len(facts["nodes"][1]["deeplinks"]), 2)
        facts["meta"].update(roots=[{"id":"A","kind":"app"}], stats={})
        for n in facts["nodes"]:
            n.setdefault("events", [])
        public = build.public_view(facts)
        self.assertNotIn("deeplinkCoverage", public["meta"]["startup"])
        self.assertNotIn("deeplinkCandidates", public["nodes"][1])

    def test_inventory_rejects_unknown_mechanism(self):
        def change(data):
            self.coverage(data)
            data["deeplinks"][0]["mechanisms"] = ["missing"]
        with self.assertRaises(ValueError):
            self.integrate(change)

    def test_partial_requires_limitations(self):
        def change(data):
            self.coverage(data)
            del data["deeplinkCoverage"]["mechanisms"][1]["limitations"]
        with self.assertRaises(ValueError):
            self.integrate(change)

    def test_inventory_rejects_duplicate_mechanism(self):
        def change(data):
            self.coverage(data)
            data["deeplinkCoverage"]["mechanisms"].append(data["deeplinkCoverage"]["mechanisms"][0])
        with self.assertRaises(ValueError):
            self.integrate(change)

    def test_unreviewed_candidate_hidden_even_if_uri(self):
        def change(data):
            self.coverage(data)
            data["deeplinks"] = []
        facts = self.integrate(change, candidate_uri="myapp://unverified")
        self.assertNotIn("deeplinks", facts["nodes"][1])
        self.assertEqual(facts["nodes"][1]["deeplinkCandidates"][0]["uri"], "myapp://unverified")

    def test_scope_deeplink_only_target(self):
        def change(data):
            self.coverage(data)
            data["edges"] = []
        facts = self.integrate(change)
        self.assertEqual(facts["nodes"][1]["deeplinks"][0]["uri"], "myapp://tasks/detail?id={id}")
        self.assertEqual(facts["edges"], [])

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
