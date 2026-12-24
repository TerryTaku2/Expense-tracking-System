import csv
import io
import json
import math
import os
import secrets
from datetime import date, datetime, timedelta
from functools import wraps

import click
from flask import (Flask, Response, abort, jsonify, redirect, render_template,
                    request, send_from_directory, url_for)
from flask_compress import Compress
from flask_login import (LoginManager, UserMixin, current_user, login_required,
                          login_user, logout_user)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import database

app = Flask(__name__)
application = app  # some WSGI hosts (e.g. PythonAnywhere) look for this name
Compress(app)

ALLOWED_RECEIPT_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "pdf"}
_DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_hex(16))
MAX_RECEIPT_BYTES = 8 * 1024 * 1024
DEFAULT_SUSPENSION_MESSAGE = (
    "Your account has been suspended pending subscription payment. "
    "Please contact us to restore access."
)
# Only write last_active_at when the stored value is at least this old,
# so every API call on a busy page isn't also a database write.
LAST_ACTIVE_WRITE_INTERVAL = timedelta(minutes=2)

# Runs on import so the tables exist under a real WSGI server too, not just
# when this file is executed directly with `python app.py`.
database.init_db()


def _get_or_create_secret_key():
    """Prefer an explicit SECRET_KEY env var in production. Falling back to
    one generated on first boot and persisted to the data disk means
    sessions survive restarts even if the env var was never set, instead of
    logging every user out on every deploy."""
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    key_file = database.DATA_DIR / ".secret_key"
    if key_file.exists():
        return key_file.read_text().strip()
    database.DATA_DIR.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(32)
    key_file.write_text(key)
    return key


app.secret_key = _get_or_create_secret_key()
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
# Rejects oversized request bodies before Flask reads them into memory at
# all (receipts cap at 8MB app-side; this just adds headroom + a hard
# backstop for backup/restore uploads).
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024

login_manager = LoginManager()
login_manager.init_app(app)


class User(UserMixin):
    def __init__(self, row):
        self.id = row["id"]
        self.email = row["email"]
        self.business_name = row["business_name"]
        self.is_super_admin = bool(row["is_super_admin"])
        self.suspended = bool(row["suspended"])
        self.suspension_message = row["suspension_message"]
        self.last_active_at = row["last_active_at"]

    def get_id(self):
        return str(self.id)


@login_manager.user_loader
def load_user(user_id):
    row = database.get_user_by_id(int(user_id))
    return User(row) if row else None


@login_manager.unauthorized_handler
def unauthorized():
    if request.path.startswith("/api/") or request.path.startswith("/receipts/"):
        return jsonify({"error": "authentication required"}), 401
    return redirect(url_for("login_page", next=request.path))


@app.before_request
def block_cross_origin_writes():
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
            return jsonify({"error": "cross-origin request blocked"}), 403


