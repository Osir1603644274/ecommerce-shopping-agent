![拾物 · 电商前端与实时交互系统](../art/frontend.png)

[项目首页](../../../README.md) · [后端](../backend/README.md) · **前端** · [Agent](../agent/README.md)

在同一个工作区查看导购回答、商品卡片和执行过程。选中商品后，用户可进入订单预览并确认操作。

**技术栈**　React · TypeScript · Vite · SSE · Playwright

> **主流程**　发送需求 → 接收进度 → 查看商品与依据 → 预览并确认交易

[![多轮商品对比](https://raw.githubusercontent.com/Osir1603644274/Osir1603644274/main/shiwu/media/compare.gif)](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/media/compare.gif)

[首页](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/media/welcome.png)　 ·　 [本地商品](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/media/local-search.png)　 ·　 [依据展开](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/media/evidence.png)　 ·　 [商品对比](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/media/compare.png)

## 源码导航

| 模块 | 核心实现 | 源码 |
| --- | --- | --- |
| **商城入口** | 连接导购、历史会话与结算操作。 | [Shop.tsx](../../../frontend/src/Shop.tsx) |
| **流式交互** | 订阅本轮事件，断线后查询原任务状态。 | [导购页面](../../../frontend/src/SearchAgentV2.tsx) · [事件流](../../../frontend/src/lib/searchAgentStream.ts) |
| **执行轨迹** | 展示本轮实际步骤、模型输入输出、工具结果与耗时。 | [AgentInspector.tsx](../../../frontend/src/AgentInspector.tsx) |
| **交易交互** | 从商品卡片选择商品，进入确认流程。 | [商品卡片](../../../frontend/src/ShopProductCard.tsx) · [交易边界测试](../../../frontend/tests/guide-transaction-boundary.spec.ts) |

<details>
<summary>生成到一半断网，如何接上原来的回答？</summary>

页面先查询当前会话的任务快照。若任务已完成，直接展示结果。若同一任务仍在运行，页面按原任务编号重新订阅。切换会话后，旧订阅不能覆盖新页面。

[断线恢复测试](../../../frontend/tests/guide-stream-recovery.spec.ts) · [事件流单测](../../../frontend/src/lib/searchAgentStream.test.ts)

</details>

<details>
<summary>历史版本 · 聊天工作区</summary>

[流式处理](../../../frontend/src/lib/workspaceStream.ts) · [页面状态](../../../frontend/src/App.tsx) · [购物抽屉](../../../frontend/src/ShopDrawer.tsx) · [测试](../../../frontend/src/lib/workspaceStream.test.ts) · [旧版说明](../../../frontend/README.md)

[历史验收](../../architecture/chat-streaming-20260915/ACCEPTANCE.md) · [历史截图](../../assets/demo/chat-streaming-20260916.png)

</details>

[导购 V2 接入与复验](../../GUIDE_AGENT.md) · [历史演示](../../../README.md#小规模兼容-demo-启动) · [历史架构图](../../diagrams/current-architecture/README.md)
