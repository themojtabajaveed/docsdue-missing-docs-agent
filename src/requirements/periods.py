"""Periods and coverage, to the day. Pure functions, no I/O.

A job period is explicit (start and end dates, both inclusive) and authoritative. A template declares what SHAPE of period it expects, so a job whose
dates do not fit (a 'tax year' that does not run 6 April to 5 April) is caught before anything is counted against it. Coverage is the union of the
inclusive date ranges that accepted statements cover, intersected with the job period; gaps are the days left over, reported as ranges."""
import calendar, dataclasses, datetime as dt

D = dt.date
ONE = dt.timedelta(days=1)
PERIOD_KINDS = ("uk_tax_year", "vat_quarter", "company_period")


@dataclasses.dataclass(frozen=True)
class Range:
    start: D
    end: D                       # inclusive

    def __post_init__(self):
        if self.end < self.start: raise ValueError(f"range ends before it starts: {self.start} > {self.end}")

    @property
    def days(self) -> int: return (self.end - self.start).days + 1

    def iso(self) -> dict: return {"start": self.start.isoformat(), "end": self.end.isoformat()}


def add_months(d: D, n: int) -> D:
    """Same day n months later, clipped to the month's last day (31 Jan + 1 month = 28/29 Feb)."""
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return D(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def month_end(d: D) -> D: return D(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def period_problems(kind: str, p: Range) -> list[str]:
    """Why a job period does not have the shape its template expects (empty list = it fits). Reasons are codes the explanation layer words."""
    if kind not in PERIOD_KINDS: return [f"unknown_period_kind:{kind}"]
    if kind == "uk_tax_year":
        # the UK tax year runs 6 April to 5 April (gov.uk/self-assessment-tax-returns); nothing else is a tax year
        if (p.start.month, p.start.day) != (4, 6): return ["tax_year_must_start_6_april"]
        if p.end != D(p.start.year + 1, 4, 5): return ["tax_year_must_end_5_april_next_year"]
        return []
    if kind == "vat_quarter":
        # the usual VAT period is three whole calendar months (gov.uk/vat-returns); monthly, annual or non-standard periods exist, so a different
        # shape is allowed only with a stated reason (the job fact 'nonstandard_period_reason'), checked by the engine, not here
        if p.start.day != 1: return ["vat_quarter_starts_on_the_1st"]
        if p.end != month_end(add_months(p.start, 2)): return ["vat_quarter_is_three_whole_months"]
        return []
    # a company's accounting period: 1 day to 18 months (an accounting reference period can be extended to at most 18 months;
    # gov.uk/change-your-companys-year-end). Longer is not a valid single period.
    if p.end > add_months(p.start, 18) - ONE: return ["company_period_longer_than_18_months"]
    return []


def merge(ranges) -> list[Range]:
    """Union of inclusive ranges, sorted and merged (touching ranges merge: 1-31 Jan and 1-28 Feb make one range)."""
    out: list[Range] = []
    for r in sorted(ranges, key=lambda r: (r.start, r.end)):
        if out and r.start <= out[-1].end + ONE:
            if r.end > out[-1].end: out[-1] = Range(out[-1].start, r.end)
        else: out.append(r)
    return out


def clip(r: Range, to: Range) -> Range | None:
    s, e = max(r.start, to.start), min(r.end, to.end)
    return Range(s, e) if s <= e else None


def gaps(period: Range, covered) -> list[Range]:
    """Days of `period` not inside any range of `covered`, as merged ranges."""
    out, cur = [], period.start
    for r in merge(c for c in (clip(x, period) for x in covered) if c):
        if r.start > cur: out.append(Range(cur, r.start - ONE))
        cur = max(cur, r.end + ONE)
    if cur <= period.end: out.append(Range(cur, period.end))
    return out


def months_touched(ranges) -> list[str]:
    """YYYY-MM labels of every month any of the ranges touches (for a readable summary of gaps; the decision itself is to the day)."""
    seen = []
    for r in ranges:
        d = D(r.start.year, r.start.month, 1)
        while d <= r.end:
            lab = f"{d.year}-{d.month:02d}"
            if lab not in seen: seen.append(lab)
            d = add_months(d, 1)
    return seen


def placement(readings: list[D], period: Range) -> str:
    """Where a document date falls. `readings` are every valid reading of its text (one, or two for an ambiguous dd/mm date).
    'inside' / 'outside' only when every reading agrees; 'straddles' when the readings disagree (a person must decide); 'unknown' with none."""
    if not readings: return "unknown"
    ins = {period.start <= d <= period.end for d in readings}
    if ins == {True}: return "inside"
    if ins == {False}: return "outside"
    return "straddles"
