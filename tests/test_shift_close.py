import json

import pytest

from foundrychem.pipeline import run, close_shift
from foundrychem.shift_close import service
from foundrychem.shift_close.contracts import ShiftLine


def line(heat, reserved, used, state, required=("Mn", "Si"), passed=(), unresolved=("Mn", "Si")):
    return {"炉次": heat, "应验项目": list(required), "通过项目": list(passed), "待验项目": list(unresolved),
            "批准台架单位": reserved, "已实用台架单位": used, "台架待释放": reserved - used, "交割结果": state}


def parsed(*rows):
    intake = service.inspect(rows)
    assert not intake.rejected
    return intake.records


def ledger_path(store, key):
    return store / f"shift-close-{key}.json"


def seed_ledger(store, key, entries, next_capacity=12):
    document = {"shift": key, "day": 63, "next_capacity": next_capacity, "entries": entries}
    ledger_path(store, key).write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")


def entry(heat, disposition, reserved, used, carried, released, unresolved=()):
    return {"heat": heat, "disposition": disposition, "reserved": reserved, "used": used,
            "carried": carried, "released": released, "unresolved": list(unresolved)}


def test_charged_heat_carries_only_the_unused_remainder(tmp_path):
    lines = parsed(line("炉-1", 10, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)))
    account = service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k1", day=63)
    (row,) = account["heats"]
    assert row["处置"] == "随炉结转"
    assert row["本班预留"] == 10 and row["本班已用"] == 4
    assert row["结转下班"] == 6 and row["收班释放"] == 0
    # 复验按结转后的余量核量，本班已用掉的 4 不再重算
    assert row["复验可用余量"] == 6
    assert account["carried_total"] == 6
    assert account["free_for_new"] == 14


def test_untouched_heat_is_released_and_takes_no_next_shift_seat(tmp_path):
    lines = parsed(line("炉-2", 8, 0, "待送终检"))
    account = service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k2", day=63)
    (row,) = account["heats"]
    assert row["处置"] == "收班释放"
    assert row["结转下班"] == 0 and row["收班释放"] == 8
    assert account["carried_total"] == 0
    assert account["free_for_new"] == 20


def test_delivered_heat_releases_leftover_and_carries_nothing(tmp_path):
    lines = parsed(line("炉-3", 6, 2, "可交割", passed=("Mn", "Si"), unresolved=()))
    account = service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k3", day=63)
    (row,) = account["heats"]
    assert row["处置"] == "已交割"
    assert row["结转下班"] == 0 and row["收班释放"] == 4
    assert account["counts"]["已交割"] == 1


def test_unbalanced_books_block_the_account(tmp_path):
    bad = line("炉-4", 10, 4, "交割挂起", passed=("Mn",), unresolved=("Si",))
    bad["台架待释放"] = 5  # 与本班预留对不上：10 - 4 = 6
    intake = service.inspect([bad])
    assert not intake.rejected
    with pytest.raises(ValueError, match="SHIFT_CLOSE_RECONCILE_FAILED"):
        service.close_shift(intake.records, next_capacity=20, store_dir=tmp_path, shift_key="k4", day=63)
    assert not ledger_path(tmp_path, "k4").exists()


def test_overdrawn_heat_never_reaches_the_ledger(tmp_path):
    bad = line("炉-5", 4, 6, "交割挂起")  # 已用超过本班预留
    with pytest.raises(ValueError, match="SHIFT_CLOSE_RECONCILE_FAILED"):
        service.close_from_evidence([bad], next_capacity=20, store_dir=tmp_path, shift_key="k5", day=63)
    assert not ledger_path(tmp_path, "k5").exists()


def test_bench_shortfall_adjudicates_by_delivery_readiness(tmp_path):
    rows = [
        line("炉-远", 8, 2, "待送终检", passed=(), unresolved=("Mn", "Si")),
        line("炉-近", 6, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)),
        line("炉-中", 5, 1, "待送终检", passed=("Mn",), unresolved=("Si",)),
    ]
    account = service.close_shift(parsed(*rows), next_capacity=6, store_dir=tmp_path, shift_key="k6", day=63)
    book = {row["炉次"]: row for row in account["heats"]}
    assert book["炉-近"]["处置"] == "随炉结转" and book["炉-近"]["结转下班"] == 2
    assert book["炉-中"]["处置"] == "随炉结转" and book["炉-中"]["结转下班"] == 4
    assert book["炉-远"]["处置"] == "裁决释放" and book["炉-远"]["收班释放"] == 6
    assert account["carried_total"] == 6 <= account["next_capacity"]
    assert account["free_for_new"] == 0


