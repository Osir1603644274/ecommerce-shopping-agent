"""Account-owned guide windows and published turns in the workspace SQLite database."""
import json
import re
from contextlib import closing
from datetime import datetime

from ..workspace_archive import WorkspaceArchive
from . import turn_trace


def account(key):
    match = re.search(r":user:([0-9a-f]{64}):search-agent-v2$", key)
    return match[1] if match else None


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class GuideArchive(WorkspaceArchive):
    def connect(self):
        db = super().connect()
        db.executescript("""
            CREATE TABLE IF NOT EXISTS guide_windows(
                task TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL,
                updated REAL NOT NULL, head TEXT NOT NULL, snapshot TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS guide_windows_owner ON guide_windows(owner,updated DESC);
            CREATE TABLE IF NOT EXISTS guide_turns(
                task TEXT NOT NULL, job TEXT NOT NULL, request TEXT, completed REAL NOT NULL,
                user_text TEXT NOT NULL, answer TEXT NOT NULL, cards TEXT NOT NULL,
                PRIMARY KEY(task,job), UNIQUE(task,request));
            CREATE TABLE IF NOT EXISTS guide_purchase_results(
                task TEXT NOT NULL, job TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(task,job));
            CREATE INDEX IF NOT EXISTS guide_turn_order ON guide_turns(task,completed,job);
            CREATE TABLE IF NOT EXISTS guide_preference_work(
                task TEXT NOT NULL, job TEXT NOT NULL, due REAL NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0, error TEXT, candidates TEXT,
                PRIMARY KEY(task,job));
            CREATE INDEX IF NOT EXISTS guide_preference_pending ON guide_preference_work(due)
                WHERE candidates IS NULL;
            CREATE TABLE IF NOT EXISTS guide_preferences(
                owner TEXT NOT NULL, recipient TEXT NOT NULL, category TEXT NOT NULL, attribute TEXT NOT NULL,
                value TEXT NOT NULL, active INTEGER NOT NULL, completed REAL NOT NULL,
                task TEXT NOT NULL, job TEXT NOT NULL, source TEXT NOT NULL,
                PRIMARY KEY(owner,recipient,category,attribute));
            DROP TRIGGER IF EXISTS guide_preference_enqueue;
        """)
        return db

    def save(self, owner, state, *, imported=()):
        result = state["result"]
        history = result["state"]["history"]
        task, job = state["taskId"], state["jobId"]
        snapshot = {key: state.get(key) for key in (
            "taskId","jobId","requestId","updatedAt","replayId","message","status","taskRevision")}
        # Per-job diagnostic files retain the ranked candidate pools. The model's
        # resumable state already contains its reusable recall pool.
        trace = [{k: row[k] for k in ("query","counts","addback","din") if k in row}
                 for row in result.get("trace", [])]
        snapshot.update(result={**result, "trace": trace}, events=[])
        title = next((m["content"] for m in history if m["role"] == "user"), "")[:60]
        if imported:
            title = imported[0][3][:60]
        cards = result.get("products", []) if result.get("commerce_mode") in ("local_offers_v1","jd_phone_dataset") else []
        published = (job, state.get("requestId"), state["updatedAt"], history[-2]["content"],
                     history[-1]["content"], cards)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT owner FROM guide_windows WHERE task=?", (task,)).fetchone()
            if prior and prior["owner"] != owner:
                raise ValueError("guide window belongs to another account")
            if prior and not imported and db.execute("SELECT 1 FROM guide_turns WHERE task=? AND job=?", (task,job)).fetchone():
                return
            db.execute("""INSERT INTO guide_windows VALUES(?,?,?,?,?,?)
                ON CONFLICT(task) DO UPDATE SET updated=excluded.updated,head=excluded.head,
                    snapshot=excluded.snapshot WHERE excluded.updated>guide_windows.updated""",
                (task, owner, title, state["updatedAt"], job, encode(snapshot)))
            if result.get("purchase"):
                db.execute("INSERT OR IGNORE INTO guide_purchase_results VALUES(?,?,?)",
                           (task, job, encode(result["purchase"])))
            for jid, rid, at, user, answer, products in (*imported, published):
                if jid == job:
                    rid, at, user, answer, products = published[1:]
                db.execute("""INSERT INTO guide_turns VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(task,job) DO NOTHING""", (task,jid,rid,at,user,answer,encode(products)))

    def read(self, owner, task):
        with closing(self.connect()) as db:
            row = db.execute("SELECT snapshot FROM guide_windows WHERE owner=? AND task=?", (owner,task)).fetchone()
        return json.loads(row[0]) if row else None

    def windows(self, owner):
        with closing(self.connect()) as db:
            return [dict(taskId=r["task"],title=r["title"],updatedAt=r["updated"],status="completed",jobId=r["head"])
                    for r in db.execute("SELECT task,title,updated,head FROM guide_windows WHERE owner=? ORDER BY updated DESC", (owner,))]

    def transcript(self, owner, task, latest):
        with closing(self.connect()) as db:
            rows = db.execute("""SELECT t.*,p.receipt FROM guide_windows w JOIN guide_turns t ON t.task=w.task
                LEFT JOIN guide_purchase_results p ON p.task=t.task AND p.job=t.job
                WHERE w.owner=? AND w.task=? ORDER BY t.completed,t.job""", (owner,task))
            history, batches = [], []
            for row in rows:
                history.extend((dict(role="user",content=row["user_text"]),
                                dict(role="assistant",content=row["answer"],jobId=row["job"])))
                if row["receipt"]:
                    history[-1]["purchase"] = json.loads(row["receipt"])
                cards = json.loads(row["cards"])
                if cards and row["job"] != latest:
                    batches.append(dict(index=len(history)-1,jobId=row["job"],products=cards))
            return history, batches

    def cards(self, owner, task, job):
        with closing(self.connect()) as db:
            row = db.execute("""SELECT cards FROM guide_turns JOIN guide_windows USING(task)
                WHERE owner=? AND task=? AND job=?""", (owner,task,job)).fetchone()
        return json.loads(row[0]) if row else []

    def has_request(self, owner, task, request):
        with closing(self.connect()) as db:
            return db.execute("""SELECT 1 FROM guide_turns JOIN guide_windows USING(task)
                WHERE owner=? AND task=? AND request=?""", (owner,task,request)).fetchone() is not None

    def turn_cards(self, owner, task, number):
        with closing(self.connect()) as db:
            row = db.execute("""SELECT cards FROM guide_turns JOIN guide_windows USING(task)
                WHERE owner=? AND task=? ORDER BY completed,job LIMIT 1 OFFSET ?""",
                (owner,task,number-1)).fetchone()
        return json.loads(row[0]) if row else []

    def import_windows(self, owner, states, jobs):
        """Import only tasks already bound to this account by the workspace."""
        known = {r["taskId"]:r["jobId"] for r in self.windows(owner)}
        targets = {}
        for state in states:
            if state and (state.get("result") or {}).get("state",{}).get("history"):
                targets.setdefault(state["taskId"], state)
        targets = {task:s for task,s in targets.items() if known.get(task) != s.get("jobId")}
        if not targets:
            return
        turns = {task:[] for task in targets}
        for directory in jobs.glob("*"):
            if not turn_trace.JOB_ID.fullmatch(directory.name):
                continue
            meta = turn_trace.read_turn_metadata(directory)
            task = meta.get("task_id")
            if task in targets and meta.get("published") and meta.get("status") == "completed":
                try:
                    at = datetime.fromisoformat(meta["finished_at_utc"]).timestamp()
                except (KeyError, ValueError, TypeError):
                    at = directory.stat().st_mtime
                turns[task].append((directory.name,meta.get("request_id"),at,
                    meta.get("user") or "",meta.get("answer") or "",turn_trace.published_cards(jobs,task,directory.name)))
        for task, state in targets.items():
            result = state["result"]
            history = result["state"]["history"]
            records = sorted(turns[task], key=lambda r:r[2])
            job = history[-1].get("jobId") or (records[-1][0] if records else state.get("jobId"))
            if not job:
                continue
            head = next((r for r in records if r[0]==job), None)
            if not head and state.get("status") != "completed":
                continue
            # Older snapshots may contain text even when a diagnostic file is missing.
            # Keep such messages in order, without inventing product IDs or prices.
            cutoff = head[2] if head else state.get("updatedAt",0)
            previous = records[:records.index(head)] if head else records.copy()
            for index in range(len(history)-3, 0, -2):
                msg, user = history[index], history[index-1]["content"]
                old_job = msg.get("jobId")
                found = next((i for i in reversed(range(len(previous)))
                              if previous[i][0] == old_job or (not old_job and previous[i][3:5] == (user,msg["content"]))),None)
                if found is not None:
                    cutoff = previous[found][2]
                    previous = previous[:found]
                else:
                    cutoff -= .001
                    records.append((old_job or f"legacy-{job}-{index}",None,cutoff,user,msg["content"],[]))
            records.sort(key=lambda r:r[2])
            self.save(owner, {**state,"jobId":job,"message":history[-2]["content"],"status":"completed",
                             "updatedAt":head[2] if head else state.get("updatedAt",0),
                             "requestId":head[1] if head else state.get("requestId")}, imported=records)
