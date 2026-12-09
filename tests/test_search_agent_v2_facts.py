import pytest
from agent.app.search_agent_v2.core import Decision
from agent.app.search_agent_v2.facts import validate_facts,extractive_answer,UnsupportedFact


def test_recommendation_cannot_generalize_one_models_feature_to_every_card():
    evidence = {'1': {'title': '华为手机'}, '2': {'title': '华为鸿蒙手机'}}
    answer = Decision(action='answer', text='这两款均支持鸿蒙系统。',
                      citations=[{'id': key, 'quote': row['title']} for key, row in evidence.items()])
    with pytest.raises(UnsupportedFact):
        validate_facts(answer, evidence)


def test_self_introduction_must_answer_identity_instead_of_reusing_a_greeting():
    with pytest.raises(UnsupportedFact):
        validate_facts(Decision(action='answer',text='你好！想找什么商品？'),{},'请用一句话介绍你自己。')
    validate_facts(Decision(action='answer',text='我是本地购物助手，可以找商品和比较商品。'),{},'请用一句话介绍你自己。')


def test_unsupported_parameters_and_marketing_do_not_become_catalogue_facts():
    evidence={'kuaisearch:1':{'id':'kuaisearch:1','title':'华为手机 5G 128GB','display_index':1}}
    def decision(text):return Decision(action='answer',text=text,citations=[{'id':'kuaisearch:1','quote':'华为手机'}])
    for text in ['性能更强，性价比高。','支持NFC与卫星通信。','续航能用3天。','已经为你下单。','这是旗舰系列的最新力作。']:
        with pytest.raises(UnsupportedFact):validate_facts(decision(text),evidence)
    validate_facts(decision('标题标注128GB。NFC和续航资料未提供，无法确认。'),evidence)
    validate_facts(decision('无法直接付款，也不能声称已经付款成功。'),evidence)
    validate_facts(extractive_answer(evidence),evidence)


def test_real_conversation_quality_failures_are_rejected_even_when_actions_are_valid():
    evidence={'a':{'id':'a','title':'华为99新华为畅想70拍照游戏手机','display_index':1,'price_cents':7100},
              'b':{'id':'b','title':'9新 华为麦芒5全网通智能128g手机','display_index':2,'price_cents':68600}}
    def decision(text,action='answer'):
        return Decision(action=action,text=text,citations=[{'id':p['id'],'quote':p['title']} for p in evidence.values()])
    for text in ('标题标注：全新正品、一年保修。','华为畅想70主打游戏场景，适合偏好高帧率的用户。',
                 '存储容量信息未在标题中提供。','标题未提及内存容量。','第1款为99新，保证正品。'):
        with pytest.raises(UnsupportedFact):validate_facts(decision(text),evidence)
    with pytest.raises(UnsupportedFact):
        validate_facts(decision('这款手机是否支持卫星通信和防水功能？','clarify'),evidence,'第1款支持卫星通信和防水吗？')
    validate_facts(decision('第2款标题标注“128g手机”，具体规格需核对。'),evidence)
    validate_facts(decision('第1款标题未提供内存容量。'),evidence)
    fallback=extractive_answer(evidence)
    assert '71元' in fallback.text and '686元' in fallback.text
    validate_facts(fallback,evidence)
