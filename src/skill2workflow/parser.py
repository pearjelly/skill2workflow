"""Parse standard SKILL.md files into a Skill IR."""

from __future__ import annotations

import re
from array import array
from bisect import bisect_right
from pathlib import Path
from typing import Any, Dict, List, Tuple, Optional, Iterator

from markdown_it import MarkdownIt

from ._skill_source import MAX_SKILL_FILE_BYTES
from .http_assertions import load_assertion_json, load_skill_json, skill_http_assertion_binding
from .skill_http import skill_http_action_binding, skill_http_retry
from .input_schema import INPUT_SCHEMA_MAX_BYTES
from .skill_input import SKILL_INPUT_SCHEMA_ERROR, skill_input_schema_contract
from .frontmatter import SkillCommentError, SkillFenceError, SkillHttpUrlError, SkillNumberPrecisionError, parse_frontmatter
from .skill_version import SKILL_WORKFLOW_VERSION_ERROR, skill_workflow_version
from .inference import HUMAN_TERMS, VERIFY_TERMS, TOOL_TERMS, matched_term
from .agent_protocol import skill_agent_config
from .models import SkillIR

# Block token maps preserve physical source positions. Inline Markup is
# authored data, and no rendering or link resolution is needed to compile it.
_COMMONMARK = MarkdownIt("commonmark").disable("inline")
SkillLines = List[Tuple[int, str, bool]]


_RESERVED_COMMENT = re.compile(r'<!--\s*skill2workflow\b', re.IGNORECASE)


def parse_skill_file(path: Path, *, require_ordered_steps: bool = False) -> SkillIR:
    """Parse a SKILL.md file into the project Skill IR."""
    source_path = Path(path)
    text = read_skill_text(source_path)
    return parse_skill_text(text, source_path=str(source_path), require_ordered_steps=require_ordered_steps)


def read_skill_text(path: Path) -> str:
    """Read one bounded local SKILL.md through the safe file boundary."""

    return _read_skill_file(Path(path))


def parse_skill_text(text: str, *, source_path: str = "SKILL.md", require_ordered_steps: bool = False) -> SkillIR:
    """Parse bounded in-memory SKILL.md text without reading a filesystem path."""

    if not isinstance(text, str):
        raise ValueError("SKILL.md text must be a string")
    if not isinstance(source_path, str) or not source_path:
        raise ValueError("SKILL.md source path must be a non-empty string")
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("SKILL.md text must be valid UTF-8") from error
    if len(encoded) > MAX_SKILL_FILE_BYTES:
        raise ValueError(f"SKILL.md exceeds {MAX_SKILL_FILE_BYTES} bytes")
    # Interpret a signature only at the start, after counting its three bytes.
    # A second mark could hide the frontmatter delimiter and change workflow identity.
    if text.startswith("\ufeff\ufeff"):
        raise ValueError("SKILL.md has multiple leading UTF-8 byte order marks; save with at most one")
    text = text.removeprefix("\ufeff")
    metadata, body, body_start_line = _parse_frontmatter(text)
    lines = list(_fence_aware_lines(body, body_start_line))
    input_schema = _extract_input_schema_declaration(lines)
    workflow_version = _extract_workflow_version_declaration(lines)
    checklist_details = _extract_ordered_step_details(lines, require_ordered_steps=require_ordered_steps)
    checklist = [_format_step_detail(step) for step in checklist_details]
    sections = _parse_sections(lines)
    declaration_lines = {
        step['line'] for step in checklist_details
        if step.get('node_type') is not None
    }
    guidance_body = '\n'.join(
        '' if fenced else (
            re.sub(r'[ \t]+<!-- skill2workflow: (?:human_gate|http|http_assert|decision|step|agent|parallel|for_each|sub_workflow|wait_signal|timer)(?: \{.*\})? -->[ \t]*$', '', line)
            if line_number in declaration_lines else line
        )
        for line_number, line, fenced in lines
    )

    ir: SkillIR = {
        "metadata": metadata,
        "description": metadata.get("description", ""),
        "hard_gates": _extract_hard_gates(guidance_body),
        "ordered_steps": checklist,
        "ordered_step_details": checklist_details,
        "tool_hints": _find_lines(guidance_body, TOOL_TERMS),
        "human_gates": _find_lines(
            guidance_body,
            HUMAN_TERMS,
            skip_section_terms=("verification", "validation"),
        ),
        "verification_rules": _find_lines(guidance_body, VERIFY_TERMS),
        "sections": sections,
        "source_path": source_path,
    }
    if input_schema is not None:
        ir['input_schema'] = input_schema
    if workflow_version is not None:
        ir['workflow_version'] = workflow_version
    return ir


