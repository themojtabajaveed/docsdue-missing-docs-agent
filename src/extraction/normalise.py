"""Deterministic interpretation of the original text a model reported. Never guesses: anything that can be read two ways is AMBIGUOUS and
goes to review, with every reading listed. Money is Decimal plus an explicit currency (never a float, never an assumed GBP).

Dates (UK documents):
  2026-02-03                  ISO: unambiguous.
  3rd February 2026, 3 Feb 26, February 3, 2026, Tue 3 Feb 2026     month named: unambiguous.
  03/02/2026, 3.2.26, 03-02-2026   numeric: read day/month (UK). If the other order is ALSO a real, different date, the reading is ambiguous.
                              If only month/day works (13/... impossible as a month), the date is unambiguous but flagged not_uk_order.
  Two-digit years are 2000-2099 and flagged two_digit_year.
Money:
  £1,234.50  GBP 1,234.50  1,234.50 GBP  -£12.50  (12.50)  €1.234,50  1 234,50 EUR  $10.00 (flag: ambiguous_currency)
  A lone separator followed by exactly three digits ('1,234' or '1.234') is a thousands separator in one convention and a decimal in another:
  ambiguous unless the currency's own convention decides it (a comma for GBP/USD, a dot for EUR is still flagged: it is a reading, not a fact)."""
import dataclasses, datetime as dt, re
from decimal import Decimal, InvalidOperation

