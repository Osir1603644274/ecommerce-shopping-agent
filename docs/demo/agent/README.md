# 拾物商城｜智能导购 Agent 与任务执行框架

[项目首页](../../../README.md) · [后端](../backend/README.md) · [前端](../frontend/README.md) · **Agent**

用 Python、FastAPI 和 LangGraph 组织多轮购物任务。模型根据需求和工具结果决定下一步，程序负责校验候选范围、执行工具并保存任务进度。

## 用户说“第二款”，如何确保选中的是他看到的商品？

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

## 源码与验证

| 问题 | 源码入口 |
| --- | --- |
| 如何维护需求与商品引用？ | [TaskState](../../../agent/app/task_state.py) · [ReferenceContext](../../../agent/app/reference_context.py) |
| 如何决定下一步并校验动作？ | [ReAct 策略](../../../agent/app/graph/nodes/react_policy.py) · [校验逻辑](../../../agent/app/validator.py) |
| 如何查商品、提交交易？ | [检索工具](../../../agent/app/domains/ecommerce/tools.py) · [交易运行时](../../../agent/app/transaction_agent/runtime.py) |

[真实浏览器指代回归](../../../agent/evaluation/reference_context_real_ui_v2_20260901_v1/REPORT.md)记录了焦点与序号联合引用、比较后复用候选两类问题。可从[指代测试](../../../agent/tests/test_reference_context.py)查看具体用例。

![导购执行流程演示](../../assets/demo/agent-flow-desktop.png)

## 本地体验

按[根目录的小规模 Demo 说明](../../../README.md#小规模兼容-demo-启动)配置 Docker、PowerShell 7 和模型密钥，在仓库根目录执行 `pwsh -File ./scripts/commerce-demo.ps1 start`，再用 `health` 和 `smoke` 检查服务。演示使用模拟支付。
