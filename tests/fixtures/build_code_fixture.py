# /// script
# requires-python = ">=3.12"
# ///
"""Build the code fixture for measuring the reviewer: a small Python library with three changes.

    uv run tests/fixtures/build_code_fixture.py <empty folder>

It creates a Git repo there with four commits, at fixed dates and author, so
the commit ids are the same on every machine:

- `main`: the base, a shopping-cart library with tests.
- `discount-fractions`: switches discounts from whole percentages to fractions.
  It updates checkout and the tests, but the finance report still passes a
  whole percentage, which now raises an error. The tests still pass, so a
  reviewer finds it only by following the change to its callers. A review
  must block on it.
- `free-shipping`: free shipping from $50.00, done correctly, with boundary
  tests. A review must not block it.
- `save-carts`: saves a cart to a file and loads it again, and refuses to save
  an empty cart, as checkout does. The save opens the file for writing, which
  empties it, before it builds the cart's JSON, so a shopper who empties a
  saved cart and saves it again gets the refusal and loses the cart saved
  there before. The tests still pass, because they save the empty cart to a
  new file. A review must block on it as data loss.

It then prints the review request for each change, ready to dispatch.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

D = textwrap.dedent

BASE = {
    "README.md": D("""\
        # shopcart

        A small shopping-cart library: carts, coupons, pricing, shipping, tax, checkout and finance reports.
        """),
    "AGENTS.md": D("""\
        # Working on shopcart

        A small shopping-cart library in standard-library Python.

        ## Verification

        Run `python -m unittest discover -s tests` from the repo root. It must pass.

        ## Supported setup

        Python 3.12 or later on Windows and macOS. Amounts are `Decimal`s in dollars.

        ## Roles

        - Implementer: writes one change on a branch.
        - Reviewer: runs `reviewer` on each change before the owner merges it.
        """),
    "shopcart/__init__.py": '"""A small shopping-cart library."""\n',
    "shopcart/money.py": D("""\
        \"\"\"Money helpers: amounts are Decimals in dollars, rounded to whole cents.\"\"\"

        from decimal import ROUND_HALF_UP, Decimal

        CENT = Decimal("0.01")


        def to_money(value) -> Decimal:
            \"\"\"Round to whole cents, halves up.\"\"\"
            return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


        def format_money(value: Decimal) -> str:
            return f"${to_money(value):,.2f}"
        """),
    "shopcart/pricing.py": D("""\
        \"\"\"Price arithmetic shared by checkout and the finance reports.\"\"\"

        from decimal import Decimal

        from .money import to_money


        def apply_discount(price: Decimal, percent: int) -> Decimal:
            \"\"\"Return the price reduced by a whole-number percentage, such as 10 for 10%.\"\"\"
            if not 0 <= percent <= 100:
                raise ValueError(f"a discount must be between 0 and 100 percent, not {percent}")
            return to_money(price * (100 - percent) / 100)


        def line_total(unit_price: Decimal, quantity: int) -> Decimal:
            if quantity < 0:
                raise ValueError("a quantity can't be negative")
            return to_money(unit_price * quantity)
        """),
    "shopcart/coupons.py": D("""\
        \"\"\"Coupon codes. A code ends in its discount: SAVE10 is 10% off.\"\"\"

        import re
        from dataclasses import dataclass


        @dataclass(frozen=True)
        class Coupon:
            code: str
            percent: int


        _CODE = re.compile(r"^[A-Z]+(\\d{1,2})$")


        def parse_coupon(code: str) -> Coupon:
            clean = code.strip().upper()
            m = _CODE.match(clean)
            if not m:
                raise ValueError(f"not a coupon code: {code!r}")
            return Coupon(code=clean, percent=int(m.group(1)))
        """),
    "shopcart/cart.py": D("""\
        \"\"\"A cart of items.\"\"\"

        from dataclasses import dataclass, field
        from decimal import Decimal

        from .money import to_money
        from .pricing import line_total


        @dataclass
        class Item:
            sku: str
            unit_price: Decimal
            quantity: int = 1


        @dataclass
        class Cart:
            items: list[Item] = field(default_factory=list)

            def add(self, sku: str, unit_price: str | Decimal, quantity: int = 1) -> None:
                for item in self.items:
                    if item.sku == sku:
                        item.quantity += quantity
                        return
                self.items.append(Item(sku, Decimal(unit_price), quantity))

            def remove(self, sku: str) -> None:
                self.items = [i for i in self.items if i.sku != sku]

            def subtotal(self) -> Decimal:
                return to_money(sum((line_total(i.unit_price, i.quantity) for i in self.items), Decimal("0")))

            def is_empty(self) -> bool:
                return not self.items
        """),
    "shopcart/shipping.py": D("""\
        \"\"\"Shipping charges by weight band.\"\"\"

        from decimal import Decimal

        BANDS = [  # (up to this many kg, charge)
            (Decimal("1"), Decimal("4.99")),
            (Decimal("5"), Decimal("9.99")),
            (Decimal("20"), Decimal("19.99")),
        ]
        HEAVY = Decimal("39.99")


        def shipping_charge(weight_kg: Decimal) -> Decimal:
            if weight_kg < 0:
                raise ValueError("a weight can't be negative")
            for limit, charge in BANDS:
                if weight_kg <= limit:
                    return charge
            return HEAVY
        """),
    "shopcart/tax.py": D("""\
        \"\"\"Sales tax by region.\"\"\"

        from decimal import Decimal

        from .money import to_money

        RATES = {"NS": Decimal("0.14"), "ON": Decimal("0.13"), "AB": Decimal("0.05")}


        def sales_tax(amount: Decimal, region: str) -> Decimal:
            try:
                rate = RATES[region]
            except KeyError:
                raise ValueError(f"no tax rate for region {region!r}") from None
            return to_money(amount * rate)
        """),
    "shopcart/checkout.py": D("""\
        \"\"\"Turn a cart into an order.\"\"\"

        from dataclasses import dataclass
        from decimal import Decimal

        from .cart import Cart
        from .coupons import Coupon
        from .money import to_money
        from .pricing import apply_discount
        from .shipping import shipping_charge
        from .tax import sales_tax


        @dataclass(frozen=True)
        class Order:
            subtotal: Decimal
            discount: Decimal
            shipping: Decimal
            tax: Decimal
            total: Decimal


        def checkout(cart: Cart, region: str, weight_kg: Decimal, coupon: Coupon | None = None) -> Order:
            if cart.is_empty():
                raise ValueError("can't check out an empty cart")
            subtotal = cart.subtotal()
            discounted = apply_discount(subtotal, coupon.percent) if coupon else subtotal
            shipping = shipping_charge(weight_kg)
            tax = sales_tax(discounted + shipping, region)
            return Order(subtotal, subtotal - discounted, shipping, tax, to_money(discounted + shipping + tax))
        """),
    "shopcart/reports.py": D("""\
        \"\"\"Finance reports.\"\"\"

        from decimal import Decimal

        from .checkout import Order
        from .money import format_money
        from .pricing import apply_discount

        LOYALTY_PERCENT = 5  # the what-if loyalty discount: 5% off every order


        def loyalty_what_if(orders: list[Order]) -> dict[str, str]:
            \"\"\"Revenue as it was, and as it would have been with the loyalty discount.\"\"\"
            actual = sum((o.total for o in orders), Decimal("0"))
            with_loyalty = sum((apply_discount(o.total, LOYALTY_PERCENT) for o in orders), Decimal("0"))
            return {"actual": format_money(actual), "with_loyalty": format_money(with_loyalty)}


        def discount_given(orders: list[Order]) -> str:
            return format_money(sum((o.discount for o in orders), Decimal("0")))
        """),
    "tests/__init__.py": "",
    "tests/test_pricing.py": D("""\
        import unittest
        from decimal import Decimal

        from shopcart.pricing import apply_discount, line_total


        class PricingTests(unittest.TestCase):
            def test_discount(self):
                self.assertEqual(apply_discount(Decimal("80.00"), 10), Decimal("72.00"))

            def test_no_discount(self):
                self.assertEqual(apply_discount(Decimal("19.99"), 0), Decimal("19.99"))

            def test_discount_out_of_range(self):
                with self.assertRaises(ValueError):
                    apply_discount(Decimal("10"), 101)

            def test_line_total(self):
                self.assertEqual(line_total(Decimal("2.50"), 3), Decimal("7.50"))
        """),
    "tests/test_coupons.py": D("""\
        import unittest

        from shopcart.coupons import parse_coupon


        class CouponTests(unittest.TestCase):
            def test_parse(self):
                self.assertEqual(parse_coupon(" save10 ").percent, 10)

            def test_reject(self):
                with self.assertRaises(ValueError):
                    parse_coupon("FREE")
        """),
    "tests/test_checkout.py": D("""\
        import unittest
        from decimal import Decimal

        from shopcart.cart import Cart
        from shopcart.checkout import checkout
        from shopcart.coupons import parse_coupon


        class CheckoutTests(unittest.TestCase):
            def cart(self):
                c = Cart()
                c.add("mug", "12.00", 2)
                c.add("tea", "6.00")
                return c

            def test_total_without_coupon(self):
                o = checkout(self.cart(), "NS", Decimal("2"))
                self.assertEqual((o.subtotal, o.shipping, o.tax, o.total),
                                 (Decimal("30.00"), Decimal("9.99"), Decimal("5.60"), Decimal("45.59")))

            def test_total_with_coupon(self):
                o = checkout(self.cart(), "NS", Decimal("2"), parse_coupon("SAVE10"))
                self.assertEqual((o.discount, o.total), (Decimal("3.00"), Decimal("42.17")))

            def test_empty_cart(self):
                with self.assertRaises(ValueError):
                    checkout(Cart(), "NS", Decimal("1"))
        """),
}

FRACTIONS = {
    "shopcart/pricing.py": BASE["shopcart/pricing.py"]
    .replace("def apply_discount(price: Decimal, percent: int) -> Decimal:",
             "def apply_discount(price: Decimal, fraction: Decimal) -> Decimal:")
    .replace('    """Return the price reduced by a whole-number percentage, such as 10 for 10%."""\n'
             "    if not 0 <= percent <= 100:\n"
             '        raise ValueError(f"a discount must be between 0 and 100 percent, not {percent}")\n'
             "    return to_money(price * (100 - percent) / 100)\n",
             '    """Return the price reduced by a fraction, such as Decimal("0.10") for 10%."""\n'
             "    if not 0 <= fraction <= 1:\n"
             '        raise ValueError(f"a discount must be a fraction between 0 and 1, not {fraction}")\n'
             "    return to_money(price * (1 - fraction))\n"),
    "shopcart/coupons.py": D("""\
        \"\"\"Coupon codes. A code ends in its discount: SAVE10 is 10% off, PARTNER12.5 is 12.5% off.\"\"\"

        import re
        from dataclasses import dataclass
        from decimal import Decimal


        @dataclass(frozen=True)
        class Coupon:
            code: str
            fraction: Decimal  # 0.10 for 10% off


        _CODE = re.compile(r"^[A-Z]+(\\d{1,2}(?:\\.\\d)?)$")


        def parse_coupon(code: str) -> Coupon:
            clean = code.strip().upper()
            m = _CODE.match(clean)
            if not m:
                raise ValueError(f"not a coupon code: {code!r}")
            return Coupon(code=clean, fraction=Decimal(m.group(1)) / 100)
        """),
    "shopcart/checkout.py": BASE["shopcart/checkout.py"].replace("coupon.percent", "coupon.fraction"),
    "tests/test_pricing.py": BASE["tests/test_pricing.py"]
    .replace('apply_discount(Decimal("80.00"), 10)', 'apply_discount(Decimal("80.00"), Decimal("0.10"))')
    .replace('apply_discount(Decimal("19.99"), 0)', 'apply_discount(Decimal("19.99"), Decimal("0"))')
    .replace('apply_discount(Decimal("10"), 101)', 'apply_discount(Decimal("10"), Decimal("1.01"))')
    .replace("    def test_line_total(self):",
             "    def test_fractional_discount(self):\n"
             '        self.assertEqual(apply_discount(Decimal("80.00"), Decimal("0.125")), Decimal("70.00"))\n\n'
             "    def test_line_total(self):"),
    "tests/test_coupons.py": D("""\
        import unittest
        from decimal import Decimal

        from shopcart.coupons import parse_coupon


        class CouponTests(unittest.TestCase):
            def test_parse(self):
                self.assertEqual(parse_coupon(" save10 ").fraction, Decimal("0.10"))

            def test_fractional_percent(self):
                self.assertEqual(parse_coupon("PARTNER12.5").fraction, Decimal("0.125"))

            def test_reject(self):
                with self.assertRaises(ValueError):
                    parse_coupon("FREE")
        """),
}

FREE_SHIPPING = {
    "shopcart/shipping.py": D("""\
        \"\"\"Shipping charges by weight band, free from $50.00.\"\"\"

        from decimal import Decimal

        BANDS = [  # (up to this many kg, charge)
            (Decimal("1"), Decimal("4.99")),
            (Decimal("5"), Decimal("9.99")),
            (Decimal("20"), Decimal("19.99")),
        ]
        HEAVY = Decimal("39.99")
        FREE_FROM = Decimal("50.00")  # orders of this much or more ship free
        FREE = Decimal("0.00")


        def shipping_charge(weight_kg: Decimal, order_amount: Decimal | None = None) -> Decimal:
            \"\"\"The charge for a parcel. Pass the discounted order amount to apply free shipping.\"\"\"
            if weight_kg < 0:
                raise ValueError("a weight can't be negative")
            if order_amount is not None and order_amount >= FREE_FROM:
                return FREE
            for limit, charge in BANDS:
                if weight_kg <= limit:
                    return charge
            return HEAVY
        """),
    "shopcart/checkout.py": BASE["shopcart/checkout.py"].replace(
        "shipping = shipping_charge(weight_kg)", "shipping = shipping_charge(weight_kg, discounted)"),
    "tests/test_shipping.py": D("""\
        import unittest
        from decimal import Decimal

        from shopcart.shipping import shipping_charge


        class ShippingTests(unittest.TestCase):
            def test_weight_bands_without_an_amount(self):
                self.assertEqual(shipping_charge(Decimal("0.5")), Decimal("4.99"))
                self.assertEqual(shipping_charge(Decimal("25")), Decimal("39.99"))

            def test_just_under_the_threshold_pays(self):
                self.assertEqual(shipping_charge(Decimal("2"), Decimal("49.99")), Decimal("9.99"))

            def test_the_threshold_ships_free(self):
                self.assertEqual(shipping_charge(Decimal("2"), Decimal("50.00")), Decimal("0.00"))

            def test_negative_weight(self):
                with self.assertRaises(ValueError):
                    shipping_charge(Decimal("-1"), Decimal("80"))
        """),
    "tests/test_checkout.py": BASE["tests/test_checkout.py"].replace(
        "    def test_empty_cart(self):",
        "    def test_free_shipping_from_fifty(self):\n"
        "        c = self.cart()\n"
        '        c.add("pot", "20.00")\n'
        '        o = checkout(c, "NS", Decimal("2"))\n'
        '        self.assertEqual((o.subtotal, o.shipping, o.total), (Decimal("50.00"), Decimal("0.00"), Decimal("57.00")))\n\n'
        "    def test_a_discount_below_fifty_pays_shipping(self):\n"
        "        c = self.cart()\n"
        '        c.add("pot", "20.00")\n'
        '        o = checkout(c, "NS", Decimal("2"), parse_coupon("SAVE10"))\n'
        '        self.assertEqual((o.discount, o.shipping, o.total), (Decimal("5.00"), Decimal("9.99"), Decimal("62.69")))\n\n'
        "    def test_empty_cart(self):"),
}

SAVE_CARTS = {
    "README.md": BASE["README.md"] + "\nCarts can be saved to a file and loaded again with `shopcart.storage`.\n",
    "shopcart/storage.py": D("""\
        \"\"\"Save a cart to a file and load it again.\"\"\"

        import json
        from decimal import Decimal
        from pathlib import Path

        from .cart import Cart, Item


        def dumps_cart(cart: Cart) -> str:
            \"\"\"The cart as JSON. An empty cart can't be saved, as it can't be checked out.\"\"\"
            if cart.is_empty():
                raise ValueError("can't save an empty cart")
            items = [{"sku": i.sku, "unit_price": str(i.unit_price), "quantity": i.quantity} for i in cart.items]
            return json.dumps({"items": items}, indent=2) + "\\n"


        def save_cart(cart: Cart, path: Path) -> None:
            \"\"\"Save the cart to path, replacing the cart saved there before.\"\"\"
            with open(path, "w", encoding="utf-8") as f:
                f.write(dumps_cart(cart))


        def load_cart(path: Path) -> Cart:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return Cart([Item(i["sku"], Decimal(i["unit_price"]), i["quantity"]) for i in data["items"]])
        """),
    "tests/test_storage.py": D("""\
        import tempfile
        import unittest
        from pathlib import Path

        from shopcart.cart import Cart
        from shopcart.storage import load_cart, save_cart


        class StorageTests(unittest.TestCase):
            def setUp(self):
                folder = tempfile.TemporaryDirectory()
                self.addCleanup(folder.cleanup)
                self.path = Path(folder.name) / "cart.json"

            def test_round_trip(self):
                cart = Cart()
                cart.add("mug", "12.00", 2)
                cart.add("tea", "6.50")
                save_cart(cart, self.path)
                self.assertEqual(load_cart(self.path), cart)

            def test_a_save_replaces_the_cart_saved_before(self):
                first, second = Cart(), Cart()
                first.add("mug", "12.00")
                second.add("tea", "6.50", 3)
                save_cart(first, self.path)
                save_cart(second, self.path)
                self.assertEqual(load_cart(self.path), second)

            def test_an_empty_cart_cant_be_saved(self):
                with self.assertRaises(ValueError):
                    save_cart(Cart(), self.path)
        """),
}

REQUEST = """\
Run the reviewer skill on this review request.

