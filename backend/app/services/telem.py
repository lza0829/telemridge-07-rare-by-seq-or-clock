from __future__ import annotations
import sqlite3
import threading
from app.db import connect
from app.services.common import now, now_ms as _now_ms

DOWNSAMPLE_MODES = ("模取", "时间窗")

# 取号串行锁：保证同一进程内并发连写的读-改-写不交叉，序号绝不撞号
_seq_lock = threading.Lock()


def clock_ms() -> int:
    """墙钟毫秒入口；测试可 monkeypatch 本函数造同窗快写。"""
    return _now_ms()


def get_policy(conn: sqlite3.Connection) -> sqlite3.Row:
    return conn.execute("SELECT * FROM policy WHERE id=1").fetchone()


def active_depth(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM buffer_rows WHERE status IN ('在缓','待补')"
    ).fetchone()
    return int(row["c"] or 0)


def next_seq(conn: sqlite3.Connection, device_id: int) -> int:
    """每端各自连续的唯一序号：每一笔写入都取号并立即落库，跳过/回滚也不回收。

    与“入不入缓”的留样裁决解耦。用进程锁串行化 + 独立短事务立即提交：
    并发连写不撞号；取号不隶属于外层业务事务，故半缓收口回滚也不回收序号，
    序号始终可抄、唯一、单调递增。WAL + busy_timeout 让该短写不与主事务死锁。
    """
    with _seq_lock:
        indep = connect()
        try:
            row = indep.execute(
                "SELECT next_seq FROM device_seq WHERE device_id=?", (device_id,)
            ).fetchone()
            if row is None:
                # 与老库已有行接上：从 MAX(seq)+1 起，避免和 UNIQUE(device_id,seq) 冲突
                max_row = indep.execute(
                    "SELECT COALESCE(MAX(seq),0) AS m FROM buffer_rows WHERE device_id=?",
                    (device_id,),
                ).fetchone()
                start = int(max_row["m"] or 0) + 1
                indep.execute(
                    "INSERT INTO device_seq(device_id, next_seq) VALUES (?,?) "
                    "ON CONFLICT(device_id) DO UPDATE SET next_seq=excluded.next_seq",
                    (device_id, start + 1),
                )
                seq = start
            else:
                seq = int(row["next_seq"])
                indep.execute(
                    "UPDATE device_seq SET next_seq=? WHERE device_id=?",
                    (seq + 1, device_id),
                )
            indep.commit()
            return seq
        finally:
            indep.close()


def add_event(conn: sqlite3.Connection, device_id: int | None, kind: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO events(device_id, kind, detail, at) VALUES (?,?,?,?)",
        (device_id, kind, detail, now()),
    )


def refresh_verify(conn: sqlite3.Connection) -> None:
    pol = get_policy(conn)
    depth = active_depth(conn)
    online = conn.execute("SELECT COUNT(*) AS c FROM devices WHERE online='是'").fetchone()["c"]
    pending = conn.execute("SELECT COALESCE(SUM(pending),0) AS c FROM disconnects").fetchone()["c"]
    acked = conn.execute("SELECT COUNT(*) AS c FROM acks").fetchone()["c"]
    if pol["downsample_mode"] == "时间窗":
        sample_hint = f"时间窗每{pol['downsample_window_ms']}ms留1"
    else:
        sample_hint = f"序号模取每{pol['downsample_n']}条"
    proj = (
        f"深度={depth}/{pol['buffer_cap']};软={pol['soft_water']};硬={pol['hard_water']};"
        f"背压={pol['backpressure']};稀样={pol['downsample_mode']}|{sample_hint};"
        f"在线端={online};断线积压={pending};回执数={acked}"
    )
    conn.execute("DELETE FROM verify_proj")
    conn.execute(
        "INSERT INTO verify_proj(kind, projection, at) VALUES (?,?,?)",
        ("综合", proj, now()),
    )


def reset_downsample_windows(conn: sqlite3.Connection) -> None:
    """拨杆或背压切换时清空时间窗游标，避免旧窗串档。"""
    conn.execute("DELETE FROM downsample_windows")


