"""Create, read, update and delete operations.

Every function takes an open session as its first argument. Functions that write
commit on success and roll back on any error. Problems the user can fix are raised
as LibraryError, with a message that is safe to show in the CLI.

CRUD stands for Create, Read, Update, Delete. Every library rule lives here, so the
menu, the sample data and the report all obey the same rules.

How to find your way around:
    HELPERS   cleaning input and saving safely
    CREATE    add_author, add_book, add_member, check_out_book
    READ      lists and searches
    STATS     popular books, active members, overdue figures
    UPDATE    return_book, update_member_email, set_book_genres
    DELETE    remove_book, remove_member

How to add a new write operation:
    1. Clean the input with clean_text, clean_isbn or clean_email.
    2. Make the change inside "with transaction(session, message):".
    3. Raise a LibraryError subclass for any problem the user can fix.
"""

import re
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    Delete,
    Select,
    Update,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from models import (
    LOAN_PERIOD_DAYS,
    MAX_BIO_LENGTH,
    MAX_EMAIL_LENGTH,
    MAX_GENRE_LENGTH,
    MAX_NAME_LENGTH,
    MAX_TITLE_LENGTH,
    Author,
    Book,
    Borrowing,
    Genre,
    Member,
)

## Input formats. An email is text@text.text with no spaces; an ISBN is 13 digits,
## or 9 digits followed by a digit or X.
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")
ISBN_PATTERN = re.compile(r"\d{13}|\d{9}[\dX]", re.ASCII)
## An upper limit that catches typing mistakes, such as 100000 for 10.
MAX_COPIES = 10_000


## Errors the user can fix. The menu shows their message instead of crashing.
class LibraryError(Exception):
    """Base class for expected problems."""


class ValidationError(LibraryError):
    """The input is missing or badly formed."""


class NotFoundError(LibraryError):
    """The requested record does not exist."""


class ConflictError(LibraryError):
    """The operation would break a library rule or a uniqueness constraint."""


## ============================================================================
## HELPERS: cleaning input and saving safely
## ============================================================================


@contextmanager
def transaction(session: Session, conflict_message: str) -> Iterator[None]:
    """Commit on success; roll back and re-raise on failure.

    Constraint violations become ConflictError with the given message.

    Usage:
        with transaction(session, "That email is taken."):
            session.add(member)

    Args:
        session: The open database session.
        conflict_message: What the user sees if a database constraint is broken.

    Raises:
        ConflictError: A uniqueness rule or other constraint was broken.
    """
    try:
        ## The code inside the "with" block runs here.
        yield
        session.commit()
    ## The database refused the change: undo it and explain why.
    except IntegrityError as error:
        session.rollback()
        raise ConflictError(conflict_message) from error
    ## Anything else, even Ctrl+C: undo the change, then pass the error on.
    except BaseException:
        session.rollback()
        raise


def clean_text(value: str, label: str, max_length: int) -> str:
    """Trim text and collapse inner whitespace, rejecting empty or oversized values.

    Args:
        value: The text as typed.
        label: The field's name, used in error messages.
        max_length: The longest text allowed.

    Raises:
        ValidationError: The text is empty, too long or cannot be printed.
    """
    ## split() with no arguments removes all extra spaces, tabs and new lines.
    cleaned = " ".join(value.split())
    if not cleaned:
        raise ValidationError(f"{label} cannot be empty.")
    if len(cleaned) > max_length:
        raise ValidationError(f"{label} cannot be longer than {max_length} characters.")
    if not cleaned.isprintable():
        raise ValidationError(f"{label} contains characters that cannot be printed.")
    return cleaned


def clean_isbn(value: str) -> str:
    """Normalize an ISBN to 10 or 13 characters with no separators.

    Raises:
        ValidationError: The result is not a valid length or has other characters.
    """
    cleaned = re.sub(r"[\s-]", "", value).upper()
    if not ISBN_PATTERN.fullmatch(cleaned):
        raise ValidationError("ISBN must have 10 or 13 digits (hyphens are allowed).")
    return cleaned


