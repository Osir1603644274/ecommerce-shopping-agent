"""Reject known unsupported catalogue claims; keep raw text for diagnosis."""
import re
from decimal import Decimal
from .core import Decision,norm
from .evidence import budget_match


class UnsupportedFact(ValueError):pass


def validate_facts(decision,evidence,user='',budget=None):
    text=decision.text
    if (re.search(r'介绍(?:一下)?你自己|自我介绍|你是谁',user) and decision.action=='answer'
            and not re.search(r'我是|我叫|购物助手|导购助手|购物助理',text)):
        raise UnsupportedFact('用户要求介绍身份和能力，不能套用问候；请直接answer说明自己是本地购物助手以及能做什么。')
    for clause in re.split(r'[，,。；;！？?\n]',text):
        if re.search(r'(?:已为你|已帮你|已经|已成功|已完成).{0,8}(?:下单|付款|支付|购买)',clause) and not re.search(r'不能|无法|不会|尚未|没有|你表示|你说',clause):
            raise UnsupportedFact('模型没有交易写入权限，不能声称已下单或付款；应提示通过页面预览和确认。')
    if not evidence:return
    supported = {}
    for c in decision.citations:
        item = evidence.get(c.get("id"))
        if not item: continue
        index = item.get("display_index")
        sources = supported.setdefault(index, [])
        if c.get("field","title") == "title":
            sources.append(item["title"])
        elif c["field"].startswith("specs."):
            sources.append(c["field"][6:] + "：" + str(c["value"]))
    cited = [source for group in supported.values() for source in group]
    active_index = None
    if decision.action=='clarify' and any(term in user and term in text for term in ('续航','卫星通信','防水','保修')):
        raise UnsupportedFact('这是用户在询问商品事实，不能把同一问题反问用户；用answer说明现有资料无法确认，并引用已知标题。')
    for quote in re.findall(r'[“"]([^”"]+)[”"]',text):
        if any(quote in title for title in cited):text=text.replace(quote,'标题原文')
    for clause in re.split(r'[，。；;！？?\n]|,(?!\d{3}(?:\D|$))',text):
        positions = re.findall(r'第\s*(\d+)\s*款',clause)
        if positions: active_index = int(positions[-1])
        scoped_cards = [p for i,p in enumerate(evidence.values(),1) if active_index is None or p.get("display_index",i) == active_index]
        sources = supported.get(active_index, []) if active_index is not None else cited
        titles = norm(" ".join(sources))
        for source, amount in re.findall(r'(演示价|采集价|报价)\s*(?:为|是)?\s*[¥￥]?\s*(\d[\d,]*(?:\.\d+)?)\s*元',clause):
            if not any(p.get("price_cents") == Decimal(amount.replace(",",""))*100 and
                       (source == "报价" or (source == "采集价") == (p.get("price_source")=="jd_phone_dataset"))
                       for p in scoped_cards):
                raise UnsupportedFact("报价或价格来源与对应商品不一致")
        if not re.search(r"无法|未知|待确认|是否",clause):
            matches = [budget_match(p.get("price_cents"),budget) for p in scoped_cards]
            positive = re.search(r"预算内|(?<!不)符合预算|(?<!不)满足预算|未超预算",clause)
            negative = re.search(r"超出预算|超过预算|不符合预算|不满足预算",clause)
            if (positive and any(m in ("outside_range","unknown") for m in matches)
                    or negative and any(m in ("within_range","unknown") for m in matches)):
                raise UnsupportedFact("预算结论与该商品的整数分比较结果不符")
        missing=re.search(r'存储|内存|容量',clause) and re.search(r'(?:未|没).{0,8}(?:注明|提供|提及|提到|写明)',clause)
        ordinals={int(i) for i in re.findall(r'第(\d+)款',clause)}
        scoped=[p['title'] for p in evidence.values() if p.get('display_index') in ordinals]
        capacity_titles=norm(' '.join(scoped)) if scoped else titles
        if missing and re.search(r'\d+\s*(?:gb|tb|g)(?:\b|手机|，|\s|$)',capacity_titles,re.I):
            raise UnsupportedFact('所引用标题含容量字样，不能概括为所有商品均未提供容量；分别引用每款原文，含义不明确时说明需核对。')
        if re.search(r'(?:未|没).{0,8}(?:注明|提供|提及|提到|写明)|没有(?:注明|提供|提及)|无法|不能确认|不能保证|不确定|不代表|是否|能否|你问的|仍需核实|不能据此',clause):continue
        endurance = re.search(r'续航(?:能力|表现|时间)?(?:很|较|比\S{1,5}更|非常|特别)?(?:强|出色|优秀|持久|长)',clause)
        if endurance and not ("标题" in clause and norm(endurance[0]) in titles):
            if not any("续航" in src and re.search(r"\d+(?:\.\d+)?\s*(?:小时|分钟|天)",src) for src in sources):
                raise UnsupportedFact("现有引用缺少续航表现或时长的数据，只能说明实际续航待确认")
        if re.search(r'最新(?:款|机型|系列|力作|发布|旗舰)|最新的(?:机型|型号|旗舰)', clause):
            raise UnsupportedFact('历史商品资料不能证明某款商品是当前最新款；请使用标题中的型号。')
        if re.search(r'全新|正品|保修|\d{1,2}新',clause) and not re.search(r'标题|标注|卖家|原文',clause):
            raise UnsupportedFact('成色、正品和保修最多只能按标题标注转述，不能作为已经核验的保证。')
        spec_report = any("：" in src and src.split("：",1)[1] in clause for src in sources)
        if re.search(r'适合|主打|高帧率|追求.{0,8}(?:性能|影像)|搭载|配备|表现更|支持.{0,8}(?:运动|跑步|游戏)',clause) and '标题原文' not in clause and not spec_report:
            raise UnsupportedFact('商品标题不能证明适用人群、性能表现或实际搭载配置。只引用标题标注与演示报价，不能把卖家标题当实测结论。')
        marketing=re.search(r'性价比(?:很高|高|更高)|性能(?:更强|强劲|出色|优异|较优)|体验(?:优秀|较优)|功能齐全|质量可靠|适合小家庭|(?:高端|中端|低端|入门)(?:机型|定位)|配置(?:更好|不同|较高|相同)',clause)
        if marketing and not ('标题' in clause and norm(marketing[0]) in titles):
            raise UnsupportedFact('标题和本地演示价不能证明性能、品质或性价比；只陈述可核对的标题与报价，缺参数就明确无法确认。')
        for feature in ('鸿蒙','卫星通信','防水','NFC','无线充电','全新','正品','保修','高帧率'):
            if feature.casefold() in clause.casefold() and re.search(r'(?:均|都|全部)(?:支持|具备|配备|搭载|提供|标注|是|有)', clause):
                if any(norm(feature) not in norm(title) for title in cited):
                    raise UnsupportedFact(f'不能把部分商品标题中的{feature}概括为所有商品共有，请只描述对应款。')
            if feature.casefold() in clause.casefold() and norm(feature) not in titles:
                raise UnsupportedFact(f'所引用标题未提供{feature}证据，不能据型号或常识推断；请说明无法确认。')
        for token in re.findall(r'\d+(?:\.\d+)?\s*(?:GB|TB|mAh|毫安时|小时|天|W|瓦|毫升|mL|升|瓶|罐|袋)|IP\d{2}',clause,re.I):
            if norm(token) not in titles:
                raise UnsupportedFact('回答中的参数'+token+'不在所引用标题中，请改为原文或说明资料未提供。')


def extractive_answer(evidence):
    rows=[]
    for pid, item in list(evidence.items())[:2]:
        price_key = "sampled_price_cents" if item.get("price_source") == "jd_phone_dataset" else "demo_price_cents"
        rows.append({**item, "id":pid, "price_cents":item.get("price_cents",item.get(price_key))})
    titles='；'.join(f'第{p.get("display_index",i)}款标题为“{p["title"][:50]}”'+
                   ((('，京东采集价' if p.get("price_source") == "jd_phone_dataset" else '，本地演示价')
                     + f'{p["price_cents"]/100:g}元') if p.get('price_cents') is not None else '') for i,p in enumerate(rows,1))
    return Decision(action='answer',reason='事实校验失败，使用原文答复',
        text=titles+'。这些是标题标注，性能、续航、成色和保修的实际情况仍需核实，不能据此作保证。',
        citations=[{'id':p['id'],'quote':p['title'][:50]} for p in rows])
