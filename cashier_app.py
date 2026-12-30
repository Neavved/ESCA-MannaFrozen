from datetime import date
from decimal import Decimal

from flask import flash, redirect, render_template, request, session, url_for

from shared.auth import create_base_app, roles
from shared.config import CASHIER_HOST, CASHIER_PORT, DEBUG
from shared.db import db, expire_stock, query

app = create_base_app(
    allowed_roles=("cashier",),
    app_name="cashier",
    dashboard_endpoint="cashier_dashboard",
    enable_expiry_check=True,
)


@app.route("/cashier/dashboard")
@roles("cashier")
def cashier_dashboard():
    uid = session["user"]["id"]
    stats = query(
        """SELECT COUNT(*) AS sales_today,
        COALESCE(SUM(total),0) AS revenue_today,
        (SELECT COUNT(*) FROM sales WHERE id_user=%s) AS total_transactions
        FROM sales WHERE id_user=%s AND sale_date::date=CURRENT_DATE""",
        (uid, uid),
        one=True,
    )
    daily = query(
        """SELECT to_char(d.day,'DD Mon') AS label, COALESCE(SUM(s.total),0) AS revenue
        FROM generate_series(CURRENT_DATE-6,CURRENT_DATE,interval '1 day') d(day)
        LEFT JOIN sales s ON s.sale_date::date=d.day::date AND s.id_user=%s
        GROUP BY d.day ORDER BY d.day""",
        (uid,),
    )
    recent = query(
        "SELECT id_sale,sale_date,total,payment_method FROM sales WHERE id_user=%s ORDER BY id_sale DESC LIMIT 6",
        (uid,),
    )
    return render_template(
        "cashier/cashier_dashboard.html",
        stats=stats,
        recent=recent,
        chart_labels=[r["label"] for r in daily],
        chart_values=[float(r["revenue"]) for r in daily],
    )


def get_cart_items(cart):
    """Ambil detail batch yang ada di keranjang sesi."""
    if not cart:
        return []
    batch_ids = [int(item["batch_id"]) for item in cart]
    rows = query(
        """SELECT b.id_batch,b.id_product,p.product_name,p.selling_price,
                  b.expiry_date,b.remaining_stock,
                  COALESCE((SELECT MAX(d.discount_percent)
                    FROM discount_rules d
                    WHERE d.id_product=p.id_product
                      AND (b.expiry_date-CURRENT_DATE) BETWEEN d.min_days AND d.max_days),0)
                    AS discount_percent
           FROM product_batches b JOIN products p USING(id_product)
           WHERE b.id_batch = ANY(%s)
             AND b.remaining_stock > 0
             AND b.expiry_date >= CURRENT_DATE
           ORDER BY b.expiry_date""",
        (batch_ids,),
    )
    quantities = {int(item["batch_id"]): int(item["quantity"]) for item in cart}
    for row in rows:
        qty = quantities.get(row["id_batch"], 0)
        line_subtotal = Decimal(str(row["selling_price"])) * qty
        line_discount = (
            line_subtotal * Decimal(str(row["discount_percent"])) / Decimal("100")
        ).quantize(Decimal("0.01"))
        row["cart_quantity"] = qty
        row["line_subtotal"] = line_subtotal
        row["line_discount"] = line_discount
        row["line_total"] = line_subtotal - line_discount
    return rows


def summarize_cart(cart_items):
    total_qty = sum(item["cart_quantity"] for item in cart_items)
    subtotal = sum((item["line_subtotal"] for item in cart_items), Decimal("0"))
    total_discount = sum((item["line_discount"] for item in cart_items), Decimal("0"))
    return {
        "sku_count": len(cart_items),
        "total_qty": total_qty,
        "subtotal": subtotal,
        "total_discount": total_discount,
        "grand_total": subtotal - total_discount,
    }


