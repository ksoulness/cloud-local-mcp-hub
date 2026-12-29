"""叠号 (Diehao) 本地账号库只读额度快照。

只读：把 accounts.db 连同 -wal / -shm 一起复制到临时目录后再读取 quotaText / quotaDetail，
读完即删临时目录，绝不直接打开运行中叠号正在用的库（避免抢锁 / 写坏）。

用法:
    python diehao_quota.py [--json] [--db <accounts.db 路径>]

库路径默认按叠号桌面端的用户数据目录推断（Windows 为
%APPDATA%/com.ldjx.accountmanager/accounts.db），可用 --db 或环境变量
DIEHAO_ACCOUNTS_DB 覆盖。不打印任何明文凭据。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path


def default_db_path() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_DATA_HOME") or ""
    return Path(base) / "com.ldjx.accountmanager" / "accounts.db"


def read_accounts(src: Path) -> list[dict]:
    """只读复制 db+wal+shm 到临时目录后读取，避免与运行中的叠号抢锁。"""
    if not src.is_file():
        raise FileNotFoundError(str(src))
    tmpdir = Path(tempfile.mkdtemp(prefix="diehao_quota_"))
    dst = tmpdir / "accounts.db"
    shutil.copy2(src, dst)
    for suf in ("-wal", "-shm"):
        s = Path(str(src) + suf)
        if s.is_file():
            shutil.copy2(s, str(dst) + suf)
    try:
        con = sqlite3.connect(str(dst))
        con.row_factory = sqlite3.Row
        rows = [json.loads(r[0]) for r in con.execute("select payload from accounts order by position")]
        con.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return rows


def brief(acc: dict) -> dict:
    qd = acc.get("quotaDetail") or {}
    return {
        "provider": acc.get("providerId"),
        "providerName": acc.get("providerName") or acc.get("providerId"),
        "alias": acc.get("alias"),
        "authState": acc.get("authState"),
        "quotaText": acc.get("quotaText"),
        "quotaPercent": acc.get("quotaPercent"),
        "plan": {
            "label": qd.get("planLabel"),
            "value": qd.get("planValue"),
            "subtext": qd.get("planSubtext"),
            "usedPercent": qd.get("planUsedPercent"),
        } if qd else None,
        "extra": {
            "label": qd.get("extraLabel"),
            "value": qd.get("extraValue"),
            "subtext": qd.get("extraSubtext"),
            "usedPercent": qd.get("extraUsedPercent"),
        } if qd else None,
    }


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    src = Path(os.environ.get("DIEHAO_ACCOUNTS_DB") or default_db_path())
    if "--db" in argv:
        src = Path(argv[argv.index("--db") + 1])
    try:
        rows = read_accounts(src)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    data = [brief(a) for a in rows]
    if as_json:
        print(json.dumps({"ok": True, "at": datetime.now().strftime("%Y-%m-%d %H:%M"), "accounts": data}, ensure_ascii=False, indent=2))
        return 0
    lines = [f"叠号额度快照 · {datetime.now().strftime('%Y-%m-%d %H:%M')}（只读自本机叠号账号库缓存）"]
    for a in data:
        name = a["providerName"] or a["provider"]
        if not a["quotaText"] and not a["plan"]:
            continue  # custom 账号（叠号无额度字段）不报
        seg = [f"- {name}（{a['alias']}，{a['authState']}）：{a['quotaText'] or '—'}"]
        if a["plan"]:
            p = a["plan"]
            bits = [b for b in (p.get("label"), p.get("value"), p.get("subtext")) if b]
            if bits:
                seg.append("主额度：" + " / ".join(bits))
        if a["extra"]:
            e = a["extra"]
            bits = [b for b in (e.get("label"), e.get("value"), e.get("subtext")) if b]
            if bits:
                seg.append("额外：" + " / ".join(bits))
        lines.append("；".join(seg))
    lines.append("说明：读自本机叠号本地账号库缓存，刷新以叠号窗口为准；无百分比 / 无额度字段的账号需主动问询对应的 AI 本人。")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
