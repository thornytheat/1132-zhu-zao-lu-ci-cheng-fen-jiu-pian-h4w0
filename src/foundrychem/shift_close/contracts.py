from collections.abc import Mapping
from dataclasses import dataclass
from unicodedata import normalize


class RecordError(ValueError):
    def __init__(self, field: str, reason: str):
        super().__init__(f"{field}:{reason}")
        self.field = field
        self.reason = reason


STATES = ("可交割", "交割挂起", "待送终检", "待核产品牌号")


def label(document: Mapping, key: str, *, max_chars: int) -> str:
    raw = document.get(key)
    if not isinstance(raw, str):
        raise RecordError(key, "TEXT_REQUIRED")
    value = normalize("NFKC", raw).strip()
    if not value or len(value) > max_chars:
        raise RecordError(key, "TEXT_LENGTH")
    if not all(ch.isprintable() for ch in value):
        raise RecordError(key, "TEXT_CONTROL")
    return value


def whole(document: Mapping, key: str, lower: int, upper: int) -> int:
    raw = document.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise RecordError(key, "INTEGER_REQUIRED")
    if raw < lower or raw > upper:
        raise RecordError(key, "NUMBER_RANGE")
    return raw


def text_list(document: Mapping, key: str, *, max_items: int = 24) -> tuple:
    raw = document.get(key)
    if not isinstance(raw, (list, tuple)):
        raise RecordError(key, "LIST_REQUIRED")
    if len(raw) > max_items:
        raise RecordError(key, "LIST_LENGTH")
    items = []
    for entry in raw:
        if not isinstance(entry, str):
            raise RecordError(key, "TEXT_REQUIRED")
        value = normalize("NFKC", entry).strip()
        if not value or len(value) > 18:
            raise RecordError(key, "TEXT_LENGTH")
        items.append(value)
    return tuple(items)


@dataclass(frozen=True, slots=True)
class ShiftLine:
    heat: str
    reserved: int
    used: int
    pending_release: int
    state: str
    required: tuple
    passed: tuple
    unresolved: tuple

    @classmethod
    def parse(cls, document: Mapping) -> "ShiftLine":
        if not isinstance(document, Mapping):
            raise RecordError("document", "OBJECT_REQUIRED")
        heat = label(document, '炉次', max_chars=34)
        reserved = whole(document, '批准台架单位', 0, 10000)
        used = whole(document, '已实用台架单位', 0, 10000)
        pending_release = whole(document, '台架待释放', 0, 10000)
        state = label(document, '交割结果', max_chars=12)
        if state not in STATES:
            raise RecordError('交割结果', "STATE_UNKNOWN")
        return cls(
            heat=heat,
            reserved=reserved,
            used=used,
            pending_release=pending_release,
            state=state,
            required=text_list(document, '应验项目'),
            passed=text_list(document, '通过项目'),
            unresolved=text_list(document, '待验项目'),
        )


@dataclass(frozen=True, slots=True)
class Rejection:
    row: int
    source: str
    field: str
    reason: str

    def evidence(self) -> dict:
        return {"row": self.row, "source": self.source, "field": self.field, "reason": self.reason}
