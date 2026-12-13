from database.db import get_connection, return_connection
from datetime import datetime


# ============================================================
#  HELPERS
# ============================================================

def _f(v):
    """Decimal / str / None -> float (PostgreSQL NUMERIC comes back as Decimal)."""
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _safe_exec(cursor, sql, params=None):
    """
    Run an optional statement inside a SAVEPOINT so that a failure
    (missing table, constraint, ...) never poisons the main transaction.
    """
    cursor.execute("SAVEPOINT sp_safe")
    try:
        cursor.execute(sql, params)
        cursor.execute("RELEASE SAVEPOINT sp_safe")
        return True
    except Exception as e:
        cursor.execute("ROLLBACK TO SAVEPOINT sp_safe")
        cursor.execute("RELEASE SAVEPOINT sp_safe")
        print(f"⚠️ optional cleanup skipped: {e}")
        return False


def recalc_stock(cursor, product_id):
    cursor.execute("""
        SELECT COALESCE(SUM(remaining_quantity), 0)
        FROM purchase_batches
        WHERE product_id = %s AND remaining_quantity > 0
    """, (product_id,))
    stock = cursor.fetchone()[0] or 0
    cursor.execute("UPDATE products SET stock = %s WHERE id = %s", (stock, product_id))
    return stock


def _detach_sales_from_batches(cursor, batch_ids):
    """
    KEEP-HISTORY deletes: sales stay, but they no longer point at a batch that is
    about to disappear (the app already shows such rows as 'DEL').
    This also avoids foreign-key errors on sales_items.batch_id.
    """
    batch_ids = [int(b) for b in batch_ids if b is not None]
    if not batch_ids:
        return
    cursor.execute("UPDATE sales_items SET batch_id = NULL WHERE batch_id = ANY(%s)", (batch_ids,))


def _purge_sale_items(cursor, where_sql, params):
    """
    CLEAN deletes: remove the matching sales_items AND keep the parent sales rows honest.
      - a sale left with no items is deleted
      - a sale left with some items has subtotal / discount / total / profit recalculated
    """
    cursor.execute(f"""
        SELECT sale_id,
               COALESCE(SUM(quantity * selling_price), 0),
               COALESCE(SUM(profit), 0)
        FROM sales_items
        WHERE {where_sql}
        GROUP BY sale_id
    """, params)
    affected = cursor.fetchall()

    cursor.execute(f"DELETE FROM sales_items WHERE {where_sql}", params)

    for sale_id, removed_sub, removed_profit in affected:
        if sale_id is None:
            continue
        cursor.execute("SELECT COUNT(*) FROM sales_items WHERE sale_id = %s", (sale_id,))
        if (cursor.fetchone()[0] or 0) == 0:
            cursor.execute("DELETE FROM sales WHERE id = %s", (sale_id,))
            continue

        cursor.execute("SELECT subtotal, discount, profit FROM sales WHERE id = %s", (sale_id,))
        row = cursor.fetchone()
        if not row:
            continue
        sub, disc, prof = _f(row[0]), _f(row[1]), _f(row[2])
        n_sub = max(sub - _f(removed_sub), 0.0)
        n_disc = disc * (n_sub / sub) if sub > 0 else 0.0
        n_prof = (prof + disc - _f(removed_profit)) - n_disc
        n_total = max(n_sub - n_disc, 0.0)
        cursor.execute("""
            UPDATE sales SET subtotal = %s, discount = %s, total = %s, profit = %s
            WHERE id = %s
        """, (n_sub, n_disc, n_total, n_prof, sale_id))


def _archive_batch_row(cursor, product, batch_row, action, source, batch_id, product_id):
    """Insert one batch snapshot into deleted_products."""
    batch_qty, batch_rem, cost_price, selling_price, discount = batch_row
    cursor.execute("""
        INSERT INTO deleted_products
        (name, brand, cost_price, selling_price, stock, category, discount, action, source,
         batch_id, batch_quantity, batch_remaining, product_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (product[0], product[1], cost_price, selling_price, batch_rem, product[2], discount,
          action, source, batch_id, batch_qty, batch_rem, product_id))


# ============================================================
#  DELETE SINGLE BATCH (KEEPS HISTORY)
# ============================================================
def delete_batch(batch_id):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT product_id, quantity, remaining_quantity, cost_price, selling_price, discount
            FROM purchase_batches WHERE id = %s
        """, (batch_id,))
        batch = cursor.fetchone()
        if not batch:
            return False
        product_id, batch_qty, batch_rem, cost_price, selling_price, discount = batch

        cursor.execute("SELECT name, brand, category FROM products WHERE id = %s", (product_id,))
        product = cursor.fetchone()
        if product:
            _archive_batch_row(cursor, product,
                               (batch_qty, batch_rem, cost_price, selling_price, discount),
                               "BATCH DELETED", "batch", batch_id, product_id)

        _detach_sales_from_batches(cursor, [batch_id])
        cursor.execute("DELETE FROM purchase_batches WHERE id = %s", (batch_id,))
        recalc_stock(cursor, product_id)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        return_connection(conn)


