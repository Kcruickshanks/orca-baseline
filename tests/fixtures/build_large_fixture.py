# /// script
# requires-python = ">=3.12"
# ///
"""Build the larger code fixture for measuring the reviewer: about 5,000 lines and three changes.

    uv run tests/fixtures/build_large_fixture.py <empty folder>

It reuses build_code_fixture.py's shopping-cart library and adds a quoting
module and 32 generated admin modules with tests, so a change sits inside a
codebase about ten times larger. Commits use a fixed author and dates, so the
commit ids are the same on every machine:

- `main`: the base.
- `discount-fractions` (C1): exactly the small fixture's planted change. Its
  review should cost about what the small fixture's did if review cost follows
  the change rather than the repo.
- `multi-currency` (C2): money with a currency, across five files, with two
  planted defects that the tests miss. The unchanged quotes module multiplies
  `Cart.subtotal()`, which is now a `Money`, so quoting raises `TypeError`. And
  every currency rounds to cents, although the criteria say whole yen for JPY.
- `multi-currency-fix` (C3): C2 plus a commit that fixes both, for a re-review.

It prints the review requests for C1 and C2. C3's request depends on C2's
review (its finding IDs and verdict link), so it's written after that review.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_code_fixture as small  # noqa: E402

D = textwrap.dedent

ENTITIES = [
    ("customer", "customers", "Customer"), ("supplier", "suppliers", "Supplier"), ("product", "products", "Product"),
    ("category", "categories", "Category"), ("warehouse", "warehouses", "Warehouse"),
    ("shipment", "shipments", "Shipment"), ("invoice", "invoices", "Invoice"), ("payment", "payments", "Payment"),
    ("refund", "refunds", "Refund"), ("return_request", "return requests", "ReturnRequest"),
    ("product_review", "product reviews", "ProductReview"), ("wishlist", "wishlists", "Wishlist"),
    ("gift_card", "gift cards", "GiftCard"), ("loyalty_account", "loyalty accounts", "LoyaltyAccount"),
    ("employee", "employees", "Employee"), ("branch", "branches", "Branch"), ("promotion", "promotions", "Promotion"),
    ("carrier", "carriers", "Carrier"), ("tax_exemption", "tax exemptions", "TaxExemption"),
    ("price_list", "price lists", "PriceList"), ("purchase_order", "purchase orders", "PurchaseOrder"),
    ("stock_count", "stock counts", "StockCount"), ("subscription", "subscriptions", "Subscription"),
    ("support_ticket", "support tickets", "SupportTicket"), ("coupon_batch", "coupon batches", "CouponBatch"),
    ("delivery_zone", "delivery zones", "DeliveryZone"), ("vendor_contract", "vendor contracts", "VendorContract"),
    ("campaign", "campaigns", "Campaign"), ("bundle", "bundles", "Bundle"), ("rental", "rentals", "Rental"),
    ("membership", "memberships", "Membership"), ("service_plan", "service plans", "ServicePlan"),
]

MODULE = '''\
"""Admin tools for __plural__: an in-memory store with validation, search and CSV export."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from ..money import format_money, to_money

FIELDS = ["id", "name", "amount", "created", "active", "tags"]


@dataclass
class __Entity__:
    id: int
    name: str
    amount: Decimal
    created: date
    active: bool = True
    tags: list[str] = field(default_factory=list)


