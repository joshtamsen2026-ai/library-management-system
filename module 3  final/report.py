"""Build Word reports on the library, then open them.

There are two: the full report and a shorter statistics report.

Usage:
    python report.py    write a full report to the reports folder and open it

Building a report only reads the database. Each report is saved under a new name,
so an earlier one that is still open in Word never blocks the next.

How it works:
    1. collect() reads the library into one LibraryData object.
    2. Each function under SECTIONS writes one part of the document.
    3. create_report() saves the file and open_report() opens it.
    create_statistics_report() does the same for the statistics, using crud.py.

Where to make common changes:
    Colors and font          the settings below
    "Due soon" period        DUE_SOON_DAYS
    Columns in a table       the (heading, width) pairs and the rows beneath them.
                             Widths are in inches and should total PAGE_WIDTH.
    Order of the sections    the list in build_report()
    Statistics report        build_statistics_report()
    A new section            write add_something(document, data), then list it there

Names such as "w:shd" are Word's own file format. They are used where python-docx has
no setting of its own.
"""

import os
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

import environment

## Must come before the imports below, which need the packages to be installed.
if __name__ == "__main__":
    environment.ensure_packages()

from docx import Document
from docx.document import Document as WordDocument
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from docx.styles.style import ParagraphStyle
from docx.text.paragraph import Paragraph
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import crud
import models
from models import Author, Book, Borrowing, Member

## General settings.
REPORTS_FOLDER = models.DATABASE_PATH.with_name("reports")
DUE_SOON_DAYS = 7
PAGE_WIDTH = 7.0  ## inches between the margins

## Appearance. Colors are hex codes without the #.
FONT = "Calibri"
CELL_TEXT_SIZE = 9.5
TEXT = "222222"
WHITE = "FFFFFF"
NAVY = "1F3864"
GREY = "595959"
RED = "B42318"
GREEN = "1E6B3A"
AMBER = "8A5A00"
BAND = "F3F6FA"
CARD = "E8EEF6"
BORDER = "BFC8D6"
## Wording that is used in more than one place.
ON_LOAN = "On loan"
CHECKED_OUT = "Checked out"
NONE_FOUND = "None."
## The color of each loan status.
STATUS_COLORS = {
    "Overdue": RED,
    "Due soon": AMBER,
    ON_LOAN: GREEN,
    "Returned late": AMBER,
    "Returned on time": GREEN,
}


## ============================================================================
## DATA: reading the library
## ============================================================================


@dataclass(frozen=True)
class LibraryData:
    """Everything the report needs, read once so every section agrees."""

    today: date
    books: Sequence[Book]
    authors: Sequence[Author]
    members: Sequence[Member]
    active: Sequence[Borrowing]
    returned: Sequence[Borrowing]
    overdue: Sequence[Borrowing]
    due_soon: Sequence[Borrowing]

    def book_loans(self, book: Book) -> list[Borrowing]:
        """Return the active loans of one book."""
        return [loan for loan in self.active if loan.book_id == book.id]

    def member_loans(self, member: Member) -> list[Borrowing]:
        """Return one member's active loans."""
        return [loan for loan in self.active if loan.member_id == member.id]

    def owned(self, book: Book) -> int:
        """Return all copies of a book, on the shelf or on loan."""
        return book.available_copies + len(self.book_loans(book))

    def status(self, loan: Borrowing) -> str:
        """Describe an active or returned loan in a word or two."""
        if loan.return_date is not None:
            late = loan.days_late(loan.return_date)
            return "Returned late" if late else "Returned on time"
        if loan.days_late(self.today):
            return "Overdue"
        return "Due soon" if loan in self.due_soon else ON_LOAN


def collect(session: Session, today: date) -> LibraryData:
    """Read the library and sort its loans into groups.

    Args:
        session: The open database session.
        today: The date used to decide what is overdue or due soon.
    """
    ## Read the loans once and group them here, so every section agrees.
    loans = crud.list_borrowings(session)
    active = [loan for loan in loans if loan.return_date is None]
    soon = today + timedelta(days=DUE_SOON_DAYS)
    return LibraryData(
        today=today,
        books=crud.list_books(session),
        authors=crud.list_authors(session),
        members=crud.list_members(session),
        active=active,
        returned=[loan for loan in loans if loan.return_date is not None],
        overdue=[loan for loan in active if loan.due_date < today],
        due_soon=[loan for loan in active if today <= loan.due_date <= soon],
    )


