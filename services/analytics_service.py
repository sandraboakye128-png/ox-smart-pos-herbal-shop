from database.db import get_connection, return_connection
from datetime import datetime, timedelta, date


def get_summary_multi(period="daily", start_date=None, end_date=None):
    """Get sales summary for period or custom date range.

    ✅ FIXED: header totals (SUM of s.total / s.discount / s.profit) are now
    aggregated from the `sales` table WITHOUT joining `sales_items`.
    The old code used LEFT JOIN sales_items and then SUM(s.total) — which
    counted each multi-item sale N times (N = number of items in the sale),
    inflating total sales, discount and profit by the average item count
    per receipt. Items_sold is fetched in a separate query where only
    si.quantity is aggregated (safe to join).
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()

        # Build the WHERE clause once, reused for both queries below
        where_clause = "WHERE s.reversed = 0"
        params = []

        if start_date and end_date:
            where_clause += " AND s.date::date BETWEEN %s AND %s"
            params = [start_date, end_date]
        elif period == "daily":
            where_clause += " AND s.date::date = CURRENT_DATE"
        elif period == "weekly":
            where_clause += " AND s.date >= CURRENT_DATE - INTERVAL '6 days'"
        elif period == "monthly":
            where_clause += " AND EXTRACT(YEAR FROM s.date) = EXTRACT(YEAR FROM CURRENT_DATE)"
            where_clause += " AND EXTRACT(MONTH FROM s.date) = EXTRACT(MONTH FROM CURRENT_DATE)"
        elif period == "yearly":
            where_clause += " AND EXTRACT(YEAR FROM s.date) = EXTRACT(YEAR FROM CURRENT_DATE)"
        elif period == "all":
            pass  # no extra filter — all non-reversed sales
        else:
            # Default to daily
            where_clause += " AND s.date::date = CURRENT_DATE"

        # ---- Query 1: header totals — NO join, one row per sale, no inflation ----
        cursor.execute(f"""
            SELECT 
                COALESCE(SUM(s.total), 0),
                COALESCE(SUM(s.discount), 0),
                COALESCE(SUM(s.profit), 0)
            FROM sales s
            {where_clause}
        """, params)
        header = cursor.fetchone()
        total_sales = float(header[0] if header[0] is not None else 0)
        total_discount = float(header[1] if header[1] is not None else 0)
        total_profit = float(header[2] if header[2] is not None else 0)

        # ---- Query 2: items_sold — join is fine, only si.quantity is aggregated ----
        cursor.execute(f"""
            SELECT COALESCE(SUM(si.quantity), 0)
            FROM sales_items si
            JOIN sales s ON si.sale_id = s.id
            {where_clause}
        """, params)
        items_row = cursor.fetchone()
        items_sold = int(items_row[0] if items_row[0] is not None else 0)

        # Preserved original return shape (position 4 duplicates position 2)
        return (items_sold, total_sales, total_discount, total_sales, total_profit)
    finally:
        try:
            conn.rollback()
        except:
            pass
        return_connection(conn)


def get_top_products_multi(period="daily", limit=10, start_date=None, end_date=None):
    """Get top selling products for period or custom range.

    No changes to SQL — each row in the original query is one (product, sale_item)
    pair, so SUM(si.quantity) grouped by product is correct.
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()

        if start_date and end_date:
            cursor.execute("""
                SELECT 
                    p.name, 
                    COALESCE(p.brand, '') as brand, 
                    COALESCE(p.category, '') as category, 
                    COALESCE(SUM(si.quantity), 0) as qty
                FROM sales_items si
                JOIN sales s ON si.sale_id = s.id
                JOIN products p ON p.id = si.product_id
                WHERE s.date::date BETWEEN %s AND %s
                AND s.reversed = 0
                AND NOT EXISTS (
                    SELECT 1 FROM deleted_products dp 
                    WHERE dp.product_id = p.id 
                    AND dp.action = 'PERMANENTLY DELETED' 
                    AND dp.source = 'product'
                )
                GROUP BY si.product_id, p.name, p.brand, p.category
                ORDER BY qty DESC
                LIMIT %s
            """, (start_date, end_date, limit))
        elif period == "weekly":
            cursor.execute("""
                SELECT 
                    p.name, 
                    COALESCE(p.brand, '') as brand, 
                    COALESCE(p.category, '') as category, 
                    COALESCE(SUM(si.quantity), 0) as qty
                FROM sales_items si
                JOIN sales s ON si.sale_id = s.id
                JOIN products p ON p.id = si.product_id
                WHERE s.date >= CURRENT_DATE - INTERVAL '6 days'
                AND s.reversed = 0
                AND NOT EXISTS (
                    SELECT 1 FROM deleted_products dp 
                    WHERE dp.product_id = p.id 
                    AND dp.action = 'PERMANENTLY DELETED' 
                    AND dp.source = 'product'
                )
                GROUP BY si.product_id, p.name, p.brand, p.category
                ORDER BY qty DESC
                LIMIT %s
            """, (limit,))
        elif period == "monthly":
            cursor.execute("""
                SELECT 
                    p.name, 
                    COALESCE(p.brand, '') as brand, 
                    COALESCE(p.category, '') as category, 
                    COALESCE(SUM(si.quantity), 0) as qty
                FROM sales_items si
                JOIN sales s ON si.sale_id = s.id
                JOIN products p ON p.id = si.product_id
                WHERE EXTRACT(YEAR FROM s.date) = EXTRACT(YEAR FROM CURRENT_DATE)
                AND EXTRACT(MONTH FROM s.date) = EXTRACT(MONTH FROM CURRENT_DATE)
                AND s.reversed = 0
                AND NOT EXISTS (
                    SELECT 1 FROM deleted_products dp 
                    WHERE dp.product_id = p.id 
                    AND dp.action = 'PERMANENTLY DELETED' 
                    AND dp.source = 'product'
                )
                GROUP BY si.product_id, p.name, p.brand, p.category
                ORDER BY qty DESC
                LIMIT %s
            """, (limit,))
        elif period == "yearly":
            cursor.execute("""
                SELECT 
                    p.name, 
                    COALESCE(p.brand, '') as brand, 
                    COALESCE(p.category, '') as category, 
                    COALESCE(SUM(si.quantity), 0) as qty
                FROM sales_items si
                JOIN sales s ON si.sale_id = s.id
                JOIN products p ON p.id = si.product_id
                WHERE EXTRACT(YEAR FROM s.date) = EXTRACT(YEAR FROM CURRENT_DATE)
                AND s.reversed = 0
                AND NOT EXISTS (
                    SELECT 1 FROM deleted_products dp 
                    WHERE dp.product_id = p.id 
                    AND dp.action = 'PERMANENTLY DELETED' 
                    AND dp.source = 'product'
                )
                GROUP BY si.product_id, p.name, p.brand, p.category
                ORDER BY qty DESC
                LIMIT %s
            """, (limit,))
        elif period == "all":
            cursor.execute("""
                SELECT 
                    p.name, 
                    COALESCE(p.brand, '') as brand, 
                    COALESCE(p.category, '') as category, 
                    COALESCE(SUM(si.quantity), 0) as qty
                FROM sales_items si
                JOIN sales s ON si.sale_id = s.id
                JOIN products p ON p.id = si.product_id
                WHERE s.reversed = 0
                AND NOT EXISTS (
                    SELECT 1 FROM deleted_products dp 
                    WHERE dp.product_id = p.id 
                    AND dp.action = 'PERMANENTLY DELETED' 
                    AND dp.source = 'product'
                )
                GROUP BY si.product_id, p.name, p.brand, p.category
                ORDER BY qty DESC
                LIMIT %s
            """, (limit,))
        else:  # daily
            cursor.execute("""
                SELECT 
                    p.name, 
                    COALESCE(p.brand, '') as brand, 
                    COALESCE(p.category, '') as category, 
                    COALESCE(SUM(si.quantity), 0) as qty
                FROM sales_items si
                JOIN sales s ON si.sale_id = s.id
                JOIN products p ON p.id = si.product_id
                WHERE s.date::date = CURRENT_DATE
                AND s.reversed = 0
                AND NOT EXISTS (
                    SELECT 1 FROM deleted_products dp 
                    WHERE dp.product_id = p.id 
                    AND dp.action = 'PERMANENTLY DELETED' 
                    AND dp.source = 'product'
                )
                GROUP BY si.product_id, p.name, p.brand, p.category
                ORDER BY qty DESC
                LIMIT %s
            """, (limit,))

        data = cursor.fetchall()
        return data
    finally:
        try:
            conn.rollback()
        except:
            pass
        return_connection(conn)


