import asyncio
import json
import logging
import os
import random
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from openpyxl import Workbook
from sqlalchemy import BigInteger, DateTime, Integer, String, Text, create_engine, func, insert, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sse_starlette.sse import EventSourceResponse

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "mysql+pymysql://playstory:playstory@mysql:3306/playstory")
EXCEL_DIR = os.getenv("EXCEL_OUTPUT_DIR", "/data/exports")
SEED_COUNT = 100_000
CHUNK = 5000

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine)

app_ready = False
orders_count = 0
main_loop = None
sse_subscribers = []


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_name: Mapped[str] = mapped_column(String(100))
    product_name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(50))
    amount: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    order_date: Mapped[datetime] = mapped_column(DateTime)


class ExportJob(Base):
    __tablename__ = "export_jobs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    requested_at: Mapped[datetime] = mapped_column(DateTime)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def now():
    return datetime.now(KST).replace(tzinfo=None)


def to_kst_iso(dt):
    if dt is None:
        return None
    return dt.replace(tzinfo=KST).isoformat(timespec="seconds")


def job_dict(job):
    return {
        "id": job.id,
        "status": job.status,
        "requested_at": to_kst_iso(job.requested_at),
        "started_at": to_kst_iso(job.started_at),
        "completed_at": to_kst_iso(job.completed_at),
        "file_path": job.file_path,
        "error_message": job.error_message,
    }


async def push_sse(job):
    msg = json.dumps(job_dict(job), default=str)
    for q in list(sse_subscribers):
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            sse_subscribers.remove(q)


def notify_sse(job):
    if main_loop and main_loop.is_running():
        asyncio.run_coroutine_threadsafe(push_sse(job), main_loop)


def clear_export_jobs(db):
    db.execute(text("TRUNCATE TABLE export_jobs"))
    db.commit()
    os.makedirs(EXCEL_DIR, exist_ok=True)
    for name in os.listdir(EXCEL_DIR):
        if name.endswith(".xlsx"):
            try:
                os.remove(os.path.join(EXCEL_DIR, name))
            except OSError:
                pass
    logger.info("export_jobs 및 기존 엑셀 파일 초기화")


def wait_for_db(max_attempts=60, delay=2):
    for attempt in range(1, max_attempts + 1):
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
            logger.info("MySQL 연결 성공 (attempt %s)", attempt)
            return
        except Exception as exc:
            logger.warning("MySQL 대기 중 (%s/%s): %s", attempt, max_attempts, exc)
            time.sleep(delay)
        finally:
            db.close()
    raise RuntimeError("MySQL 연결 실패")


def seed_orders(db):
    count = db.scalar(select(func.count()).select_from(Order)) or 0
    if count >= SEED_COUNT:
        return count

    logger.info("시드 %s -> %s", count, SEED_COUNT)
    batch = []
    for i in range(count + 1, SEED_COUNT + 1):
        batch.append(
            {
                "user_name": f"사용자{i % 1000}",
                "product_name": random.choice(["일일권", "패키지", "숙박"]),
                "category": random.choice(["스키", "워터파크", "숙박"]),
                "amount": random.randint(10000, 500000),
                "status": random.choice(["confirmed", "cancelled", "pending"]),
                "order_date": now() - timedelta(days=random.randint(0, 365)),
            }
        )
        if len(batch) >= CHUNK:
            db.execute(insert(Order), batch)
            db.commit()
            batch.clear()
    if batch:
        db.execute(insert(Order), batch)
        db.commit()
    return db.scalar(select(func.count()).select_from(Order)) or 0


def export_excel(db, job_id):
    os.makedirs(EXCEL_DIR, exist_ok=True)
    path = os.path.join(EXCEL_DIR, f"export_{job_id}_{now().strftime('%Y%m%d_%H%M%S')}.xlsx")
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("orders")
    ws.append(["id", "user_name", "product_name", "category", "amount", "status", "order_date"])
    for order in db.scalars(select(Order).order_by(Order.id).execution_options(yield_per=CHUNK)):
        ws.append([order.id, order.user_name, order.product_name, order.category, order.amount, order.status, str(order.order_date)])
    wb.save(path)
    return path


