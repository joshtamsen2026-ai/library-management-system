"""Terminal input and output: prompts, messages and tables.

User data is always wrapped in Text, so a title such as "[red]" is shown as typed
and is never treated as Rich markup.

main.py shows the menu before the database code is loaded, so this file must not
import crud or models at the top.

This is the only file that decides how things look in the terminal. It never changes
the database.

Where to make common changes:
    Colors                   THEME, and the same colors in quick_menu.py
    Wording of the prompts   the action functions in main.py
    Look of the menu         draw_menu(), and the same look in quick_menu.py
    Table columns            the show_... functions under VIEWS
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from typing import TYPE_CHECKING

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.segment import Segment, Segments
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

## Needed only by type checkers. Loading models here would delay the first menu.
if TYPE_CHECKING:
    from models import Author, Book, Borrowing, Member

## Every color used in the terminal. Change one here to change it everywhere.
THEME = Theme(
    {
        "title": "bold cyan",
        "key": "bold cyan",
        "hint": "dim",
        "success": "green",
        "warning": "yellow",
        "error": "bold red",
    }
)

## All output goes through this object, so tests can capture it.
console = Console(theme=THEME, highlight=False)
## The finished menu and what it was drawn for, so it is drawn only once.
_menu_key: tuple[object, ...] | None = None
_menu_drawn: list[Segment] = []


class Cancelled(Exception):
    """The user left a required prompt blank to go back to the menu.

    Also raised when a removal is not confirmed. perform() in main.py catches it.
    """


## ============================================================================
## MESSAGES: success, warning, error and hint lines
## ============================================================================


def success(message: str) -> None:
    """Print a success message."""
    console.print(Text(f"✔ {message}", style="success"))


def warning(message: str) -> None:
    """Print a neutral notice."""
    console.print(Text(message, style="warning"))


def error(message: str) -> None:
    """Print an error message."""
    console.print(Text(f"✖ {message}", style="error"))


def hint(message: str) -> None:
    """Print low-priority help text."""
    console.print(Text(message, style="hint"))


## ============================================================================
## PROMPTS: asking the user for input
## ============================================================================


def read_line(prompt: str) -> str:
    """Prompt once and return the trimmed answer, which may be blank."""
    return console.input(Text(f"{prompt}: ", style="key")).strip()


def ask(prompt: str) -> str:
    """Prompt for text. A blank answer cancels the action.

    Raises:
        Cancelled: The user pressed Enter without typing anything.
    """
    answer = read_line(prompt)
    if not answer:
        raise Cancelled
    return answer


def ask_int(prompt: str) -> int:
    """Prompt until the user enters a whole number.

    Raises:
        Cancelled: The user left the prompt blank.
    """
    import crud

    while True:
        number = crud.parse_id(ask(prompt))
        if number is not None:
            return number
        error("Please enter a whole number.")


def ask_valid(prompt: str, clean: Callable[[str], str]) -> str:
    """Prompt until the answer passes a crud cleaning function.

    Args:
        prompt: The question to show.
        clean: A function such as crud.clean_email. It returns the cleaned answer or
            raises ValidationError, whose message is shown before asking again.

    Raises:
        Cancelled: The user left the prompt blank.
    """
    import crud

    while True:
        try:
            return clean(ask(prompt))
        except crud.ValidationError as problem:
            error(str(problem))


def ask_choice(prompt: str, choices: dict[str, str]) -> str:
    """Prompt until the answer is one of the accepted spellings.

    Args:
        prompt: The question to show.
        choices: Accepted answers in lowercase, each with the value it stands for.

    Raises:
        Cancelled: The user left the prompt blank.
    """
    while True:
        answer = ask(prompt).lower()
        if answer in choices:
            return choices[answer]
        error(f"Please enter one of: {', '.join(choices)}.")


def confirm(prompt: str) -> bool:
    """Return True only for an explicit yes.

    Anything other than y or yes counts as no, which is the safe answer.
    """
    return read_line(f"{prompt} (y/n)").lower() in {"y", "yes"}


## ============================================================================
## VIEWS: menus and tables
## ============================================================================


def show_menu(title: str, sections: dict[str, dict[str, str]]) -> None:
    """Print the menu, drawing it again only if something about it has changed.

    Args:
        title: The heading above the menu.
        sections: The MENU dictionary from main.py.
    """
    global _menu_key, _menu_drawn
    ## A resized window or another console needs a new drawing.
    key = (console, console.size, console.encoding, title, repr(sections))
    if key != _menu_key:
        _menu_drawn = list(console.render(draw_menu(title, sections)))
        _menu_key = key
    console.print(Segments(_menu_drawn), end="")


def draw_menu(title: str, sections: dict[str, dict[str, str]]) -> Group:
    """Return the menu, with one column per section.

    Args:
        title: The heading above the menu.
        sections: The MENU dictionary from main.py.
    """
    grid = Table.grid(padding=(0, 4))
    columns = []
    ## Build one column per section, then place the columns side by side.
    for heading, items in sections.items():
        column = Table.grid(padding=(0, 1))
        column.add_column(justify="right", style="key", no_wrap=True)
        column.add_column(no_wrap=True)
        column.add_row("", Text(heading, style="hint"))
        for key, label in items.items():
            column.add_row(f"{key}.", label)
        columns.append(column)
        grid.add_column()
    grid.add_row(*columns)
    return Group(
        "",
        Text(f"📚 {title}", style="title"),
        Panel(grid, box=box.ROUNDED, border_style="cyan", expand=False),
    )


def make_table(title: str, *headings: str) -> Table:
    """Return an empty table in the house style. The first column is an ID.

    Args:
        title: The heading above the table.
        *headings: The column names, from left to right.
    """
    table = Table(
        title=Text(title), box=box.ROUNDED, title_style="title", title_justify="left"
    )
    ## The first column is always the ID: right-aligned and never wrapped.
    for position, heading in enumerate(headings):
        is_id = position == 0
        table.add_column(
            heading,
            justify="right" if is_id else "left",
            style="key" if is_id else None,
            no_wrap=is_id,
            overflow="fold",
        )
    return table


def book_label(book: Book) -> Text:
    """Return a title, with any genres in dim text on the line below."""
    label = Text(book.title)
    if book.genres:
        genres = ", ".join(genre.name for genre in book.genres)
        label.append(f"\n{genres}", style="hint")
    return label


def show_rows(
    title: str, headings: Sequence[str], rows: Sequence[Sequence[str | int | float]]
) -> None:
    """Print any rows as a numbered table, aligning numbers to the right.

    Args:
        title: The heading above the table.
        headings: One column name for each value in a row.
        rows: The rows to show, in order.
    """
    if not rows:
        warning(f"{title}: nothing to show yet.")
        return
    table = make_table(title, "#", *headings)
    for column, value in zip(table.columns[1:], rows[0], strict=True):
        if not isinstance(value, str):
            column.justify = "right"
    for number, row in enumerate(rows, start=1):
        table.add_row(str(number), *(Text(str(value)) for value in row))
    console.print(table)


def show_books(books: Sequence[Book], title: str = "Books") -> None:
    """Print a table of books, with each book's genres under its title."""
    if not books:
        warning("No books found.")
        return
    table = make_table(title, "ID", "Title", "Author(s)", "Year", "ISBN", "Available")
    for book in books:
        copies = book.available_copies
        table.add_row(
            str(book.id),
            book_label(book),
            Text(", ".join(author.name for author in book.authors)),
            str(book.year_published),
            book.isbn,
            ## Green when there are copies on the shelf, red when there are none.
            Text(str(copies), style="success" if copies else "error"),
        )
    console.print(table)


