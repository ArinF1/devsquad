"""Large public workspaces with a narrow, independent verification surface."""

from .benchmarks import Benchmark, catalog, criterion


def _background(module: str, test: str) -> dict[str, str]:
    # Two competing callers in a static cycle, one unparseable legacy source
    # and many unrelated lookup modules. None are required by the verifier.
    return {
        "audit.py": f"import {module}\nimport relay\n\nEVENTS = {list(range(280))!r}\n",
        "relay.py": f"import {module}\nimport audit\n\nQUEUES = {list(range(300))!r}\n",
        "legacy.py": "def unfinished(:\n",
        "tests/test_existing.py": test,
        "archive/__init__.py": "",
        **{
            f"archive/region_{i:02}.py": f"RATES = {list(range(i * 100, i * 100 + 100))!r}\n"
            for i in range(40)
        },
    }


LARGE_WORKSPACE = catalog(
    [
        Benchmark(
            id="renewal",
            version=1,
            difficulty="medium",
            module="billing.access.window",
            description="Keep subscriptions active through their last grace day.",
            request=(
                "Fix billing.access.window.active(end, today, grace=0) using the existing deadline helper. "
                "All inputs are nonnegative integer day counts. Keep access through the end day plus "
                "grace, inclusive. Preserve the boolean result and downstream status."
            ),
            fixture={
                "billing/__init__.py": "",
                "billing/access/__init__.py": "",
                "billing/access/policy.py": "def deadline(end, grace):\n    return end + grace\n",
                "billing/access/window.py": (
                    "from .policy import deadline\n\n"
                    "def active(end, today, grace=0):\n    return today <= deadline(end, 0)\n"
                ),
                "billing/guard.py": (
                    "from .access.window import active\n\n"
                    "def allowed(end, day, extra):\n    return active(end, day, extra)\n"
                ),
                "portal.py": (
                    "from billing.guard import allowed\n\n"
                    "def status(end, day, extra):\n    return 'open' if allowed(end, day, extra) else 'closed'\n"
                ),
            },
            background=_background(
                "billing.access.window",
                "import unittest\nfrom portal import status\n\n"
                "class Legacy(unittest.TestCase):\n"
                "    def test_expired(self):\n        self.assertEqual(status(10, 15, 1), 'closed')\n",
            ),
            criteria=[
                criterion(
                    "Default access on either side of expiry",
                    "active",
                    ([27, 26], True),
                    ([27, 27], True),
                    ([27, 28], False),
                    dependencies=("billing.access.policy",),
                ),
                criterion(
                    "Grace shifts the inclusive cutoff",
                    "active",
                    ([100, 103, 4], True),
                    ([100, 104, 4], True),
                    ([100, 105, 4], False),
                    dependencies=("billing.access.policy",),
                ),
                criterion(
                    "Portal honors the shifted boundary",
                    "status",
                    ([45, 54, 9], "open"),
                    ([45, 55, 9], "closed"),
                    module="portal",
                    dependencies=(
                        "billing.guard",
                        "billing.access.window",
                        "billing.access.policy",
                    ),
                ),
            ],
        ),
        Benchmark(
            id="recipients",
            version=1,
            difficulty="medium",
            module="mailing.contacts.merge",
            description="Deduplicate international names without losing their display form.",
            request=(
                "Fix mailing/contacts/merge.py unique(names). Use the existing identity helper "
                "for Unicode casefold matching after trimming whitespace. Skip blanks. Keep the "
                "first trimmed display spelling and input order, including in the exported list."
            ),
            fixture={
                "mailing/__init__.py": "",
                "mailing/contacts/__init__.py": "",
                "mailing/contacts/keys.py": "def identity(name):\n    return name.strip().casefold()\n",
                "mailing/contacts/merge.py": (
                    "from .keys import identity\n\n"
                    "def unique(names):\n    return sorted({identity(n) for n in names})\n"
                ),
                "mailing/listing.py": (
                    "from .contacts.merge import unique\n\n"
                    "def rows(names):\n    return unique(names)\n"
                ),
                "export.py": (
                    "from mailing.listing import rows\n\n"
                    "def display(names):\n    return ', '.join(rows(names))\n"
                ),
            },
            background=_background(
                "mailing.contacts.merge",
                "import unittest\nfrom export import display\n\n"
                "class Legacy(unittest.TestCase):\n"
                "    def test_empty(self):\n        self.assertEqual(display([]), '')\n",
            ),
            criteria=[
                criterion(
                    "First display form and order",
                    "unique",
                    ([[" Zee ", "bee", "ZEE"]], ["Zee", "bee"]),
                    ([[" ", ""]], []),
                    ([[]], []),
                    dependencies=("mailing.contacts.keys",),
                ),
                criterion(
                    "Unicode folding collisions",
                    "unique",
                    ([["Straße", "STRASSE"]], ["Straße"]),
                    ([["ς", "σ"]], ["ς"]),
                    ([["ä", "Ä"]], ["ä"]),
                    dependencies=("mailing.contacts.keys",),
                ),
                criterion(
                    "Export callers preserve first spelling",
                    "display",
                    ([["weiß", " WEISS ", "Blau"]], "weiß, Blau"),
                    ([[" Y ", "x"]], "Y, x"),
                    module="export",
                    dependencies=(
                        "mailing.listing",
                        "mailing.contacts.merge",
                        "mailing.contacts.keys",
                    ),
                ),
            ],
        ),
    ]
)
