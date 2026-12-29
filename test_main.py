import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db").replace("\\", "/")
os.environ["ADMIN_PASSWORD"] = "mat-khau-chi-de-test"

import pytest
from fastapi.testclient import TestClient

import main

AD = ("admin", "mat-khau-chi-de-test")
PHIEU = {"ten": "Lan", "sdt": "+84 901 234 567", "mon": [{"ten": "Nồi chiên", "so_luong": 2, "gia": "dưới 1tr"}], "ghi_chu": "cần gấp"}


@pytest.fixture
def c():
    main._luot.clear()
    with TestClient(main.app) as c:
        yield c


def test_tu_luc_gui_den_luc_khach_dong_y(c):
    ma = c.post("/api/phieu", json=PHIEU).json()["ma"]
    r = c.post(f"/api/phieu/{ma.lower()}/tra", json={"sdt": "0901234567"}).json()
    assert r["trang_thai"] == "moi" and r["mon"][0]["so_luong"] == 2
    assert "ghi_chu_rieng" not in r and "sdt" not in r
    assert c.post(f"/api/phieu/{ma}/dong-y", json={"sdt": "0901234567"}).status_code == 409
    id = next(p["id"] for p in c.get("/api/quan-ly/phieu", auth=AD).json()["phieu"] if p["ma"] == ma)
    u = f"/api/quan-ly/phieu/{id}"
    assert c.patch(u, json={"trang_thai": "bao_gia"}, auth=AD).status_code == 422
    assert c.patch(u, json={"trang_thai": "bao_gia", "gia_bao": 1500000, "ghi_chu_rieng": "lãi 100k"}, auth=AD).status_code == 200
    assert c.post(f"/api/phieu/{ma}/dong-y", json={"sdt": "0901234567"}).json()["trang_thai"] == "dong_y"


def test_sai_sdt_khong_xem_duoc(c):
    ma = c.post("/api/phieu", json=PHIEU).json()["ma"]
    assert c.post(f"/api/phieu/{ma}/tra", json={"sdt": "0999999999"}).status_code == 404


@pytest.mark.parametrize("sua", [{"sdt": "123"}, {"ten": "  "}, {"mon": []}, {"mon": [{"ten": "x"}] * 9}, {"ghi_chu": "x" * 1001}])
def test_du_lieu_sai_bi_tu_choi(c, sua):
    assert c.post("/api/phieu", json=PHIEU | sua).status_code == 422


def test_quan_ly_can_mat_khau(c, monkeypatch):
    for u in ("/quan-ly", "/api/quan-ly/phieu"):
        assert c.get(u).status_code == 401
        assert c.get(u, auth=("admin", "sai")).status_code == 401
        assert c.get(u, auth=AD).status_code == 200
    assert c.patch("/api/quan-ly/phieu/1", json={}).status_code == 401
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    assert c.get("/quan-ly", auth=("admin", "")).status_code == 503


def test_spam(c):
    truoc = len(c.get("/api/quan-ly/phieu", auth=AD).json()["phieu"])
    assert c.post("/api/phieu", json=PHIEU | {"website": "http://spam"}).status_code == 201
    assert len(c.get("/api/quan-ly/phieu", auth=AD).json()["phieu"]) == truoc
    assert [c.post("/api/phieu", json=PHIEU).status_code for _ in range(5)] == [201] * 4 + [429]


def test_khong_lo_file(c):
    for u in ("/.env", "/main.py", "/mucngay.db", "/bang-gia.csv", "/openapi.json", "/docs"):
        assert c.get(u).status_code == 404


def test_vercel_thieu_db_thi_bao_loi(monkeypatch):
    monkeypatch.setattr(main, "THIEU_DB", True)
    with TestClient(main.app) as c:
        assert c.get("/").status_code == 200
        r = c.post("/api/phieu", json={"ten": "A", "sdt": "0900000009", "mon": [{"ten": "x"}]})
        assert r.status_code == 503


def test_ip_khach_chi_tin_header_tren_vercel(monkeypatch):
    from starlette.requests import Request
    q = Request({"type": "http", "headers": [(b"x-real-ip", b"1.2.3.4")], "client": ("9.9.9.9", 1)})
    assert main.ip_khach(q) == "9.9.9.9"
    monkeypatch.setattr(main, "TREN_VERCEL", True)
    assert main.ip_khach(q) == "1.2.3.4"


def test_bo_tham_so_la_trong_url_vercel():
    u = "postgres://a:b%40c@h:6543/postgres?sslmode=require&supa=base-pooler.x"
    assert main.bo_tham_so_la(u) == "postgres://a:b%40c@h:6543/postgres?sslmode=require"
    assert main.bo_tham_so_la("sqlite:///x.db") == "sqlite:///x.db"


