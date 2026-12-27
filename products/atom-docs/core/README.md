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

## 可执行诊断与有序差额

`collect_findings(result_or_error)` 以编译顺序返回已计算的非通过诊断。SDK 使用方将
`validate` 或 `build` 的结果，或捕获的 `AtomDocsError` 交给该函数。保留原有单条
`diagnostic`。数据阶段逐条保留字段路径、Pydantic 类型码、提示和来源位置。新增集合
省略 Pydantic 的 input 快照。领域消息和策略观察值依然可能包含业务信息。提前阻断
后未运行的阶段没有结论。CLI 的 build/validate --json 与 MCP 的失败响应提供 findings。
自定义校验优先使用稳定的 PydanticCustomError 类型码，避免脚本匹配自然语言。

计算字段的 `atomdocs_derivation` 支持 `subtract`。按解析后的次序计算左数减右数，
仅允许两个同单位操作数，单位与结果相同。二者都必须是有限数字。保存顺序、公式、
运算数来源和结果指纹。业务字段返回的值与回放值不一致时阻断。缺值由领域合同
决定何时暂不建立推导。参见 tests/test_subtract.py。
