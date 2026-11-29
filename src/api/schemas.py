"""Request bodies. Strict: unknown fields are rejected, text is trimmed, control characters and oversized values are refused before any SQL runs."""
import datetime as dt, re, unicodedata, uuid
from typing import Literal
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, field_validator, model_validator

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s]{2,}$")


def clean_text(v: str, field: str, max_len: int) -> str:
    v = v.strip()
    if not v: raise ValueError(f"{field} must not be empty")
    if len(v) > max_len: raise ValueError(f"{field} is longer than {max_len} characters")
    if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in v): raise ValueError(f"{field} contains control or invisible formatting characters")
    return v


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClientCreate(_Strict):
    name: str
    reference: str | None = None
    contact_email: str | None = None

    @field_validator("name")
    @classmethod
    def _n(cls, v): return clean_text(v, "name", 200)

    @field_validator("reference")
    @classmethod
    def _r(cls, v): return None if v is None else clean_text(v, "reference", 50)

    @field_validator("contact_email")
    @classmethod
    def _e(cls, v):
        if v is None: return None
        v = clean_text(v, "contact_email", 254)
        if not _EMAIL.match(v): raise ValueError("contact_email is not a valid address")
        return v


class ClientPatch(ClientCreate):
    name: str | None = None

    @model_validator(mode="after")
    def _nonempty(self):
        if not self.model_fields_set: raise ValueError("no fields to update")
        if "name" in self.model_fields_set and self.name is None: raise ValueError("name cannot be null")
        return self

    @field_validator("name")
    @classmethod
    def _n(cls, v): return None if v is None else clean_text(v, "name", 200)


class JobCreate(_Strict):
    client_id: uuid.UUID
    title: str
    period_start: dt.date
    period_end: dt.date
    status: Literal["draft", "open", "closed"] = "draft"

    @field_validator("title")
    @classmethod
    def _t(cls, v): return clean_text(v, "title", 200)

    @model_validator(mode="after")
    def _p(self):
        if self.period_end < self.period_start: raise ValueError("period_end is before period_start")
        return self


class JobPatch(_Strict):
    title: str | None = None
    period_start: dt.date | None = None
    period_end: dt.date | None = None
    status: Literal["draft", "open", "closed"] | None = None

    @field_validator("title")
    @classmethod
    def _t(cls, v): return None if v is None else clean_text(v, "title", 200)

    @model_validator(mode="after")
    def _p(self):
        if not self.model_fields_set: raise ValueError("no fields to update")
        for f in self.model_fields_set:
            if getattr(self, f) is None: raise ValueError(f"{f} cannot be null")
        if self.period_start and self.period_end and self.period_end < self.period_start: raise ValueError("period_end is before period_start")
        return self


class LinkCreate(_Strict):
    expires_in_days: int = 14                   # founder decision: 14 by default, at most 30
    max_files: int | None = None                # default: the job's remaining capacity (at most 20)
    access_code: bool = False                   # optional code sent separately; 5 wrong tries lock the link

    @field_validator("expires_in_days")
    @classmethod
    def _d(cls, v):
        if not 1 <= v <= 30: raise ValueError("expires_in_days must be between 1 and 30")
        return v

    @field_validator("max_files")
    @classmethod
    def _m(cls, v):
        if v is not None and not 1 <= v <= 20: raise ValueError("max_files must be between 1 and 20")
        return v


# ---------------------------------------------------------------- extraction review and policy (M4)
FIELD_NAMES = Literal["document_date", "total", "counterparty", "addressed_to", "period_start", "period_end"]


class ReviewChange(_Strict):
    field: FIELD_NAMES
    action: Literal["confirm", "correct", "clear"]
    date: dt.date | None = None
    amount: str | None = None
    currency: str | None = None
    text: str | None = None

    @field_validator("amount")
    @classmethod
    def _a(cls, v):
        if v is not None and not re.fullmatch(r"-?\d{1,13}(\.\d{1,4})?", v): raise ValueError("amount must be a decimal number written as text, e.g. \"1234.50\"")
        return v

    @field_validator("currency")
    @classmethod
    def _c(cls, v):
        if v is not None and not re.fullmatch(r"[A-Z]{3}", v): raise ValueError("currency must be a three-letter code such as GBP")
        return v

    @field_validator("text")
    @classmethod
    def _t(cls, v): return None if v is None else clean_text(v, "text", 200)

    @model_validator(mode="after")
    def _shape(self):
        dates = ("document_date", "period_start", "period_end")
        if self.action == "correct":
            if self.field in dates and self.date is None: raise ValueError(f"{self.field} needs a date")
            if self.field == "total" and (self.amount is None or self.currency is None): raise ValueError("total needs amount and currency")
            if self.field in ("counterparty", "addressed_to") and self.text is None: raise ValueError(f"{self.field} needs text")
        given = [k for k in ("date", "amount", "currency", "text") if getattr(self, k) is not None]
        allowed = {"date"} if self.field in dates else {"amount", "currency"} if self.field == "total" else {"text"}
        if self.action != "correct" and given: raise ValueError(f"{self.action} takes no value")
        if not set(given) <= allowed: raise ValueError(f"{self.field} does not take {sorted(set(given) - allowed)}")
        return self