def test_gia_ban(c):
    b = {"gia": [{"mon": "CPU A", "gia_minh": 900}, {"mon": "CPU B", "gia_tt": 2000, "gia_minh": None}]}
    assert c.put("/api/quan-ly/gia", json=b).status_code == 401
    assert c.get("/quan-ly/gia").status_code == 401
    assert c.put("/api/quan-ly/gia", json={"gia": [{"mon": "x", "gia_minh": -1}]}, auth=AD).status_code == 422
    assert c.put("/api/quan-ly/gia", json=b, auth=AD).status_code == 200
    assert c.get("/api/gia").json() == {"CPU A": {"tt": None, "minh": 900, "ton": None}, "CPU B": {"tt": 2000, "minh": None, "ton": None}}
    b["gia"][0]["gia_minh"] = 800
    c.put("/api/quan-ly/gia", json=b, auth=AD)
    assert c.get("/api/gia").json()["CPU A"]["minh"] == 800
    ma = c.post("/api/phieu", json=PHIEU | {"mon": [{"ten": "CPU A", "gia_web": 1}, {"ten": "khác"}]}).json()["ma"]
    mon = c.post(f"/api/phieu/{ma}/tra", json={"sdt": "0901234567"}).json()["mon"]
    assert mon[0]["gia_web"] == 800 and "gia_web" not in mon[1]


def test_so_sanh_gia_shop_va_bang_cu(c):
    with main.engine.begin() as k:  # giả lập bảng tạo từ bản chưa có cột gia_shop
        k.execute(main.text("alter table phieu drop column gia_shop"))
    main._da_tao_bang = False
    ma = c.post("/api/phieu", json=PHIEU).json()["ma"]
    id = next(p["id"] for p in c.get("/api/quan-ly/phieu", auth=AD).json()["phieu"] if p["ma"] == ma)
    d = {"trang_thai": "bao_gia", "gia_bao": 900, "gia_shop": 1000}
    assert c.patch(f"/api/quan-ly/phieu/{id}", json=d, auth=AD).status_code == 200
    r = c.post(f"/api/phieu/{ma}/tra", json={"sdt": "0901234567"}).json()
    assert (r["gia_shop"], r["gia_bao"]) == (1000, 900)
    assert c.patch(f"/api/quan-ly/phieu/{id}", json={"gia_shop": None}, auth=AD).status_code == 200


def test_gia_het_han_va_chot_gia(c):
    ma = c.post("/api/phieu", json=PHIEU).json()["ma"]
    id = next(p["id"] for p in c.get("/api/quan-ly/phieu", auth=AD).json()["phieu"] if p["ma"] == ma)
    sua = lambda **d: c.patch(f"/api/quan-ly/phieu/{id}", json=d, auth=AD).status_code
    dy = lambda gia: c.post(f"/api/phieu/{ma}/dong-y", json={"sdt": "0901234567", "gia": gia}).status_code
    assert sua(trang_thai="bao_gia", gia_bao=900, gia_den="2020-01-01T00:00:00Z") == 200
    assert dy(900) == 409  # hết hạn
    assert sua(gia_den="2099-01-01T07:00:00+07:00") == 200
    assert c.post(f"/api/phieu/{ma}/tra", json={"sdt": "0901234567"}).json()["gia_den"].startswith("2099-01-01T00:00")
    assert dy(800) == 409  # khách đang nhìn giá cũ
    assert dy(900) == 200
    assert sua(gia_bao=1000) == 409  # đã chốt
    assert sua(trang_thai="da_mua", gia_bao=900) == 200
    assert sua(trang_thai="bao_gia", gia_bao=1000) == 200


def test_ton_kho(c):
    luu = lambda **d: c.put("/api/quan-ly/gia", json={"gia": [{"mon": "RAM K"} | d]}, auth=AD).status_code
    ton = lambda: c.get("/api/gia").json()["RAM K"]["ton"]
    dat = lambda n: c.post("/api/phieu", json=PHIEU | {"mon": [{"ten": "RAM K", "so_luong": n}]})
    assert luu(ton=-1) == 422 and luu(ton=3, gia_minh=100) == 200
    assert dat(4).status_code == 409 and "chỉ còn 3" in dat(4).json()["detail"]
    main._luot.clear()
    ma = [dat(2).json()["ma"], dat(2).json()["ma"]]
    assert ton() == 3  # mới đặt thì chưa trừ
    id = {p["ma"]: p["id"] for p in c.get("/api/quan-ly/phieu", auth=AD).json()["phieu"]}
    sua = lambda i, **d: c.patch(f"/api/quan-ly/phieu/{id[ma[i]]}", json=d, auth=AD).status_code
    chot = lambda i: c.post(f"/api/phieu/{ma[i]}/dong-y", json={"sdt": "0901234567"}).status_code
    assert sua(0, trang_thai="bao_gia", gia_bao=200) == sua(1, trang_thai="bao_gia", gia_bao=200) == 200
    assert chot(0) == 200 and ton() == 1
    assert chot(1) == 409 and ton() == 1  # không đủ hàng cho đơn thứ hai
    assert sua(0, trang_thai="da_giao") == 200 and ton() == 1  # không trừ hai lần
    assert sua(0, trang_thai="huy") == 200 and ton() == 3  # huỷ thì trả lại kho
    assert sua(0, trang_thai="huy") == 200 and ton() == 3
    assert chot(1) == 200 and ton() == 1
    assert luu(gia_minh=90) == 200 and ton() == 1  # sửa giá không đụng tới kho
