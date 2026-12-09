# 导购故障矩阵

在仓库根目录运行。需要 Python 3.12 项目测试环境、PowerShell、JDK 21 和已缓存后端依赖的 Maven 3.9。默认使用 `JAVA_HOME` 和 PATH 中的 `mvn`，可传 `-JavaHome`、`-Maven`。输出放在系统临时目录。

```powershell
$agent = python tests/guide_fault_matrix/run_agent.py | Select-Object -Last 1
$ledger = ./tests/guide_fault_matrix/run_java.ps1 | Select-Object -Last 1
python tests/guide_fault_matrix/summarize.py $agent $ledger
```

Agent 真实中断子进程，用固定模型和模拟工具、会话、任务存储验证恢复。Java 在临时副本中运行实际命令服务，模拟订单、库存、支付和退款账本，按原键去重。无真实交易。

两组分别从首次查状态、注入异常开始计时。仅将命中的可恢复样本计入恢复率，仅对其中恢复成功的样本计算最近秩 P95。小样本 P95 等于最大值，不代表线上延迟。
