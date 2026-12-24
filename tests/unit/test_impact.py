import pytest

from devsquad.repository.analysis import analyze
from devsquad.repository.impact import interface_risks, trace
from devsquad.tools.workspace import Snapshot


def test_shortest_paths_across_packages_cycles_and_diamonds():
    files = {
        "src/shop/__init__.py": "from . import items",
        "src/shop/items.py": "from . import display",
        "src/shop/display.py": "from .items import Item",
        "src/cart.py": "import shop.items, shop.display",
        "src/service.py": "import shop.display, cart",
        "tests/test_service.py": "import service",
        "tests/test_items.py": "from shop import items",
        "tests/test_other.py": "import unrelated",
    }
    start = "src/shop/items.py"
    view = trace(analyze(Snapshot(files)), {start})
    assert view.direct == [
        [start, p]
        for p in (
            "src/cart.py",
            "src/shop/__init__.py",
            "src/shop/display.py",
            "tests/test_items.py",
        )
    ]
    chain = [start, "src/cart.py", "src/service.py"]
    assert view.transitive == [chain, [*chain, "tests/test_service.py"]]
    assert view.affected_tests == ["tests/test_items.py", "tests/test_service.py"]
    assert trace(analyze(Snapshot(dict(reversed(files.items())))), {start}) == view
    batch = trace(analyze(Snapshot(files)), {start, "src/service.py"})
    assert ["src/service.py", "tests/test_service.py"] in batch.direct
    assert not batch.transitive


def test_partial_analysis_never_guesses_an_ambiguous_target():
    files = {
        "a.py": "import a",
        "src/a.py": "pass",
        "bad.py": "invalid syntax",
        "ok.py": "pass",
        "client.py": "import a, bad, ok, absent",
        "tests/test_client.py": "import client",
    }
    view = trace(analyze(Snapshot(files)), {"a.py", "bad.py", "ok.py"})
    assert view.ambiguous_imports == 2 and view.unresolved_imports == 2
    assert len(view.warnings) == 3
    assert view.direct == [["ok.py", "client.py"]]
    assert view.transitive == [["ok.py", "client.py", "tests/test_client.py"]]


@pytest.mark.parametrize(
    "old,new,symbol,reason",
    [
        ("def f(x): pass", "def f(x, /): pass", "f", "parameters_changed"),
        ("def f(*, x=1): pass", "def f(*, x): pass", "f", "parameters_changed"),
        ("def f(): pass", "async def f(): pass", "f", "kind_changed"),
        ("class A: pass", "pass", "A", "removed"),
        ("class A:\n def f(self): pass", "class A: pass", "A.f", "removed"),
        ("def f(): pass", "def f(:", None, "unavailable"),
        ("def f(:", "pass", None, "unavailable"),
    ],
)
def test_interface_warnings(old, new, symbol, reason):
    (risk,) = interface_risks({"shop.py": old}, {"shop.py": new})
    assert (risk.path, risk.symbol, risk.reason) == ("shop.py", symbol, reason)


def test_interface_ignores_bodies_private_names_and_additions():
    before = {
        "a.py": "def _private(): pass\nclass _Inner:\n def f(self): pass\ndef g(a=1): pass"
    }
    after = {"a.py": "def g(a = 1): return a\ndef new(): pass", "new.py": "pass"}
    assert not interface_risks(before, after)