def _fence_content(line: str, *, allow_list_marker: bool):
    """Return content and conservative container position in linear work."""
    index = 0
    size = len(line)
    column = 0
    quotes = []
    list_marker = False
    while index < size:
        while index < size and line[index] in ' \t':
            column = column + 1 if line[index] == ' ' else (column // 4 + 1) * 4
            index += 1
        if index < size and line[index] == '>':
            quotes.append(column)
            index += 1
            if index < size and line[index] == ' ':
                index += 1
            column = 0
            continue
        if allow_list_marker and index + 1 < size:
            if line[index] in '-+*' and line[index + 1] in ' \t':
                list_marker = True
                column += 1
                index += 1
                continue
            end = index
            while end < size and end - index < 9 and '0' <= line[end] <= '9':
                end += 1
            if (end > index and end + 1 < size and line[end] in '.)'
                    and line[end + 1] in ' \t'):
                list_marker = True
                column += end + 1 - index
                index = end + 1
                continue
        break
    return line[index:], tuple(quotes), column, list_marker


def _fence_aware_lines(body: str, start_line: int) -> Iterator[Tuple[int, str, bool]]:
    """Classify fenced examples and supported HTML comments as inert."""
    lines = body.splitlines()
    code_lines: set[int] = set()
    html_lines: set[int] = set()
    headings = {}
    for token in _COMMONMARK.parse("\n".join(lines)):
        if token.map is None:
            continue
        begin, end = token.map
        if token.type == "code_block":
            code_lines.update(range(begin, end))
        elif token.type == "html_block" and not token.content.lstrip().lower().startswith((
                "<!--", "<hard-gate>", "</hard-gate>")):
            html_lines.update(range(begin, end))
        elif token.type == "heading_open" and token.level == 0 and token.markup in ("=", "-") and end == begin + 2:
            headings[begin] = ("#" * int(token.tag[1:])) + " " + lines[begin].strip()
            headings[begin + 1] = ""
    fence_char, fence_length = '', 0
    fence_quotes, fence_indent = (), 0
    fence_start = start_line
    html_comment = False
    list_comment = False
    inline_comment = False
    comment_start = None
    for index, raw in enumerate(lines):
        line_number = index + start_line
        line = headings.get(index, raw)
        # A standalone reserved declaration still gets its precise misplaced
        # declaration diagnostic. Numbered examples in indented code stay inert.
        if not html_comment and not fence_char and (
            index in html_lines or index in code_lines and not _RESERVED_COMMENT.match(raw.lstrip())
        ):
            yield line_number, raw, True
            continue
        if html_comment:
            html_comment, tail = _comment_tail(line, 0)
            if html_comment and '-->' in line:
                comment_start = line_number
            if not html_comment and tail < len(line):
                if list_comment:
                    raise SkillCommentError('SKILL.md list comment closing line must not contain visible text', 'ambiguous_html_comment', line_number)
                if inline_comment:
                    raise SkillCommentError('SKILL.md inline comment closing line must not contain visible text or declarations', 'ambiguous_html_comment', line_number)
                raise SkillCommentError('SKILL.md standalone comment must not share a line with visible text or declarations', 'ambiguous_html_comment', line_number)
            if not html_comment:
                list_comment = False
                inline_comment = False
            yield line_number, line, True
            continue
        if fence_char:
            content, quotes, indent, _ = _fence_content(line, allow_list_marker=False)
            closing = re.fullmatch(r'([`~]{3,})[ \t]*', content)
            if (closing and quotes == fence_quotes
                    and fence_indent <= indent <= fence_indent + 3
                    and set(closing.group(1)) == {fence_char}
                    and len(closing.group(1)) >= fence_length):
                fence_char = ''
            yield line_number, line, True
            continue
        if re.match(r'^ {0,3}<!--(?!\s*skill2workflow\b)', line, re.IGNORECASE):
            html_comment, tail = _comment_tail(line, line.index('<!--') + 4)
            if not html_comment and tail < len(line):
                raise SkillCommentError('SKILL.md standalone comment must not share a line with visible text or declarations', 'ambiguous_html_comment', line_number)
            if html_comment:
                comment_start = line_number
            yield line_number, line, True
            continue
        list_start = re.match(
            r'^(?P<prefix>[ \t]*(?:[-+*][ \t]+(?:\[[ xX]\][ \t]+)?|'
            r'\[[ xX]\][ \t]+|\d+[.)][ \t]+))<!--(?!\s*skill2workflow\b)',
            line, re.IGNORECASE,
        )
        if list_start:
            html_comment, tail = _comment_tail(line, list_start.end())
            if html_comment:
                list_comment = True
                comment_start = line_number
                yield line_number, line, True
                continue
            if tail == len(line):
                yield line_number, line, True
                continue
            line = list_start.group('prefix') + line[tail:]
        content, quotes, indent, has_list = _fence_content(line, allow_list_marker=True)
        opening = re.match(r'^(`{3,}|~{3,})(.*)$', content)
        if opening and not (opening.group(1)[0] == '`' and '`' in opening.group(2)):
            fence_char, fence_length = opening.group(1)[0], len(opening.group(1))
            fence_quotes = quotes
            fence_indent = indent if has_list or indent >= 4 else 0
            fence_start = line_number
            yield line_number, line, True
        else:
            line, html_comment = _strip_inline_comments(line)
            inline_comment = html_comment
            if html_comment:
                comment_start = line_number
            yield line_number, line, False
    if fence_char:
        raise SkillFenceError(fence_start)
    if html_comment:
        raise SkillCommentError('Unclosed SKILL.md HTML comment', 'unclosed_html_comment', comment_start)


def _comment_tail(line: str, position: int):
    """Find text after adjacent ordinary comments, preserving reserved markers."""
    while True:
        end = line.find('-->', position)
        if end < 0:
            return True, len(line)
        position = end + 3
        while position < len(line) and line[position] in ' \t':
            position += 1
        if not line.startswith('<!--', position) or _RESERVED_COMMENT.match(line, position):
            return False, position
        position += 4


def _strip_inline_comments(line: str):
    """Remove ordinary inline comments without touching code spans or annotations."""
    if '<!--' not in line:
        return line, False
    runs: Dict[int, array[int]] = {}
    for match in re.finditer(r'`+', line):
        runs.setdefault(len(match.group()), array('I')).append(match.start())
    pieces = []
    cursor = 0
    code_end = -1
    for match in re.finditer(r'`+|<!--', line):
        start = match.start()
        if start < cursor or start < code_end:
            continue
        token = match.group()
        if token[0] == '`':
            if _markdown_escaped(line, start):
                continue
            positions = runs[len(token)]
            next_index = bisect_right(positions, start)
            if next_index < len(positions):
                code_end = positions[next_index] + len(token)
            continue
        if _markdown_escaped(line, start):
            continue
        if _RESERVED_COMMENT.match(line, start):
            break
        pieces.append(line[cursor:start])
        end = line.find('-->', match.end())
        if end < 0:
            return ''.join(pieces), True
        cursor = end + 3
    pieces.append(line[cursor:])
    return ''.join(pieces), False


def _markdown_escaped(line: str, position: int) -> bool:
    index = position - 1
    while index >= 0 and line[index] == '\\':
        index -= 1
    return (position - index - 1) % 2 == 1


def _extract_workflow_version_declaration(lines: SkillLines):
    """Read one explicit standalone version without shifting source lines."""
    version = None
    for index, (number, line, fenced) in enumerate(lines):
        if fenced:
            continue
        if not re.search(r'<!--\s*skill2workflow\s*:\s*workflow_version\b', line, re.IGNORECASE):
            continue
        match = re.fullmatch(r' {0,3}<!-- skill2workflow: workflow_version ([A-Za-z0-9][A-Za-z0-9._-]{0,127}) -->[ \t]*', line)
        if version is not None or match is None:
            raise ValueError(SKILL_WORKFLOW_VERSION_ERROR)
        version = skill_workflow_version(match.group(1))
        lines[index] = (number, "", False)
    return version


def _extract_input_schema_declaration(lines: SkillLines):
    """Remove one active data declaration without shifting any source lines."""
    schema = None
    for index, (line_number, line, fenced) in enumerate(lines):
        if fenced:
            continue
        if not re.search(r'<!--\s*skill2workflow\s*:\s*input_schema\b', line, re.IGNORECASE):
            continue
        match = re.fullmatch(r' {0,3}<!-- skill2workflow: input_schema (\{.*\}) -->[ \t]*', line)
        try:
            if schema is not None or match is None:
                raise ValueError()
            payload = match.group(1)
            if len(payload.encode('utf-8')) > INPUT_SCHEMA_MAX_BYTES or '<!--' in payload or '-->' in payload:
                raise ValueError()
            schema = skill_input_schema_contract(load_skill_json(payload))
        except SkillNumberPrecisionError as error:
            raise SkillNumberPrecisionError(line_number, input_schema=True) from error
        except (ValueError, TypeError, OverflowError, RecursionError) as error:
            raise ValueError(SKILL_INPUT_SCHEMA_ERROR) from error
        lines[index] = (line_number, "", False)
    return schema


def _read_skill_file(path: Path) -> str:
    """Read one bounded SKILL.md without following path replacement races."""

    from .security.safe_io import read_stable_regular_file
    raw = read_stable_regular_file(path, label="SKILL.md", max_bytes=MAX_SKILL_FILE_BYTES,
                                   oversized_message=f"SKILL.md exceeds {MAX_SKILL_FILE_BYTES} bytes",
                                   owner_only=False, preserve_os_errors=True)
    return raw.decode("utf-8")


def _parse_frontmatter(text: str) -> Tuple[Dict[str, Any], str, int]:
    return parse_frontmatter(text)


def _parse_sections(source: SkillLines) -> Dict[str, str]:
    sections: Dict[str, List[str]] = {}
    current = "_root"
    sections[current] = []

    for _, line, fenced in source:
        heading = None if fenced else re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if heading:
            current = heading.group(2).strip()
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)

    return {title: "\n".join(lines).strip() for title, lines in sections.items()}