# ============================================================
#  DELETE SINGLE BATCH (CLEAN EVERYTHING)
# ============================================================
def delete_batch_clean_all(batch_id):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT product_id, quantity, remaining_quantity, cost_price, selling_price, discount
            FROM purchase_batches WHERE id = %s
        """, (batch_id,))
        batch = cursor.fetchone()
        if not batch:
            return False
        product_id, batch_qty, batch_rem, cost_price, selling_price, discount = batch

        cursor.execute("SELECT name, brand, category FROM products WHERE id = %s", (product_id,))
        product = cursor.fetchone()
        if product:
            _archive_batch_row(cursor, product,
                               (batch_qty, batch_rem, cost_price, selling_price, discount),
                               "PERMANENTLY DELETED", "batch", batch_id, product_id)

        _purge_sale_items(cursor, "batch_id = %s", (batch_id,))
        _safe_exec(cursor, "DELETE FROM claims WHERE batch_id = %s", (batch_id,))
        _safe_exec(cursor, "DELETE FROM batch_update_history WHERE batch_id = %s", (batch_id,))
        cursor.execute("DELETE FROM purchase_batches WHERE id = %s", (batch_id,))
        recalc_stock(cursor, product_id)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        return_connection(conn)


# ============================================================
#  DELETE FULL PRODUCT (KEEPS HISTORY)
# ============================================================
def delete_product_keep_history(product_id):
    """
    Archives every batch + the product, detaches sales from the batches, removes the batches,
    then removes the product row. If the database refuses to remove the product row (because
    old sales still reference it) the product is kept hidden instead — the 'PRODUCT DELETED'
    marker already hides it everywhere — so the delete never fails.
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT name, brand, cost_price, selling_price, stock, category, discount
            FROM products WHERE id = %s
        """, (product_id,))
        product = cursor.fetchone()
        if not product:
            return False  # already gone

        cursor.execute("""
            SELECT id, quantity, remaining_quantity, cost_price, selling_price, discount
            FROM purchase_batches WHERE product_id = %s
        """, (product_id,))
        batches = cursor.fetchall()

        for b in batches:
            b_id, b_qty, b_rem, b_cost, b_sell, b_disc = b
            _archive_batch_row(cursor, (product[0], product[1], product[5]),
                               (b_qty, b_rem, b_cost, b_sell, b_disc),
                               "BATCH DELETED", "product_delete", b_id, product_id)

        cursor.execute("""
            INSERT INTO deleted_products
            (name, brand, cost_price, selling_price, stock, category, discount, action, source, product_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (*product, "PRODUCT DELETED", "product", product_id))

        _detach_sales_from_batches(cursor, [b[0] for b in batches])
        cursor.execute("DELETE FROM purchase_batches WHERE product_id = %s", (product_id,))

        cursor.execute("SAVEPOINT del_product")
        try:
            cursor.execute("DELETE FROM products WHERE id = %s", (product_id,))
            cursor.execute("RELEASE SAVEPOINT del_product")
        except Exception as e:
            print(f"ℹ️ product #{product_id} kept hidden (still referenced): {e}")
            cursor.execute("ROLLBACK TO SAVEPOINT del_product")
            cursor.execute("RELEASE SAVEPOINT del_product")
            cursor.execute("UPDATE products SET stock = 0 WHERE id = %s", (product_id,))

        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        return_connection(conn)


