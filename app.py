"""
=============================================================
  SplitEasy — Backend (app.py)
  Stack: Python Flask + SQLite (no Node, no external APIs)
=============================================================
  HOW IT WORKS:
  - Flask serves the HTML page AND handles all data via routes
  - SQLite stores all data in a single file: spliteasy.db
  - Every form action POSTs to a Flask route, which updates
    the database and redirects back (standard POST-redirect-GET)
  - The "settle debts" algorithm uses a greedy min-transactions
    approach: it repeatedly matches the biggest creditor with
    the biggest debtor until all balances are zero.
=============================================================
"""

from flask import Flask, render_template, request, redirect, url_for, flash
import sqlite3, os

app = Flask(__name__)   # Flask looks for templates in a "templates/" folder by default
app.secret_key = "spliteasy-secret-key-change-in-prod"

DB_PATH = os.path.join(os.path.dirname(__file__), "spliteasy.db")

# ─────────────────────────────────────────────
#  DATABASE HELPERS
# ─────────────────────────────────────────────

def get_db():
    """Open a connection to the SQLite database."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row   # lets us access columns by name
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    """Create tables if they don't exist yet."""
    with get_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS groups (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                name    TEXT NOT NULL,
                created TEXT DEFAULT (date('now'))
            );

            CREATE TABLE IF NOT EXISTS members (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
                name     TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS expenses (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id    INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
                description TEXT NOT NULL,
                amount      REAL NOT NULL,
                paid_by     INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                created     TEXT DEFAULT (date('now'))
            );

            -- who shares this expense (many-to-many)
            CREATE TABLE IF NOT EXISTS expense_splits (
                expense_id INTEGER NOT NULL REFERENCES expenses(id) ON DELETE CASCADE,
                member_id  INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                PRIMARY KEY (expense_id, member_id)
            );
        """)

# ─────────────────────────────────────────────
#  DEBT-SETTLEMENT ALGORITHM
# ─────────────────────────────────────────────

def compute_settlements(group_id):
    """
    Returns a list of simplified transactions: who pays whom and how much.

    Steps:
    1. For each expense, the payer is owed (amount / # of splitters) from
       every other person sharing the expense.
    2. Sum up net balance for each member (positive = owed money, negative = owes money).
    3. Use a greedy algorithm: always pair the person who owes the most with
       the person who is owed the most. This minimises the number of transactions.
    """
    with get_db() as db:
        members = db.execute(
            "SELECT id, name FROM members WHERE group_id = ?", (group_id,)
        ).fetchall()

        if not members:
            return [], {}

        # net_balance[member_id] = how much they are net owed (+) or owe (-)
        net = {m["id"]: 0.0 for m in members}
        name_of = {m["id"]: m["name"] for m in members}

        expenses = db.execute(
            "SELECT * FROM expenses WHERE group_id = ?", (group_id,)
        ).fetchall()

        for exp in expenses:
            splits = db.execute(
                "SELECT member_id FROM expense_splits WHERE expense_id = ?",
                (exp["id"],)
            ).fetchall()
            if not splits:
                continue
            share = exp["amount"] / len(splits)
            # payer gets credited the full amount
            net[exp["paid_by"]] += exp["amount"]
            # every sharer (including payer) is debited their share
            for s in splits:
                net[s["member_id"]] -= share

        # Build sorted lists of creditors (positive) and debtors (negative)
        creditors = sorted(
            [(uid, bal) for uid, bal in net.items() if bal > 0.005],
            key=lambda x: -x[1]
        )
        debtors = sorted(
            [(uid, -bal) for uid, bal in net.items() if bal < -0.005],
            key=lambda x: -x[1]
        )

        transactions = []
        # Convert to mutable lists
        cred = list(creditors)
        debt = list(debtors)

        while cred and debt:
            c_id, c_amt = cred[0]
            d_id, d_amt = debt[0]
            pay = round(min(c_amt, d_amt), 2)
            transactions.append({
                "from_name": name_of[d_id],
                "to_name":   name_of[c_id],
                "amount":    pay
            })
            c_amt -= pay
            d_amt -= pay
            cred[0] = (c_id, c_amt)
            debt[0] = (d_id, d_amt)
            if c_amt < 0.005:
                cred.pop(0)
            if d_amt < 0.005:
                debt.pop(0)

        # Per-person summary: total paid, total owed, net
        summary = {}
        for m in members:
            mid = m["id"]
            total_paid  = sum(e["amount"] for e in expenses if e["paid_by"] == mid)
            total_share = 0.0
            for exp in expenses:
                splits = db.execute(
                    "SELECT member_id FROM expense_splits WHERE expense_id = ?",
                    (exp["id"],)
                ).fetchall()
                split_ids = [s["member_id"] for s in splits]
                if mid in split_ids:
                    total_share += exp["amount"] / len(split_ids)
            summary[mid] = {
                "name":        name_of[mid],
                "total_paid":  round(total_paid, 2),
                "total_share": round(total_share, 2),
                "net":         round(net[mid], 2)
            }

        return transactions, summary


# ─────────────────────────────────────────────
#  ROUTES
# ─────────────────────────────────────────────

@app.route("/")
def index():
    """Home page — lists all groups."""
    with get_db() as db:
        groups = db.execute("""
            SELECT g.id, g.name, g.created,
                   COUNT(DISTINCT m.id) AS member_count,
                   COALESCE(SUM(e.amount), 0) AS total_spent
            FROM groups g
            LEFT JOIN members m ON m.group_id = g.id
            LEFT JOIN expenses e ON e.group_id = g.id
            GROUP BY g.id
            ORDER BY g.id DESC
        """).fetchall()
    return render_template("index.html", groups=groups)


@app.route("/group/new", methods=["POST"])
def new_group():
    """Create a new group."""
    name = request.form.get("name", "").strip()
    if not name:
        flash("Group name cannot be empty.", "error")
        return redirect(url_for("index"))
    with get_db() as db:
        cur = db.execute("INSERT INTO groups (name) VALUES (?)", (name,))
        db.commit()
        gid = cur.lastrowid
    return redirect(url_for("group_detail", group_id=gid))


@app.route("/group/<int:group_id>")
def group_detail(group_id):
    """Main group page — shows members, expenses, settlements."""
    with get_db() as db:
        group = db.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
        if not group:
            flash("Group not found.", "error")
            return redirect(url_for("index"))

        members = db.execute(
            "SELECT * FROM members WHERE group_id = ? ORDER BY id", (group_id,)
        ).fetchall()

        expenses = db.execute("""
            SELECT e.*, m.name AS paid_by_name
            FROM expenses e
            JOIN members m ON m.id = e.paid_by
            WHERE e.group_id = ?
            ORDER BY e.id DESC
        """, (group_id,)).fetchall()

        # Attach split names to each expense
        expenses_with_splits = []
        for exp in expenses:
            splits = db.execute("""
                SELECT mem.name FROM expense_splits es
                JOIN members mem ON mem.id = es.member_id
                WHERE es.expense_id = ?
            """, (exp["id"],)).fetchall()
            expenses_with_splits.append({
                "id":           exp["id"],
                "description":  exp["description"],
                "amount":       exp["amount"],
                "paid_by_name": exp["paid_by_name"],
                "created":      exp["created"],
                "split_names":  [s["name"] for s in splits]
            })

        total_spent = sum(e["amount"] for e in expenses)
        settlements, summary = compute_settlements(group_id)

    return render_template("group.html",
        group=group,
        members=members,
        expenses=expenses_with_splits,
        total_spent=total_spent,
        settlements=settlements,
        summary=summary
    )


@app.route("/group/<int:group_id>/add_member", methods=["POST"])
def add_member(group_id):
    name = request.form.get("name", "").strip()
    if not name:
        flash("Member name cannot be empty.", "error")
    else:
        with get_db() as db:
            db.execute("INSERT INTO members (group_id, name) VALUES (?, ?)", (group_id, name))
            db.commit()
    return redirect(url_for("group_detail", group_id=group_id))


@app.route("/group/<int:group_id>/add_expense", methods=["POST"])
def add_expense(group_id):
    desc    = request.form.get("description", "").strip()
    amount  = request.form.get("amount", "").strip()
    paid_by = request.form.get("paid_by", "").strip()
    splits  = request.form.getlist("split_with")   # list of member_id strings

    if not desc or not amount or not paid_by or not splits:
        flash("Please fill in all fields and select at least one person to split with.", "error")
        return redirect(url_for("group_detail", group_id=group_id))

    try:
        amount = round(float(amount), 2)
        if amount <= 0:
            raise ValueError
    except ValueError:
        flash("Amount must be a positive number.", "error")
        return redirect(url_for("group_detail", group_id=group_id))

    with get_db() as db:
        cur = db.execute(
            "INSERT INTO expenses (group_id, description, amount, paid_by) VALUES (?, ?, ?, ?)",
            (group_id, desc, amount, int(paid_by))
        )
        exp_id = cur.lastrowid
        for mid in splits:
            db.execute(
                "INSERT INTO expense_splits (expense_id, member_id) VALUES (?, ?)",
                (exp_id, int(mid))
            )
        db.commit()
    return redirect(url_for("group_detail", group_id=group_id))


@app.route("/group/<int:group_id>/delete_expense/<int:expense_id>", methods=["POST"])
def delete_expense(group_id, expense_id):
    with get_db() as db:
        db.execute("DELETE FROM expenses WHERE id = ? AND group_id = ?", (expense_id, group_id))
        db.commit()
    return redirect(url_for("group_detail", group_id=group_id))


@app.route("/group/<int:group_id>/delete", methods=["POST"])
def delete_group(group_id):
    with get_db() as db:
        db.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        db.commit()
    flash("Group deleted.", "info")
    return redirect(url_for("index"))


# ─────────────────────────────────────────────
#  ENTRY POINT
# ─────────────────────────────────────────────

if __name__ == "__main__":
    init_db()
    print("\n  SplitEasy is running!")
    print("  Open http://127.0.0.1:5000 in your browser\n")
    app.run(debug=True, port=5000)
