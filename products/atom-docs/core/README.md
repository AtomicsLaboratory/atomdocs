# AtomDocs Core

`atomdocs` 是独立 Python SDK distribution，提供 Ingestion、Data、Composition 与 Publication
的公开合同、本地编译编排、Quality Gate 证据和插件发现。CLI 与生产格式 Renderer 使用独立
distribution。

```python
from atomdocs import build, validate

result = build("./my-report")
print(result.content.fingerprint)
for profile_id, artifact in result.artifacts.items():
    print(profile_id, artifact.path, artifact.fingerprint)
```

`validate("./my-report")` 执行同一条 Ingestion → Data → Composition → Publication 路径并返回按
Profile 寻址的 `TargetDocument`，但不创建或替换 Artifact。预期失败通过
`AtomDocsError.diagnostic` 暴露版本化 code、Layer 与消息。

Template Adapter 支持 Block Tree / Markdown、Wiki Link / Reverse Wiki Link 驱动的 Fixed、
Parametric 与显式 Generated realization、本地 Media Resource 和 Typed Slot。Markdown 与 DOCX
由独立 Renderer Backend 提供。
