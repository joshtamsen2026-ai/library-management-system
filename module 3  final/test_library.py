"""Tests for the library system. Run with: python -m unittest -v

Each test uses its own in-memory database, so library.db is never touched.

How to run just one class or test:
    python -m unittest test_library.ReadTests
    python -m unittest test_library.ReadTests.test_search

How to add a test: pick the class that fits and add a method whose name starts with
"test_". Every test starts with the sample data from sample_data.json.
"""

import csv
import io
import os
import re
import tempfile
import unittest
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
from docx import Document
from rich.console import Console
from sqlalchemy import delete, func, inspect, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import actions
import analysis
import crud
import environment
import main
import models
import quick_menu
import report
import seed
import ui
from models import Author, Book, BookAuthor, BookGenre, Borrowing, Genre, Member

## Read once, so that every test uses the same day.
TODAY = date.today()


class DatabaseTestCase(unittest.TestCase):
    """Gives every test a fresh seeded database and an open session.

    Every test class below inherits from this one. The tests rely on the records in
    sample_data.json, so some must be updated if that file changes.
    """

    def setUp(self) -> None:
        """Create a new in-memory database. Runs before each test."""
        ## StaticPool keeps one connection, so the in-memory data is not lost.
        self.engine = models.make_engine("sqlite://", poolclass=StaticPool)
        models.init_db(self.engine)
        self.factory = sessionmaker(bind=self.engine)
        self.session = self.factory()
        seed.seed_database(self.session)

    def tearDown(self) -> None:
        """Close the database. Runs after each test."""
        self.session.close()
        self.engine.dispose()

    def book(self, title: str) -> Book:
        """Return the book with this exact title."""
        return self.session.scalars(select(Book).where(Book.title == title)).one()

    def member(self, name: str) -> Member:
        """Return the one member whose name starts with this text."""
        query = select(Member).where(Member.name.startswith(name))
        return self.session.scalars(query).one()

    def count(self, model: type[models.Base]) -> int:
        """Return how many rows a table has."""
        return self.session.scalar(select(func.count()).select_from(model)) or 0


class ModelTests(DatabaseTestCase):
    """Check the tables, their links and the database's own rules."""

    def test_tables_created(self) -> None:
        """All seven tables exist."""
        self.assertEqual(
            set(inspect(self.engine).get_table_names()),
            {
                "authors",
                "books",
                "book_authors",
                "book_genres",
                "borrowings",
                "genres",
                "members",
            },
        )

    def test_many_to_many_both_directions(self) -> None:
        """A book knows its authors and they know the book."""
        book = self.book("Good Omens")
        self.assertEqual(
            [a.name for a in book.authors], ["Neil Gaiman", "Terry Pratchett"]
        )
        for author in book.authors:
            self.assertIn(book, author.books)

    def test_one_to_many_both_directions(self) -> None:
        """A loan and its member and book know each other."""
        for loan in self.member("Alice").borrowings:
            self.assertEqual(loan.member.name, "Alice Nguyen")
            self.assertIn(loan, loan.book.borrowings)

    def test_database_rejects_negative_copies(self) -> None:
        """The copy count cannot go below zero."""
        self.book("Mort").available_copies = -1
        with self.assertRaises(IntegrityError):
            self.session.commit()

    def test_database_rejects_return_before_checkout(self) -> None:
        """A return cannot come before its checkout."""
        self.session.add(
            Borrowing(
                book=self.book("Mort"),
                member=self.member("Dev"),
                checkout_date=TODAY,
                return_date=TODAY - timedelta(days=1),
            )
        )
        with self.assertRaises(IntegrityError):
            self.session.commit()

    def test_database_rejects_second_active_loan_of_same_book(self) -> None:
        """The same loan cannot be open twice."""
        self.session.add(
            Borrowing(book=self.book("Good Omens"), member=self.member("Alice"))
        )
        with self.assertRaises(IntegrityError):
            self.session.commit()

    def test_foreign_keys_enforced(self) -> None:
        """A loan needs a real book and a real member."""
        self.session.add(Borrowing(book_id=999, member_id=999))
        with self.assertRaises(IntegrityError):
            self.session.commit()

    def test_database_blocks_delete_that_bypasses_crud(self) -> None:
        """A member with loans cannot be deleted directly."""
        statement = delete(Member).where(Member.name == "Alice Nguyen")
        with self.assertRaises(IntegrityError):
            self.session.execute(statement)


class SeedTests(DatabaseTestCase):
    """Check that the sample data loads correctly."""

    def test_meets_minimum_counts(self) -> None:
        """There is enough sample data, with loans of both kinds."""
        self.assertGreaterEqual(self.count(Book), 25)
        self.assertGreaterEqual(self.count(Author), 25)
        self.assertGreaterEqual(self.count(Member), 25)
        loans = self.session.scalars(select(Borrowing)).all()
        self.assertGreaterEqual(len(loans), 19)
        self.assertTrue(any(loan.return_date for loan in loans))
        self.assertTrue(any(loan.return_date is None for loan in loans))

    def test_refuses_to_seed_twice(self) -> None:
        """Sample data is never loaded on top of other data."""
        before = self.count(Book)
        with self.assertRaises(crud.ConflictError):
            seed.seed_database(self.session)
        self.assertEqual(self.count(Book), before)

    def test_reset_allows_reseeding(self) -> None:
        """After a reset the sample data loads again."""
        self.session.close()
        seed.reset_database(self.engine)
        self.assertTrue(seed.is_empty(self.session))
        seed.seed_database(self.session)
        self.assertEqual(self.count(Borrowing), 19)


