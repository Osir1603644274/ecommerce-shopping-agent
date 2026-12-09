"""Regenerate the reviewed JD SKU bindings and source-linked Markdown model cards."""
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "datasets/knowledge/jd-phone-guide"
DATE = "2026-12-09"
VIVO = "https://www.vivo.com.cn/vivo/param/"
OPPO = "https://www.oppo.com/cn/smartphones/series-k/"
IT = "https://www.ithome.com/0/"
FIELDS = {"chip":"处理器", "refresh_rate":"屏幕最高刷新率", "battery":"电池容量",
          "gaming_fps":"游戏帧率", "gaming_claim":"游戏宣传", "surface_temperature":"表面温度", "battery_test":"续航实测"}
TYPES = {"official_spec":"官方规格", "press_spec":"媒体披露的规格", "manufacturer_claim":"厂商宣传",
         "independent_test":"第三方样机实测"}
# Explicit reviewed IDs. Version suffixes are significant; never infer bindings from partial title matches.
CATALOG = [
 ("iqoo-7","iQOO 7","100009989503 100017405448","骁龙 888",4000,120,VIVO+"iqoo7"),
 ("iqoo-8","iQOO 8","100024540670 10034531327942","骁龙 888",4350,120,VIVO+"iqoo8"),
 ("iqoo-8-pro","iQOO 8 Pro","100024540640 100024540706","骁龙 888 Plus",4500,120,VIVO+"iqoo8pro"),
 ("iqoo-neo5","iQOO Neo5","100018902008 100018902024","骁龙 870",4400,120,VIVO+"iqooneo5"),
 ("iqoo-neo5-lite","iQOO Neo5 活力版","100011414185 100021594704 100021594672 100021594694","骁龙 870",4500,144,VIVO+"iqooneo5lite"),
 ("iqoo-neo5s","iQOO Neo5S","10041895859687 100016864319 10041276140645","骁龙 888",4500,120,VIVO+"iqooneo5s"),
 ("iqoo-u5","iQOO U5","100030677466","骁龙 695",5000,120,VIVO+"iqoou5"),
 ("iqoo-z3","iQOO Z3","100022108766","骁龙 768G",4400,120,VIVO+"iqooz3"),
 ("iqoo-z5","iQOO Z5","100026330682 100014128449","骁龙 778G",5000,120,VIVO+"iqooz5"),
 ("iqoo-z5x","iQOO Z5x","100027638300","天玑 900",5000,120,VIVO+"iqooz5x"),
 ("vivo-s12","vivo S12","10042160721383 100029782958","天玑 1100",4200,90,VIVO+"s12"),
 ("vivo-t1","vivo T1","100014581613","骁龙 778G",5000,120,VIVO+"t1"),
 ("oppo-k9-pro","OPPO K9 Pro","100026379080","天玑 1200",4500,120,OPPO+"k9-pro/specs/"),
 ("oppo-k9s","OPPO K9s","100014951045","骁龙 778G",5000,120,OPPO+"k9s/specs/"),
 ("realme-gt-neo2","真我 GT Neo2","100014445625","骁龙 870",5000,120,"https://www.realme.com/cn/realme-gt-neo-2/specs"),
 ("redmi-k40","Redmi K40","100018640844 100011218625 100018640796 100018640834 100018640836","骁龙 870",4520,120,IT+"536/830.htm"),
 ("redmi-k40-gaming","Redmi K40 游戏增强版","100021211862 100021205488","天玑 1200",5065,120,IT+"549/215.htm"),
 ("huawei-nova8-se-4g","华为 nova 8 SE 4G","100016376331 100029707272","麒麟 710A",3800,None,IT+"588/844.htm"),
 ("huawei-nova9-4g","华为 nova 9 4G","100026797032 100026797012 100026796998 100014438283","骁龙 778G 4G",4300,120,IT+"577/145.htm"),
 ("apple-iphone13","Apple iPhone 13","100026667880 100026667910 100026667896 100014352525 100014352501 100014352543 100026667872 100026667884 10035736086423","A15 仿生",None,None,"https://support.apple.com/zh-cn/111872"),
]
PUBLISHED = {"529/485":"2021-01-11","553/639":"2021-05-26","593/628":"2021-12-20",
             "577/050":"2021-09-23","577/690":"2021-09-26","576/981":"2021-09-23","548/813":"2021-04-28"}
