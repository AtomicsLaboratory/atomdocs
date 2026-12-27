# AtomDocs

AtomDocs 是本地优先的文档工程编译器。此目录是 AtomDocs 产品实现的 canonical 根，同时保持两个
可独立构建、测试和发布的 distribution：

- [`core/`](core/)：`atomdocs` SDK、本地编译实现与插件合同；
- [`cli/`](cli/)：`atomdocs-cli` distribution 与 `atomdocs` console script。

Core 与 CLI 共享 AtomDocs 产品身份，同时保持独立分发边界。CLI 只依赖 Core 顶层公开 API；两个目录
分别拥有构建元数据和 wheel。Renderer 与 Domain Plugin 是产品根之外的独立下游 distribution。

[文档摄入扩展](../../plugins/document-ingestion/README.md) 承担 PDF、DOCX、XLSX 的格式读取及材料投影。Core 通过 `MaterialProjectionRequest` 和 Domain Plugin 的 `material_projectors` 调用扩展，具体格式及解析库由扩展独立分发。

使用方法见 [AtomDocs 入门指南](../../docs/atomdocs/getting-started.md)，编译架构见
[AtomDocs 编译器正向架构](../../docs/architecture.md)。

Connector 使用其他业务模块、配置或依赖锁文件时，通过 `DomainPlugin.connector_dependencies` 按 handler 声明对应的 `Path` 元组。Core 将这些文件的指纹纳入增量构建配置，依赖改变后重新执行 Connector。声明路径须存在，并对应已注册的 handler。