class CreateTests(DatabaseTestCase):
    """Check adding authors, books and members."""

    def test_add_book_reuses_existing_author(self) -> None:
        """Known authors are reused, and text is tidied."""
        before = self.count(Author)
        book = crud.add_book(
            self.session,
            "  Small   Gods ",
            "978-0-06-223737-8",
            1992,
            2,
            ["terry pratchett", "Terry Pratchett", "New Person"],
        )
        self.assertEqual(book.title, "Small Gods")
        self.assertEqual(book.isbn, "9780062237378")
        self.assertEqual(len(book.authors), 2)
        self.assertEqual(self.count(Author), before + 1)

    def test_duplicate_isbn_rolls_back_new_author(self) -> None:
        """A refused book leaves no new author behind."""
        before = self.count(Author)
        with self.assertRaises(crud.ConflictError):
            crud.add_book(self.session, "X", "9780062225719", 2000, 1, ["Brand New"])
        self.assertEqual(self.count(Author), before)

    def test_add_book_validation(self) -> None:
        """Every kind of bad value is refused."""
        ## Start from a valid book and break one value at a time.
        good: list[Any] = ["T", "1234567890", 2000, 1, ["A"]]
        ## (position in the list above, bad value)
        bad_values: list[tuple[int, Any]] = [
            (0, " "),
            (0, "x" * 201),
            (0, "bell\x07"),
            (0, "lone surrogate \ud800"),
            (1, "123"),
            (1, "abcdefghij"),
            (2, 0),
            (2, TODAY.year + 2),
            (3, 0),
            (3, -1),
            (3, crud.MAX_COPIES + 1),
            (4, []),
            (4, ["  "]),
        ]
        for position, value in bad_values:
            values = list(good)
            values[position] = value
            with self.subTest(values=values), self.assertRaises(crud.ValidationError):
                crud.add_book(self.session, *values)

    def test_isbn_10_with_x(self) -> None:
        """A 10-character ISBN may end in X, in either case."""
        self.assertEqual(crud.clean_isbn("0-8044-2957-x"), "080442957X")

    def test_add_author(self) -> None:
        """A blank bio is stored as none, and duplicate names are refused."""
        author = crud.add_author(self.session, "N. K. Jemisin", "  ")
        self.assertIsNone(author.bio)
        with self.assertRaises(crud.ConflictError):
            crud.add_author(self.session, "n. k. jemisin")

    def test_add_member(self) -> None:
        """Emails are tidied, and membership starts today."""
        member = crud.add_member(self.session, "Eve", " Eve@Example.com ")
        self.assertEqual(member.email, "eve@example.com")
        self.assertEqual(member.membership_date, TODAY)

    def test_add_member_rejects_bad_input(self) -> None:
        """Bad emails and blank names are refused."""
        for email in ["", "nope", "a@b", "a b@c.com", "a@@b.com", "a@b..com"]:
            with self.subTest(email=email), self.assertRaises(crud.ValidationError):
                crud.add_member(self.session, "Eve", email)
        with self.assertRaises(crud.ValidationError):
            crud.add_member(self.session, " ", "eve@example.com")

    def test_duplicate_email_leaves_session_usable(self) -> None:
        """Work can continue after a refused member."""
        with self.assertRaises(crud.ConflictError):
            crud.add_member(self.session, "Eve", "ALICE@example.com")
        crud.add_member(self.session, "Eve", "eve@example.com")


class CheckoutAndReturnTests(DatabaseTestCase):
    """Check lending and returning books."""

    def test_checkout_then_return_restores_copies(self) -> None:
        """Lending takes a copy and returning restores it."""
        book, member = self.book("Mort"), self.member("Dev")
        loan = crud.check_out_book(self.session, book.id, member.id)
        self.assertEqual(book.available_copies, 0)
        self.assertIsNone(loan.return_date)
        self.assertEqual(loan.due_date, TODAY + timedelta(days=14))
        crud.return_book(self.session, loan.id)
        self.assertEqual(book.available_copies, 1)
        self.assertEqual(loan.return_date, TODAY)

    def test_cannot_borrow_unavailable_book(self) -> None:
        """With no copies left, nothing is lent."""
        book = self.book("The Left Hand of Darkness")
        member = self.member("Dev")
        loans = self.count(Borrowing)
        with self.assertRaisesRegex(crud.ConflictError, "No copies"):
            crud.check_out_book(self.session, book.id, member.id)
        self.assertEqual(book.available_copies, 0)
        self.assertEqual(self.count(Borrowing), loans)

    def test_cannot_hold_two_copies_of_one_book(self) -> None:
        """A member cannot hold the same book twice."""
        book = self.book("Good Omens")
        member = self.member("Alice")
        with self.assertRaisesRegex(crud.ConflictError, "already has"):
            crud.check_out_book(self.session, book.id, member.id)
        self.assertEqual(book.available_copies, 1)

    def test_can_borrow_again_after_return(self) -> None:
        """A returned book can be borrowed again."""
        crud.check_out_book(self.session, self.book("Mort").id, self.member("Ben").id)

    def test_missing_records(self) -> None:
        """Unknown books, members and loans are reported."""
        book = self.book("Mort")
        member = self.member("Dev")
        with self.assertRaises(crud.NotFoundError):
            crud.check_out_book(self.session, 999, member.id)
        with self.assertRaises(crud.NotFoundError):
            crud.check_out_book(self.session, book.id, 999)
        with self.assertRaises(crud.NotFoundError):
            crud.return_book(self.session, 999)

    def test_cannot_return_twice(self) -> None:
        """A second return is refused and adds no copy."""
        book = self.book("Mort")
        loan = crud.check_out_book(self.session, book.id, self.member("Dev").id)
        crud.return_book(self.session, loan.id)
        with self.assertRaisesRegex(crud.ConflictError, "already been returned"):
            crud.return_book(self.session, loan.id)
        self.assertEqual(book.available_copies, 1)

    def test_bad_dates(self) -> None:
        """Dates in the future or in the wrong order are refused."""
        book, member = self.book("Mort"), self.member("Dev")
        tomorrow = TODAY + timedelta(days=1)
        with self.assertRaises(crud.ValidationError):
            crud.check_out_book(self.session, book.id, member.id, tomorrow)
        loan = crud.check_out_book(self.session, book.id, member.id)
        for bad_date in (tomorrow, TODAY - timedelta(days=1)):
            with self.assertRaises(crud.ValidationError):
                crud.return_book(self.session, loan.id, bad_date)

    def test_stale_session_cannot_take_the_last_copy(self) -> None:
        """Two connections to one file: the second must not oversell the book."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shared.db"
            engine = models.make_engine(f"sqlite:///{path.as_posix()}")
            models.init_db(engine)
            factory = sessionmaker(bind=engine)
            with factory() as first, factory() as second:
                seed.seed_database(first)
                book_id = first.scalar(select(Book.id).where(Book.title == "Mort"))
                stale = second.get(Book, book_id)
                assert book_id is not None
                assert stale is not None
                self.assertEqual(stale.available_copies, 1)
                second.commit()
                crud.check_out_book(first, book_id, 3)
                with self.assertRaises(crud.ConflictError):
                    crud.check_out_book(second, book_id, 4)
            engine.dispose()


class ReadTests(DatabaseTestCase):
    """Check lists, searches and the overdue rules."""

    def titles(self, books: Sequence[Book]) -> list[str]:
        """Return just the titles of some books."""
        return [book.title for book in books]

    def test_list_books_sorted(self) -> None:
        """Books come back in title order."""
        titles = self.titles(crud.list_books(self.session))
        self.assertEqual(len(titles), 25)
        self.assertEqual(titles, sorted(titles))

    def test_sorting_ignores_case(self) -> None:
        """Lowercase names sort among the others, not last."""
        crud.add_book(self.session, "dune", "1234567890", 1965, 1, ["frank herbert"])
        crud.add_member(self.session, "aaron lowe", "aaron@example.com")
        titles = self.titles(crud.list_books(self.session))
        self.assertEqual(titles, sorted(titles, key=str.lower))
        self.assertEqual(crud.list_members(self.session)[0].name, "aaron lowe")

    def test_search_by_title(self) -> None:
        """Search ignores case, and % is not a wildcard."""
        self.assertEqual(
            self.titles(crud.search_books_by_title(self.session, "OMENS")),
            ["Good Omens"],
        )
        self.assertEqual(crud.search_books_by_title(self.session, "%"), [])

    def test_search_ignores_case_beyond_ascii(self) -> None:
        """Accented letters ignore case too."""
        crud.add_book(self.session, "École", "1234567890", 2000, 1, ["Émile Zola"])
        found = crud.search_books_by_title(self.session, "éCOLE")
        self.assertEqual(self.titles(found), ["École"])
        found = crud.find_books_by_author(self.session, "émile")
        self.assertEqual(self.titles(found), ["École"])

    def test_find_by_author(self) -> None:
        """Part of an author's name is enough."""
        self.assertEqual(
            self.titles(crud.find_books_by_author(self.session, "gaiman")),
            ["American Gods", "Good Omens"],
        )
        self.assertEqual(crud.find_books_by_author(self.session, "nobody"), [])

    def test_member_borrowings_excludes_returned(self) -> None:
        """Only books that are still out are listed."""
        loans = crud.list_member_borrowings(self.session, self.member("Alice").id)
        self.assertEqual(
            [loan.book.title for loan in loans],
            ["The Left Hand of Darkness", "Good Omens"],
        )
        with self.assertRaises(crud.NotFoundError):
            crud.list_member_borrowings(self.session, 999)

    def test_overdue_list(self) -> None:
        """Only late books are listed, oldest first."""
        self.assertEqual(
            [loan.book.title for loan in crud.list_overdue(self.session)],
            [
                "To Kill a Mockingbird",
                "The Left Hand of Darkness",
                "Brave New World",
                "Fahrenheit 451",
                "Snow Crash",
                "American Gods",
                "The Great Gatsby",
                "Frankenstein",
            ],
        )

    def test_overdue_boundary(self) -> None:
        """Day 14 is on time and day 15 is late."""
        loan = crud.check_out_book(
            self.session, self.book("Mort").id, self.member("Dev").id
        )
        day_14 = TODAY + timedelta(days=14)
        self.assertNotIn(loan, crud.list_overdue(self.session, day_14))
        self.assertIn(loan, crud.list_overdue(self.session, day_14 + timedelta(days=1)))

    def test_find_member(self) -> None:
        """Members are found by ID or by email."""
        alice = self.member("Alice")
        self.assertIs(crud.find_member(self.session, str(alice.id)), alice)
        self.assertIs(crud.find_member(self.session, "ALICE@example.com"), alice)
        for missing in ("999", "9" * 40, "nobody@example.com"):
            with self.assertRaises(crud.NotFoundError):
                crud.find_member(self.session, missing)


