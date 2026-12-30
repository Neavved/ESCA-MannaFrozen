import psycopg2
from flask import flash, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash

from shared.auth import create_base_app, roles
from shared.config import ADMIN_HOST, ADMIN_PORT, DEBUG
from shared.db import db, expire_stock, query

app = create_base_app(
    allowed_roles=("admin",),
    app_name="admin",
    dashboard_endpoint="admin_dashboard",
    enable_expiry_check=False,
)


@app.route("/admin/dashboard")
@roles("admin")
def admin_dashboard():
    stats = query("""
        SELECT (SELECT COUNT(*) FROM products) AS products,
          (SELECT COALESCE(SUM(remaining_stock),0) FROM product_batches WHERE expiry_date >= CURRENT_DATE) AS stock,
          (SELECT COUNT(*) FROM product_batches WHERE remaining_stock > 0 AND expiry_date BETWEEN CURRENT_DATE AND CURRENT_DATE + 7) AS expiring,
          (SELECT COUNT(*) FROM sales WHERE sale_date::date=CURRENT_DATE) AS sales_today,
          (SELECT COALESCE(SUM(total),0) FROM sales WHERE sale_date::date=CURRENT_DATE) AS revenue,
          (SELECT COUNT(*) FROM users WHERE role='cashier' AND is_active=TRUE) AS cashiers
    """, one=True)
    batches = query("""SELECT b.id_batch,p.product_name,b.expiry_date,b.remaining_stock,
          (b.expiry_date-CURRENT_DATE) AS days_left
        FROM product_batches b JOIN products p USING(id_product)
        WHERE b.remaining_stock>0 AND b.expiry_date<=CURRENT_DATE+30
        ORDER BY b.expiry_date LIMIT 8""")

    chart_periods = {
        "day": ("day", "6 days", "1 day", "DD Mon", "HARIAN"),
        "week": ("week", "7 weeks", "1 week", "DD Mon", "MINGGUAN"),
        "month": ("month", "11 months", "1 month", "Mon YYYY", "BULANAN"),
        "year": ("year", "4 years", "1 year", "YYYY", "TAHUNAN"),
    }
    period = request.args.get("period", "day")
    if period not in chart_periods:
        period = "day"
    unit, lookback, step, label_format, period_label = chart_periods[period]
    revenue_rows = query(f"""
        SELECT to_char(d.period_start, %s) AS label,
               COALESCE(SUM(s.total),0) AS revenue
        FROM generate_series(
            date_trunc('{unit}', CURRENT_DATE) - interval '{lookback}',
            date_trunc('{unit}', CURRENT_DATE),
            interval '{step}'
        ) AS d(period_start)
        LEFT JOIN sales s
          ON date_trunc('{unit}', s.sale_date) = d.period_start
        GROUP BY d.period_start
        ORDER BY d.period_start
    """, (label_format,))

    top_products = query("""SELECT p.product_name, COALESCE(SUM(sd.quantity),0) AS qty
        FROM sale_details sd JOIN product_batches b USING(id_batch)
        JOIN products p USING(id_product) JOIN sales s USING(id_sale)
        WHERE s.sale_date >= CURRENT_DATE-30
        GROUP BY p.id_product,p.product_name ORDER BY qty DESC LIMIT 5""")
    recent = query("""SELECT s.id_sale,s.sale_date,s.total,s.payment_method,u.username
        FROM sales s JOIN users u USING(id_user)
        ORDER BY s.id_sale DESC LIMIT 10""")
    return render_template(
        "admin/admin_dashboard.html",
        stats=stats,
        batches=batches,
        chart_labels=[r["label"] for r in revenue_rows],
        chart_values=[float(r["revenue"]) for r in revenue_rows],
        chart_period=period,
        chart_period_label=period_label,
        product_labels=[r["product_name"] for r in top_products],
        product_values=[int(r["qty"]) for r in top_products],
        recent=recent,
    )


