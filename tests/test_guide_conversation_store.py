import pytest

from agent.app.search_agent_v2.conversation_store import GuideArchive


def snapshot(index):
    job = f"{index:032x}"
    return dict(taskId="task-1", jobId=job, requestId=f"req-{index}", updatedAt=index, status="completed",
                result={"commerce_mode":"local_offers_v1", "state":{"history":[
                    {"role":"user","content":f"问题{index}"},{"role":"assistant","content":"回答","jobId":job}]},
                        "products":[{"id":str(index)}]})


def test_account_history_outlives_model_context_and_is_owner_bound(tmp_path):
    store = GuideArchive(tmp_path/"conversations.sqlite3")
    for index in range(1,14):
        store.save("alice",snapshot(index))
    old = snapshot(1)
    old["updatedAt"] = 99
    store.save("alice",old)
    latest = snapshot(13)
    assert store.read("alice","task-1")["jobId"] == latest["jobId"]
    history, batches = store.transcript("alice","task-1",latest["jobId"])
    assert len(history) == 26 and len(batches) == 12
    assert store.turn_cards("alice","task-1",1) == [{"id":"1"}]
    assert store.has_request("alice","task-1","req-1")
    assert store.windows("alice")[0]["title"] == "问题1"
    assert store.windows("bob") == [] and store.read("bob","task-1") is None
    assert store.transcript("bob","task-1",None) == ([],[])
    assert not store.cards("bob","task-1",old["jobId"])
    with pytest.raises(ValueError):
        store.save("bob",latest)


def test_import_retains_cached_messages_even_without_old_job_files(tmp_path):
    store = GuideArchive(tmp_path/"conversations.sqlite3")
    second, first = snapshot(2), snapshot(1)
    second["result"]["state"]["history"][:0] = first["result"]["state"]["history"]
    store.import_windows("alice",[second,first],tmp_path/"missing")
    history, batches = store.transcript("alice","task-1",None)
    assert [m["content"] for m in history] == ["问题1","回答","问题2","回答"]
    assert batches == [dict(index=3,jobId=second["jobId"],products=[{"id":"2"}])]