class UpdateAndDeleteTests(DatabaseTestCase):
    """Check editing and removing records."""

    def test_update_email(self) -> None:
        """An email can change, but not to one already in use."""
        alice = self.member("Alice")
        crud.update_member_email(self.session, alice.id, "New@Example.com")
        self.assertEqual(alice.email, "new@example.com")
        with self.assertRaises(crud.ConflictError):
            crud.update_member_email(self.session, alice.id, "ben@example.com")
        self.assertEqual(alice.email, "new@example.com")

    def test_cannot_remove_borrowed_book(self) -> None:
        """A book on loan stays."""
        book_id = self.book("Kindred").id
        with self.assertRaises(crud.ConflictError):
            crud.remove_book(self.session, book_id)
        self.assertIsNotNone(self.session.get(Book, book_id))

    def test_remove_book_clears_history_and_links_but_keeps_authors(self) -> None:
        """Only the book, its history and its links go."""
        book_id = self.book("Mort").id
        authors = self.count(Author)
        crud.remove_book(self.session, book_id)
        self.assertIsNone(self.session.get(Book, book_id))
        self.assertEqual(self.count(Author), authors)
        for column in (Borrowing.book_id, BookAuthor.book_id):
            rows = self.session.scalars(select(column).where(column == book_id))
            self.assertEqual(rows.all(), [])

    def test_cannot_remove_active_member(self) -> None:
        """A member holding books stays."""
        alice_id = self.member("Alice").id
        with self.assertRaises(crud.ConflictError):
            crud.remove_member(self.session, alice_id)
        self.assertIsNotNone(self.session.get(Member, alice_id))

    def test_remove_member_after_returning_everything(self) -> None:
        """A member with nothing on loan can go."""
        ben_id = self.member("Ben").id
        for loan in crud.list_member_borrowings(self.session, ben_id):
            crud.return_book(self.session, loan.id)
        crud.remove_member(self.session, ben_id)
        self.assertIsNone(self.session.get(Member, ben_id))

    def test_refused_removal_keeps_returned_history(self) -> None:
        """A refused removal deletes nothing at all."""
        book = self.book("Good Omens")
        member = self.member("Alice")
        loans = self.count(Borrowing)
        with self.assertRaises(crud.ConflictError):
            crud.remove_book(self.session, book.id)
        with self.assertRaises(crud.ConflictError):
            crud.remove_member(self.session, member.id)
        self.assertEqual(self.count(Borrowing), loans)

    def test_remove_with_history_already_loaded(self) -> None:
        """Removal works when history is in memory."""
        book = self.book("Mort")
        self.assertEqual(len(book.borrowings), 1)
        crud.remove_book(self.session, book.id)

    def test_loan_made_during_removal_is_not_deleted(self) -> None:
        """Check out from a second connection just before the book is removed."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shared.db"
            engine = models.make_engine(f"sqlite:///{path.as_posix()}")
            models.init_db(engine)
            factory = sessionmaker(bind=engine)
            with factory() as first, factory() as second:
                seed.seed_database(first)
                original = crud.clear_returned_loans

                def lend_then_clear(*args: Any) -> int:
                    """Lend the book from another session, then carry on as normal."""
                    crud.check_out_book(second, 2, 4)
                    return original(*args)

                with (
                    patch("crud.clear_returned_loans", lend_then_clear),
                    self.assertRaises(crud.ConflictError),
                ):
                    crud.remove_book(first, 2)
                self.assertEqual(len(crud.list_member_borrowings(second, 4)), 1)
            engine.dispose()

    def test_remove_missing(self) -> None:
        """Removing an unknown record is reported."""
        with self.assertRaises(crud.NotFoundError):
            crud.remove_book(self.session, 999)
        with self.assertRaises(crud.NotFoundError):
            crud.remove_member(self.session, 999)


class CliTests(DatabaseTestCase):
    """Drive the real menu loop with scripted answers."""

    def cli(self, *answers: str) -> str:
        """Run the menu with the answers followed by Exit, and return the output.

        The test fails if the menu asks for more or fewer answers than were given.
        """
        output = io.StringIO()
        console = Console(file=output, width=200, theme=ui.THEME, highlight=False)
        with (
            ## Replace the keyboard with the answers, and the screen with a buffer.
            patch("builtins.input", side_effect=[*answers, "8"]) as fake_input,
            patch("ui.console", console),
        ):
            main.run(self.factory)
        self.assertEqual(fake_input.call_count, len(answers) + 1)
        self.session.expire_all()
        return output.getvalue()

    def test_exit(self) -> None:
        """The exit option says goodbye."""
        self.assertIn("Good Bye! And Remember Leaders Are Readers!", self.cli())

    def test_every_menu_entry_has_an_action(self) -> None:
        """MENU and ACTIONS list the same numbers."""
        entries = {key for items in main.MENU.values() for key in items}
        self.assertEqual(entries, set(actions.ACTIONS) | {main.EXIT_KEY})

    def test_quick_menu_matches_the_usual_menu(self) -> None:
        """Both menus look the same, with and without color."""
        for color in (False, True):
            output = io.StringIO()
            console = Console(
                file=output,
                width=200,
                theme=ui.THEME,
                highlight=False,
                force_terminal=color,
                color_system="standard" if color else None,
                legacy_windows=False,
            )
            with patch("ui.console", console):
                ui.show_menu(main.APP_TITLE, main.MENU)
            lines = quick_menu.menu_lines(main.APP_TITLE, main.MENU, color)
            usual = [line.rstrip() for line in output.getvalue().splitlines()]
            if color:
                ## The codes may be split differently, so compare only the text.
                code = re.compile(r"\x1b\[[0-9;]*m")
                self.assertTrue(code.search(lines[1]))
                usual = [code.sub("", line).rstrip() for line in usual]
                lines = [code.sub("", line) for line in lines]
            self.assertEqual(lines, usual)

    def start(self, *answers: str | type[Exception]) -> str:
        """Run main() on this test's database, starting with the quick menu."""
        output = io.StringIO()
        console = Console(file=output, width=200, theme=ui.THEME, highlight=False)
        with (
            patch("builtins.input", side_effect=answers),
            patch("builtins.print") as printed,
            patch("ui.console", console),
            patch("main.has_data", return_value=True),
            patch("main.start_logging"),
            patch("models.init_db"),
            patch("models.SessionLocal", self.factory),
            patch("os.get_terminal_size", return_value=os.terminal_size((99, 9))),
        ):
            self.assertEqual(main.main(), 0)
        self.assertIn("Library desk", printed.call_args_list[0].args[0])
        return output.getvalue()

    def test_quick_start(self) -> None:
        """The first choice works, whatever it is, and the usual menu follows."""
        self.assertIn("Good Bye! And Remember Leaders Are Readers!", self.start("8"))
        output = self.start("7", "8")
        self.assertIn("Frankenstein", output)
        self.assertEqual(output.count("Library desk"), 1)
        self.assertIn("Invalid option", self.start("", "8"))
        self.assertIn(
            "Good Bye! And Remember Leaders Are Readers!", self.start(EOFError)
        )

    def test_problem_while_loading_is_reported(self) -> None:
        """A database that cannot be opened ends the program politely."""
        error = OperationalError("SELECT", {}, Exception("not a database"))
        output = io.StringIO()
        with (
            patch("ui.console", Console(file=output, width=200, theme=ui.THEME)),
            patch("main.has_data", return_value=False),
            patch("main.start_logging"),
            patch("models.init_db", side_effect=error),
            self.assertLogs("main", "ERROR"),
        ):
            self.assertEqual(main.main(), 1)
        self.assertIn("could not be opened", output.getvalue())

    def test_has_data(self) -> None:
        """Only a library with records skips the sample data question."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "new.db"
            with patch("environment.DATABASE_PATH", path):
                self.assertFalse(main.has_data())
                self.assertFalse(path.exists())
                engine = models.make_engine(f"sqlite:///{path.as_posix()}")
                models.init_db(engine)
                self.assertFalse(main.has_data())
                with sessionmaker(bind=engine)() as session:
                    crud.add_author(session, "A")
                self.assertTrue(main.has_data())
                engine.dispose()
                path.write_text("not a database", encoding="utf-8")
                self.assertFalse(main.has_data())

    def test_invalid_options(self) -> None:
        """Unknown options are refused."""
        self.assertEqual(self.cli("", "abc", "0", "19").count("Invalid option"), 4)

    def test_demo_flow(self) -> None:
        """The main steps of the demo in PRESENTATION.md work."""
        output = self.cli(
            ## One line per menu option, in the order a user would type.
            *("1", "Dune", "9780441172719", "1965", "1", "Frank Herbert", ""),
            *("4", "26", "dev@example.com"),
            *("6", "4"),
            *("5", "4", "20"),
            *("6", "4"),
        )
        self.assertIn("Book added", output)
        self.assertIn("Checked out 'Dune' to Dev Patel", output)
        self.assertIn("Current borrowings for Dev Patel", output)
        self.assertIn("Returned 'Dune'", output)
        self.assertIn("Dev Patel has no current borrowings", output)

    def test_add_book_reprompts(self) -> None:
        """Bad answers are asked for again."""
        output = self.cli(
            *(
                "1",
                "Dune",
                "bad",
                "9780441172719",
                "soon",
                "1965",
                "-1",
                "1",
                "A; B",
                "Epic; SF;",
            )
        )
        self.assertIn("ISBN must have", output)
        self.assertEqual(output.count("whole number"), 2)
        self.assertEqual(len(self.book("Dune").authors), 2)
        self.assertEqual([g.name for g in self.book("Dune").genres], ["Epic", "SF"])

    def test_add_book_rejections(self) -> None:
        """Each refusal explains itself."""
        self.assertIn(
            "already exists", self.cli("1", "X", "9780062225719", "2000", "1", "A", "")
        )
        self.assertIn(
            "Year must", self.cli("1", "X", "1234567890", "9999", "1", "A", "")
        )
        self.assertIn(
            "at least one author",
            self.cli("1", "X", "1234567890", "2000", "1", ";", ""),
        )

    def test_add_member(self) -> None:
        """A bad email is asked for again, and a duplicate is refused."""
        output = self.cli("2", "Eve", "bad", "eve@example.com")
        self.assertIn("Email must look", output)
        self.assertIn("Member added", output)
        self.assertIn("already exists", self.cli("2", "Eve", "eve@example.com"))

    def test_search(self) -> None:
        """Search works by title, author, genre and all three together."""
        self.assertIn("Good Omens", self.cli("3", "z", "t", "omens"))
        self.assertIn("Kindred", self.cli("3", "a", "butler"))
        self.assertIn("Dracula", self.cli("3", "genre", "horror"))
        self.assertIn("American Gods", self.cli("3", "e", "gaiman mythology"))
        self.assertIn("No books found", self.cli("3", "t", "zzz"))

    def test_checkout_errors(self) -> None:
        """Each refused checkout explains itself."""
        self.assertIn("No copies", self.cli("4", "4", "4"))
        self.assertIn("already has", self.cli("4", "1", "1"))
        self.assertIn("No book with ID", self.cli("4", "999"))
        self.assertIn("No member matches", self.cli("4", "1", "nobody"))

    def test_return_errors(self) -> None:
        """Only the member's own loans can be returned."""
        self.assertIn("no books to return", self.cli("5", "4"))
        self.assertIn("no active borrowing 6", self.cli("5", "1", "6"))

    def test_view_overdue(self) -> None:
        """Days late are shown."""
        output = self.cli("7")
        self.assertIn("16 days", output)
        self.assertIn("6 days", output)
        self.assertIn("OVERDUE", self.cli("6", "1"))

    def test_text_that_looks_like_markup_is_shown_as_typed(self) -> None:
        """Text in brackets is not formatting."""
        output = self.cli(
            "1", "[red]Boo[/]", "1234567890", "2000", "1", "[bold]", "[dim]"
        )
        self.assertIn("[red]Boo[/]", output)
        self.assertIn("[bold]", output)
        self.assertIn("[dim]", output)

    def test_unprintable_member_lookup(self) -> None:
        """Unprintable text is refused politely."""
        self.assertIn("Enter a member ID", self.cli("6", "bad\ud800"))

    def test_no_overdue(self) -> None:
        """An empty overdue list has its own message."""
        overdue = crud.list_overdue(self.session)
        self.assertEqual(len(overdue), 8)
        for member_id, loan_id in [(loan.member_id, loan.id) for loan in overdue]:
            self.cli("5", str(member_id), str(loan_id))
        self.assertIn("No overdue books", self.cli("7"))

    def test_more_options(self) -> None:
        """Options 9 to 11 work."""
        self.assertIn("Mort", self.cli("9"))
        self.assertIn("Author added", self.cli("10", "New Author", ""))
        self.assertIn("is now a@b.co", self.cli("11", "1", "a@b.co"))
        self.assertIn("already exists", self.cli("11", "1", "ben@example.com"))

    def test_remove_book(self) -> None:
        """Removal asks first and obeys the answer."""
        self.assertIn("currently borrowed", self.cli("12", "6", "y"))
        self.assertIn("Cancelled", self.cli("12", "2", "n"))
        self.assertIsNotNone(self.book("Mort"))
        self.assertIn("Removed 'Mort'", self.cli("12", "2", "y"))
        self.assertEqual(crud.search_books_by_title(self.session, "Mort"), [])

    def test_remove_member(self) -> None:
        """Only a member without loans can be removed."""
        self.assertIn("has active borrowings", self.cli("13", "1", "y"))
        self.assertIn("Removed Dev Patel", self.cli("13", "4", "y"))

    def test_blank_cancels_every_prompting_option(self) -> None:
        """A blank answer always cancels."""
        for option in ("1", "2", "3", "4", "5", "6", "10", "11", "12", "13", "15"):
            with self.subTest(option=option):
                self.assertIn("Cancelled", self.cli(option, ""))

    def test_empty_database(self) -> None:
        """Every option copes with an empty library."""
        self.session.close()
        seed.reset_database(self.engine)
        self.assertEqual(self.cli("4", "12").count("no books yet"), 2)
        self.assertEqual(self.cli("5", "6", "11", "13").count("no members yet"), 4)
        self.assertIn("No books found", self.cli("9"))
        self.assertEqual(self.cli("17").count("nothing to show yet"), 1)

    def test_set_genres(self) -> None:
        """Genres are replaced, and ; alone removes them."""
        self.assertIn("Now: Fantasy; Humor", self.cli("15", "2", "comedy; Comedy"))
        self.assertEqual([g.name for g in self.book("Mort").genres], ["comedy"])
        self.cli("15", "2", ";")
        self.assertEqual(self.book("Mort").genres, [])

    def test_statistics(self) -> None:
        """All three parts are shown, and their own document is opened."""
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("report.REPORTS_FOLDER", Path(folder)),
            patch("report.open_report", return_value=True) as opened,
        ):
            output = self.cli("16")
            path = opened.call_args.args[0]
            self.assertTrue(path.name.startswith("library_statistics_"))
            self.assertEqual(len(Document(str(path)).tables), 3)
        opened.assert_called_once()
        for text in ("Good Omens", "Alice Nguyen", "8 (62%)", "10.5", "1 of 6"):
            self.assertIn(text, output)

    def test_summary(self) -> None:
        """The summary names the genres."""
        self.assertIn("Science Fiction", self.cli("17"))

    def test_export(self) -> None:
        """Each export opens its own file, and a failed save opens nothing."""
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("report.open_report", return_value=True) as opened,
        ):
            with patch("analysis.EXPORTS_FOLDER", Path(folder) / "new"):
                output = self.cli("18", "18")
            self.assertEqual(output.count("Exported 19 borrowings"), 2)
            paths = {call.args[0] for call in opened.call_args_list}
            self.assertEqual(opened.call_count, 2)
            self.assertEqual(len(paths), 2)
            ## Only the two CSV files are made, so no Word document can open.
            self.assertEqual(set((Path(folder) / "new").iterdir()), paths)
            for path in paths:
                self.assertEqual(path.suffix, ".csv")
                self.assertTrue(path.is_file())
            opened.reset_mock()
            blocker = Path(folder) / "file"
            blocker.write_text("x", encoding="utf-8")
            with patch("analysis.EXPORTS_FOLDER", blocker):
                self.assertIn("could not be saved", self.cli("18"))
            opened.assert_not_called()

    def test_export_open_failure_is_reported(self) -> None:
        """An export that cannot be opened is still saved."""
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("analysis.EXPORTS_FOLDER", Path(folder)),
            patch("report.open_report", return_value=False),
        ):
            output = self.cli("18")
            self.assertEqual(len(list(Path(folder).glob("*.csv"))), 1)
        self.assertIn("could not be opened automatically", output)

    def test_database_error_does_not_crash_menu(self) -> None:
        """A database error is logged and the menu goes on."""
        error = OperationalError("SELECT", {}, Exception("database is locked"))
        with (
            patch("crud.list_books", side_effect=error),
            self.assertLogs("main", "ERROR"),
        ):
            output = self.cli("9")
        self.assertIn("Database error", output)
        self.assertIn("Good Bye! And Remember Leaders Are Readers!", output)


