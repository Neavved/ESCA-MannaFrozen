from functools import wraps

from flask import Flask, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from shared.config import SECRET_KEY
from shared.db import expire_stock, query


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


def roles(*allowed):
    def deco(fn):
        @wraps(fn)
        @login_required
        def wrapper(*args, **kwargs):
            if session["user"]["role"] not in allowed:
                flash("Anda tidak memiliki akses ke halaman tersebut.", "error")
                return redirect(url_for("dashboard"))
            return fn(*args, **kwargs)
        return wrapper
    return deco


def create_base_app(allowed_roles, app_name, dashboard_endpoint, enable_expiry_check=False):
    app = Flask(app_name, template_folder="templates", static_folder="static")
    app.secret_key = SECRET_KEY
    app.config["SESSION_COOKIE_NAME"] = f"esca_{app_name}_session"

    if enable_expiry_check:
        @app.before_request
        def automatic_expiry_check():
            if request.endpoint != "static":
                try:
                    expire_stock()
                except Exception:
                    # Halaman login tetap dapat dibuka saat database belum disiapkan.
                    pass

    @app.route("/")
    def index():
        return redirect(url_for("dashboard") if "user" in session else url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            user = query(
                "SELECT * FROM users WHERE username=%s AND is_active=TRUE",
                (username,),
                one=True,
            )
            if user and check_password_hash(user["password_hash"], password):
                if user["role"] not in allowed_roles:
                    flash("Akun ini tidak memiliki akses ke aplikasi ini.", "error")
                    return render_template("login.html")
                session["user"] = {
                    "id": user["id_user"],
                    "username": user["username"],
                    "role": user["role"],
                }
                return redirect(url_for("dashboard"))
            flash("Username atau password salah.", "error")
        return render_template("login.html")

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/dashboard")
    @login_required
    def dashboard():
        return redirect(url_for(dashboard_endpoint))

    return app
