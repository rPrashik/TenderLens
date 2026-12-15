"""Literal source boundaries for reviewed section experiments."""

from dataclasses import replace

from evidence_validator import find_quote


def bounded_pages(pages, start, end):
    def boundary(spec):
        number, delimiter, heading = spec.partition(":")
        if not delimiter or not number.isdecimal() or not heading.strip():
            raise ValueError("Use PAGE:HEADING for source section boundaries.")
        page = next((page for page in pages if page.number == int(number)), None)
        exact = find_quote(heading, page.text) if page else None
        if not exact or page.text.count(exact) != 1:
            raise ValueError(f"Section heading must occur once on its cited page: {spec}")
        return page.number, page.text.index(exact)

    first, left = boundary(start)
    last, right = boundary(end)
    if (first, left) >= (last, right):
        raise ValueError("Section start must precede its end.")
    return tuple(replace(page, text=page.text[left if page.number == first else 0:
                                              right if page.number == last else len(page.text)], transitions=())
                 for page in pages if first <= page.number <= last)


def restrict_tables(tables, section):
    return {page.number: [row for row in tables.get(page.number, [])
                         if find_quote(row, page.text)] for page in section
            if any(find_quote(row, page.text) for row in tables.get(page.number, []))}


def label_candidates(candidates, section, name):
    by_page = {page.number: page.text for page in section}
    output = []
    for candidate in candidates:
        citations = candidate["citations"]
        scoped = citations and all(ref["page"] in by_page and find_quote(ref["quote"], by_page[ref["page"]]) for ref in citations)
        output.append(candidate | {"section": name if scoped else None})
    return output
