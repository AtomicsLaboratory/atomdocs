# AtomDocs 入门指南

**让重要文档保持一致、可检查、有据可查。**

AtomDocs 帮助团队从同一组受管理的资料，持续生成报告、方案、说明书等正式文档。

AtomDocs 实现 [Grounded Writing](../../writing/positions/grounded-writing.md)：不仅交付最终文档，还交付产生文档的
可检查管线与证据，使内容出错时能够沿 Source、Object、Reference、生成配置和渲染过程向上追查。

AtomDocs 通过连接器接入不同来源的资料，用领域数据合同统一数据含义、关系和计算口径，再结合内容
模板与检查规则，生成 Markdown、DOCX、PPTX 等多种交付版本。资料更新后，各版本可以统一重新生成，
无需逐份修改。生成过程中，AtomDocs 会检查数据、计算结果、内容结构和版式，并保留每个数字和
结论的来源与形成过程。

## 为什么使用 AtomDocs

### 一处维护，多处交付

事实和内容只定义一次，再按不同用途生成多个文档视图。修改权威数据或内容后，所有交付版本都
可以重新生成，减少复制粘贴、版本漂移和同步遗漏。

AtomDocs 不要求所有事实来自同一个文件或系统。它可以接入多个本地文件或外部数据源，但每项
事实和定义都应有明确的权威位置；生成的 Artifact 是派生结果，不成为第二套事实源。

### 自动检查，降低交付风险

数据缺失、类型错误、计算异常、业务规则不满足、内容结构不完整或目标格式不兼容，都会在生成
阶段暴露。不符合要求的构建不会写出新的正式 Artifact。

数据类型与计算关系、业务 Policy、内容 Template、样式和目标格式配置共同构成可执行的交付
约束。问题因此可以在评审、汇报或正式交付之前被发现，而不再完全依赖人工逐项检查。

### 每个结果都有出处

从文档中的数据或表达，可以追溯到使用的资料、字段、计算过程、判断规则、内容定义和生成配置。
AtomDocs 为成功构建生成可重建的 Evidence Bundle，记录从 Source 到 Artifact 的来源与形成过程。

AtomDocs 能证明声明的 Source 如何被读取、转换、检查并写入文档，但不会把“通过检查”等同于
“上游数据在现实世界中一定真实”。上游资料的真实性仍由资料提供方负责。

## AtomDocs 适合谁

- 数据分析人员：确保报告数字与分析结果一致，并保留来源和计算依据。
- 产品经理：让需求、方案和不同交付视图共享同一组事实与内容。
- 项目经理：稳定生成周报、月报、汇报材料和正式交付件，减少人工核对。
- 商务与投标人员：复用企业资质、项目业绩、报价和响应内容，降低标书重复编制与版本错漏。
- 工程资料与咨询人员：基于项目数据和规范要求生成可研、申报、审计和报批材料，并保留证据链。
- 文档工程维护者：把数据约束、检查规则、模板和样式沉淀为可复用资产。

少数维护者可以配置数据、规则、模板和样式；更多业务用户只需提供资料、处理诊断、预览结果并
生成文档。使用 AtomDocs 不要求每位文档使用者都成为软件工程师。

## AtomDocs 如何工作

从技术上说，AtomDocs 是一个本地优先的文档工程编译器。它在本地进程中依次执行摄入、数据、
编排和出版：

```text
摄入          Source → Connector → JSON Record Sequence
数据          JSON Record → Domain Class → Object / Property
编排          Authoring Source + Data → Content
出版          Content + Presentation Profile → Markdown / DOCX / ...

自动检查贯穿整个过程；任一必要检查失败时，写不出正式 Artifact。
```

这四个编译层对应 Ingestion、Data、Composition 和 Publication。Atom Studio 将 Composition
呈现为“写作与编辑”，将 Publication 呈现为“出版”。Content、Presentation Profile 和 Artifact
是层间对象，不再兼任层或工作区名称。Renderer 只消费已经合格的 Content 与 Presentation
Profile，不再分别读取原始数据或模板，因此多个输出可以保持语义同源。

## 快速开始

仓库中的 Reference Implementation 展示了从多份 CSV、数据合同、检查规则和内容模板，同时生成
Markdown 与 DOCX 的完整路径：