class GenreTests(DatabaseTestCase):
    """Check genres, the combined search and the upgrade of older libraries."""

    def search(self, text: str) -> list[str]:
        """Return the titles found by the combined search."""
        return [book.title for book in crud.search_books(self.session, text)]

    def test_many_to_many_both_directions(self) -> None:
        """A book knows its genres and they know the book."""
        book = self.book("Dracula")
        self.assertEqual(
            [genre.name for genre in book.genres], ["Classic", "Gothic", "Horror"]
        )
        for genre in book.genres:
            self.assertIn(book, genre.books)

    def test_existing_genre_is_reused(self) -> None:
        """Genres ignore case and extra spaces."""
        before = self.count(Genre)
        crud.set_book_genres(
            self.session, self.book("Kindred").id, [" FANTASY ", "fantasy", "New"]
        )
        self.assertEqual(
            [genre.name for genre in self.book("Kindred").genres], ["Fantasy", "New"]
        )
        self.assertEqual(self.count(Genre), before + 1)

    def test_bad_input(self) -> None:
        """Bad names and missing books are refused."""
        for name in (" ", "x" * 61, "bell\x07"):
            with self.subTest(name=name), self.assertRaises(crud.ValidationError):
                crud.set_book_genres(self.session, 1, [name])
        with self.assertRaises(crud.NotFoundError):
            crud.set_book_genres(self.session, 999, ["Fantasy"])

    def test_refused_book_leaves_no_genre(self) -> None:
        """A refused book leaves no new genre behind."""
        before = self.count(Genre)
        with self.assertRaises(crud.ConflictError):
            crud.add_book(
                self.session, "X", "9780062225719", 2000, 1, ["A"], ["Brand New"]
            )
        self.assertEqual(self.count(Genre), before)

    def test_removing_a_book_keeps_its_genres(self) -> None:
        """Only the links are deleted."""
        genres, links = self.count(Genre), self.count(BookGenre)
        crud.remove_book(self.session, self.book("Dracula").id)
        self.assertEqual(self.count(Genre), genres)
        self.assertEqual(self.count(BookGenre), links - 3)

    def test_search_covers_title_author_and_genre(self) -> None:
        """One search looks in all three places, without repeats."""
        self.assertEqual(self.search("OMENS"), ["Good Omens"])
        self.assertEqual(self.search("butler"), ["Kindred"])
        self.assertEqual(self.search("cyberpunk"), ["Snow Crash"])
        ## Matches the genre Gothic three times and the title of none.
        self.assertEqual(
            self.search("gothic"), ["Dracula", "Frankenstein", "Jane Eyre"]
        )
        ## Both authors of one book match, but it is listed once.
        self.assertEqual(self.search("i difference"), ["The Difference Engine"])

    def test_search_needs_every_word(self) -> None:
        """Words may match in different places, but all must match."""
        self.assertEqual(self.search("gaiman mythology"), ["American Gods"])
        self.assertEqual(self.search("gaiman cyberpunk"), [])
        self.assertEqual(self.search("%"), [])
        with self.assertRaises(crud.ValidationError):
            self.search("  ")

    def test_older_library_can_be_upgraded(self) -> None:
        """Missing genre tables are added, and no data is lost."""
        self.session.close()
        for model in (BookGenre, Genre):
            models.Base.metadata.tables[model.__tablename__].drop(self.engine)
        models.init_db(self.engine)
        self.assertEqual(self.count(Borrowing), 19)
        crud.set_book_genres(self.session, self.book("Mort").id, ["Mine"])
        self.assertEqual(seed.add_sample_genres(self.session), 24)
        self.assertEqual([g.name for g in self.book("Mort").genres], ["Mine"])
        self.assertEqual(seed.add_sample_genres(self.session), 0)


