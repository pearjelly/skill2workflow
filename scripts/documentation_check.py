#!/usr/bin/env python3
"""Check bounded repository documentation entrypoints without fetching URLs."""
import argparse
from collections import deque
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote, urlsplit


ENTRYPOINTS = ('README.md', 'docs/README.md', 'docs/reference.md', 'ROADMAP.md')
LINK = re.compile(r'!?\[[^\]\n]*\]\((?:<([^>]+)>|([^\s)]+))(?:\s+["\'][^\n]*?["\'])?\)')


def visible_markdown(text):
    lines = []
    fence = None
    for line in text.splitlines():
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})', line)
        if marker:
            value = marker.group(1)
            if fence is None:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = None
            continue
        if fence is None:
            lines.append(line)
    return '\n'.join(lines)


def anchors(text):
    return _heading_anchors(visible_markdown(text))


def _heading_anchors(text):
    result = set(re.findall(r'<a\b[^>]*\b(?:id|name)=["\']([^"\']+)["\']', text, re.I))
    used = {}
    for line in text.splitlines():
        heading = re.match(r'^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$', line)
        if not heading:
            continue
        title = heading.group(1).lower()
        slug = ''.join(character for character in title
                       if character in ' _-' or unicodedata.category(character)[0] in 'LN').replace(' ', '-')
        count = used.get(slug, 0)
        used[slug] = count + 1
        result.add(slug + ('-' + str(count) if count else ''))
    return result


class _Documents:
    """Reuse per-document reads and parsing only for the current operation."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.contents = {}
        self.visible_contents = {}
        self.heading_sets = {}

    def text(self, source):
        path = (self.root / source).resolve()
        if path not in self.contents:
            self.contents[path] = path.read_text(encoding='utf-8')
        return self.contents[path]

    def visible(self, source):
        path = (self.root / source).resolve()
        if path not in self.visible_contents:
            self.visible_contents[path] = visible_markdown(self.text(path))
        return self.visible_contents[path]

    def headings(self, source):
        path = (self.root / source).resolve()
        if path not in self.heading_sets:
            self.heading_sets[path] = _heading_anchors(self.visible(path))
        return self.heading_sets[path]


def local_links(root, source):
    yield from _local_links(_Documents(root), source)


def _local_links(documents, source):
    root = documents.root
    source = Path(source)
    text = documents.visible(source)
    targets = [match.group(1) or match.group(2) for match in LINK.finditer(text)]
    targets += re.findall(r'<(?:img|a)\b[^>]*\b(?:src|href)=["\']([^"\']+)["\']', text, re.I)
    for value in targets:
        parsed = urlsplit(value)
        if parsed.scheme or parsed.netloc:
            continue
        path = (root / source.parent / unquote(parsed.path)).resolve() if parsed.path else root / source
        try:
            relative = path.relative_to(root)
        except ValueError:
            yield None, unquote(parsed.fragment), 'outside_repository'
            continue
        if path.is_dir() and (path / 'README.md').is_file():
            relative = relative / 'README.md'
        yield relative, unquote(parsed.fragment), None


def _target_error(documents, target, fragment):
    path = documents.root / target
    if not path.exists():
        return 'missing_target'
    if fragment:
        if not path.is_file() or path.suffix != '.md':
            return 'unsupported_anchor'
        if fragment not in documents.headings(target):
            return 'missing_anchor'
    return None


def check_links(root, source):
    return _check_links(_Documents(root), source)


def _check_links(documents, source):
    errors = []
    for target, fragment, error in _local_links(documents, source):
        if not error:
            error = _target_error(documents, target, fragment)
        if error:
            errors.append({'code': error, 'source': str(source), 'target': str(target) if target else None})
    return errors


def find_path(root, source, target, max_hops=3):
    documents = _Documents(root)
    parsed = urlsplit(target)
    destination = Path(unquote(parsed.path))
    if parsed.fragment:
        path = documents.root / destination
        if not path.is_file() or unquote(parsed.fragment) not in documents.headings(destination):
            return None
    return _paths(documents, source, max_hops).get(destination.as_posix())


def _paths(documents, source, max_hops):
    root = documents.root
    queue, visited, paths = deque([(Path(source), (str(source),))]), set(), {}
    while queue:
        current, chain = queue.popleft()
        paths.setdefault(current.as_posix(), chain)
        if current in visited or len(chain) > max_hops or not (root / current).is_file() or current.suffix != '.md':
            continue
        visited.add(current)
        for linked, fragment, error in _local_links(documents, current):
            if not error and linked is not None and not _target_error(documents, linked, fragment):
                queue.append((linked, chain + (linked.as_posix(),)))
    return paths


def check_documentation(root):
    documents = _Documents(root)
    root = documents.root
    errors = []
    for source in ENTRYPOINTS:
        if not (root / source).is_file():
            errors.append({'code': 'missing_entrypoint', 'source': source})
        else:
            errors.extend(_check_links(documents, Path(source)))
    readme_path = root / 'README.md'
    readme = documents.text('README.md') if readme_path.is_file() else ''
    lines = len(readme.splitlines())
    if lines > 300:
        errors.append({'code': 'readme_line_budget', 'source': 'README.md'})
    hub = root / 'docs/README.md'
    if hub.is_file() and len(documents.text('docs/README.md').splitlines()) > 180:
        errors.append({'code': 'hub_line_budget', 'source': 'docs/README.md'})
    roadmap = readme.partition('## Roadmap\n')[2].split('\n## ', 1)[0]
    if not roadmap or len(roadmap.split()) > 100:
        errors.append({'code': 'roadmap_summary_budget', 'source': 'README.md'})
    guides = sorted(path.relative_to(root).as_posix() for path in (root / 'docs').glob('*.md'))
    for guide in guides:
        if guide not in ENTRYPOINTS:
            errors.extend(_check_links(documents, Path(guide)))
    reference = root / 'docs/reference.md'
    indexed = {target.as_posix() for target, fragment, error in _local_links(documents, Path('docs/reference.md'))
               if target is not None and not error and not _target_error(documents, target, fragment)} if reference.is_file() else set()
    maximum = 0
    paths = _paths(documents, 'README.md', 3)
    for guide in guides:
        if guide not in ('docs/README.md', 'docs/reference.md') and guide not in indexed:
            errors.append({'code': 'missing_reference_entry', 'source': guide})
        chain = paths.get(guide)
        if chain is None:
            errors.append({'code': 'unreachable_guide', 'source': guide})
        else:
            maximum = max(maximum, len(chain) - 1)
    return {'ok': not errors, 'readme_lines': lines, 'public_guides': len(guides),
            'max_guide_hops': maximum, 'errors': errors}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    report = check_documentation(parser.parse_args().root)
    print(json.dumps(report))
    raise SystemExit(0 if report['ok'] else 1)
