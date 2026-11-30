"""What each menu option does.

How to add a menu option:
    1. Write a function that takes a session, under ACTIONS below.
    2. Add its number and label to MENU in main.py.
    3. Add the same number and the function to ACTIONS at the end of this file.

report.py and analysis.py need large packages (python-docx and pandas). They are
imported inside the few functions that use them, so the other options never wait.
"""

from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session

import crud
import models
import ui

## The shape every menu action must have: it takes a session, returns nothing.
Action = Callable[[Session], None]


## ============================================================================
## PICKERS: choosing a record from a list
## ============================================================================


def pick_member(session: Session) -> models.Member:
    """List members and ask for one by ID or email.

    Raises:
        NotFoundError: There are no members, or none matches.
    """
    members = crud.list_members(session)
    if not members:
        raise crud.NotFoundError("There are no members yet.")
    ui.show_members(members)
    return crud.find_member(session, ui.ask("Member ID or email"))


def pick_book(session: Session) -> models.Book:
    """List books and ask for one by ID.

    Raises:
        NotFoundError: There are no books, or none has that ID.
    """
    books = crud.list_books(session)
    if not books:
        raise crud.NotFoundError("There are no books yet.")
    ui.show_books(books)
    return crud.get_book(session, ui.ask_int("Book ID"))


def split_names(answer: str) -> list[str]:
    """Split "A; B" into names, ignoring empty ones such as a trailing ";"."""
    return [name for name in answer.split(";") if name.strip()]


## ============================================================================
## ACTIONS: one function for each menu option
## ============================================================================


def add_book(session: Session) -> None:
    """Prompt for a new book and save it."""
    title = ui.ask("Title")
    isbn = ui.ask_valid("ISBN", crud.clean_isbn)
    year = ui.ask_int("Year published")
    copies = ui.ask_int("Number of copies")
    answer = ui.ask("Author(s), separated by ;")
    genres = split_names(ui.read_line("Genre(s), separated by ; (optional)"))
    book = crud.add_book(
        session, title, isbn, year, copies, split_names(answer), genres
    )
    ui.success("Book added.")
    ui.show_books([book], "New book")


def add_member(session: Session) -> None:
    """Prompt for a new member and save it."""
    name = ui.ask("Name")
    email = ui.ask_valid("Email", crud.clean_email)
    member = crud.add_member(session, name, email)
    ui.success("Member added.")
    ui.show_members([member], "New member")


def search_books(session: Session) -> None:
    """Search books everywhere at once, or only by title, author or genre."""
    ## Each kind of search has a prompt and the function that runs it.
    searches = {
        "everything": ("Title, author or genre contains", crud.search_books),
        "title": ("Title contains", crud.search_books_by_title),
        "author": ("Author name contains", crud.find_books_by_author),
        "genre": ("Genre contains", crud.find_books_by_genre),
    }
    ## Both the short and the long answers are accepted.
    choices = {spelling: name for name in searches for spelling in (name[0], name)}
    kind = ui.ask_choice("Search everything, title, author or genre (e/t/a/g)", choices)
    prompt, search = searches[kind]
    ui.show_books(search(session, ui.ask(prompt)), "Search results")


def check_out(session: Session) -> None:
    """Lend a book to a member."""
    book = pick_book(session)
    member = pick_member(session)
    loan = crud.check_out_book(session, book.id, member.id)
    ui.success(f"Checked out '{book.title}' to {member.name}. Due {loan.due_date}.")


def return_book(session: Session) -> None:
    """Return one of a member's borrowed books."""
    member = pick_member(session)
    loans = crud.list_member_borrowings(session, member.id)
    if not loans:
        ui.warning(f"{member.name} has no books to return.")
        return
    ui.show_borrowings(loans, f"Current borrowings for {member.name}")
    loan_id = ui.ask_int("Borrowing ID")
    ## Only accept a loan that belongs to the chosen member.
    if loan_id not in {loan.id for loan in loans}:
        raise crud.NotFoundError(f"{member.name} has no active borrowing {loan_id}.")
    returned = crud.return_book(session, loan_id)
    ui.success(f"Returned '{returned.book.title}' on {returned.return_date}.")


def view_borrowings(session: Session) -> None:
    """Show a member's current borrowings."""
    member = pick_member(session)
    loans = crud.list_member_borrowings(session, member.id)
    if not loans:
        ui.warning(f"{member.name} has no current borrowings.")
        return
    ui.show_borrowings(loans, f"Current borrowings for {member.name}")