def plural(count: int, noun: str) -> str:
    """Return a count with its noun, such as "1 day" or "2 days"."""
    return f"{count} {noun}{'' if count == 1 else 's'}"


def show_date(value: date) -> str:
    """Return a date such as 05 Mar 2026."""
    return value.strftime("%d %b %Y")


def author_names(book: Book) -> str:
    """Return a book's authors as one line."""
    return ", ".join(author.name for author in book.authors)


## ============================================================================
## FORMATTING: styles, tables and other building blocks
## ============================================================================


def set_style(
    document: WordDocument, name: str, size: float, color: str, before: int, after: int
) -> None:
    """Set a paragraph style's font and spacing, replacing the theme font.

    Args:
        document: The report.
        name: One of Word's built-in style names, such as "Heading 1".
        size: Text size in points.
        color: A hex color without the #.
        before: Space above each paragraph, in points.
        after: Space below each paragraph, in points.
    """
    style = document.styles[name]
    assert isinstance(style, ParagraphStyle)
    style.font.name = FONT
    style.font.size = Pt(size)
    style.font.color.rgb = RGBColor.from_string(color)
    style.paragraph_format.space_before = Pt(before)
    style.paragraph_format.space_after = Pt(after)
    ## Word's theme font would override ours, so remove it.
    fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
    for theme in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        fonts.attrib.pop(qn(f"w:{theme}"), None)


def use_current_format(document: WordDocument) -> None:
    """Mark the file as current, so Word does not open it in Compatibility Mode."""
    compat = document.settings.element.find(qn("w:compat"))
    assert compat is not None
    setting = OxmlElement("w:compatSetting")
    for key, value in (
        ("name", "compatibilityMode"),
        ("uri", "http://schemas.microsoft.com/office/word"),
        ("val", "15"),
    ):
        setting.set(qn(f"w:{key}"), value)
    ## Replace the old template's settings with the current version.
    for old in compat.findall(qn("w:compatSetting")):
        compat.remove(old)
    compat.append(setting)


def set_up_page(
    document: WordDocument, today: date, title: str, footer_text: str
) -> None:
    """Apply page size, styles, header and footer."""
    section = document.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.left_margin = section.right_margin = Inches(0.75)
    section.top_margin, section.bottom_margin = Inches(0.8), Inches(1)

    set_style(document, "Normal", 11, TEXT, 0, 6)
    set_style(document, "Title", 28, NAVY, 0, 2)
    set_style(document, "Heading 1", 18, NAVY, 20, 6)
    set_style(document, "Heading 2", 14, NAVY, 14, 4)
    set_style(document, "Heading 3", 12, NAVY, 12, 2)
    for name in ("Header", "Footer"):
        set_style(document, name, 9, GREY, 0, 0)
    set_style(document, "List Bullet", 11, TEXT, 0, 4)
    ## Remove the line that Word draws under the title by default.
    title_style = document.styles["Title"].element.get_or_add_pPr()
    for border in title_style.findall(qn("w:pBdr")):
        title_style.remove(border)

    header = section.header.paragraphs[0]
    footer = section.footer.paragraphs[0]
    for name in ("Header", "Footer"):
        ## Drop Word's default tab stops, so that only ours is used.
        properties = document.styles[name].element.get_or_add_pPr()
        for tabs in properties.findall(qn("w:tabs")):
            properties.remove(tabs)
    for paragraph in (header, footer):
        paragraph.paragraph_format.tab_stops.add_tab_stop(
            Inches(PAGE_WIDTH), WD_TAB_ALIGNMENT.RIGHT
        )
    ## The tab ("\t") pushes the text after it to the right margin.
    write(header, f"{title}\t{show_date(today)}")
    write(footer, f"{footer_text}\tPage ")
    add_field(footer, "PAGE")
    write(footer, " of ")
    add_field(footer, "NUMPAGES")