def get_sales_trend_multi(period="daily", start_date=None, end_date=None):
    """Get sales trend data for chart.

    No changes to SQL — queries only the `sales` table (no join), so sums
    are per-sale and correct.
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()

        if start_date and end_date:
            cursor.execute("""
                SELECT 
                    s.date::date as label,
                    COALESCE(SUM(s.total), 0) as sales_total,
                    COALESCE(SUM(s.profit), 0) as profit_total
                FROM sales s
                WHERE s.date::date BETWEEN %s AND %s
                AND s.reversed = 0
                GROUP BY s.date::date
                ORDER BY label ASC
            """, (start_date, end_date))
        elif period == "weekly":
            cursor.execute("""
                SELECT 
                    s.date::date as label,
                    COALESCE(SUM(s.total), 0) as sales_total,
                    COALESCE(SUM(s.profit), 0) as profit_total
                FROM sales s
                WHERE s.date >= CURRENT_DATE - INTERVAL '6 days'
                AND s.reversed = 0
                GROUP BY s.date::date
                ORDER BY label ASC
            """)
        elif period == "monthly":
            cursor.execute("""
                SELECT 
                    s.date::date as label,
                    COALESCE(SUM(s.total), 0) as sales_total,
                    COALESCE(SUM(s.profit), 0) as profit_total
                FROM sales s
                WHERE EXTRACT(YEAR FROM s.date) = EXTRACT(YEAR FROM CURRENT_DATE)
                AND EXTRACT(MONTH FROM s.date) = EXTRACT(MONTH FROM CURRENT_DATE)
                AND s.reversed = 0
                GROUP BY s.date::date
                ORDER BY label ASC
            """)
        elif period == "yearly":
            cursor.execute("""
                SELECT 
                    DATE_TRUNC('month', s.date) as label,
                    COALESCE(SUM(s.total), 0) as sales_total,
                    COALESCE(SUM(s.profit), 0) as profit_total
                FROM sales s
                WHERE EXTRACT(YEAR FROM s.date) = EXTRACT(YEAR FROM CURRENT_DATE)
                AND s.reversed = 0
                GROUP BY DATE_TRUNC('month', s.date)
                ORDER BY label ASC
            """)
        elif period == "all":
            cursor.execute("""
                SELECT 
                    DATE_TRUNC('month', s.date) as label,
                    COALESCE(SUM(s.total), 0) as sales_total,
                    COALESCE(SUM(s.profit), 0) as profit_total
                FROM sales s
                WHERE s.reversed = 0
                GROUP BY DATE_TRUNC('month', s.date)
                ORDER BY label ASC
                LIMIT 24
            """)
        else:  # daily
            cursor.execute("""
                SELECT 
                    s.date::date as label,
                    COALESCE(SUM(s.total), 0) as sales_total,
                    COALESCE(SUM(s.profit), 0) as profit_total
                FROM sales s
                WHERE s.date::date = CURRENT_DATE
                AND s.reversed = 0
                GROUP BY s.date::date
                ORDER BY label ASC
            """)

        rows = cursor.fetchall()

        result = []
        for row in rows:
            label = row[0]
            if period in ['yearly', 'all']:
                if hasattr(label, 'strftime'):
                    label = label.strftime('%b %Y')
                else:
                    label = str(label)
            else:
                if hasattr(label, 'strftime'):
                    label = label.strftime('%Y-%m-%d')
                else:
                    label = str(label)

            result.append({
                'label': str(label),
                'sales': float(row[1]),
                'profit': float(row[2])
            })

        return result
    finally:
        try:
            conn.rollback()
        except:
            pass
        return_connection(conn)