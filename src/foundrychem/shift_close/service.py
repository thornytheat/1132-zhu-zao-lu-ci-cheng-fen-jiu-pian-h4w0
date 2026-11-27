import json
import os
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .contracts import ShiftLine, RecordError, Rejection
from .analysis import DISPOSITIONS, Entry, plan_entries, reconcile, build_account, account_fingerprint


@dataclass(frozen=True, slots=True)
class Intake:
    records: tuple[ShiftLine, ...]
    rejected: tuple[Rejection, ...]
    read_count: int

    @property
    def accepted_count(self) -> int:
        return len(self.records)

    def rejection_counts(self) -> dict[str, int]:
        return dict(sorted(Counter(item.reason for item in self.rejected).items()))

    def evidence(self) -> dict:
        return {
            "read": self.read_count,
            "accepted": self.accepted_count,
            "excluded": len(self.rejected),
            "reason_counts": self.rejection_counts(),
            "rejected": [item.evidence() for item in self.rejected],
        }


def inspect(documents: Iterable[Mapping]) -> Intake:
    accepted: list[ShiftLine] = []
    refused: list[Rejection] = []
    read_count = 0
    for read_count, document in enumerate(documents, start=1):
        try:
            entry = ShiftLine.parse(document)
        except RecordError as exc:
            raw_key = document.get('炉次') if isinstance(document, Mapping) else None
            identifier = str(raw_key)[:140] if raw_key is not None else ""
            refused.append(Rejection(read_count, identifier, exc.field, exc.reason))
        else:
            accepted.append(entry)
    return Intake(tuple(accepted), tuple(refused), read_count)


def _slug(shift_key: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in shift_key)[:64] or "shift"


def _load(path: Path) -> dict | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        ledger = json.loads(raw)
    except ValueError as exc:
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT") from exc
    if not isinstance(ledger, dict) or not isinstance(ledger.get("shift"), str):
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
    if not isinstance(ledger.get("entries", {}), dict):
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
    return ledger


def _entry_from(raw) -> Entry:
    if not isinstance(raw, Mapping):
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
    try:
        entry = Entry(heat=raw["heat"], disposition=raw["disposition"], reserved=raw["reserved"],
                      used=raw["used"], carried=raw["carried"], released=raw["released"],
                      unresolved=tuple(raw["unresolved"]))
    except (KeyError, TypeError) as exc:
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT") from exc
    amounts = (entry.reserved, entry.used, entry.carried, entry.released)
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in amounts):
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
    if entry.disposition not in DISPOSITIONS or not isinstance(entry.heat, str):
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
    if not all(isinstance(item, str) for item in entry.unresolved):
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
    return entry


def _save(path: Path, ledger: dict) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(ledger, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp, path)


def close_shift(lines, *, next_capacity, store_dir, shift_key, day) -> dict:
    """收班结账并出具下一班开工账。

    先逐炉对账再落账，对不上不出账。台账按炉次幂等：恢复重跑时已写成的
    炉次（含已交割）原样保留，只补没写成的炉次；账已出齐则直接返回原账。
    """
    if next_capacity < 0:
        raise ValueError("NEGATIVE_BATCH_ALLOWANCE")
    lines = tuple(lines)
    if len({line.heat for line in lines}) != len(lines):
        raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
    store = Path(store_dir)
    store.mkdir(parents=True, exist_ok=True)
    path = store / f"shift-close-{_slug(shift_key)}.json"
    ledger = _load(path)
    if ledger is not None and ledger.get("account") is not None:
        account = ledger["account"]
        if not isinstance(account, dict) or account_fingerprint(account) != account.get("fingerprint"):
            raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
        return account
    committed = {}
    if ledger is not None:
        if ledger["shift"] != shift_key:
            raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
        for heat, raw in ledger.get("entries", {}).items():
            entry = _entry_from(raw)
            if entry.heat != heat:
                raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
            committed[heat] = entry
    if set(committed) - {line.heat for line in lines}:
        raise ValueError("SHIFT_CLOSE_LEDGER_CONFLICT")
    entries = plan_entries(lines, next_capacity, committed)
    reconcile(entries, lines, next_capacity)
    record = {"shift": shift_key, "day": day, "next_capacity": next_capacity,
              "entries": {heat: entries[heat].record() for heat in sorted(entries)}}
    _save(path, record)
    account = build_account(entries, shift_key=shift_key, day=day, next_capacity=next_capacity)
    _save(path, {**record, "account": account})
    return _load(path)["account"]


def close_from_evidence(records, **kwargs) -> dict:
    intake = inspect(records)
    if intake.rejected:
        raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
    return close_shift(intake.records, **kwargs)
