# Library Management System

A command-line app for running a small library. It tracks books, authors, members and loans in a SQLite database through SQLAlchemy 2.x models, and shows results in formatted tables with Rich.

## Setup

You need Python 3.11 or newer.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

On macOS or Linux, activate with `source .venv/bin/activate`.

If you start the app with a Python that lacks these packages, it restarts itself with `.venv`, or tells you what to install.

## Usage

```powershell
python seed.py           # load sample data into an empty database
python main.py           # start the menu
python report.py         # write and open the Word report
python seed.py --reset   # DELETE all data and load the sample data again
python seed.py --genres  # add genres to sample books that have none, keeping all data
```

The database is a file named `library.db`, created next to the code on first run. If it is empty, the app offers to load the sample data: 25 books, 25 authors, 25 members and 19 loans (6 returned, 13 still out, 8 of those overdue). Unexpected database errors are written to `library.log`.

In VS Code, press `F5` to run the app in the terminal.

Options 1 to 8 are the core menu. Options 9 to 14 cover listing all books, adding an author, updating an email, removing books or members, and printing the full report. Options 15 to 18 cover genres, statistics and pandas. Leave a required prompt blank to cancel and return to the menu. Enter several authors or genres separated by `;`.

A library made before genres existed gets the new tables the next time the program starts. Its data is kept.

## Search

Option 3 searches everything at once (title, author and genre) or just one of them. When searching everything, each word must match somewhere, so `gaiman mythology` finds *American Gods*.

## Statistics and pandas

| Option | What it does |
| --- | --- |
| 16 | Shows the five most popular books, the five most active members and overdue statistics, then saves them as a separate Word document in `reports` and opens it |
| 17 | Shows a summary DataFrame of borrowing by genre. A book with several genres counts once under each |
| 18 | Exports all borrowings to one new CSV in the `reports` folder and opens only that file. Its numbered sections are key findings, summary, overdue, on loan, returned late, returned on time, by genre, popular books and active members. Blank cells after long values let Excel show them in full. It contains member email addresses |

## Word report

Option 14 saves a Word document to the `reports` folder and opens it. It contains a summary, overdue books, the inventory grouped by availability, every member with the books they hold, all loan records, and the authors. Creating a report never changes the database. Reports contain member email addresses.

## Entity-relationship diagram

```mermaid
erDiagram
    AUTHORS ||--o{ BOOK_AUTHORS : "is credited in"
    BOOKS ||--o{ BOOK_AUTHORS : "is credited in"
    GENRES ||--o{ BOOK_GENRES : "classifies"
    BOOKS ||--o{ BOOK_GENRES : "is classified in"
    BOOKS ||--o{ BORROWINGS : "is lent in"
    MEMBERS ||--o{ BORROWINGS : "makes"

    AUTHORS {
        int id PK
        string name UK
        string bio "optional"
    }
    BOOKS {
        int id PK
        string title
        string isbn UK
        int year_published
        int available_copies "0 or more"
    }
    BOOK_AUTHORS {
        int book_id PK, FK
        int author_id PK, FK
    }
    GENRES {
        int id PK
        string name UK
    }
    BOOK_GENRES {
        int book_id PK, FK
        int genre_id PK, FK
    }
    MEMBERS {
        int id PK
        string name
        string email UK
        date membership_date
    }
    BORROWINGS {
        int id PK
        int book_id FK
        int member_id FK
        date checkout_date
        date return_date "NULL while on loan"
    }
```

- **Books and authors** are many-to-many through `book_authors`.
- **Books and genres** are many-to-many through `book_genres`. A book may have no genre.
- **Books and members** are linked by `borrowings`, which is its own model because each loan has dates.

## Library rules

| Rule | Enforced by |
| --- | --- |
| ISBN and email are unique | Unique constraints |
| No borrowing when no copies are left | Conditional update, plus a check constraint |
| A member cannot hold two copies of one book | CRUD check, plus a partial unique index |
| A book cannot be returned twice | Conditional update |
| A return cannot come before its checkout | CRUD check, plus a check constraint |
| No removing a book on loan or a member with loans | CRUD check, plus `RESTRICT` foreign keys |

A loan lasts 14 days. It is overdue from day 15 until it is returned.

Every write commits on success and rolls back on any error.

## Assumptions

- Author and genre names are unique, ignoring case, so adding a book can reuse existing ones.
- ISBNs are checked for length and characters. The check digit is not verified.
- Removing a book or member also removes its returned loan history. Authors and genres are kept.

## Files

| File | Purpose |
| --- | --- |
| `environment.py` | Finds a Python that has the packages, and sets the database location |
| `models.py` | Models, constraints, engine and session factory |
| `crud.py` | Validation, queries and transactions |
| `main.py` | Menu and startup. Shows the menu first and loads the rest behind it |
| `quick_menu.py` | The first menu, drawn without Rich so that the program starts at once |
| `actions.py` | What each menu option does |
| `ui.py` | Prompts, messages and tables |
| `report.py` | Word reports: full and statistics |
| `analysis.py` | pandas DataFrames and CSV report |
| `seed.py` | Sample data loader |
| `sample_data.json` | Sample data |
| `test_library.py` | Automated tests |

## Tests

```powershell
python -m unittest -v
```

The tests cover the models, every CRUD function and every menu option. They never touch `library.db`.

For formatting, linting and type checks:

```powershell
pip install -r requirements-dev.txt
black --check .
ruff check .
mypy
```
