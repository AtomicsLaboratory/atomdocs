# AtomDocs PDF Renderer

生产级 PDF 出版插件。支持三层引擎自动路由（`engine: auto | wps | libreoffice | chrome`）：

- **优先 WPS（`wpscli word2pdf`）**：直接转换 `DocxRenderer` 生成的企业套版 DOCX，对齐国内设计院 WPS 排版；
- **次选 LibreOffice（`soffice` / `ATOMDOCS_SOFFICE`）**：跨平台转换套版 DOCX 为 PDF；
- **Google Chrome Paged Print（`chrome` / `ATOMDOCS_CHROME`）** 将结构化 `Content` 渲染为 A4 分页 HTML，由 Google Chrome Headless 导出 PDF。支持封面、扉页会签表、自动目录、页眉页码、跨页重复表头和 Base64 内嵌原图。
- `watermark`: 支持中英文透明 `/SMask` 斜向水印（内审草稿通道开启、正式送审通道关闭）；
- `replace_pages`: 用已签字盖章扫描件 PDF 精准替换指定页码（1-based）；
- `append_pdfs`: 将立项纪要、批复文件等 PDF 附件自动合并到正式 PDF 末尾；
- 写入标准 PDF 元数据并校验输出页数与文件完整性。