def write(
    paragraph: Paragraph,
    text: str,
    *,
    bold: bool = False,
    color: str | None = None,
    size: float | None = None,
) -> None:
    """Add formatted text to a paragraph."""
    run = paragraph.add_run(text)
    run.bold = bold or None
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    if size:
        run.font.size = Pt(size)


def add_field(paragraph: Paragraph, code: str) -> None:
    """Add a field, such as the page number, that Word fills in.

    Args:
        paragraph: Where to add it.
        code: Word's name for the field, such as PAGE or NUMPAGES.
    """
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), code)
    paragraph._p.append(field)
    field.append(paragraph.add_run("1")._r)


def cell_paragraph(
    text: str,
    *,
    bold: bool = False,
    color: str | None = None,
    size: float = CELL_TEXT_SIZE,
    align: str | None = None,
    keep_with_next: bool = False,
) -> str:
    """Return one paragraph of a table cell in Word's XML.

    Args:
        text: One line of text.
        bold: Whether the text is bold.
        color: A hex text color, or None for the default.
        size: Text size in points.
        align: "right" or "center", or None for left.
        keep_with_next: Whether to stay on the same page as what follows.
    """
    ## The file format fixes the order of these settings.
    keep = "<w:keepNext/>" if keep_with_next else ""
    justify = f'<w:jc w:val="{align}"/>' if align else ""
    weight = "<w:b/>" if bold else ""
    shade = f'<w:color w:val="{color}"/>' if color else ""
    ## Word drops spaces at either end unless told to keep them.
    spaces = "" if text == text.strip() else ' xml:space="preserve"'
    return (
        f'<w:p><w:pPr>{keep}<w:spacing w:after="0"/>{justify}</w:pPr>'
        ## Word measures text in half points.
        f'<w:r><w:rPr>{weight}{shade}<w:sz w:val="{round(size * 2)}"/></w:rPr>'
        f"<w:t{spaces}>{escape(text)}</w:t></w:r></w:p>"
    )


def table_cell(content: str, width: float, background: str | None = None) -> str:
    """Return one table cell in Word's XML.

    Args:
        content: The cell's paragraphs, from cell_paragraph().
        width: Its width in inches.
        background: A hex fill color, or None for no fill.
    """
    fill = ""
    if background:
        fill = f'<w:shd w:val="clear" w:color="auto" w:fill="{background}"/>'
    return (
        f'<w:tc><w:tcPr><w:tcW w:type="dxa" w:w="{twips(width)}"/>{fill}</w:tcPr>'
        f"{content}</w:tc>"
    )


def twips(inches: float) -> int:
    """Return a width in twentieths of a point, as Word stores it."""
    return int(Inches(inches).twips)


def table_row(cells: Iterable[str], *, heading: bool = False) -> str:
    """Return one table row in Word's XML. A heading repeats on every page."""
    ## cantSplit: never split one row across two pages.
    repeat = "<w:tblHeader/>" if heading else ""
    return f"<w:tr><w:trPr><w:cantSplit/>{repeat}</w:trPr>{''.join(cells)}</w:tr>"


def append_table(
    document: WordDocument, widths: Sequence[float], rows: Iterable[str]
) -> None:
    """Add a fixed-width table with thin borders and padded cells.

    The whole table is written as XML and added in one step. Adding it cell by cell
    through python-docx gives the same file, but is many times slower.

    Args:
        document: The report.
        widths: The width of each column in inches.
        rows: The rows, from table_row().
    """
    ## Thin lines around every cell.
    borders = "".join(
        f'<w:{side} w:val="single" w:sz="4" w:color="{BORDER}"/>'
        for side in ("top", "left", "bottom", "right", "insideH", "insideV")
    )
    ## Padding inside every cell, in twentieths of a point.
    margins = "".join(
        f'<w:{side} w:w="{size}" w:type="dxa"/>'
        for side, size in (("top", 50), ("left", 80), ("bottom", 50), ("right", 80))
    )
    grid = "".join(f'<w:gridCol w:w="{twips(width)}"/>' for width in widths)
    table = parse_xml(
        f"<w:tbl {nsdecls('w')}><w:tblPr>"
        '<w:tblW w:type="auto" w:w="0"/><w:jc w:val="center"/>'
        f"<w:tblBorders>{borders}</w:tblBorders>"
        '<w:tblLayout w:type="fixed"/>'
        f"<w:tblCellMar>{margins}</w:tblCellMar>"
        '<w:tblLook w:firstColumn="1" w:firstRow="1" w:lastColumn="0"'
        ' w:lastRow="0" w:noHBand="0" w:noVBand="1" w:val="04A0"/>'
        f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{''.join(rows)}</w:tbl>"
    )
    ## The last item in a document is always its page settings.
    document.element.body[-1].addprevious(table)


