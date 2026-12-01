"""Local durable task state. Every state change and its SSE event commit together."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


class Conflict(ValueError):
    pass


def now():
    return datetime.now(UTC).isoformat()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Store:
    def __init__(self, home: Path):
        self.home = home
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        for directory in ("repos", "tasks"):
            (home / directory).mkdir(mode=0o700, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS repos(id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, status TEXT NOT NULL,
                    created TEXT NOT NULL, data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS task_status ON tasks(status, created DESC);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task TEXT NOT NULL, data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS task_events ON events(task,id);
                CREATE TABLE IF NOT EXISTS approvals(task TEXT NOT NULL, version INTEGER NOT NULL,
                    kind TEXT NOT NULL, base TEXT NOT NULL, data TEXT NOT NULL, created TEXT NOT NULL,
                    PRIMARY KEY(task, version));
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.home / "shuttle.sqlite3", timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    def add_repo(self, item):
        with self.connection() as db:
            db.execute("INSERT INTO repos VALUES (?,?)", (item["id"], encoded(item)))
        return item

    def repo(self, key):
        with self.connection() as db:
            row = db.execute("SELECT data FROM repos WHERE id=?", (key,)).fetchone()
        if row is None:
            raise KeyError("仓库不存在")
        return json.loads(row[0])

    def repos(self):
        with self.connection() as db:
            return [
                json.loads(r[0])
                for r in db.execute("SELECT data FROM repos ORDER BY rowid DESC")
            ]

    def new_task(self, repo, request, node):
        key = uuid4().hex
        stamp = now()
        item = {
            "id": key,
            "repo_id": repo["id"],
            "request": request,
            "node_id": node,
            "status": "aligning_goal",
            "version": 1,
            "created_at": stamp,
            "updated_at": stamp,
            "base": repo["commit"],
            "candidate": None,
            "goal": None,
            "plan": None,
            "history": [],
            "diff": "",
            "error": "",
            "pr_url": None,
            "retry_stage": None,
        }
        with self.connection() as db:
            db.execute(
                "INSERT INTO tasks VALUES (?,?,?,?)",
                (key, item["status"], stamp, encoded(item)),
            )
            self._event(db, item, "任务已创建")
        return item

    def task(self, key):
        with self.connection() as db:
            row = db.execute("SELECT data FROM tasks WHERE id=?", (key,)).fetchone()
        if row is None:
            raise KeyError("任务不存在")
        return json.loads(row[0])

    def tasks(self, status=None, page=1, page_size=25):
        sql = " FROM tasks"
        args = []
        if status == "needs_confirmation":
            sql += " WHERE status IN (?, ?)"
            args.extend(("awaiting_goal", "awaiting_plan"))
        elif status:
            sql += " WHERE status=?"
            args.append(status)
        with self.connection() as db:
            total = db.execute("SELECT count(*)" + sql, args).fetchone()[0]
            fields = (
                "id",
                "repo_id",
                "request",
                "status",
                "version",
                "created_at",
                "updated_at",
                "pr_url",
            )
            columns = ", ".join(f"json_extract(data, '$.{key}')" for key in fields)
            rows = db.execute(
                "SELECT "
                + columns
                + sql
                + " ORDER BY created DESC, id LIMIT ? OFFSET ?",
                [*args, page_size, (page - 1) * page_size],
            ).fetchall()
        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": [dict(zip(fields, row)) for row in rows],
        }

    @staticmethod
    def _event(db, item, message):
        db.execute(
            "INSERT INTO events(task,data) VALUES (?,?)",
            (
                item["id"],
                encoded(
                    {
                        "status": item["status"],
                        "version": item["version"],
                        "message": message,
                        "time": now(),
                    }
                ),
            ),
        )

    def update(
        self, key, *, expected=None, states=None, message="", approval=None, **changes
    ):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM tasks WHERE id=?", (key,)).fetchone()
            if row is None:
                raise KeyError("任务不存在")
            item = json.loads(row[0])
            if (expected is not None and item["version"] != expected) or (
                states is not None and item["status"] not in states
            ):
                raise Conflict("任务状态已更新，请刷新后重试。")
            item.update(changes, version=item["version"] + 1, updated_at=now())
            db.execute(
                "UPDATE tasks SET status=?,data=? WHERE id=?",
                (item["status"], encoded(item), key),
            )
            if approval is not None:
                db.execute(
                    "INSERT INTO approvals VALUES (?,?,?,?,?,?)",
                    (
                        key,
                        item["version"],
                        approval,
                        item["base"],
                        encoded(item[approval]),
                        item["updated_at"],
                    ),
                )
            self._event(db, item, message)
        return item

    def approvals(self, key):
        with self.connection() as db:
            rows = db.execute(
                "SELECT version,kind,base,data,created FROM approvals WHERE task=? ORDER BY version",
                (key,),
            ).fetchall()
        return [
            {
                "version": v,
                "kind": k,
                "base": b,
                "document": json.loads(doc),
                "created_at": when,
            }
            for v, k, b, doc, when in rows
        ]

    def events(self, key, after):
        with self.connection() as db:
            return db.execute(
                "SELECT id,data FROM events WHERE task=? AND id>? ORDER BY id LIMIT 100",
                (key, after),
            ).fetchall()

    def recover(self):
        active = ("aligning_goal", "aligning_plan", "running", "publishing")
        with self.connection() as db:
            ids = list(
                db.execute(
                    "SELECT id,status FROM tasks WHERE status IN (?,?,?,?)", active
                )
            )
        for key, stage in ids:
            previous = self.task(key).get("retry_stage")
            resume_stage = (
                previous
                if stage == "running" and previous in {"verify", "refresh"}
                else stage
            )
            self.update(
                key,
                status="blocked",
                retry_stage=resume_stage,
                error="服务已重启。可以从上一个确认点重试。",
                message="运行已中断",
            )
