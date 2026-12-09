# 拾物商城｜高并发交易与订单履约系统

[项目首页](../../../README.md) · **后端** · [前端](../frontend/README.md) · [Agent](../agent/README.md)

用 Spring Boot、Spring Cloud Gateway、MySQL、Redis 和 Kafka 实现订单创建、库存预占与异步履约。商品、交易和库存各自维护数据，交易服务负责协调下单结果。

## 下单时，库存已经扣了，回执却丢了怎么办？

```mermaid
sequenceDiagram
    participant T as 交易服务
    participant I as 库存服务
    T->>T: 保存预占意图和命令 ID
    T->>I: 按命令 ID 预占库存
    I->>I: 同一事务保存库存变化和回执
    I--xT: 回执丢失
    T->>I: 用原命令 ID 查询回执
    I-->>T: 返回已记录的预占结果
    T->>T: 按已确认结果推进订单
```

网络超时只能说明调用方没收到结果。交易端保留原命令 ID，先查回执。库存服务仍不可用时，保留结果未知状态，避免换新编号再次扣减。

## 源码与验证

| 关注点 | 源码入口 |
| --- | --- |
| 从下单请求追到库存操作 | [OrderService.java](../../../backend/src/main/java/com/example/locallife/ordering/OrderService.java) |
| 从本地事件追到消息投递 | [OutboxRelay.java](../../../backend/src/main/java/com/example/locallife/integration/OutboxRelay.java) |
| 检查重复投递如何处理 | [InboxClaimService.java](../../../backend/src/main/java/com/example/locallife/integration/InboxClaimService.java) |

[独立服务验收记录](../../architecture/microservices-release-20260915/RELEASE.md)覆盖库存回包丢失、JVM 中断和原键恢复。商品与交易各运行两个实例，三个业务库共用同一 MySQL 实例。

![演示环境中的模拟支付结果](../../assets/demo/commerce-demo-paid.png)

## 本地体验

按[根目录的小规模 Demo 说明](../../../README.md#小规模兼容-demo-启动)配置 Docker、PowerShell 7 和模型密钥，在仓库根目录执行 `pwsh -File ./scripts/commerce-demo.ps1 start`，再用 `health` 和 `smoke` 检查服务。演示使用模拟支付。