def _extract_hard_gates(body: str) -> List[str]:
    gates = []
    for match in re.finditer(r"<HARD-GATE>(.*?)</HARD-GATE>", body, flags=re.DOTALL | re.IGNORECASE):
        content = "\n".join(line.strip() for line in match.group(1).strip().splitlines())
        if content:
            gates.append(content)
    return gates


def _extract_ordered_step_details(lines: SkillLines, *, require_ordered_steps: bool) -> List[Dict[str, Any]]:
    steps, checklist_line = _extract_checklist_details(lines)
    process_line = None
    if checklist_line is None:
        steps, process_line = _extract_process_step_details(lines)
    _apply_step_annotations(lines, steps)
    # Use the same selected list and original heading positions that feed the
    # compiler. A synthetic fallback can have the same ID as an authored step.
    if require_ordered_steps and not steps:
        if checklist_line is not None:
            repair = (f"A Checklist heading at line {checklist_line} takes precedence even when empty. "
                      "Add an item there, or rename unused Checklist headings to use numbered Steps or Workflow.")
        elif process_line is not None:
            repair = (f"Add a top-level numbered item under the process heading at line {process_line}, "
                      "for example '1. Review the request'.")
        else:
            repair = ("Add an item under ## Checklist, or add a numbered list under ## Steps or ## Workflow, "
                      "outside code fences and comments.")
        raise ValueError("No supported ordered steps were found. " + repair)
    return steps


