# 拾物商城导购 Agent

[模块入口](demo/agent/README.md) · [运行循环](../agent/app/search_agent_v2/runtime.py) · [工具调度](../agent/app/search_agent_v2/guide_mcp.py) · [检查点](../agent/app/search_agent_v2/checkpoint.py)

## 一次选购怎样执行

| 用户任务 | 实际动作 | 证据边界 |
| --- | --- | --- |
| 查询京东有没有华为手机 | 规划后直接查询 Go 手机目录 | 显示历史采集价，跳过选购指南与知识库 |
| 京东 3000 元以内适合打游戏的手机 | 规划时同时选择搜索和加载指南。按预算查商品，批量匹配机型，模型选择商品和证据编号 | 程序校验商品与引用的归属，展示测试条件和来源，不用商品标题推断帧率 |
| 刚才推荐的前三款，哪款散热最好 | 按展示顺序读取三个 ID，批量查一次机型资料 | 缺少同条件实测时明确说明无法排名 |
| 找苹果手机 → 一千元以下 → 适合打游戏的 | 更新购物约束，用之前的品牌、预算和新增用途再次检索 | 评测同时检查模型提议、实际筛选参数和商品价格，禁止擅加成色 |

模型每轮最多使用 4 次业务工具。加载 [手机选购指南](../agent/skills/phone-buying-guide/SKILL.md) 单独计数。工具有各自的超时保护，用户可暂停或取消。服务按任务版本保存读操作结果，重启后由原会话查询触发恢复。重复读取检查点仍计入该轮逻辑预算。最新报价需要重新核对。

[手机 Wiki](../datasets/knowledge/jd-phone-guide/README.md) 以机型为单位。首批核对 203 条历史商品，其中 48 条对应 20 款机型，155 条保留待核验。标题、品牌和型号特征变化会使绑定失效。[资料审计](../datasets/knowledge/jd-phone-guide/AUDIT.md) 区分官方规格、厂商宣传及独立实测。

## 本地接入

Python 3.12 依赖见 [pyproject.toml](../agent/pyproject.toml)。在仓库根目录运行，建议先用独立虚拟环境安装依赖。未配置完整数据时，可先运行不依赖模型和商品库的测试。

```powershell
python -m pip install -e ./agent pytest
python -m pytest -q tests/test_guide_selection.py tests/test_guide_skills_planning.py tests/test_search_agent_v2_java_mcp.py tests/test_search_agent_v2_recovery.py
```

- Java 商品服务通过本地网关提供商品筛选、批量资料、批量报价、购买视图与本人订单。设置 `GUIDE_JAVA_TRANSPORT=mcp` 后，启动 `agent.app.commerce_app:app` 时自动建立仅监听本机的 Streamable HTTP 服务，复用连接和工具清单。设置 `direct` 可对照原调用路径。订单身份只来自当前请求。工具清单没有下单、支付或退款操作。
- [Go 手机目录](../jd-phone-backend/main.go) 采用 stdio。使用 Go 1.26，在 `jd-phone-backend` 目录执行 `go test ./...` 和 `go build -o bin/jd-phone-mcp.exe .`。使用有权处理的目录数据运行 `bin/jd-phone-mcp.exe import -csv-dir <目录> -db jd-phones.db`，字段见 [导入器](../jd-phone-backend/import.go)。可用 `JD_PHONE_MCP_BIN` 和 `JD_PHONE_MCP_DB` 指定运行路径。
- [Wiki MCP](../agent/app/search_agent_v2/phone_wiki.py) 提供 `search_phone_knowledge` 和 `get_phone_knowledge`。可按型号查资料。按商品 ID 查询需对应的目录快照，缺失时不推断映射。
- 交易由页面引导确认。回执不明时沿用原业务键，处于待确认状态时不宣称成功。恢复实验分开记录已提交的结果和未提交的请求。

## 复验方法与样本边界

以下命令用于具备完整本地资产的 Windows 环境。仓库不附原始商品库、检索索引、模型权重、私人配置或用户会话。完整评测需要本地 Java 网关、已绑定的商品数据与报价、Redis、Go 手机目录、Qwen3-4B-Instruct-2507 GGUF 和配套规划 LoRA。用环境变量指定 `SEARCH_AGENT_V2_DATA`、`SEARCH_AGENT_V2_FAST_DATA`、`SEARCH_AGENT_V2_QWEN` 和 `SEARCH_AGENT_V2_PLANNING_LORA`。模型和索引的本机默认路径见评测脚本。

```powershell
$out = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
python scripts/verify_guide_java_mcp.py "$out/java.json" --repeats 20
python scripts/verify_guide_agent_transport.py $out.FullName --pairs 20
python scripts/verify_guide_phone_loop.py $out.FullName
python tests/verify_guide_process_recovery.py
```

- **配对实验**。预热后交替执行“1000 元以下苹果手机”。20 对的卡片顺序、价格、约束及逻辑工具次数全部一致。整轮 P95 直连 4.043 秒，MCP 4.132 秒。该实验只覆盖同一条查询。工具单测另计，四类只读工具每类 20 对，比较结果忽略报价时间戳。
- **任务回归**。两组使用相同的 3 个任务、6 轮输入，按任务内所有轮次通过计分。京东路径都使用 Go MCP，只有本地商品查询切换 Java 调用方式。每次保存逐轮判断、耗时、工具次数和资产摘要。
- **进程恢复**。固定规划输出，使用真实 Go MCP 和临时 Redis，在规划后、工具返回后、会话已提交但回答尚未发布时终止进程。三个断点恢复后各得到相同顺序的 6 张卡片，均只执行一次目录查询。耗时从恢复后首次查询任务状态起算，不含进程重启时间。

## 回归与故障记录

首次任务抽样中，直连组通过 6/6 轮，MCP 组通过 5/6 轮。失败发生在京东追问，模型读对了三款商品却漏选指南，最终只复述标题。京东在两组都走 Go 服务，无法把这次差异归因于 Java 接入。现已为需要实测数据的京东详情动作添加技能约束。复测中两组均通过 3/3 个任务、6/6 轮，每组调用业务工具 10 次、加载指南 2 次。按最近秩计算的整轮 P95 分别为 8.074 秒和 8.226 秒，每组仅 6 轮，均为该组最大值。

[故障矩阵与复跑命令](../tests/guide_fault_matrix/README.md) 分开验证两个边界。固定模型与模拟工具的 Agent 进程实验中，5 个样本排除主动取消和版本冲突各 1 个，剩余 3 个恢复成功。Java 命令服务和模拟账本覆盖 18 个场景，其中 9 个可恢复场景均恢复，另有 3 个认领后尚未提交、3 个持续不可用、3 个明确拒绝，均未误报成功。未向真实订单或支付渠道发起写入。
