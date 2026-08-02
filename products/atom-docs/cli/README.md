# AtomDocs CLI

AtomDocs Core SDK 的命令行适配器。CLI 只负责解析参数、调用公开 SDK API，并逐行报告每个
Presentation Profile 的 Artifact；它不拥有编译、Quality Gate 或格式语义。

```bash
atomdocs build ./my-report
atomdocs build --dry-run ./my-report
atomdocs validate ./my-report
atomdocs validate --json ./my-report
atomdocs --version
```

`validate` 与 `build --dry-run` 会完成全部 Profile 的 Target Document Gate，但不写出 Artifact。
`--json` 为 build 和 validate 输出单一版本化 JSON 结果；失败结果包含稳定诊断 code、可获得的
Layer 与消息。