@app.route("/sales", methods=["GET", "POST"])
@roles("cashier")
def sales():
    if request.method == "POST":
        batch_id = int(request.form.get("batch_id", 0))
        qty = int(request.form.get("quantity", 0))
        batch = query(
            "SELECT id_batch,remaining_stock,expiry_date FROM product_batches WHERE id_batch=%s",
            (batch_id,),
            one=True,
        )
        if not batch or batch["expiry_date"] < date.today() or batch["remaining_stock"] <= 0:
            flash("Batch tidak tersedia atau sudah kedaluwarsa.", "error")
            return redirect(url_for("sales"))
        if qty <= 0:
            flash("Jumlah produk harus lebih dari nol.", "error")
            return redirect(url_for("sales"))
        cart = session.get("cart", [])
        existing = next((item for item in cart if int(item["batch_id"]) == batch_id), None)
        current_qty = int(existing["quantity"]) if existing else 0
        if current_qty + qty > batch["remaining_stock"]:
            flash("Jumlah melebihi stok yang tersedia.", "error")
            return redirect(url_for("sales"))
        if existing:
            existing["quantity"] = current_qty + qty
        else:
            cart.append({"batch_id": batch_id, "quantity": qty})
        session["cart"] = cart
        session.modified = True
        flash("Produk ditambahkan ke keranjang.", "success")
        return redirect(url_for("sales"))

    batches = query("""SELECT b.id_batch,p.id_product,p.product_name,p.selling_price,c.category_name,
                       b.expiry_date,b.remaining_stock,
                       COALESCE((SELECT MAX(d.discount_percent) FROM discount_rules d
                         WHERE d.id_product=p.id_product
                         AND (b.expiry_date-CURRENT_DATE) BETWEEN d.min_days AND d.max_days),0) AS discount_percent,
                       COALESCE((SELECT string_agg(pb.barcode, ',')
                         FROM product_barcodes pb WHERE pb.id_product=p.id_product), '') AS barcodes
                       FROM product_batches b JOIN products p USING(id_product)
                       LEFT JOIN categories c USING(id_category)
                       WHERE b.remaining_stock>0 AND b.expiry_date>=CURRENT_DATE
                       ORDER BY b.expiry_date, b.id_batch""")
    cart = session.get("cart", [])
    cart_items = get_cart_items(cart)
    valid_ids = {row["id_batch"] for row in cart_items}
    if len(valid_ids) != len(cart):
        session["cart"] = [item for item in cart if int(item["batch_id"]) in valid_ids]
        session.modified = True
    cart_summary = summarize_cart(cart_items)
    history = query(
        """SELECT s.id_sale,s.sale_date,s.total,s.payment_method,u.username
           FROM sales s JOIN users u USING(id_user)
           WHERE s.id_user=%s ORDER BY s.id_sale DESC LIMIT 20""",
        (session["user"]["id"],),
    )
    return render_template(
        "cashier/sales.html",
        batches=batches,
        cart_items=cart_items,
        cart_summary=cart_summary,
        history=history,
    )


@app.route("/sales/scan", methods=["POST"])
@roles("cashier")
def scan_barcode():
    barcode = request.form.get("barcode", "").strip()
    qty = int(request.form.get("quantity", 1) or 1)
    if not barcode:
        flash("Masukkan atau scan barcode terlebih dahulu.", "error")
        return redirect(url_for("sales"))
    if qty <= 0:
        flash("Jumlah produk harus lebih dari nol.", "error")
        return redirect(url_for("sales"))

    product = query(
        """SELECT p.id_product, p.product_name, pb.barcode
           FROM product_barcodes pb
           JOIN products p USING(id_product)
           WHERE pb.barcode = %s""",
        (barcode,),
        one=True,
    )
    if not product:
        flash(f"Barcode '{barcode}' tidak ditemukan.", "error")
        return redirect(url_for("sales"))

    batches = query(
        """SELECT id_batch, remaining_stock, expiry_date
           FROM product_batches
           WHERE id_product = %s AND remaining_stock > 0 AND expiry_date >= CURRENT_DATE
           ORDER BY expiry_date ASC, id_batch ASC""",
        (product["id_product"],),
    )
    if not batches:
        flash(f"Stok untuk '{product['product_name']}' sedang habis atau kedaluwarsa.", "error")
        return redirect(url_for("sales"))

    cart = session.get("cart", [])
    cart_map = {int(item["batch_id"]): int(item["quantity"]) for item in cart}
    chosen_batch = None
    for b in batches:
        in_cart = cart_map.get(b["id_batch"], 0)
        if in_cart + qty <= b["remaining_stock"]:
            chosen_batch = b
            break

    if not chosen_batch:
        flash(f"Stok tersedia untuk '{product['product_name']}' sudah seluruhnya di keranjang.", "error")
        return redirect(url_for("sales"))

    batch_id = chosen_batch["id_batch"]
    existing = next((item for item in cart if int(item["batch_id"]) == batch_id), None)
    if existing:
        existing["quantity"] = int(existing["quantity"]) + qty
    else:
        cart.append({"batch_id": batch_id, "quantity": qty})
    session["cart"] = cart
    session.modified = True
    flash(f"{product['product_name']} (Batch #{batch_id}) ditambahkan ke keranjang.", "success")
    return redirect(url_for("sales"))


@app.route("/sales/cart/update", methods=["POST"])
@roles("cashier")
def update_cart():
    batch_id = int(request.form.get("batch_id", 0))
    cart = session.get("cart", [])
    item = next((entry for entry in cart if int(entry["batch_id"]) == batch_id), None)
    if item is None:
        flash("Produk tidak ditemukan di keranjang.", "error")
        return redirect(url_for("sales"))

    delta = request.form.get("delta")
    if delta is not None and delta != "":
        qty = int(item["quantity"]) + int(delta)
    else:
        qty = int(request.form.get("quantity", 0))

    if qty <= 0:
        session["cart"] = [entry for entry in cart if int(entry["batch_id"]) != batch_id]
        session.modified = True
        flash("Produk dihapus dari keranjang.", "success")
    else:
        batch = query("SELECT remaining_stock FROM product_batches WHERE id_batch=%s", (batch_id,), one=True)
        if not batch or qty > batch["remaining_stock"]:
            flash("Jumlah melebihi stok yang tersedia.", "error")
        else:
            item["quantity"] = qty
            session["cart"] = cart
            session.modified = True
    return redirect(url_for("sales"))


