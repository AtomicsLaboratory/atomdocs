# AtomDocs DOCX Renderer

DOCX 出版后端依据编译完成的 Content、DOCX Presentation Profile 和原生元素 Binding，
按已登记的 Native Slot 定位并原位填充或替换 WordprocessingML。

```yaml
presentations:
  docx:
    target_format: docx
    renderer: docx
    output: output/report.docx
    style_architecture: docx
    layout:
      native_slots:
        - mode: range
          from_block: title
          through_block: appendix
          target_start: paragraph-0006
          target_end: paragraph-0006
    options:
      update_fields: true
      east_asia_font: Noto Sans CJK SC
      embedded_fonts:
        - family: Noto Sans CJK SC
          style: regular
          source: builtin:noto-sans-cjk-sc-regular
        - family: Noto Sans CJK SC
          style: bold
          source: builtin:noto-sans-cjk-sc-bold
      required_fonts:
        - Noto Sans CJK SC

style_architectures:
  docx:
    target_format: docx
    normalizer: docx
    registered_styles: presentation/docx.styles.yaml
    bindings: presentation/docx.bindings.yaml
    reference: presentation/report-docx/reference.docx
    template: presentation/report-docx/template.docx
    content: presentation/report-docx/content.md
    inspection: presentation/report-docx/inspection.json
    qualification: presentation/report-docx/qualification.json
    normalized_styles: presentation/report-docx/styles.yaml
    native_bindings: presentation/report-docx/bindings.yaml
```

Profile 只选择外部 `style_architecture`。声明 `normalizer` 后，Reference、Template、Content、
Inspection、Qualification、Normalized Styles 与 Native Bindings 必须成套存在；Core 会核验文件
fingerprint、覆盖计数、零像素结果和 Normalizer 规则版本，任一资产漂移都阻塞构建。注册样式表完整声明语义、适用元素类型、DOCX 原生
Style ID 与物理属性；Binding 表把 Content Selector 映射到注册样式。Backend 支持 heading、paragraph、list、table、media 和可编辑字体
内嵌。Renderer 在出版阶段读取专属配置 `embedded_fonts`，内嵌前会校验字体
家族、字重与 OS/2 embedding license。`east_asia_font` 只改写 East Asia 字体槽，保留拉丁字体配置。

`update_fields: true` 在 DOCX 设置中请求编辑器根据当前文档布局更新 TOC/PAGE 等实时字段。
默认原位编译路径保留参考包中其余 OOXML 部件。

## 目录刷新

Profile 的 `options.refresh_indexes: true` 在出版阶段刷新目录，
生成当前章节、跳转书签和页码缓存。宿主通过 `ATOMDOCS_SOFFICE` 指定
LibreOffice 可执行文件。该能力属于本格式扩展；Core 继续消费标准 Target Document。

刷新使用独立进程，完成两次目录更新后写出 DOCX；超时或缺少成功回执会阻塞出版。
内嵌字体与作者声明的出版元数据随结果保留，输入、转换原件、引擎版本、命令回执与输出指纹
存放于项目 `.atomdocs/docx-index-jobs/`。Writer 会重新序列化文档，正式交付须按选定引擎重新确认
分页、图表和版式。回执中的页数是刷新时引擎计算值，最终预览的物理页数单独记录。

独立调用使用公开 API `refresh_docx_indexes(source, output, soffice=..., working_directory=...)`。
输出及工作目录须为新路径；读取文档时关闭其内嵌宏执行。进程隔离适用于 POSIX 宿主。
该入口刷新文档索引；`update_fields` 仍用于请求编辑器更新其他实时字段。

macOS 使用独立的无界面 Writer 进程和任务专用配置，通过固定的 Basic 脚本调用 UNO 的 `XDocumentIndex.update`。输入文档中的宏和外部链接更新均禁用。文档须包含可更新的目录或索引。Linux 继续使用 LibreOfficeKit。

在 macOS 仓库根目录执行真实目录回归测试：

```bash
ATOMDOCS_TEST_SOFFICE=/Applications/LibreOffice.app/Contents/MacOS/soffice \
  uv run --locked pytest plugins/docx-renderer/tests/test_index_refresh.py
```

接口依据：[LibreOfficeKit C ABI](https://github.com/LibreOffice/core/blob/master/include/LibreOfficeKit/LibreOfficeKit.h)
与 [Writer 目录更新命令](https://github.com/LibreOffice/help/blob/master/helpers/uno_hid.lst)。

## Style Normalization

插件同时注册 `atomdocs.style_normalizers` 的 DOCX 实现。它完整读取参考 DOCX 的全部已支持元素，
将每个元素的最终有效样式提取为无上下文注册样式，把 Content、Style、Binding 与经过验证的
OOXML 序列化胶囊分别落盘，并要求同内容结果通过逐页逐像素资格检查。原生继承只允许保留在不参与
作者样式计算的序列化胶囊中；AtomDocs 的样式架构没有继承边。

字符样式引用不存在时，读取器按 [OOXML `rStyle` 规则](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.wordprocessing.runstyle)
继续使用段落样式及直接格式，保留原始序列化内容。该读取规则版本为 `1.0.0a11`。

```bash
atomdocs style inspect reference.docx --json
atomdocs style normalize reference.docx \
  --output presentations/report-docx \
  --renderer wps-pdf \
  --json
atomdocs style verify reference.docx presentations/report-docx/template.docx \
  --renderer wps-pdf --json
```

回归后端按优先级选择：`wps-pdf` 为 1000，`libreoffice-pdf` 为 100。WPS 后端通过官方
`wpscli word2pdf` 调用 WPS 排版引擎，并在 macOS `Documents` 沙箱目录中暂存输入输出。显式指定
`--renderer wps-pdf` 后，WPS 不可用或转换失败会直接终止验证。LibreOffice 后端优先使用系统安装
的稳定版应用，以固定 `input.docx` 文件名 staging，并要求参考与候选各自连续三次渲染逐像素一致后
才进行候选资格校验。
