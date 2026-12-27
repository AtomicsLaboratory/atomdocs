# AtomDocs CLI

AtomDocs Core SDK 的命令行适配器。CLI 负责解析参数、调用公开 SDK API，并逐行报告每个
Presentation Profile 的 Artifact；编译、Quality Gate 与格式语义由 Core 和 Renderer 拥有。

## 初始化工程与打包

`minimal` 模板输出 Markdown、DOCX 和 PDF。仓库开发环境通过根目录
`uv sync --locked` 安装三个渲染扩展。在独立环境中，从提供配套发行包的包源安装
`atomdocs-cli[scaffold]`。普通 `atomdocs-cli` 安装只包含 CLI 及其 Core 依赖，适合按工程需要单独选择扩展。

CLI 和 MCP 在写入模板前检查格式合同和渲染器，包括指定 `--force` 时。若诊断的
`details.provider_count` 为 0，在执行命令的环境中补齐相应扩展。大于 1 时，根据
`details.providers` 排除重复注册。实际输出 PDF 还需要本机安装 WPS CLI、LibreOffice 或 Google Chrome。

```bash
atomdocs init ./my-report --template minimal --json
atomdocs validate ./my-report --json
atomdocs pack ./my-report --json
```

## 常用命令

```bash
atomdocs build ./my-report
atomdocs build --dry-run ./my-report
atomdocs validate ./my-report
atomdocs validate --json ./my-report
atomdocs style inspect reference.docx --json
atomdocs style normalize reference.docx --output presentations/reference-docx --json
atomdocs style verify reference.docx presentations/reference-docx/template.docx --json
atomdocs mcp -p ./my-report
atomdocs mcp -p ./my-report --init-config
atomdocs --version
```

`validate` 与 `build --dry-run` 会完成全部 Profile 的 Target Document Gate，但不写出 Artifact。
`--json` 为 build 和 validate 输出单一版本化 JSON 结果；失败结果包含稳定诊断 code、可获得的
Layer 与消息。

`mcp` 启动标准 stdio Model Context Protocol (MCP) 服务端（`atomdocs-mcp`），对外暴露 多项工具（项目概览、本体 Schema、对象/证据查询、校验、诊断、编译出版及带指纹乐观锁与自动回滚保护的源文件改写）与 3 项只读资源；`--init-config` 可自动生成宿主可用的 `.vscode/mcp.json`。

`style inspect/normalize/verify` 只调用 Core 的三个格式无关 Style Normalization API；目标格式解析、
注册样式推导和渲染资格由插件负责。输出目录只会在候选通过 0 像素回归后原子发布。
