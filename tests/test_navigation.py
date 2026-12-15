import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from scan import Scanner, wrap
from navmodel import stack_model
from profiles import NAV_TYPES


class MarkerTests(unittest.TestCase):
    def setUp(self):
        self.scanner = Scanner.__new__(Scanner)
        self.scanner.markers = [(re.compile(wrap(name)), typ) for name, typ in [
            ("navigateWithClearStack", "clear_to_root"), ("Forward", "forward"),
            ("forward", "forward"), ("replaceRoot", "clear"), ("replace", "replace"),
            ("noNav", "none")]]
        self.scanner._marker_regions_cache = {}
        self.scanner.after_window = 0

    def nav(self, code, name="Target"):
        f = SimpleNamespace(code=code, rel=code)
        pos = code.index(name + "(")
        return self.scanner.nav_type(f, pos, pos + len(name) + 1)

    def test_nested_action(self):
        self.assertEqual("clear_to_root", self.nav(
            "navigator.navigateWithClearStack(\n action = ComposeNavAction.Forward(\n Target()\n )\n)"))

    def test_infix_action(self):
        self.assertEqual("clear_to_root", self.nav(
            "navigator navigateWithClearStack ComposeNavAction.Forward(Target())"))

    def test_full_clear_wrapper(self):
        self.assertEqual("clear", self.nav("nav.replaceRoot(Action.Forward(Target()))"))

    def test_regular_forward(self):
        self.assertEqual("forward", self.nav("nav.emit(Action.Forward(Target()))"))

    def test_separate_statement(self):
        self.assertEqual("forward", self.nav(
            "nav.navigateWithClearStack(Action.Forward(Other()))\nnav.forward(Target())"))

    def test_lambda_not_wrapper(self):
        self.assertEqual("forward", self.nav(
            "nav.replaceRoot({ nav.forward(Target()) })"))

    def test_none_marker(self):
        self.assertEqual("none", self.nav("nav.navigateWithClearStack(noNav(Target()))"))

    def test_contain_mode(self):
        code = "nav.navigateWithClearStack(Action.Forward(Target()))"
        f = SimpleNamespace(code=code, rel=code)
        self.assertEqual(["clear_to_root"], [t for _, t in self.scanner.innermost_regions(f, re.compile(r"Target\("))])

    def test_profile_supports_new_marker(self):
        self.assertIn("clear_to_root", NAV_TYPES)


def node(nid, app=False):
    return {"id": nid, "kind": "screen", "inScope": True,
            **({"entryPoints": [{"kind": "app"}]} if app else {})}


def edge(src, dst, typ="forward", **kw):
    return {"from": src, "to": dst, "type": typ, "evidence": "direct", **kw}


class StackTests(unittest.TestCase):
    def run_graph(self, nodes, edges):
        facts = {"nodes": nodes, "edges": edges}
        stack_model(facts)
        return {n["id"]: n["back"] for n in nodes}

    def test_clear_to_root(self):
        a = edge("C", "D", "clear", popTo="stackRoot", inclusive=False)
        result = self.run_graph([node("A", True), node("B"), node("C"), node("D")],
                                [edge("A", "B"), edge("B", "C"), a])
        self.assertEqual(["A"], a["backTo"])
        self.assertEqual(["A"], result["D"])

    def test_clear_everything(self):
        a = edge("B", "C", "clear")
        result = self.run_graph([node("A", True), node("B"), node("C")],
                                [edge("A", "B"), a])
        self.assertEqual(["exit"], result["C"])

    def test_tab_stacks_and_two_possible_roots(self):
        a = edge("Edit", "Progress", "clear", popTo="stackRoot", inclusive=False)
        edges = [edge("App", "Tab1", "tab", stackRoot=True), edge("App", "Tab2", "tab", stackRoot=True),
                 edge("Tab1", "Edit"), edge("Tab2", "Edit"), a]
        result = self.run_graph([node("App", True), node("Tab1"), node("Tab2"), node("Edit"), node("Progress")], edges)
        self.assertEqual(["Tab1", "Tab2"], a["backTo"])
        self.assertEqual(["Tab1", "Tab2"], result["Progress"])
        self.assertEqual(["?"], result["Tab1"])

    def test_unknown_root_not_exit(self):
        a = edge("Tab", "Detail", "clear", popTo="stackRoot", inclusive=False)
        result = self.run_graph([node("App", True), node("Tab"), node("Detail")],
                                [edge("App", "Tab", "tab"), a])
        self.assertEqual(["?"], result["Detail"])

    def test_guesses_do_not_affect_return(self):
        a = edge("B", "C", "clear", popTo="stackRoot", inclusive=False)
        result = self.run_graph([node("A", True), node("B"), node("C"), node("Fake", True)],
                                [edge("A", "B"), edge("Fake", "B", evidence="di"), a])
        self.assertEqual(["A"], result["C"])

    def test_replace_and_cycle(self):
        a = edge("B", "C", "replace")
        nodes = [node("A", True), node("B"), node("C")]
        result = self.run_graph(nodes, [edge("A", "B"), a, edge("C", "B")])
        self.assertEqual(["A", "C"], result["B"])
        self.assertEqual(["A", "C"], a["backTo"])

    def test_pop_specific_root(self):
        a = edge("C", "D", "forward", popTo="B", inclusive=False)
        result = self.run_graph([node("A", True), node("B"), node("C"), node("D")],
                                [edge("A", "B"), edge("B", "C"), a])
        self.assertEqual(["B"], result["D"])


if __name__ == "__main__":
    unittest.main()
