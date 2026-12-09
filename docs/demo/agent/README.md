![拾物 · 智能导购 Agent 与任务执行框架](../art/agent.png)

[项目首页](../../../README.md) · [后端](../backend/README.md) · [前端](../frontend/README.md) · **Agent**

导购助手保留多轮购物条件，结合商品信息决定搜索、追问或比较。用户可以在页面查看每次工具调用和回答依据。

**技术栈**　Python · FastAPI · MCP · Qwen3-4B

> **主流程**　构建上下文 → 模型选择动作 → 校验与执行 → 根据证据继续检索或回答

[![模型输入、工具调用和证据轨迹](https://raw.githubusercontent.com/Osir1603644274/Osir1603644274/main/shiwu/media/loop.gif)](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/media/loop.gif)

[工具选择](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/05-agent-loop.md)　 ·　 [检索与 MCP](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/06-retrieval-mcp.md)　 ·　 [记忆与指代](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/07-memory.md)　 ·　 [检查点恢复](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/08-recovery.md)

## 源码导航

| 模块 | 核心实现 | 源码 |
| --- | --- | --- |
| **多轮决策** | 保留预算和品牌，按已展示的商品顺序解析“第二款”。 | [需求更新](../../../agent/app/search_agent_v2/requirements.py) · [执行循环](../../../agent/app/search_agent_v2/runtime.py) |
| **工具调度** | 根据任务加载选购指南，调用 Java 商品服务或 Go 手机目录。 | [Skill 加载](../../../agent/app/search_agent_v2/skills.py) · [只读工具](../../../agent/app/search_agent_v2/guide_mcp.py) |
| **证据核验** | 批量匹配机型，核对推荐商品与实测依据。 | [手机 Wiki](../../../agent/app/search_agent_v2/phone_wiki.py) · [推荐校验](../../../agent/app/search_agent_v2/phone_selection.py) |
| **中断恢复** | 按任务版本读取检查点，复用已确认的步骤。 | [检查点](../../../agent/app/search_agent_v2/checkpoint.py) · [恢复测试](../../../tests/test_search_agent_v2_recovery.py) |

<details>
<summary>“刚才推荐的前三款，哪款散热最好？”</summary>

从上轮展示列表取前三件商品，按编号批量核对机型，再查阅温度实测。若游戏负载、室温、测试时长或测温位置不同，回答会说明证据不足，避免直接按温度排名。

[机型资料](../../../datasets/knowledge/jd-phone-guide/README.md) · [证据校验测试](../../../tests/test_guide_selection.py)

</details>

<details>
<summary>历史版本 · LangGraph 与 ReAct</summary>

[指代上下文](../../../agent/app/reference_context.py) · [早期策略](../../../agent/app/graph/nodes/react_policy.py) · [交易运行时](../../../agent/app/transaction_agent/runtime.py) · [验收记录](../../../agent/evaluation/reference_context_real_ui_v2_20260901_v1/REPORT.md) · [演示截图](../../assets/demo/agent-flow-desktop.png)

[任务状态](../../../agent/app/task_state.py) · [校验逻辑](../../../agent/app/validator.py) · [检索工具](../../../agent/app/domains/ecommerce/tools.py) · [指代测试](../../../agent/tests/test_reference_context.py)

</details>

[导购 V2 接入与复验](../../GUIDE_AGENT.md) · [历史演示](../../../README.md#小规模兼容-demo-启动) · [历史架构图](../../diagrams/current-architecture/README.md)