```bash
uv run --project examples/reference-implementation \
  atomdocs build ./examples/reference-implementation
```

只执行全部检查而不写出 Artifact：

```bash
uv run --project examples/reference-implementation \
  atomdocs build --dry-run ./examples/reference-implementation

uv run --project examples/reference-implementation \
  atomdocs validate --json ./examples/reference-implementation
```

CLI 会为每个目标输出一行构建结果。`validate --json` 提供版本化的机器可读结果；预期失败包含
稳定的 Diagnostic code、所属阶段和说明。

## Project Manifest

`atomdocs.yaml` 是本地 Project 的唯一编译清单。一个 Project 可以接入多个 Source，并从同一
Content 声明多个输出：

```yaml
schema_version: "2"
domain: ./domain.py:plugin

datasets:
  project-inputs:
    sources:
      project-json: data/project.json

connectors:
  extract-project:
    dataset: project-inputs
    handler: project_json

content:
  entry_draft: report
  drafts:
    report:
      source: drafts/report/content.blocks.yaml

presentations:
  markdown:
    target_format: markdown
    renderer: markdown
    output: output/report.md
    style_bindings:
      block:title: document-title
    physical_styles:
      document-title: atx

  docx:
    target_format: docx
    renderer: docx
    output: output/report.docx
    template: reference.docx
    style_bindings:
      block:title: document-title
    physical_styles:
      document-title: Title

policy:
  config: policy.yaml
```

Connector 将不同来源整理为带 Record ID、Class ID、Payload 和 Source 引用的统一 Record
Sequence。兼容的本地 `records` 声明仍可直接装载 YAML Record。

## 连接器、领域数据合同、内容与样式

Connector 负责读取本地文件或外部数据源，并将不同格式的资料整理为带来源引用的统一 Record
Sequence。连接器只负责访问、解析和规范化数据，不在接入阶段替 Domain Class 判断业务含义。

Domain Plugin 使用 Pydantic Class 声明抽象类型和 Field。Record 经 Class 验证后形成 Object；
Object 上每个与 Field 对齐的具体值是 Property。Input Field 对应输入 Property，
`@computed_field` 对应由其他 Property 计算得到的只读 Property。Object 带稳定的 Class 身份和
fingerprint。

这些 Class、Field、显式引用和确定性派生共同构成领域数据合同。领域数据合同统一“数据表示什么”
以及“数据之间如何计算或关联”；Policy 再决定某项偏差是阻止交付、给出提示，还是写入报告。

```python
from pathlib import Path

from pydantic import BaseModel, computed_field

from atomdocs import DomainPlugin


class Project(BaseModel):
    name: str
    budget: float

    @computed_field
    @property
    def budget_display(self) -> str:
        return f"{self.budget:.2f}"


ROOT = Path(__file__).parent
plugin = DomainPlugin(
    id="example",
    models={"project": Project},
    template_dirs=(ROOT / "templates",),
    policy_paths=(ROOT / "policies",),
)
```

业务 Policy 使用普通 pytest Assertion，并可通过 YAML 调整会变化的业务要求。数据验证、Policy、
Content 结构、Slot Binding、Renderer 能力和最终文档资格共同形成跨阶段检查。

Template 定义文档的稳定结构，并通过 Slot 读取已经声明的数据字段。Block Tree Source 使用
Wiki Link 读取字段，Reverse Wiki Link 在保留作者表达的同时绑定语义目标；缺少绑定或引用
不存在的字段会阻止构建：

```yaml
schema_version: "1"
blocks:
  - id: title
    kind: heading
    role: document-title
    mode: parametric
    content: "[[project.name]]"
  - id: budget
    parent_id: title
    kind: paragraph
    role: budget
    mode: parametric
    content: "批准预算：[[335 万元 -> project.budget_display]]"
```

Block Tree / Markdown Adapter 支持 heading、paragraph、list、table、media，以及 Fixed 与
Parametric Block。列表项与表格行必须显式写入 Source，每个单元可以独立使用 Wiki Link 或
Reverse Wiki Link。Generated Block 由显式 Block Tree Source 声明为 heading/paragraph 叶节点，
通过闭合 Generation Scope 和 Evidence Binding 在 Publication 之前实现。

