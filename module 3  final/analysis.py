"""Borrowing history as pandas DataFrames, with a CSV report.

How it works:
    1. borrowing_history() turns every loan into one row of a DataFrame.
    2. genre_summary() groups those rows by genre.
    3. report_sections() sorts the loans and figures into numbered sections.
    4. export_history() saves those sections as one CSV file.

Where to make common changes:
    Loan columns in the CSV  LOAN_HEADINGS and loan_row()
    Sections in the CSV      report_sections()
    DataFrame columns        HISTORY_COLUMNS and the rows in borrowing_history()
    Figures in the summary   genre_summary()

Nothing here changes the database. The CSV contains member email addresses.
"""

import csv
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy.orm import Session

import crud
import models

## Settings.
EXPORTS_FOLDER = models.DATABASE_PATH.with_name("reports")
NO_GENRE = "(no genre)"
## Listed here so that an empty library still gets the right headings.
HISTORY_COLUMNS = [
    "borrowing_id",
    "title",
    "isbn",
    "authors",
    "genres",
    "member",
    "email",
    "checkout_date",
    "due_date",
    "return_date",
    "status",
    "days_out",
    "days_late",
]
DATE_COLUMNS = ["checkout_date", "due_date", "return_date"]
## The loan categories in the CSV: each loan_status() and how its loans are sorted.
CATEGORIES = [
    ("Overdue", "longest overdue first"),
    ("On loan", "due soonest first"),
    ("Returned late", "newest return first"),
    ("Returned on time", "newest return first"),
]
LOAN_HEADINGS = (
    "Loan",
    "Title",
    "Member",
    "Timing",
    "Checked out",
    "Due",
    "Returned",
    "Time out",
    "Email",
    "Authors",
    "Genres",
    "ISBN",
)
## Overdue figures that the CSV already shows as category counts.
REPEATED_FIGURES = {"Overdue loans", "Returned late"}
## How many letters fit in one Excel column of the standard width.
EXCEL_COLUMN_LETTERS = 8

## One line of a table, and one section: its title, headings and rows.
Row = tuple[object, ...]
Section = tuple[str, tuple[str, ...], list[Row]]


def loan_status(loan: models.Borrowing, today: date) -> str:
    """Describe a loan in a word or two."""
    if loan.return_date is not None:
        late = loan.days_late(loan.return_date)
        return "Returned late" if late else "Returned on time"
    return "Overdue" if loan.days_late(today) else "On loan"


def borrowing_history(session: Session, today: date | None = None) -> pd.DataFrame:
    """Return every loan, active or returned, as one row each, oldest first.

    Args:
        session: The open database session.
        today: The date used to measure loans that are still out. Defaults to the
            real date.
    """
    return history_frame(crud.list_borrowings(session), today or date.today())


def history_frame(loans: Sequence[models.Borrowing], today: date) -> pd.DataFrame:
    """Return loans that have already been read as one row each, in the same order."""
    rows = []
    for loan in loans:
        ## A loan that is still out is measured up to today.
        end = loan.return_date or today
        rows.append(
            (
                loan.id,
                loan.book.title,
                loan.book.isbn,
                "; ".join(author.name for author in loan.book.authors),
                "; ".join(genre.name for genre in loan.book.genres),
                loan.member.name,
                loan.member.email,
                loan.checkout_date,
                loan.due_date,
                loan.return_date,
                loan_status(loan, today),
                (end - loan.checkout_date).days,
                loan.days_late(end),
            )
        )
    history = pd.DataFrame(rows, columns=HISTORY_COLUMNS)
    ## Real dates instead of text, so they can be sorted and compared.
    for column in DATE_COLUMNS:
        history[column] = pd.to_datetime(history[column])
    return history


def genre_summary(history: pd.DataFrame) -> pd.DataFrame:
    """Return loan figures for each genre, most borrowed first.

    A loan of a book with two genres counts once under each, so the loans column can
    add up to more than the number of loans.

    Args:
        history: The result of borrowing_history().
    """
    ## explode() repeats a loan's row once for each of its book's genres.
    by_genre = history.assign(
        genre=history["genres"].replace("", NO_GENRE).str.split("; "),
        overdue=history["status"] == "Overdue",
        on_loan=history["return_date"].isna(),
    ).explode("genre")
    summary = by_genre.groupby("genre", as_index=False).agg(
        loans=("borrowing_id", "count"),
        members=("email", "nunique"),
        on_loan=("on_loan", "sum"),
        overdue=("overdue", "sum"),
        average_days_out=("days_out", "mean"),
    )
    summary["average_days_out"] = summary["average_days_out"].astype(float).round(1)
    return summary.sort_values(
        ["loans", "genre"], ascending=[False, True], ignore_index=True
    )


