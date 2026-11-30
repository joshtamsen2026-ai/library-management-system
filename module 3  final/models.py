"""Database models, engine setup and session factory for the library system.

This file describes WHAT is stored. It holds no business rules; those are in
crud.py. Each class below becomes one table in library.db.

How the tables connect:
    Author  <- BookAuthor ->  Book       many-to-many
    Genre   <- BookGenre  ->  Book       many-to-many
    Book    <- Borrowing  ->  Member     one row per loan, with its dates

Where to make common changes:
    Loan length              LOAN_PERIOD_DAYS
    Maximum text lengths     the MAX_..._LENGTH settings
    Database location        DATABASE_PATH in environment.py
    A new column             add it to the class, then recreate the database

Warning: init_db() creates missing tables but never alters existing ones. After
changing a column, run "python seed.py --reset". That DELETES all current data.
"""

from datetime import date, timedelta
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Engine,
    ForeignKey,
    Index,
    String,
    create_engine,
    event,
    text,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    sessionmaker,
)

import environment

## Settings. The other files read these, so change them only here.
LOAN_PERIOD_DAYS = 14
MAX_NAME_LENGTH = 120
MAX_BIO_LENGTH = 1000
MAX_TITLE_LENGTH = 200
MAX_EMAIL_LENGTH = 254
MAX_GENRE_LENGTH = 60
## Column size only. The accepted ISBN formats are set by ISBN_PATTERN in crud.py.
MAX_ISBN_LENGTH = 13
## Set in environment.py.
DATABASE_PATH = environment.DATABASE_PATH


class Base(DeclarativeBase):
    """Base class shared by every model."""


class BookAuthor(Base):
    """Association table linking books and authors (many-to-many).

    Both columns together form the primary key, so the same author cannot be linked
    to the same book twice.
    """

    __tablename__ = "book_authors"

    ## CASCADE: deleting a book also deletes its author links.
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    ## RESTRICT: an author still linked to a book cannot be deleted.
    author_id: Mapped[int] = mapped_column(
        ForeignKey("authors.id", ondelete="RESTRICT"), primary_key=True
    )


class BookGenre(Base):
    """Association table linking books and genres (many-to-many).

    Both columns together form the primary key, so the same genre cannot be linked
    to the same book twice.
    """

    __tablename__ = "book_genres"

    ## CASCADE: deleting a book also deletes its genre links.
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    ## RESTRICT: a genre still linked to a book cannot be deleted.
    genre_id: Mapped[int] = mapped_column(
        ForeignKey("genres.id", ondelete="RESTRICT"), primary_key=True
    )


class Author(Base):
    """A person who wrote one or more books."""

    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(primary_key=True)
    ## NOCASE makes "Jane Austen" and "jane austen" count as duplicates.
    name: Mapped[str] = mapped_column(
        String(MAX_NAME_LENGTH, collation="NOCASE"), unique=True
    )
    bio: Mapped[str | None] = mapped_column(String(MAX_BIO_LENGTH))

    ## Not a column. SQLAlchemy loads the linked books when it is used.
    books: Mapped[list["Book"]] = relationship(
        secondary="book_authors", back_populates="authors", order_by="Book.title"
    )

    def __repr__(self) -> str:
        """Return a short description, for debugging."""
        return f"Author(id={self.id!r}, name={self.name!r})"


class Genre(Base):
    """A category, such as Fantasy. A book can have several, or none."""

    __tablename__ = "genres"

    id: Mapped[int] = mapped_column(primary_key=True)
    ## NOCASE makes "Fantasy" and "fantasy" count as duplicates.
    name: Mapped[str] = mapped_column(
        String(MAX_GENRE_LENGTH, collation="NOCASE"), unique=True
    )

    books: Mapped[list["Book"]] = relationship(
        secondary="book_genres", back_populates="genres", order_by="Book.title"
    )

    def __repr__(self) -> str:
        """Return a short description, for debugging."""
        return f"Genre(id={self.id!r}, name={self.name!r})"