def add_table(
    document: WordDocument,
    columns: Sequence[tuple[str, float]],
    rows: Sequence[Sequence[str | int]],
) -> None:
    """Add a data table. Numbers align right and loan statuses are colored.

    A new loan status must be added to STATUS_COLORS, or this raises KeyError.

    Args:
        document: The report.
        columns: A (heading, width in inches) pair for each column.
        rows: At least one row of values, in the same order as the columns.
    """
    widths = [width for _, width in columns]
    ## A column counts as numeric if its first value is a whole number.
    aligns = ["right" if isinstance(value, int) else None for value in rows[0]]
    heading = table_row(
        (
            table_cell(
                ## Keep the headings on the same page as the first row.
                cell_paragraph(
                    label, bold=True, color=WHITE, align=align, keep_with_next=True
                ),
                width,
                NAVY,
            )
            for (label, width), align in zip(columns, aligns, strict=True)
        ),
        heading=True,
    )
    body = []
    for number, values in enumerate(rows):
        ## Shade every second row, so long tables are easier to read.
        band = BAND if number % 2 else None
        cells = []
        for (label, width), align, value in zip(columns, aligns, values, strict=True):
            lines = str(value).split("\n")
            is_status = label == "Status"
            content = "".join(
                cell_paragraph(
                    line,
                    bold=is_status or values[0] == "Total",
                    color=STATUS_COLORS[line] if is_status else None,
                    align=align,
                )
                for line in lines
            )
            cells.append(table_cell(content, width, band))
        body.append(table_row(cells))
    append_table(document, widths, [heading, *body])


def add_heading(document: WordDocument, text: str, level: int) -> None:
    """Add a heading. Level 1 is the largest.

    The style is set by its ID, because looking it up by name each time is slow.
    """
    document.add_paragraph(text)._p.style = f"Heading{level}"


def add_note(document: WordDocument, text: str) -> None:
    """Add an explanatory line that stays with the table below it."""
    document.add_paragraph(text).paragraph_format.keep_with_next = True


## ============================================================================
## SECTIONS: one function for each part of the report
## ============================================================================


def add_cards(document: WordDocument, cards: Sequence[tuple[int, str]]) -> None:
    """Add headline figures, four to a row.

    Args:
        document: The report.
        cards: (number, label) pairs. The count must be a multiple of four.
    """
    width = PAGE_WIDTH / 4
    cells = []
    for value, label in cards:
        color = RED if label == "Overdue loans" and value else NAVY
        number = cell_paragraph(
            str(value), bold=True, color=color, size=22, align="center"
        )
        caption = cell_paragraph(label, color=GREY, align="center")
        cells.append(table_cell(number + caption, width, CARD))
    rows = [table_row(cells[start : start + 4]) for start in range(0, len(cells), 4)]
    append_table(document, [width] * 4, rows)


def add_point(document: WordDocument, label: str, text: str) -> None:
    """Add a bullet with a bold label."""
    paragraph = document.add_paragraph()
    paragraph._p.style = "ListBullet"
    write(paragraph, f"{label}: ", bold=True)
    write(paragraph, text)