class StatisticsTests(DatabaseTestCase):
    """Check the statistics and the pandas DataFrames."""

    def test_popular_books(self) -> None:
        """Loans are counted, and ties are in title order."""
        books = crud.most_popular_books(self.session, limit=3)
        self.assertEqual(
            [(book.title, loans) for book, loans in books],
            [("Good Omens", 2), ("A Wizard of Earthsea", 1), ("American Gods", 1)],
        )

    def test_active_members(self) -> None:
        """Loans are counted, and ties are in name order."""
        members = crud.most_active_members(self.session, limit=4)
        self.assertEqual(
            [(member.name.split()[0], loans) for member, loans in members],
            [("Alice", 3), ("Ben", 2), ("Chloe", 2), ("Emma", 2)],
        )

    def test_overdue_statistics(self) -> None:
        """The figures match the sample data."""
        stats = crud.overdue_statistics(self.session)
        self.assertEqual(stats, crud.OverdueStats(13, 8, 8, 10.5, 21, 6, 1))
        self.assertAlmostEqual(stats.overdue_rate, 8 / 13)

    def test_history_agrees_with_the_overdue_list(self) -> None:
        """The DataFrame and the overdue list use the same rule, on any day."""
        for days in (0, 13, 14, 15):
            today = TODAY + timedelta(days=days)
            history = analysis.borrowing_history(self.session, today)
            late = history.loc[history["status"] == "Overdue", "borrowing_id"]
            self.assertEqual(
                late.tolist(),
                [loan.id for loan in crud.list_overdue(self.session, today)],
            )

    def test_history_rows(self) -> None:
        """Each loan is one row, with real dates."""
        history = analysis.borrowing_history(self.session)
        self.assertEqual(list(history.columns), analysis.HISTORY_COLUMNS)
        self.assertEqual(len(history), 19)
        self.assertEqual(int(history["return_date"].isna().sum()), 13)
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(history["due_date"]))

    def test_genre_summary(self) -> None:
        """Loans count under every genre of the book."""
        crud.set_book_genres(self.session, self.book("Beloved").id, [])
        history = analysis.borrowing_history(self.session)
        summary = analysis.genre_summary(history).set_index("genre")
        self.assertEqual(list(summary.loc["Fantasy"]), [6, 4, 2, 1, round(79 / 6, 1)])
        self.assertEqual(summary.loc["Science Fiction", "overdue"], 5)
        self.assertEqual(summary.loc[analysis.NO_GENRE, "loans"], 1)

    def export(self) -> list[list[str]]:
        """Export the CSV and return its lines without the blank filler cells."""
        with tempfile.TemporaryDirectory() as folder:
            path, _ = analysis.export_history(self.session, Path(folder))
            self.assertEqual(list(Path(folder).iterdir()), [path])
            with path.open(encoding="utf-8-sig", newline="") as file:
                return [[cell for cell in line if cell] for line in csv.reader(file)]

    def test_csv_sections(self) -> None:
        """Every loan is in the section for its status, and nowhere else."""
        crud.check_out_book(
            self.session, self.book("Jane Eyre").id, self.member("Dev").id
        )
        lines = self.export()
        found: dict[str, list[str]] = {}
        section = ""
        for line in lines:
            if len(line) == 1 and line[0][0].isdigit():
                section = line[0].split(". ")[1].split(" (")[0]
            elif line and line[0].startswith("#"):
                self.assertEqual(len(line), len(analysis.LOAN_HEADINGS))
                found.setdefault(section, []).append(line[0])
        history = analysis.borrowing_history(self.session)
        for status, rows in history.groupby("status"):
            ids = [f"#{loan_id}" for loan_id in rows["borrowing_id"]]
            self.assertCountEqual(found.pop(str(status).upper()), ids)
        self.assertEqual(found, {})
        self.assertIn(["Total borrowings", "20"], lines)
        jane = next(line for line in lines if line[:2] == ["#20", "Jane Eyre"])
        self.assertIn("Charlotte Brontë", jane)
        self.assertIn(analysis.show_date(TODAY), jane)
        self.assertIn("Due in 14 days", jane)

    def test_csv_cells_are_safe_for_excel(self) -> None:
        """A name that looks like a formula is written as text."""
        self.member("Alice").name = "=1+1"
        self.session.commit()
        cells = [cell for line in self.export() for cell in line]
        self.assertIn("'=1+1", cells)
        self.assertFalse([cell for cell in cells if cell.startswith("=")])

    def test_csv_of_empty_library(self) -> None:
        """Sections with nothing to show say so."""
        self.session.close()
        seed.reset_database(self.engine)
        self.assertEqual(self.export().count(["None"]), 8)

    def test_empty_library(self) -> None:
        """Everything copes with no loans."""
        self.session.close()
        seed.reset_database(self.engine)
        self.assertEqual(crud.most_popular_books(self.session), [])
        self.assertEqual(crud.most_active_members(self.session), [])
        self.assertEqual(crud.overdue_statistics(self.session).overdue_rate, 0)
        history = analysis.borrowing_history(self.session)
        self.assertEqual(list(history.columns), analysis.HISTORY_COLUMNS)
        self.assertTrue(analysis.genre_summary(history).empty)


