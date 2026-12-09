from contextlib import closing
import asyncio

import pytest

from agent.app.search_agent_v2.account_preferences import PreferenceArchive, durable_segments, grounded


def published(store, date, text, owner="alice", window="one"):
    job = str(date)
    store.save(owner, dict(taskId=window, jobId=job, updatedAt=date, status="completed",
               result={"state":{"history":[{"role":"user","content":text},{"role":"assistant","content":"好的"}]}}))
    # These compatibility cases replay work already queued before feature retirement.
    with closing(store.connect()) as db, db:
        db.execute("INSERT OR IGNORE INTO guide_preference_work(task,job) VALUES(?,?)", (window,job))
    return window, job


def test_publishing_new_turn_does_not_enqueue_preferences(tmp_path):
    store = PreferenceArchive(tmp_path/"test.db")
    store.save("alice", dict(taskId="one", jobId="new", updatedAt=2, status="completed",
               result={"state":{"history":[{"role":"user","content":"以后给我爸买手机，大字优先"},
                                           {"role":"assistant","content":"好的"}]}}))
    assert store.next_turn() is None


def event(text, who, term, op="set"):
    return grounded(text, {"preferences":[dict(recipient=who,category="手机",term=term,operation=op)]})


def test_merge_revoke_and_out_of_order_reprocessing(tmp_path):
    store = PreferenceArchive(tmp_path/"test.db")
    def rows():
        with closing(store.connect()) as db:
            return [tuple(row) for row in db.execute("SELECT owner,recipient,value,active,job FROM guide_preferences ORDER BY owner")]
    first = "以后给我爸买手机，大字优先"
    duplicate = "今后给爸爸挑手机，优先考虑大字体"
    revoke = "以后给父亲买手机，不用再优先大字了"
    one = published(store,1,first)
    old = event(first,"给我爸","大字")
    store.finish(*one,old)
    store.finish(*published(store,2,duplicate,window="two"),event(duplicate,"爸爸","大字体"))
    assert rows() == [("alice","父亲","大字",1,"2")]
    temporary = "这次给我爸买手机，先看续航"
    assert durable_segments(temporary) == []
    store.finish(*published(store,3,temporary),[])
    assert rows() == [("alice","父亲","大字",1,"2")]
    store.finish(*published(store,4,revoke),event(revoke,"父亲","大字","revoke"))
    store.finish(*one,old)
    store.finish(*published(store,1.5,first,window="late-import"),old)
    assert rows() == [("alice","父亲","大字",0,"4")]
    store.finish(*published(store,5,first,"bob","three"),old)
    assert rows()[-1] == ("bob","父亲","大字",1,"5")
    changed = "以后给爸爸买手机，小字优先"
    store.finish(*published(store,6,changed),event(changed,"爸爸","小字"))
    assert rows()[0] == ("alice","父亲","小字",1,"6")
    store.finish(*published(store,7,revoke),event(revoke,"父亲","大字","revoke"))
    assert rows()[0] == ("alice","父亲","小字",1,"6")


def test_only_grounded_long_term_segment():
    assert durable_segments("以后给我爸买手机，大字优先；这次给我爸买手机，先看续航") == ["以后给我爸买手机，大字优先"]
    assert durable_segments("取消给爸爸买手机时的大字偏好")
    with pytest.raises(ValueError):
        event("以后给爸爸买手机，大字优先","妈妈","大字")


def test_recall_scope_and_unprocessed_revocation(tmp_path, monkeypatch):
    from agent.app.search_agent_v2 import account_preferences as memory
    store = PreferenceArchive(tmp_path/"test.db")
    monkeypatch.setattr(memory, "PreferenceArchive", lambda: store)
    msg = "以后给我爸买手机，大字优先"
    store.finish(*published(store,1,msg),event(msg,"我爸","大字"))
    def lookup(owner, text):
        return asyncio.run(memory.retrieve(owner,text))
    assert [r["value"] for r in lookup("alice","给我爸推荐手机")] == ["大字"]
    for text in ("给我自己买手机","给我爸推荐手机壳","给爸妈推荐手机","手机","这次给我爸买手机，先看续航"):
        assert lookup("alice",text) == []
    assert lookup("bob","给我爸推荐手机") == []
    assert lookup(None,"给我爸推荐手机") == []
    revoke = "以后给我爸买手机，不用再优先大字了"
    key = published(store,2,revoke)
    assert lookup("alice","给我爸推荐手机") == []
    store.finish(*key,event(revoke,"我爸","大字","revoke"))
    assert lookup("alice","给我爸推荐手机") == []
