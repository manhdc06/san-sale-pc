"""Backend Múc Ngay: nhận đơn hàng (bảng phieu), tra đơn, giá bán và tồn kho, trang quản lý."""
import os
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import JSON, BigInteger, DateTime, Integer, String, Text, create_engine, func, inspect, select, text, update
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.pool import NullPool

GOC = Path(__file__).parent


def doc_env() -> None:
    """Đọc file .env khi chạy ở máy. Biến đã có sẵn trên máy chủ được ưu tiên."""
    f = GOC / ".env"
    if f.exists():
        for dong in f.read_text("utf-8").splitlines():
            if "=" in dong and not dong.lstrip().startswith("#"):
                k, v = dong.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


doc_env()


def bo_tham_so_la(url: str) -> str:
    """Vercel gắn thêm tham số như supa=... mà thư viện Postgres không hiểu."""
    p = urlsplit(url)
    if not p.scheme.startswith("postgres"):
        return url
    return urlunsplit(p._replace(query=urlencode([(k, v) for k, v in parse_qsl(p.query) if k == "sslmode"])))


TREN_VERCEL = bool(os.getenv("VERCEL"))
# Ổ đĩa trên Vercel bị xoá liên tục: thiếu DATABASE_URL thì báo lỗi, không lưu tạm vào SQLite
# POSTGRES_URL do phần nối Supabase của Vercel tự điền
URL_CHO_SAN = (os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or "").strip()
THIEU_DB = TREN_VERCEL and not URL_CHO_SAN
DB_URL = bo_tham_so_la(URL_CHO_SAN) or f"sqlite:///{(GOC / 'mucngay.db').as_posix()}"
DB_URL = re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", DB_URL)
if DB_URL.startswith("postgresql"):
    # Supabase đã gộp kết nối sẵn (pooler), không dùng được prepared statement
    engine = create_engine(DB_URL, poolclass=NullPool, connect_args={"prepare_threshold": None, "connect_timeout": 10})
else:
    engine = create_engine(DB_URL)

TrangThai = Literal["moi", "canh_gia", "bao_gia", "dong_y", "da_mua", "da_giao", "huy"]
CHU_MA = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # bỏ 0, O, 1, I cho khỏi đọc nhầm


class Base(DeclarativeBase):
    pass


class Phieu(Base):
    __tablename__ = "phieu"
    id: Mapped[int] = mapped_column(primary_key=True)
    ma: Mapped[str] = mapped_column(String(12), unique=True, index=True)
    ten: Mapped[str] = mapped_column(String(80))
    sdt: Mapped[str] = mapped_column(String(15), index=True)
    mon: Mapped[list] = mapped_column(JSON)
    ghi_chu: Mapped[str] = mapped_column(Text, default="")
    trang_thai: Mapped[str] = mapped_column(String(12), default="moi", index=True)
    gia_bao: Mapped[int | None] = mapped_column(BigInteger, default=None)
    gia_shop: Mapped[int | None] = mapped_column(BigInteger, default=None)  # giá shop khác, để khách so sánh
    gia_den: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)  # hết hạn giá báo
    dong_y_luc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    loi_nhan: Mapped[str] = mapped_column(Text, default="")  # khách đọc được
    ghi_chu_rieng: Mapped[str] = mapped_column(Text, default="")  # chỉ mình đọc
    da_tru: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), default=None)  # số đã trừ kho theo tên món
    tao_luc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class GiaBan(Base):
    """Giá chủ trang tự nhập cho món bày sẵn. mon = đúng tên ở data-mon trong index.html."""
    __tablename__ = "gia_ban"
    mon: Mapped[str] = mapped_column(String(300), primary_key=True)
    gia_tt: Mapped[int | None] = mapped_column(BigInteger, default=None)  # giá thị trường, trống thì dùng giá trong trang
    gia_minh: Mapped[int | None] = mapped_column(BigInteger, default=None)
    ton: Mapped[int | None] = mapped_column(Integer, default=None)  # số còn trong kho, trống là chưa nhập


def chuan_sdt(v: str) -> str:
    so = re.sub(r"[\s.\-()]", "", v)
    so = re.sub(r"^(\+84|84)(?=\d{9}$)", "0", so)
    if not re.fullmatch(r"0\d{9}", so):
        raise ValueError("Số điện thoại cần đủ 10 số, bắt đầu bằng 0.")
    return so


