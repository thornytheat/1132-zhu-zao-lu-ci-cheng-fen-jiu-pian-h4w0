from dataclasses import dataclass
from hashlib import sha256
from json import dumps

DELIVERED = "已交割"
CARRY = "随炉结转"
RELEASE = "收班释放"
DROPPED = "裁决释放"
DISPOSITIONS = (CARRY, RELEASE, DROPPED, DELIVERED)


@dataclass(frozen=True, slots=True)
class Entry:
    heat: str
    disposition: str
    reserved: int
    used: int
    carried: int
    released: int
    unresolved: tuple

    def record(self) -> dict:
        return {"heat": self.heat, "disposition": self.disposition, "reserved": self.reserved,
                "used": self.used, "carried": self.carried, "released": self.released,
                "unresolved": list(self.unresolved)}

    def presentation(self) -> dict:
        return {"炉次": self.heat, "处置": self.disposition, "本班预留": self.reserved,
                "本班已用": self.used, "结转下班": self.carried, "收班释放": self.released,
                "复验可用余量": self.carried, "待验项目": list(self.unresolved)}


def _carried(line):
    return Entry(line.heat, CARRY, line.reserved, line.used, line.reserved - line.used, 0, line.unresolved)


def plan_entries(lines, next_capacity, committed=None):
    """逐炉定处置。committed 为台账已写成的炉次，原样保留不再返工。

    已交割：余量释放，炉次封账。已投料未交割：剩余额度随炉结转。
    未投料：收班释放，不占下一班名额。下一班台架装不下全部结转时，
    按距交割最近（待验最少）、已投入最多的顺序裁决保留，裁掉的释放。
    """
    committed = committed or {}
    entries = {}
    candidates = []
    for line in sorted(lines, key=lambda row: row.heat):
        kept = committed.get(line.heat)
        if kept is not None:
            entries[line.heat] = kept
        elif line.state == "可交割":
            entries[line.heat] = Entry(line.heat, DELIVERED, line.reserved, line.used, 0,
                                       line.reserved - line.used, line.unresolved)
        elif line.used == 0:
            entries[line.heat] = Entry(line.heat, RELEASE, line.reserved, line.used, 0,
                                       line.reserved, line.unresolved)
        else:
            candidates.append(line)
    room = next_capacity - sum(entry.carried for entry in entries.values())
    if sum(line.reserved - line.used for line in candidates) <= room:
        for line in candidates:
            entries[line.heat] = _carried(line)
        return entries
    ranked = sorted(candidates, key=lambda row: (len(row.unresolved), -row.used, row.heat))
    for line in ranked:
        carried = line.reserved - line.used
        if carried <= room:
            entries[line.heat] = _carried(line)
            room -= carried
        else:
            entries[line.heat] = Entry(line.heat, DROPPED, line.reserved, line.used, 0,
                                       carried, line.unresolved)
    return entries


def reconcile(entries, lines, next_capacity):
    """结转、释放、已用逐炉与本班预留对账，对不上就不出账。"""
    for line in lines:
        entry = entries.get(line.heat)
        if entry is None or entry.reserved != line.reserved or entry.used != line.used:
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if line.pending_release != line.reserved - line.used:
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if entry.disposition not in DISPOSITIONS:
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if min(entry.carried, entry.released) < 0:
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if entry.used + entry.carried + entry.released != entry.reserved:
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if entry.carried not in (0, line.reserved - line.used):
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if entry.carried > 0 and entry.disposition != CARRY:
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if entry.disposition == CARRY and (line.state == "可交割" or line.used == 0):
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if entry.disposition == DELIVERED and (line.state != "可交割" or entry.carried != 0):
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if entry.disposition in (RELEASE, DROPPED) and entry.carried != 0:
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
        if entry.disposition == DROPPED and line.used == 0:
            raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")
    if sum(entry.carried for entry in entries.values()) > next_capacity:
        raise ValueError("SHIFT_CLOSE_RECONCILE_FAILED")


def account_fingerprint(account):
    body = {key: value for key, value in account.items() if key != "fingerprint"}
    stamp = dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(stamp.encode()).hexdigest()


def build_account(entries, *, shift_key, day, next_capacity):
    rows = [entries[heat] for heat in sorted(entries)]
    carried = sum(entry.carried for entry in rows)
    account = {"shift": shift_key, "day": day, "next_day": day + 1, "next_capacity": next_capacity,
               "reserved_total": sum(entry.reserved for entry in rows),
               "used_total": sum(entry.used for entry in rows),
               "carried_total": carried,
               "released_total": sum(entry.released for entry in rows),
               "free_for_new": next_capacity - carried,
               "counts": {name: sum(entry.disposition == name for entry in rows) for name in DISPOSITIONS},
               "heats": [entry.presentation() for entry in rows]}
    account["fingerprint"] = account_fingerprint(account)
    return account