class ReviewBody(_Strict):
    version: int
    changes: list[ReviewChange]
    reason: str

    @field_validator("version")
    @classmethod
    def _v(cls, v):
        if v < 1: raise ValueError("version must be at least 1")
        return v

    @field_validator("changes")
    @classmethod
    def _ch(cls, v):
        if not 1 <= len(v) <= 6: raise ValueError("between 1 and 6 changes")
        if len({c.field for c in v}) != len(v): raise ValueError("each field once")
        return v

    @field_validator("reason")
    @classmethod
    def _r(cls, v):
        v = clean_text(v, "reason", 500)
        if len(v) < 3: raise ValueError("reason must be at least 3 characters")
        return v


class PolicyBody(_Strict):
    config_ids: list[uuid.UUID]
    max_calls_per_document: int = 3
    max_calls_per_job_day: int = 60
    max_calls_per_tenant_day: int = 300
    deadline_seconds: int = 90
    version: int | None = None              # required to change an existing policy (the version you loaded)

    @model_validator(mode="after")
    def _bounds(self):
        if not 1 <= len(self.config_ids) <= 3 or len(set(self.config_ids)) != len(self.config_ids): raise ValueError("one to three distinct configs")
        for k, lo, hi in (("max_calls_per_document", 1, 3), ("max_calls_per_job_day", 1, 60), ("max_calls_per_tenant_day", 1, 300), ("deadline_seconds", 10, 90)):
            if not lo <= getattr(self, k) <= hi: raise ValueError(f"{k} must be between {lo} and {hi}")
        return self


# ---------------------------------------------------------------- checklist (M5)
_SHA = re.compile(r"^[0-9a-f]{64}$")
_ITEM = re.compile(r"^[a-z][a-z0-9_]{1,39}(@[a-z0-9_]{1,40})?$")


def _reason(v: str) -> str:
    v = clean_text(v, "reason", 500)
    if len(v) < 3: raise ValueError("reason must be at least 3 characters")
    return v


def _version(v: str) -> str:
    if not _SHA.match(v): raise ValueError("checklist_version is the version you loaded (64 hex characters)")
    return v


class ChecklistAssign(_Strict):
    template_id: uuid.UUID
    version: int | None = None              # the checklist version counter you loaded; required to change an existing assignment


class FactBody(_Strict):
    key: str
    value: StrictBool | StrictStr | list[StrictStr] | None    # null withdraws an answer; no coercion (1 is not true)
    reason: str | None = None
    checklist_version: str

    @field_validator("key")
    @classmethod
    def _k(cls, v):
        if not re.match(r"^[a-z][a-z0-9_]{1,39}$", v): raise ValueError("key is a fact key")
        return v

    @field_validator("value")
    @classmethod
    def _val(cls, v):
        if isinstance(v, str): return clean_text(v, "value", 300)
        if isinstance(v, list):
            if not 1 <= len(v) <= 10: raise ValueError("a list answer has 1 to 10 entries")
            out = [clean_text(x, "value", 80) for x in v]
            if len({x.casefold() for x in out}) != len(out): raise ValueError("list entries must differ")
            return out
        return v

    _r = field_validator("reason")(classmethod(lambda cls, v: None if v is None else _reason(v)))
    _cv = field_validator("checklist_version")(classmethod(lambda cls, v: _version(v)))


class LinkBody(_Strict):
    item_key: str
    upload_id: uuid.UUID
    action: Literal["accept", "reject"]
    reason: str
    checklist_version: str

    @field_validator("item_key")
    @classmethod
    def _i(cls, v):
        if not _ITEM.match(v): raise ValueError("item_key is an item key")
        return v

    _r = field_validator("reason")(classmethod(lambda cls, v: _reason(v)))
    _cv = field_validator("checklist_version")(classmethod(lambda cls, v: _version(v)))


class DecisionBody(_Strict):
    item_key: str
    action: Literal["not_applicable", "waive", "confirm_set_complete", "reopen"]
    reason: str
    checklist_version: str

    @field_validator("item_key")
    @classmethod
    def _i(cls, v):
        if not _ITEM.match(v): raise ValueError("item_key is an item key")
        return v

    _r = field_validator("reason")(classmethod(lambda cls, v: _reason(v)))
    _cv = field_validator("checklist_version")(classmethod(lambda cls, v: _version(v)))