def add_summary(document: WordDocument, data: LibraryData) -> None:
    """Add the headline figures and the points that need attention."""
    add_heading(document, "1. Summary", 1)
    shelf = sum(book.available_copies for book in data.books)
    borrowers = {loan.member_id for loan in data.active}
    add_cards(
        document,
        [
            (len(data.books), "Titles"),
            (shelf + len(data.active), "Copies owned"),
            (shelf, "Copies on the shelf"),
            (len(data.active), "Copies on loan"),
            (len(data.members), "Members"),
            (len(borrowers), "Members with books"),
            (len(data.overdue), "Overdue loans"),
            (len(data.returned), "Returned loans"),
        ],
    )
    add_heading(document, "Key points", 2)
    ## Loans are sorted oldest first, so the first is the most overdue.
    overdue = NONE_FOUND
    if data.overdue:
        worst = data.overdue[0]
        overdue = (
            f"{len(data.overdue)} of {plural(len(data.active), 'current loan')}. "
            f"The longest is “{worst.book.title}”, "
            f"{plural(worst.days_late(data.today), 'day')} late, "
            f"borrowed by {worst.member.name}."
        )
    add_point(document, "Overdue", overdue)
    soon = [
        f"“{loan.book.title}” ({loan.member.name}, {show_date(loan.due_date)})"
        for loan in data.due_soon
    ]
    label = f"Due in the next {DUE_SOON_DAYS} days"
    add_point(document, label, "; ".join(soon) or NONE_FOUND)
    gone = [f"“{book.title}”" for book in data.books if not book.available_copies]
    add_point(document, "No copies left on the shelf", "; ".join(gone) or NONE_FOUND)


def add_overdue(document: WordDocument, data: LibraryData) -> None:
    """Add who has overdue books and which books they are."""
    add_heading(document, "2. Overdue books", 1)
    if not data.overdue:
        document.add_paragraph("No books are overdue.")
        return
    count = len({loan.member_id for loan in data.overdue})
    add_note(
        document,
        f"{plural(len(data.overdue), 'overdue book')} held by "
        f"{plural(count, 'member')}, longest overdue first. "
        f"Loans last {models.LOAN_PERIOD_DAYS} days.",
    )
    add_table(
        document,
        [
            ("Member", 1.85),
            ("Overdue book", 2.15),
            (CHECKED_OUT, 1.0),
            ("Due", 1.0),
            ("Days late", 1.0),
        ],
        [
            (
                f"{loan.member.name}\n{loan.member.email}",
                f"{loan.book.title}\n{author_names(loan.book)}",
                show_date(loan.checkout_date),
                show_date(loan.due_date),
                loan.days_late(data.today),
            )
            for loan in data.overdue
        ],
    )


def add_inventory(document: WordDocument, data: LibraryData) -> None:
    """Add every book, grouped by how much of its stock is on the shelf."""
    add_heading(document, "3. Inventory", 1)
    if not data.books:
        document.add_paragraph("The library has no books yet.")
        return
    groups: dict[str, list[Book]] = {
        "No copies available": [],
        "Some copies on loan": [],
        "All copies available": [],
    }
    ## Put each book in exactly one group.
    for book in data.books:
        if not book.available_copies:
            groups["No copies available"].append(book)
        elif data.book_loans(book):
            groups["Some copies on loan"].append(book)
        else:
            groups["All copies available"].append(book)

    add_note(document, "Every title, grouped by how many copies are on the shelf.")
    rows: list[tuple[str, int, int, int, int]] = []
    ## One row for each group, then a total of everything.
    for name, books in [*groups.items(), ("Total", list(data.books))]:
        owned = sum(data.owned(book) for book in books)
        shelf = sum(book.available_copies for book in books)
        rows.append((name, len(books), owned, owned - shelf, shelf))
    add_table(
        document,
        [
            ("Group", 2.6),
            ("Titles", 1.1),
            ("Owned", 1.1),
            (ON_LOAN, 1.1),
            ("On shelf", 1.1),
        ],
        rows,
    )
    for name, books in groups.items():
        add_heading(document, f"{name} ({len(books)})", 2)
        if not books:
            document.add_paragraph(NONE_FOUND)
            continue
        add_table(
            document,
            [
                ("ID", 0.45),
                ("Title", 1.75),
                ("Author(s)", 1.45),
                ("Year", 0.55),
                ("ISBN", 1.15),
                ("Owned", 0.6),
                ("Out", 0.45),
                ("Shelf", 0.6),
            ],
            [
                (
                    book.id,
                    book.title,
                    author_names(book),
                    book.year_published,
                    book.isbn,
                    data.owned(book),
                    len(data.book_loans(book)),
                    book.available_copies,
                )
                for book in books
            ],
        )


