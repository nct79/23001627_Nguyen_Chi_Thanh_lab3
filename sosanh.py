import datetime
import sqlite3
import statistics
import sys
import time
from pathlib import Path

DEFAULT_DB = "nyc_taxi_batch.sqlite"
N_RUNS = 3  # Số lần lặp lại mỗi câu truy vấn để lấy thời gian trung bình


def get_target_dates(cur: sqlite3.Cursor) -> tuple[str, str]:
    row = cur.execute(
        "SELECT substr(pickup_datetime, 1, 10) FROM trips WHERE pickup_datetime IS NOT NULL LIMIT 1;"
    ).fetchone()
    base_date = datetime.date.fromisoformat(row[0])
    # Ưu tiên lấy ngày 14 của tháng dữ liệu nếu có, nếu không thì lấy ngày đầu tiên tìm thấy
    mid_month = base_date.replace(day=14).isoformat()
    has_mid = cur.execute(
        "SELECT 1 FROM trips WHERE pickup_datetime >= ? AND pickup_datetime < ? LIMIT 1;",
        (mid_month, (base_date.replace(day=15)).isoformat()),
    ).fetchone()
    target = mid_month if has_mid else base_date.isoformat()
    next_day = (datetime.date.fromisoformat(target) + datetime.timedelta(days=1)).isoformat()
    return target, next_day


def get_query_plan(cur: sqlite3.Cursor, sql: str) -> str:
    rows = cur.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
    return "\n".join(f"      -> {r[3]}" for r in rows)


def measure(cur: sqlite3.Cursor, sql: str, runs: int) -> tuple[float, list]:
    res = cur.execute(sql).fetchall()  # Chạy nháp 1 lần làm nóng cache
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        res = cur.execute(sql).fetchall()
        times.append((time.perf_counter() - t0) * 1000.0)
    return statistics.mean(times), res


def main() -> None:
    db_path = Path(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DB)
    if not db_path.exists():
        print(f"[LỖI] Không tìm thấy file: {db_path.resolve()}")
        return

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()

    total_rows = cur.execute("SELECT COUNT(*) FROM trips;").fetchone()[0]
    d1, d2 = get_target_dates(cur)
    print(f"Database: {db_path.name} | Tổng số bản ghi `trips`: {total_rows:,} dòng\n")

    print("Đang tạo Covering Index phục vụ tối ưu (mất khoảng 15-30 giây ở lần đầu)...")
    t_idx = time.perf_counter()
    cur.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_trips_pickup_amount
            ON trips(pickup_datetime, total_amount);
        CREATE INDEX IF NOT EXISTS idx_trips_pu_amount
            ON trips(pu_location_id, total_amount);
        CREATE INDEX IF NOT EXISTS idx_trips_vendor_pu_amount
            ON trips(vendor_id, pu_location_id, total_amount);
        """
    )
    conn.commit()
    print(f"Đã sẵn sàng Index ({time.perf_counter() - t_idx:.2f} giây).\n")

    pairs = [
        {
            "clause": "WHERE",
            "title": "1. TỐI ƯU MỆNH ĐỀ WHERE (Tránh bọc hàm lên cột Index)",
            "slow_label": "Chưa tối ưu (Non-SARGable: dùng substr trên cột Index)",
            "slow_sql": f"""
                SELECT COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
                FROM trips
                WHERE substr(pickup_datetime, 1, 10) = '{d1}';
            """,
            "fast_label": "Đã tối ưu (SARGable: lọc theo khoảng >= và <)",
            "fast_sql": f"""
                SELECT COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
                FROM trips
                WHERE pickup_datetime >= '{d1}'
                  AND pickup_datetime < '{d2}';
            """,
        },
        {
            "clause": "GROUP BY",
            "title": "2. TỐI ƯU MỆNH ĐỀ GROUP BY (Gom nhóm trực tiếp trên cột Index)",
            "slow_label": "Chưa tối ưu (Biểu thức pu_location_id + 0 gây TEMP B-TREE)",
            "slow_sql": """
                SELECT pu_location_id, COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
                FROM trips
                GROUP BY pu_location_id + 0
                ORDER BY pu_location_id;
            """,
            "fast_label": "Đã tối ưu (GROUP BY pu_location_id dùng Covering Index)",
            "fast_sql": """
                SELECT pu_location_id, COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
                FROM trips
                GROUP BY pu_location_id
                ORDER BY pu_location_id;
            """,
        },
        {
            "clause": "HAVING",
            "title": "3. TỐI ƯU MỆNH ĐỀ HAVING (Đẩy điều kiện lọc dòng lên WHERE)",
            "slow_label": "Chưa tối ưu (Lọc vendor_id = 2 sau khi gom nhóm ở HAVING)",
            "slow_sql": """
                SELECT pu_location_id, vendor_id, COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
                FROM trips
                GROUP BY pu_location_id, vendor_id
                HAVING vendor_id = 2 AND COUNT(*) > 1000
                ORDER BY pu_location_id;
            """,
            "fast_label": "Đã tối ưu (Lọc vendor_id = 2 trước ở WHERE, giữ COUNT(*) > 1000 ở HAVING)",
            "fast_sql": """
                SELECT pu_location_id, vendor_id, COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
                FROM trips
                WHERE vendor_id = 2
                GROUP BY pu_location_id, vendor_id
                HAVING COUNT(*) > 1000
                ORDER BY pu_location_id;
            """,
        },
    ]

    summary = []
    print("=" * 82)
    for p in pairs:
        print(f"\n{p['title']}")
        print("-" * 82)

        slow_ms, slow_res = measure(cur, p["slow_sql"], N_RUNS)
        fast_ms, fast_res = measure(cur, p["fast_sql"], N_RUNS)
        same_output = slow_res == fast_res
        speedup = slow_ms / fast_ms if fast_ms > 0 else 0.0

        print(f"[A] {p['slow_label']}")
        print(f"    Thời gian TB ({N_RUNS} lần): {slow_ms:8.2f} ms | Số dòng trả về: {len(slow_res)}")
        print("    EXPLAIN QUERY PLAN:")
        print(get_query_plan(cur, p["slow_sql"]))

        print(f"\n[B] {p['fast_label']}")
        print(f"    Thời gian TB ({N_RUNS} lần): {fast_ms:8.2f} ms | Số dòng trả về: {len(fast_res)}")
        print("    EXPLAIN QUERY PLAN:")
        print(get_query_plan(cur, p["fast_sql"]))

        print(f"\n>>> Output giống nhau 100%: {same_output} | Tốc độ cải thiện: {speedup:.2f}x")
        print(f">>> Mẫu kết quả (3 dòng đầu): {slow_res[:3]}")
        print("=" * 82)

        summary.append((p["clause"], slow_ms, fast_ms, speedup, same_output))

    print("\nBẢNG TỔNG HỢP HIỆU NĂNG:")
    print(f"{'Mệnh đề':<12} | {'Chưa tối ưu (ms)':>18} | {'Đã tối ưu (ms)':>16} | {'Nhanh hơn':>10} | {'Khớp Output':>12}")
    print("-" * 82)
    for clause, s_ms, f_ms, sp, ok in summary:
        print(f"{clause:<12} | {s_ms:>18.2f} | {f_ms:>16.2f} | {sp:>9.2f}x | {str(ok):>12}")

    conn.close()


if __name__ == "__main__":
    main()
    