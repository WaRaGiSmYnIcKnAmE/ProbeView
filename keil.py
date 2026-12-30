"""Read local µVision targets. No compiler, shell or project hooks are executed."""

from dataclasses import dataclass
from pathlib import Path
import re
from defusedxml.ElementTree import parse
from tree_sitter import Language, Parser
import tree_sitter_c


def parser():
    return Parser(Language(tree_sitter_c.language()))


@dataclass
class Target:
    name: str
    device: str
    axf: Path
    files: list
    includes: list


def local(base, text):
    text = text.strip().replace("\\", "/")
    if text.startswith("//") or "://" in text:
        raise ValueError("Сетевые пути проекта не поддерживаются")
    return (base / text).resolve()


def targets(project):
    project = Path(project)
    root = parse(project).getroot()
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    result = []
    for target in root.findall(".//Targets/Target"):
        name = target.findtext("TargetName", "Target")
        common = target.find("./TargetOption/TargetCommonOption")
        if common is None:
            continue
        output = local(project.parent, common.findtext("OutputDirectory", "Objects"))
        filename = common.findtext("OutputName") or project.stem
        axf = local(
            output,
            filename
            if filename.lower().endswith((".axf", ".elf"))
            else filename + ".axf",
        )
        includes = [
            local(project.parent, s)
            for item in target.findall(".//Cads/VariousControls/IncludePath")
            for s in (item.text or "").split(";")
            if s.strip()
        ]
        files = []
        for group in target.findall("./Groups/Group"):
            if group.findtext("./GroupOption/CommonProperty/IncludeInBuild") == "0":
                continue
            for file in group.findall("./Files/File"):
                if file.findtext("./FileOption/CommonProperty/IncludeInBuild") == "0":
                    continue
                path = local(project.parent, file.findtext("FilePath", ""))
                if path.suffix.lower() in (".c", ".h"):
                    files.append(path)
        result.append(Target(name, common.findtext("Device", ""), axf, files, includes))
    if not result:
        raise ValueError("В проекте нет доступных конфигураций µVision")
    return result


def text(node):
    return node.text.decode("utf-8", "replace") if node else ""


def integer(token, constants):
    token = token.strip()
    if token in constants:
        return constants[token]
    if not re.fullmatch(
        r"[+-]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|0|[1-9][0-9]*)[uUlL]*", token
    ):
        return None
    return int(token.rstrip("uUlL"), 0)


def enum_values(node, constants):
    body = node.child_by_field_name("body")
    if not body:
        return None
    result = {}
    value = -1
    for member in body.named_children:
        if member.type == "comment":
            continue
        if member.type != "enumerator":
            return None
        name = text(member.child_by_field_name("name"))
        expr = member.child_by_field_name("value")
        value = integer(text(expr), constants) if expr else value + 1
        if value is None:
            return None
        result[name] = value
    return result


@dataclass
class Suggestion:
    key: str
    rule: dict
    source: str
    reason: str


def scan(target, symbols):
    engine = parser()
    todo = list(target.files)
    seen = set()
    missing = []
    constants = {}
    enums = {}
    declarations = []
    writes = {}
    checks = []
    total = 0
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        if not path.is_file() or path.stat().st_size > 4_000_000:
            missing.append(path.name)
            continue
        data = path.read_bytes()
        total += len(data)
        if total > 64_000_000 or len(seen) > 1500:
            raise ValueError("Проект превышает лимит разбора 64 МБ или 1500 файлов")
        root = engine.parse(data).root_node
        stack = [root]
        while stack:
            node = stack.pop()
            kind = node.type
            if kind in ("comment", "string_literal"):
                continue
            stack.extend(reversed(node.named_children))
            field = node.child_by_field_name
            if kind == "preproc_include":
                name = text(field("path"))
                if not name.startswith(('"', "<")) or not name.lower().endswith(
                    ('.h"', ".h>")
                ):
                    continue
                for directory in [path.parent, *target.includes]:
                    candidate = local(directory, name[1:-1])
                    if candidate.is_file():
                        todo.append(candidate)
                        break
                else:
                    missing.append(name)
            elif kind == "preproc_def":
                value = integer(text(field("value")).strip("()"), constants)
                if value is not None:
                    constants[text(field("name"))] = value
            elif kind in ("type_definition", "declaration"):
                typ = field("type")
                if not typ:
                    continue
                tag = text(typ)
                if typ.type == "enum_specifier":
                    tag = "enum " + text(typ.child_by_field_name("name"))
                    values = enum_values(typ, constants)
                    if values:
                        constants.update(values)
                        if kind == "type_definition":
                            tag = text(field("declarator"))
                        elif tag == "enum ":
                            tag = f"{path}:{node.start_byte}"
                        enums[tag] = values
                if kind == "declaration":
                    for decl in node.children_by_field_name("declarator"):
                        if decl.type == "init_declarator":
                            decl = decl.child_by_field_name("declarator")
                        key = text(decl)
                        if key in symbols:
                            declarations.append(
                                (key, tag, f"{path}:{node.start_point.row + 1}")
                            )
            elif kind == "enum_specifier" and node.parent.type not in (
                "type_definition",
                "declaration",
            ):
                values = enum_values(node, constants)
                if values:
                    enums["enum " + text(field("name"))] = values
            elif kind in ("update_expression", "assignment_expression"):
                if path.name.lower() == "probeview_trace.h":
                    continue
                key = text(field("argument") or field("left")).replace(" ", "")
                if key not in symbols:
                    continue
                op = text(field("operator"))
                writes.setdefault(key, []).append(
                    (op, text(field("right")), f"{path}:{node.start_point.row + 1}")
                )
            elif kind == "call_expression" and text(field("function")) in (
                "assert",
                "assert_param",
            ):
                args = field("arguments")
                if args and args.named_child_count == 1:
                    expr = args.named_children[0]
                    if expr.type == "binary_expression":
                        parts = expr.child_by_field_name
                        checks.append(
                            (
                                text(parts("left")),
                                text(parts("operator")),
                                text(parts("right")),
                                f"{path}:{node.start_point.row + 1}",
                            )
                        )
    proposals = []
    for key, tag, source in declarations:
        if tag in enums and not symbols[key].aggregate:
            values = enums[tag]
            proposals.append(
                Suggestion(
                    key,
                    {"allowed": sorted(set(values.values()))},
                    source,
                    tag + " • " + ", ".join(f"{n}={v}" for n, v in values.items()),
                )
            )
    for key, op, right, source in checks:
        limit = integer(right, constants)
        if key not in symbols or limit is None or symbols[key].aggregate:
            continue
        if op in ("<", ">") and symbols[key].fmt in ("d", "f"):
            continue
        rule = {
            "<": {"high": limit - 1},
            "<=": {"high": limit},
            ">": {"low": limit + 1},
            ">=": {"low": limit},
            "==": {"allowed": [limit]},
        }.get(op)
        if rule:
            proposals.append(
                Suggestion(key, rule, source, f"assert • {key} {op} {right}")
            )
    for key, sites in writes.items():
        if not symbols[key].aggregate and all(
            op == "++" or (op == "+=" and integer(v, constants) == 1)
            for op, v, _ in sites
        ):
            proposals.append(
                Suggestion(
                    key,
                    {"counter": True},
                    sites[0][2],
                    f"Только инкременты • мест записи {len(sites)}",
                )
            )
    return proposals, writes, len(seen), sorted(set(missing))