class ReportTests(DatabaseTestCase):
    """Check the Word report. Word itself is never opened."""

    def tables(self, *headings: str) -> list[list[list[str]]]:
        """Return the body rows of every table with these headings."""
        document = report.build_report(self.session, datetime.now())
        found = [
            [[cell.text for cell in row.cells] for row in table.rows]
            for table in document.tables
        ]
        return [rows[1:] for rows in found if rows[0] == list(headings)]

    def run_menu(self, *answers: str) -> str:
        """Run the menu with the answers followed by Exit, and return the output."""
        output = io.StringIO()
        console = Console(file=output, width=400, theme=ui.THEME, highlight=False)
        with (
            patch("builtins.input", side_effect=[*answers, "8"]),
            patch("ui.console", console),
        ):
            main.run(self.factory)
        self.session.expire_all()
        return output.getvalue()

    def test_overdue_names_member_and_book(self) -> None:
        """The report names who has which late book."""
        headings = ("Member", "Overdue book", "Checked out", "Due", "Days late")
        (rows,) = self.tables(*headings)
        self.assertEqual(
            [row[4] for row in rows], ["21", "16", "14", "10", "8", "6", "5", "4"]
        )
        self.assertIn("Pablo Herrera", rows[0][0])
        self.assertIn("To Kill a Mockingbird", rows[0][1])
        self.assertIn("Alice Nguyen", rows[1][0])

    def test_every_member_and_their_books(self) -> None:
        """Every member appears with their current books."""
        headings = ("ID", "Member", "Member since", "Checked out now", "Overdue")
        (rows,) = self.tables(*headings)
        self.assertEqual(len(rows), self.count(Member))
        held = {row[1].split("\n")[0]: (row[3], row[4]) for row in rows}
        self.assertEqual(
            held["Alice Nguyen"], ("The Left Hand of Darkness\nGood Omens", "1")
        )
        self.assertEqual(held["Dev Patel"], ("None", "0"))

    def test_inventory_totals(self) -> None:
        """The totals match the database."""
        (rows,) = self.tables("Group", "Titles", "Owned", "On loan", "On shelf")
        shelf = self.session.scalar(select(func.sum(Book.available_copies))) or 0
        self.assertEqual(rows[-1], ["Total", "25", str(shelf + 13), "13", str(shelf)])

    def test_every_book_is_listed_once(self) -> None:
        """No book is missing or repeated."""
        groups = self.tables(
            "ID", "Title", "Author(s)", "Year", "ISBN", "Owned", "Out", "Shelf"
        )
        ids = [row[0] for rows in groups for row in rows]
        self.assertEqual(len(ids), 25)
        self.assertEqual(len(set(ids)), 25)

    def test_loan_records(self) -> None:
        """Current and returned loans are all listed."""
        headings = ["Loan", "Book", "Member", "Checked out", "Due", "Status"]
        (current,) = self.tables(*headings)
        headings[4] = "Returned"
        (returned,) = self.tables(*headings)
        self.assertEqual((len(current), len(returned)), (13, 6))
        self.assertEqual([row[5] for row in returned].count("Returned late"), 1)

    def test_status_boundaries_match_overdue_list(self) -> None:
        """The report and the menu agree on what is late."""
        book, member = self.book("Mort"), self.member("Dev")
        loan = crud.check_out_book(self.session, book.id, member.id)
        day_14, day_15 = (TODAY + timedelta(days=days) for days in (14, 15))
        self.assertEqual(report.collect(self.session, day_14).status(loan), "Due soon")
        data = report.collect(self.session, day_15)
        self.assertEqual(data.status(loan), "Overdue")
        self.assertEqual(
            list(data.overdue), list(crud.list_overdue(self.session, day_15))
        )

    def test_empty_library(self) -> None:
        """The report works with no data."""
        self.session.close()
        seed.reset_database(self.engine)
        document = report.build_report(self.session, datetime.now())
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        for message in ("No books are overdue", "no books yet", "no members yet"):
            self.assertIn(message, text)

    def test_statistics_document(self) -> None:
        """The statistics document holds the same figures as crud."""
        document = report.build_statistics_report(self.session, datetime.now())
        books, members, overdue = (
            [tuple(cell.text for cell in row.cells) for row in table.rows[1:]]
            for table in document.tables
        )
        header = document.sections[0].header.paragraphs[0].text
        self.assertTrue(header.startswith("Library Statistics	"))
        self.assertEqual(books[0], ("1", "Good Omens", "2"))
        self.assertEqual(members[0], ("1", "Alice Nguyen", "3"))
        self.assertEqual(overdue, crud.overdue_statistics(self.session).rows())

    def test_statistics_document_for_empty_library(self) -> None:
        """The statistics document works with no data."""
        self.session.close()
        seed.reset_database(self.engine)
        document = report.build_statistics_report(self.session, datetime.now())
        text = [paragraph.text for paragraph in document.paragraphs]
        self.assertEqual(text.count("No books have been borrowed yet."), 2)
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("report.REPORTS_FOLDER", Path(folder)),
            patch("report.open_report", return_value=False),
        ):
            output = self.run_menu("16")
        self.assertEqual(output.count("nothing to show yet"), 2)
        self.assertIn("could not be opened automatically", output)

    def test_option_14_saves_and_opens_a_new_file_each_time(self) -> None:
        """Reports never overwrite each other."""
        loans = self.count(Borrowing)
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("report.REPORTS_FOLDER", Path(folder) / "reports"),
            patch("report.open_report", return_value=True) as opened,
        ):
            output = self.run_menu("14", "14")
            self.assertEqual(output.count("Report saved"), 2)
            paths = {call.args[0] for call in opened.call_args_list}
            self.assertEqual(len(paths), 2)
            for path in paths:
                self.assertTrue(Document(str(path)).tables)
        self.assertEqual(self.count(Borrowing), loans)

    def test_save_failure_is_reported(self) -> None:
        """A failed save is explained."""
        with tempfile.TemporaryDirectory() as folder:
            blocker = Path(folder) / "file"
            blocker.write_text("x", encoding="utf-8")
            with patch("report.REPORTS_FOLDER", blocker):
                self.assertIn("could not be saved", self.run_menu("14"))

    def test_open_failure_is_reported(self) -> None:
        """A report that cannot be opened is still saved."""
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("report.REPORTS_FOLDER", Path(folder)),
            patch("report.open_report", return_value=False),
        ):
            output = self.run_menu("14")
        self.assertIn("Report saved", output)
        self.assertIn("could not be opened automatically", output)


