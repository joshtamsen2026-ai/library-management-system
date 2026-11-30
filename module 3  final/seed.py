"""Fill the database with sample data.

Usage:
    python seed.py           seed an empty database
    python seed.py --reset   delete all existing data, then seed
    python seed.py --genres  add the sample genres to matching books, keeping all data

The sample data itself is in sample_data.json. To change it, edit that file and run
"python seed.py --reset". No code needs to change. These rules apply:
    - Each borrowing names its book by "isbn" and its member by "email".
    - Dates are "days ago". A "returned_days_ago" of null means still on loan.
    - The tests use these records, so run them after any change.
"""

import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import environment

## Must come before the imports below, which need the packages to be installed.
if __name__ == "__main__":
    environment.ensure_packages()

from sqlalchemy import Engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import crud
import models

## The sample data file, stored beside this one.
DATA_PATH = Path(__file__).resolve().parent / "sample_data.json"


def days_ago(days: int) -> date:
    """Return the date a number of days before today."""
    return date.today() - timedelta(days=days)


def is_empty(session: Session) -> bool:
    """Return True when there are no authors, books or members."""
    tables = (models.Author, models.Book, models.Member)
    return not any(
        session.scalar(select(func.count()).select_from(table)) for table in tables
    )


def read_data(data_path: Path) -> Any:
    """Return the contents of the sample data file.

    Raises:
        ValidationError: The file is missing or is not valid JSON.
    """
    try:
        return json.loads(data_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise crud.ValidationError(f"Cannot read {data_path.name}: {error}") from error


def seed_database(session: Session, data_path: Path = DATA_PATH) -> dict[str, int]:
    """Load the sample data through the CRUD layer and return row counts.

    Loan dates are stored as "days ago", so the overdue examples never go stale.

    Args:
        session: An open session on an empty database.
        data_path: The JSON file to load.

    Returns:
        How many records of each kind were loaded.

    Raises:
        ConflictError: The database already has data.
        ValidationError: The file is missing or is not valid JSON.
    """
    ## Never mix sample data with real data.
    if not is_empty(session):
        raise crud.ConflictError("The database already has data. Use --reset.")
    data = read_data(data_path)

    ## Order matters: authors and books first, loans last.
    for author in data["authors"]:
        crud.add_author(session, author["name"], author["bio"])
    ## Remember each new ID, so the loans below can find their book and member.
    book_ids = {}
    for item in data["books"]:
        book = crud.add_book(
            session,
            item["title"],
            item["isbn"],
            item["year"],
            item["copies"],
            item["authors"],
            item["genres"],
        )
        book_ids[item["isbn"]] = book.id
    member_ids = {}
    for item in data["members"]:
        member = crud.add_member(
            session, item["name"], item["email"], days_ago(item["joined_days_ago"])
        )
        member_ids[item["email"]] = member.id
    for item in data["borrowings"]:
        borrowing = crud.check_out_book(
            session,
            book_ids[item["isbn"]],
            member_ids[item["email"]],
            days_ago(item["checked_out_days_ago"]),
        )
        ## null in the JSON becomes None: the book is still out.
        if item["returned_days_ago"] is not None:
            crud.return_book(session, borrowing.id, days_ago(item["returned_days_ago"]))
    return {name: len(rows) for name, rows in data.items()}


def add_sample_genres(session: Session, data_path: Path = DATA_PATH) -> int:
    """Give the sample genres to books that have none, and return how many changed.

    This is for a library made before genres existed. Books are matched by ISBN.
    Nothing else is changed, and genres already chosen are kept.

    Raises:
        ValidationError: The file is missing or is not valid JSON.
    """
    genres = {item["isbn"]: item["genres"] for item in read_data(data_path)["books"]}
    changed = 0
    for book in crud.list_books(session):
        if book.isbn in genres and not book.genres:
            crud.set_book_genres(session, book.id, genres[book.isbn])
            changed += 1
    return changed


def reset_database(engine: Engine) -> None:
    """Drop and recreate every table. This deletes all data."""
    models.Base.metadata.drop_all(engine)
    models.init_db(engine)


def main() -> int:
    """Run the seeder from the command line.

    Returns:
        0 on success, 1 if seeding failed, or 2 if the command was not understood.
    """
    arguments = sys.argv[1:]
    ## Refuse anything unexpected, so a typing mistake cannot delete data.
    if arguments not in ([], ["--reset"], ["--genres"]):
        print("Usage: python seed.py [--reset | --genres]")
        return 2
    try:
        models.init_db()
        if "--genres" in arguments:
            with models.SessionLocal() as session:
                print(f"Added genres to {add_sample_genres(session)} books.")
            return 0
        if "--reset" in arguments:
            reset_database(models.engine)
        with models.SessionLocal() as session:
            counts = seed_database(session)
    except (crud.LibraryError, SQLAlchemyError) as error:
        print(f"Seeding failed: {error}")
        return 1
    summary = ", ".join(f"{count} {name}" for name, count in counts.items())
    print(f"Seeded {summary}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