class Gon(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class Mon(Gon):
    ten: str = Field(min_length=1, max_length=500)
    so_luong: int = Field(default=1, ge=1, le=999)
    gia: str = Field(default="", max_length=60)


class CoSdt(Gon):
    sdt: str = Field(max_length=25)
    _sdt = field_validator("sdt")(chuan_sdt)


class DongY(CoSdt):
    gia: int | None = None  # giá khách đang nhìn thấy lúc bấm


class PhieuMoi(CoSdt):
    ten: str = Field(min_length=1, max_length=80)
    mon: list[Mon] = Field(min_length=1, max_length=8)
    ghi_chu: str = Field(default="", max_length=1000)
    website: str = Field(default="", max_length=200)  # ô bẫy: người thật không thấy


class SuaPhieu(Gon):
    trang_thai: TrangThai | None = None
    gia_bao: int | None = Field(default=None, ge=0, le=10_000_000_000)
    gia_shop: int | None = Field(default=None, gt=0, le=10_000_000_000)
    gia_den: AwareDatetime | None = None
    loi_nhan: str | None = Field(default=None, max_length=1000)
    ghi_chu_rieng: str | None = Field(default=None, max_length=2000)


class SuaGia(Gon):
    mon: str = Field(min_length=1, max_length=300)
    gia_tt: int | None = Field(default=None, gt=0, le=10_000_000_000)
    gia_minh: int | None = Field(default=None, gt=0, le=10_000_000_000)
    ton: int | None = Field(default=None, ge=0, le=100_000)


class BangGia(BaseModel):
    gia: list[SuaGia] = Field(min_length=1, max_length=300)


_da_tao_bang = False


def tao_bang() -> None:
    global _da_tao_bang
    if _da_tao_bang:
        return
    Base.metadata.create_all(engine)
    neu, gio = ("if not exists ", "timestamptz") if engine.dialect.name == "postgresql" else ("", "datetime")
    moi = {"phieu": (("gia_shop", "bigint"), ("gia_den", gio), ("dong_y_luc", gio), ("da_tru", "json")), "gia_ban": (("ton", "integer"),)}
    for bang, ds in moi.items():  # bảng tạo từ bản cũ
        co = {c["name"] for c in inspect(engine).get_columns(bang)}
        for cot, kieu in ds:
            if cot not in co:
                with engine.begin() as c:
                    c.execute(text(f"alter table {bang} add column {neu}{cot} {kieu}"))
    if engine.dialect.name == "postgresql":
        with engine.begin() as c:  # chặn đọc bảng qua Data API công khai của Supabase
            for b in ("phieu", "gia_ban"):
                if not c.scalar(text(f"select relrowsecurity from pg_class where oid = '{b}'::regclass")):
                    c.execute(text(f"alter table {b} enable row level security"))
    _da_tao_bang = True


def db():
    if THIEU_DB:
        raise HTTPException(503, "Trang chưa nhận đơn được. Bạn quay lại sau nhé.")
    tao_bang()
    with Session(engine) as s:
        yield s


DB = Annotated[Session, Depends(db)]

# shortcut: đếm lượt trong bộ nhớ từng tiến trình; nhiều máy chủ thì cần Redis
_luot: dict[str, deque] = defaultdict(deque)


def ip_khach(request: Request) -> str:
    # Vercel tự ghi đè x-real-ip nên khách không giả được; ở nơi khác thì không tin header này
    if TREN_VERCEL and (ip := request.headers.get("x-real-ip")):
        return ip
    return request.client.host if request.client else "?"


def gioi_han(ten: str, toi_da: int, giay: int):
    def kiem(request: Request):
        nay = time.monotonic()
        if len(_luot) > 10_000:
            _luot.clear()
        q = _luot[f"{ten}:{ip_khach(request)}"]
        while q and nay - q[0] > giay:
            q.popleft()
        if len(q) >= toi_da:
            raise HTTPException(429, "Bạn thao tác hơi nhanh. Đợi vài phút rồi thử lại.")
        q.append(nay)

    return Depends(kiem)


bao_ve = HTTPBasic(realm="Muc Ngay")


def quan_ly(request: Request, dn: Annotated[HTTPBasicCredentials, Depends(bao_ve)]):
    mk = os.getenv("ADMIN_PASSWORD", "")
    if len(mk) < 12:
        raise HTTPException(503, "Chưa đặt ADMIN_PASSWORD (ít nhất 12 ký tự).")
    dung = secrets.compare_digest(dn.password.encode(), mk.encode())
    if not (secrets.compare_digest(dn.username.encode(), b"admin") and dung):
        gioi_han("sai-mk", 10, 900).dependency(request)
        raise HTTPException(401, "Sai tài khoản hoặc mật khẩu.", {"WWW-Authenticate": 'Basic realm="Muc Ngay"'})


def co_mui_gio(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d and d.tzinfo is None else d  # SQLite bỏ mất múi giờ


def cho_khach(p: Phieu) -> dict:
    return {"ma": p.ma, "mon": p.mon, "trang_thai": p.trang_thai, "gia_bao": p.gia_bao, "gia_shop": p.gia_shop, "gia_den": co_mui_gio(p.gia_den), "loi_nhan": p.loi_nhan, "tao_luc": p.tao_luc}


def tim(s: Session, ma: str, sdt: str) -> Phieu:
    p = s.scalar(select(Phieu).where(Phieu.ma == ma.strip().upper(), Phieu.sdt == sdt))
    if not p:
        raise HTTPException(404, "Không thấy đơn này. Kiểm tra lại mã đơn và số điện thoại.")
    return p


DA_CHOT = ("dong_y", "da_mua", "da_giao")


def dem_mon(mon: list[dict]) -> dict[str, int]:
    d: dict[str, int] = {}
    for m in mon:
        d[m["ten"]] = d.get(m["ten"], 0) + m["so_luong"]
    return d


def kho(s: Session, mon: list[dict], khoa: bool = False) -> dict[str, tuple[GiaBan, int]]:
    """Các món có theo dõi tồn kho, kèm số cần. Không đủ hàng thì báo 409."""
    can = dem_mon(mon)
    q = select(GiaBan).where(GiaBan.mon.in_(can), GiaBan.ton.is_not(None)).order_by(GiaBan.mon)
    co = {g.mon: (g, can[g.mon]) for g in s.scalars(q.with_for_update() if khoa else q)}
    for g, n in co.values():
        if g.ton < n:
            raise HTTPException(409, f"{g.mon} {f'chỉ còn {g.ton}' if g.ton else 'đã hết hàng'}.")
    return co


def chot_kho(s: Session, p: Phieu, chot: bool) -> None:
    if chot and p.da_tru is None:
        co = kho(s, p.mon, khoa=True)
        for g, n in co.values():
            # trừ ngay trong câu lệnh để hai khách chốt cùng lúc không trừ chồng
            if not s.execute(update(GiaBan).where(GiaBan.mon == g.mon, GiaBan.ton >= n).values(ton=GiaBan.ton - n)).rowcount:
                raise HTTPException(409, f"{g.mon} vừa hết hàng.")
        p.da_tru = {ten: n for ten, (_, n) in co.items()}
    elif not chot and p.da_tru is not None:
        for ten, n in p.da_tru.items():
            s.execute(update(GiaBan).where(GiaBan.mon == ten, GiaBan.ton.is_not(None)).values(ton=GiaBan.ton + n))
        p.da_tru = None


app = FastAPI(title="Múc Ngay", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def dau_bao_mat(request: Request, call_next):
    r = await call_next(request)
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "same-origin"
    if request.url.path.startswith("/anh/"):
        r.headers["Cache-Control"] = "public, max-age=86400"
    elif request.url.path == "/api/gia" and r.status_code == 200:
        r.headers["Cache-Control"] = "public, max-age=0, s-maxage=20"
    elif request.url.path != "/":
        r.headers["Cache-Control"] = "no-store"
    return r


# Trên Vercel, thư mục public/ do CDN phục vụ; dòng này để chạy ở máy.
app.mount("/anh", StaticFiles(directory=GOC / "public" / "anh", check_dir=False), name="anh")


@app.get("/", include_in_schema=False)
def trang_chu():
    return FileResponse(GOC / "index.html")


@app.post("/api/phieu", status_code=201, dependencies=[gioi_han("gui", 5, 600)])
def gui_phieu(d: PhieuMoi, s: DB):
    ma = "MN" + "".join(secrets.choice(CHU_MA) for _ in range(6))
    if d.website:  # máy spam: trả lời như thật nhưng không lưu
        return {"ma": ma}
    kho(s, [m.model_dump() for m in d.mon])
    gia = dict(s.execute(select(GiaBan.mon, GiaBan.gia_minh).where(GiaBan.mon.in_([m.ten for m in d.mon]))).all())
    # giữ lại giá khách thấy trên trang lúc gửi, để sau này đổi giá không cãi nhau
    mon = [m.model_dump() | ({"gia_web": gia[m.ten]} if gia.get(m.ten) else {}) for m in d.mon]
    s.add(Phieu(ma=ma, ten=d.ten, sdt=d.sdt, mon=mon, ghi_chu=d.ghi_chu))
    s.commit()
    return {"ma": ma}


@app.post("/api/phieu/{ma}/tra", dependencies=[gioi_han("tra", 20, 600)])
def tra_phieu(ma: str, d: CoSdt, s: DB):
    return cho_khach(tim(s, ma, d.sdt))


@app.post("/api/phieu/{ma}/dong-y", dependencies=[gioi_han("tra", 20, 600)])
def dong_y(ma: str, d: DongY, s: DB):
    p = tim(s, ma, d.sdt)
    if p.trang_thai != "bao_gia" or not p.gia_bao:
        raise HTTPException(409, "Đơn này chưa có giá để chốt.")
    if d.gia is not None and d.gia != p.gia_bao:
        raise HTTPException(409, "Giá vừa được cập nhật. Bạn tra lại đơn để xem giá mới.")
    if p.gia_den and co_mui_gio(p.gia_den) < datetime.now(timezone.utc):
        raise HTTPException(409, "Giá này đã hết hạn. Chúng tôi sẽ báo lại giá mới cho bạn.")
    chot_kho(s, p, True)
    p.trang_thai = "dong_y"
    p.dong_y_luc = datetime.now(timezone.utc)
    s.commit()
    return cho_khach(p)


@app.get("/api/gia")
def xem_gia(s: DB):
    return {g.mon: {"tt": g.gia_tt, "minh": g.gia_minh, "ton": g.ton} for g in s.scalars(select(GiaBan))}


@app.get("/quan-ly/gia", include_in_schema=False, dependencies=[Depends(quan_ly)])
def trang_gia():
    return FileResponse(GOC / "quan-ly-gia.html")


@app.put("/api/quan-ly/gia", dependencies=[Depends(quan_ly)])
def sua_gia(d: BangGia, s: DB):
    for g in d.gia:
        s.merge(GiaBan(**g.model_dump(exclude_unset=True)))  # ô không gửi thì giữ nguyên
    s.commit()
    return {"ok": True}


@app.get("/quan-ly", include_in_schema=False, dependencies=[Depends(quan_ly)])
def trang_quan_ly():
    return FileResponse(GOC / "quan-ly.html")


@app.get("/api/quan-ly/phieu", dependencies=[Depends(quan_ly)])
def ds_phieu(s: DB, trang_thai: TrangThai | None = None):
    q = select(Phieu).order_by(Phieu.id.desc()).limit(200)
    if trang_thai:
        q = q.where(Phieu.trang_thai == trang_thai)
    dem = dict(s.execute(select(Phieu.trang_thai, func.count()).group_by(Phieu.trang_thai)).all())
    them = ("id", "ten", "sdt", "ghi_chu", "ghi_chu_rieng", "dong_y_luc")
    return {"dem": dem, "phieu": [cho_khach(p) | {k: getattr(p, k) for k in them} for p in s.scalars(q)]}


@app.patch("/api/quan-ly/phieu/{id}", dependencies=[Depends(quan_ly)])
def sua_phieu(id: int, d: SuaPhieu, s: DB):
    p = s.get(Phieu, id)
    if not p:
        raise HTTPException(404, "Không thấy đơn.")
    moi = d.model_dump(exclude_unset=True)
    if moi.get("trang_thai", "x") is None:
        raise HTTPException(422, "Thiếu trạng thái.")
    if moi.get("trang_thai") == "bao_gia" and not moi.get("gia_bao", p.gia_bao):
        raise HTTPException(422, "Nhập giá trước khi chuyển sang Đã báo giá.")
    if p.trang_thai in ("dong_y", "da_mua", "da_giao") and moi.get("trang_thai", p.trang_thai) != "bao_gia" and moi.get("gia_bao", p.gia_bao) != p.gia_bao:
        raise HTTPException(409, "Khách đã đồng ý giá này. Muốn đổi giá thì chuyển về Đã báo giá để khách duyệt lại.")
    sau = moi.get("trang_thai", p.trang_thai)
    if (sau in DA_CHOT) != (p.trang_thai in DA_CHOT):
        chot_kho(s, p, sau in DA_CHOT)
    if moi.get("gia_den"):
        moi["gia_den"] = moi["gia_den"].astimezone(timezone.utc)
    for k, v in moi.items():
        setattr(p, k, v if v is not None or k in ("gia_bao", "gia_shop", "gia_den") else "")
    s.commit()
    return {"ok": True}