class Book(Base):
    """A title owned by the library.

    available_copies counts only the copies on the shelf. The total owned is that
    number plus the book's active loans.
    """

    __tablename__ = "books"
    ## The database itself refuses a negative number of copies.
    __table_args__ = (
        CheckConstraint("available_copies >= 0", name="ck_books_copies_not_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ## Indexed for exact matches. A search for part of a title reads every row.
    title: Mapped[str] = mapped_column(String(MAX_TITLE_LENGTH), index=True)
    ## Text, not a number: ISBNs can start with 0 or end with X.
    isbn: Mapped[str] = mapped_column(String(MAX_ISBN_LENGTH), unique=True)
    year_published: Mapped[int]
    available_copies: Mapped[int] = mapped_column(default=1)

    authors: Mapped[list["Author"]] = relationship(
        secondary="book_authors", back_populates="books", order_by="Author.name"
    )
    genres: Mapped[list["Genre"]] = relationship(
        secondary="book_genres", back_populates="books", order_by="Genre.name"
    )
    borrowings: Mapped[list["Borrowing"]] = relationship(
        back_populates="book", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        """Return a short description, for debugging."""
        return f"Book(id={self.id!r}, title={self.title!r})"


class Member(Base):
    """A person allowed to borrow books."""

    __tablename__ = "members"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(MAX_NAME_LENGTH))
    ## Emails are unique, ignoring upper and lower case.
    email: Mapped[str] = mapped_column(
        String(MAX_EMAIL_LENGTH, collation="NOCASE"), unique=True
    )
    membership_date: Mapped[date] = mapped_column(default=date.today)

    borrowings: Mapped[list["Borrowing"]] = relationship(
        back_populates="member", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        """Return a short description, for debugging."""
        return f"Member(id={self.id!r}, name={self.name!r})"


class Borrowing(Base):
    """One loan of one book to one member. A NULL return_date means it is active.

    The foreign keys use RESTRICT, so the database itself refuses to drop a book
    or member that still has loan rows. Returned history is removed on purpose by
    the ORM cascade, after crud.py has checked that no loan is active.
    """

    __tablename__ = "borrowings"
    __table_args__ = (
        CheckConstraint(
            "return_date IS NULL OR return_date >= checkout_date",
            name="ck_borrowings_return_after_checkout",
        ),
        ## A member may borrow the same book again, but not twice at once.
        Index(
            "uq_borrowings_active_loan",
            "book_id",
            "member_id",
            unique=True,
            sqlite_where=text("return_date IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="RESTRICT"))
    member_id: Mapped[int] = mapped_column(
        ForeignKey("members.id", ondelete="RESTRICT"), index=True
    )
    checkout_date: Mapped[date] = mapped_column(default=date.today)
    ## Empty (NULL) means the book has not come back yet.
    return_date: Mapped[date | None]

    book: Mapped["Book"] = relationship(back_populates="borrowings")
    member: Mapped["Member"] = relationship(back_populates="borrowings")

    @property
    def due_date(self) -> date:
        """Return the last day the book can be returned on time."""
        return self.checkout_date + timedelta(days=LOAN_PERIOD_DAYS)

    def days_late(self, today: date) -> int:
        """Return how many days past due the loan is, or 0 if it is not late.

        Args:
            today: The date to measure against. For a returned loan, pass its return
                date to find out how late it came back.
        """
        ## max() turns negative numbers (not due yet) into 0.
        return max(0, (today - self.due_date).days)

    def __repr__(self) -> str:
        """Return a short description, for debugging."""
        return (
            f"Borrowing(id={self.id!r}, book_id={self.book_id!r}, "
            f"member_id={self.member_id!r}, return_date={self.return_date!r})"
        )


def unicode_lower(value: str | None) -> str | None:
    """Lowercase any alphabet. SQLite's built-in lower() only handles A to Z.

    Args:
        value: Text from the database, or None for an empty column.
    """
    return None if value is None else value.lower()


def make_engine(
    url: str = f"sqlite:///{DATABASE_PATH.as_posix()}", **options: Any
) -> Engine:
    """Create an engine with foreign keys on and a Unicode-aware lower().

    SQLite leaves foreign keys off unless every new connection enables them.

    Args:
        url: Where the database lives. Tests pass "sqlite://" for a temporary one.
        **options: Extra settings handed straight to SQLAlchemy.
    """
    new_engine = create_engine(url, **options)

    @event.listens_for(new_engine, "connect")
    def configure_connection(dbapi_connection: Any, _record: object) -> None:
        """Run the setup below on each new connection."""
        cursor = dbapi_connection.cursor()
        ## Without this line SQLite would ignore every ForeignKey above.
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
        ## Replaces SQLite's lower() with the version defined above.
        dbapi_connection.create_function("lower", 1, unicode_lower)

    return new_engine


## Shared by the whole program. Create a session with SessionLocal().
engine = make_engine()
SessionLocal = sessionmaker(bind=engine)


def init_db(target: Engine = engine) -> None:
    """Create any tables that do not exist yet.

    Safe to call every time the program starts: existing tables and data are kept.
    """
    Base.metadata.create_all(target)