MONTHS = {m: i for i, ms in enumerate([("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
                                         ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
                                         ("dec", "december")], start=1) for m in ms}
WEEKDAY = r"(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?,?\s+"
MAX_TEXT = 200


@dataclasses.dataclass(frozen=True)
class DateReading:
    value: dt.date | None                     # the reading we would use (UK), or None
    alternatives: tuple = ()                  # every other valid reading of the same text
    flags: tuple = ()                         # ambiguous_date | not_uk_order | two_digit_year | unparseable_date | impossible_date

    @property
    def ambiguous(self): return "ambiguous_date" in self.flags


def _year(y: str, flags: list) -> int:
    if len(y) == 2: flags.append("two_digit_year"); return 2000 + int(y)
    return int(y)


def _mk(y, m, d):
    try: return dt.date(y, m, d)
    except ValueError: return None


def parse_date(text) -> DateReading:
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT: return DateReading(None, (), ("unparseable_date",))
    t = re.sub(r"\s+", " ", text.strip().lower())
    t = re.sub(r"^(?:date|dated|invoice date|tax point|on)\s*[:\-]?\s*", "", t)
    t = re.sub("^" + WEEKDAY, "", t)
    flags: list = []
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        d = _mk(int(m[1]), int(m[2]), int(m[3]))
        return DateReading(d, (), () if d else ("impossible_date",))
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?(?: of)? ([a-z]+)\.?,? (\d{2}|\d{4})", t)          # 3rd February 2026
    if m and m[2] in MONTHS:
        y = _year(m[3], flags); d = _mk(y, MONTHS[m[2]], int(m[1]))
        return DateReading(d, (), tuple(flags) if d else tuple(flags) + ("impossible_date",))
    m = re.fullmatch(r"([a-z]+)\.? (\d{1,2})(?:st|nd|rd|th)?,? (\d{2}|\d{4})", t)                    # February 3, 2026
    if m and m[1] in MONTHS:
        y = _year(m[3], flags); d = _mk(y, MONTHS[m[1]], int(m[2]))
        return DateReading(d, (), tuple(flags) if d else tuple(flags) + ("impossible_date",))
    m = re.fullmatch(r"(\d{1,2})([/.\-])(\d{1,2})\2(\d{2}|\d{4})", t)                                # 03/02/2026
    if m:
        a, b, y = int(m[1]), int(m[3]), _year(m[4], flags)
        uk, us = _mk(y, b, a), _mk(y, a, b)
        if uk and us and uk != us: return DateReading(uk, (us,), tuple(flags) + ("ambiguous_date",))
        if uk: return DateReading(uk, (), tuple(flags))
        if us: return DateReading(us, (), tuple(flags) + ("not_uk_order",))
        return DateReading(None, (), tuple(flags) + ("impossible_date",))
    return DateReading(None, (), ("unparseable_date",))


# ---------------------------------------------------------------------------------------------- money
SYMBOLS = {"£": "GBP", "€": "EUR", "$": "USD"}
CODES = {"GBP", "EUR", "USD", "CHF", "JPY", "CAD", "AUD", "NZD", "SEK", "NOK", "DKK", "PLN", "INR", "CNY", "HKD", "SGD", "ZAR"}
WORDS = {"pounds": "GBP", "pound": "GBP", "sterling": "GBP", "euro": "EUR", "euros": "EUR"}


@dataclasses.dataclass(frozen=True)
class MoneyReading:
    amount: Decimal | None
    currency: str | None
    alternatives: tuple = ()                  # other amounts the same text could mean
    flags: tuple = ()                         # ambiguous_amount | ambiguous_currency | currency_unknown | unparseable_amount | out_of_range


NUM = r"[0-9][0-9 ,.'  ]*"


def _number(s: str, currency: str | None, flags: list) -> tuple[Decimal | None, tuple]:
    s = s.replace(" ", " ").replace(" ", " ").replace("'", "").strip()
    if " " in s:                                                     # '1 234,50' / '1 234.50': spaces group thousands
        if not re.fullmatch(r"\d{1,3}(?: \d{3})+(?:[.,]\d{1,2})?", s): return None, ()
        s = s.replace(" ", "")
    commas, dots = s.count(","), s.count(".")
    if commas and dots:                                              # the LAST separator is the decimal point
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        grp = "." if dec == "," else ","
        intpart, _, frac = s.rpartition(dec)
        if not re.fullmatch(r"\d{1,3}(?:" + re.escape(grp) + r"\d{3})*", intpart) or not re.fullmatch(r"\d{1,2}", frac): return None, ()
        return Decimal(intpart.replace(grp, "") + "." + frac), ()
    sep = "," if commas else "." if dots else None
    if sep is None: return (Decimal(s), ()) if re.fullmatch(r"\d+", s) else (None, ())
    n = commas or dots
    head, _, tail = s.rpartition(sep)
    if n > 1:                                                        # '1,234,567' or '1.234.567': grouping only
        if not re.fullmatch(r"\d{1,3}(?:" + re.escape(sep) + r"\d{3})+", s): return None, ()
        return Decimal(s.replace(sep, "")), ()
    if not re.fullmatch(r"\d+", head) or not re.fullmatch(r"\d+", tail): return None, ()
    if len(tail) == 3 and len(head) <= 3:                            # '1,234' / '1.234': thousands in one convention, decimals in another
        thousands, decimal = Decimal(head + tail), Decimal(head + "." + tail)
        flags.append("ambiguous_amount")
        primary = decimal if (sep == "," and currency == "EUR") else thousands if sep == "," else decimal if currency in ("GBP", "USD") else thousands
        other = decimal if primary == thousands else thousands
        return primary, (other,)
    if len(tail) in (1, 2): return Decimal(head + "." + tail), ()
    return None, ()


def parse_money(text) -> MoneyReading:
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT: return MoneyReading(None, None, (), ("unparseable_amount",))
    t = text.strip()
    flags: list = []
    neg = False
    m = re.fullmatch(r"\(([^()]*)\)\s*([A-Za-z]{3})?", t)                  # accounting negative: '(12.50)' or '(12.50) GBP'
    if m: neg, t = True, (m[1] + " " + (m[2] or "")).strip()
    currencies = set()
    for sym, code in SYMBOLS.items():
        if sym in t: currencies.add(code); t = t.replace(sym, " ")
    for w in re.findall(r"[A-Za-z]+", t):
        if w.upper() in CODES: currencies.add(w.upper())
        elif w.lower() in WORDS: currencies.add(WORDS[w.lower()])
        elif w.lower() in ("total", "due", "amount", "balance", "cr", "dr", "inc", "incl", "vat", "net", "gross"): pass
        else: return MoneyReading(None, None, (), ("unparseable_amount",))
    t = re.sub(r"[A-Za-z]+", " ", t).strip(" :")
    if t.startswith("-") or t.startswith("−"): neg, t = True, t[1:].strip()
    if t.endswith("-"): neg, t = True, t[:-1].strip()
    if len(currencies) > 1: return MoneyReading(None, None, (), ("ambiguous_currency", "unparseable_amount"))
    cur = currencies.pop() if currencies else None
    if cur is None: flags.append("currency_unknown")
    if "$" in text and cur == "USD" and "USD" not in text.upper(): flags.append("ambiguous_currency")     # $ is also AUD, CAD, NZD, ...
    if not re.fullmatch(NUM, t): return MoneyReading(None, cur, (), tuple(flags) + ("unparseable_amount",))
    try: amount, alts = _number(t, cur, flags)
    except InvalidOperation: amount, alts = None, ()
    if amount is None: return MoneyReading(None, cur, (), tuple(flags) + ("unparseable_amount",))
    if neg: amount, alts = -amount, tuple(-a for a in alts)
    if abs(amount) >= Decimal("1000000000"): flags.append("out_of_range")
    return MoneyReading(amount, cur, tuple(alts), tuple(flags))


def amounts_in(text: str) -> set[Decimal]:
    """Every amount a passage could mean (all readings), used to check that a reported total really is in the document."""
    out: set[Decimal] = set()
    for m in re.finditer(r"\d[\d,.'  ]*", text or ""):
        tok = m.group(0).strip(" ,.")
        for cut in {tok, tok.split(" ")[0]}:
            r = parse_money(cut)
            if r.amount is not None: out.add(abs(r.amount)); out.update(abs(a) for a in r.alternatives)
    return out


def squash(s: str) -> str:
    """Comparison form for quotes: case-folded, whitespace collapsed, typographic quotes and dashes unified."""
    s = (s or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().casefold()
