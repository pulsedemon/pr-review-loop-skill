import json
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode


class CodeExamples(HTMLParser):
    depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"pre", "code"}:
            self.depth += 1

    def handle_endtag(self, tag):
        if tag in {"pre", "code"}:
            self.depth = max(0, self.depth - 1)


def active_blocks(blocks):
    examples = CodeExamples()
    quote_depth = 0
    for block in blocks:
        if block.type in {"blockquote_open", "blockquote_close"}:
            quote_depth += block.nesting
        if quote_depth:
            continue
        if block.type == "html_block":
            examples.feed(block.content)
        elif block.type == "inline":
            visible = []
            for token in block.children or []:
                if token.type == "html_inline":
                    examples.feed(token.content)
                elif not examples.depth:
                    visible.append(token)
            yield block, visible
        elif not examples.depth:
            yield block, []


def label(tokens):
    return "".join(
        token.content for token in tokens if token.type in {"text", "code_inline"}
    ).strip()


def read_blocks(file, *, tables=False):
    parser = MarkdownIt()
    if tables:
        parser.enable("table")
    return parser.parse(Path(file).read_text(encoding="utf-8"))


def project_prose(tokens, literals):
    parts = []
    href = None
    for token in tokens:
        if token.type == "text":
            parts.append(token.content.replace("[", "&#91;").replace("]", "&#93;"))
        elif token.type in {"strong_open", "strong_close", "em_open", "em_close"}:
            parts.append(token.markup)
        elif token.type == "code_inline":
            literal = token.content
            if literal in literals or re.fullmatch(
                r"[^\s\[\]]+|<!-- pr-review-loop-summary -->", literal
            ):
                parts.append(f"`{literal}`")
            else:
                parts.append("code")
        elif token.type == "link_open":
            href = token.attrGet("href")
            parts.append("[")
        elif token.type == "link_close" and href is not None:
            parts.append(f"]({href})")
            href = None
        elif token.type in {"softbreak", "hardbreak"}:
            parts.append("\n")
    return "".join(parts)


def prose(file, *literals):
    heading = item = ""
    for block, tokens in active_blocks(read_blocks(file)):
        if block.type == "heading_open" and block.level == 0:
            heading = "#" * int(block.tag[1:]) + " "
        elif block.type == "list_item_open":
            item = block.info + block.markup + " "
        elif block.type == "inline":
            if heading and tokens:
                print(heading + label(tokens))
            elif content := project_prose(tokens, literals):
                print(item + re.sub(r"(?m)^(#{1,6} )", r"\\\1", content))
            heading = item = ""


def links(*files):
    index = {}
    for file in files:
        entries = index[file] = []
        section = heading = ""
        for block, tokens in active_blocks(read_blocks(file)):
            if block.type == "heading_open" and block.level == 0 and block.tag in {"h1", "h2"}:
                heading = "#" * int(block.tag[1:]) + " "
            elif block.type == "inline" and heading:
                if tokens:
                    section = heading + label(tokens)
                heading = ""
            elif block.type == "inline":
                for token in tokens:
                    if token.type != "link_open":
                        continue
                    url = urlsplit(token.attrGet("href"))
                    if url.scheme or url.netloc:
                        continue
                    path = unquote(url.path)
                    target = os.path.join(Path(file).parent, path)
                    entries.append(
                        {
                            "section": section,
                            "basename": os.path.basename(path),
                            "destination": os.path.realpath(target)
                            if os.path.isfile(target)
                            else None,
                        }
                    )
    print(json.dumps(index))


def table_nodes(node):
    if node.type == "table":
        yield node
    elif node.type != "blockquote":
        for child in node.children:
            yield from table_nodes(child)


def table(file, heading, first_column, *plain_columns):
    plain_columns = {int(column) for column in plain_columns}
    blocks = read_blocks(file, tables=True)
    active = {id(block) for block, _ in active_blocks(blocks)}
    root = SyntaxTreeNode(blocks)
    in_section = False
    rows = []
    for node in root.children:
        if node.type == "heading" and node.tag in {"h1", "h2"}:
            if id(node.nester_tokens.opening) in active:
                in_section = node.tag == "h2" and label(node.children[0].token.children) == heading
        if not in_section:
            continue
        for candidate in table_nodes(node):
            if id(candidate.nester_tokens.opening) not in active:
                continue
            head, *bodies = candidate.children
            (header,) = head.children
            if label(header.children[0].children[0].token.children) != first_column:
                continue
            for body in bodies:
                for row in body.children:
                    cells = (cell.children[0].token for cell in row.children)
                    rows.append(
                        [
                            label(cell.children) if index in plain_columns else cell.content
                            for index, cell in enumerate(cells)
                        ]
                    )
    print(json.dumps(rows))


if __name__ == "__main__":
    mode, *arguments = sys.argv[1:]
    {"prose": prose, "links": links, "table": table}[mode](*arguments)