def test_oversized_carryover_does_not_block_smaller_heats(tmp_path):
    rows = [
        line("炉-大", 9, 1, "交割挂起", passed=("Mn",), unresolved=("Si",)),
        line("炉-小", 4, 1, "待送终检", passed=("Mn",), unresolved=("Si",)),
    ]
    account = service.close_shift(parsed(*rows), next_capacity=5, store_dir=tmp_path, shift_key="k7", day=63)
    book = {row["炉次"]: row for row in account["heats"]}
    assert book["炉-大"]["处置"] == "裁决释放"
    assert book["炉-小"]["处置"] == "随炉结转" and book["炉-小"]["结转下班"] == 3
    assert account["carried_total"] == 3


def test_adjudication_is_order_independent(tmp_path):
    rows = [
        line("炉-A", 8, 2, "待送终检", passed=(), unresolved=("Mn", "Si")),
        line("炉-B", 6, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)),
        line("炉-C", 5, 1, "待送终检", passed=("Mn",), unresolved=("Si",)),
    ]
    forward = service.close_shift(parsed(*rows), next_capacity=6, store_dir=tmp_path / "f", shift_key="k8", day=63)
    backward = service.close_shift(parsed(*reversed(rows)), next_capacity=6, store_dir=tmp_path / "b", shift_key="k8", day=63)
    assert forward == backward


def test_interrupted_close_only_backfills_missing_heats(tmp_path):
    rows = [
        line("炉-交", 6, 6, "可交割", passed=("Mn", "Si"), unresolved=()),
        line("炉-结", 10, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)),
        line("炉-补", 5, 2, "待送终检", passed=("Mn",), unresolved=("Si",)),
    ]
    # 上次收班中断：台账只写成了两炉，结转决策是在更宽松的下班额度下登记的
    seed_ledger(tmp_path, "k9", {
        "炉-交": entry("炉-交", "已交割", 6, 6, 0, 0),
        "炉-结": entry("炉-结", "随炉结转", 10, 4, 6, 0, ("Si",)),
    })
    # 恢复重跑：下班额度收紧到 7，已写成的不返工，只补没写成的炉-补
    account = service.close_shift(parsed(*rows), next_capacity=7, store_dir=tmp_path, shift_key="k9", day=63)
    book = {row["炉次"]: row for row in account["heats"]}
    assert book["炉-结"]["处置"] == "随炉结转" and book["炉-结"]["结转下班"] == 6
    assert book["炉-交"]["处置"] == "已交割" and book["炉-交"]["本班已用"] == 6
    assert book["炉-补"]["处置"] == "裁决释放" and book["炉-补"]["收班释放"] == 3
    ledger = json.loads(ledger_path(tmp_path, "k9").read_text(encoding="utf-8"))
    assert ledger["entries"]["炉-结"]["carried"] == 6
    assert account["carried_total"] == 6 <= 7


def test_resumed_close_matches_uninterrupted_account(tmp_path):
    rows = [
        line("炉-甲", 10, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)),
        line("炉-乙", 6, 0, "待送终检"),
        line("炉-丙", 4, 4, "可交割", passed=("Mn", "Si"), unresolved=()),
    ]
    fresh = service.close_shift(parsed(*rows), next_capacity=9, store_dir=tmp_path / "fresh", shift_key="k10", day=63)
    resume_dir = tmp_path / "resume"
    first = service.close_shift(parsed(*rows), next_capacity=9, store_dir=resume_dir, shift_key="k10", day=63)
    # 模拟出账前中断：台账炉次齐全但开工账未写
    path = ledger_path(resume_dir, "k10")
    ledger = json.loads(path.read_text(encoding="utf-8"))
    ledger.pop("account")
    path.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    resumed = service.close_shift(parsed(*rows), next_capacity=9, store_dir=resume_dir, shift_key="k10", day=63)
    assert resumed == fresh == first


def test_completed_close_is_not_rewritten(tmp_path):
    lines = parsed(line("炉-1", 10, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)))
    first = service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k11", day=63)
    raw = ledger_path(tmp_path, "k11").read_bytes()
    second = service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k11", day=63)
    assert second == first
    assert ledger_path(tmp_path, "k11").read_bytes() == raw


