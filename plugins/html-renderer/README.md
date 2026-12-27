# AtomDocs HTML 出版扩展

本扩展将 Core 的内容块与 HTML 样式合同出版为独立 HTML 文件。正文、标题、列表、表格、代码和图像保持阅读顺序；百分比单元格附带原生 meter，长表使用原生 details，支持键盘、浅深主题、窄屏滚动和打印。

Renderer 使用 markdown-it-py 解析行内 Markdown，关闭原始 HTML；输出不含脚本或在线依赖。业务指标与评分由领域项目提供。原生 Profile 声明 `target_format: html`、`renderer: html`，物理样式使用 heading、p、pre、ul、ol、table、img。


本扩展通过 `atomdocs.target_formats` 注册公开 `TargetFormat`，通过 `atomdocs.renderers` 注册 HTML Renderer。Core 1.0.0a4 按格式身份加载唯一注册项并检查身份、MIME、扩展名和能力合同；具体 HTML 生成及 Markdown 行内解析依赖归本扩展。表格使用原生标题和横向滚动区域，滚动区域可键盘聚焦；超过24行时提供原生展开控件，百分比保留可读数字并显示 meter。
