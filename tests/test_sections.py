from doclite.sections import join_markdown, split_sections

SEP = "-" * 48

DOC = (
    f"\n\n{{0}}{SEP}\n\n"
    "Intro text\n\n# Title\n\nPara one\n\n"
    f"\n\n{{1}}{SEP}\n\n"
    "more of title\n\n## Sub\n\n```\n# not a heading\n```\n\n"
    f"\n\n{{2}}{SEP}\n\n"
    "| a | b |\n|---|---|\n| 1 | 2 |\n"
)


def test_sections_and_pages():
    s = split_sections(DOC)
    assert [(x.heading, x.level, x.page_start, x.page_end) for x in s] == [
        ("", 0, 1, 1),
        ("Title", 1, 1, 2),
        ("Sub", 2, 2, 3),
    ]
    assert "# not a heading" in s[2].markdown
    assert "| 1 | 2 |" in s[2].markdown


def test_no_separator_is_one_page():
    s = split_sections("# A\n\ntext\n\n# B\n\nmore")
    assert [(x.heading, x.page_start) for x in s] == [("A", 1), ("B", 1)]
    assert join_markdown(s) == "# A\n\ntext\n\n# B\n\nmore"
