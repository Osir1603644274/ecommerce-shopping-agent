# 拾物商城｜电商前端与实时交互系统

[项目首页](../../../README.md) · [后端](../backend/README.md) · **前端** · [Agent](../agent/README.md)

用户可以边读回答边浏览商品，在同一页面确认订单、查看支付结果。

**技术栈**　React · TypeScript · Vite · SSE

> **主流程**　发送需求 → 流式回答 → 浏览商品 → 确认订单 → 查看结果

| 模块 | 核心实现 | 源码 |
| --- | --- | --- |
| **流式回答** | 按事件序号合并正文，断线后重新订阅原任务。 | [SSE 处理](../../../frontend/src/lib/workspaceStream.ts) |
| **会话控制** | 区分断线、暂停和继续，恢复时保留已有回答。 | [页面状态](../../../frontend/src/App.tsx) |
| **交易交互** | 在抽屉中确认交易，保留原对话。 | [购物抽屉](../../../frontend/src/ShopDrawer.tsx) |

[查看验收记录](../../architecture/chat-streaming-20260915/ACCEPTANCE.md)　流式输出、暂停续写与断线重连

![导购对话中的正文流式输出](../../assets/demo/chat-streaming-20260916.png)

<details>
<summary>生成到一半断网，如何接上原来的回答？</summary>

```mermaid
flowchart LR
    A[发送问题] --> B[订阅本轮 SSE]
    B --> C[按序号合并正文]
    C --> D[渲染消息和商品]
    B -->|断线| E[重新订阅原 run]
    E --> F[恢复已有正文前缀]
    F --> C
```

- **断线重连**沿用原任务标识，恢复已收到的正文，按序号去重，避免重新发送购物请求。
- **主动暂停后继续**沿用已核验的证据和正文前缀，发起只读续写。已经提交的交易不会因暂停而撤销。

[对应测试](../../../frontend/src/lib/workspaceStream.test.ts) · [前端使用说明](../../../frontend/README.md)

</details>

[本地演示指南](../../../README.md#小规模兼容-demo-启动) · [完整架构](../../diagrams/current-architecture/README.md)