def super_admin_required(f):
    """Developer-only gate for the hidden /admin/users panel. 404s (not
    403s) for everyone else so the panel's existence isn't advertised.
    is_super_admin is only ever set by the grant-super-admin CLI command."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_super_admin:
            abort(404)
        return f(*args, **kwargs)
    return wrapper


@app.before_request
def record_last_active():
    if not current_user.is_authenticated or request.endpoint in (None, "static", "service_worker"):
        return
    last = current_user.last_active_at
    try:
        stale = last is None or datetime.now() - datetime.fromisoformat(last) >= LAST_ACTIVE_WRITE_INTERVAL
    except ValueError:
        stale = True
    if stale:
        database.touch_last_active(current_user.id)


# Endpoints a suspended account can still reach: static assets, the service
# worker, and login/logout -- a suspended user still needs to be *able* to
# sign in (so they land on the informative notice below rather than a bare
# login error) and to sign out again.
_SUSPENSION_EXEMPT_ENDPOINTS = {None, "static", "service_worker", "login_page", "signup_page", "logout"}


@app.before_request
def enforce_account_suspension():
    """Per-account kill switch for non-payment: while a user's `suspended`
    flag is set (from the hidden /admin/users panel), every request they
    make is intercepted and shown the suspension notice instead of their
    data. Super admins can never be suspended."""
    if request.endpoint in _SUSPENSION_EXEMPT_ENDPOINTS:
        return
    if not current_user.is_authenticated or current_user.is_super_admin or not current_user.suspended:
        return
    message = current_user.suspension_message or DEFAULT_SUSPENSION_MESSAGE
    if request.path.startswith("/api/") or request.path.startswith("/receipts/"):
        return jsonify({"error": message, "suspended": True}), 402
    return render_template("suspended.html", message=message), 402


@app.teardown_appcontext
def close_db(_exc):
    database.close_connection()


@app.route("/service-worker.js")
def service_worker():
    response = send_from_directory(app.static_folder, "service-worker.js")
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-cache"
    return response


# ---------- Auth ----------

@app.route("/signup", methods=["GET", "POST"])
def signup_page():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "GET":
        return render_template("signup.html")

    data = request.get_json(force=True)
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    business_name = (data.get("business_name") or "").strip()

    if not email or "@" not in email or "." not in email.split("@")[-1]:
        return jsonify({"error": "enter a valid email address"}), 400
    if len(password) < 8:
        return jsonify({"error": "password must be at least 8 characters"}), 400
    if database.get_user_by_email(email):
        return jsonify({"error": "an account with that email already exists"}), 400

    user_id = database.create_user(email, password, business_name)
    login_user(User(database.get_user_by_id(user_id)), remember=True)
    return jsonify({"status": "ok"})


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "GET":
        return render_template("login.html")

    data = request.get_json(force=True)
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    row = database.get_user_by_email(email)
    # Hash against a dummy value even when the user doesn't exist, so a
    # "no such account" response doesn't return measurably faster than a
    # "wrong password" one and let an attacker enumerate registered emails.
    password_hash = row["password_hash"] if row else _DUMMY_PASSWORD_HASH
    password_ok = check_password_hash(password_hash, password)
    if row is None or not password_ok:
        return jsonify({"error": "incorrect email or password"}), 401

    login_user(User(row), remember=True)
    return jsonify({"status": "ok"})


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return jsonify({"status": "ok"})


# ---------- Pages ----------

@app.route("/")
@login_required
def index():
    return render_template("index.html", active_page="today")


@app.route("/history")
@login_required
def history_page():
    return render_template("history.html", active_page="history")


@app.route("/transactions")
@login_required
def transactions_page():
    return render_template("transactions.html", active_page="transactions")


@app.route("/projects")
@login_required
def projects_page():
    return render_template("projects.html", active_page="projects")


@app.route("/projects/<int:project_id>")
@login_required
def project_detail_page(project_id):
    project = database.get_project(current_user.id, project_id)
    if project is None:
        abort(404)
    return render_template("project_detail.html", active_page="projects", project=project)


@app.route("/budgets")
@login_required
def budgets_page():
    return render_template("budgets.html", active_page="budgets")


@app.route("/insights")
@login_required
def insights_page():
    return render_template("insights.html", active_page="insights")


# ---------- Admin: users & suspension ----------
# Not linked for anyone except super admins; see super_admin_required.

@app.route("/admin/users")
@login_required
@super_admin_required
def admin_users():
    users = database.list_users()
    return render_template(
        "admin_users.html",
        active_page="admin",
        users=users,
        now=datetime.now(),
        default_message=DEFAULT_SUSPENSION_MESSAGE,
        suspended_count=sum(1 for u in users if u["suspended"]),
    )


@app.route("/admin/users/<int:user_id>/suspend", methods=["POST"])
@login_required
@super_admin_required
def admin_suspend_user(user_id):
    message = (request.form.get("message") or "").strip() or DEFAULT_SUSPENSION_MESSAGE
    database.set_user_suspended(user_id, True, message[:1000])
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:user_id>/unsuspend", methods=["POST"])
@login_required
@super_admin_required
def admin_unsuspend_user(user_id):
    database.set_user_suspended(user_id, False)
    return redirect(url_for("admin_users"))


@app.template_filter("time_ago")
def time_ago(value, now=None):
    if not value:
        return "Never"
    try:
        then = datetime.fromisoformat(value)
    except ValueError:
        return value
    seconds = int(((now or datetime.now()) - then).total_seconds())
    if seconds < 60:
        return "Just now"
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            n = seconds // size
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return value


@app.cli.command("grant-super-admin")
@click.argument("email")
@click.option("--revoke", is_flag=True, help="Remove super admin instead of granting it.")
def grant_super_admin(email, revoke):
    """Give (or with --revoke, take away) access to /admin/users. The only
    way is_super_admin is ever set -- deliberately not exposed in the app."""
    with app.app_context():
        if database.set_super_admin(email, not revoke):
            click.echo(f"{'Revoked' if revoke else 'Granted'} super admin for {email}.")
        else:
            click.echo(f"No account found for {email}.", err=True)
            raise SystemExit(1)


# ---------- API: categories ----------

@app.route("/api/categories")
@login_required
def get_categories():
    return jsonify(database.get_used_categories(current_user.id))


# ---------- API: projects ----------

def _validate_project_id(value):
    if value is None or value == "":
        return None, None
    try:
        project_id = int(value)
    except (TypeError, ValueError):
        return None, "project_id must be a valid project"
    if str(project_id) != str(value).strip():
        return None, "project_id must be a valid project"
    if project_id <= 0 or database.get_project(current_user.id, project_id) is None:
        return None, "project not found"
    return project_id, None


@app.route("/api/projects")
@login_required
def get_projects():
    return jsonify(database.get_projects(current_user.id))


@app.route("/api/projects/<int:project_id>")
@login_required
def get_project_detail(project_id):
    if database.get_project(current_user.id, project_id) is None:
        return jsonify({"error": "project not found"}), 404
    project = next((item for item in database.get_projects(current_user.id)
                    if item["id"] == project_id), None)
    if project is None:
        return jsonify({"error": "project not found"}), 404
    return jsonify(project)


@app.route("/api/projects/<int:project_id>", methods=["PUT"])
@login_required
def edit_project(project_id):
    if database.get_project(current_user.id, project_id) is None:
        return jsonify({"error": "project not found"}), 404
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "project name is required"}), 400
    if len(name) > 80:
        return jsonify({"error": "project name must be 80 characters or fewer"}), 400
    if not database.rename_project(current_user.id, project_id, name):
        return jsonify({"error": "a project with that name already exists"}), 409
    project = next((item for item in database.get_projects(current_user.id)
                    if item["id"] == project_id), None)
    if project is None:
        return jsonify({"error": "project not found"}), 404
    return jsonify(project)


@app.route("/api/projects/<int:project_id>/activity")
@login_required
def get_project_activity(project_id):
    if database.get_project(current_user.id, project_id) is None:
        return jsonify({"error": "project not found"}), 404
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    try:
        if date_from and date.fromisoformat(date_from).isoformat() != date_from:
            raise ValueError
        if date_to and date.fromisoformat(date_to).isoformat() != date_to:
            raise ValueError
    except ValueError:
        return jsonify({"error": "dates must use YYYY-MM-DD format"}), 400
    if date_from and date_to and date_from > date_to:
        return jsonify({"error": "date_from must be on or before date_to"}), 400
    return jsonify(database.get_project_activity(
        current_user.id, project_id, date_from=date_from, date_to=date_to
    ))


@app.route("/api/projects/<int:project_id>/activity", methods=["POST"])
@login_required
def add_project_activity(project_id):
    if database.get_project(current_user.id, project_id) is None:
        return jsonify({"error": "project not found"}), 404
    data = request.get_json(force=True)
    entry_type = data.get("type")
    if entry_type not in ("sale", "expense"):
        return jsonify({"error": "type must be 'sale' or 'expense'"}), 400

    day_date = data.get("date") or date.today().isoformat()
    try:
        if date.fromisoformat(day_date).isoformat() != day_date:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "date must use YYYY-MM-DD format"}), 400

    description = (data.get("description") or "").strip()
    category = (data.get("category") or "").strip() or "Other"
    amount = data.get("amount")
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be a number"}), 400
    if not math.isfinite(amount):
        return jsonify({"error": "amount must be a finite number"}), 400
    if amount <= 0:
        return jsonify({"error": "amount must be greater than zero"}), 400

    if entry_type == "sale":
        description = (description or "Sale")[:120]
    else:
        category = category[:40]
        description = (description or category)[:120]

    day = database.ensure_day(current_user.id, day_date)
    if entry_type == "sale":
        entry_id = database.add_income(day["id"], description, amount, project_id)
    else:
        entry_id = database.add_expense(day["id"], description, category, amount, project_id)
    return jsonify({"entry_id": entry_id}), 201


@app.route("/api/projects/<int:project_id>/inventory")
@login_required
def get_project_inventory(project_id):
    if database.get_project(current_user.id, project_id) is None:
        return jsonify({"error": "project not found"}), 404
    return jsonify(database.get_inventory(current_user.id, project_id))


@app.route("/api/projects/<int:project_id>/inventory", methods=["POST"])
@login_required
def add_project_inventory_item(project_id):
    if database.get_project(current_user.id, project_id) is None:
        return jsonify({"error": "project not found"}), 404
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    unit = (data.get("unit") or "").strip()
    notes = (data.get("notes") or "").strip()
    if not name:
        return jsonify({"error": "item name is required"}), 400
    if not unit:
        return jsonify({"error": "unit is required"}), 400
    if len(name) > 80 or len(unit) > 30 or len(notes) > 300:
        return jsonify({"error": "item name, unit, or notes exceed the allowed length"}), 400
    try:
        initial_quantity = float(data.get("initial_quantity", 0))
        reorder_level = float(data.get("reorder_level", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "stock quantities must be numbers"}), 400
    if not math.isfinite(initial_quantity) or not math.isfinite(reorder_level):
        return jsonify({"error": "stock quantities must be finite numbers"}), 400
    if initial_quantity < 0 or reorder_level < 0:
        return jsonify({"error": "stock quantities cannot be negative"}), 400

    item_id = database.create_inventory_item(
        current_user.id, project_id, name, unit, initial_quantity, reorder_level, notes
    )
    if item_id is None:
        if database.get_project(current_user.id, project_id) is None:
            return jsonify({"error": "project not found"}), 404
        return jsonify({"error": "an item with that name already exists in this project"}), 409
    return jsonify(database.get_inventory(current_user.id, project_id)), 201


@app.route("/api/projects/<int:project_id>/inventory/<int:item_id>", methods=["PUT"])
@login_required
def edit_project_inventory_item(project_id, item_id):
    if database.get_project(current_user.id, project_id) is None:
        return jsonify({"error": "project not found"}), 404
    current_items = database.get_inventory(current_user.id, project_id)["items"]
    if not any(item["id"] == item_id for item in current_items):
        return jsonify({"error": "stock item not found"}), 404
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    unit = (data.get("unit") or "").strip()
    notes = (data.get("notes") or "").strip()
    if not name or not unit:
        return jsonify({"error": "item name and unit are required"}), 400
    if len(name) > 80 or len(unit) > 30 or len(notes) > 300:
        return jsonify({"error": "item name, unit, or notes exceed the allowed length"}), 400
    try:
        reorder_level = float(data.get("reorder_level", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "reorder level must be a number"}), 400
    if not math.isfinite(reorder_level):
        return jsonify({"error": "reorder level must be a finite number"}), 400
    if reorder_level < 0:
        return jsonify({"error": "reorder level cannot be negative"}), 400

    if not database.update_inventory_item(
        current_user.id, project_id, item_id, name, unit, reorder_level, notes
    ):
        return jsonify({"error": "an item with that name already exists in this project"}), 409
    return jsonify(database.get_inventory(current_user.id, project_id))


@app.route("/api/projects/<int:project_id>/inventory/<int:item_id>", methods=["DELETE"])
@login_required
def remove_project_inventory_item(project_id, item_id):
    if not database.delete_inventory_item(current_user.id, project_id, item_id):
        return jsonify({"error": "stock item not found"}), 404
    return jsonify(database.get_inventory(current_user.id, project_id))


@app.route("/api/projects/<int:project_id>/inventory/<int:item_id>/movements", methods=["POST"])
@login_required
def add_project_inventory_movement(project_id, item_id):
    if database.get_project(current_user.id, project_id) is None:
        return jsonify({"error": "project not found"}), 404
    data = request.get_json(force=True)
    movement_type = data.get("type")
    if movement_type not in ("restock", "use"):
        return jsonify({"error": "type must be 'restock' or 'use'"}), 400
    try:
        quantity = float(data.get("quantity"))
    except (TypeError, ValueError):
        return jsonify({"error": "quantity must be a number"}), 400
    if not math.isfinite(quantity):
        return jsonify({"error": "quantity must be a finite number"}), 400
    if quantity <= 0:
        return jsonify({"error": "quantity must be greater than zero"}), 400

    movement_date = data.get("date") or date.today().isoformat()
    try:
        if date.fromisoformat(movement_date).isoformat() != movement_date:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "date must use YYYY-MM-DD format"}), 400
    note = (data.get("note") or "").strip()
    if len(note) > 300:
        return jsonify({"error": "note must be 300 characters or fewer"}), 400

    _, error = database.adjust_inventory(
        current_user.id, project_id, item_id, movement_type, quantity, movement_date, note
    )
    if error == "not_found":
        return jsonify({"error": "stock item not found"}), 404
    if error == "insufficient_stock":
        return jsonify({"error": "not enough stock available for this use"}), 400
    return jsonify(database.get_inventory(current_user.id, project_id))


@app.route("/api/projects", methods=["POST"])
@login_required
def add_project():
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "project name is required"}), 400
    if len(name) > 80:
        return jsonify({"error": "project name must be 80 characters or fewer"}), 400
    project_id = database.create_project(current_user.id, name)
    if project_id is None:
        return jsonify({"error": "a project with that name already exists"}), 409
    return jsonify(database.get_projects(current_user.id)), 201


@app.route("/api/projects/<int:project_id>", methods=["DELETE"])
@login_required
def remove_project(project_id):
    if not database.delete_project(current_user.id, project_id):
        return jsonify({"error": "project not found"}), 404
    return jsonify(database.get_projects(current_user.id))


# ---------- API: day ----------

def _day_response(day_date):
    day = database.get_day(current_user.id, day_date)
    if day is None:
        return jsonify({"date": day_date, "starting_balance": None, "expenses": [], "income": [],
                         "total_spent": 0, "total_income": 0, "balance": None,
                         "previous_day": database.get_previous_day(current_user.id, day_date)})

    database.apply_due_recurring(current_user.id, day_date)
    expenses = database.get_expenses(day["id"])
    income = database.get_income(day["id"])
    total_spent = sum(e["amount"] for e in expenses)
    total_income = sum(i["amount"] for i in income)
    return jsonify({
        "date": day["date"],
        "starting_balance": day["starting_balance"],
        "expenses": expenses,
        "income": income,
        "total_spent": total_spent,
        "total_income": total_income,
        "balance": day["starting_balance"] + total_income - total_spent,
    })


@app.route("/api/day/<day_date>")
@login_required
def get_day(day_date):
    return _day_response(day_date)


@app.route("/api/day", methods=["POST"])
@login_required
def set_day():
    data = request.get_json(force=True)
    day_date = data.get("date")
    starting_balance = data.get("starting_balance")

    if not day_date or starting_balance is None:
        return jsonify({"error": "date and starting_balance are required"}), 400
    try:
        starting_balance = float(starting_balance)
    except (TypeError, ValueError):
        return jsonify({"error": "starting_balance must be a number"}), 400

    database.upsert_day(current_user.id, day_date, starting_balance)
    return _day_response(day_date)


# ---------- API: expenses ----------

@app.route("/api/expenses", methods=["POST"])
@login_required
def add_expense():
    data = request.get_json(force=True)
    day_date = data.get("date")
    description = (data.get("description") or "").strip()
    category = (data.get("category") or "").strip() or "Other"
    amount = data.get("amount")
    project_id, project_error = _validate_project_id(data.get("project_id"))

    if not day_date:
        return jsonify({"error": "date is required"}), 400
    if project_error:
        return jsonify({"error": project_error}), 400
    if not description:
        description = category
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be a number"}), 400
    if amount <= 0:
        return jsonify({"error": "amount must be greater than zero"}), 400
    category = category[:40]

    day = database.get_day(current_user.id, day_date)
    if day is None:
        return jsonify({"error": "set a starting balance for this day first"}), 400

    new_id = database.add_expense(day["id"], description, category, amount, project_id)
    response = _day_response(day_date)
    payload = response.get_json()
    payload["new_expense_id"] = new_id
    return jsonify(payload)


@app.route("/api/expenses/<int:expense_id>", methods=["PUT"])
@login_required
def edit_expense(expense_id):
    existing = database.get_expense(current_user.id, expense_id)
    if existing is None:
        return jsonify({"error": "expense not found"}), 404

    data = request.get_json(force=True)
    description = (data.get("description") or "").strip()
    category = (data.get("category") or "").strip() or "Other"
    amount = data.get("amount")
    project_id, project_error = _validate_project_id(data.get("project_id", existing.get("project_id")))

    if project_error:
        return jsonify({"error": project_error}), 400
    if not description:
        description = category
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be a number"}), 400
    if amount <= 0:
        return jsonify({"error": "amount must be greater than zero"}), 400
    category = category[:40]

    database.update_expense(current_user.id, expense_id, description, category, amount, project_id)
    return _day_response(existing["date"])


@app.route("/api/expenses/<int:expense_id>", methods=["DELETE"])
@login_required
def delete_expense(expense_id):
    day_date = database.delete_expense(current_user.id, expense_id)
    if day_date is None:
        return jsonify({"error": "expense not found"}), 404
    response = _day_response(day_date)
    payload = response.get_json()
    payload["deleted_expense_id"] = expense_id
    return jsonify(payload)


@app.route("/api/expenses/<int:expense_id>/restore", methods=["POST"])
@login_required
def restore_expense(expense_id):
    day_date = database.restore_expense(current_user.id, expense_id)
    if day_date is None:
        return jsonify({"error": "expense not found or not deleted"}), 404
    return _day_response(day_date)


@app.route("/api/expenses/<int:expense_id>/receipt", methods=["POST"])
@login_required
def upload_receipt(expense_id):
    existing = database.get_expense(current_user.id, expense_id)
    if existing is None:
        return jsonify({"error": "expense not found"}), 404

    file = request.files.get("receipt")
    if file is None or file.filename == "":
        return jsonify({"error": "no file uploaded"}), 400

    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in ALLOWED_RECEIPT_EXTENSIONS:
        return jsonify({"error": "unsupported file type"}), 400

    file.seek(0, os.SEEK_END)
    size = file.tell()
    file.seek(0)
    if size > MAX_RECEIPT_BYTES:
        return jsonify({"error": "file is too large (max 8MB)"}), 400

    filename = secure_filename(f"{expense_id}_{file.filename}")
    file.save(database.RECEIPTS_DIR / filename)
    database.set_expense_receipt(current_user.id, expense_id, filename)
    return _day_response(existing["date"])


@app.route("/receipts/<int:expense_id>/<path:filename>")
@login_required
def get_receipt(expense_id, filename):
    expense = database.get_expense(current_user.id, expense_id)
    if expense is None or expense["receipt_filename"] != filename:
        return jsonify({"error": "not found"}), 404
    return send_from_directory(database.RECEIPTS_DIR, filename)


# ---------- API: income ----------

@app.route("/api/income", methods=["POST"])
@login_required
def add_income():
    data = request.get_json(force=True)
    day_date = data.get("date")
    description = (data.get("description") or "").strip() or "Income"
    amount = data.get("amount")
    project_id, project_error = _validate_project_id(data.get("project_id"))

    if not day_date:
        return jsonify({"error": "date is required"}), 400
    if project_error:
        return jsonify({"error": project_error}), 400
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be a number"}), 400
    if amount <= 0:
        return jsonify({"error": "amount must be greater than zero"}), 400

    day = database.get_day(current_user.id, day_date)
    if day is None:
        return jsonify({"error": "set a starting balance for this day first"}), 400

    database.add_income(day["id"], description, amount, project_id)
    return _day_response(day_date)


@app.route("/api/income/<int:income_id>", methods=["DELETE"])
@login_required
def delete_income(income_id):
    day_date = database.delete_income(current_user.id, income_id)
    if day_date is None:
        return jsonify({"error": "income entry not found"}), 404
    return _day_response(day_date)


@app.route("/api/income/<int:income_id>", methods=["PUT"])
@login_required
def edit_income(income_id):
    data = request.get_json(force=True)
    description = (data.get("description") or "").strip() or "Income"
    amount = data.get("amount")
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be a number"}), 400
    if amount <= 0:
        return jsonify({"error": "amount must be greater than zero"}), 400

    day_date = database.update_income(current_user.id, income_id, description, amount)
    if day_date is None:
        return jsonify({"error": "income entry not found"}), 404
    return _day_response(day_date)


# ---------- API: history / transactions ----------

@app.route("/api/history")
@login_required
def get_history():
    return jsonify(database.get_history(current_user.id))


@app.route("/api/transactions")
@login_required
def get_transactions():
    q = request.args.get("q") or None
    category = request.args.get("category") or None
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    min_amount = request.args.get("min_amount")
    max_amount = request.args.get("max_amount")
    requested_project_id = request.args.get("project_id")

    try:
        min_amount = float(min_amount) if min_amount else None
        max_amount = float(max_amount) if max_amount else None
    except ValueError:
        return jsonify({"error": "min_amount/max_amount must be numbers"}), 400
    project_id, project_error = _validate_project_id(requested_project_id)
    if project_error:
        return jsonify({"error": project_error}), 400

    return jsonify(database.get_all_expenses(
        current_user.id, q=q, category=category, date_from=date_from, date_to=date_to,
        min_amount=min_amount, max_amount=max_amount, project_id=project_id,
    ))


@app.route("/api/export/csv")
@login_required
def export_csv():
    rows = database.get_all_expenses(current_user.id)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Date", "Project", "Category", "Description", "Amount"])
    for r in rows:
        writer.writerow([r["date"], r["project_name"] or "", r["category"], r["description"], r["amount"]])

    return Response(
        buffer.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=expenses.csv"},
    )


# ---------- API: budgets ----------

@app.route("/api/budgets")
@login_required
def get_budgets():
    return jsonify(database.get_budget_progress(current_user.id))


@app.route("/api/budgets", methods=["POST"])
@login_required
def set_budget():
    data = request.get_json(force=True)
    category = (data.get("category") or "").strip()
    amount = data.get("amount")
    period = data.get("period")

    if not category:
        return jsonify({"error": "category is required"}), 400
    if period not in ("weekly", "monthly"):
        return jsonify({"error": "period must be 'weekly' or 'monthly'"}), 400
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be a number"}), 400
    if amount <= 0:
        return jsonify({"error": "amount must be greater than zero"}), 400

    database.upsert_budget(current_user.id, category[:40], amount, period)
    return jsonify(database.get_budget_progress(current_user.id))


@app.route("/api/budgets/<category>", methods=["DELETE"])
@login_required
def remove_budget(category):
    database.delete_budget(current_user.id, category)
    return jsonify(database.get_budget_progress(current_user.id))


# ---------- API: recurring ----------

@app.route("/api/recurring")
@login_required
def get_recurring():
    return jsonify(database.get_recurring(current_user.id))


@app.route("/api/recurring", methods=["POST"])
@login_required
def add_recurring():
    data = request.get_json(force=True)
    description = (data.get("description") or "").strip()
    category = (data.get("category") or "").strip() or "Other"
    amount = data.get("amount")
    frequency = data.get("frequency")
    start_date = data.get("start_date") or date.today().isoformat()

    if not description:
        return jsonify({"error": "description is required"}), 400
    if frequency not in ("daily", "weekly", "monthly"):
        return jsonify({"error": "frequency must be daily, weekly, or monthly"}), 400
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be a number"}), 400
    if amount <= 0:
        return jsonify({"error": "amount must be greater than zero"}), 400

    database.add_recurring(current_user.id, description, category[:40], amount, frequency, start_date)
    return jsonify(database.get_recurring(current_user.id))


@app.route("/api/recurring/<int:recurring_id>", methods=["PUT"])
@login_required
def toggle_recurring(recurring_id):
    data = request.get_json(force=True)
    database.set_recurring_active(current_user.id, recurring_id, bool(data.get("active", True)))
    return jsonify(database.get_recurring(current_user.id))


@app.route("/api/recurring/<int:recurring_id>", methods=["DELETE"])
@login_required
def remove_recurring(recurring_id):
    database.delete_recurring(current_user.id, recurring_id)
    return jsonify(database.get_recurring(current_user.id))


# ---------- API: insights ----------

@app.route("/api/trends")
@login_required
def get_trends():
    days = request.args.get("days", 30, type=int)
    return jsonify(database.get_trends(current_user.id, days=min(max(days, 1), 365)))


@app.route("/api/summary")
@login_required
def get_summary():
    period = request.args.get("period", "week")
    today = date.today()
    if period == "month":
        start = today.replace(day=1)
        prev_end = start - timedelta(days=1)
        prev_start = prev_end.replace(day=1)
    else:
        start = today - timedelta(days=today.weekday())
        prev_end = start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=6)

    return jsonify(database.get_summary(
        current_user.id, start.isoformat(), today.isoformat(), prev_start.isoformat(), prev_end.isoformat()
    ))


# ---------- API: backup / restore ----------

@app.route("/api/backup")
@login_required
def backup():
    payload = database.export_backup(current_user.id)
    return Response(
        json.dumps(payload, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=expense-tracker-backup.json"},
    )


@app.route("/api/restore", methods=["POST"])
@login_required
def restore():
    file = request.files.get("backup")
    if file is None:
        return jsonify({"error": "no backup file uploaded"}), 400
    try:
        data = json.load(file.stream)
    except (ValueError, UnicodeDecodeError):
        return jsonify({"error": "invalid backup file"}), 400

    required_keys = {"days", "expenses", "income", "budgets", "recurring"}
    if not isinstance(data, dict) or not required_keys.issubset(data.keys()):
        return jsonify({"error": "backup file is missing expected data"}), 400
    if not all(isinstance(data[key], list) for key in required_keys):
        return jsonify({"error": "backup file is malformed"}), 400
    if any(
        key in data and not isinstance(data[key], list)
        for key in ("projects", "inventory_items", "inventory_movements")
    ):
        return jsonify({"error": "backup file is malformed"}), 400

    try:
        database.import_backup(current_user.id, data)
    except (KeyError, TypeError, database.sqlite3.DatabaseError):
        # Any partial writes made before the error roll back automatically
        # (nothing is committed until import_backup finishes), so the
        # user's existing data is safe even though the restore failed.
        return jsonify({"error": "backup file is malformed"}), 400
    return jsonify({"status": "restored"})


if __name__ == "__main__":
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=debug)
