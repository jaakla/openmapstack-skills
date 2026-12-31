"""Read the python block of a section in a shipped Markdown reference.

Standard library only: the whitebox-hydrology job imports this module and
installs nothing beyond evals/requirements-whitebox.txt, which has no PyYAML.
tests/test_whitebox_hydrology_recipe.py checks that its import closure stays so.
"""

from __future__ import annotations

import re


def located_block(heading, text=None, guide=None):
    """Return (heading line number, the only python block) of a level-3 section.

    Give the guide's path, or its text (guide then only names it in errors).
    Fenced lines are never headings: a "# comment" inside a block stays code.
    """
    if text is None:
        text = guide.read_text(encoding="utf-8")
    name = guide.name if guide is not None else "the text"
    section, in_fence, found, position = [], False, False, None
    for number, line in enumerate(text.splitlines()):
        if not in_fence and re.match(r"#{1,3} ", line):
            if found:
                break
            found = line == f"### {heading}"
            position = number if found else position
            continue
        if line.startswith("```"):
            in_fence = not in_fence
        if found:
            section.append(line)
    if not found:
        raise AssertionError(f"{name} has no section {heading!r}")
    blocks = re.findall(r"^```python\n(.*?)\n```$", "\n".join(section), re.M | re.S)
    if len(blocks) != 1:
        raise AssertionError(f"Expected one python block under {heading!r}, found {len(blocks)}")
    return position, blocks[0]
