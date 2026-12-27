# AtomDocs CLI

AtomDocs Core SDK 的命令行适配器。CLI 负责解析参数、调用公开 SDK API，并逐行报告每个
Presentation Profile 的 Artifact；编译、Quality Gate 与格式语义由 Core 和 Renderer 拥有。

```bash
atomdocs --version
atomdocs build ./my-report
atomdocs build --dry-run ./my-report
atomdocs validate ./my-report
atomdocs validate --json ./my-report

# 以下三个命令需要另装 DOCX 样式插件
atomdocs style inspect reference.docx --json
atomdocs style normalize reference.docx --output presentations/reference-docx --json
atomdocs style verify reference.docx presentations/reference-docx/template.docx --json
```

`validate` 与 `build --dry-run` 会完成全部 Profile 的 Target Document Gate，但不写出 Artifact。
`--json` 为 build 和 validate 输出单一版本化 JSON 结果；失败结果包含稳定诊断 code、可获得的
Layer 与消息。

`style inspect/normalize/verify` 只调用 Core 的三个格式无关 Style Normalization API；目标格式解析、
注册样式推导和渲染资格由插件负责。输出目录只会在候选通过 0 像素回归后原子发布。
