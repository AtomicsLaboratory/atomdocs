"""Public facade for modular OOXML construction."""

from atomdocs_docx_renderer.ooxml_document import (
    _block_nodes,
    _usable_width,
    replace_native_slots,
    validate_native_slot_coverage,
)
from atomdocs_docx_renderer.ooxml_inline import (
    InlineContext,
    InlineToken,
    build_inline_context,
    tokenize_inline,
)
from atomdocs_docx_renderer.ooxml_media import (
    add_image_content_types,
    add_image_relationships,
    enable_field_updates,
)
from atomdocs_docx_renderer.ooxml_namespaces import (
    A_NS,
    CONTENT_TYPES_NS,
    NS,
    PIC_NS,
    REL_NS,
    R_NS,
    WP_NS,
    W_NS,
    XML_NS,
    _xml,
    q,
    w,
)
from atomdocs_docx_renderer.ooxml_numbering import (
    _known_style_nodes,
    _style_num_id,
    create_list_numbering,
)
from atomdocs_docx_renderer.ooxml_paragraphs import (
    _append_paragraph_properties,
    _image_paragraph,
    _image_properties,
    _insert_paragraph_property,
    _integer_properties,
    _paragraph,
    _paragraph_properties,
)
from atomdocs_docx_renderer.ooxml_styles import (
    StyleMap,
    _style_font,
    resolve_styles,
)
from atomdocs_docx_renderer.ooxml_tables import (
    _centered_columns,
    _column_widths,
    _display_width,
    _looks_numeric,
    _table,
    _table_cell_properties,
    _table_merges,
    _table_properties,
)

__all__ = [
    "A_NS",
    "CONTENT_TYPES_NS",
    "NS",
    "PIC_NS",
    "REL_NS",
    "R_NS",
    "StyleMap",
    "WP_NS",
    "W_NS",
    "XML_NS",
    "add_image_content_types",
    "add_image_relationships",
    "create_list_numbering",
    "enable_field_updates",
    "q",
    "replace_native_slots",
    "validate_native_slot_coverage",
    "resolve_styles",
    "w",
]