## ============================================================================
## CSV REPORT: the same figures laid out to be read in Excel
## ============================================================================


def show_date(value: date | None) -> str:
    """Return a date such as "Thu 12 Nov 2026", or "Not returned" for None.

    Excel would turn a plain date into a number and show ######## in a narrow column.
    Starting with the weekday keeps it as text.
    """
    return f"{value:%a %d %b %Y}" if value else "Not returned"


def plural(count: int, noun: str) -> str:
    """Return a count with its noun, such as "1 day" or "2 days"."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def loan_timing(loan: models.Borrowing, today: date) -> str:
    """Say how a loan stands against its due date, such as "Due in 3 days"."""
    late = loan.days_late(loan.return_date or today)
    if late:
        return f"{plural(late, 'day')} late"
    if loan.return_date is not None:
        return "On time"
    left = (loan.due_date - today).days
    return f"Due in {plural(left, 'day')}" if left else "Due today"


def loan_row(loan: models.Borrowing, today: date) -> Row:
    """Return one loan as a row under LOAN_HEADINGS."""
    end = loan.return_date or today
    return (
        ## "#" and "ISBN" keep Excel from treating these as numbers to shorten.
        f"#{loan.id}",
        loan.book.title,
        loan.member.name,
        loan_timing(loan, today),
        show_date(loan.checkout_date),
        show_date(loan.due_date),
        show_date(loan.return_date),
        plural((end - loan.checkout_date).days, "day"),
        loan.member.email,
        "; ".join(author.name for author in loan.book.authors),
        "; ".join(genre.name for genre in loan.book.genres) or NO_GENRE,
        f"ISBN {loan.book.isbn}",
    )


def safe_cell(value: object) -> str:
    """Return a value as text that Excel will not run as a formula."""
    text = str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text


def top_finding(label: str, ranking: list[tuple[str, int]]) -> str:
    """Return a sentence naming everything tied for first place in a ranking."""
    top = ranking[0][1]
    names = [name for name, count in ranking if count == top]
    shown = ", ".join(names[:3])
    if len(names) > 3:
        shown += f" and {len(names) - 3} more"
    each = " each" if len(names) > 1 else ""
    return f"{label}: {shown} ({plural(top, 'loan')}{each})."


def key_findings(
    stats: crud.OverdueStats,
    summary: pd.DataFrame,
    books: list[tuple[str, int]],
    members: list[tuple[str, int]],
) -> list[Row]:
    """Return the main conclusions, one sentence to a row.

    Args:
        stats: The overdue figures.
        summary: The result of genre_summary(), with at least one row.
        books: Every borrowed title with its loans, highest first.
        members: Every borrower with their loans, highest first.
    """
    findings = ["Overdue now: none."]
    if stats.overdue:
        findings = [
            f"Overdue now: {stats.overdue} of {plural(stats.active, 'current loan')} "
            f"({stats.overdue_rate:.0%}), from {plural(stats.members, 'member')}.",
            f"How late: {stats.average_days:.1f} days on average, "
            f"{plural(stats.longest_days, 'day')} at most.",
        ]
    if stats.returned:
        on_time = stats.returned - stats.returned_late
        findings.append(
            f"Returned on time: {on_time} of {plural(stats.returned, 'returned book')} "
            f"({on_time / stats.returned:.0%})."
        )
    genres = [
        (str(genre), int(count))
        for genre, count in zip(summary["genre"], summary["loans"], strict=True)
        if genre != NO_GENRE
    ]
    if genres:
        findings.append(top_finding("Most borrowed genre", genres))
    findings += [
        top_finding("Most borrowed book", books),
        top_finding("Most active member", members),
    ]
    return [(finding,) for finding in findings]


def report_sections(
    session: Session, loans: Sequence[models.Borrowing], today: date
) -> list[Section]:
    """Return every section of the CSV report, in the order it is shown."""
    stats = crud.overdue_figures(loans, today)
    summary = genre_summary(history_frame(loans, today))
    ## A high limit, so that everything tied for first place is counted.
    books = [(b.title, n) for b, n in crud.most_popular_books(session, limit=1000)]
    members = [(m.name, n) for m, n in crud.most_active_members(session, limit=1000)]
    ## Every loan has exactly one status, so it is in exactly one category.
    groups: dict[str, list[models.Borrowing]] = {name: [] for name, _ in CATEGORIES}
    for loan in sorted(loans, key=lambda loan: (loan.due_date, loan.id)):
        groups[loan_status(loan, today)].append(loan)
    ## Finished loans read best newest first.
    for status in ("Returned late", "Returned on time"):
        groups[status].sort(
            key=lambda loan: (loan.return_date or today, loan.id), reverse=True
        )
    figures: list[Row] = [("Total borrowings", str(len(loans)))]
    figures += [(status, str(len(group))) for status, group in groups.items()]
    figures += [row for row in stats.rows() if row[0] not in REPEATED_FIGURES]
    sections: list[Section] = [
        (
            "KEY FINDINGS",
            (),
            key_findings(stats, summary, books, members) if loans else [],
        ),
        ("SUMMARY", ("Figure", "Value"), figures),
    ]
    for status, order in CATEGORIES:
        rows = [loan_row(loan, today) for loan in groups[status]]
        sections.append((f"{status.upper()} ({order})", LOAN_HEADINGS, rows))
    sections += [
        (
            "BORROWING BY GENRE (a book with several genres counts under each)",
            ("Genre", "Loans", "Members", "Out now", "Overdue", "Average time out"),
            [
                (*row[:-1], f"{row[-1]:.1f} days")
                for row in summary.itertuples(index=False, name=None)
            ],
        ),
        (
            "MOST POPULAR BOOKS (top 5)",
            ("Title", "Loans"),
            list(books[:5]),
        ),
        (
            "MOST ACTIVE MEMBERS (top 5)",
            ("Member", "Loans"),
            list(members[:5]),
        ),
    ]
    return sections


def column_widths(rows: list[Row]) -> list[int]:
    """Return how many Excel columns each value needs to be shown in full."""
    return [
        max(len(safe_cell(value)) for value in values) // EXCEL_COLUMN_LETTERS + 1
        for values in zip(*rows, strict=True)
    ]


def spread(row: Row, widths: list[int]) -> list[str]:
    """Return a row with blank cells after long values, so that they are not cut off.

    A CSV cannot hold column widths, but Excel lets text run on into blank cells.

    Args:
        row: The values to place.
        widths: How many Excel columns each value needs.
    """
    cells: list[str] = []
    for value, width in zip(row, widths, strict=True):
        cells += [safe_cell(value)] + [""] * (width - 1)
    return cells


def report_lines(
    session: Session, loans: Sequence[models.Borrowing], now: datetime
) -> list[list[str]]:
    """Return every line of the CSV report as a list of cells."""
    sections = report_sections(session, loans, now.date())
    ## The loan sections share their widths, so that their columns line up.
    loan_rows: list[Row] = [LOAN_HEADINGS]
    for _, headings, rows in sections:
        if headings == LOAN_HEADINGS:
            loan_rows += rows
    loan_widths = column_widths(loan_rows)
    lines = [
        ["LIBRARY BORROWING REPORT"],
        [f"Created {show_date(now.date())} at {now:%H:%M}"],
        ["Contains member email addresses. Please keep it private."],
    ]
    for number, (title, headings, rows) in enumerate(sections, start=1):
        lines += [[], [f"{number}. {title}"]]
        if not rows:
            lines.append(["None"])
        elif not headings:
            lines += [[safe_cell(row[0])] for row in rows]
        else:
            table: list[Row] = [headings, *rows]
            is_loans = headings == LOAN_HEADINGS
            widths = loan_widths if is_loans else column_widths(table)
            lines += [spread(row, widths) for row in table]
    return lines


def export_history(session: Session, folder: Path | None = None) -> tuple[Path, int]:
    """Save the borrowing report as one CSV and return its path and loan count.

    Args:
        session: The open database session.
        folder: Where to save it. Defaults to EXPORTS_FOLDER.

    Raises:
        LibraryError: The file could not be saved.
    """
    folder = folder or EXPORTS_FOLDER
    now = datetime.now()
    ## The time is part of the name, so no export overwrites another.
    path = folder / f"borrowing_report_{now:%Y-%m-%d_%H%M%S_%f}.csv"
    ## Read once and shared by every section.
    loans = crud.list_borrowings(session)
    lines = report_lines(session, loans, now)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        ## utf-8-sig lets Excel show accented names correctly.
        with path.open("w", encoding="utf-8-sig", newline="") as file:
            csv.writer(file).writerows(lines)
    except OSError as error:
        raise crud.LibraryError(f"The CSV could not be saved: {error}") from error
    return path, len(loans)
