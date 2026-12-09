from agent.app.search_agent_v2.drafts import answer_draft


def test_only_user_facing_answer_text_is_streamed():
    assert answer_draft('{"decision":{"action":"search","text":"工具参数"')==''
    assert answer_draft('{"decision":{"action":"answer","text":"你好，想找')=='你好，想找'
    assert answer_draft('{"action":"answer","text":"标题\\\"A\\\"\\n价格" ,"citations":[]}')=='标题"A"\n价格'
    assert answer_draft('{"action":"answer","text":"中\\u658')=='中'