def clean_email(value: str) -> str:
    """Lowercase and validate an email address.

    Raises:
        ValidationError: The address does not look like name@example.com.
    """
    cleaned = value.strip().lower()
    well_formed = cleaned.isprintable() and EMAIL_PATTERN.fullmatch(cleaned)
    if len(cleaned) > MAX_EMAIL_LENGTH or not well_formed:
        raise ValidationError("Email must look like name@example.com.")
    return cleaned


def parse_id(text: str) -> int | None:
    """Return text as a whole number, or None if it is not one.

    Eighteen digits always fit in SQLite's 64-bit integers.
    """
    ## isascii() rejects digits from other alphabets that isdigit() would accept.
    is_number = text.isascii() and text.isdigit() and len(text) <= 18
    return int(text) if is_number else None


def execute_write(session: Session, statement: Update | Delete) -> int:
    """Run an UPDATE or DELETE and return the number of rows it changed.

    The caller must be inside transaction(), which does the commit.
    """
    return cast(CursorResult[Any], session.execute(statement)).rowcount


def clean_names(values: Iterable[str], label: str, max_length: int) -> list[str]:
    """Clean each name and drop repeats, ignoring case.

    Raises:
        ValidationError: A name is empty, too long or cannot be printed.
    """
    ## A dictionary drops repeated names. casefold() ignores upper and lower case.
    names: dict[str, str] = {}
    for value in values:
        name = clean_text(value, label, max_length)
        names.setdefault(name.casefold(), name)
    return list(names.values())


def find_or_make_genres(session: Session, names: Iterable[str]) -> list[Genre]:
    """Return a genre for each cleaned name, reusing those that already exist."""
    genres = []
    for name in names:
        genre = session.scalar(select(Genre).where(Genre.name == name))
        genres.append(genre or Genre(name=name))
    return genres


def get_book(session: Session, book_id: int) -> Book:
    """Return a book by ID or raise NotFoundError."""
    book = session.get(Book, book_id)
    if book is None:
        raise NotFoundError(f"No book with ID {book_id}.")
    return book


def get_member(session: Session, member_id: int) -> Member:
    """Return a member by ID or raise NotFoundError."""
    member = session.get(Member, member_id)
    if member is None:
        raise NotFoundError(f"No member with ID {member_id}.")
    return member


## ============================================================================
## CREATE: adding records and lending books
## ============================================================================


def add_author(session: Session, name: str, bio: str | None = None) -> Author:
    """Add an author. Names must be unique, ignoring case.

    Raises:
        ValidationError: The name or bio is not acceptable.
        ConflictError: An author with that name already exists.
    """
    name = clean_text(name, "Author name", MAX_NAME_LENGTH)
    bio = clean_text(bio, "Bio", MAX_BIO_LENGTH) if bio and bio.strip() else None
    author = Author(name=name, bio=bio)
    with transaction(session, f"Author '{name}' already exists."):
        session.add(author)
    return author


def add_book(
    session: Session,
    title: str,
    isbn: str,
    year_published: int,
    available_copies: int,
    author_names: Sequence[str],
    genre_names: Sequence[str] = (),
) -> Book:
    """Add a book, reusing authors and genres that exist and creating the others.

    Args:
        session: The open database session.
        title: The book's title.
        isbn: 10 or 13 characters. Spaces and hyphens are removed.
        year_published: Any year from 1 up to next year.
        available_copies: How many copies the library owns, at least 1.
        author_names: One or more names. Repeated names are ignored.
        genre_names: Any number of genres. Repeated names are ignored.

    Raises:
        ValidationError: A value is not acceptable.
        ConflictError: A book with that ISBN already exists.
    """
    title = clean_text(title, "Title", MAX_TITLE_LENGTH)
    isbn = clean_isbn(isbn)
    ## Next year is allowed, so books can be added before they are published.
    latest_year = date.today().year + 1
    if not 1 <= year_published <= latest_year:
        raise ValidationError(f"Year must be between 1 and {latest_year}.")
    if not 1 <= available_copies <= MAX_COPIES:
        raise ValidationError(f"Copies must be between 1 and {MAX_COPIES}.")
    names = clean_names(author_names, "Author name", MAX_NAME_LENGTH)
    if not names:
        raise ValidationError("A book needs at least one author.")
    genres = clean_names(genre_names, "Genre", MAX_GENRE_LENGTH)

    with transaction(session, f"A book with ISBN {isbn} already exists."):
        authors = []
        for name in names:
            ## Use the author already in the database, or create a new one.
            author = session.scalar(select(Author).where(Author.name == name))
            authors.append(author or Author(name=name))
        book = Book(
            title=title,
            isbn=isbn,
            year_published=year_published,
            available_copies=available_copies,
            authors=authors,
            genres=find_or_make_genres(session, genres),
        )
        session.add(book)
    return book