class ManualItemBody(_Strict):
    key: str                                # becomes manual_<key>
    label: str
    request: str
    severity: Literal["blocker", "warning"] = "blocker"
    reason: str
    checklist_version: str

    @field_validator("key")
    @classmethod
    def _k(cls, v):
        if not re.match(r"^[a-z0-9_]{1,32}$", v): raise ValueError("key is 1 to 32 lower-case letters, digits or _")
        return v

    @field_validator("label")
    @classmethod
    def _l(cls, v):
        v = clean_text(v, "label", 120)
        if len(v) < 3: raise ValueError("label must be at least 3 characters")
        return v

    @field_validator("request")
    @classmethod
    def _q(cls, v):
        v = clean_text(v, "request", 300)
        if len(v) < 5 or "{" in v or "}" in v: raise ValueError("request must be 5 to 300 characters, without braces")
        return v

    _r = field_validator("reason")(classmethod(lambda cls, v: _reason(v)))
    _cv = field_validator("checklist_version")(classmethod(lambda cls, v: _version(v)))


class AliasBody(_Strict):
    alias: str

    @field_validator("alias")
    @classmethod
    def _a(cls, v):
        v = clean_text(v, "alias", 200)
        if len(v) < 2: raise ValueError("alias must be at least 2 characters")
        return v


class ChecklistPolicyBody(_Strict):
    auto_accept: bool
    reason: str
    version: int | None = None              # required to change an existing policy (the version you loaded)

    _r = field_validator("reason")(classmethod(lambda cls, v: _reason(v)))


class TemplateBody(_Strict):
    content: dict
    based_on: uuid.UUID | None = None


# ---------------------------------------------------------------- drafts and approval (M6)
class DraftCreate(_Strict):
    checklist_version: str
    _cv = field_validator("checklist_version")(classmethod(lambda cls, v: _version(v)))


class DraftEdit(_Strict):
    version: int                            # the draft version you are editing (must be the latest)
    subject: str
    body: str

    @field_validator("subject")
    @classmethod
    def _s(cls, v):
        v = clean_text(v, "subject", 200)
        if len(v) < 3: raise ValueError("subject must be at least 3 characters")
        return v

    @field_validator("body")
    @classmethod
    def _b(cls, v):
        v = v.replace("\r\n", "\n").strip()
        if not 10 <= len(v) <= 10000: raise ValueError("body must be 10 to 10000 characters")
        if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") and c not in "\n\t" for c in v): raise ValueError("body contains control or invisible formatting characters")
        return v


class ApprovalBody(_Strict):
    message_sha256: str                     # the hash of the message you read (shown with the draft)
    checklist_version: str                  # the checklist version you saw

    @field_validator("message_sha256")
    @classmethod
    def _m(cls, v):
        if not _SHA.match(v): raise ValueError("message_sha256 is 64 hex characters")
        return v

    _cv = field_validator("checklist_version")(classmethod(lambda cls, v: _version(v)))


class RejectBody(_Strict):
    message_sha256: str
    reason: str

    @field_validator("message_sha256")
    @classmethod
    def _m(cls, v):
        if not _SHA.match(v): raise ValueError("message_sha256 is 64 hex characters")
        return v

    _r = field_validator("reason")(classmethod(lambda cls, v: _reason(v)))



# ---------------------------------------------------------------- send intents (M7)
class SendIntentBody(_Strict):
    message_sha256: str
    checklist_version: str

    @field_validator("message_sha256")
    @classmethod
    def _m(cls, v):
        if not _SHA.match(v): raise ValueError("message_sha256 is 64 hex characters")
        return v

    _cv = field_validator("checklist_version")(classmethod(lambda cls, v: _version(v)))


class AllowlistBody(_Strict):
    address: str
    reason: str

    @field_validator("address")
    @classmethod
    def _a(cls, v):
        v = clean_text(v, "address", 254).lower()
        if not _EMAIL.match(v): raise ValueError("address is not a valid email address")
        return v

    _r = field_validator("reason")(classmethod(lambda cls, v: _reason(v)))


class ApprovalPolicyBody(_Strict):
    four_eyes: StrictBool                    # R44: optional per practice; off (a single approver) by default
    reason: str
    version: int | None = None              # required to change an existing policy (the version you loaded)

    _r = field_validator("reason")(classmethod(lambda cls, v: _reason(v)))


class HandoffBody(_Strict):
    kind: Literal["gmail", "mailto", "text"]


class SendReportBody(_Strict):
    kind: Literal["sent_unchanged", "sent_changed", "not_sent", "not_delivered"]
    note: str | None = None                 # required for sent_changed, not_delivered and any correction

    @field_validator("note")
    @classmethod
    def _n(cls, v):
        if v is None: return v
        v = clean_text(v, "note", 500)
        if len(v) < 3: raise ValueError("note must be at least 3 characters")
        return v

    @model_validator(mode="after")
    def _needs_note(self):
        if self.kind in ("sent_changed", "not_delivered") and not self.note: raise ValueError(f"a note is required for {self.kind}")
        return self