@app.route("/products", methods=["GET", "POST"])
@roles("admin")
def products():
    if request.method == "POST":
        barcode = request.form.get("barcode", "").strip()
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO products(id_category,product_name,selling_price)
                       VALUES(%s,%s,%s) RETURNING id_product""",
                    (request.form["category"], request.form["name"], request.form["price"]),
                )
                product_id = cur.fetchone()["id_product"]
                if barcode:
                    cur.execute(
                        "INSERT INTO product_barcodes(id_product, barcode) VALUES(%s, %s)",
                        (product_id, barcode),
                    )
            conn.commit()
            flash("Produk berhasil ditambahkan.", "success")
        except psycopg2.errors.UniqueViolation:
            conn.rollback()
            flash(f"Barcode '{barcode}' sudah digunakan oleh produk lain.", "error")
        finally:
            conn.close()
        return redirect(url_for("products"))
    rows = query("""SELECT p.*,c.category_name,
                    COALESCE((SELECT string_agg(pb.barcode, ', ' ORDER BY pb.id_barcode)
                      FROM product_barcodes pb WHERE pb.id_product=p.id_product), '') AS barcodes
                    FROM products p
                    LEFT JOIN categories c USING(id_category) ORDER BY p.id_product DESC""")
    categories = query("SELECT * FROM categories ORDER BY category_name")
    return render_template("admin/products.html", rows=rows, categories=categories)


@app.route("/products/<int:item_id>/edit", methods=["GET", "POST"])
@roles("admin")
def edit_product(item_id):
    if request.method == "POST":
        query(
            """UPDATE products SET id_category=%s,product_name=%s,selling_price=%s
               WHERE id_product=%s""",
            (request.form["category"], request.form["name"], request.form["price"], item_id),
            commit=True,
        )
        flash("Produk diperbarui.", "success")
        return redirect(url_for("products"))
    item = query("SELECT * FROM products WHERE id_product=%s", (item_id,), one=True)
    categories = query("SELECT * FROM categories ORDER BY category_name")
    barcodes = query(
        "SELECT * FROM product_barcodes WHERE id_product=%s ORDER BY id_barcode DESC",
        (item_id,),
    )
    return render_template("admin/edit_product.html", item=item, categories=categories, barcodes=barcodes)


@app.route("/products/<int:item_id>/barcodes", methods=["POST"])
@roles("admin")
def add_product_barcode(item_id):
    barcode = request.form.get("barcode", "").strip()
    label = request.form.get("label", "").strip() or None
    if not barcode:
        flash("Barcode tidak boleh kosong.", "error")
        return redirect(url_for("edit_product", item_id=item_id))
    try:
        query(
            "INSERT INTO product_barcodes(id_product, barcode, label) VALUES(%s, %s, %s)",
            (item_id, barcode, label),
            commit=True,
        )
        flash(f"Barcode '{barcode}' berhasil ditambahkan.", "success")
    except psycopg2.errors.UniqueViolation:
        flash(f"Barcode '{barcode}' sudah digunakan oleh produk lain.", "error")
    return redirect(url_for("edit_product", item_id=item_id))


@app.route("/products/<int:item_id>/barcodes/<int:barcode_id>/delete", methods=["POST"])
@roles("admin")
def delete_product_barcode(item_id, barcode_id):
    query(
        "DELETE FROM product_barcodes WHERE id_barcode=%s AND id_product=%s",
        (barcode_id, item_id),
        commit=True,
    )
    flash("Barcode dihapus.", "success")
    return redirect(url_for("edit_product", item_id=item_id))


@app.route("/products/<int:item_id>/delete", methods=["POST"])
@roles("admin")
def delete_product(item_id):
    try:
        query("DELETE FROM products WHERE id_product=%s", (item_id,), commit=True)
        flash("Produk dihapus.", "success")
    except psycopg2.errors.ForeignKeyViolation:
        flash("Produk tidak bisa dihapus karena sudah memiliki riwayat transaksi/stok.", "error")
    return redirect(url_for("products"))


@app.route("/categories", methods=["GET", "POST"])
@roles("admin")
def categories():
    if request.method == "POST":
        query("INSERT INTO categories(category_name) VALUES(%s)", (request.form["name"],), commit=True)
        return redirect(url_for("categories"))
    rows = query("SELECT * FROM categories ORDER BY id_category DESC")
    return render_template(
        "admin/simple_crud.html",
        title="Kategori",
        rows=rows,
        field="category_name",
        add_url=url_for("categories"),
        delete_base="/categories",
        edit_base="/categories",
        show_edit=False,
    )


@app.route("/categories/<int:item_id>/delete", methods=["POST"])
@roles("admin")
def delete_category(item_id):
    query("DELETE FROM categories WHERE id_category=%s", (item_id,), commit=True)
    return redirect(url_for("categories"))


@app.route("/suppliers", methods=["GET", "POST"])
@roles("admin")
def suppliers():
    if request.method == "POST":
        query(
            "INSERT INTO suppliers(supplier_name,phone) VALUES(%s,%s)",
            (request.form["name"], request.form.get("phone", "")),
            commit=True,
        )
        return redirect(url_for("suppliers"))
    rows = query("SELECT * FROM suppliers ORDER BY id_supplier DESC")
    return render_template("admin/suppliers.html", rows=rows)


@app.route("/suppliers/<int:item_id>/delete", methods=["POST"])
@roles("admin")
def delete_supplier(item_id):
    query("DELETE FROM suppliers WHERE id_supplier=%s", (item_id,), commit=True)
    return redirect(url_for("suppliers"))


@app.route("/discounts", methods=["GET", "POST"])
@roles("admin")
def discounts():
    if request.method == "POST":
        query(
            """INSERT INTO discount_rules(id_product,min_days,max_days,discount_percent)
               VALUES(%s,%s,%s,%s)""",
            (request.form["product"], request.form["min_days"], request.form["max_days"], request.form["discount"]),
            commit=True,
        )
        return redirect(url_for("discounts"))
    rows = query("""SELECT d.*,p.product_name FROM discount_rules d
                    JOIN products p USING(id_product) ORDER BY d.min_days""")
    products_list = query("SELECT * FROM products ORDER BY product_name")
    return render_template("admin/discounts.html", rows=rows, products=products_list)


@app.route("/discounts/<int:item_id>/delete", methods=["POST"])
@roles("admin")
def delete_discount(item_id):
    query("DELETE FROM discount_rules WHERE id_rule=%s", (item_id,), commit=True)
    return redirect(url_for("discounts"))


@app.route("/purchases", methods=["GET", "POST"])
@roles("admin")
def purchases():
    if request.method == "POST":
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO purchases(id_supplier,id_user) VALUES(%s,%s) RETURNING id_purchase",
                    (request.form["supplier"], session["user"]["id"]),
                )
                purchase_id = cur.fetchone()["id_purchase"]
                cur.execute(
                    """INSERT INTO product_batches(id_product,id_purchase,expiry_date,initial_stock,remaining_stock)
                       VALUES(%s,%s,%s,%s,%s) RETURNING id_batch""",
                    (request.form["product"], purchase_id, request.form["expiry"],
                     request.form["quantity"], request.form["quantity"]),
                )
                batch_id = cur.fetchone()["id_batch"]
                cur.execute(
                    """INSERT INTO stock_movements(id_batch,movement_type,quantity,notes)
                       VALUES(%s,'IN',%s,'Stok masuk dari pembelian')""",
                    (batch_id, request.form["quantity"]),
                )
            conn.commit()
            flash("Pembelian dan batch stok berhasil dicatat.", "success")
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return redirect(url_for("purchases"))
    rows = query("""SELECT pu.id_purchase,pu.purchase_date,s.supplier_name,u.username,
                    COUNT(b.id_batch) AS batch_count
                    FROM purchases pu JOIN suppliers s USING(id_supplier)
                    JOIN users u USING(id_user) LEFT JOIN product_batches b USING(id_purchase)
                    GROUP BY pu.id_purchase,s.supplier_name,u.username ORDER BY pu.id_purchase DESC""")
    suppliers_list = query("SELECT * FROM suppliers ORDER BY supplier_name")
    products_list = query("SELECT * FROM products ORDER BY product_name")
    return render_template("admin/purchases.html", rows=rows, suppliers=suppliers_list, products=products_list)


@app.route("/stock")
@roles("admin")
def stock():
    rows = query("""SELECT b.*,p.product_name,
                    CASE WHEN b.expiry_date<CURRENT_DATE THEN 'Expired'
                         WHEN b.expiry_date<=CURRENT_DATE+7 THEN 'Segera expired'
                         ELSE 'Aman' END AS status
                    FROM product_batches b JOIN products p USING(id_product)
                    ORDER BY b.expiry_date""")
    return render_template("admin/stock.html", rows=rows)


@app.route("/sales")
@roles("admin")
def sales():
    history = query("""SELECT s.id_sale,s.sale_date,s.total,s.payment_method,u.username
                       FROM sales s JOIN users u USING(id_user)
                       ORDER BY s.id_sale DESC LIMIT 100""")
    return render_template("admin/sales_history.html", history=history)


@app.route("/users", methods=["GET", "POST"])
@roles("admin")
def users():
    if request.method == "POST":
        query(
            """INSERT INTO users(username,password_hash,role)
               VALUES(%s,%s,%s)""",
            (request.form["username"], generate_password_hash(request.form["password"]), request.form["role"]),
            commit=True,
        )
        return redirect(url_for("users"))
    rows = query("SELECT id_user,username,role,is_active FROM users ORDER BY id_user")
    return render_template("admin/users.html", rows=rows)


@app.route("/users/<int:item_id>/delete", methods=["POST"])
@roles("admin")
def delete_user(item_id):
    if item_id == session["user"]["id"]:
        flash("Anda tidak dapat menonaktifkan akun sendiri.", "error")
    else:
        query("UPDATE users SET is_active=FALSE WHERE id_user=%s", (item_id,), commit=True)
    return redirect(url_for("users"))


@app.cli.command("expire-stock")
def expire_stock_command():
    """Jalankan pemeriksaan batch expired secara manual/terjadwal."""
    expire_stock()
    print("Pemeriksaan stok expired selesai.")


if __name__ == "__main__":
    app.run(host=ADMIN_HOST, port=ADMIN_PORT, debug=DEBUG)