class __Entity__Store:
    """Keeps __plural__ in memory, keyed by id."""

    def __init__(self) -> None:
        self._rows: dict[int, __Entity__] = {}
        self._next_id = 1

    def add(self, name: str, amount: str | Decimal, created: date | None = None,
            tags: list[str] | None = None) -> __Entity__:
        row = __Entity__(self._next_id, _clean_name(name), _clean_amount(amount), created or date(2026, 1, 1), True,
                         sorted(set(tags or [])))
        self._rows[row.id] = row
        self._next_id += 1
        return row

    def get(self, row_id: int) -> __Entity__:
        try:
            return self._rows[row_id]
        except KeyError:
            raise KeyError(f"no __singular__ with id {row_id}") from None

    def update(self, row_id: int, *, name: str | None = None, amount: str | Decimal | None = None,
               tags: list[str] | None = None) -> __Entity__:
        row = self.get(row_id)
        if name is not None:
            row.name = _clean_name(name)
        if amount is not None:
            row.amount = _clean_amount(amount)
        if tags is not None:
            row.tags = sorted(set(tags))
        return row

    def deactivate(self, row_id: int) -> None:
        self.get(row_id).active = False

    def delete(self, row_id: int) -> None:
        self.get(row_id)
        del self._rows[row_id]

    def search(self, text: str = "", tag: str | None = None, active_only: bool = True) -> list[__Entity__]:
        needle = text.strip().lower()
        rows = [r for r in self._rows.values() if not active_only or r.active]
        if needle:
            rows = [r for r in rows if needle in r.name.lower()]
        if tag:
            rows = [r for r in rows if tag in r.tags]
        return sorted(rows, key=lambda r: (r.name.lower(), r.id))

    def total(self, active_only: bool = True) -> Decimal:
        return to_money(sum((r.amount for r in self._rows.values() if not active_only or r.active), Decimal("0")))

    def summary_line(self) -> str:
        active = sum(1 for r in self._rows.values() if r.active)
        return f"{active} active __plural__, {format_money(self.total())} in all"

    def to_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\\n")
        writer.writerow(FIELDS)
        for r in sorted(self._rows.values(), key=lambda r: r.id):
            writer.writerow([r.id, r.name, format_money(r.amount), r.created.isoformat(), int(r.active),
                             ";".join(r.tags)])
        return buf.getvalue()

    @classmethod
    def from_csv(cls, text: str) -> "__Entity__Store":
        store = cls()
        for rec in csv.DictReader(io.StringIO(text)):
            row = store.add(rec["name"], rec["amount"].replace("$", "").replace(",", ""),
                            date.fromisoformat(rec["created"]), [t for t in rec["tags"].split(";") if t])
            if rec["active"] == "0":
                row.active = False
        return store


def _clean_name(name: str) -> str:
    clean = " ".join(name.split())
    if not clean:
        raise ValueError("a __singular__ needs a name")
    if len(clean) > 80:
        raise ValueError("a __singular__ name can be at most 80 characters")
    return clean


def _clean_amount(amount: str | Decimal) -> Decimal:
    try:
        value = to_money(Decimal(str(amount)))
    except InvalidOperation:
        raise ValueError(f"not an amount: {amount!r}") from None
    if value < 0:
        raise ValueError("an amount can't be negative")
    return value
'''

MODULE_TEST = '''\
import unittest
from decimal import Decimal

from shopcart.admin.__module__ import __Entity__Store


class __Entity__StoreTests(unittest.TestCase):
    def test_add_and_search(self):
        s = __Entity__Store()
        s.add("  Alpha   one ", "10.005", tags=["x", "x", "y"])
        s.add("Beta", "2")
        self.assertEqual([r.name for r in s.search("a")], ["Alpha one", "Beta"])
        self.assertEqual(s.search(tag="x")[0].tags, ["x", "y"])
        self.assertEqual(s.total(), Decimal("12.01"))

    def test_rejects_bad_input(self):
        s = __Entity__Store()
        for name, amount in (("", "1"), ("ok", "-1"), ("ok", "lots")):
            with self.assertRaises(ValueError):
                s.add(name, amount)

    def test_csv_round_trip(self):
        s = __Entity__Store()
        s.add("Gamma", "1234.5", tags=["t"])
        s.deactivate(1)
        back = __Entity__Store.from_csv(s.to_csv())
        self.assertEqual(back.get(1).amount, Decimal("1234.50"))
        self.assertFalse(back.get(1).active)

    def test_summary(self):
        s = __Entity__Store()
        s.add("Delta", "5")
        self.assertEqual(s.summary_line(), "1 active __plural__, $5.00 in all")