def run_job(job_id):
    db = SessionLocal()
    try:
        job = db.get(ExportJob, job_id)
        if not job:
            return
        path = export_excel(db, job_id)
        job.status = "done"
        job.completed_at = now()
        job.file_path = path
        db.commit()
        db.refresh(job)
        notify_sse(job)
    except Exception as exc:
        logger.exception("job %s failed", job_id)
        db.rollback()
        job = db.get(ExportJob, job_id)
        if job:
            job.status = "failed"
            job.completed_at = now()
            job.error_message = str(exc)[:500]
            db.commit()
            db.refresh(job)
            notify_sse(job)
    finally:
        db.close()


async def worker(stop):
    while not stop.is_set():
        db = SessionLocal()
        job = db.execute(
            select(ExportJob).where(ExportJob.status == "pending").order_by(ExportJob.id).limit(1).with_for_update(skip_locked=True)
        ).scalars().first()
        if not job:
            db.close()
            try:
                await asyncio.wait_for(stop.wait(), timeout=2)
                break
            except asyncio.TimeoutError:
                continue
        job.status = "processing"
        job.started_at = now()
        db.commit()
        db.refresh(job)
        job_id = job.id
        notify_sse(job)
        db.close()
        await asyncio.to_thread(run_job, job_id)


@asynccontextmanager
async def lifespan(app):
    global app_ready, orders_count, main_loop
    main_loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    wait_for_db()
    db = SessionLocal()
    try:
        clear_export_jobs(db)
        orders_count = seed_orders(db)
        app_ready = orders_count >= SEED_COUNT
    finally:
        db.close()

    task = asyncio.create_task(worker(stop))
    yield
    stop.set()
    await task


app = FastAPI(lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
def health_ready():
    if not app_ready:
        raise HTTPException(503, "initializing")
    return {"ready": True, "orders_count": orders_count}


@app.get("/api/health")
def api_health():
    return {"ready": app_ready, "orders_count": orders_count}


@app.post("/api/jobs/excel", status_code=202)
def create_job(db: Session = Depends(get_db)):
    if not app_ready:
        raise HTTPException(503, "시드 준비 중")
    job = ExportJob(status="pending", requested_at=now())
    db.add(job)
    db.commit()
    db.refresh(job)
    notify_sse(job)
    return {"job_id": job.id, "status": job.status}


@app.get("/api/jobs")
def list_jobs(db: Session = Depends(get_db)):
    if not app_ready:
        raise HTTPException(503, "시드 준비 중")
    jobs = db.scalars(select(ExportJob).order_by(ExportJob.requested_at.desc())).all()
    return [job_dict(j) for j in jobs]


@app.get("/api/jobs/events")
async def job_events(request: Request):
    if not app_ready:
        raise HTTPException(503, "시드 준비 중")
    queue = asyncio.Queue()
    sse_subscribers.append(queue)

    async def gen():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    yield {"event": "job_update", "data": await asyncio.wait_for(queue.get(), timeout=15)}
                except asyncio.TimeoutError:
                    yield {"event": "ping", "data": ""}
        finally:
            if queue in sse_subscribers:
                sse_subscribers.remove(queue)

    return EventSourceResponse(gen(), headers={"X-Accel-Buffering": "no"})


@app.get("/api/jobs/{job_id}/download")
def download(job_id: int, db: Session = Depends(get_db)):
    if not app_ready:
        raise HTTPException(503, "시드 준비 중")
    job = db.get(ExportJob, job_id)
    if not job or job.status != "done" or not job.file_path or not os.path.isfile(job.file_path):
        raise HTTPException(400, "파일 없음")
    return FileResponse(job.file_path, filename=os.path.basename(job.file_path))
