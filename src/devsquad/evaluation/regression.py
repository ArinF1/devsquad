"""Small public projects with host-only criteria for boundary regressions."""

from .benchmarks import Benchmark, catalog, criterion

REGRESSION = catalog(
    [
        Benchmark(
            id="refunds",
            version=1,
            difficulty="medium",
            module="allocation",
            description="Split a refund without losing or misplacing a cent.",
            request=(
                "Fix allocation.split(cents, count) for nonnegative integer cents and positive "
                "integer count. Return a list of count integer shares. Divide evenly and give "
                "one extra cent to each of the earliest recipients until the remainder is spent. "
                "Preserve payout.first(cents, count) as the first share."
            ),
            fixture={
                "allocation.py": "def split(cents, count):\n    return [cents / count] * count\n",
                "payout.py": "from allocation import split\n\ndef first(cents, count):\n    return split(cents, count)[0]\n",
            },
            background={
                "tests/test_existing.py": (
                    "import unittest\nfrom payout import first\n\n"
                    "class Payout(unittest.TestCase):\n"
                    "    def test_integer(self): self.assertIs(type(first(12, 3)), int)\n"
                )
            },
            criteria=[
                criterion(
                    "Keep whole cents for exact splits",
                    "split",
                    ([0, 2], [0, 0]),
                    ([18, 3], [6, 6, 6]),
                    ([117, 1], [117]),
                ),
                criterion(
                    "Allocate the remainder in recipient order",
                    "split",
                    ([17, 5], [4, 4, 3, 3, 3]),
                    ([2, 4], [1, 1, 0, 0]),
                    ([35, 3], [12, 12, 11]),
                ),
                criterion(
                    "Expose the earliest payout",
                    "first",
                    ([101, 4], 26),
                    ([9, 3], 3),
                    module="payout",
                    dependencies=("allocation",),
                ),
            ],
        ),
        Benchmark(
            id="slots",
            version=1,
            difficulty="medium",
            module="schedule",
            description="Permit adjacent bookings in a shared calendar.",
            request=(
                "Fix schedule.overlaps(a, b, c, d) for two nonempty half-open integer time "
                "intervals [a,b) and [c,d). Return a boolean. Endpoints that only touch are "
                "not a conflict. Preserve calendar_view.free(start, end, bookings) which returns "
                "True exactly when no stored [start,end] pair overlaps the requested interval."
            ),
            fixture={
                "schedule.py": "def overlaps(a, b, c, d):\n    return a <= d and c <= b\n",
                "calendar_view.py": (
                    "from schedule import overlaps\n\ndef free(start, end, bookings):\n"
                    "    return not any(overlaps(start, end, c, d) for c, d in bookings)\n"
                ),
            },
            background={
                "tests/test_existing.py": (
                    "import unittest\nfrom schedule import overlaps\n\n"
                    "class Booking(unittest.TestCase):\n"
                    "    def test_separate(self): self.assertFalse(overlaps(1, 2, 4, 5))\n"
                )
            },
            criteria=[
                criterion(
                    "Detect partial and contained conflicts",
                    "overlaps",
                    ([2, 7, 6, 8], True),
                    ([-4, 4, -3, 1], True),
                    ([1, 3, 1, 3], True),
                ),
                criterion(
                    "Allow contact in either direction",
                    "overlaps",
                    ([9, 13, 13, 15], False),
                    ([41, 46, 19, 41], False),
                ),
                criterion(
                    "Combine multiple reservations",
                    "free",
                    ([8, 12, []], True),
                    ([20, 28, [[10, 20], [28, 32]]], True),
                    ([5, 8, [[0, 3], [7, 10]]], False),
                    module="calendar_view",
                    dependencies=("schedule",),
                ),
            ],
        ),
    ]
)