@app.route("/sales/cart/remove", methods=["POST"])
@roles("cashier")
def remove_cart_item():
    batch_id = int(request.form.get("batch_id", 0))
    session["cart"] = [item for item in session.get("cart", []) if int(item["batch_id"]) != batch_id]
    session.modified = True
    flash("Produk dihapus dari keranjang.", "success")
    return redirect(url_for("sales"))


@app.route("/sales/checkout", methods=["GET", "POST"])
@roles("cashier")
def checkout():
    cart = session.get("cart", [])
    if not cart:
        flash("Keranjang masih kosong.", "error")
        return redirect(url_for("sales"))

    if request.method == "GET":
        items = get_cart_items(cart)
        if not items:
            session.pop("cart", None)
            flash("Stok pada keranjang sudah tidak tersedia.", "error")
            return redirect(url_for("sales"))
        subtotal = Decimal("0")
        total_discount = Decimal("0")
        for item in items:
            line_subtotal = Decimal(str(item["selling_price"])) * item["cart_quantity"]
            line_discount = (
                line_subtotal * Decimal(str(item["discount_percent"])) / Decimal("100")
            ).quantize(Decimal("0.01"))
            item["line_subtotal"] = line_subtotal
            item["line_discount"] = line_discount
            item["line_total"] = line_subtotal - line_discount
            subtotal += line_subtotal
            total_discount += line_discount
        return render_template(
            "cashier/checkout.html",
            items=items,
            subtotal=subtotal,
            total_discount=total_discount,
            total=subtotal - total_discount,
        )

    payment_method = request.form.get("payment_method", "").lower()
    if payment_method not in ("qris", "transfer", "cash"):
        flash("Pilih metode pembayaran yang tersedia.", "error")
        return redirect(url_for("checkout"))

    conn = db()
    try:
        with conn.cursor() as cur:
            batch_ids = [int(item["batch_id"]) for item in cart]
            cur.execute(
                """SELECT b.*,p.selling_price,p.product_name
                   FROM product_batches b JOIN products p USING(id_product)
                   WHERE b.id_batch = ANY(%s)
                   ORDER BY b.id_batch FOR UPDATE OF b""",
                (batch_ids,),
            )
            locked_batches = {row["id_batch"]: row for row in cur.fetchall()}
            prepared = []
            total = Decimal("0")
            for cart_item in cart:
                batch_id = int(cart_item["batch_id"])
                qty = int(cart_item["quantity"])
                batch = locked_batches.get(batch_id)
                if (
                    not batch
                    or batch["expiry_date"] < date.today()
                    or qty <= 0
                    or qty > batch["remaining_stock"]
                ):
                    raise ValueError("Stok tidak cukup atau batch sudah kedaluwarsa. Periksa kembali keranjang.")
                days = (batch["expiry_date"] - date.today()).days
                cur.execute(
                    """SELECT discount_percent FROM discount_rules
                       WHERE id_product=%s AND %s BETWEEN min_days AND max_days
                       ORDER BY discount_percent DESC LIMIT 1""",
                    (batch["id_product"], days),
                )
                rule = cur.fetchone()
                discount_pct = Decimal(str(rule["discount_percent"])) if rule else Decimal("0")
                subtotal = Decimal(str(batch["selling_price"])) * qty
                discount_amount = (subtotal * discount_pct / Decimal("100")).quantize(Decimal("0.01"))
                line_total = subtotal - discount_amount
                total += line_total
                prepared.append((batch_id, qty, discount_amount, line_total))
            cur.execute(
                """INSERT INTO sales(id_user,total,payment_method)
                   VALUES(%s,%s,%s) RETURNING id_sale""",
                (session["user"]["id"], total, payment_method),
            )
            sale_id = cur.fetchone()["id_sale"]
            for batch_id, qty, discount_amount, line_total in prepared:
                cur.execute(
                    """INSERT INTO sale_details(id_sale,id_batch,quantity,discount)
                       VALUES(%s,%s,%s,%s)""",
                    (sale_id, batch_id, qty, discount_amount),
                )
                cur.execute(
                    "UPDATE product_batches SET remaining_stock=remaining_stock-%s WHERE id_batch=%s",
                    (qty, batch_id),
                )
                cur.execute(
                    """INSERT INTO stock_movements(id_batch,movement_type,quantity,notes)
                       VALUES(%s,'OUT',%s,'Stok keluar karena penjualan')""",
                    (batch_id, qty),
                )
        conn.commit()
        session.pop("cart", None)
        flash(f"Transaksi #{sale_id} berhasil. Total bayar: Rp {total:,.0f}", "success")
    except Exception as e:
        conn.rollback()
        flash(str(e), "error")
    finally:
        conn.close()
    return redirect(url_for("sales"))


@app.cli.command("expire-stock")
def expire_stock_command():
    """Jalankan pemeriksaan batch expired secara manual/terjadwal."""
    expire_stock()
    print("Pemeriksaan stok expired selesai.")


if __name__ == "__main__":
    app.run(host=CASHIER_HOST, port=CASHIER_PORT, debug=DEBUG)