def test_foreign_heat_in_ledger_is_a_conflict(tmp_path):
    seed_ledger(tmp_path, "k12", {"炉-外": entry("炉-外", "随炉结转", 4, 1, 3, 0)})
    lines = parsed(line("炉-本", 10, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)))
    with pytest.raises(ValueError, match="SHIFT_CLOSE_LEDGER_CONFLICT"):
        service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k12", day=63)
    assert "account" not in json.loads(ledger_path(tmp_path, "k12").read_text(encoding="utf-8"))


def test_tampered_committed_entry_fails_reconciliation(tmp_path):
    # 已写成的结转被改动：4 + 5 + 1 = 10 但结转只能是 0 或余量 6
    seed_ledger(tmp_path, "k13", {"炉-结": entry("炉-结", "随炉结转", 10, 4, 5, 1, ("Si",))})
    lines = parsed(line("炉-结", 10, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)))
    with pytest.raises(ValueError, match="SHIFT_CLOSE_RECONCILE_FAILED"):
        service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k13", day=63)
    assert "account" not in json.loads(ledger_path(tmp_path, "k13").read_text(encoding="utf-8"))


def test_tampered_final_account_is_rejected(tmp_path):
    lines = parsed(line("炉-1", 10, 4, "交割挂起", passed=("Mn",), unresolved=("Si",)))
    service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k14", day=63)
    path = ledger_path(tmp_path, "k14")
    ledger = json.loads(path.read_text(encoding="utf-8"))
    ledger["account"]["carried_total"] = 99  # 账已出齐后改动开工账
    path.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="SHIFT_CLOSE_LEDGER_CONFLICT"):
        service.close_shift(lines, next_capacity=20, store_dir=tmp_path, shift_key="k14", day=63)


def test_live_shift_close_reconciles_with_handover(tmp_path):
    snapshot = run(30)
    account = close_shift(30, 40, tmp_path)
    readiness = snapshot["readiness"]
    assert account["reserved_total"] == readiness["台架预留"]
    assert account["used_total"] == readiness["台架实用"]
    assert account["carried_total"] + account["released_total"] == readiness["台架待释放"]
    assert account["carried_total"] <= account["next_capacity"]
    assert len(account["heats"]) == readiness["总炉次"]
    for row in account["heats"]:
        assert row["本班预留"] == row["本班已用"] + row["结转下班"] + row["收班释放"]
        if row["处置"] == "随炉结转":
            assert row["本班已用"] > 0
            assert row["复验可用余量"] == row["本班预留"] - row["本班已用"]
        else:
            assert row["结转下班"] == 0
    assert close_shift(30, 40, tmp_path) == account


def test_shift_close_endpoint_issues_and_replays_account(tmp_path, monkeypatch):
    monkeypatch.setenv("FOUNDRYCHEM_STATE_DIR", str(tmp_path))
    from foundrychem.delivery import application
    client = application.test_client()
    response = client.post("/api/shift_close", json={"capacity": 30, "next_capacity": 40})
    assert response.status_code == 200
    account = response.get_json()
    assert account["carried_total"] + account["free_for_new"] == 40
    assert account["day"] == 63 and account["next_day"] == 64
    replay = client.post("/api/shift_close", json={"capacity": 30, "next_capacity": 40})
    assert replay.status_code == 200
    assert replay.get_json() == account


def test_shift_close_endpoint_defaults_next_capacity_to_current(tmp_path, monkeypatch):
    monkeypatch.setenv("FOUNDRYCHEM_STATE_DIR", str(tmp_path))
    from foundrychem.delivery import application
    client = application.test_client()
    account = client.post("/api/shift_close", json={"capacity": 25}).get_json()
    assert account["next_capacity"] == 25


def test_shift_close_endpoint_validates_capacity(tmp_path, monkeypatch):
    monkeypatch.setenv("FOUNDRYCHEM_STATE_DIR", str(tmp_path))
    from foundrychem.delivery import application
    client = application.test_client()
    for body in ({"next_capacity": 0}, {"next_capacity": 101}, {"capacity": True}, {"capacity": "x"}, [1]):
        response = client.post("/api/shift_close", json=body)
        assert response.status_code == 400
        assert response.get_json()["code"] == "INVALID_SCENARIO"