# ============================================================
#  DELETE PRODUCT (CLEAN EVERYTHING)
# ============================================================
def delete_product_clean_all(product_id):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT name, brand, cost_price, selling_price, stock, category, discount
            FROM products WHERE id = %s
        """, (product_id,))
        product = cursor.fetchone()
        if not product:
            return False

        cursor.execute("""
            INSERT INTO deleted_products
            (name, brand, cost_price, selling_price, stock, category, discount, action, source, product_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (*product, "PERMANENTLY DELETED", "product", product_id))

        cursor.execute("SELECT id FROM purchase_batches WHERE product_id = %s", (product_id,))
        batch_ids = [r[0] for r in cursor.fetchall()]

        _purge_sale_items(cursor, "product_id = %s", (product_id,))
        _safe_exec(cursor, "DELETE FROM claims WHERE product_id = %s", (product_id,))
        if batch_ids:
            _safe_exec(cursor, "DELETE FROM batch_update_history WHERE batch_id = ANY(%s)", (batch_ids,))
        cursor.execute("DELETE FROM purchase_batches WHERE product_id = %s", (product_id,))

        cursor.execute("SAVEPOINT del_product")
        try:
            cursor.execute("DELETE FROM products WHERE id = %s", (product_id,))
            cursor.execute("RELEASE SAVEPOINT del_product")
        except Exception as e:
            # the PERMANENTLY DELETED marker already hides it everywhere
            print(f"ℹ️ product #{product_id} kept hidden (still referenced): {e}")
            cursor.execute("ROLLBACK TO SAVEPOINT del_product")
            cursor.execute("RELEASE SAVEPOINT del_product")
            cursor.execute("UPDATE products SET stock = 0 WHERE id = %s", (product_id,))

        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        return_connection(conn)


# ============================================================
#  UPDATE BATCH (legacy helper, unchanged behaviour)
# ============================================================
def update_product(batch_id, name, brand, category, quantity, cost_price, discount, selling_price, source=None):
    quantity = int(quantity)
    cost_price = float(cost_price)
    discount = float(discount or 0)
    selling_price = float(selling_price)
    source = source or 'Unknown'
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT pb.product_id, pb.quantity, pb.remaining_quantity, pb.cost_price, pb.selling_price, pb.discount,
                   p.name, p.brand, p.category, pb.source
            FROM purchase_batches pb
            JOIN products p ON p.id = pb.product_id
            WHERE pb.id = %s
        """, (batch_id,))
        old = cursor.fetchone()
        if not old:
            raise ValueError("Batch not found")
        (product_id, old_qty, old_rem, old_cost, old_selling, old_disc,
         old_name, old_brand, old_category, old_source) = old

        cursor.execute("""
            INSERT INTO deleted_products
            (name, brand, cost_price, selling_price, stock, category, discount, action, source, batch_id, batch_quantity, batch_remaining, product_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (old_name, old_brand, old_cost, old_selling, old_rem, old_category, old_disc, "UPDATED", "batch", batch_id, old_qty, old_rem, product_id))

        cursor.execute("""
            UPDATE purchase_batches
            SET quantity = %s, remaining_quantity = %s, cost_price = %s, selling_price = %s, discount = %s, date = %s, action = %s, source = %s
            WHERE id = %s
        """, (quantity, quantity, cost_price, selling_price, discount, datetime.now(), "updated", source, batch_id))
        cursor.execute("UPDATE products SET category = %s WHERE id = %s", (category, product_id))
        recalc_stock(cursor, product_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        return_connection(conn)


# ===================== GET ALL PRODUCTS (real sold count) =====================
def get_all_products():
    """
    Products with their batches and claim information.
    Stock is calculated from batches; each batch carries the true sold_quantity from sales_items.
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT 
                p.id as product_id,
                p.name,
                p.brand,
                p.cost_price,
                p.selling_price,
                p.category,
                p.discount,
                pb.id as batch_id,
                pb.quantity as batch_quantity,
                pb.remaining_quantity,
                pb.cost_price as batch_cost,
                pb.selling_price as batch_selling,
                pb.discount as batch_discount,
                pb.date as batch_date,
                COALESCE(pb.is_faulty, FALSE) as is_faulty,
                COALESCE(pb.claimed_quantity, 0) as claimed_quantity,
                COALESCE(c.claim_count, 0) as active_claims_qty,
                COALESCE((
                    SELECT SUM(si.quantity)
                    FROM sales_items si
                    WHERE si.batch_id = pb.id
                ), 0) AS sold_quantity
            FROM products p
            LEFT JOIN purchase_batches pb ON pb.product_id = p.id
            LEFT JOIN (
                SELECT batch_id, SUM(quantity) as claim_count
                FROM claims 
                WHERE status = 'active'
                GROUP BY batch_id
            ) c ON c.batch_id = pb.id
            WHERE EXISTS (
                SELECT 1 FROM purchase_batches pb2 
                WHERE pb2.product_id = p.id
            )
            AND NOT EXISTS (
                SELECT 1 FROM deleted_products dp 
                WHERE dp.product_id = p.id 
                AND dp.action IN ('PERMANENTLY DELETED', 'PRODUCT DELETED')
                AND dp.source = 'product'
            )
            ORDER BY p.id ASC, pb.date ASC
        """)

        rows = cursor.fetchall()

        products_dict = {}
        total_batches = 0

        for r in rows:
            product_id = r[0]
            if product_id not in products_dict:
                products_dict[product_id] = {
                    "product_id": product_id,
                    "name": r[1] or "-",
                    "brand": r[2] or "-",
                    "cost_price": r[3] or 0.0,
                    "selling_price": r[4] or 0.0,
                    "stock": 0,
                    "category": r[5] or "-",
                    "discount": r[6] or 0.0,
                    "batches": [],
                    "total_claimed": 0
                }

            if r[7] is not None:
                total_batches += 1
                active_claims = r[16] or 0
                remaining_qty = int(r[9] or 0)
                claimed_qty = r[15] or 0
                sold_qty_real = int(r[17] or 0)

                batch = {
                    "batch_id": r[7],
                    "quantity": int(r[8] or 0),
                    "remaining_quantity": remaining_qty,
                    "cost_price": float(r[10] or 0),
                    "selling_price": float(r[11] or 0),
                    "discount": float(r[12] or 0),
                    "date": r[13],
                    "is_faulty": r[14] or False,
                    "claimed_quantity": claimed_qty,
                    "active_claims": active_claims,
                    "good_stock": remaining_qty - claimed_qty,
                    "sold_quantity": sold_qty_real
                }
                products_dict[product_id]["batches"].append(batch)
                products_dict[product_id]["stock"] += remaining_qty
                products_dict[product_id]["total_claimed"] += active_claims

        result = list(products_dict.values())

        return {
            "products": result,
            "total_products": len(result),
            "total_batches": total_batches
        }
    except Exception as e:
        print(f"❌ Error in get_all_products: {str(e)}")
        import traceback
        traceback.print_exc()
        return {"products": [], "total_products": 0, "total_batches": 0}
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
        return_connection(conn)