def add_members(document: WordDocument, data: LibraryData) -> None:
    """Add every member, then the detail for those holding books."""
    add_heading(document, "4. Members", 1)
    if not data.members:
        document.add_paragraph("The library has no members yet.")
        return
    add_heading(document, f"All members ({len(data.members)})", 2)
    add_note(document, "Every member and the books they have checked out now.")
    ## One entry per overdue loan, so count() gives each member's total.
    late_ids = [loan.member_id for loan in data.overdue]
    rows: list[tuple[str | int, ...]] = []
    for member in data.members:
        titles = [loan.book.title for loan in data.member_loans(member)]
        rows.append(
            (
                member.id,
                f"{member.name}\n{member.email}",
                show_date(member.membership_date),
                "\n".join(titles) or "None",
                late_ids.count(member.id),
            )
        )
    add_table(
        document,
        [
            ("ID", 0.45),
            ("Member", 2.0),
            ("Member since", 1.05),
            ("Checked out now", 2.7),
            ("Overdue", 0.8),
        ],
        rows,
    )
    ## Members with overdue books come first, because they need action.
    holders = [member for member in data.members if data.member_loans(member)]
    for heading, is_late in (
        ("Members with overdue books", True),
        ("Other members with books", False),
    ):
        group = [member for member in holders if (member.id in late_ids) == is_late]
        add_heading(document, f"{heading} ({len(group)})", 2)
        if not group:
            document.add_paragraph(NONE_FOUND)
        for member in group:
            add_member_detail(document, data, member)


def add_member_detail(
    document: WordDocument, data: LibraryData, member: Member
) -> None:
    """Add one member's current loans."""
    add_heading(document, member.name, 3)
    add_note(document, f"Member {member.id} · {member.email}")
    add_table(
        document,
        [
            ("Loan", 0.6),
            ("Book", 2.9),
            (CHECKED_OUT, 1.1),
            ("Due", 1.1),
            ("Status", 1.3),
        ],
        [
            (
                loan.id,
                loan.book.title,
                show_date(loan.checkout_date),
                show_date(loan.due_date),
                data.status(loan),
            )
            for loan in data.member_loans(member)
        ],
    )


def add_loans(document: WordDocument, data: LibraryData) -> None:
    """Add every loan on record, current ones first."""
    add_heading(document, "5. Loan records", 1)
    for heading, loans, date_label in (
        ("Current loans", data.active, "Due"),
        ("Returned loans", data.returned, "Returned"),
    ):
        add_heading(document, f"{heading} ({len(loans)})", 2)
        if not loans:
            document.add_paragraph(NONE_FOUND)
            continue
        add_table(
            document,
            [
                ("Loan", 0.55),
                ("Book", 2.05),
                ("Member", 1.3),
                (CHECKED_OUT, 0.95),
                (date_label, 0.95),
                ("Status", 1.2),
            ],
            [
                (
                    loan.id,
                    loan.book.title,
                    loan.member.name,
                    show_date(loan.checkout_date),
                    show_date(loan.return_date or loan.due_date),
                    data.status(loan),
                )
                for loan in loans
            ],
        )


def add_authors(document: WordDocument, data: LibraryData) -> None:
    """Add every author and the titles held by the library."""
    add_heading(document, "6. Authors", 1)
    if not data.authors:
        document.add_paragraph("The library has no authors yet.")
        return
    add_table(
        document,
        [("ID", 0.45), ("Author", 1.55), ("About", 2.7), ("Titles held", 2.3)],
        [
            (
                author.id,
                author.name,
                author.bio or "No biography recorded.",
                "\n".join(book.title for book in author.books) or "None",
            )
            for author in data.authors
        ],
    )


## ============================================================================
## OUTPUT: building, saving and opening the file
## ============================================================================


def start_document(
    title: str, subject: str, footer_text: str, now: datetime
) -> WordDocument:
    """Return a new document with its page layout and title in place.

    Args:
        title: The heading of the report.
        subject: What it covers, shown under the title with the date and time.
        footer_text: The note at the bottom of every page.
        now: When the report is made.
    """
    document = Document()
    document.core_properties.title = title
    document.core_properties.author = "Library Management System"
    document.core_properties.comments = ""
    use_current_format(document)
    set_up_page(document, now.date(), title, footer_text)
    document.add_paragraph(title, style="Title")
    write(
        document.add_paragraph(),
        f"{subject} as of {show_date(now.date())}, {now:%H:%M}",
        color=GREY,
        size=12,
    )
    return document


