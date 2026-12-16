"""Split Marker's paginated Markdown into heading sections with page numbers."""
import re
from dataclasses import dataclass

# Marker's paginate_output separator: "\n\n{page_id}" + 48 dashes + "\n\n", page_id 0-based.
PAGE_BREAK = re.compile(r"\n*\{?(\d+)\}?-{48}\n*")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


@dataclass
class Section:
    heading: str  # "" for text before the first heading
    level: int
    page_start: int  # 1-based
    page_end: int
    markdown: str


def split_pages(paginated: str) -> list[tuple[int, str]]:
    """Return [(page_number_1_based, text)] from paginated Markdown."""
    parts = PAGE_BREAK.split(paginated)
    # split() gives [before_first_break, id, text, id, text, ...]
    pages = [(int(parts[i]) + 1, parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    if parts[0].strip():
        pages.insert(0, (1, parts[0]))
    return pages or [(1, paginated)]


def split_sections(paginated: str) -> list[Section]:
    sections: list[Section] = []
    cur: Section | None = None
    in_code = False
    for page, text in split_pages(paginated):
        if cur:
            cur.markdown += "\n"  # keep a paragraph break across the page boundary
        for line in text.splitlines():
            if line.lstrip().startswith("```"):
                in_code = not in_code
            m = None if in_code else HEADING.match(line)
            if m or cur is None:
                cur = Section(m.group(2) if m else "", len(m.group(1)) if m else 0, page, page, "")
                sections.append(cur)
            cur.page_end = page
            cur.markdown += line + "\n"
    for s in sections:
        s.markdown = s.markdown.strip()
    return [s for s in sections if s.markdown]


def join_markdown(sections: list[Section]) -> str:
    return "\n\n".join(s.markdown for s in sections)