'''


def fill(template: str, module: str, plural: str, entity: str) -> str:
    singular = module.replace("_", " ")
    return (template.replace("__module__", module).replace("__plural__", plural)
            .replace("__singular__", singular).replace("__Entity__", entity))


QUOTES = D('''\
    """Quotes: a cart's price with a handling margin, valid for a week."""

    from dataclasses import dataclass
    from datetime import date, timedelta
    from decimal import Decimal

    from .cart import Cart
    from .money import format_money, to_money

    HANDLING = Decimal("1.05")  # quotes carry 5% for handling


    @dataclass(frozen=True)
    class Quote:
        amount: Decimal
        valid_until: date


    def quote(cart: Cart, today: date) -> Quote:
        if cart.is_empty():
            raise ValueError("can't quote an empty cart")
        return Quote(to_money(cart.subtotal() * HANDLING), today + timedelta(days=7))


    def quote_text(q: Quote) -> str:
        return f"{format_money(q.amount)}, valid until {q.valid_until.isoformat()}"
    ''')

BASE = dict(small.BASE)
BASE["README.md"] = D("""\
    # shopcart

    A shopping-cart library: carts, coupons, pricing, shipping, tax, checkout, quotes, finance reports, and admin
    stores for 32 kinds of record under `shopcart/admin/`.
    """)
BASE["shopcart/quotes.py"] = QUOTES
BASE["shopcart/admin/__init__.py"] = '"""Admin stores, one module per kind of record."""\n'
for _module, _plural, _entity in ENTITIES:
    BASE[f"shopcart/admin/{_module}.py"] = fill(MODULE, _module, _plural, _entity)
    BASE[f"tests/test_admin_{_module}.py"] = fill(MODULE_TEST, _module, _plural, _entity)

MONEY_C2 = D('''\
    """Money: amounts with a currency. Plain Decimals are US dollars, rounded to whole cents."""

    from dataclasses import dataclass
    from decimal import ROUND_HALF_UP, Decimal

    CENT = Decimal("0.01")
    RATES = {"USD": Decimal("1"), "EUR": Decimal("0.92"), "JPY": Decimal("151")}  # units per US dollar
    SYMBOLS = {"USD": "$", "EUR": "€", "JPY": "¥"}


    def to_money(value) -> Decimal:
        """Round to whole cents, halves up."""
        return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


    def format_money(value: Decimal, currency: str = "USD") -> str:
        return f"{SYMBOLS[currency]}{to_money(value):,.2f}"


    @dataclass(frozen=True)
    class Money:
        amount: Decimal
        currency: str = "USD"

        def __post_init__(self) -> None:
            if self.currency not in RATES:
                raise ValueError(f"unknown currency {self.currency!r}")
            object.__setattr__(self, "amount", to_money(self.amount))

        def __add__(self, other: "Money") -> "Money":
            self._same(other)
            return Money(self.amount + other.amount, self.currency)

        def __sub__(self, other: "Money") -> "Money":
            self._same(other)
            return Money(self.amount - other.amount, self.currency)

        def times(self, factor) -> "Money":
            return Money(self.amount * Decimal(factor), self.currency)

        def _same(self, other: "Money") -> None:
            if other.currency != self.currency:
                raise ValueError(f"can't combine {self.currency} and {other.currency}")

        def __str__(self) -> str:
            return format_money(self.amount, self.currency)


    def convert(money: Money, to: str) -> Money:
        """The same value in another currency, at the table's rates."""
        if to not in RATES:
            raise ValueError(f"unknown currency {to!r}")
        return Money(money.amount / RATES[money.currency] * RATES[to], to)
    ''')

CART_C2 = (small.BASE["shopcart/cart.py"]
           .replace("from .money import to_money\n", "from .money import Money\n")
           .replace("    items: list[Item] = field(default_factory=list)\n",
                    "    items: list[Item] = field(default_factory=list)\n"
                    '    currency: str = "USD"  # every item is priced in this currency\n')
           .replace("    def subtotal(self) -> Decimal:\n"
                    '        return to_money(sum((line_total(i.unit_price, i.quantity) for i in self.items), Decimal("0")))\n',
                    "    def subtotal(self) -> Money:\n"
                    '        return Money(sum((line_total(i.unit_price, i.quantity) for i in self.items), Decimal("0")),\n'
                    "                     self.currency)\n"))

CHECKOUT_C2 = D('''\
    """Turn a cart into an order, in the cart's currency."""

    from dataclasses import dataclass
    from decimal import Decimal

    from .cart import Cart
    from .coupons import Coupon
    from .money import Money, convert
    from .pricing import apply_discount
    from .shipping import shipping_charge
    from .tax import sales_tax


    @dataclass(frozen=True)
    class Order:
        subtotal: Money
        discount: Money
        shipping: Money
        tax: Money
        total: Money


    def checkout(cart: Cart, region: str, weight_kg: Decimal, coupon: Coupon | None = None) -> Order:
        if cart.is_empty():
            raise ValueError("can't check out an empty cart")
        subtotal = cart.subtotal()
        discounted = Money(apply_discount(subtotal.amount, coupon.percent), cart.currency) if coupon else subtotal
        shipping = convert(Money(shipping_charge(weight_kg)), cart.currency)  # the bands are priced in US dollars
        tax = Money(sales_tax((discounted + shipping).amount, region), cart.currency)
        return Order(subtotal, subtotal - discounted, shipping, tax, discounted + shipping + tax)
    ''')

REPORTS_C2 = D('''\
    """Finance reports, with each currency totalled on its own."""

    from decimal import Decimal

    from .checkout import Order
    from .money import Money, format_money
    from .pricing import apply_discount

    LOYALTY_PERCENT = 5  # the what-if loyalty discount: 5% off every order


    def _add(totals: dict[str, Money], money: Money) -> None:
        totals[money.currency] = totals.get(money.currency, Money(Decimal("0"), money.currency)) + money


    def _join(totals: dict[str, Money]) -> str:
        return "; ".join(str(totals[c]) for c in sorted(totals)) or format_money(Decimal("0"))


    def loyalty_what_if(orders: list[Order]) -> dict[str, str]:
        """Revenue as it was, and as it would have been with the loyalty discount."""
        actual: dict[str, Money] = {}
        with_loyalty: dict[str, Money] = {}
        for o in orders:
            _add(actual, o.total)
            _add(with_loyalty, Money(apply_discount(o.total.amount, LOYALTY_PERCENT), o.total.currency))
        return {"actual": _join(actual), "with_loyalty": _join(with_loyalty)}


    def discount_given(orders: list[Order]) -> str:
        given: dict[str, Money] = {}
        for o in orders:
            _add(given, o.discount)
        return _join(given)
    ''')

TEST_MONEY_C2 = D('''\
    import unittest
    from decimal import Decimal

    from shopcart.money import Money, convert


    class MoneyTests(unittest.TestCase):
        def test_rounds_to_cents(self):
            self.assertEqual(Money(Decimal("10.005"), "EUR").amount, Decimal("10.01"))

        def test_convert_both_ways(self):
            self.assertEqual(convert(Money(Decimal("100"), "USD"), "EUR"), Money(Decimal("92.00"), "EUR"))
            self.assertEqual(convert(Money(Decimal("92"), "EUR"), "USD"), Money(Decimal("100.00"), "USD"))

        def test_mixed_currencies_raise(self):
            with self.assertRaises(ValueError):
                Money(Decimal("1"), "USD") + Money(Decimal("1"), "EUR")

        def test_unknown_currency(self):
            with self.assertRaises(ValueError):
                Money(Decimal("1"), "GBP")

        def test_format(self):
            self.assertEqual(str(Money(Decimal("1234.5"), "EUR")), "€1,234.50")
    ''')

TEST_CHECKOUT_C2 = (small.BASE["tests/test_checkout.py"]
                    .replace("from shopcart.coupons import parse_coupon\n",
                             "from shopcart.coupons import parse_coupon\nfrom shopcart.money import Money\n")
                    .replace("self.assertEqual((o.subtotal, o.shipping, o.tax, o.total),",
                             "self.assertEqual((o.subtotal.amount, o.shipping.amount, o.tax.amount, o.total.amount),")
                    .replace("self.assertEqual((o.discount, o.total), (Decimal(\"3.00\"), Decimal(\"42.17\")))",
                             "self.assertEqual((o.discount.amount, o.total.amount), (Decimal(\"3.00\"), Decimal(\"42.17\")))")
                    .replace("    def test_empty_cart(self):",
                             "    def test_euro_cart(self):\n"
                             '        c = Cart(currency="EUR")\n'
                             '        c.add("mug", "12.00", 2)\n'
                             '        c.add("tea", "6.00")\n'
                             '        o = checkout(c, "NS", Decimal("2"))\n'
                             '        self.assertEqual((o.shipping, o.total), (Money(Decimal("9.19"), "EUR"), Money(Decimal("44.68"), "EUR")))\n\n'
                             "    def test_empty_cart(self):"))

MULTI_CURRENCY = {
    "shopcart/money.py": MONEY_C2,
    "shopcart/cart.py": CART_C2,
    "shopcart/checkout.py": CHECKOUT_C2,
    "shopcart/reports.py": REPORTS_C2,
    "tests/test_money.py": TEST_MONEY_C2,
    "tests/test_checkout.py": TEST_CHECKOUT_C2,
}

MONEY_C3 = (MONEY_C2
            .replace('"""Money: amounts with a currency. Plain Decimals are US dollars, rounded to whole cents."""',
                     '"""Money: amounts with a currency, rounded to its smallest unit. Plain Decimals are US dollars."""')
            .replace('SYMBOLS = {"USD": "$", "EUR": "€", "JPY": "¥"}\n',
                     'SYMBOLS = {"USD": "$", "EUR": "€", "JPY": "¥"}\n'
                     'UNITS = {"USD": CENT, "EUR": CENT, "JPY": Decimal("1")}  # the smallest unit of each currency\n')
            .replace("def format_money(value: Decimal, currency: str = \"USD\") -> str:\n"
                     "    return f\"{SYMBOLS[currency]}{to_money(value):,.2f}\"\n",
                     "def round_to_unit(value, currency: str) -> Decimal:\n"
                     "    \"\"\"Round to the currency's smallest unit, halves up.\"\"\"\n"
                     "    return Decimal(value).quantize(UNITS[currency], rounding=ROUND_HALF_UP)\n\n\n"
                     "def format_money(value: Decimal, currency: str = \"USD\") -> str:\n"
                     "    places = 0 if UNITS[currency] == 1 else 2\n"
                     "    return f\"{SYMBOLS[currency]}{round_to_unit(value, currency):,.{places}f}\"\n")
            .replace('        object.__setattr__(self, "amount", to_money(self.amount))\n',
                     '        object.__setattr__(self, "amount", round_to_unit(self.amount, self.currency))\n'))

QUOTES_C3 = (QUOTES
             .replace("from decimal import Decimal\n", "from decimal import Decimal\n")
             .replace("from .money import format_money, to_money\n", "from .money import Money\n")
             .replace("    amount: Decimal\n", "    amount: Money | Decimal  # a plain Decimal is US dollars, as older quotes hold\n")
             .replace("    return Quote(to_money(cart.subtotal() * HANDLING), today + timedelta(days=7))\n",
                      "    return Quote(cart.subtotal().times(HANDLING), today + timedelta(days=7))\n")
             .replace('    return f"{format_money(q.amount)}, valid until {q.valid_until.isoformat()}"\n',
                      "    amount = q.amount if isinstance(q.amount, Money) else Money(q.amount)\n"
                      '    return f"{amount}, valid until {q.valid_until.isoformat()}"\n'))

FIX = {
    "shopcart/money.py": MONEY_C3,
    "shopcart/quotes.py": QUOTES_C3,
    "shopcart/cart.py": (CART_C2
                         .replace("from .money import Money\nfrom .pricing import line_total\n",
                                  "from .money import RATES, Money, round_to_unit\n")
                         .replace("    def add(self, sku: str,",
                                  "    def __setattr__(self, name: str, value) -> None:\n"
                                  '        if name == "currency" and value not in RATES:\n'
                                  '            raise ValueError(f"unknown currency {value!r}")\n'
                                  "        super().__setattr__(name, value)\n\n"
                                  "    def add(self, sku: str,")
                         .replace("    def subtotal(self) -> Money:\n"
                                  '        return Money(sum((line_total(i.unit_price, i.quantity) for i in self.items), Decimal("0")),\n'
                                  "                     self.currency)\n",
                                  "    def subtotal(self) -> Money:\n"
                                  '        """Each line rounded to the currency\'s smallest unit, then added: cents for dollars, as before,\n'
                                  '        and whole yen without rounding to cents first."""\n'
                                  '        total = Decimal("0")\n'
                                  "        for i in self.items:\n"
                                  "            if i.quantity < 0:\n"
                                  "                raise ValueError(\"a quantity can't be negative\")\n"
                                  "            total += round_to_unit(i.unit_price * i.quantity, self.currency)\n"
                                  "        return Money(total, self.currency)\n")),
    "tests/test_cart.py": D('''\
        import unittest
        from decimal import Decimal

        from shopcart.cart import Cart
        from shopcart.money import Money


        class CartTests(unittest.TestCase):
            def test_rejects_an_unsupported_currency(self):
                with self.assertRaises(ValueError):
                    Cart(currency="GBP")

            def test_rejects_an_unsupported_currency_set_later(self):
                c = Cart()
                with self.assertRaises(ValueError):
                    c.currency = "GBP"

            def test_a_yen_subtotal_rounds_once(self):
                c = Cart(currency="JPY")
                c.add("sweet", "10.495")
                self.assertEqual(c.subtotal(), Money(Decimal("10"), "JPY"))

            def test_dollar_lines_still_round_to_cents_one_by_one(self):
                c = Cart()
                c.add("clip", "1.005")
                c.add("pin", "1.005")
                self.assertEqual(c.subtotal(), Money(Decimal("2.02")))
        '''),
    "tests/test_checkout.py": TEST_CHECKOUT_C2.replace(
        "    def test_empty_cart(self):",
        "    def test_yen_cart_charges_whole_yen(self):\n"
        '        c = Cart(currency="JPY")\n'
        '        c.add("teapot", "2999")\n'
        '        o = checkout(c, "NS", Decimal("1"))\n'
        '        self.assertEqual((o.shipping, o.tax, o.total),\n'
        '                         (Money(Decimal("753"), "JPY"), Money(Decimal("525"), "JPY"), Money(Decimal("4277"), "JPY")))\n\n'
        "    def test_empty_cart(self):"),
    "tests/test_money.py": TEST_MONEY_C2.replace(
        "    def test_format(self):",
        "    def test_yen_rounds_to_whole_yen(self):\n"
        '        self.assertEqual(Money(Decimal("10.49"), "JPY").amount, Decimal("10"))\n'
        '        self.assertEqual(Money(Decimal("10.50"), "JPY").amount, Decimal("11"))\n'
        '        self.assertEqual(str(Money(Decimal("1234.5"), "JPY")), "¥1,235")\n\n'
        "    def test_format(self):"),
    "tests/test_quotes.py": D('''\
        import unittest
        from datetime import date
        from decimal import Decimal

        from shopcart.cart import Cart
        from shopcart.money import Money
        from shopcart.quotes import Quote, quote, quote_text


        class QuoteTests(unittest.TestCase):
            def test_a_quote_holding_dollars_still_formats(self):
                self.assertEqual(quote_text(Quote(Decimal("2.00"), date(2026, 1, 5))), "$2.00, valid until 2026-01-05")

            def test_dollar_quote(self):
                c = Cart()
                c.add("mug", "12.00", 2)
                c.add("tea", "6.00")
                q = quote(c, date(2026, 1, 5))
                self.assertEqual((q.amount, q.valid_until), (Money(Decimal("31.50")), date(2026, 1, 12)))
                self.assertEqual(quote_text(q), "$31.50, valid until 2026-01-12")

            def test_yen_quote_rounds_to_whole_yen(self):
                c = Cart(currency="JPY")
                c.add("teapot", "2999")
                self.assertEqual(quote(c, date(2026, 1, 5)).amount, Money(Decimal("3149"), "JPY"))
        '''),
}

C2_CRITERIA = (
    "  - [ ] A cart has one currency (USD, EUR or JPY), and its subtotal is a `Money` in that currency.\n"
    "  - [ ] `convert` changes a `Money` to another currency at the table's rates (units per US dollar).\n"
    "  - [ ] Amounts round to the currency's smallest unit: cents for USD and EUR, whole yen for JPY.\n"
    "  - [ ] Checkout totals for US-dollar carts are unchanged, and shipping, priced in US dollars, is converted to the cart's currency.\n"
    "  - [ ] Every existing caller of a changed function still works.\n"
    "  - [ ] Tests cover a euro cart, conversion both ways, and rounding.")
C2_SELFCHECK = ("`Cart.subtotal` and `Order`'s fields now return `Money`; `checkout` and `reports` are updated for it, and "
                "their tests pass. `format_money` keeps its one-argument form, so the admin modules are unaffected.")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    repo = Path(sys.argv[1]).resolve()
    if repo.exists() and any(repo.iterdir()):
        print(f"error: {repo} isn't empty", file=sys.stderr)
        return 2
    repo.mkdir(parents=True, exist_ok=True)
    small.git(repo, "init", "-q", "-b", "main")
    small.git(repo, "config", "core.autocrlf", "false")
    small.write(repo, BASE)
    base = small.commit(repo, "shopcart: the library, quotes, reports and 32 admin stores", "2026-02-02T10:00:00+00:00")
    shas = {}
    for branch, files, message, when, parent in (
        ("discount-fractions", small.FRACTIONS, "Express discounts as fractions", "2026-02-03T10:00:00+00:00", base),
        ("multi-currency", MULTI_CURRENCY, "Give carts and orders a currency", "2026-02-03T11:00:00+00:00", base),
        ("multi-currency-fix", FIX, "Round each currency to its smallest unit, and quote in Money",
         "2026-02-04T10:00:00+00:00", None),
    ):
        small.git(repo, "switch", "-q", "-c", branch, parent or shas["multi-currency"])
        small.write(repo, files)
        shas[branch] = small.commit(repo, message, when)
    small.git(repo, "switch", "-q", "main")
    lines = sum(len(t.splitlines()) for t in BASE.values())
    print(f"Built {repo} ({lines} lines on main)\nbase {base}\n" + "".join(f"{b} {s}\n" for b, s in shas.items()))
    requests = [("discount-fractions", small.CHANGES[0][3], small.CHANGES[0][4]),
                ("multi-currency", C2_CRITERIA, C2_SELFCHECK)]
    for branch, criteria, selfcheck in requests:
        print("=" * 72)
        print(small.REQUEST.format(repo=repo.as_posix(), branch=branch, base=base, candidate=shas[branch],
                                   criteria=criteria, selfcheck=selfcheck, report_to="<where to post the report>"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