def _apply_step_annotations(lines: SkillLines, steps: List[Dict[str, Any]]) -> None:
    selected = {step['line']: step for step in steps}
    for line_number, line, fenced in lines:
        if fenced:
            continue
        reserved = re.findall(r'<!--\s*skill2workflow\b', line, re.IGNORECASE)
        if not reserved:
            continue
        annotation = re.search(r'[ \t]+<!-- skill2workflow: (human_gate|http|http_assert|decision|step|agent|parallel|for_each|sub_workflow|wait_signal|timer)(?: (\{.*\}))? -->[ \t]*$', line)
        if len(reserved) != 1 or annotation is None or line_number not in selected:
            raise ValueError('Invalid Skill step annotation')
        content = re.sub(
            r'^\s*(?:[-*]\s+\[[ xX]\]\s+|\[[ xX]\]\s+|[-+*]\s+|\d+[.)]\s+)',
            '', line[:annotation.start()] + ' ', count=1,
        )
        title, detail = _split_step_title_detail(content)
        if not title:
            raise ValueError('Invalid Skill step annotation')
        selected[line_number].update(title=title, detail=detail)
        try:
            kind, payload = annotation.group(1), annotation.group(2)
            if payload is None and kind != 'human_gate':
                raise ValueError('configuration required')
            if payload is not None and ('<!--' in payload or '-->' in payload):
                raise ValueError('nested comment delimiter')
            load_config = load_skill_json if kind in {'http', 'http_assert'} else load_assertion_json
            config = load_config(payload) if payload is not None else {}
            extension = {}
            fields = {"guard", "side_effect", "compensation"}
            fields.update({"parallel": {"branches", "max_concurrency"},
                           "for_each": {"items", "body", "max_items", "max_concurrency"},
                           "sub_workflow": {"workflow_id", "version"}, "wait_signal": {"signal"},
                           "timer": {"delay_ms"}, "human_gate": {"form_schema", "quorum"}}.get(kind, set()))
            for key in fields & config.keys():
                extension[key] = config.pop(key)
            if extension or kind in {"parallel", "for_each", "sub_workflow", "wait_signal", "timer"}:
                selected[line_number]["extension"] = extension
            if kind == 'decision':
                if set(config) != {'branches', 'default'}:
                    raise ValueError('decision branches and default required')
                selected[line_number].update(node_type='decision', decision=config)
                continue
            if 'next' in config:
                target = config.pop('next')
                if not ((type(target) is int and target > 0) or (isinstance(target, str) and target.strip())):
                    raise ValueError('invalid next step')
                selected[line_number]['next'] = target
            if kind == 'agent':
                config = skill_agent_config(config)
                selected[line_number].update(node_type='tool_call', agent=config,
                                             connector={'id': config['connector'], 'kind': 'agent'})
            elif kind in {'human_gate', 'step', 'parallel', 'for_each', 'sub_workflow', 'wait_signal', 'timer'}:
                if config:
                    raise ValueError('unsupported step configuration')
                selected[line_number]['node_type'] = kind
            else:
                if 'retry' in config:
                    selected[line_number]['http_retry'] = skill_http_retry(config.pop('retry'))
                factory = skill_http_action_binding if kind == 'http' else skill_http_assertion_binding
                selected[line_number].update(node_type='tool_call', connector=factory(config))
        except SkillHttpUrlError as error:
            error.line = line_number
            raise
        except SkillNumberPrecisionError as error:
            raise SkillNumberPrecisionError(line_number) from error
        except (ValueError, TypeError, RecursionError, OverflowError) as error:
            raise ValueError('Invalid Skill step annotation') from error
    # Never let an unrecognized reserved declaration fall through to inference.
    for step in steps:
        if 'node_type' not in step and re.search(
            r'<!--\s*skill2workflow\b', str(step['title']) + str(step['detail']), re.IGNORECASE
        ):
            raise ValueError('Invalid Skill step annotation')


