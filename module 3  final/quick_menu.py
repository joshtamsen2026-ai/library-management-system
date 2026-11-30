"""The first menu, drawn without Rich so that the program starts at once.

Loading Rich takes longer than everything else before the first menu. This file draws
the same menu with Python alone, once, while Rich loads in the background. Every later
menu comes from ui.show_menu(). A test checks that both look the same.

This file must import only Python's own modules.
"""

import io
import os
import sys

## The same styles as THEME in ui.py, as terminal color codes.
KEY = "1;36"
BORDER = "36"
DIM = "2"


def configure_streams() -> None:
    """Use UTF-8 output and never crash on a character that cannot be shown."""
    ## Some Windows terminals cannot show every character. Replace, do not crash.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if isinstance(sys.stdin, io.TextIOWrapper):
        sys.stdin.reconfigure(errors="replace")


def has_color() -> bool:
    """Return True when the terminal is known to understand color codes."""
    if not sys.stdout.isatty() or "NO_COLOR" in os.environ:
        return False
    ## An old Windows console would show the codes as stray characters.
    modern = {"WT_SESSION", "TERM_PROGRAM"} & os.environ.keys()
    return sys.platform != "win32" or bool(modern)


def paint(text: str, code: str, color: bool) -> str:
    """Return text wrapped in a color code, or unchanged without color."""
    return f"\x1b[{code}m{text}\x1b[0m" if color else text


def menu_width(sections: dict[str, dict[str, str]]) -> int:
    """Return how many columns the menu takes up."""
    return len(menu_lines("", sections, False)[-1])


def menu_lines(
    title: str, sections: dict[str, dict[str, str]], color: bool
) -> list[str]:
    """Return the menu, one line of text per item.

    Args:
        title: The heading above the menu.
        sections: The MENU dictionary from main.py.
        color: Whether to add color codes.
    """
    ## Each section becomes a block of equally wide lines, kept as (plain, painted).
    blocks: list[list[tuple[str, str]]] = []
    for heading, items in sections.items():
        key_width = max(len(key) for key in items) + 1
        width = max(len(text) for text in (heading, *items.values()))
        indent = " " * (key_width + 1)
        block = [(indent + heading.ljust(width), indent + heading.ljust(width))]
        block[0] = (block[0][0], paint(block[0][0], DIM, color))
        for key, label in items.items():
            number, rest = f"{key}.".rjust(key_width), f" {label.ljust(width)}"
            block.append((number + rest, paint(number, KEY, color) + rest))
        blocks.append(block)
    height = max(len(block) for block in blocks)
    for block in blocks:
        blank = " " * len(block[0][0])
        block += [(blank, blank)] * (height - len(block))
    side = paint("│", BORDER, color)
    gap = " " * 4
    inner = sum(len(block[0][0]) for block in blocks) + len(gap) * (len(blocks) - 1) + 2
    body = [
        f"{side} {gap.join(block[row][1] for block in blocks)} {side}"
        for row in range(height)
    ]
    return [
        "",
        paint(f"📚 {title}", KEY, color),
        paint(f"╭{'─' * inner}╮", BORDER, color),
        *body,
        paint(f"╰{'─' * inner}╯", BORDER, color),
    ]


def show(title: str, sections: dict[str, dict[str, str]]) -> bool:
    """Print the menu. Return False, printing nothing, if the window is too narrow."""
    try:
        columns = os.get_terminal_size().columns
    ## The output is not a window, so there is no width to fit.
    except (OSError, ValueError):
        columns = 80
    ## Windows needs one spare column, or a full line wraps.
    if columns <= menu_width(sections):
        return False
    print("\n".join(menu_lines(title, sections, has_color())), flush=True)
    return True


def show_prompt(prompt: str) -> None:
    """Print a prompt, leaving the cursor after it for input()."""
    print(paint(f"{prompt}: ", KEY, has_color()), end="", flush=True)
