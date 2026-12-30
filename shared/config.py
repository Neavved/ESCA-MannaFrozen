import os

SECRET_KEY = os.getenv("SECRET_KEY", "ganti-secret-key-ini")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:david@localhost:5432/esca")

ADMIN_HOST = os.getenv("ADMIN_HOST", "0.0.0.0")
ADMIN_PORT = int(os.getenv("ADMIN_PORT", "5001"))

CASHIER_HOST = os.getenv("CASHIER_HOST", "0.0.0.0")
CASHIER_PORT = int(os.getenv("CASHIER_PORT", "5000"))

DEBUG = os.getenv("FLASK_DEBUG", "1") == "1"