def _extract_checklist_details(lines: SkillLines) -> Tuple[List[Dict[str, Any]], Optional[int]]:
    """Read Checklist items with existing list and empty-section precedence."""

    items: List[Dict[str, Any]] = []
    current_section = "_root"
    first_heading_line = None

    for line_number, raw_line, fenced in lines:
        if fenced:
            continue

        heading = re.match(r"^(#{1,6})\s+(.+?)\s*$", raw_line)
        if heading:
            current_section = heading.group(2).strip()
            if first_heading_line is None and "checklist" in current_section.lower():
                first_heading_line = line_number
            continue

        if "checklist" not in current_section.lower():
            continue

        match = re.match(
            r"^\s*(?:[-*]\s+\[[ xX]\]\s+|\[[ xX]\]\s+|[-*]\s+|\d+[.)]\s+)(.+?)\s*$",
            raw_line,
        )
        if not match:
            continue

        title, detail = _split_step_title_detail(match.group(1))
        if title:
            items.append(
                {
                    "title": title,
                    "detail": detail,
                    "line": line_number,
                    "section": current_section,
                }
            )

    return items, first_heading_line


def _extract_process_step_details(lines: SkillLines) -> Tuple[List[Dict[str, Any]], Optional[int]]:
    """Read one explicit numbered process without interpreting prose or examples."""

    sections = []
    current: Optional[List[Tuple[int, bool, str, int, str]]] = None
    current_section = ""
    first_heading_line = None
    for line_number, raw_line, fenced in lines:
        if fenced:
            continue

        heading = re.match(r"^ {0,3}#{1,6}(?:[ \t]+(.*?))?[ \t]*$", raw_line)
        if heading:
            current_section = re.sub(r"[ \t]+#+[ \t]*$", "", heading.group(1) or "").strip()
            current = None
            if current_section.lower() in {"workflow", "steps"}:
                if first_heading_line is None:
                    first_heading_line = line_number
                current = []
                sections.append(current)
            continue
        if current is None:
            continue
        # Include bullet markers when choosing the outer indentation, so a
        # numbered sublist under an unnumbered Notes item is never promoted.
        item = re.match(
            r"^( {0,3})(?:(\d+[.)])|[-+*])(?:[ \t]+(.*?))?[ \t]*$", raw_line
        )
        if item:
            current.append((
                len(item.group(1)), bool(item.group(2)), item.group(3) or "",
                line_number, current_section,
            ))

    populated = []
    for section in sections:
        if not section:
            continue
        outer_indent = min(item[0] for item in section)
        steps = []
        for indent, numbered, content, line_number, section_name in section:
            if not numbered or indent != outer_indent:
                continue
            title, detail = _split_step_title_detail(content)
            if title:
                steps.append({
                    "title": title, "detail": detail,
                    "line": line_number, "section": section_name,
                })
        if steps:
            populated.append(steps)
    if len(populated) > 1:
        raise ValueError(
            "SKILL.md has multiple Workflow or Steps sections; "
            "use one process section or an explicit Checklist"
        )
    return (populated[0] if populated else []), first_heading_line


