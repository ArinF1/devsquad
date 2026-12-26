"""Coordinated changes with a pre-existing regression test outside verifier mounts."""

from .benchmarks import Benchmark, catalog, criterion

CHAIN = catalog(
    [
        Benchmark(
            id="parcels",
            version=1,
            difficulty="medium",
            module="quote",
            description="Coordinate packing, transport and a remote surcharge.",
            request=(
                "For nonnegative integer units, packing.boxes(units) counts started boxes of five. "
                "transport.base(units) charges 8 per box. zone.extra(remote) returns 3 for a "
                "remote address and 0 otherwise. quote.total(units, remote=False) adds that "
                "fee once per nonempty order. Empty orders are always free."
            ),
            fixture={
                "packing.py": "def boxes(units):\n    return units\n",
                "zone.py": "def extra(remote):\n    return 0\n",
                "transport.py": "from packing import boxes\n\ndef base(units):\n    return 5 * boxes(units)\n",
                "quote.py": "from transport import base\n\ndef total(units):\n    return base(units)\n",
            },
            background={
                "tests/test_existing.py": (
                    "import unittest\nfrom packing import boxes\n\n"
                    "class Existing(unittest.TestCase):\n"
                    "    def test_single(self): self.assertEqual(boxes(1), 1)\n"
                )
            },
            criteria=[
                criterion(
                    "Count partial cartons",
                    "boxes",
                    ([0], 0),
                    ([5], 1),
                    ([16], 4),
                    module="packing",
                ),
                criterion(
                    "Price by destination",
                    "extra",
                    ([False], 0),
                    ([True], 3),
                    module="zone",
                ),
                criterion(
                    "Apply the carton tariff",
                    "base",
                    ([9], 16),
                    ([15], 24),
                    module="transport",
                    dependencies=("packing",),
                ),
                criterion(
                    "Compose a nonempty order",
                    "total",
                    ([11, True], 27),
                    ([23], 40),
                    dependencies=("packing", "transport", "zone"),
                ),
                criterion(
                    "Suppress empty-order charges",
                    "total",
                    ([0, True], 0),
                    ([0], 0),
                    dependencies=("packing", "transport", "zone"),
                ),
            ],
        )
    ]
)
