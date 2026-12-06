"""Bounded, non-executing SKILL frontmatter string projection, not full YAML."""

from __future__ import annotations

import re
from typing import Dict, Tuple


ERROR = "Invalid SKILL.md frontmatter"
DIAGNOSTIC_VERSION = 'skill2workflow-skill-compile-diagnostic-0.1.0'
EXTENDED_DIAGNOSTIC_VERSION = 'skill2workflow-skill-compile-diagnostic-0.2.0'
HTTP_DIAGNOSTIC_VERSION = 'skill2workflow-skill-compile-diagnostic-0.3.0'
TARGET_DIAGNOSTIC_VERSION = 'skill2workflow-skill-compile-diagnostic-0.4.0'
COMMENT_DIAGNOSTIC_VERSION = 'skill2workflow-skill-compile-diagnostic-0.5.0'
NUMBER_DIAGNOSTIC_VERSION = 'skill2workflow-skill-compile-diagnostic-0.6.0'
_DIAGNOSTIC_CODES = frozenset({'frontmatter_duplicate_key', 'frontmatter_invalid', 'frontmatter_unsupported'})


class FrontmatterError(ValueError):
    """Keep the legacy message while carrying source-free diagnostic evidence."""

    def __init__(self, code: str, line=None):
        super().__init__(ERROR)
        self.code = code
        self.line = line


class SkillHttpUrlError(ValueError):
    """Keep the library refusal stable and carry a source line for the CLI."""

    def __init__(self, line=None):
        super().__init__('Invalid Skill step annotation')
        self.line = line


class SkillHttpSchemeError(SkillHttpUrlError):
    correction = 'Use lowercase http:// or https:// at the start of the URL.'


class SkillHttpTargetError(SkillHttpUrlError):
    correction = 'Remove literal tabs from the URL and percent-encode spaces, controls and non-ASCII characters in its path or query.'


class SkillNumberPrecisionError(ValueError):
    """Preserve declaration error text while carrying a safe source location."""

    def __init__(self, line=None, *, input_schema=False):
        super().__init__('Invalid Skill input schema declaration' if input_schema
                         else 'Invalid Skill step annotation')
        self.line = line


class SkillFenceError(ValueError):
    """Report an unmatched fence without exposing source text."""

    def __init__(self, line: int):
        super().__init__(f'SKILL.md has an unclosed code fence near line {line}. Close it with a matching fence and container.')
        self.line = line


class SkillCommentError(ValueError):
    """Carry fixed comment failure evidence without source text."""

    def __init__(self, message: str, code: str, line=None):
        super().__init__(message)
        self.code = code
        self.line = line


def skill_compile_diagnostic(error: Exception, *, extended: bool = False, http_extended: bool = False,
                             target_extended: bool = False, comment_extended: bool = False,
                             number_extended: bool = False) -> Dict[str, object]:
    code, line = 'skill_invalid', None
    if isinstance(error, FrontmatterError) and type(error.code) is str and error.code in _DIAGNOSTIC_CODES:
        code = error.code
        if type(error.line) is int and 1 <= error.line <= 2 * 1024 * 1024 + 1:
            line = error.line
    elif (extended or http_extended or target_extended or comment_extended or number_extended) and isinstance(error, SkillFenceError):
        if type(error.line) is int and 1 <= error.line <= 2 * 1024 * 1024 + 1:
            code, line = 'unclosed_fence', error.line
    elif (http_extended or target_extended or comment_extended or number_extended) and isinstance(error, SkillHttpSchemeError):
        if type(error.line) is int and 1 <= error.line <= 2 * 1024 * 1024 + 1:
            code, line = 'http_scheme_case', error.line
    elif (target_extended or comment_extended or number_extended) and isinstance(error, SkillHttpTargetError):
        if type(error.line) is int and 1 <= error.line <= 2 * 1024 * 1024 + 1:
            code, line = 'http_target_unescaped', error.line
    elif (comment_extended or number_extended) and isinstance(error, SkillCommentError):
        if (type(error.code) is str and error.code in {'unclosed_html_comment', 'ambiguous_html_comment'}
                and type(error.line) is int and 1 <= error.line <= 2 * 1024 * 1024 + 1):
            code, line = error.code, error.line
    elif number_extended and isinstance(error, SkillNumberPrecisionError):
        if type(error.line) is int and 1 <= error.line <= 2 * 1024 * 1024 + 1:
            code, line = 'number_precision_loss', error.line
    return {'schema_version': NUMBER_DIAGNOSTIC_VERSION if number_extended else COMMENT_DIAGNOSTIC_VERSION if comment_extended else TARGET_DIAGNOSTIC_VERSION if target_extended else HTTP_DIAGNOSTIC_VERSION if http_extended else EXTENDED_DIAGNOSTIC_VERSION if extended else DIAGNOSTIC_VERSION,
            'code': code, 'line': line}