def view_overdue(session: Session) -> None:
    """Show every overdue borrowing."""
    loans = crud.list_overdue(session)
    if not loans:
        ui.success("No overdue books.")
        return
    ui.show_overdue(loans)


def list_books(session: Session) -> None:
    """Show every book."""
    ui.show_books(crud.list_books(session), "All books")


def add_author(session: Session) -> None:
    """Prompt for a new author and save it."""
    name = ui.ask("Author name")
    author = crud.add_author(session, name, ui.read_line("Bio (optional)"))
    ui.success("Author added.")
    ui.show_author(author)


def update_email(session: Session) -> None:
    """Change a member's email address."""
    member = pick_member(session)
    email = ui.ask_valid("New email", crud.clean_email)
    crud.update_member_email(session, member.id, email)
    ui.success(f"Email for {member.name} is now {email}.")


def remove_book(session: Session) -> None:
    """Delete a book after confirmation."""
    book = pick_book(session)
    ## Keep the title: the book cannot be read after it is deleted.
    title = book.title
    if not ui.confirm(f"Remove '{title}' and its returned loan history?"):
        raise ui.Cancelled
    crud.remove_book(session, book.id)
    ui.success(f"Removed '{title}'.")


def remove_member(session: Session) -> None:
    """Delete a member after confirmation."""
    member = pick_member(session)
    ## Keep the name: the member cannot be read after it is deleted.
    name = member.name
    if not ui.confirm(f"Remove {name} and their returned loan history?"):
        raise ui.Cancelled
    crud.remove_member(session, member.id)
    ui.success(f"Removed {name}.")


def print_report(session: Session) -> None:
    """Save a Word report on the whole library and open it."""
    import report

    open_document(report.create_report(session))


def open_document(path: Path) -> None:
    """Say where a report was saved, then open it."""
    ui.success(f"Report saved to {path}")
    open_file(path)


def open_file(path: Path) -> None:
    """Open a saved file, or say that it could not be opened."""
    import report

    if not report.open_report(path):
        ui.warning("It could not be opened automatically. Open the file yourself.")


def set_genres(session: Session) -> None:
    """Replace a book's genres."""
    book = pick_book(session)
    known = ", ".join(genre.name for genre in crud.list_genres(session))
    if known:
        ui.hint(f"Existing genres: {known}")
    current = "; ".join(genre.name for genre in book.genres)
    ui.hint(f"Now: {current or 'none'}. Your answer replaces this.")
    names = split_names(ui.ask("Genre(s), separated by ;, or ; for none"))
    ui.show_books([crud.set_book_genres(session, book.id, names)], "Genres saved")


def show_statistics(session: Session) -> None:
    """Show the statistics, then save them as a Word document and open it."""
    import report

    ui.show_rows(
        "Most popular books",
        ("Title", "Loans"),
        [(book.title, loans) for book, loans in crud.most_popular_books(session)],
    )
    ui.show_rows(
        "Most active members",
        ("Member", "Loans"),
        [(member.name, loans) for member, loans in crud.most_active_members(session)],
    )
    ui.show_rows(
        "Overdue statistics",
        ("Figure", "Value"),
        crud.overdue_statistics(session).rows(),
    )
    open_document(report.create_statistics_report(session))


def show_summary(session: Session) -> None:
    """Show the pandas summary of borrowing by genre."""
    import analysis

    summary = analysis.genre_summary(analysis.borrowing_history(session))
    ui.show_rows(
        "Borrowing by genre",
        ("Genre", "Loans", "Members", "On loan", "Overdue", "Average days out"),
        list(summary.itertuples(index=False, name=None)),
    )
    ui.hint("A book with several genres counts once under each.")


def export_history(session: Session) -> None:
    """Save the borrowing report as one new CSV file and open only that file."""
    import analysis

    path, rows = analysis.export_history(session)
    ui.success(f"Exported {rows} borrowings to {path}")
    ui.hint("The file contains member email addresses.")
    open_file(path)


## What each number does.
ACTIONS: dict[str, Action] = {
    "1": add_book,
    "2": add_member,
    "3": search_books,
    "4": check_out,
    "5": return_book,
    "6": view_borrowings,
    "7": view_overdue,
    "9": list_books,
    "10": add_author,
    "11": update_email,
    "12": remove_book,
    "13": remove_member,
    "14": print_report,
    "15": set_genres,
    "16": show_statistics,
    "17": show_summary,
    "18": export_history,
}