class EnvironmentTests(unittest.TestCase):
    """Check what happens when packages are missing."""

    def ensure(self, venv_exists: bool, prefix: str = "elsewhere") -> str | int | None:
        """Run ensure_packages() with Rich missing and return the exit code."""
        with (
            patch("environment.missing_packages", return_value=["rich"]),
            patch("pathlib.Path.is_file", return_value=venv_exists),
            patch("sys.prefix", prefix),
            self.assertRaises(SystemExit) as stopped,
        ):
            environment.ensure_packages()
        return stopped.exception.code

    def test_nothing_happens_when_packages_exist(self) -> None:
        """A working Python is left alone."""
        with patch("environment.restart_with") as restart:
            environment.ensure_packages()
        restart.assert_not_called()

    def test_required_packages_match_requirements(self) -> None:
        """Every package in requirements.txt is checked for."""
        path = environment.PROJECT_FOLDER / "requirements.txt"
        names = path.read_text(encoding="utf-8").split()
        self.assertEqual(len(names), len(environment.REQUIRED_PACKAGES))

    def test_restarts_with_venv(self) -> None:
        """The new program's exit code is passed on."""
        with patch("environment.restart_with", return_value=7) as restart:
            self.assertEqual(self.ensure(venv_exists=True), 7)
        restart.assert_called_once_with(environment.venv_python())

    def test_explains_when_there_is_no_venv(self) -> None:
        """Without .venv, the message says what to install."""
        with patch("environment.restart_with") as restart:
            self.assertIn("rich", str(self.ensure(venv_exists=False)))
        restart.assert_not_called()

    def test_never_restarts_from_inside_venv(self) -> None:
        """An incomplete .venv must not restart forever."""
        with patch("environment.restart_with") as restart:
            message = self.ensure(True, str(environment.VENV_FOLDER))
        self.assertIn("pip install", str(message))
        restart.assert_not_called()

    def test_explains_when_venv_cannot_start(self) -> None:
        """A broken .venv leads to the message, not a crash."""
        with (
            patch("environment.restart_with", side_effect=OSError("broken")),
            patch("builtins.print"),
        ):
            self.assertIn("pip install", str(self.ensure(venv_exists=True)))


