# 文档格式摄入扩展

`atomdocs-document-ingestion` 提供 PDF、DOCX、XLSX、XLS 的读取，以及文档正文和图片的材料投影。PDF、XLSX、XLS 分别使用 pypdf、openpyxl 和 xlrd。该包独立于 Core 分发，通过 Core 的公开合同提供来源信息与可引用内容。

Domain Plugin 的 `material_projectors` 可注册 `project_material`，项目材料的 `projection` 填写对应注册名。业务 Connector 可调用 `read_docx_paragraphs`、`read_docx_table_rows`、`read_pdf_pages` 、`read_xlsx_sheets` 和 `read_xls_sheets`，负责业务字段选择及归一化。

`read_xlsx_sheets` 默认读取缓存值，`data_only=False` 返回同一物理位置的源公式。公式解释及业务汇总规则由调用方声明，读取过程不执行公式计算。

Core 负责绑定、调度与摄入失败诊断；格式读取、内容提取和缓存维护由本包负责。

XLS 读取保留物理行列、空值、布尔值及错误单元格；日期按工作簿历元转换。资源释放采用 xlrd 的上下文管理合同，见 [xlrd 文档](https://xlrd.readthedocs.io/en/latest/on_demand.html)。
