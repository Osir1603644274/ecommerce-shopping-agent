![拾物 · 高并发交易与订单履约系统](../art/backend.png)

[项目首页](../../../README.md) · **后端** · [前端](../frontend/README.md) · [Agent](../agent/README.md)

交易服务跟踪库存预占、支付和履约，网络超时后可按原业务编号回查结果。

**技术栈**　Java · Spring Boot · Spring Cloud Gateway · MySQL · Redis · RocketMQ

> **主流程**　确认下单 → 预占库存 → 创建订单 → 支付成功 → 异步履约

[![秒杀建单流程](https://raw.githubusercontent.com/Osir1603644274/Osir1603644274/main/shiwu/diagrams/flash-sale.svg)](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/diagrams/flash-sale.svg)

[秒杀建单](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/01-flash-sale.md)　 ·　 [支付恢复](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/02-payment-recovery.md)　 ·　 [缓存竞态](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/03-cache.md)　 ·　 [目录筛选 SQL](https://github.com/Osir1603644274/Osir1603644274/blob/main/shiwu/notes/04-sql.md)

## 源码导航

| 模块 | 核心实现 | 源码 |
| --- | --- | --- |
| **导购查询** | 按条件筛选商品，批量解析商品编号。 | [条件筛选](../../../backend/src/main/java/com/example/locallife/product/GuideCatalogController.java) · [批量查询](../../../backend/src/main/java/com/example/locallife/product/ProductSourceResolutionController.java) |
| **秒杀建单** | Redis 与 Lua 预扣活动名额，通过 RocketMQ 异步处理库存命令。 | [资格与名额](../../../backend/src/main/resources/scripts/flash_sale_purchase.lua) · [库存消息](../../../backend/src/main/java/com/example/locallife/flashsale/FlashSaleStockRocketMq.java) |
| **库存预占** | 回执丢失时按原命令 ID 回查，避免重复扣减。 | [OrderService.java](../../../backend/src/main/java/com/example/locallife/ordering/OrderService.java) |
| **事件投递** | 订单变更和待发送事件一起提交，后台负责投递。 | [OutboxRelay.java](../../../backend/src/main/java/com/example/locallife/integration/OutboxRelay.java) |
| **履约去重** | 消费前检查事件处理记录，识别重复投递。 | [InboxClaimService.java](../../../backend/src/main/java/com/example/locallife/integration/InboxClaimService.java) |

<details>
<summary>下单时，库存已经扣了，回执却丢了怎么办？</summary>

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

</details>

[历史微服务验收](../../architecture/microservices-release-20260915/RELEASE.md) · [旧版模拟支付截图](../../assets/demo/commerce-demo-paid.png)

[导购 V2 接入与复验](../../GUIDE_AGENT.md) · [历史演示](../../../README.md#小规模兼容-demo-启动) · [历史架构图](../../diagrams/current-architecture/README.md)