# ---------------- GET DELETED PRODUCTS ----------------
def get_deleted_products():
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, name, brand, cost_price, selling_price, stock, category, discount, action, deleted_at,
                   batch_id, batch_quantity, batch_remaining, product_id, source
            FROM deleted_products
            ORDER BY deleted_at DESC
        """)
        return cursor.fetchall()
    except Exception as e:
        print(f"❌ Error in get_deleted_products: {str(e)}")
        return []
    finally:
        try:
            conn.rollback()
        except Exception:
            pass
        return_connection(conn)


# ---------------- RESTORE ARCHIVED ----------------
def _insert_restored_batch(cursor, batch_id, product_id, qty, rem, cost, selling, disc):
    cursor.execute("""
        INSERT INTO purchase_batches
        (id, product_id, quantity, remaining_quantity, cost_price, selling_price, discount, date, action)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (batch_id, product_id, qty, rem, cost, selling, disc, datetime.now(), "restored"))


def _clear_delete_markers(cursor, product_id):
    """Remove the markers that hide a product (so it shows again after a restore)."""
    if product_id:
        cursor.execute("""
            DELETE FROM deleted_products
            WHERE product_id = %s AND source = 'product' AND action = 'PRODUCT DELETED'
        """, (product_id,))


def restore_archive(archive_id):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM deleted_products WHERE id = %s", (archive_id,))
        row = cursor.fetchone()
        if not row:
            raise ValueError("Archive record not found")

        columns = [desc[0] for desc in cursor.description]
        record = dict(zip(columns, row))

        name = record.get('name')
        brand = record.get('brand')
        category = record.get('category')
        cost_price = record.get('cost_price')
        selling_price = record.get('selling_price')
        stock = record.get('stock')
        discount = record.get('discount')
        source = record.get('source', 'product')
        batch_id = record.get('batch_id')
        batch_qty = record.get('batch_quantity')
        batch_rem = record.get('batch_remaining')
        product_id = record.get('product_id')
        orig_product_id = product_id
        deleted_action = record.get('action')

        if deleted_action == "PERMANENTLY DELETED":
            raise ValueError("This item was permanently deleted and cannot be restored!")

        def find_or_create_product():
            """Existing product by id, else by name+brand, else create a new one."""
            pid = None
            if product_id:
                cursor.execute("SELECT id FROM products WHERE id = %s", (product_id,))
                r = cursor.fetchone()
                if r:
                    pid = r[0]
            if pid is None:
                cursor.execute("SELECT id FROM products WHERE name = %s AND brand = %s", (name, brand))
                r = cursor.fetchone()
                if r:
                    pid = r[0]
            if pid is None:
                cursor.execute("""
                    INSERT INTO products (name, brand, cost_price, selling_price, stock, category, discount)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                """, (name, brand, cost_price, selling_price, 0, category, discount))
                pid = cursor.fetchone()[0]
            return pid

        # ---- 1. an UPDATED batch snapshot (must be checked before the generic batch branch)
        if source == 'batch' and deleted_action == "UPDATED" and batch_id:
            cursor.execute("SELECT id FROM purchase_batches WHERE id = %s", (batch_id,))
            if cursor.fetchone():
                cursor.execute("""
                    UPDATE purchase_batches
                    SET quantity = %s, remaining_quantity = %s, cost_price = %s, selling_price = %s,
                        discount = %s, date = %s, action = %s
                    WHERE id = %s
                """, (batch_qty, batch_rem, cost_price, selling_price, discount, datetime.now(), "restored", batch_id))
                if product_id:
                    recalc_stock(cursor, product_id)
            else:
                product_id = find_or_create_product()
                _insert_restored_batch(cursor, batch_id, product_id, batch_qty, batch_rem, cost_price, selling_price, discount)
                recalc_stock(cursor, product_id)

        # ---- 2. a single deleted batch
        elif source == 'batch' and batch_id:
            product_id = find_or_create_product()
            cursor.execute("SELECT 1 FROM purchase_batches WHERE id = %s", (batch_id,))
            if not cursor.fetchone():
                _insert_restored_batch(cursor, batch_id, product_id, batch_qty, batch_rem, cost_price, selling_price, discount)
            recalc_stock(cursor, product_id)

        # ---- 3. one batch row that came from a whole-product delete -> restore all of that product's batches
        elif source == 'product_delete' and product_id:
            product_id = find_or_create_product()
            cursor.execute("""
                SELECT batch_id, batch_quantity, batch_remaining, cost_price, selling_price, discount
                FROM deleted_products
                WHERE product_id = %s AND source = 'product_delete' AND action = 'BATCH DELETED'
            """, (orig_product_id,))
            for old_batch_id, old_qty, old_rem, old_cost, old_selling, old_disc in cursor.fetchall():
                cursor.execute("SELECT 1 FROM purchase_batches WHERE id = %s", (old_batch_id,))
                if cursor.fetchone():
                    continue
                _insert_restored_batch(cursor, old_batch_id, product_id, old_qty, old_rem, old_cost, old_selling, old_disc)
            recalc_stock(cursor, product_id)

        # ---- 4. the product marker itself
        elif source == 'product' and deleted_action == "PRODUCT DELETED":
            product_id = find_or_create_product()
            cursor.execute("""
                SELECT id, batch_id, batch_quantity, batch_remaining, cost_price, selling_price, discount
                FROM deleted_products
                WHERE product_id = %s AND source = 'product_delete' AND action = 'BATCH DELETED'
            """, (orig_product_id,))
            old_rows = cursor.fetchall()
            restored = 0
            for _dp_id, old_batch_id, old_qty, old_rem, old_cost, old_selling, old_disc in old_rows:
                cursor.execute("SELECT 1 FROM purchase_batches WHERE id = %s", (old_batch_id,))
                if cursor.fetchone():
                    continue
                _insert_restored_batch(cursor, old_batch_id, product_id, old_qty, old_rem, old_cost, old_selling, old_disc)
                restored += 1
            if restored == 0 and (stock or 0) > 0:
                cursor.execute("""
                    INSERT INTO purchase_batches
                    (product_id, quantity, remaining_quantity, cost_price, selling_price, discount, date, action)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """, (product_id, stock, stock, cost_price, selling_price, discount, datetime.now(), "restored"))
            recalc_stock(cursor, product_id)

        else:
            raise ValueError("This archive record cannot be restored.")

        # ---- clean up archive rows + the markers that hide the product
        if source == 'product_delete' and orig_product_id:
            cursor.execute("DELETE FROM deleted_products WHERE product_id = %s AND source = 'product_delete'", (orig_product_id,))
            _clear_delete_markers(cursor, orig_product_id)
        elif source == 'product' and orig_product_id:
            cursor.execute("DELETE FROM deleted_products WHERE product_id = %s AND source = 'product_delete'", (orig_product_id,))
            cursor.execute("DELETE FROM deleted_products WHERE id = %s", (archive_id,))
            _clear_delete_markers(cursor, orig_product_id)
        else:
            cursor.execute("DELETE FROM deleted_products WHERE id = %s", (archive_id,))

        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        return_connection(conn)