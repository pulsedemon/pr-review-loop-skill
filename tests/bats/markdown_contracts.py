import json
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from unicodedata import category
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token


class CodeExamples(HTMLParser):
    def __init__(self):
        super().__init__()
        self._tags = []

    @property
    def active(self):
        return bool(self._tags)

    def handle_starttag(self, tag, attrs):
        if tag in {"pre", "code"}:
            self._tags.append(tag)

    def handle_endtag(self, tag):
        if self._tags and self._tags[-1] == tag:
            self._tags.pop()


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
            for token in block.children:
                if token.type == "html_inline":
                    examples.feed(token.content)
                    if not examples.active and re.match(r"<br(?=[\s/>])", token.content, re.I):
                        visible.append(Token("softbreak", "br", 0))
                elif not examples.active:
                    visible.append(token)
            yield block, visible
        elif not examples.active:
            yield block, []


def label(tokens):
    text = "".join(
        " " if token.type in {"softbreak", "hardbreak"} else token.content
        for token in tokens
        if token.type in {"text", "code_inline", "softbreak", "hardbreak"}
    )
    visible = "".join(char for char in text if category(char) != "Cf")
    return " ".join(visible.split())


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
            if (
                literals is None
                or literal in literals
                or re.fullmatch(r"[^\s\[\]]+|<!-- pr-review-loop-summary -->", literal)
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


def prose_lines(file, literals=()):
    heading = item = ""
    for block, tokens in active_blocks(read_blocks(file)):
        if block.type == "heading_open" and block.level == 0:
            heading = "#" * int(block.tag[1:]) + " "
        elif block.type == "list_item_open":
            item = block.info + block.markup + " "
        elif block.type == "inline":
            if heading:
                if title := label(tokens):
                    yield heading + title
            elif content := project_prose(tokens, literals):
                yield item + re.sub(r"(?m)^(#{1,6} )", r"\\\1", content)
            heading = item = ""


def prose(file, *literals):
    sys.stdout.writelines(line + "\n" for line in prose_lines(file, literals))


def prose_files(directory, *files):
    for file in files:
        destination = Path(directory) / Path(file).name
        destination.write_text("".join(line + "\n" for line in prose_lines(file)), encoding="utf-8")


def bash_commands(file, heading):
    in_section = False
    blocks = iter(active_blocks(read_blocks(file)))
    for block, _ in blocks:
        if block.type == "heading_open" and block.level == 0:
            _, text = next(blocks)
            if not (title := label(text)):
                continue
            depth = int(block.tag[1:])
            if in_section and depth <= heading.index(" "):
                return
            in_section = in_section or "#" * depth + " " + title == heading
        if in_section and block.type == "fence" and block.info.strip() == "bash":
            print(block.content, end="")
            return


def links(*files):
    index = {}
    for file in files:
        entries = index[file] = []
        section = heading = ""
        for block, tokens in active_blocks(read_blocks(file)):
            if block.type == "heading_open" and block.level == 0 and block.tag in {"h1", "h2"}:
                heading = "#" * int(block.tag[1:]) + " "
            elif block.type == "inline" and heading:
                if title := label(tokens):
                    section = heading + title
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


def table_rows(blocks):
    for block, tokens in blocks:
        if block.type == "table_close":
            return
        if block.type == "tr_open":
            row = []
        elif block.type == "inline":
            row.append(tokens)
        elif block.type == "tr_close":
            yield row


def table(file, heading, columns, *plain_columns):
    expected_columns = columns.split("|")
    plain_columns = {int(column) for column in plain_columns}
    blocks = iter(active_blocks(read_blocks(file, tables=True)))
    in_section = False
    rows = []
    for block, _ in blocks:
        if block.type == "heading_open" and block.level == 0 and block.tag in {"h1", "h2"}:
            _, text = next(blocks)
            if title := label(text):
                in_section = block.tag == "h2" and title == heading
        if block.type == "table_open" and in_section:
            table = table_rows(blocks)
            header = next(table, [])
            if [label(tokens) for tokens in header] != expected_columns:
                raise ValueError(f"unexpected columns in the {heading} table")
            rows.extend(
                [
                    label(tokens) if i in plain_columns else project_prose(tokens, None).strip()
                    for i, tokens in enumerate(row)
                ]
                for row in table
            )
    print(json.dumps(rows))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    mode, *arguments = sys.argv[1:]
    {
        "prose": prose,
        "prose-files": prose_files,
        "bash": bash_commands,
        "links": links,
        "table": table,
    }[mode](*arguments)
