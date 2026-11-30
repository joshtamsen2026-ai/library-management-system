"""Command-line menu for the library system.

Run this file to start the program:
    python main.py

How a menu choice works:
    1. run() shows the menu and reads a number.
    2. perform() opens a database session.
    3. ACTIONS in actions.py finds the function for that number, and it is called.

Why it starts quickly: quick_menu.py shows the first menu using Python alone. Loader
loads everything else in the background while the user reads it. For this reason,
this file must not import ui, crud, models, actions or seed at the top.

How to add a menu option: see actions.py.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
from collections.abc import Callable
from contextlib import closing
from importlib import import_module
from typing import TYPE_CHECKING

import environment
import quick_menu

## Restarts with the right Python, or explains what to install.
if __name__ == "__main__":
    environment.ensure_packages()

## Needed only by type checkers, so not loaded when the program runs.
if TYPE_CHECKING:
    from sqlalchemy.orm import Session

## Settings.
APP_TITLE = "Library Management System"
LOG_PATH = environment.DATABASE_PATH.with_name("library.log")
## The menu number that closes the program.
EXIT_KEY = "8"
## Shown whenever the program closes.
GOODBYE = "Good Bye! And Remember Leaders Are Readers!"

## What the user sees. Each number must also be in ACTIONS in actions.py, except
## EXIT_KEY.
MENU: dict[str, dict[str, str]] = {
    "Library desk": {
        "1": "Add a book",
        "2": "Add a member",
        "3": "Search books",
        "4": "Check out a book",
        "5": "Return a book",
        "6": "View member's borrowings",
        "7": "View overdue books",
        EXIT_KEY: "Exit",
    },
    "Records and reports": {
        "9": "List all books",
        "10": "Add an author",
        "11": "Update a member's email",
        "12": "Remove a book",
        "13": "Remove a member",
        "14": "Print full report (Word)",
        "15": "Set a book's genres",
        "16": "Statistics report (Word)",
        "17": "Borrowing summary by genre",
        "18": "Export borrowings (CSV)",
    },
}


class Loader:
    """Loads the rest of the program while the first menu is on screen."""

    def __init__(self) -> None:
        """Prepare the background thread. Nothing is loaded until start()."""
        self.ready = threading.Event()
        self.problem: Exception | None = None
        ## A daemon thread never keeps the program open after Exit.
        self.thread = threading.Thread(target=self.load, daemon=True)

    def start(self) -> None:
        """Begin loading. Safe to call again."""
        if self.thread.ident is None:
            self.thread.start()

    def load(self) -> None:
        """Load what the actions need. Runs in the background thread."""
        try:
            start_logging()
            for name in ("ui", "actions"):
                import_module(name)
            import models

            models.init_db()
        ## Kept for open_session(), which raises it where the user can see it.
        except Exception as error:
            self.problem = error
            return
        finally:
            self.ready.set()
        ## Only the report and pandas options need these, so nothing waits for them.
        ## A failure here appears again, and is reported, when an option needs them.
        try:
            for name in ("report", "analysis"):
                import_module(name)
        except Exception:
            return

    def open_session(self) -> Session:
        """Return a new database session, first waiting for loading to finish.

        Raises:
            Exception: Whatever went wrong while loading.
        """
        self.start()
        self.ready.wait()
        if self.problem:
            raise self.problem
        import models

        return models.SessionLocal()


def perform(choice: str, session_factory: Callable[[], Session]) -> None:
    """Run one menu option in its own session and report any problem to the user.

    Args:
        choice: A number in ACTIONS.
        session_factory: Creates the database session.
    """
    with session_factory() as session:
        ## Already loaded by now, so these lines take no time.
        import logging

        from sqlalchemy.exc import SQLAlchemyError

        import actions
        import crud
        import ui

        action = actions.ACTIONS[choice]
        try:
            action(session)
        ## The user left a prompt blank.
        except ui.Cancelled:
            ui.warning("Cancelled.")
        ## A problem the user can fix, such as a duplicate email.
        except crud.LibraryError as error:
            ui.error(str(error))
        ## An unexpected database problem: undo it, log it and keep running.
        except SQLAlchemyError:
            session.rollback()
            logging.getLogger(__name__).exception("Database error in %s", action)
            ui.error("Database error, nothing was saved. Details are in library.log.")


def run(
    session_factory: Callable[[], Session],
    while_waiting: Callable[[], None] | None = None,
) -> None:
    """Show the menu until the user exits.

    Args:
        session_factory: Creates a new session for each action, so one failure cannot
            affect the next action.
        while_waiting: Called once the first menu is on screen. When it is given, that
            menu is the quick one, which does not need Rich.
    """
    options = {key for items in MENU.values() for key in items}
    choice = None
    if while_waiting and quick_menu.show(APP_TITLE, MENU):
        quick_menu.show_prompt("Choose an option")
        ## Only now, so that loading cannot slow down the menu or the prompt.
        while_waiting()
        choice = input().strip()
    ## Already loaded, or nearly, if the quick menu was shown.
    import ui

    while True:
        if choice is None:
            ui.show_menu(APP_TITLE, MENU)
            choice = ui.read_line("Choose an option")
        if choice == EXIT_KEY:
            ui.success(GOODBYE)
            return
        if choice in options:
            ui.hint("Leave a prompt blank to cancel.")
            perform(choice, session_factory)
        else:
            ui.error(f"Invalid option. Enter a number from 1 to {len(options)}.")
        choice = None


def has_data() -> bool:
    """Return True when the library file already holds records.

    This asks SQLite directly, which is much faster than loading SQLAlchemy. Any
    problem counts as no data, and is then found and reported by the full check.
    """
    address = f"{environment.DATABASE_PATH.as_uri()}?mode=ro"
    try:
        with closing(sqlite3.connect(address, uri=True)) as connection:
            return any(
                connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                for table in ("books", "members", "authors")
            )
    except sqlite3.Error:
        return False


def offer_sample_data(session_factory: Callable[[], Session]) -> None:
    """Offer to load the sample data when the library is empty."""
    with session_factory() as session:
        import crud
        import seed
        import ui

        if not seed.is_empty(session):
            return
        if not ui.confirm("The library is empty. Load sample data?"):
            return
        try:
            seed.seed_database(session)
        except crud.LibraryError as error:
            ui.error(str(error))
        else:
            ui.success("Sample data loaded.")


def report_database_error(error: Exception) -> bool:
    """Log and explain a database error. Return False if it is something else."""
    import logging

    from sqlalchemy.exc import SQLAlchemyError

    import ui

    if not isinstance(error, SQLAlchemyError):
        return False
    logging.getLogger(__name__).error(
        "The database could not be opened", exc_info=error
    )
    ui.error("The database could not be opened. Details are in library.log.")
    return True


def start_logging() -> None:
    """Send warnings and errors to library.log."""
    import logging

    ## delay=True creates library.log only when there is something to write.
    logging.basicConfig(
        handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8", delay=True)],
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def main() -> int:
    """Prepare the database, start the menu and return an exit code.

    Returns:
        0 if everything went well, or 1 if the database could not be opened.
    """
    quick_menu.configure_streams()
    loader = Loader()
    try:
        ## With records in place, go straight to the menu and load behind it.
        if not has_data():
            offer_sample_data(loader.open_session)
        run(loader.open_session, loader.start)
    ## Ctrl+C, or the end of the input: leave politely.
    except (EOFError, KeyboardInterrupt):
        import ui

        ui.console.print()
        ui.success(GOODBYE)
    except Exception as error:
        if not report_database_error(error):
            raise
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