REVIEWS = {
 "iqoo-7":("529/485",[
     ("gaming_fps","平均 59.7 fps","《和平精英》流畅画质、极限帧率，Monster 模式，20 分钟，系统 1.8.16"),
     ("battery_test","电量下降 12%","《和平精英》最高画质、最高亮度及性能模式，30 分钟")]),
 "iqoo-neo5-lite":("553/639",[
     ("gaming_fps","平均 52.8 fps","《原神》最高特效、60 帧档，30 分钟，室温 25 ℃"),
     ("gaming_fps","平均 82 fps，曾降至 60 帧","《王者荣耀》最高特效、90 帧档，30 分钟，室温 25 ℃")]),
 "iqoo-neo5s":("593/628",[
     ("gaming_fps","GPU 渲染平均 43.81 fps，不含插帧","《原神》中高档画质，野外闲逛，高帧低功耗模式，早期测试固件，时长未明确"),
     ("surface_temperature","正面最高 41.8 ℃","《原神》高画质，30 分钟，早期测试固件，测温枪，室温未明确"),
     ("gaming_claim","官方宣称插帧后可运行 90 帧模式 100 分钟","《原神》厂商口径，IT之家转述。插帧不能视为原生帧率，环境未明确")]),
 "iqoo-z5":("577/050",[
     ("gaming_fps","平均 39.58 fps，观察到 40 帧限制","《原神》中高画质、60 帧档，清籁岛野外，约 20 分钟，室温约 24 ℃"),
     ("surface_temperature","背面最高 37.2 ℃","《原神》中高画质、60 帧档，实际限帧，约 20 分钟，室温约 24 ℃")]),
 "oppo-k9-pro":("577/690",[
     ("gaming_fps","平均 46.78 fps","《原神》中高画质、60 帧档，关闭动态模糊，野外战斗，约 20 分钟"),
     ("surface_temperature","正面最高略高于 40 ℃，背面不足 40 ℃","《原神》中高画质、60 帧档，关闭动态模糊，野外战斗，约 20 分钟，室温未明确")]),
 "realme-gt-neo2":("576/981",[
     ("gaming_fps","平均 49.06 fps","《原神》全高画质，GT Mode 2.0，15 分钟"),
     ("gaming_fps","平均 89.88 fps","《王者荣耀》最高画质，GT Mode 2.0，约 30 分钟"),
     ("battery_test","电量下降 11%","《王者荣耀》40 分钟，续航段未明确亮度和画质")]),
 "redmi-k40-gaming":("548/813",[
     ("gaming_fps","平均 46.4 fps","《原神》极高画质，60 帧档，关闭动态模糊，30 分钟，评测者观察到疑似 50 帧限制"),
     ("surface_temperature","背面最高 44.8 ℃","《原神》极高画质，60 帧档，关闭动态模糊，30 分钟，室温未明确"),
     ("gaming_fps","平均 90.1 fps","《王者荣耀》90 帧档，30 分钟，室温 20 ℃"),
     ("surface_temperature","后盖约 41 ℃","《王者荣耀》90 帧档，30 分钟，室温 20 ℃")]),
}


def aliases(name):
    for prefix, other in [("华为","HUAWEI"),("Redmi","红米"),("真我","realme"),("Apple","苹果")]:
        if name.startswith(prefix):
            return [name.replace(prefix,other), name.removeprefix(prefix).strip()]
    return ["vivo "+name] if name.startswith("iQOO") else [name.split(" ",1)[1]]


def make_model(record):
    key, name, ids, chip, battery, hz, url = record
    facts = []
    def add(field,value,authority,source,conditions):
        facts.append(dict(field=field,value=value,authority=authority,source_url=source,
                          checked_on=DATE,conditions=conditions))
    for field,value in [("chip",chip),("battery",f"{battery} mAh" if battery else None),
                        ("refresh_rate",f"{hz} Hz" if hz else None)]:
        if value:
            authority = "press_spec" if url.startswith(IT) else "official_spec"
            note = {"battery":"标示容量，双电芯按等效容量记录，不代表实测续航",
                    "refresh_rate":"屏幕支持上限，不代表游戏帧率","chip":"型号资料，未鉴定实物"}[field]
            add(field,value,authority,url,note)
    if key in REVIEWS:
        article, entries = REVIEWS[key]
        for field,value,conditions in entries:
            add(field,value,"manufacturer_claim" if field=="gaming_claim" else "independent_test",
                IT+article+".htm",conditions+"，资料发表于 "+PUBLISHED[article])
            facts[-1]["published_on"] = PUBLISHED[article]
    missing = sorted(set(FIELDS)-{"gaming_claim"}-{f["field"] for f in facts})
    return dict(model_key=key,name=name,aliases=aliases(name),item_ids=["jd:"+i for i in ids.split()],
                facts=facts,missing=missing,document=f"models/{key}.md")