def add_member(
    session: Session, name: str, email: str, membership_date: date | None = None
) -> Member:
    """Add a member. Membership starts today unless a date is given.

    Raises:
        ValidationError: The name or email is not acceptable.
        ConflictError: A member with that email already exists.
    """
    name = clean_text(name, "Name", MAX_NAME_LENGTH)
    email = clean_email(email)
    member = Member(
        name=name, email=email, membership_date=membership_date or date.today()
    )
    with transaction(session, f"A member with email {email} already exists."):
        session.add(member)
    return member


def check_out_book(
    session: Session, book_id: int, member_id: int, checkout_date: date | None = None
) -> Borrowing:
    """Lend one copy of a book to a member.

    The copy count drops in a single conditional UPDATE, so two sessions cannot
    both take the last copy.

    Args:
        session: The open database session.
        book_id: The book to lend.
        member_id: The member who is borrowing it.
        checkout_date: When the loan starts. Defaults to today.

    Raises:
        ValidationError: The date is in the future.
        NotFoundError: The book or member does not exist.
        ConflictError: No copies are left, or the member already has this book.
    """
    checkout_date = checkout_date or date.today()
    if checkout_date > date.today():
        raise ValidationError("Checkout date cannot be in the future.")
    book = get_book(session, book_id)
    member = get_member(session, member_id)
    already_out = f"{member.name} already has '{book.title}' checked out."
    ## Check first, to give a clear message. The database index is the real guard.
    active_loan = select(Borrowing.id).where(
        Borrowing.book_id == book_id,
        Borrowing.member_id == member_id,
        Borrowing.return_date.is_(None),
    )
    if session.scalar(active_loan) is not None:
        raise ConflictError(already_out)

    with transaction(session, already_out):
        ## Take a copy only if one is left, in a single step. No row changed means none.
        taken = execute_write(
            session,
            update(Book)
            .where(Book.id == book_id, Book.available_copies > 0)
            .values(available_copies=Book.available_copies - 1),
        )
        if taken == 0:
            raise ConflictError(f"No copies of '{book.title}' are available.")
        ## Same transaction, so the copy count and the loan can never disagree.
        borrowing = Borrowing(book=book, member=member, checkout_date=checkout_date)
        session.add(borrowing)
    return borrowing


## ============================================================================
## READ: lists and searches, which never change data
## ============================================================================


def select_books() -> Select[Book]:
    """Return a query for books with their authors and genres, ordered by title."""
    ## selectinload fetches all the authors in one extra query, not one per book.
    return (
        select(Book)
        .options(selectinload(Book.authors), selectinload(Book.genres))
        .order_by(func.lower(Book.title))
    )


def list_books(session: Session) -> Sequence[Book]:
    """Return every book, ordered by title."""
    return session.scalars(select_books()).all()


def list_members(session: Session) -> Sequence[Member]:
    """Return every member, ordered by name."""
    return session.scalars(select(Member).order_by(func.lower(Member.name))).all()


def list_authors(session: Session) -> Sequence[Author]:
    """Return every author with their books, ordered by name."""
    query = (
        select(Author)
        .options(selectinload(Author.books))
        .order_by(func.lower(Author.name))
    )
    return session.scalars(query).all()


