"""Extract account preferences from published guide turns, outside the recommendation path."""
import asyncio
import json
import logging
import re
import tempfile
import time
import unicodedata
from contextlib import closing
from pathlib import Path

from .conversation_store import GuideArchive, encode
from .phases import LocalPhases


DURABLE = r"以后|今后|往后|将来|长期|一直|每次|平时|通常|一向|习惯|记住|请记得"
TEMPORARY = r"这次|这回|这一次|本次|本轮|暂时|临时|今天"
REVOKE = r"不用再|不再|取消|撤销|忘掉|忘记|去掉|不用.{0,8}优先"


def durable_segments(text):
    segments = re.split(r"[。！？!?；;\n]|[，,]\s*(?=(?:但|不过)?(?:%s|%s))" % (TEMPORARY, DURABLE), text)
    return [s.strip() for s in segments if s.strip() and (re.search(DURABLE, s)
            or re.search(r"(?:取消|撤销|忘掉|忘记|去掉).*偏好", s))
            and not re.search(TEMPORARY + r"|如果|假设|不要记住|别记住", s)]


def canonical(raw, groups):
    value = unicodedata.normalize("NFKC", raw).strip().casefold()
    return next((key for key, aliases in groups.items() if value in aliases), value)


RECIPIENTS = {"父亲": ("爸爸", "我爸", "父亲", "我父亲", "我爸爸", "爸", "老爸", "我老爸"),
              "母亲": ("妈妈", "我妈", "母亲", "我母亲", "我妈妈", "妈", "老妈"),
              "本人": ("我", "自己", "我自己", "本人")}
CATEGORIES = {"手机": ("手机", "智能手机", "老人手机", "老年手机", "老年机", "老人机")}
VALUES = {"大字": ("大字", "大字体", "大字号", "大号字体", "大号字", "字体大", "字大", "字号大"),
          "小字": ("小字", "小字体", "小字号", "字体小", "字号小"),
          "长续航": ("长续航", "续航长", "续航久", "续航时间长")}


def grounded(segment, output):
    items = output["preferences"]
    if not isinstance(items, list):
        raise ValueError("Invalid preference list")
    result = []
    for item in items:
        recipient, category, term = (item[k] for k in ("recipient","category","term"))
        if not all(isinstance(v, str) and 0 < len(v) <= 32 and v in segment for v in (recipient,category,term)):
            raise ValueError("Preference fields must quote the user's words")
        if recipient in ("我", "自己") and re.search(r"(?:给|帮|替)我?(?:爸|妈|父亲|母亲|朋友|家人|孩子)", segment):
            raise ValueError("Recipient does not match stated beneficiary")
        op = item["operation"]
        if op not in ("set","revoke") or (op == "revoke") != bool(re.search(REVOKE, segment)):
            raise ValueError("Preference operation lacks supporting evidence")
        who = re.sub(r"^(?:以后|今后|往后)?(?:给|帮|替|为)", "", recipient)
        product = re.sub(r"^(?:买|购买|选购|挑选|挑|选)", "", category)
        trait = re.sub(r"^(?:优先考虑|优先选|优先)|优先$", "", term)
        if not who or not product or not trait:
            raise ValueError("Missing beneficiary, category or preference")
        value = canonical(trait, VALUES)
        result.append(dict(recipient=canonical(who, RECIPIENTS), category=canonical(product, CATEGORIES),
                           attribute="字体大小" if value in ("大字","小字") else value,
                           value=value, operation=op, source=segment,
                           quoted={"recipient": recipient, "category": category, "term": term}))
    return result


async def extract(user_text):
    candidates = []
    for segment in durable_segments(user_text):
        with tempfile.TemporaryDirectory(prefix="guide-preference-") as directory:
            async def progress(_):
                pass
            phases = LocalPhases(Path(directory), progress)
            items = await phases.llm("preference", {"user":segment}, lambda output: grounded(segment, output))
            candidates.extend(items)
    return candidates