def _clean_markdown_item(value: str) -> str:
    value = value.strip()
    value = re.sub(r"^\*\*(.+?)\*\*", r"\1", value)
    value = value.replace("**", "")
    return value.strip()


def _split_step_title_detail(value: str) -> Tuple[str, str]:
    value = value.strip()
    bold = re.match(r"^\*\*(.+?)\*\*\s*(?:[—-]\s*(.+))?$", value)
    if bold:
        return bold.group(1).strip(), (bold.group(2) or "").strip()

    cleaned = _clean_markdown_item(value)
    split = re.match(r"^(.+?)\s+[—-]\s+(.+)$", cleaned)
    if split:
        return split.group(1).strip(), split.group(2).strip()
    return cleaned, ""


def _format_step_detail(step: Dict[str, Any]) -> str:
    title = str(step["title"])
    detail = str(step.get("detail") or "")
    if detail:
        return f"{title} — {detail}"
    return title


def _find_lines(
    body: str,
    needles: Tuple[str, ...],
    skip_section_terms: Tuple[str, ...] = (),
) -> List[str]:
    lowered_skip_sections = tuple(term.lower() for term in skip_section_terms)
    matches = []
    current_section = "_root"
    for raw_line in body.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*$", raw_line)
        if heading:
            current_section = heading.group(2).strip()
            continue
        if any(term in current_section.lower() for term in lowered_skip_sections):
            continue

        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            continue
        if matched_term(line, needles) is not None:
            matches.append(line)
    return matches
