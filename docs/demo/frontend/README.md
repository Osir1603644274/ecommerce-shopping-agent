# 拾物商城｜电商前端与实时交互系统

[项目首页](../../../README.md) · [后端](../backend/README.md) · **前端** · [Agent](../agent/README.md)

用 React、TypeScript 和 Vite 构建购物页面。用户可以在对话中查看商品，打开交易抽屉确认订单，再回到原对话查看生成进度。

![导购对话中的正文流式输出](../../assets/demo/chat-streaming-20260916.png)

## 生成到一半断网，如何接上原来的回答？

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

## 源码与验证

从 [SSE 处理](../../../frontend/src/lib/workspaceStream.ts) 和 [对应测试](../../../frontend/src/lib/workspaceStream.test.ts) 看事件处理，再看 [页面状态](../../../frontend/src/App.tsx) 和 [购物抽屉](../../../frontend/src/ShopDrawer.tsx)。

[浏览器验收记录](../../architecture/chat-streaming-20260915/ACCEPTANCE.md)中，两次真实请求分别收到 19 和 73 个非空正文帧，展示 6 和 3 张商品卡。帧数表示网络交付批次。

在前端目录安装依赖后可运行 `npm test`。详见[前端使用说明](../../../frontend/README.md)。

## 本地体验

按[根目录的小规模 Demo 说明](../../../README.md#小规模兼容-demo-启动)配置 Docker、PowerShell 7 和模型密钥，在仓库根目录执行 `pwsh -File ./scripts/commerce-demo.ps1 start`，再用 `health` 和 `smoke` 检查服务。演示使用模拟支付。