class PreferenceArchive(GuideArchive):
    def scoped(self, owner, recipient):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            pending = db.execute("""SELECT t.task,t.job,t.user_text FROM guide_windows g
                JOIN guide_turns t USING(task) JOIN guide_preference_work w USING(task,job)
                WHERE g.owner=? AND w.candidates IS NULL ORDER BY t.completed,t.rowid""", (owner,)).fetchall()
            rows = db.execute("""SELECT recipient,category,attribute,value FROM guide_preferences
                WHERE owner=? AND recipient=? AND active=1 ORDER BY completed DESC""", (owner,recipient))
            return [dict(row) for row in rows], pending

    def backfill(self):
        with closing(self.connect()) as db, db:
            db.execute("""INSERT OR IGNORE INTO guide_preference_work(task,job)
                         SELECT task,job FROM guide_turns""")

    def next_turn(self):
        with closing(self.connect()) as db:
            return db.execute("""SELECT w.task,w.job,t.user_text,w.attempts FROM guide_preference_work w
                JOIN guide_turns t USING(task,job) WHERE w.candidates IS NULL AND w.due<=?
                ORDER BY w.due,t.completed,t.rowid LIMIT 1""", (time.time(),)).fetchone()

    def retry(self, row, error):
        with closing(self.connect()) as db, db:
            db.execute("""UPDATE guide_preference_work SET due=?, attempts=attempts+1,error=?
                       WHERE task=? AND job=? AND candidates IS NULL""",
                       (time.time()+min(3600,5*2**min(row["attempts"],10)),str(error)[:300],row["task"],row["job"]))

    def finish(self, task, job, items):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute("""UPDATE guide_preference_work SET candidates=?,error=NULL
                WHERE task=? AND job=? AND candidates IS NULL""", (encode(items),task,job))
            if not updated.rowcount or not items:
                return
            owner = db.execute("SELECT owner FROM guide_windows WHERE task=?", (task,)).fetchone()[0]
            # Fold immutable source events by original turn time, even when an old
            # window was imported later or an earlier extraction had to retry.
            for key in {(i["recipient"],i["category"],i["attribute"]) for i in items}:
                winner = None
                for row in db.execute("""SELECT t.task,t.job,t.completed,e.value FROM guide_windows g
                    JOIN guide_turns t USING(task) JOIN guide_preference_work w USING(task,job),
                    json_each(w.candidates) e WHERE g.owner=? AND e.value->>'recipient'=?
                    AND e.value->>'category'=? AND e.value->>'attribute'=? ORDER BY t.completed,t.rowid,e.key""",
                    (owner,*key)):
                    event = json.loads(row["value"])
                    if event["operation"]=="set" or winner is None or winner[0]==event["value"]:
                        winner = (event["value"],int(event["operation"]=="set"),row["completed"],
                                  row["task"],row["job"],event["source"])
                db.execute("INSERT OR REPLACE INTO guide_preferences VALUES(?,?,?,?,?,?,?,?,?,?)", (owner,*key,*winner))


def beneficiary(text):
    matches = re.findall(r"(?:给|替|为|帮)([^，,。！？；、和跟]{1,12}?)(?:推荐|挑选|选购|购买|找|挑|买|选|搜)", text)
    return canonical(matches[0], RECIPIENTS) if len(matches)==1 else None


async def retrieve(owner, text, previous=None):
    """Resolve only the stated shopping scope; keep the account identifier server-side."""
    if not owner or re.search(DURABLE+"|"+REVOKE+r"|不要|不考虑|不用|优先|先看|忽略|不是给|不想给|偏好", text):
        return []
    who = beneficiary(text)
    continuation = not who and previous and re.fullmatch(
        r"(?:继续找|再找一次|预算(?:改为|改成|调到)?[零一二两三四五六七八九十百千万\d.]+元?(?:以内|以下|左右))[。！\s]*",text)
    if not who and not continuation:
        return []
    who = who or previous["recipient"]
    store = PreferenceArchive()
    rows, pending = await asyncio.to_thread(store.scoped, owner, who)
    # A new window may open before the background extractor processes the last
    # message. Settle relevant pending writes before using the materialized row.
    for turn in pending:
        segments = durable_segments(turn["user_text"])
        if not segments or not any(any(alias in segment for alias in RECIPIENTS.get(who,(who,))) for segment in segments):
            continue
        if any(re.search(REVOKE, s) for s in segments):
            return []
        items = await extract(turn["user_text"])
        await asyncio.to_thread(store.finish, turn["task"],turn["job"],items)
        rows, _ = await asyncio.to_thread(store.scoped, owner, who)
    def relevant(row):
        if continuation:
            return row["category"] == previous["category"]
        aliases = CATEGORIES.get(row["category"], (row["category"],))
        return any(re.search(re.escape(alias)+r"(?:$|[\s，,。！？!?；;]|有哪些|推荐|吧|吗)",text) for alias in aliases)
    selected = [row for row in rows if relevant(row)]
    return selected[:8] if len({row["category"] for row in selected})<=1 else []


async def run_worker(busy):
    store = PreferenceArchive()
    await asyncio.to_thread(store.backfill)
    while True:
        try:
            row = None if busy() else await asyncio.to_thread(store.next_turn)
            if row is None:
                await asyncio.sleep(2)
                continue
            try:
                items = await extract(row["user_text"])
                await asyncio.to_thread(store.finish, row["task"], row["job"], items)
            except Exception as exc:
                await asyncio.to_thread(store.retry, row, exc)
                logging.getLogger(__name__).warning("Preference extraction deferred for job %s: %s", row["job"], type(exc).__name__)
        except Exception:
            logging.getLogger(__name__).exception("Preference worker database access failed")
            await asyncio.sleep(5)
