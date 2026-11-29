"""Client-name matching for decision 5: exact comparison after tidying, never fuzzy.

Tidying folds case, '&' to 'and', 'limited' to 'ltd', drops punctuation and collapses spaces. Nothing else: OCR damage ('5YN' for 'SYN',
'Ha1den' for 'Halden') does NOT match, so such a document goes to a person instead of being silently accepted as the client's."""
import re, unicodedata

_WORD = {"limited": "ltd", "and": "and", "&": "and", "plc": "plc", "llp": "llp"}


def tidy(name: str | None) -> str:
    if not name: return ""
    s = unicodedata.normalize("NFKC", name).casefold().replace("&", " and ")
    s = re.sub(r"[^\w\s]", " ", s)
    words = [_WORD.get(w, w) for w in s.split()]
    return " ".join(words)


def matches(value: str | None, names) -> bool:
    v = tidy(value)
    return bool(v) and any(v == tidy(n) for n in names if n)
