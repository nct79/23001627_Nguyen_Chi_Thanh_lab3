# 23001627_Nguyen_Chi_Thanh_lab3
# Dữ liệu đầu vào : 
Dữ liệu hành trình taxi vàng thành phố New York (yellow_tripdata_2024-02.csv), được nạp theo lô (batch insert) vào tệp nyc_taxi_batch.sqlite (dung lượng 1,037,664 KB ~ 1.04 GB).

" nyc_taxi_batch.sqlite "

* Lược đồ cơ sở dữ liệu (3 bảng):
vendors: Danh mục hãng cung cấp (vendor_id, vendor_name).
payment_types: Danh mục phương thức thanh toán (payment_type_id, payment_name).
trips: Bảng dữ liệu sự kiện chính chứa chi tiết các chuyến đi.
# Tối ưu mệnh đề WHERE 
Vấn đề: Bọc hàm substr() quanh cột pickup_datetime khiến SQLite không thể tra cứu nhị phân trên B-Tree Index và buộc phải quét toàn bảng (SCAN trips).
Giải pháp: Chuyển sang so sánh khoảng thời gian trực tiếp trên cột gốc (>= và <) để kích hoạt SEARCH trips USING COVERING INDEX.

-- [A] Chưa tối ưu
SELECT COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
FROM trips
WHERE substr(pickup_datetime, 1, 10) = '2024-02-14';

-- [B] Đã tối ưu
SELECT COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
FROM trips
WHERE pickup_datetime >= '2024-02-14'
  AND pickup_datetime < '2024-02-15';
# Tối ưu mệnh đề GROUP BY 
Vấn đề: Sử dụng biểu thức tính toán pu_location_id + 0 trong GROUP BY phá vỡ thứ tự sắp xếp sẵn của Index, buộc SQLite phải tạo cây tạm (USE TEMP B-TREE FOR GROUP BY).
Giải pháp: Gom nhóm trực tiếp trên cột gốc pu_location_id để đọc tuần tự dữ liệu đã sắp xếp sẵn từ Covering Index.

-- [A] Chưa tối ưu
SELECT pu_location_id, COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
FROM trips
GROUP BY pu_location_id + 0
ORDER BY pu_location_id;

-- [B] Đã tối ưu
SELECT pu_location_id, COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
FROM trips
GROUP BY pu_location_id
ORDER BY pu_location_id;
#  Tối ưu mệnh đề HAVING 
Vấn đề: Đặt điều kiện lọc dòng thông thường (vendor_id = 2) bên trong HAVING khiến hệ thống phải gom nhóm toàn bộ dữ liệu của mọi nhà cung cấp rồi mới loại bỏ kết quả thừa.
Giải pháp: Đẩy điều kiện vendor_id = 2 lên mệnh đề WHERE để thu hẹp tập dữ liệu ngay từ bước quét Index, chỉ giữ điều kiện tổng hợp COUNT(*) > 1000 ở HAVING.

-- [A] Chưa tối ưu
SELECT pu_location_id, vendor_id, COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
FROM trips
GROUP BY pu_location_id, vendor_id
HAVING vendor_id = 2 AND COUNT(*) > 1000
ORDER BY pu_location_id;

-- [B] Đã tối ưu
SELECT pu_location_id, vendor_id, COUNT(*) AS trip_count, ROUND(SUM(total_amount), 2) AS total_revenue
FROM trips
WHERE vendor_id = 2
GROUP BY pu_location_id, vendor_id
HAVING COUNT(*) > 1000
ORDER BY pu_location_id;
# Phương pháp đo lường & Kết quả đầu ra
* Quy trình đo: Mỗi câu truy vấn được chạy nháp 1 lần để làm nóng bộ nhớ đệm (warm-up), sau đó đo thời gian trung bình qua 3 lần chạy liên tiếp (đơn vị: mili-giây).
* Kiểm chứng tính đúng đắn: Script tự động so sánh dữ liệu trả về giữa câu [A] và câu [B] của từng cặp (Khớp Output: True).
* Kết quả :

| Mệnh đề tối ưu | Chưa tối ưu (ms) | Đã tối ưu (ms) | Mức cải thiện | Khớp Output |
| :--- | :---: | :---: | :---: | :---: |
| **WHERE** | 1032.84 | 12.19 | **84.76x** | `True` |
| **GROUP BY** | 2890.46 | 702.57 | **4.11x** | `True` |
| **HAVING** | 666.11 | 820.68 | **0.81x** | `True` |