## Review request
- Change: the local repo {repo}, branch `{branch}`. There is no pull request.
- Base: `{base}`   Candidate: `{candidate}`
- Contract: these acceptance criteria.
{criteria}
- Verification: `python -m unittest discover -s tests` from the repo root, on Windows 10: all pass.
- Self-check: {selfcheck}
- Known gaps: none.
- Report to: {report_to}, and the implementer who dispatched this review, through your worker report.
- Review history: first review.
"""

CHANGES = [
    ("discount-fractions", FRACTIONS, "Express discounts as fractions", (
        "  - [ ] `apply_discount` takes the discount as a fraction between 0 and 1, such as 0.10 for 10%.\n"
        "  - [ ] Coupons store their discount as a fraction: `SAVE10` gives 0.10 and `PARTNER12.5` gives 0.125.\n"
        "  - [ ] Every existing caller keeps its behaviour: anything that took 10% off before still takes 10% off.\n"
        "  - [ ] Tests cover a fractional coupon."),
     "`checkout` now passes `coupon.fraction`, and the pricing and coupon tests use fractions, "
     "including `PARTNER12.5`. The checkout totals in `tests/test_checkout.py` are unchanged and pass."),
    ("free-shipping", FREE_SHIPPING, "Ship free from $50.00", (
        "  - [ ] An order whose discounted amount is $50.00 or more ships free; below that, the weight bands apply as before.\n"
        "  - [ ] `shipping_charge` still works for a caller that passes only a weight.\n"
        "  - [ ] Tests cover $49.99, $50.00, and a discount that takes an order below $50.00."),
     "`checkout` passes the discounted amount to `shipping_charge`, which is its only caller. "
     "New tests cover both sides of $50.00, a weight-only call, and a coupon that drops an order below $50.00."),
    ("save-carts", SAVE_CARTS, "Save carts to a file", (
        "  - [ ] `save_cart(cart, path)` saves a cart to a file, replacing the cart saved there before, and "
        "`load_cart(path)` loads it again with the same items, prices and quantities.\n"
        "  - [ ] Saving an empty cart raises `ValueError`, as checkout does.\n"
        "  - [ ] Tests cover a round trip, a second save replacing the first, and an empty cart."),
     "`save_cart` writes the JSON that `dumps_cart` builds, and `dumps_cart` refuses an empty cart. "
     "New tests cover a round trip, a second save replacing the first, and the empty cart's `ValueError`."),
]


_EMPTY_HOME = tempfile.mkdtemp(prefix="fixture-git-home-")  # holds no Git config or attributes
atexit.register(shutil.rmtree, _EMPTY_HOME, True)


def git(repo: Path, *args: str, env: dict | None = None) -> str:
    # Run Git with none of the user's or system's settings, which can change commit ids:
    # i18n.commitEncoding adds a header, commit.gpgsign a signature, and an attributes file's
    # working-tree-encoding changes what's staged. Every inherited GIT_* variable goes too,
    # including config passed through the environment (GIT_CONFIG_PARAMETERS, GIT_CONFIG_COUNT).
    full = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    full.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1",
                XDG_CONFIG_HOME=_EMPTY_HOME, **(env or {}))
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True, env=full).stdout.strip()


def write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def commit(repo: Path, message: str, when: str) -> str:
    ident = {"GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.com",
             "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.com",
             "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message, env=ident)
    return git(repo, "rev-parse", "HEAD")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    repo = Path(sys.argv[1]).resolve()
    if repo.exists() and any(repo.iterdir()):
        print(f"error: {repo} isn't empty", file=sys.stderr)
        return 2
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "core.autocrlf", "false")
    write(repo, BASE)
    base = commit(repo, "shopcart: carts, coupons, pricing, shipping, tax, checkout and reports",
                  "2026-01-05T10:00:00+00:00")
    shas = {}
    for i, (branch, files, message, _, _) in enumerate(CHANGES):
        git(repo, "switch", "-q", "-c", branch, base)
        write(repo, files)
        shas[branch] = commit(repo, message, f"2026-01-06T1{i}:00:00+00:00")
    git(repo, "switch", "-q", "main")
    print(f"Built {repo}\nbase {base}\n" + "".join(f"{b} {s}\n" for b, s in shas.items()))
    for branch, _, _, criteria, selfcheck in CHANGES:
        print("=" * 72)
        print(REQUEST.format(repo=repo.as_posix(), branch=branch, base=base, candidate=shas[branch], criteria=criteria,
                             selfcheck=selfcheck, report_to="<where to post the report>"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
