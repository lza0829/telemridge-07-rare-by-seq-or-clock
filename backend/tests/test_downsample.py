"""稀样留样听法验收测试。

约定：所有留样序号集合一律从真实连写的响应/库里现取，不硬编码清单。
两档：
  模取   —— 只认 seq % N == 1，与时间完全无关；
  时间窗 —— 只认可核墙钟毫秒窗，窗内仅首笔入缓，与 seq 模取完全无关。
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_schema
from app.seed import seed_if_empty
from app.main import app
from app.services import telem


class FakeClock:
    """可核墙钟替身：测试自己决定每一笔的墙钟毫秒。"""

    def __init__(self, start: int = 1_000_000):
        self.ms = start

    def __call__(self) -> int:
        return self.ms

    def set(self, ms: int) -> None:
        self.ms = ms

    def advance(self, delta: int) -> None:
        self.ms += delta


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMRIDGE_DB", str(tmp_path / "telem.db"))
    seed_if_empty()
    return TestClient(app)


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(telem, "clock_ms", fake)
    return fake


def burst(client, n: int, device_id: int = 1) -> list[dict]:
    """从入缓条真实连写 n 笔，逐笔返回响应（序号可抄）。"""
    out = []
    for i in range(n):
        r = client.post(
            "/api/入缓条", json={"device_id": device_id, "payload": f"连写-{i}"}
        ).json()
        out.append(r)
    return out


def admitted_seqs(client, device_id: int = 1) -> set[int]:
    rows = client.get("/api/入缓条").json()
    return {r["seq"] for r in rows if r["device_id"] == device_id}


def enable_downsample(client, mode: str, n: int = 3, window_ms: int = 1000):
    # 降采样是独立背压策略：拨到即对每一笔走留样分叉，不卡硬水位。
    return client.post(
        "/api/策略页",
        json={
            "backpressure": "降采样",
            "downsample_mode": mode,
            "downsample_n": n,
            "downsample_window_ms": window_ms,
        },
    ).json()


def reset_device1_baseline(client):
    """删光缓冲并补回 5 条基线，序号计数器复位，让下一笔重新从 6 起。"""
    with connect() as conn:
        conn.execute("DELETE FROM buffer_rows")
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM device_seq")
        conn.execute("DELETE FROM downsample_windows")
        for i in range(1, 6):
            conn.execute(
                "INSERT INTO buffer_rows(device_id, seq, payload, status, at, ts_ms) "
                "VALUES (1,?,'基','在缓','2026-01-01T00:00:00Z',?)",
                (i, 1000 + i),
            )


# ---------- 模取档 ----------

def test_modulo_keeps_only_verifiable_seq_relation(client, clock):
    enable_downsample(client, "模取", n=3)
    res = burst(client, 6)
    for r in res:
        assert r["sample_mode"] == "模取"
    ok_seqs = {r["seq"] for r in res if r["ok"]}
    skip_seqs = {r["seq"] for r in res if not r["ok"]}
    assert ok_seqs == {7, 10}                      # 仅 seq%3==1 的 7、10 留下
    assert skip_seqs == {6, 8, 9, 11}
    assert all(s % 3 == 1 for s in ok_seqs)
    assert all(s % 3 != 1 for s in skip_seqs)
    # 每一笔都取唯一序号，跳过也不回收：六笔序号恰为 6..11
    assert sorted(r["seq"] for r in res) == [6, 7, 8, 9, 10, 11]


def test_modulo_same_timestamp_still_admitted(client, clock):
    """两笔时间戳即使相同，序号符合模取就仍须留下——时间再密也不许用窗挡。"""
    enable_downsample(client, "模取", n=3)
    clock.set(5_000_000)  # 全程冻结墙钟
    res = burst(client, 6)
    ok = [r for r in res if r["ok"]]
    assert {r["seq"] for r in ok} == {7, 10}
    rows = client.get("/api/入缓条").json()
    kept = [r for r in rows if r["seq"] in (7, 10)]
    assert len(kept) == 2
    assert {r["ts_ms"] for r in kept} == {5_000_000}


# ---------- 时间窗档 ----------

def test_window_second_write_in_same_window_is_red(client, clock):
    enable_downsample(client, "时间窗", window_ms=1000)
    clock.set(10_000)
    first = burst(client, 1)[0]
    assert first["ok"] and first["seq"] == 6
    clock.advance(999)
    second = burst(client, 3)
    assert all(not r["ok"] and r["status"] == "稀样" for r in second)
    assert sorted(r["seq"] for r in second) == [7, 8, 9]  # 窗内跳过但序号照取、唯一
    # 跨窗边界（可核墙钟，差恰好 1000ms）后下一笔必须入缓
    clock.set(11_000)
    boundary = burst(client, 1)[0]
    assert boundary["ok"] and boundary["seq"] == 10
    rows = client.get("/api/入缓条").json()
    kept = sorted(r["ts_ms"] for r in rows if r["seq"] in (6, 10))
    assert kept == [10_000, 11_000]


def test_window_ignores_seq_modulo(client, clock):
    """窗内第二笔即使序号恰好满足模取，也不得成功。"""
    enable_downsample(client, "时间窗", window_ms=1000)
    clock.set(20_000)
    burst(client, 1)  # seq6 开窗入缓
    clock.advance(10)
    r = burst(client, 1)[0]  # seq7，7%3==1 本应被模取留下
    assert not r["ok"] and r["status"] == "稀样"


# ---------- 两套集合互斥、拨杆切换 ----------

def test_two_modes_produce_disjoint_sets_on_same_burst(client, clock):
    clock.set(42_000)  # 同一串快写、同一个冻结时钟
    enable_downsample(client, "模取", n=3, window_ms=1000)
    burst(client, 6)
    modulo_set = admitted_seqs(client) - {1, 2, 3, 4, 5}

    reset_device1_baseline(client)
    client.post("/api/策略页", json={"downsample_mode": "时间窗"})
    burst(client, 6)
    window_set = admitted_seqs(client) - {1, 2, 3, 4, 5}

    assert modulo_set == {7, 10}
    assert window_set == {6}
    assert modulo_set & window_set == set(), "两套入缓序号集合必须互斥"


def test_switching_lever_changes_retained_set_and_clears_cursor(client, clock):
    clock.set(77_000)
    enable_downsample(client, "模取", n=3)
    burst(client, 6)
    first_set = admitted_seqs(client) - {1, 2, 3, 4, 5}
    assert first_set == {7, 10}

    reset_device1_baseline(client)
    with connect() as conn:
        conn.execute(
            "INSERT INTO downsample_windows(device_id, window_start_ms) VALUES (1, 1)"
        )
    client.post("/api/策略页", json={"downsample_mode": "时间窗"})
    # 拨杆一动，旧窗游标必须作废，不许按旧留样继续
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) c FROM downsample_windows").fetchone()["c"] == 0
    burst(client, 6)
    second_set = admitted_seqs(client) - {1, 2, 3, 4, 5}
    assert second_set == {6}
    assert first_set != second_set and first_set.isdisjoint(second_set)


def test_policy_change_is_atomic_and_rolls_back(client, monkeypatch):
    def boom(*_a, **_kw):
        raise RuntimeError("模拟收尾失败")

    before = client.get("/api/策略页").json()
    before_count = len(client.get("/api/入缓条").json())
    monkeypatch.setattr(telem, "refresh_verify", boom)
    strict = TestClient(app, raise_server_exceptions=False)
    r = strict.post("/api/策略页", json={"downsample_n": 9, "downsample_window_ms": 2500})
    assert r.status_code >= 500
    after = client.get("/api/策略页").json()
    assert after["downsample_n"] == before["downsample_n"]
    assert after["downsample_window_ms"] == before["downsample_window_ms"]
    assert len(client.get("/api/入缓条").json()) == before_count


# ---------- 非降采样背压不得走留样分叉 ----------

def test_drop_and_reject_modes_never_use_downsample_branch(client):
    # 硬水位压到种子深度 5，丢弃/拒收才会动作；它们不得产生任何稀样账
    client.post("/api/策略页", json={"backpressure": "丢弃", "hard_water": 5})
    r = burst(client, 1)[0]
    assert not r["ok"] and r["status"] == "丢弃"
    client.post("/api/策略页", json={"backpressure": "拒收"})
    r = burst(client, 1)[0]
    assert not r["ok"] and r["status"] == "拒收"
    with connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='稀样跳过'"
        ).fetchone()["c"] == 0


def test_leaving_downsample_then_changing_n_does_not_touch_main_buffer(client):
    enable_downsample(client, "模取", n=3)
    burst(client, 3)
    kept_snapshot = client.get("/api/入缓条").json()
    client.post("/api/策略页", json={"backpressure": "丢弃", "downsample_n": 7})
    client.post("/api/策略页", json={"downsample_n": 11})
    assert client.get("/api/入缓条").json() == kept_snapshot


# ---------- 端隔离 ----------

def test_device_b_seq_untouched_by_device_a_burst(client, clock):
    enable_downsample(client, "模取", n=3)
    burst(client, 6, device_id=1)
    # 乙端从无连写，序号自成一家，从 1 起
    r = client.post("/api/入缓条", json={"device_id": 2, "payload": "乙首笔"}).json()
    assert r["seq"] == 1 and r["ok"]
    again = client.post("/api/入缓条", json={"device_id": 2, "payload": "乙二笔"}).json()
    assert again["seq"] == 2


def test_window_cursor_is_per_device(client, clock):
    enable_downsample(client, "时间窗", window_ms=1000)
    clock.set(30_000)
    a1 = burst(client, 1, device_id=1)[0]
    b1 = client.post("/api/入缓条", json={"device_id": 2, "payload": "乙开窗"}).json()
    assert a1["ok"] and b1["ok"]  # 各开各的窗，互不挡笔
    a2 = burst(client, 1, device_id=1)[0]
    assert not a2["ok"] and a2["status"] == "稀样"


# ---------- 半缓途收口失败回滚 ----------

def test_half_finish_failure_changes_nothing(client, clock):
    enable_downsample(client, "时间窗", window_ms=1000)
    clock.set(40_000)
    burst(client, 1)  # 先开窗
    depth_before = client.get("/api/水位读").json()["depth"]
    with connect() as conn:
        win_before = conn.execute(
            "SELECT window_start_ms FROM downsample_windows WHERE device_id=1"
        ).fetchone()["window_start_ms"]

    h = client.post("/api/半缓途/开始", json={"device_id": 1, "payload": "半缓样"}).json()
    finish = client.post("/api/半缓途/收口", json={"half_id": h["half_id"], "commit": True}).json()
    assert finish["ok"] and finish["admit"]["ok"] is False
    assert finish["admit"]["status"] == "稀样"

    half = [x for x in client.get("/api/半缓途").json() if x["id"] == h["half_id"]][0]
    assert half["status"] == "收口失败"
    assert client.get("/api/水位读").json()["depth"] == depth_before
    with connect() as conn:
        win_after = conn.execute(
            "SELECT window_start_ms FROM downsample_windows WHERE device_id=1"
        ).fetchone()["window_start_ms"]
    assert win_after == win_before  # 间隔/窗游标与已留行一起回到改前状态
    # 稀样跳过是正常提交（非异常回滚），取号永久占用：下一笔序号递增、不复用
    nxt = burst(client, 1)[0]
    assert nxt["seq"] == finish["admit"]["seq"] + 1
    with connect() as conn:
        next_after = conn.execute(
            "SELECT next_seq FROM device_seq WHERE device_id=1"
        ).fetchone()["next_seq"]
        assert next_after == nxt["seq"] + 1


# ---------- 深度差与成功条数并排核对 ----------

def test_depth_delta_equals_successful_admits(client, clock):
    enable_downsample(client, "模取", n=3)
    d0 = client.get("/api/水位读").json()["depth"]
    res = burst(client, 9)
    ok_n = sum(1 for r in res if r["ok"])
    w = client.get("/api/水位读").json()
    assert w["depth"] - d0 == ok_n
    assert w["admitted_total"] == w["depth"]
    assert w["downsample_skipped"] == sum(1 for r in res if not r["ok"])
    assert w["downsample_mode"] == "模取"


def test_concurrent_seq_allocation_never_collides(tmp_path, monkeypatch):
    """多连接并发连写（真实 SQLite 单写者 + WAL/busy_timeout）：序号全局唯一不撞号。

    不走 TestClient，因其 portal 非线程安全；直接并发服务层，每个线程独立连接。
    """
    import concurrent.futures
    from app.db import db as db_ctx
    from app.services import telem as t

    monkeypatch.setenv("TELEMRIDGE_DB", str(tmp_path / "cc.db"))
    seed_if_empty()
    with db_ctx() as conn:
        conn.execute(
            "UPDATE policy SET backpressure='降采样', downsample_mode='模取', downsample_n=2 WHERE id=1"
        )

    def one(_):
        with db_ctx() as conn:
            return t.admit_sample(conn, 1, "并发")["seq"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        seqs = list(ex.map(one, range(40)))
    assert len(seqs) == 40
    assert len(set(seqs)) == 40  # 无重复、无撞号
    with connect() as conn:
        # 种子下一号为 6，40 笔后推进到 46
        assert conn.execute(
            "SELECT next_seq FROM device_seq WHERE device_id=1"
        ).fetchone()["next_seq"] == 46


# ---------- 在线端不得拿离线拒收冒充稀样 ----------

def test_online_device_skips_are_downsample_not_offline(client):
    enable_downsample(client, "模取", n=3)
    dev = [d for d in client.get("/api/端名册").json() if d["id"] == 1][0]
    assert dev["online"] == "是"
    r = burst(client, 1)[0]
    assert not r["ok"] and r["status"] == "稀样"
    disc = [d for d in client.get("/api/断线签").json() if d["device_id"] == 1][0]
    assert disc["since"] is None


def test_forced_drop_is_not_downsample(client):
    enable_downsample(client, "模取", n=3)
    burst(client, 3)
    d = client.post("/api/急抛钮").json()
    assert d["dropped"] >= 1
    kinds = {e["kind"] for e in client.get("/api/事件").json()}
    assert "急抛" in kinds and "稀样跳过" in kinds  # 两笔账分清，不许冒充


# ---------- 进程重启后拨杆不改口 ----------

def test_restart_keeps_lever_window_cursor_and_counts(client, clock):
    clock.set(90_000)
    enable_downsample(client, "时间窗", window_ms=1000)
    burst(client, 2)  # 首笔入缓开窗，次笔窗内跳过
    pol_before = client.get("/api/策略页").json()
    w_before = client.get("/api/水位读").json()
    with connect() as conn:
        win_before = conn.execute(
            "SELECT window_start_ms FROM downsample_windows WHERE device_id=1"
        ).fetchone()["window_start_ms"]

    seed_if_empty()  # 模拟后端进程重启：重新建库/种子流程
    restarted = TestClient(app)
    pol_after = restarted.get("/api/策略页").json()
    assert pol_after["downsample_mode"] == "时间窗"
    assert pol_after["downsample_window_ms"] == pol_before["downsample_window_ms"]
    assert pol_after["downsample_n"] == pol_before["downsample_n"]
    w_after = restarted.get("/api/水位读").json()
    assert w_after["depth"] == w_before["depth"]
    assert w_after["downsample_skipped"] == w_before["downsample_skipped"]
    with connect() as conn:
        win_after = conn.execute(
            "SELECT window_start_ms FROM downsample_windows WHERE device_id=1"
        ).fetchone()["window_start_ms"]
    assert win_after == win_before
    # 下一轮连写仍按时间窗：窗内继续挡笔
    r = burst(restarted, 1)[0]
    assert not r["ok"] and r["status"] == "稀样"


# ---------- 切去乙端再返回，甲侧集合还在 ----------

def test_switching_device_view_preserves_device_a_set(client, clock):
    enable_downsample(client, "模取", n=3)
    burst(client, 6, device_id=1)
    a_set = admitted_seqs(client, 1)
    client.post("/api/入缓条", json={"device_id": 2, "payload": "切去乙端"})
    client.post("/api/入缓条", json={"device_id": 2, "payload": "乙端再写"})
    assert admitted_seqs(client, 1) == a_set  # 甲侧成功序集合原样还在


# ---------- 老库迁移 ----------
def test_legacy_db_migrates_with_defaults(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy.db"
    raw = sqlite3.connect(legacy)
    raw.executescript(
        """
        CREATE TABLE policy(id INTEGER PRIMARY KEY CHECK(id=1), buffer_cap INTEGER,
          soft_water INTEGER, hard_water INTEGER, backpressure TEXT,
          downsample_n INTEGER, replay_window_sec INTEGER, frozen TEXT);
        INSERT INTO policy VALUES (1,40,20,30,'丢弃',3,120,'否');
        CREATE TABLE devices(id INTEGER PRIMARY KEY, name TEXT UNIQUE, online TEXT, last_seen TEXT);
        INSERT INTO devices VALUES (1,'脊端甲','是','t');
        CREATE TABLE buffer_rows(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id INTEGER,
          seq INTEGER, payload TEXT, status TEXT, at TEXT, UNIQUE(device_id, seq));
        INSERT INTO buffer_rows(device_id,seq,payload,status,at) VALUES (1,1,'老','在缓','t');
        CREATE TABLE disconnects(device_id INTEGER PRIMARY KEY, since TEXT, pending INTEGER);
        CREATE TABLE acks(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id INTEGER, seq INTEGER,
          cloud_ref TEXT, at TEXT);
        CREATE TABLE half_ingest(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id INTEGER,
          payload TEXT, status TEXT, at TEXT);
        CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, device_id INTEGER,
          kind TEXT, detail TEXT, at TEXT);
        CREATE TABLE verify_proj(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT,
          projection TEXT, at TEXT);
        """
    )
    raw.commit()
    raw.close()

    monkeypatch.setenv("TELEMRIDGE_DB", str(legacy))
    with connect() as conn:
        init_schema(conn)
        pol = conn.execute("SELECT * FROM policy WHERE id=1").fetchone()
        assert pol["downsample_mode"] == "模取"
        assert pol["downsample_window_ms"] == 1000
        row = conn.execute("SELECT * FROM buffer_rows WHERE seq=1").fetchone()
        assert row["ts_ms"] == 0  # 老行补上毫秒列，不篡改
        assert conn.execute(
            "SELECT COUNT(*) c FROM downsample_windows"
        ).fetchone()["c"] == 0
