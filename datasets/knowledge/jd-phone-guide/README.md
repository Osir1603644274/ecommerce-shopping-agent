# 京东手机选购资料

2026-12-09 更新。203 条京东商品中有 48 条已绑定至 20 个机型，另有 155 条待核验。

商品编号仅用于定位卖家标示的硬件版本。请求时核对标题、品牌、商品名称和处理器字段，发生变化即停止绑定。京东商品服务仅提供历史采集价，当前售价未知。

## 机型索引

| 机型 | 京东商品数 | 第三方实测项目 |
| --- | ---: | --- |
| [iQOO 7](models/iqoo-7.md) | 2 | 游戏帧率、续航实测 |
| [iQOO 8](models/iqoo-8.md) | 2 | 暂无 |
| [iQOO 8 Pro](models/iqoo-8-pro.md) | 2 | 暂无 |
| [iQOO Neo5](models/iqoo-neo5.md) | 2 | 暂无 |
| [iQOO Neo5 活力版](models/iqoo-neo5-lite.md) | 4 | 游戏帧率 |
| [iQOO Neo5S](models/iqoo-neo5s.md) | 3 | 游戏帧率、表面温度 |
| [iQOO U5](models/iqoo-u5.md) | 1 | 暂无 |
| [iQOO Z3](models/iqoo-z3.md) | 1 | 暂无 |
| [iQOO Z5](models/iqoo-z5.md) | 2 | 游戏帧率、表面温度 |
| [iQOO Z5x](models/iqoo-z5x.md) | 1 | 暂无 |
| [vivo S12](models/vivo-s12.md) | 2 | 暂无 |
| [vivo T1](models/vivo-t1.md) | 1 | 暂无 |
| [OPPO K9 Pro](models/oppo-k9-pro.md) | 1 | 游戏帧率、表面温度 |
| [OPPO K9s](models/oppo-k9s.md) | 1 | 暂无 |
| [真我 GT Neo2](models/realme-gt-neo2.md) | 1 | 游戏帧率、续航实测 |
| [Redmi K40](models/redmi-k40.md) | 5 | 暂无 |
| [Redmi K40 游戏增强版](models/redmi-k40-gaming.md) | 2 | 游戏帧率、表面温度 |
| [华为 nova 8 SE 4G](models/huawei-nova8-se-4g.md) | 2 | 暂无 |
| [华为 nova 9 4G](models/huawei-nova9-4g.md) | 4 | 暂无 |
| [Apple iPhone 13](models/apple-iphone13.md) | 9 | 暂无 |

## 使用与复核

- 通过 `search_phone_knowledge` 按型号或用途检索。通过 `get_phone_knowledge` 一批读取最多 50 个京东商品 ID 的资料。两者均可限定候选范围。
- 第三方实测只代表该评测样机。游戏版本、画质、时长、环境温度或测温位置不一致时，不给出散热排名。厂商宣传单独列示。
- 在仓库根目录运行 `python scripts/build_jd_phone_wiki.py` 重建文档和索引。需要本地京东手机库。运行 `python -m pytest -q tests/test_guide_phone_wiki.py` 复核绑定、版本和工具。
- [结构化索引](index.json) 保留完整绑定、标题摘要和待核验编号。