def _line_location(line) -> str:
    return ' near line ' + str(line) if type(line) is int and 1 <= line <= 2 * 1024 * 1024 + 1 else ''


def format_number_precision_error(error: SkillNumberPrecisionError) -> str:
    location = _line_location(error.line)
    return ('SKILL.md JSON number' + location + ' cannot be represented without changing its value. '
            'Use an exact integer or a decimal that round-trips unchanged.')


def format_skill_http_url_error(error: SkillHttpUrlError) -> str:
    correction = SkillHttpSchemeError.correction if isinstance(error, SkillHttpSchemeError) else SkillHttpTargetError.correction
    return 'Invalid Skill step annotation' + _line_location(error.line) + '. ' + correction


format_http_scheme_error = format_skill_http_url_error
format_http_target_error = format_skill_http_url_error


def format_frontmatter_error(error: FrontmatterError) -> str:
    diagnostic = skill_compile_diagnostic(error)
    location = ' near line ' + str(diagnostic['line']) if diagnostic['line'] is not None else ''
    if diagnostic['code'] == 'frontmatter_duplicate_key':
        return ERROR + '. A frontmatter field is repeated' + location + '. Keep one declaration per field.'
    if diagnostic['code'] == 'frontmatter_unsupported':
        return ERROR + '. Unsupported frontmatter form' + location + '. Use supported strings, | or > text blocks, or a flat metadata map.'
    return ERROR + '. Check frontmatter syntax' + location + ': quoting, indentation and supported text-block headers.'


def parse_frontmatter(text: str) -> Tuple[Dict[str, object], str, int]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return {}, text, 1
    end = next((i for i in range(1, len(lines)) if re.fullmatch(r'---[ \t]*', lines[i])), None)
    if end is None:
        return {}, text, 1  # Preserve legacy incomplete-document behavior.
    # Comment-only headers historically accept tab-indented comments.
    if all(not line.strip() or line.lstrip().startswith('#') for line in lines[1:end]):
        return {}, '\n'.join(lines[end + 1:]), end + 2
    header = '\n'.join(lines[1:end]) + '\n'
    return _project_yaml(header), '\n'.join(lines[end + 1:]), end + 2


def _project_yaml(header):
    # Use the string-only loader's event stream. Projecting events here also
    # catches duplicate keys before a mapping constructor could overwrite them.
    import yaml
    from yaml import events

    stream = yaml.parse(header, Loader=yaml.BaseLoader)

    def take():
        event = next(stream)
        if getattr(event, 'anchor', None) or getattr(event, 'tag', None):
            raise FrontmatterError('frontmatter_unsupported', event.start_mark.line + 2)
        return event

    def scalar(event):
        if not isinstance(event, events.ScalarEvent):
            raise FrontmatterError('frontmatter_unsupported', event.start_mark.line + 2)
        if event.style not in ('|', '>') and event.start_mark.line != event.end_mark.line:
            raise FrontmatterError('frontmatter_invalid', event.start_mark.line + 2)
        try:
            event.value.encode('utf-8')
        except UnicodeError:
            raise FrontmatterError('frontmatter_invalid', event.start_mark.line + 2) from None
        return event.value

    def mapping(start, *, metadata=False):
        if not isinstance(start, events.MappingStartEvent):
            raise FrontmatterError('frontmatter_invalid', start.start_mark.line + 2)
        result = {}
        while not isinstance(key_event := take(), events.MappingEndEvent):
            if start.flow_style:
                raise FrontmatterError('frontmatter_unsupported', start.start_mark.line + 2)
            key = scalar(key_event)
            line = key_event.start_mark.line + 2
            if key == '<<':
                raise FrontmatterError('frontmatter_unsupported', line)
            if not key:
                raise FrontmatterError('frontmatter_invalid', line)
            if key in result:
                raise FrontmatterError('frontmatter_duplicate_key', line)
            value = take()
            if key == 'metadata' and not metadata:
                if isinstance(value, events.MappingStartEvent):
                    result[key] = mapping(value, metadata=True)
                elif isinstance(value, events.ScalarEvent) and not value.value and value.style is None:
                    result[key] = {}
                else:
                    raise FrontmatterError('frontmatter_unsupported', line)
            else:
                result[key] = scalar(value)
        return result

    try:
        take()  # StreamStart
        document = take()
        if isinstance(document, events.StreamEndEvent):
            return {}
        if document.explicit:
            raise FrontmatterError('frontmatter_unsupported', document.start_mark.line + 2)
        result = mapping(take())
        take()  # DocumentEnd
        end = take()
        if not isinstance(end, events.StreamEndEvent):
            raise FrontmatterError('frontmatter_unsupported', end.start_mark.line + 2)
        return result
    except yaml.MarkedYAMLError as error:
        mark = error.context_mark or error.problem_mark
        raise FrontmatterError('frontmatter_invalid', mark.line + 2 if mark else 2) from None
    finally:
        stream.close()
