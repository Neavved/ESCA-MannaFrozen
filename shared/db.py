import psycopg2
from psycopg2.extras import RealDictCursor

from shared.config import DATABASE_URL


def db():
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)


def query(sql, params=(), one=False, commit=False):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            result = cur.fetchone() if one else (cur.fetchall() if cur.description else None)
        if commit:
            conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def expire_stock():
    """Barang kedaluwarsa otomatis dinolkan saat aplikasi menerima request."""
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                WITH candidates AS (
                    SELECT id_batch, remaining_stock
                    FROM product_batches
                    WHERE expiry_date < CURRENT_DATE AND remaining_stock > 0
                    FOR UPDATE
                ),
                expired AS (
                    UPDATE product_batches b
                    SET remaining_stock = 0
                    FROM candidates c
                    WHERE b.id_batch = c.id_batch
                    RETURNING b.id_batch, c.remaining_stock AS old_stock
                )
                INSERT INTO stock_movements (id_batch, movement_type, quantity, notes)
                SELECT id_batch, 'EXPIRED', old_stock, 'Stok otomatis dikurangi karena kedaluwarsa'
                FROM expired
            """)
        conn.commit()
    finally:
        conn.close()
