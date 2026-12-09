![拾物商城 · 从多轮选购到订单履约](docs/demo/art/home.png)

[项目图册](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/overview.pdf)　 ·　 [无声演示](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/media/demo.mp4)　 ·　 [工程实录](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/README.md)

**拾物** 是我独立开发的电商项目。用户可以在对话里补充预算、比较商品、追问推荐依据。对可购买的本地商品，用户确认后才进入交易流程。京东手机目录只用于选购对比，价格为历史采集价。

| 从这里进入 | 一个值得追踪的问题 | 对应实现 |
| --- | --- | --- |
| **[交易后端](docs/demo/backend/README.md)** | 库存已预占，回执却丢了，怎样避免再扣一次？ | 原命令回查、事务消息、履约去重 |
| **[导购 Agent](docs/demo/agent/README.md)** | 用户说“前三款”，如何还原他看到的顺序？ | 购物状态、工具选择、证据校验 |
| **[商城前端](docs/demo/frontend/README.md)** | 对话流中断后，怎样接回原任务？ | SSE、任务回查、执行轨迹 |

[![京东手机选购演示，查看商品与实测来源](https://raw.githubusercontent.com/Osir1603644274/Osir1603644274/main/shiwu/media/guide.gif)](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/media/guide.png)

## 从一条需求读源码

以“京东 3000 元以内适合打游戏的手机”为例。

1. [前端](frontend/src/Shop.tsx) 提交需求，按任务编号接收进度和回答。
2. [导购 Agent](agent/app/search_agent_v2/runtime.py) 提取预算与用途，按需加载[手机选购指南](agent/skills/phone-buying-guide/SKILL.md)，调用 [Go 手机目录](jd-phone-backend/catalog.go) 筛选候选。
3. [手机 Wiki](datasets/knowledge/jd-phone-guide/README.md) 按商品编号核对机型。推荐理由附上实测条件与来源。京东目录中的价格为历史采集价。

京东目录仅供查询。选择商城内可购买的商品时，[Java 商品服务](backend/src/main/java/com/example/locallife/product/ProductSourceResolutionController.java) 批量核对报价，用户在页面确认交易。

[导购 V2 接入与复验](docs/GUIDE_AGENT.md) · [执行轨迹](frontend/src/AgentInspector.tsx) · [恢复测试](tests/test_search_agent_v2_recovery.py) · [公开仓库](https://github.com/Osir1603644274/ecommerce-shopping-agent)

## 设计与实验

- [系统架构](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/diagrams/system.svg) · [秒杀建单与到期积压](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/01-flash-sale.md) · [缓存竞态](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/03-cache.md)
- [工具决策](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/05-agent-loop.md) · [混合检索与 MCP](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/06-retrieval-mcp.md) · [中断恢复](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/08-recovery.md)

## 验证

在仓库根目录使用 Python 3.12 和独立虚拟环境运行以下测试。无需下载模型或原始商品库，依赖本地快照的用例会明确跳过。

```sh
python -m pip install -e ./agent pytest
python -m pytest -q tests/test_guide_phone_wiki.py tests/test_guide_selection.py tests/test_guide_skills_planning.py tests/test_search_agent_v2_java_mcp.py
```

完整导购需要另行配置模型、检索索引和服务。公开版提供源码、合成测试与带来源的机型资料，不附原始商品库或模型权重。

## 小规模兼容 Demo 启动

[历史演示与启动说明](docs/demo/README.md) 对应早期聊天与模拟交易流程。当前导购 V2 的运行条件见[接入指南](docs/GUIDE_AGENT.md#本地接入)。

<details>
<summary>历史版本与验收资料</summary>

- [公开仓库与运行指南](docs/PUBLIC_REPOSITORY_GUIDE.md) · [历史架构图](docs/diagrams/current-architecture/README.md) · [功能与证据索引](docs/FEATURE_EVIDENCE_INDEX.md)
- [历史数据集说明](datasets/README.md) · [资产总账](datasets/ASSETS.md) · [资料目录](datasets/ALL_LOCATIONS.md)
- [微服务发布记录](docs/architecture/microservices-release-20260915/RELEASE.md) · [合并验收](docs/acceptance/merged-commerce-2026-09-09.md) · [早期聊天验收](docs/architecture/chat-streaming-20260915/ACCEPTANCE.md)
- [旧版聊天截图](docs/assets/demo/chat-streaming-20260916.png) · [旧版演示录像](docs/assets/demo/commerce-demo-walkthrough.gif)
- [早期 Demo 自审](docs/acceptance/commerce-demo-and-public-repository-governance-2026-09-03.md) · [首次 GitHub 发布验收](docs/acceptance/github-publication-and-demo-2026-09-03.md)

</details>