Grounded Writing 使用三种内容形成方式：少而精的 Markdown 直接写作建立文章流向；原文、素材和
结构化引用提供可追溯事实、数据与论证支撑；制导生成只在封闭 Scope 内填充固定叶 Block。Draft
可以从空白或 Template 初始化；Template 不是第四种内容权威，可复用模式通常从真实 Draft 后补
抽象。方法定位见 [Grounded Writing Position](../../writing/positions/grounded-writing.md)，能力边界、语法和当前
交付状态见 [Authoring 指南](../authoring.md)。

Publication 使用 Presentation Profile 将内容中的语义角色映射到具体格式和样式。Markdown
Backend 生成对应的
Markdown 结构；DOCX Backend 使用参考 DOCX、原生样式映射和 WordprocessingML 生成正式文档。
格式差异由 Profile 和 Renderer 处理，不需要复制一份内容分别维护。

## 来源、血缘与构建证据

AtomDocs 使用两类互补信息解释文档结果：

- Provenance 说明对象来自哪里，例如 Source、版本、Connector Run、Template、Profile 和
  Renderer。
- Lineage 说明对象怎样形成，例如文档表达所消费的 Field、Computed Field 的输入与计算过程，
  以及从 Content Block 回到原始 Source 的路径。

```text
Artifact 中的表达
→ Content Block
→ Slot Binding
→ Property / Object
→ Field / Class
→ Record
→ Connector Run
→ Source
```

成功构建生成 Build Evidence Bundle，记录 Source、Run、Record、Object Graph、Content、
Target Lowering、Target Document、Artifact、Diagnostic 及其 fingerprint。Bundle 是可以重新
生成的派生证据，不是新的项目存储或事实源。

## Atom Studio

Atom Studio 是独立的本地文档工程工作台，用于浏览 Project、检查各阶段对象、处理 Diagnostic、
查看 Lineage 并预览不同输出。项目文件仍是源资产修改的唯一权威位置；Studio 中的索引、Snapshot
和 Preview 都是派生观察结果。

```bash
uv run atom-studio status ./examples/ict-feasibility-demo
uv run atom-studio inspect data ./examples/ict-feasibility-demo
uv run atom-studio tui ./examples/ict-feasibility-demo
uv run --project products/atom-studio \
  atom-studio gui ./examples/ict-feasibility-demo
```

## 分发与插件

```text
products/atom-docs/core               atomdocs                       SDK 与编译器合同
products/atom-docs/cli                atomdocs-cli                   薄命令行适配
products/atom-studio             atom-studio                    本地工作台
plugins/markdown-renderer   atomdocs-markdown-renderer     Markdown Backend
plugins/docx-renderer       atomdocs-docx-renderer         DOCX Backend
```

格式 Backend 通过 `atomdocs.renderers` entry point 独立发现。Core 不内置生产格式 Renderer；
CLI 只依赖 Core 顶层公开 API。Domain Plugin 提供 Connector、Pydantic Class、Template Source
和 pytest Policy；Renderer Plugin 只负责目标格式能力，不包含领域规则。

## 验证与示例

```bash
uv run pytest
uv run --project plugins/markdown-renderer pytest
uv run --project plugins/docx-renderer pytest plugins/docx-renderer/tests
```

完整的多 CSV、Pydantic Class、Policy Diagnostic、动态 Content、Markdown 与 DOCX 双后端
路径见[月度经营报表 Reference Implementation](../../examples/reference-implementation/README.md)。

从异构业务材料 ETL 到脱敏 CSV Bundle，再经领域证据关系、跨来源工作量对账、资格诊断与
Markdown/DOCX 双后端生成的路径见
[IT 可研高质量数据集演示](../../examples/ict-feasibility-demo/README.md)。

产品语义由 [UL Library](../intent/ul/manifest.yml) 管理；需求分别由
[PRD-CORE](../intent/prd/core/manifest.yml)、[PRD-CLI](../intent/prd/cli/manifest.yml)、
[PRD-STUDIO](../intent/prd/studio/manifest.yml) 和
[PRD-REF](../intent/prd/reference-implementation/manifest.yml) 管理。变更验收与证据位于
[Issue-as-Code](../issues/README.md)，正向实现说明见[架构文档](../architecture.md)。