def list_genres(session: Session) -> Sequence[Genre]:
    """Return every genre, ordered by name."""
    return session.scalars(select(Genre).order_by(func.lower(Genre.name))).all()


def list_borrowings(session: Session) -> Sequence[Borrowing]:
    """Return every borrowing, active or returned, oldest first."""
    query = (
        select(Borrowing)
        .options(
            ## Each loan has one book and one member, so one query reads them all.
            joinedload(Borrowing.book, innerjoin=True).selectinload(Book.authors),
            joinedload(Borrowing.book, innerjoin=True).selectinload(Book.genres),
            joinedload(Borrowing.member, innerjoin=True),
        )
        .order_by(Borrowing.checkout_date, Borrowing.id)
    )
    return session.scalars(query).all()


def search_books_by_title(session: Session, text: str) -> Sequence[Book]:
    """Return books whose title contains the text, ignoring case.

    Raises:
        ValidationError: The search text is not acceptable.
    """
    text = clean_text(text, "Search text", MAX_TITLE_LENGTH)
    ## autoescape makes % and _ ordinary characters instead of wildcards.
    query = select_books().where(Book.title.icontains(text, autoescape=True))
    return session.scalars(query).all()


def find_books_by_author(session: Session, text: str) -> Sequence[Book]:
    """Return books with an author whose name contains the text, ignoring case.

    Raises:
        ValidationError: The search text is not acceptable.
    """
    text = clean_text(text, "Search text", MAX_NAME_LENGTH)
    query = select_books().where(
        Book.authors.any(Author.name.icontains(text, autoescape=True))
    )
    return session.scalars(query).all()


def find_books_by_genre(session: Session, text: str) -> Sequence[Book]:
    """Return books with a genre whose name contains the text, ignoring case.

    Raises:
        ValidationError: The search text is not acceptable.
    """
    text = clean_text(text, "Search text", MAX_GENRE_LENGTH)
    query = select_books().where(
        Book.genres.any(Genre.name.icontains(text, autoescape=True))
    )
    return session.scalars(query).all()


def search_books(session: Session, text: str) -> Sequence[Book]:
    """Search title, author name and genre together, ignoring case.

    Every word must appear in at least one of the three, so "gaiman fantasy" finds
    the fantasy books by Neil Gaiman.

    Raises:
        ValidationError: The search text is not acceptable.
    """
    text = clean_text(text, "Search text", MAX_TITLE_LENGTH)
    query = select_books()
    for word in text.split():
        query = query.where(
            or_(
                Book.title.icontains(word, autoescape=True),
                Book.authors.any(Author.name.icontains(word, autoescape=True)),
                Book.genres.any(Genre.name.icontains(word, autoescape=True)),
            )
        )
    return session.scalars(query).all()


def find_member(session: Session, identifier: str) -> Member:
    """Return a member by ID or email address.

    Args:
        session: The open database session.
        identifier: A number is treated as an ID, anything else as an email.

    Raises:
        ValidationError: The text cannot be printed.
        NotFoundError: No member matches.
    """
    identifier = identifier.strip()
    member_id = parse_id(identifier)
    if member_id is not None:
        return get_member(session, member_id)
    if not identifier.isprintable():
        raise ValidationError("Enter a member ID or email address.")
    member = session.scalar(select(Member).where(Member.email == identifier.lower()))
    if member is None:
        raise NotFoundError(f"No member matches '{identifier}'.")
    return member


def list_member_borrowings(session: Session, member_id: int) -> Sequence[Borrowing]:
    """Return a member's current (unreturned) borrowings, oldest first.

    Raises:
        NotFoundError: The member does not exist.
    """
    get_member(session, member_id)
    query = (
        select(Borrowing)
        .where(Borrowing.member_id == member_id, Borrowing.return_date.is_(None))
        .options(selectinload(Borrowing.book))
        .order_by(Borrowing.checkout_date, Borrowing.id)
    )
    return session.scalars(query).all()