def build_report(session: Session, now: datetime) -> WordDocument:
    """Return the finished report. Nothing is saved."""
    data = collect(session, now.date())
    document = start_document(
        "Library Report",
        "Inventory, members and loans",
        "Contains member contact details",
        now,
    )
    ## The report's sections, in the order they appear.
    for add_section in (
        add_summary,
        add_overdue,
        add_inventory,
        add_members,
        add_loans,
        add_authors,
    ):
        add_section(document, data)
    return document


def build_statistics_report(session: Session, now: datetime) -> WordDocument:
    """Return the finished statistics report. Nothing is saved."""
    document = start_document(
        "Library Statistics",
        "Popular books, active members and overdue figures",
        "Contains member names",
        now,
    )
    add_ranking(
        document,
        "1. Most popular books",
        "Title",
        [(book.title, loans) for book, loans in crud.most_popular_books(session)],
    )
    add_ranking(
        document,
        "2. Most active members",
        "Member",
        [(member.name, loans) for member, loans in crud.most_active_members(session)],
    )
    add_heading(document, "3. Overdue statistics", 1)
    add_note(
        document, f"A loan is overdue after {models.LOAN_PERIOD_DAYS} days if not back."
    )
    stats = crud.overdue_statistics(session, now.date())
    add_table(document, [("Figure", 5.0), ("Value", 2.0)], stats.rows())
    return document


def add_ranking(
    document: WordDocument, heading: str, label: str, rows: Sequence[tuple[str, int]]
) -> None:
    """Add a numbered table of names and their loan counts.

    Args:
        document: The report.
        heading: The heading above the table.
        label: What the names are, such as "Title".
        rows: (name, loans) pairs, highest first. May be empty.
    """
    add_heading(document, heading, 1)
    if not rows:
        document.add_paragraph("No books have been borrowed yet.")
        return
    add_note(document, "Counts every loan, current and returned.")
    add_table(
        document,
        [("Rank", 0.8), (label, 5.0), ("Loans", 1.2)],
        [(rank, name, loans) for rank, (name, loans) in enumerate(rows, start=1)],
    )


def create_report(session: Session, folder: Path | None = None) -> Path:
    """Save a new full report and return its path.

    Args:
        session: The open database session.
        folder: Where to save it. Defaults to REPORTS_FOLDER.

    Raises:
        LibraryError: The file could not be saved.
    """
    now = datetime.now()
    return save_document(build_report(session, now), "library_report", now, folder)


def create_statistics_report(session: Session, folder: Path | None = None) -> Path:
    """Save a new statistics report and return its path.

    Args:
        session: The open database session.
        folder: Where to save it. Defaults to REPORTS_FOLDER.

    Raises:
        LibraryError: The file could not be saved.
    """
    now = datetime.now()
    document = build_statistics_report(session, now)
    return save_document(document, "library_statistics", now, folder)


def save_document(
    document: WordDocument, name: str, now: datetime, folder: Path | None
) -> Path:
    """Save a document under a new name and return its path.

    Raises:
        LibraryError: The file could not be saved.
    """
    folder = folder or REPORTS_FOLDER
    ## The time is part of the name, so no report overwrites another.
    path = folder / f"{name}_{now:%Y-%m-%d_%H%M%S_%f}.docx"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        document.save(str(path))
    except OSError as error:
        raise crud.LibraryError(f"The report could not be saved: {error}") from error
    return path


def open_report(path: Path) -> bool:
    """Open a saved file in the default application. Return False if that fails."""
    try:
        ## Each operating system opens files in its own way.
        if sys.platform == "win32":
            os.startfile(path)
        else:
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.run([opener, str(path)], check=True)
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def main() -> int:
    """Create and open a report from the command line.

    Returns:
        0 if the report was saved, or 1 if it was not.
    """
    try:
        models.init_db()
        with models.SessionLocal() as session:
            path = create_report(session)
    except (crud.LibraryError, SQLAlchemyError) as error:
        print(f"Report failed: {error}")
        return 1
    print(f"Report saved to {path}")
    if not open_report(path):
        print("It could not be opened automatically. Open the file yourself.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
