# 拾物商城｜智能导购 Agent 与任务执行框架

[项目首页](../../../README.md) · [后端](../backend/README.md) · [前端](../frontend/README.md) · **Agent**

导购助手根据多轮需求选择检索、追问或比较。涉及交易时，先生成预览，由用户确认。

**技术栈**　Python · FastAPI · LangGraph · ReAct

> **主流程**　理解需求 → 选择动作 → 校验并执行 → 核对证据 → 回复或继续检索

| 模块 | 核心实现 | 源码 |
| --- | --- | --- |
| **多轮指代** | 按上轮商品的展示顺序理解“第二款”。 | [ReferenceContext](../../../agent/app/reference_context.py) |
| **行动决策** | 结合当前需求和工具结果选择下一步。 | [ReAct 策略](../../../agent/app/graph/nodes/react_policy.py) |
| **交易确认** | 核对商品范围和用户确认后调用交易服务。 | [交易运行时](../../../agent/app/transaction_agent/runtime.py) |

[查看验收记录](../../../agent/evaluation/reference_context_real_ui_v2_20260901_v1/REPORT.md)　商品序号、追问和比较后的候选复用

![导购执行流程演示](../../assets/demo/agent-flow-desktop.png)

<details>
<summary>用户说“第二款”，如何确保选中的是他看到的商品？</summary>

```mermaid
flowchart TD
    A[本轮问题和上轮展示顺序] --> B[构建上下文并解析指代]
    B --> C[模型选择下一步]
    C -->|指代不清| D[向用户追问]
    C -->|需要商品证据| E[校验参数并检索或读取商品]
    E --> F[更新候选和证据]
    F -->|需要继续判断| C
    F -->|证据充分| G[返回结果]
    C -->|交易请求| H[校验候选范围并生成预览]
    H -->|用户确认| I[调用 Java 交易服务]
```

商品序号依赖用户看到的列表。比较结束后，服务端按最新任务版本重新签发候选回执，保留原展示顺序。下一轮根据这份回执解析序号，避免把新的检索排名当成用户所指的商品。

[TaskState](../../../agent/app/task_state.py) · [校验逻辑](../../../agent/app/validator.py) · [检索工具](../../../agent/app/domains/ecommerce/tools.py) · [指代测试](../../../agent/tests/test_reference_context.py)

</details>

[本地演示指南](../../../README.md#小规模兼容-demo-启动) · [完整架构](../../diagrams/current-architecture/README.md)