def list_overdue(session: Session, today: date | None = None) -> Sequence[Borrowing]:
    """Return active borrowings checked out more than 14 days ago, oldest first.

    Args:
        session: The open database session.
        today: The date to measure against. Defaults to the real date; tests pass
            their own.
    """
    ## Anything checked out before this day is past its due date.
    cutoff = (today or date.today()) - timedelta(days=LOAN_PERIOD_DAYS)
    query = (
        select(Borrowing)
        .where(Borrowing.return_date.is_(None), Borrowing.checkout_date < cutoff)
        .options(selectinload(Borrowing.book), selectinload(Borrowing.member))
        .order_by(Borrowing.checkout_date, Borrowing.id)
    )
    return session.scalars(query).all()


## ============================================================================
## STATS: figures for the statistics report, which never change data
## ============================================================================


@dataclass(frozen=True)
class OverdueStats:
    """Overdue figures for the whole library on one day."""

    active: int
    overdue: int
    members: int
    average_days: float
    longest_days: int
    returned: int
    returned_late: int

    @property
    def overdue_rate(self) -> float:
        """Return the share of current loans that are overdue, from 0 to 1."""
        return self.overdue / self.active if self.active else 0.0

    def rows(self) -> list[tuple[str, str]]:
        """Return each figure as a (label, value) pair, ready to show."""
        return [
            ("Current loans", str(self.active)),
            ("Overdue loans", f"{self.overdue} ({self.overdue_rate:.0%})"),
            ("Members with overdue books", str(self.members)),
            ("Average days late", f"{self.average_days:.1f}"),
            ("Longest days late", str(self.longest_days)),
            ("Returned late", f"{self.returned_late} of {self.returned}"),
        ]


def most_popular_books(session: Session, limit: int = 5) -> list[tuple[Book, int]]:
    """Return the most borrowed books with their loan counts, highest first.

    Current and returned loans both count. Books never borrowed are left out.
    """
    loans = func.count(Borrowing.id)
    query = (
        select(Book, loans)
        .join(Book.borrowings)
        .group_by(Book.id)
        .order_by(loans.desc(), func.lower(Book.title))
        .limit(limit)
    )
    return [(book, count) for book, count in session.execute(query)]


def most_active_members(session: Session, limit: int = 5) -> list[tuple[Member, int]]:
    """Return the members with the most loans and their counts, highest first.

    Current and returned loans both count. Members with no loans are left out.
    """
    loans = func.count(Borrowing.id)
    query = (
        select(Member, loans)
        .join(Member.borrowings)
        .group_by(Member.id)
        .order_by(loans.desc(), func.lower(Member.name))
        .limit(limit)
    )
    return [(member, count) for member, count in session.execute(query)]


def overdue_statistics(session: Session, today: date | None = None) -> OverdueStats:
    """Return overdue figures, measured against today unless a date is given."""
    loans = session.scalars(select(Borrowing)).all()
    return overdue_figures(loans, today or date.today())


def overdue_figures(loans: Sequence[Borrowing], today: date) -> OverdueStats:
    """Return overdue figures for loans that have already been read.

    Args:
        loans: Every loan, active and returned.
        today: The date to measure against.
    """
    overdue = [loan for loan in loans if not loan.return_date and loan.days_late(today)]
    days = [loan.days_late(today) for loan in overdue]
    ## How late each returned book came back. 0 means on time.
    lateness = [loan.days_late(loan.return_date) for loan in loans if loan.return_date]
    return OverdueStats(
        active=len(loans) - len(lateness),
        overdue=len(overdue),
        members=len({loan.member_id for loan in overdue}),
        average_days=sum(days) / len(days) if days else 0.0,
        longest_days=max(days, default=0),
        returned=len(lateness),
        returned_late=sum(late > 0 for late in lateness),
    )


## ============================================================================
## UPDATE: returning books and editing records
## ============================================================================


