# Múc Ngay

Trang nhờ săn giá và mua hộ. Khách ghi phiếu, tra phiếu và duyệt giá; chủ trang xử lý ở `/quan-ly`.

- `main.py`: backend FastAPI
- `index.html`: trang khách
- `quan-ly.html`: trang quản lý (tài khoản `admin`, mật khẩu là `ADMIN_PASSWORD`)

## Chạy trên máy

    python -m venv .venv
    .venv\Scripts\python -m pip install -r requirements-dev.txt
    chay.bat

Bài test: `.venv\Scripts\python -m pytest`

## Cấu hình (`.env` hoặc biến môi trường)

- `ADMIN_PASSWORD`: bắt buộc, ít nhất 12 ký tự
- `DATABASE_URL`: Postgres khi chạy thật. Bỏ trống thì dùng SQLite `mucngay.db`, chỉ hợp để chạy trên máy.