class StartupTests(DatabaseTestCase):
    """Cover what happens before the menu appears."""

    def offer(self, *answers: str) -> int:
        """Run the startup question and return how many times it was asked."""
        console = Console(file=io.StringIO(), theme=ui.THEME)
        with (
            patch("builtins.input", side_effect=answers) as fake_input,
            patch("ui.console", console),
        ):
            main.offer_sample_data(self.factory)
        return fake_input.call_count

    def test_no_offer_when_library_has_data(self) -> None:
        """Sample data is offered only when empty."""
        self.assertEqual(self.offer(), 0)

    def test_offer_accepted_or_declined(self) -> None:
        """The answer is obeyed."""
        self.session.close()
        seed.reset_database(self.engine)
        self.offer("n")
        self.assertEqual(self.count(Book), 0)
        self.offer("y")
        self.assertEqual(self.count(Book), 25)

    def test_unreadable_sample_data(self) -> None:
        """A missing or broken file is reported."""
        self.session.close()
        seed.reset_database(self.engine)
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "bad.json"
            with self.assertRaises(crud.ValidationError):
                seed.seed_database(self.session, bad)
            bad.write_text("{", encoding="utf-8")
            with self.assertRaises(crud.ValidationError):
                seed.seed_database(self.session, bad)


if __name__ == "__main__":
    unittest.main()