def return_book(
    session: Session, borrowing_id: int, return_date: date | None = None
) -> Borrowing:
    """Set the return date on a borrowing and put the copy back on the shelf.

    Args:
        session: The open database session.
        borrowing_id: The loan to close (not the book's ID).
        return_date: When it came back. Defaults to today.

    Raises:
        ValidationError: The date is in the future or before the checkout.
        NotFoundError: The loan does not exist.
        ConflictError: The book was already returned.
    """
    borrowing = session.get(Borrowing, borrowing_id)
    if borrowing is None:
        raise NotFoundError(f"No borrowing with ID {borrowing_id}.")
    return_date = return_date or date.today()
    if return_date > date.today():
        raise ValidationError("Return date cannot be in the future.")
    if return_date < borrowing.checkout_date:
        raise ValidationError("Return date cannot be before the checkout date.")

    with transaction(session, "The return could not be recorded."):
        ## Only closes a loan that is still open, so two returns cannot both count.
        closed = execute_write(
            session,
            update(Borrowing)
            .where(Borrowing.id == borrowing_id, Borrowing.return_date.is_(None))
            .values(return_date=return_date),
        )
        if closed == 0:
            raise ConflictError("That book has already been returned.")
        ## Put the copy back on the shelf.
        session.execute(
            update(Book)
            .where(Book.id == borrowing.book_id)
            .values(available_copies=Book.available_copies + 1)
        )
    return borrowing


def update_member_email(session: Session, member_id: int, new_email: str) -> Member:
    """Change a member's email address.

    Raises:
        ValidationError: The email is not acceptable.
        NotFoundError: The member does not exist.
        ConflictError: Another member already uses that email.
    """
    member = get_member(session, member_id)
    new_email = clean_email(new_email)
    with transaction(session, f"A member with email {new_email} already exists."):
        member.email = new_email
    return member


def set_book_genres(session: Session, book_id: int, genre_names: Sequence[str]) -> Book:
    """Replace a book's genres. An empty list removes them all.

    Raises:
        ValidationError: A genre name is not acceptable.
        NotFoundError: The book does not exist.
    """
    book = get_book(session, book_id)
    names = clean_names(genre_names, "Genre", MAX_GENRE_LENGTH)
    with transaction(session, "The genres could not be saved."):
        book.genres = find_or_make_genres(session, names)
    return book


## ============================================================================
## DELETE: removing records
## ============================================================================


def clear_returned_loans(session: Session, owner: ColumnElement[bool]) -> int:
    """Delete returned loans for one owner and return how many are still active.

    Deleting first takes SQLite's write lock, so no new loan can appear between
    the count and the removal that follows in the same transaction.

    Args:
        session: The open database session.
        owner: Which loans to clear, such as Borrowing.book_id == 5.
    """
    execute_write(
        session, delete(Borrowing).where(owner, Borrowing.return_date.is_not(None))
    )
    active = select(func.count(Borrowing.id)).where(
        owner, Borrowing.return_date.is_(None)
    )
    return session.scalar(active) or 0


def remove_book(session: Session, book_id: int) -> None:
    """Delete a book and its returned history, unless a copy is still on loan.

    Raises:
        NotFoundError: The book does not exist.
        ConflictError: A copy is still on loan.
    """
    book = get_book(session, book_id)
    with transaction(session, f"'{book.title}' is still in use."):
        if clear_returned_loans(session, Borrowing.book_id == book_id):
            raise ConflictError(f"'{book.title}' is currently borrowed.")
        ## Forget the history in memory, because the rows were just deleted.
        session.expire(book, ["borrowings"])
        session.delete(book)


def remove_member(session: Session, member_id: int) -> None:
    """Delete a member and their returned history, unless they have active loans.

    Raises:
        NotFoundError: The member does not exist.
        ConflictError: The member still has books.
    """
    member = get_member(session, member_id)
    with transaction(session, f"{member.name} is still in use."):
        if clear_returned_loans(session, Borrowing.member_id == member_id):
            raise ConflictError(f"{member.name} has active borrowings.")
        ## Forget the history in memory, because the rows were just deleted.
        session.expire(member, ["borrowings"])
        session.delete(member)