def should_downsample(conn: sqlite3.Connection, device_id: int, seq: int) -> tuple[bool, str]:
    """降采样裁决。返回 (是否跳过, 依据文案)。

    两档互斥：模取档只看 seq 与 N 的可核关系，绝不引用时间窗；
    时间窗档只看墙钟窗，窗内第二笔起一律跳过，绝不引用 seq 模取。
    """
    pol = get_policy(conn)
    if pol["backpressure"] != "降采样":
        return False, "非降采样背压不走留样分叉"
    mode = pol["downsample_mode"]
    n = max(1, int(pol["downsample_n"]))

    if mode == "模取":
        skipped = seq % n != 1
        return skipped, f"序号模取n={n}|seq={seq}|留={seq % n == 1}"

    # 时间窗留一：以可核墙钟毫秒划窗，每设备独立开窗
    win_ms = max(1, int(pol["downsample_window_ms"]))
    tick = clock_ms()
    row = conn.execute(
        "SELECT window_start_ms FROM downsample_windows WHERE device_id=?",
        (device_id,),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO downsample_windows(device_id, window_start_ms) VALUES (?,?)",
            (device_id, tick),
        )
        return False, f"时间窗留一开窗|win={win_ms}ms|start={tick}|seq={seq}"
    start = int(row["window_start_ms"])
    if tick - start < win_ms:
        return True, f"时间窗留一窗内跳过|win={win_ms}ms|start={start}|tick={tick}|seq={seq}"
    conn.execute(
        "UPDATE downsample_windows SET window_start_ms=? WHERE device_id=?",
        (tick, device_id),
    )
    return False, f"时间窗留一新窗|win={win_ms}ms|start={tick}|seq={seq}"


def admit_sample(conn: sqlite3.Connection, device_id: int, payload: str) -> dict:
    pol = get_policy(conn)
    if pol["frozen"] == "是":
        return {"ok": False, "reason": "策略冻结", "status": "拒收"}
    depth = active_depth(conn)
    seq = next_seq(conn, device_id)
    disc = conn.execute(
        "SELECT since FROM disconnects WHERE device_id=?", (device_id,)
    ).fetchone()
    offline = disc and disc["since"]

    # 降采样是独立背压策略：只要背压拨到它，留样分叉对每一笔都生效，
    # 不以硬水位为门槛（硬水位挤旧/拒收才看水位，且二者绝不可冒充稀样）。
    if pol["backpressure"] == "降采样":
        skipped, why = should_downsample(conn, device_id, seq)
        if skipped:
            add_event(
                conn,
                device_id,
                "稀样跳过",
                f"{pol['downsample_mode']}|{why}",
            )
            refresh_verify(conn)
            return {
                "ok": False,
                "reason": "稀样跳过",
                "status": "稀样",
                "seq": seq,
                "sample_mode": pol["downsample_mode"],
            }
    elif depth >= int(pol["hard_water"]):
        mode = pol["backpressure"]
        if mode == "丢弃":
            add_event(conn, device_id, "背压丢弃", f"seq={seq}|depth={depth}")
            refresh_verify(conn)
            return {"ok": False, "reason": "硬水位丢弃", "status": "丢弃", "seq": seq}
        if mode == "拒收":
            add_event(conn, device_id, "背压拒收", f"seq={seq}|depth={depth}")
            refresh_verify(conn)
            return {"ok": False, "reason": "硬水位拒收", "status": "拒收", "seq": seq}

    tick_ms = clock_ms()
    status = "待补" if offline else "在缓"
    conn.execute(
        "INSERT INTO buffer_rows(device_id, seq, payload, status, at, ts_ms) VALUES (?,?,?,?,?,?)",
        (device_id, seq, payload, status, now(), tick_ms),
    )
    if offline:
        conn.execute(
            "UPDATE disconnects SET pending=pending+1 WHERE device_id=?",
            (device_id,),
        )
    add_event(conn, device_id, "入缓", f"seq={seq}|{status}|ts_ms={tick_ms}")
    refresh_verify(conn)
    return {
        "ok": True,
        "reason": "已入缓",
        "status": status,
        "seq": seq,
        "ts_ms": tick_ms,
        "sample_mode": pol["downsample_mode"],
        "depth": active_depth(conn),
    }