def markdown(model):
    lines = ["# "+model["name"], "", "型号别名　"+"、".join(model["aliases"]),
             "", "京东商品编号　"+"、".join(model["item_ids"]), "", "资料复核于 "+DATE+"。京东商品服务仅提供历史采集价，当前售价未知。", ""]
    for kind, label in TYPES.items():
        lines += ["## "+label, ""]
        facts = [f for f in model["facts"] if f["authority"] == kind]
        for f in facts:
            lines += [f"- **{FIELDS[f['field']]}**　{f['value']}。{f['conditions']}。[来源]({f['source_url']})"]
        if not facts:
            lines.append("暂无已核验记录。")
        lines.append("")
    return "\n".join(lines+["未核实　"+"、".join(FIELDS[k] for k in model["missing"]),
                              "", "样机实测仅适用于当时的测试条件。游戏、画质、时长、室温或测温位置不同，不能据此比较散热优劣。",""])


def main():
    db = sqlite3.connect((ROOT/"jd-phone-backend/jd-phones.db").as_uri()+"?mode=ro",uri=True)
    try:
        rows = db.execute("select id,title,brand,specs from phones").fetchall()
        entries = {i:t for i,t,_,_ in rows}
        identities = {}
        for i,_,brand,raw in rows:
            spec = json.loads(raw)
            payload = [brand,spec.get("商品名称"),spec.get("CPU型号")]
            identities["jd:"+i] = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
    finally:
        db.close()
    models = [make_model(r) for r in CATALOG]
    mapping = {}
    for model in models:
        for item in model["item_ids"]:
            raw_id = item.removeprefix("jd:")
            if raw_id not in entries or item in mapping:
                raise ValueError(item)
            mapping[item] = model["model_key"]
    hashes = {"jd:"+k:hashlib.sha256(title.encode()).hexdigest() for k,title in entries.items()}
    previous = DEST/"index.json"
    if previous.exists():
        old = json.loads(previous.read_text(encoding="utf8"))
        prior = old["title_sha256"]
        changed = [item for item in mapping if item in prior and
                   (hashes[item]!=prior[item] or old.get("identity_sha256",{}).get(item,identities[item])!=identities[item])]
        if changed:
            raise ValueError(f"Review changed titles before rebinding {changed}")
    (DEST/"models").mkdir(parents=True,exist_ok=True)
    for model in models:
        (DEST/model["document"]).write_text(markdown(model),encoding="utf8",newline="\n")
    result = dict(date=DATE,models=models,bindings=mapping,pending=sorted(hashes.keys()-mapping.keys()),
                  title_sha256=hashes,identity_sha256={i:identities[i] for i in mapping})
    previous.write_text(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf8",newline="\n")
    guide = ["# 京东手机选购资料", "",
             f"{DATE} 更新。{len(entries)} 条京东商品中有 {len(mapping)} 条已绑定至 {len(models)} 个机型，另有 {len(result['pending'])} 条待核验。", "",
             "商品编号仅用于定位卖家标示的硬件版本。请求时核对标题、品牌、商品名称和处理器字段，发生变化即停止绑定。京东商品服务仅提供历史采集价，当前售价未知。", "",
             "## 机型索引", "", "| 机型 | 京东商品数 | 第三方实测项目 |", "| --- | ---: | --- |"]
    for model in models:
        tests = dict.fromkeys(FIELDS[f["field"]] for f in model["facts"] if f["authority"]=="independent_test")
        guide.append(f"| [{model['name']}]({model['document']}) | {len(model['item_ids'])} | {'、'.join(tests) or '暂无'} |")
    guide += ["", "## 使用与复核", "",
              "- 通过 `search_phone_knowledge` 按型号或用途检索。通过 `get_phone_knowledge` 一批读取最多 50 个京东商品 ID 的资料。两者均可限定候选范围。",
              "- 第三方实测只代表该评测样机。游戏版本、画质、时长、环境温度或测温位置不一致时，不给出散热排名。厂商宣传单独列示。",
              "- 在仓库根目录运行 `python scripts/build_jd_phone_wiki.py` 重建文档和索引。需要本地京东手机库。运行 `python -m pytest -q tests/test_guide_phone_wiki.py` 复核绑定、版本和工具。",
              "- [结构化索引](index.json) 保留完整绑定、标题摘要和待核验编号。", ""]
    (DEST/"README.md").write_text("\n".join(guide),encoding="utf8",newline="\n")
    print(len(models),"models",len(mapping),"mapped",len(result["pending"]),"pending")


if __name__ == "__main__":
    main()