def show_members(members: Sequence[Member], title: str = "Members") -> None:
    """Print a table of members."""
    table = make_table(title, "ID", "Name", "Email", "Member since")
    for member in members:
        table.add_row(
            str(member.id),
            Text(member.name),
            Text(member.email),
            member.membership_date.isoformat(),
        )
    console.print(table)


def show_author(author: Author) -> None:
    """Print one author."""
    table = make_table("Author", "ID", "Name", "Bio")
    table.add_row(str(author.id), Text(author.name), Text(author.bio or ""))
    console.print(table)


def show_borrowings(borrowings: Sequence[Borrowing], title: str) -> None:
    """Print a table of one member's active borrowings."""
    table = make_table(title, "ID", "Title", "Checked out", "Due", "Status")
    for loan in borrowings:
        ## 0 means on time, and Python treats 0 as false.
        late = loan.days_late(date.today())
        table.add_row(
            str(loan.id),
            Text(loan.book.title),
            loan.checkout_date.isoformat(),
            loan.due_date.isoformat(),
            Text("OVERDUE", style="error") if late else Text("On loan"),
        )
    console.print(table)


def show_overdue(borrowings: Sequence[Borrowing]) -> None:
    """Print a table of overdue borrowings."""
    table = make_table("Overdue books", "ID", "Title", "Member", "Due", "Late")
    for loan in borrowings:
        days = loan.days_late(date.today())
        table.add_row(
            str(loan.id),
            Text(loan.book.title),
            Text(f"{loan.member.name}\n{loan.member.email}"),
            loan.due_date.isoformat(),
            Text(f"{days} day{'' if days == 1 else 's'}", style="error"),
        )
    console.print(table)
