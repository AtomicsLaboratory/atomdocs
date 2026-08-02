# AtomDocs

AtomDocs 是本地优先的文档工程编译器。此目录是 AtomDocs 产品实现的 canonical 根，同时保持两个
可独立构建、测试和发布的 distribution：

- [`core/`](core/)：`atomdocs` SDK、本地编译实现与插件合同；
- [`cli/`](cli/)：`atomdocs-cli` distribution 与 `atomdocs` console script。

Core 与 CLI 的共同产品身份不意味着合并分发边界。CLI 只能依赖 Core 顶层公开 API；两个目录分别
拥有构建元数据和 wheel。Renderer 与 Domain Plugin 仍是产品根之外的独立下游 distribution。

使用方法见 [AtomDocs 入门指南](../../docs/atomdocs/getting-started.md)，编译架构见
[AtomDocs 编译器正向架构](../../docs/architecture.md)。
