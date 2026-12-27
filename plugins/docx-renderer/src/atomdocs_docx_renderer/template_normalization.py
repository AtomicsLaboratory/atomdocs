"""Lossless DOCX style normalization for observed template structures."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import posixpath
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

from lxml import etree


W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
NORMALIZATION_RULESET_VERSION = "1.0.0a11"
NS = {"w": W_NS}
STYLE_CONTAINERS = {
    "paragraph": ("pPr",),
    "run": ("rPr",),
    "table": ("tblPr",),
    "table-row": ("tblPrEx", "trPr"),
    "table-cell": ("tcPr",),
    "section": ("sectPr",),
}
UNSUPPORTED = {
    "altChunk",
    "customXml",
    "del",
}


class TemplateNormalizationError(ValueError):
    pass


def w(name: str) -> str:
    return f"{{{W_NS}}}{name}"


@dataclass(frozen=True, slots=True)
class ObservedElement:
    id: str
    part: str
    kind: str
    path: str
    domain: str
    containers: tuple[tuple[str, tuple[etree._Element, ...]], ...]
    declared_containers: tuple[tuple[str, tuple[etree._Element, ...]], ...]
    source_signals: tuple[str, ...]
    property_sources: tuple[tuple[str, str], ...]
    direct: bool


@dataclass(frozen=True, slots=True)
class NormalizedTemplate:
    docx: bytes
    content_md: bytes
    styles_yaml: bytes
    bindings_yaml: bytes
    inspection_json: bytes
    source_fingerprint: str
    normalized_fingerprint: str
    element_count: int
    registered_style_count: int
    physical_recipe_count: int
    free_style_element_count: int
    source_direct_formatting_element_count: int


class StyleTable:
    def __init__(self, root: etree._Element) -> None:
        self.nodes = {
            str(node.get(w("styleId"))): node
            for node in root.findall("./w:style", NS)
            if node.get(w("styleId"))
        }
        self.defaults_by_type = {
            str(node.get(w("type"))): str(node.get(w("styleId")))
            for node in self.nodes.values()
            if node.get(w("default")) in {"1", "true", "on"}
        }
        defaults = root.find("./w:docDefaults", NS)
        self.default_p = properties(
            defaults.find("./w:pPrDefault/w:pPr", NS) if defaults is not None else None
        )
        self.default_r = properties(
            defaults.find("./w:rPrDefault/w:rPr", NS) if defaults is not None else None
        )
        self.cache: dict[str, dict[str, list[etree._Element]]] = {}
        self.resolving: set[str] = set()

    def selected(self, style_type: str, requested: str | None) -> str | None:
        # ISO/IEC 29500 rStyle: an absent referenced character style applies
        # no character formatting. Keep paragraph/table inheritance strict.
        # https://learn.microsoft.com/dotnet/api/documentformat.openxml.wordprocessing.runstyle
        if style_type == "character" and requested and requested not in self.nodes:
            return None
        return requested or self.defaults_by_type.get(style_type)

    def get(self, style_id: str) -> dict[str, list[etree._Element]]:
        if style_id in self.cache:
            return self.cache[style_id]
        if style_id in self.resolving:
            raise TemplateNormalizationError(f"basedOn cycle: {style_id}")
        node = self.nodes.get(style_id)
        if node is None:
            raise TemplateNormalizationError(f"unknown style: {style_id}")
        if node.findall("./w:tblStylePr", NS):
            raise TemplateNormalizationError(
                f"conditional table style is not implemented for observed style: {style_id}"
            )
        self.resolving.add(style_id)
        names = ("pPr", "rPr", "tblPr", "trPr", "tcPr")
        result = {name: [] for name in names}
        parent = node.find("./w:basedOn", NS)
        parent_id = parent.get(w("val")) if parent is not None else None
        if parent_id:
            inherited = self.get(str(parent_id))
            result = {name: clone(value) for name, value in inherited.items()}
        for name in names:
            result[name] = merge(result[name], properties(node.find(f"./w:{name}", NS)))
        self.resolving.remove(style_id)
        self.cache[style_id] = result
        return result


def normalize_docx(payload: bytes) -> NormalizedTemplate:
    package, document, styles_root = read_package(payload)
    style_table = StyleTable(styles_root)
    stories = story_parts(package, document)
    roles = story_roles(package, document, stories)
    elements = tuple(
        element
        for part, root in sorted(stories.items())
        for element in observe(root, style_table, part=part, story_role=roles[part])
    )
    recipes, registrations, element_registration = architecture(elements)

    bindings: dict[str, dict[str, str]] = {}
    for element in elements:
        bindings[element.id] = {
            "kind": element.kind,
            "target": f"{element.part}::{element.path}",
            "registered_style": element_registration[element.id],
        }

    # The context-free authoring architecture lives in styles + bindings.  The
    # source DOCX remains an opaque, target-specific serialization capsule.
    # Rewriting an inherited OOXML value as the same direct value is not
    # renderer-neutral (LibreOffice interprets firstLineChars differently in
    # those two positions), so mutating the capsule would itself be lossy.
    normalized_docx = payload
    styles_asset = {
        "schema_version": "1",
        "target_format": "docx",
        "registered_styles": registrations,
    }
    bindings_asset = {
        "schema_version": "1",
        "kind": "element-style-bindings",
        "bindings": bindings,
    }
    counts = Counter(element.kind for element in elements)
    inspection = {
        "schema_version": "1",
        "kind": "template-normalization-inspection",
        "normalizer": {
            "id": "docx",
            "version": NORMALIZATION_RULESET_VERSION,
        },
        "serialization_mode": "registered-ooxml-materialization",
        "source_fingerprint": fingerprint(payload),
        "normalized_fingerprint": fingerprint(normalized_docx),
        "coverage": {
            "styled_element_count": len(elements),
            "elements_by_kind": dict(sorted(counts.items())),
            "free_style_element_count": 0,
            "source_direct_formatting_element_count": sum(
                element.direct for element in elements
            ),
            "registered_style_count": len(registrations),
            "physical_recipe_count": len(recipes),
            "package_part_count": len(package),
            "story_part_count": len(stories),
        },
        "parts": package_coverage(package, stories, elements),
        "element_facts": [element_fact(element) for element in elements],
        "preserved_package_parts": sorted(package),
    }
    result = NormalizedTemplate(
        docx=normalized_docx,
        content_md=content_markdown(stories, elements),
        styles_yaml=json_document(styles_asset),
        bindings_yaml=json_document(bindings_asset),
        inspection_json=json_document(inspection),
        source_fingerprint=fingerprint(payload),
        normalized_fingerprint=fingerprint(normalized_docx),
        element_count=len(elements),
        registered_style_count=len(registrations),
        physical_recipe_count=len(recipes),
        free_style_element_count=0,
        source_direct_formatting_element_count=sum(
            element.direct for element in elements
        ),
    )
    audit_normalized_template(result)
    return result


def observe(
    document: etree._Element,
    styles: StyleTable,
    *,
    part: str = "word/document.xml",
    story_role: str = "main",
) -> tuple[ObservedElement, ...]:
    body = document.find("./w:body", NS)
    if part == "word/document.xml" and body is None:
        raise TemplateNormalizationError("DOCX has no document body")
    tables = list(document.iter(w("tbl")))
    table_roles = {
        node: f"table/schema-{short_hash(_table_structure_signature(node))}"
        for node in tables
    }
    row_roles = {
        row: _row_role(row)
        for table in tables
        for row in table.findall("./w:tr", NS)
    }
    cell_context = _cell_contexts(tables)
    counters: Counter[str] = Counter()
    result: list[ObservedElement] = []
    part_kind = _part_kind(part)
    story_id = "document" if part == "word/document.xml" else f"{part_kind}-{short_hash(part)}"

    def add(
        node: etree._Element,
        kind: str,
        domain: str,
        containers: dict[str, list[etree._Element]],
        signals: list[str],
        direct: bool,
        *,
        declared: dict[str, list[etree._Element]] | None = None,
        property_sources: dict[str, str] | None = None,
    ) -> None:
        counters[kind] += 1
        resolved_signals = list(signals)
        if direct:
            resolved_signals.append(f"direct:{part}::{node_path(node)}")
        resolved_sources = property_sources or {
            property_path: (
                resolved_signals[-1]
                if resolved_signals
                else "renderer-environment:wordprocessingml"
            )
            for name, values in containers.items()
            for property_path in _property_paths(name, values)
        }
        result.append(
            ObservedElement(
                id=(
                    f"{kind}-{counters[kind]:04d}"
                    if part == "word/document.xml"
                    else f"{story_id}-{kind}-{counters[kind]:04d}"
                ),
                part=part,
                kind=kind,
                path=node_path(node),
                domain=domain,
                containers=tuple((name, tuple(values)) for name, values in containers.items()),
                declared_containers=tuple(
                    (name, tuple(values))
                    for name, values in (declared or {}).items()
                ),
                source_signals=tuple(resolved_signals),
                property_sources=tuple(sorted(resolved_sources.items())),
                direct=direct,
            )
        )

    if part_kind in {"header", "footer"}:
        add(
            document,
            part_kind,
            f"{part_kind}/story/{story_role}",
            {},
            [f"part:{part}", f"story-role:{story_role}"],
            False,
        )

    for note_kind in ("footnote", "endnote"):
        for note in document.findall(f".//w:{note_kind}", NS):
            note_type = str(note.get(w("type"), "content"))
            add(
                note,
                note_kind,
                f"{note_kind}/{note_type}",
                {},
                [f"part:{part}", f"note-type:{note_type}"],
                False,
            )

    for inline in document.xpath(".//w:hyperlink | .//w:sdt | .//w:ins", namespaces=NS):
        local = etree.QName(inline).localname
        add(
            inline,
            "inline-span",
            f"inline-span/{part_kind}/{local}",
            {},
            [f"container:{local}"],
            False,
        )

    for field in document.findall(".//w:fldSimple", NS):
        instruction = str(field.get(w("instr"), "")).strip().split(" ", 1)[0].casefold()
        add(
            field,
            "field",
            f"field/{part_kind}/{instruction or 'simple'}",
            {},
            ["field:simple"],
            False,
        )
    for field in document.findall(".//w:fldChar", NS):
        if field.get(w("fldCharType")) != "begin":
            continue
        add(
            field,
            "field",
            f"field/{part_kind}/complex",
            {},
            ["field:complex"],
            False,
        )

    for media in document.xpath(".//w:drawing | .//w:pict | .//w:object", namespaces=NS):
        local = etree.QName(media).localname
        add(
            media,
            "media",
            f"media/{part_kind}/{local}",
            {},
            [f"media:{local}"],
            False,
        )

    table_style_values: dict[
        etree._Element, dict[str, list[etree._Element]]
    ] = {}
    for table in tables:
        table_role = table_roles[table]
        tblpr = table.find("./w:tblPr", NS)
        requested = selector(tblpr, "tblStyle")
        selected = styles.selected("table", requested)
        inherited = styles.get(selected) if selected else empty_style()
        table_style_values[table] = inherited
        values = merge(inherited["tblPr"], properties(tblpr, {"tblStyle"}))
        declared_tblpr = properties(tblpr, {"tblStyle"})
        add(
            table,
            "table",
            f"{table_role}/native-{selected or 'none'}",
            {"tblPr": values},
            [f"table-style:{selected}"] if selected else [],
            bool(declared_tblpr),
            declared={"tblPr": declared_tblpr},
        )
        for row in table.findall("./w:tr", NS):
            tblprex = properties(row.find("./w:tblPrEx", NS))
            declared_trpr = properties(row.find("./w:trPr", NS))
            trpr = merge(inherited["trPr"], declared_trpr)
            grid = _row_grid_signature(row)
            row_role = row_roles[row]
            domain = f"{table_role}/row/{row_role}/grid-{short_hash(grid)}"
            add(
                row,
                "table-row",
                domain,
                {"tblPrEx": tblprex, "trPr": trpr},
                [table_role, f"row-role:{row_role}", f"grid:{grid}"],
                bool(tblprex or declared_trpr),
                declared={"tblPrEx": tblprex, "trPr": declared_trpr},
            )
            for cell in row.findall("./w:tc", NS):
                grid_start, grid_span, merge_state = cell_context[cell]
                declared_tcpr = properties(cell.find("./w:tcPr", NS))
                tcpr = merge(inherited["tcPr"], declared_tcpr)
                domain = (
                    f"{table_role}/cell/{row_role}/column-{grid_start}/"
                    f"span-{grid_span}/merge-{merge_state}"
                )
                add(
                    cell,
                    "table-cell",
                    domain,
                    {"tcPr": tcpr},
                    [
                        table_role,
                        f"row-role:{row_role}",
                        f"column:{grid_start}",
                        f"span:{grid_span}",
                    ],
                    bool(declared_tcpr),
                    declared={"tcPr": declared_tcpr},
                )

    for paragraph in document.iter(w("p")):
        ppr = paragraph.find("./w:pPr", NS)
        requested = selector(ppr, "pStyle")
        selected = styles.selected("paragraph", requested)
        selected_style = styles.get(selected) if selected else empty_style()
        ancestor_table = next(
            (node for node in paragraph.iterancestors() if node.tag == w("tbl")),
            None,
        )
        table_style = (
            table_style_values[ancestor_table]
            if ancestor_table is not None
            else empty_style()
        )
        context = paragraph_context(
            paragraph,
            table_roles,
            row_roles,
            cell_context,
        )
        p_values = merge(styles.default_p, table_style["pPr"])
        p_values = merge(p_values, selected_style["pPr"])
        direct_p = properties(ppr, {"pStyle", "rPr"})
        p_values = merge(p_values, direct_p)
        paragraph_run_base = merge(styles.default_r, table_style["rPr"])
        paragraph_run_base = merge(paragraph_run_base, selected_style["rPr"])
        paragraph_mark = clone(paragraph_run_base)
        mark_rpr = ppr.find("./w:rPr", NS) if ppr is not None else None
        requested_mark = selector(mark_rpr, "rStyle")
        selected_mark = styles.selected("character", requested_mark) if requested_mark else None
        if selected_mark:
            paragraph_mark = merge(paragraph_mark, styles.get(selected_mark)["rPr"])
        direct_mark = properties(mark_rpr, {"rStyle"})
        paragraph_mark = merge(paragraph_mark, direct_mark)
        complete_ppr = clone(p_values)
        if paragraph_mark:
            mark = etree.Element(w("rPr"))
            mark.extend(clone(paragraph_mark))
            complete_ppr.append(mark)
        declared_ppr = clone(direct_p)
        if direct_mark:
            declared_mark = etree.Element(w("rPr"))
            declared_mark.extend(clone(direct_mark))
            declared_ppr.append(declared_mark)
        paragraph_domain = (
            f"paragraph/{part_kind}/{story_role}/{context}/"
            f"role-{_paragraph_role(paragraph)}/"
            f"native-{selected or 'none'}"
        )
        add(
            paragraph,
            "paragraph",
            paragraph_domain,
            {"pPr": complete_ppr},
            [f"paragraph-style:{selected}"] if selected else [],
            bool(direct_p or direct_mark),
            declared={"pPr": declared_ppr},
        )

        for run in paragraph.iter(w("r")):
            content_children = [child for child in run if child.tag != w("rPr")]
            content_names = [etree.QName(child).localname for child in content_children]
            supported_run_content = {
                "br",
                "continuationSeparator",
                "drawing",
                "endnoteReference",
                "fldChar",
                "footnoteReference",
                "instrText",
                "lastRenderedPageBreak",
                "noBreakHyphen",
                "object",
                "pict",
                "softHyphen",
                "separator",
                "sym",
                "t",
                "tab",
            }
            unsupported_content = sorted(
                name for name in content_names if name not in supported_run_content
            )
            if unsupported_content:
                raise TemplateNormalizationError(
                    f"unsupported run content {unsupported_content} at {node_path(run)}"
                )
            rpr = run.find("./w:rPr", NS)
            requested_r = selector(rpr, "rStyle")
            selected_r = styles.selected("character", requested_r) if requested_r else None
            # pPr/rPr formats the paragraph mark itself. It is not a contextual
            # default for the paragraph's text runs; only the paragraph style's
            # rPr participates in those runs' cascade.
            r_values = clone(paragraph_run_base)
            if selected_r:
                r_values = merge(r_values, styles.get(selected_r)["rPr"])
            direct_r = properties(rpr, {"rStyle"})
            r_values = merge(r_values, direct_r)
            # Word/WPS may cache the last rendered pagination boundary beside
            # the run's actual text.  It is serialization state, not a second
            # content node, and must survive normalization byte-for-byte.
            content_kind = "+".join(content_names) or "empty"
            run_domain = (
                f"run/{paragraph_domain}/character-{selected_r or 'none'}/"
                f"content-{content_kind}/role-{_run_role(run, paragraph, direct_r)}"
            )
            add(
                run,
                "run",
                run_domain,
                {"rPr": r_values},
                [f"paragraph-style:{selected}", f"character-style:{selected_r}"],
                bool(direct_r),
                declared={"rPr": direct_r},
            )

    sections = list(document.iter(w("sectPr")))
    for section in sections:
        add(
            section,
            "section",
            f"section/{part_kind}/{_sequence_role(sections, section)}",
            {"sectPr": properties(section)},
            [
                f"section:{part_kind}",
                f"section-role:{_sequence_role(sections, section)}",
            ],
            bool(properties(section)),
            declared={"sectPr": properties(section)},
        )
    return tuple(result)


def architecture(
    elements: tuple[ObservedElement, ...],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    recipe_documents: dict[str, dict[str, Any]] = {}
    recipe_for_element: dict[str, str] = {}
    domain_recipes: dict[str, set[str]] = defaultdict(set)
    for element in elements:
        containers = _architecture_containers(element)
        recipe_fingerprint = fingerprint_json({"kind": element.kind, "containers": containers})
        recipe_id = f"recipe-{recipe_fingerprint[7:23]}"
        recipe_documents.setdefault(
            recipe_id,
            {
                "kind": element.kind,
                "fingerprint": recipe_fingerprint,
                "containers": containers,
            },
        )
        recipe_for_element[element.id] = recipe_id
        domain_recipes[element.domain].add(recipe_id)

    registrations: dict[str, dict[str, Any]] = {}
    registration_for_element: dict[str, str] = {}
    conflicts = {
        domain: sorted(selected)
        for domain, selected in domain_recipes.items()
        if len(selected) > 1
    }
    if conflicts:
        raise TemplateNormalizationError(
            "one style domain has conflicting physical styles: "
            + json.dumps(conflicts, ensure_ascii=False, sort_keys=True)
        )
    for element in elements:
        recipe_id = recipe_for_element[element.id]
        registration_id = f"style/{element.domain}"
        recipe = recipe_documents[recipe_id]
        registrations.setdefault(
            registration_id,
            {
                "element_types": [element.kind],
                "intents": {
                    "domain": element.domain,
                    "physical_recipe_fingerprint": recipe["fingerprint"],
                    "source_signals": list(element.source_signals),
                },
                "required_capabilities": [],
                "native_id": f"AtomDocs-{short_hash(registration_id)}",
                "properties": {
                    "ooxml_containers": recipe["containers"],
                },
            },
        )
        registration_for_element[element.id] = registration_id
    return (
        dict(sorted(recipe_documents.items())),
        dict(sorted(registrations.items())),
        registration_for_element,
    )


def audit_normalized_template(result: NormalizedTemplate) -> None:
    package, document, styles_root = read_package(result.docx)
    styles = json.loads(result.styles_yaml)
    bindings = json.loads(result.bindings_yaml)["bindings"]
    if len(bindings) != result.element_count:
        raise TemplateNormalizationError("not every style-bearing element is bound")
    targets = [item["target"] for item in bindings.values()]
    if len(targets) != len(set(targets)):
        raise TemplateNormalizationError("a target is bound more than once")
    stories = story_parts(package, document)
    roles = story_roles(package, document, stories)
    by_target = {
        f"{part}::{node_path(node)}": node
        for part, root in stories.items()
        for node in root.iter()
    }
    observed = {
        f"{element.part}::{element.path}": element
        for part, root in stories.items()
        for element in observe(
            root,
            StyleTable(styles_root),
            part=part,
            story_role=roles[part],
        )
    }
    for binding in bindings.values():
        target = binding["target"]
        node = by_target.get(target)
        if node is None:
            raise TemplateNormalizationError(f"bound target is absent: {target}")
        registration = styles["registered_styles"][binding["registered_style"]]
        recipe = registration["properties"]["ooxml_containers"]
        element = observed.get(target)
        if element is None:
            raise TemplateNormalizationError(
                f"bound style-bearing element is absent: {target}"
            )
        actual = {
            name: compact_xml(name, values)
            for name, values in _canonical_container_values(element).items()
        }
        if actual != recipe:
            raise TemplateNormalizationError(
                f"computed {binding['kind']} differs from registered recipe at {target}"
            )


def read_package(
    payload: bytes,
) -> tuple[dict[str, bytes], etree._Element, etree._Element]:
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            package = {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
    except zipfile.BadZipFile as exc:
        raise TemplateNormalizationError("invalid DOCX package") from exc
    required = {"word/document.xml", "word/styles.xml"}
    if not required <= package.keys():
        raise TemplateNormalizationError(f"DOCX lacks package parts: {sorted(required - package.keys())}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
    document = etree.fromstring(package["word/document.xml"], parser)
    styles = etree.fromstring(package["word/styles.xml"], parser)
    return package, document, styles


def story_parts(
    package: dict[str, bytes],
    document: etree._Element,
) -> dict[str, etree._Element]:
    """Read every WordprocessingML story that can contribute visible content."""

    selected = {"word/document.xml": document}
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
    patterns = (
        r"word/header\d+\.xml",
        r"word/footer\d+\.xml",
        r"word/(?:footnotes|endnotes|comments)\.xml",
        r"word/glossary/document\.xml",
    )
    for part, payload in package.items():
        if part in selected or not any(re.fullmatch(pattern, part) for pattern in patterns):
            continue
        try:
            selected[part] = etree.fromstring(payload, parser)
        except etree.XMLSyntaxError as exc:
            raise TemplateNormalizationError(f"invalid XML story part: {part}") from exc
    unsupported = sorted(
        {
            f"{part}:{etree.QName(node).localname}"
            for part, root in selected.items()
            for node in root.iter()
            if etree.QName(node).localname in UNSUPPORTED
        }
    )
    if unsupported:
        raise TemplateNormalizationError(
            f"unsupported observed structures: {unsupported}"
        )
    return selected


def story_roles(
    package: dict[str, bytes],
    document: etree._Element,
    stories: dict[str, etree._Element],
) -> dict[str, str]:
    """Derive header/footer roles from section usage rather than part names."""

    roles: dict[str, list[str]] = defaultdict(list)
    roles["word/document.xml"].append("main")
    relationships_payload = package.get("word/_rels/document.xml.rels")
    relationship_targets: dict[str, str] = {}
    if relationships_payload is not None:
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        try:
            relationships = etree.fromstring(relationships_payload, parser)
        except etree.XMLSyntaxError as exc:
            raise TemplateNormalizationError(
                "invalid document relationships"
            ) from exc
        relationship_targets = {
            str(node.get("Id")): posixpath.normpath(
                posixpath.join("word", str(node.get("Target")))
            )
            for node in relationships.findall(
                f"./{{{PACKAGE_REL_NS}}}Relationship"
            )
            if node.get("Id") and node.get("Target")
        }

    sections = list(document.iter(w("sectPr")))
    for section in sections:
        section_role = _sequence_role(sections, section)
        for kind in ("header", "footer"):
            for reference in section.findall(f"./w:{kind}Reference", NS):
                relationship_id = reference.get(f"{{{R_NS}}}id")
                part = relationship_targets.get(str(relationship_id))
                if part not in stories:
                    raise TemplateNormalizationError(
                        f"{kind} relationship {relationship_id!r} has no story part"
                    )
                reference_type = str(reference.get(w("type"), "default"))
                roles[part].append(
                    f"section-{section_role}/{kind}-{reference_type}"
                )

    for part in stories:
        roles.setdefault(part, [_part_kind(part)])
    return {
        part: "+".join(sorted(set(selected)))
        for part, selected in roles.items()
    }


def package_coverage(
    package: dict[str, bytes],
    stories: dict[str, etree._Element],
    elements: tuple[ObservedElement, ...],
) -> list[dict[str, Any]]:
    observed = Counter(element.part for element in elements)
    result = []
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
    for part, payload in sorted(package.items()):
        xml_elements: int | None = None
        if part.endswith((".xml", ".rels")) or part == "[Content_Types].xml":
            try:
                root = stories.get(part)
                if root is None:
                    root = etree.fromstring(payload, parser)
            except etree.XMLSyntaxError as exc:
                raise TemplateNormalizationError(f"invalid package XML part: {part}") from exc
            xml_elements = sum(1 for _ in root.iter())
        result.append(
            {
                "part": part,
                "fingerprint": fingerprint(payload),
                "size": len(payload),
                "xml_element_count": xml_elements,
                "presentable_story": part in stories,
                "style_fact_count": observed[part],
            }
        )
    return result


def element_fact(element: ObservedElement) -> dict[str, Any]:
    return {
        "id": element.id,
        "part": element.part,
        "kind": element.kind,
        "address": element.path,
        "domain": element.domain,
        "declared": {
            name: compact_xml(name, list(values))
            for name, values in element.declared_containers
        },
        "effective": {
            name: compact_xml(name, list(values))
            for name, values in element.containers
        },
        "property_sources": dict(element.property_sources),
        "source_signals": list(element.source_signals),
        "free_style": element.direct,
    }


def _part_kind(part: str) -> str:
    if re.fullmatch(r"word/header\d+\.xml", part):
        return "header"
    if re.fullmatch(r"word/footer\d+\.xml", part):
        return "footer"
    if part == "word/footnotes.xml":
        return "footnotes"
    if part == "word/endnotes.xml":
        return "endnotes"
    if part == "word/comments.xml":
        return "comments"
    if part == "word/glossary/document.xml":
        return "glossary"
    return "document"


def properties(
    container: etree._Element | None,
    excluded: set[str] | None = None,
) -> list[etree._Element]:
    if container is None:
        return []
    ignored = excluded or set()
    return [
        copy.deepcopy(child)
        for child in container
        if etree.QName(child).localname not in ignored
    ]


def clone(values: list[etree._Element]) -> list[etree._Element]:
    return [copy.deepcopy(value) for value in values]


def merge(base: list[etree._Element], override: list[etree._Element]) -> list[etree._Element]:
    order = [value.tag for value in base]
    selected = {value.tag: copy.deepcopy(value) for value in base}
    for value in override:
        if value.tag not in selected:
            order.append(value.tag)
            selected[value.tag] = copy.deepcopy(value)
            continue
        result = selected[value.tag]
        if value.tag == w("rFonts"):
            remove_shadowed_font_attributes(result, value)
        result.attrib.update(value.attrib)
        result[:] = merge(list(result), list(value))
        selected[value.tag] = result
    return [selected[name] for name in order]


def remove_shadowed_font_attributes(result: etree._Element, override: etree._Element) -> None:
    for explicit, themed in (
        ("ascii", "asciiTheme"),
        ("hAnsi", "hAnsiTheme"),
        ("eastAsia", "eastAsiaTheme"),
        ("cs", "cstheme"),
    ):
        if w(explicit) in override.attrib:
            result.attrib.pop(w(themed), None)
        if w(themed) in override.attrib:
            result.attrib.pop(w(explicit), None)


def materialize(node: etree._Element, name: str, values: list[etree._Element]) -> None:
    if etree.QName(node).localname == name:
        node[:] = clone(values)
        return
    container = node.find(f"./w:{name}", NS)
    if container is None:
        container = etree.Element(w(name))
        node.insert(0, container)
    container[:] = clone(values)


def selector(container: etree._Element | None, name: str) -> str | None:
    node = container.find(f"./w:{name}", NS) if container is not None else None
    return str(node.get(w("val"))) if node is not None and node.get(w("val")) else None


def empty_style() -> dict[str, list[etree._Element]]:
    return {name: [] for name in ("pPr", "rPr", "tblPr", "trPr", "tcPr")}


def _cell_contexts(
    tables: list[etree._Element],
) -> dict[etree._Element, tuple[int, int, str]]:
    result: dict[etree._Element, tuple[int, int, str]] = {}
    for table in tables:
        for row in table.findall("./w:tr", NS):
            column = 0
            for cell in row.findall("./w:tc", NS):
                tcpr = cell.find("./w:tcPr", NS)
                span_node = tcpr.find("./w:gridSpan", NS) if tcpr is not None else None
                span = int(span_node.get(w("val"))) if span_node is not None else 1
                merge_node = tcpr.find("./w:vMerge", NS) if tcpr is not None else None
                merge_state = (
                    str(merge_node.get(w("val")) or "continue") if merge_node is not None else "none"
                )
                result[cell] = (column, span, merge_state)
                column += span
    return result


def _row_grid_signature(row: etree._Element) -> str:
    cells = []
    for cell in row.findall("./w:tc", NS):
        tcpr = cell.find("./w:tcPr", NS)
        span = selector(tcpr, "gridSpan") or "1"
        merge = selector(tcpr, "vMerge") or (
            "continue" if tcpr is not None and tcpr.find("./w:vMerge", NS) is not None else "none"
        )
        cells.append(f"{span}:{merge}")
    return ",".join(cells)


def paragraph_context(
    paragraph: etree._Element,
    table_roles: dict[etree._Element, str],
    row_roles: dict[etree._Element, str],
    cells: dict[etree._Element, tuple[int, int, str]],
) -> str:
    cell = next((node for node in paragraph.iterancestors() if node.tag == w("tc")), None)
    if cell is None:
        return "body"
    table = next(node for node in cell.iterancestors() if node.tag == w("tbl"))
    row = next(node for node in cell.iterancestors() if node.tag == w("tr"))
    column, span, merge_state = cells[cell]
    return (
        f"{table_roles[table]}/{row_roles[row]}/column-{column}/"
        f"span-{span}/merge-{merge_state}"
    )


def _table_structure_signature(table: etree._Element) -> str:
    grid = table.find("./w:tblGrid", NS)
    columns = len(grid.findall("./w:gridCol", NS)) if grid is not None else 0
    rows = [
        _row_grid_signature(row)
        for row in table.findall("./w:tr", NS)
    ]
    return json.dumps(
        {"columns": columns, "row_shapes": rows},
        sort_keys=True,
        separators=(",", ":"),
    )


def _row_role(row: etree._Element) -> str:
    labels = []
    for cell in row.findall("./w:tc", NS):
        text = "".join(cell.xpath(".//w:t/text()", namespaces=NS))
        normalized = re.sub(r"\s+", "", text)
        if normalized:
            labels.append(normalized)
    if not labels:
        return "blank-repeated"
    # The first authored label is the structural role of a form row. Values
    # changing in later cells therefore do not change its style identity.
    return f"label-{short_hash(labels[0])}"


def _paragraph_role(paragraph: etree._Element) -> str:
    text = re.sub(
        r"\s+",
        "",
        "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)),
    )
    if not text:
        content_role = f"blank-{_blank_sequence_role(paragraph)}"
    elif re.match(r"^[（(][一二三四五六七八九十0-9]+[）)]", text):
        content_role = "subsection-heading"
    elif re.match(r"^[一二三四五六七八九十0-9]+[、,.，．]", text):
        content_role = "numbered-item"
    elif text.startswith(("格式自拟", "分析案例")):
        content_role = "authoring-instruction"
    elif text.startswith(("附件", "申报单位", "填报日期")):
        content_role = "document-label"
    else:
        content_role = "body"
    parent = paragraph.getparent()
    if parent is not None and parent.tag == w("tc"):
        siblings = parent.findall("./w:p", NS)
        return f"{content_role}-{_ordinal_role(siblings, paragraph)}"
    previous = _neighbor_text(paragraph, preceding=True)
    following = _neighbor_text(paragraph, preceding=False)
    immediate_previous = paragraph.getprevious()
    immediate_following = paragraph.getnext()
    immediate = (
        etree.QName(immediate_previous).localname
        if immediate_previous is not None
        else "boundary"
    ) + "-to-" + (
        etree.QName(immediate_following).localname
        if immediate_following is not None
        else "boundary"
    )
    context = short_hash(f"{immediate}|{previous}|{following}")
    return f"{content_role}-context-{context}"


def _run_role(
    run: etree._Element,
    paragraph: etree._Element,
    direct: list[etree._Element],
) -> str:
    runs = list(paragraph.iter(w("r")))
    position = _ordinal_role(runs, run)
    text = "".join(run.xpath("./w:t/text()", namespaces=NS))
    if text and not text.strip():
        return f"whitespace-{_run_neighbor_role(runs, run)}"
    if re.search(r"(?:19|20)\d{2}年", text) and len(text) >= 10:
        return f"named-event-{position}"
    if run.xpath("ancestor::w:hyperlink", namespaces=NS):
        return f"hyperlink-{position}"
    names = {etree.QName(node).localname for node in direct}
    source_shape = shape(direct)
    emphasis = names & {"b", "bCs", "caps", "color", "i", "iCs", "smallCaps", "strike", "u"}
    if emphasis:
        return (
            "emphasis-"
            + "-".join(sorted(emphasis))
            + f"-shape-{source_shape}-{position}"
        )
    if len(runs) > 1 and direct:
        # A fragment whose only distinction is font/size is still an explicit
        # inline role; the ID records the semantic distinction, never its
        # concrete value or native address.
        return f"inline-fragment-shape-{source_shape}-{position}"
    return f"text-{position}"


def _ordinal_role(nodes: list[etree._Element], selected: etree._Element) -> str:
    if len(nodes) <= 1:
        return "single"
    index = nodes.index(selected)
    if index == 0:
        return "first"
    if index == len(nodes) - 1:
        return "last"
    return "middle"


def _sequence_role(nodes: list[etree._Element], selected: etree._Element) -> str:
    if len(nodes) <= 1:
        return "single"
    index = nodes.index(selected)
    if index == 0:
        return "first"
    if index == len(nodes) - 1:
        return "last"
    return f"middle-{index + 1}-of-{len(nodes)}"


def _neighbor_text(paragraph: etree._Element, *, preceding: bool) -> str:
    selected = paragraph.getprevious() if preceding else paragraph.getnext()
    while selected is not None:
        if selected.tag == w("p"):
            text = re.sub(
                r"\s+",
                "",
                "".join(selected.xpath(".//w:t/text()", namespaces=NS)),
            )
            if text:
                return text[:80]
        selected = selected.getprevious() if preceding else selected.getnext()
    return "story-boundary"


def _blank_sequence_role(paragraph: etree._Element) -> str:
    def blank(node: etree._Element | None) -> bool:
        return bool(
            node is not None
            and node.tag == w("p")
            and not "".join(node.xpath(".//w:t/text()", namespaces=NS)).strip()
        )

    sequence = [paragraph]
    previous = paragraph.getprevious()
    while blank(previous):
        sequence.insert(0, previous)
        previous = previous.getprevious()
    following = paragraph.getnext()
    while blank(following):
        sequence.append(following)
        following = following.getnext()
    if len(sequence) == 1:
        return "single"
    index = sequence.index(paragraph)
    if index == 0:
        return "first"
    if index == len(sequence) - 1:
        return "last"
    return f"middle-{index + 1}-of-{len(sequence)}"


def _run_neighbor_role(
    runs: list[etree._Element],
    selected: etree._Element,
) -> str:
    index = runs.index(selected)

    def token(run: etree._Element | None) -> str:
        if run is None:
            return "boundary"
        symbol = run.find("./w:sym", NS)
        if symbol is not None:
            value = str(symbol.get(w("char"), "unknown"))
            return f"symbol-{value.casefold()}"
        text = "".join(run.xpath("./w:t/text()", namespaces=NS)).strip()
        if text:
            return "text"
        return "other"

    before = runs[index - 1] if index else None
    before_before = runs[index - 2] if index >= 2 else None
    after = runs[index + 1] if index + 1 < len(runs) else None
    return f"{token(before_before)}-{token(before)}-to-{token(after)}"


def compact_xml(name: str, values: list[etree._Element]) -> str:
    container = etree.Element(w(name), nsmap={"w": W_NS})
    container.extend(clone(values))
    return etree.tostring(container, encoding="unicode", with_tail=False)


def compact_existing(node: etree._Element) -> str:
    return compact_xml(etree.QName(node).localname, list(node))


def _architecture_containers(element: ObservedElement) -> dict[str, str]:
    return {
        name: compact_xml(name, values)
        for name, values in _canonical_container_values(element).items()
    }


def _canonical_container_values(
    element: ObservedElement,
) -> dict[str, list[etree._Element]]:
    selected = {
        name: clone(list(values)) for name, values in element.containers
    }
    if element.kind == "run":
        for name, values in tuple(selected.items()):
            selected[name] = [
                node
                for node in values
                if not (
                    node.tag == w("highlight")
                    and node.get(w("val"), "none") == "none"
                )
            ]
        for font in (
            node
            for values in selected.values()
            for node in values
            if node.tag == w("rFonts")
        ):
            if any(
                w(name) in font.attrib
                for name in ("ascii", "hAnsi", "eastAsia", "cs")
            ):
                font.attrib.pop(w("hint"), None)
    return selected


def _property_paths(name: str, values: list[etree._Element]) -> tuple[str, ...]:
    result: list[str] = []

    def visit(node: etree._Element, prefix: str) -> None:
        local = etree.QName(node).localname
        selected = f"{prefix}/{local}"
        if not node.attrib and not len(node):
            result.append(selected)
        for attribute in sorted(node.attrib):
            result.append(f"{selected}@{etree.QName(attribute).localname}")
        for child in node:
            visit(child, selected)

    for value in values:
        visit(value, name)
    return tuple(result)


def shape(values: list[etree._Element]) -> str:
    return short_hash(
        ",".join(
            f"{etree.QName(node).localname}({','.join(sorted(etree.QName(k).localname for k in node.attrib))})"
            for node in values
        )
    )


def short_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:10]


def fingerprint(payload: bytes) -> str:
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def fingerprint_json(value: Any) -> str:
    return fingerprint(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def node_path(node: etree._Element) -> str:
    return node.getroottree().getpath(node)


def replace_part(package: dict[str, bytes], name: str, replacement: bytes) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(
        output,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for part, payload in package.items():
            archive.writestr(part, replacement if part == name else payload)
    return output.getvalue()


def content_markdown(
    stories: dict[str, etree._Element],
    elements: tuple[ObservedElement, ...],
) -> bytes:
    ids_by_target = {
        (element.part, element.path): element.id for element in elements
    }
    lines = ["# DOCX normalized content", ""]
    for part, document in sorted(stories.items()):
        lines.extend((f"## Story `{part}`", ""))
        for paragraph in document.iter(w("p")):
            paragraph_id = ids_by_target[(part, node_path(paragraph))]
            lines.append(f"<!-- atomdocs: id={paragraph_id} kind=paragraph -->")
            fragments: list[str] = []
            for run in paragraph.iter(w("r")):
                run_id = ids_by_target[(part, node_path(run))]
                text = "".join(run.xpath("./w:t/text()", namespaces=NS))
                instruction = "".join(
                    run.xpath("./w:instrText/text()", namespaces=NS)
                )
                symbol = run.find("./w:sym", NS)
                br = run.find("./w:br", NS)
                field = run.find("./w:fldChar", NS)
                if symbol is not None:
                    text = (
                        f"{{{{symbol font={symbol.get(w('font'), '')!r} "
                        f"char={symbol.get(w('char'), '')!r}}}}}"
                    )
                elif br is not None:
                    text = f"{{{{break type={br.get(w('type'), 'line')!r}}}}}"
                elif instruction:
                    text = f"{{{{field-instruction {instruction!r}}}}}"
                elif field is not None:
                    text = f"{{{{field {field.get(w('fldCharType'), '')!r}}}}}"
                fragments.append(f"<!-- atomdocs: run={run_id} -->{text}")
            lines.extend(("".join(fragments), ""))
    return "\n".join(lines).encode("utf-8")


def json_document(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
