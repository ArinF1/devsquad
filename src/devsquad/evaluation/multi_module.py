"""Versioned package fixtures. Only the public request and starter files go to agents."""

from .benchmarks import Benchmark, catalog, criterion

MULTI_MODULE = catalog(
    [
        Benchmark(
            id="shipping",
            version=1,
            difficulty="medium",
            module="store.checkout",
            description="Add express shipping to the tariff and checkout packages.",
            request=(
                "Update delivery.fees.postage(grams, express=False) and its caller "
                "store.checkout.total(subtotal, grams, express=False). Inputs are nonnegative "
                "integers in grams and cents. Keep zero weight free. Charge 250 cents per "
                "started 500 grams plus a single 400 cent surcharge for express shipments. "
                "Checkout adds postage to the subtotal. Preserve standard calls."
            ),
            fixture={
                "delivery/__init__.py": "",
                "delivery/fees.py": "def postage(grams):\n    return 250 * ((grams + 499) // 500)\n",
                "store/__init__.py": "",
                "store/checkout.py": (
                    "from delivery.fees import postage\n\n"
                    "def total(subtotal, grams):\n    return subtotal + postage(grams)\n"
                ),
            },
            criteria=[
                criterion(
                    "Tariff at parcel boundaries",
                    "postage",
                    ([500], 250),
                    ([501, True], 900),
                    ([0, True], 0),
                    module="delivery.fees",
                ),
                criterion(
                    "Preserve ordinary checkout",
                    "total",
                    ([1234, 501], 1734),
                    ([200, 0], 200),
                    dependencies=("delivery.fees",),
                ),
                criterion(
                    "Forward express once per shipment",
                    "total",
                    ([1250, 1000, True], 2150),
                    ([80, 0, True], 80),
                    ([0, 1, True], 650),
                    dependencies=("delivery.fees",),
                ),
            ],
        ),
        Benchmark(
            id="picking",
            version=1,
            difficulty="medium",
            module="stock.picking",
            description="Account for reservations without reordering dispatches.",
            request=(
                "Extend stock.levels.available(on_hand, reserved=0) to subtract reservations "
                "without returning negative stock. Counts are nonnegative integers. "
                "Update stock.picking.ready(rows) to accept a mix of [sku, on_hand] and "
                "[sku, on_hand, reserved] rows. Return SKUs with positive availability "
                "in input order, including duplicates. Preserve dispatch.manifest(rows) "
                "as comma-joined ready SKUs."
            ),
            fixture={
                "stock/__init__.py": "",
                "stock/levels.py": "def available(on_hand):\n    return on_hand\n",
                "stock/picking.py": (
                    "from .levels import available\n\n"
                    "def ready(rows):\n    return [sku for sku, count in rows if available(count)]\n"
                ),
                "dispatch.py": (
                    "from stock.picking import ready\n\n"
                    "def manifest(rows):\n    return ','.join(ready(rows))\n"
                ),
            },
            criteria=[
                criterion(
                    "Clamp availability",
                    "available",
                    ([8], 8),
                    ([7, 3], 4),
                    ([2, 5], 0),
                    module="stock.levels",
                ),
                criterion(
                    "Filter mixed inventory rows",
                    "ready",
                    ([[["Z", 5], ["B", 2, 2], ["A", 4, 1]]], ["Z", "A"]),
                    ([[["X", 0], ["Y", 1, 4]]], []),
                    dependencies=("stock.levels",),
                ),
                criterion(
                    "Preserve dispatch order and duplicates",
                    "manifest",
                    ([[["Z", 1], ["A", 1], ["Z", 2]]], "Z,A,Z"),
                    ([[["B", 5, 1], ["X", 2, 2], ["A", 3]]], "B,A"),
                    ([[]], ""),
                    module="dispatch",
                    dependencies=("stock.picking", "stock.levels"),
                ),
            ],
        ),
    ]
)
