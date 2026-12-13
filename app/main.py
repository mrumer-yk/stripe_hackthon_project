import asyncio
from decimal import Decimal
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from hashlib import scrypt, sha256
import hmac
import logging
import os
from pathlib import Path
from threading import Lock
from time import monotonic
import re
from secrets import token_bytes, token_urlsafe

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from .db import Agency, AgencySettings, AgreementInterview, AgreementVersion, Base, Change, Counteroffer, Event, Login, Project, QuoteConversation, QuoteTerms, Session, engine, now, uid
from .agreement import TOPICS, extract_terms, statement
from .buyer_chat import negotiate
from .pricing import options, parse_dollars
from .review import extract_pdf, is_sample_agreement, is_sample_requests, review
from . import payments

ROOT = Path(__file__).resolve().parent
ORIGIN = os.getenv("APP_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
DEMO = os.getenv("DEMO_MODE", "true").lower() == "true"
SECRET = os.getenv("SESSION_SECRET") or token_urlsafe(48)
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
COOKIE = "scopepay_session"


def password_hash(password, salt=None):
    salt = salt or token_bytes(16)
    key = scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2)
    return f"{salt.hex()}:{key.hex()}"


def password_matches(password, stored):
    return hmac.compare_digest(password_hash(password, bytes.fromhex(stored.split(":")[0])), stored)


DUMMY_HASH = password_hash(token_urlsafe(32))
THROTTLE = {}
THROTTLE_LOCK = Lock()


class PrivateLinks(logging.Filter):
    def filter(self, record):
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, status = record.args
            path = re.sub(r"(/r/)[0-9a-f]{64}", r"\1<private>", path)
            path = re.sub(r"(/agreements/[0-9a-f]{32}/)[0-9a-f]{64}", r"<private>", path)
            record.args = client, method, path, version, status
        return True


logging.getLogger("uvicorn.access").addFilter(PrivateLinks())


def throttle(request, group, limit, window=60):
    if request.client is None:
        return
    key = group, request.client.host
    current = monotonic()
    with THROTTLE_LOCK:
        expired = [key for key, (_, end) in THROTTLE.items() if end <= current]
        for entry in expired:
            del THROTTLE[entry]
        count, end = THROTTLE.get(key, (0, current + window))
        if count >= limit or (key not in THROTTLE and len(THROTTLE) >= 10000):
            raise HTTPException(429, "Too many attempts. Try again in a minute.")
        THROTTLE[key] = count + 1, end


async def check_stripe_on_startup():
    logger = logging.getLogger("uvicorn.error")
    try:
        await run_in_threadpool(payments.verify_sandbox)
    except payments.PaymentError:
        logger.warning("ScopePay Stripe sandbox credentials could not be verified")
    else:
        logger.info("ScopePay Stripe sandbox account and test mode verified")


@asynccontextmanager
async def lifespan(app):
    if os.getenv("RENDER") and not all(os.getenv(key) for key in ("DATABASE_URL", "SESSION_SECRET", "APP_BASE_URL")):
        raise RuntimeError("Missing required deployment configuration")
    Base.metadata.create_all(engine)
    stripe_check = None
    if os.getenv("RENDER") and os.getenv("STRIPE_SECRET_KEY"):
        stripe_check = asyncio.create_task(check_stripe_on_startup())
    try:
        yield
    finally:
        if stripe_check:
            stripe_check.cancel()
            with suppress(asyncio.CancelledError):
                await stripe_check


app = FastAPI(title="ScopePay", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=ROOT / "static", check_dir=False), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")
templates.env.filters["money"] = lambda cents: f"${(cents or 0) // 100:,}.{(cents or 0) % 100:02d}"


def digest(value):
    return sha256(value.encode()).hexdigest()


def csrf(request):
    session = request.cookies.get(COOKIE, "")
    nonce = request.cookies.get("scopepay_csrf") or getattr(request.state, "nonce", "")
    return hmac.new(SECRET.encode(), f"{session}:{nonce}".encode(), "sha256").hexdigest()


@app.middleware("http")
async def headers(request, call_next):
    request.state.nonce = token_urlsafe(24)
    response = await call_next(request)
    if not request.cookies.get("scopepay_csrf") and request.method == "GET":
        response.set_cookie("scopepay_csrf", request.state.nonce, httponly=True,
                            secure=ORIGIN.startswith("https:"), samesite="lax")
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response


def page(request, name, code=200, **values):
    return templates.TemplateResponse(request=request, name="page.html", status_code=code,
                                      context={"page": name, "csrf": csrf(request), "demo": DEMO, **values})


@app.exception_handler(HTTPException)
async def handle_error(request, error):
    if request.url.path.startswith(("/api/", "/webhooks/", "/healthz")):
        return JSONResponse({"detail": error.detail}, error.status_code)
    return page(request, "error", error.status_code, error=error.detail)


async def form(request):
    data = await request.form(max_files=1, max_fields=250, max_part_size=200_000)
    if not request.cookies.get("scopepay_csrf") or not hmac.compare_digest(str(data.get("csrf", "")), csrf(request)):
        raise HTTPException(403, "Refresh the page before trying again.")
    return data


def field(data, key, size, required=True):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > size or (required and not value.strip()):
        raise HTTPException(422, f"Check the {key.replace('_', ' ')} field.")
    return value.strip()


def email_field(data):
    email = field(data, "email", 254).lower()
    if not EMAIL.fullmatch(email):
        raise HTTPException(422, "Enter a valid email address.")
    return email


def owner(request, db):
    session = db.get(Login, digest(request.cookies.get(COOKIE, "")))
    if not session or session.expires < now():
        raise HTTPException(401, "Log in or start a sample workspace.")
    return db.get(Agency, session.agency)


def own_project(request, db, project_id):
    agency = owner(request, db)
    project = db.get(Project, project_id)
    if not project or project.owner != agency.id:
        raise HTTPException(404, "Project unavailable.")
    return project, agency


def own_change(request, db, change_id):
    change = db.get(Change, change_id)
    if not change:
        raise HTTPException(404, "Quotation unavailable.")
    project, agency = own_project(request, db, change.project_id)
    return change, project, agency


def destination(path):
    return RedirectResponse(path, 303)


def sign_in(db, agency, path, request):
    db.flush()
    old = db.get(Login, digest(request.cookies.get(COOKIE, "")))
    if old:
        db.delete(old)
    secret = token_urlsafe(32)
    db.add(Login(id=digest(secret), agency=agency.id, expires=now() + timedelta(days=1)))
    db.commit()
    response = destination(path)
    response.set_cookie(COOKIE, secret, httponly=True, secure=ORIGIN.startswith("https:"),
                        samesite="lax", max_age=86400)
    return response


def share_token(change):
    return hmac.new(SECRET.encode(), f"quote:{change.id}".encode(), "sha256").hexdigest()


def buy_context(db, token):
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise HTTPException(404, "Quotation link unavailable.")
    change = db.scalar(select(Change).where(Change.token_hash == digest(token)))
    if not change:
        raise HTTPException(404, "Quotation link unavailable.")
    if change.state == "superseded" or (change.expires < now() and not change.acceptance):
        raise HTTPException(410, "This quotation has expired or been replaced.")
    project = db.get(Project, change.project_id)
    return change, project, db.get(Agency, project.owner)


def project_changes(db, key):
    return list(db.scalars(select(Change).where(Change.project_id == key).order_by(Change.created.desc())))


@app.get("/healthz")
def health():
    with Session() as db:
        db.execute(text("SELECT 1"))
    return {"status": "ok", "app": "scopepay", "database": engine.dialect.name,
            "revision": os.getenv("RENDER_GIT_COMMIT", "local")}


@app.get("/")
def landing(request: Request):
    return page(request, "landing")


@app.get("/signup")
def signup(request: Request):
    return page(request, "signup")


@app.get("/login")
def login(request: Request):
    return page(request, "login")


@app.post("/signup")
async def register(request: Request):
    throttle(request, "signup", 5)
    data = await form(request)
    name, email, password = field(data, "name", 120), email_field(data), str(data.get("password", ""))
    if not 12 <= len(password) <= 128:
        return page(request, "signup", 422, error="Use a password with 12 to 128 characters.")
    hashed = await run_in_threadpool(password_hash, password)
    with Session() as db:
        agency = Agency(name=name, email=email, password=hashed)
        db.add(agency)
        try:
            return sign_in(db, agency, "/setup", request)
        except IntegrityError:
            return page(request, "signup", 409, error="That email could not be registered. Try logging in.")


@app.post("/login")
async def authenticate(request: Request):
    throttle(request, "login", 8)
    data = await form(request)
    email, password = email_field(data), str(data.get("password", ""))
    with Session() as db:
        agency = db.scalar(select(Agency).where(Agency.email == email))
        valid = await run_in_threadpool(password_matches, password[:128], agency.password if agency else DUMMY_HASH)
        if not agency or len(password) > 128 or not valid:
            return page(request, "login", 401, error="Check your email and password.")
        return sign_in(db, agency, "/workspace" if db.get(AgencySettings, agency.id) else "/setup", request)


@app.post("/logout")
async def logout(request: Request):
    await form(request)
    with Session() as db:
        session = db.get(Login, digest(request.cookies.get(COOKIE, "")))
        if session:
            db.delete(session)
            db.commit()
    response = destination("/")
    response.delete_cookie(COOKIE)
    return response


@app.post("/demo")
async def start_demo(request: Request):
    throttle(request, "demo", 15)
    await form(request)
    if not DEMO:
        raise HTTPException(404, "Sample workspace is disabled.")
    with Session() as db:
        agency = Agency(name="Cedar Studio")
        db.add(agency)
        db.flush()
        fixtures = ROOT.parent / "fixtures"
        project = Project(owner=agency.id, name="Northwind Website · NW-104",
                          client="Northwind Studio", email="buyer@example.com",
                          agreement=(fixtures / "Agreement.txt").read_text(encoding="utf-8-sig"),
                          new_request=(fixtures / "Client-request.txt").read_text(encoding="utf-8-sig"))
        db.add(project)
        db.flush()
        return sign_in(db, agency, f"/projects/{project.id}", request)


@app.get("/setup")
def setup(request: Request):
    with Session() as db:
        agency = owner(request, db)
        if agency.email is None:
            raise HTTPException(404, "Agency settings are available to registered accounts.")
        settings = db.get(AgencySettings, agency.id)
        return page(request, "setup", agency=agency, values={
            "name": agency.name,
            "hourly_rate": f"{Decimal(settings.hourly_rate) / 100:.2f}" if settings and settings.hourly_rate is not None else "",
            "deposit": f"{Decimal(settings.deposit_bps) / 100:f}" if settings else "30",
        })


@app.post("/setup")
async def save_setup(request: Request):
    data = await form(request)
    with Session() as db:
        agency = owner(request, db)
        if agency.email is None:
            raise HTTPException(404, "Agency settings are available to registered accounts.")
        values = {key: field(data, key, limit, required=False)
                  for key, limit in (("name", 120), ("hourly_rate", 15), ("deposit", 6))}
        try:
            hourly_rate = parse_dollars(values["hourly_rate"]) if values["hourly_rate"] else None
            deposit_bps = parse_dollars(values["deposit"])
            if not values["name"] or hourly_rate == 0 or not 0 <= deposit_bps <= 10000:
                raise ValueError()
        except ValueError:
            return page(request, "setup", 422, agency=agency, values=values,
                        error="Enter an agency name, a positive hourly rate if applicable, and a deposit from 0 to 100%.")
        db.execute(select(Agency.id).where(Agency.id == agency.id).with_for_update()).first()
        agency.name = values["name"]
        db.merge(AgencySettings(agency_id=agency.id, hourly_rate=hourly_rate, deposit_bps=deposit_bps))
        db.commit()
        return destination("/workspace")


@app.post("/demo/agency")
async def start_agency_demo(request: Request):
    throttle(request, "demo", 15)
    await form(request)
    if not DEMO:
        raise HTTPException(404, "Sample workspace is disabled.")
    with Session() as db:
        agency = Agency(name="Bengaluru Studio")
        db.add(agency)
        db.flush()
        project = Project(owner=agency.id, name="US storefront", client="US Demo Client",
                          email="buyer@example.com")
        db.add(project)
        db.flush()
        db.add(AgreementInterview(
            project_id=project.id,
            brief="We're building a USD 5,000 e-commerce website for a US client.",
            label="Synthetic project. Confirm or edit the sample answers.",
            suggestions={
                "deliverables": "E-commerce website with catalogue and checkout",
                "exclusions": "English only at launch",
                "responsibilities": "Client supplies product images",
                "milestones": "Prototype then launch",
                "revisions": "Two rounds of revisions",
                "acceptance": "A test order completes successfully",
                "currency": "USD",
                "payments": "USD 5,000 payable on completion",
                "extra_work": "Extra work requires a separate written quote and approval",
            },
        ))
        return sign_in(db, agency, f"/projects/{project.id}/agreement", request)


@app.get("/workspace")
def workspace(request: Request):
    with Session() as db:
        agency = owner(request, db)
        projects = list(db.scalars(select(Project).where(Project.owner == agency.id)))
        for project in projects:
            project.latest = next(iter(project_changes(db, project.id)), None)
        return page(request, "workspace", agency=agency, projects=projects)


@app.post("/projects")
async def new_project(request: Request):
    data = await form(request)
    with Session() as db:
        agency = owner(request, db)
        project = Project(owner=agency.id, name=field(data, "name", 120),
                          client=field(data, "client", 120), email=email_field(data))
        db.add(project)
        db.commit()
        return destination(f"/projects/{project.id}/agreement" if data.get("create_agreement") and agency.email
                           else f"/projects/{project.id}")


def accepted_agreement(db, project_id):
    return db.scalar(select(AgreementVersion).where(
        AgreementVersion.project_id == project_id, AgreementVersion.accepted.is_not(None)
    ).order_by(AgreementVersion.accepted.desc(), AgreementVersion.id.desc()).limit(1))


def agreement_link(version):
    signature = hmac.new(SECRET.encode(), f"agreement:{version.id}".encode(), "sha256").hexdigest()
    return f"/agreements/{version.id}/{signature}"


def agreement_editor(request, db, project, agency, interview=None, error=None, code=200):
    versions = list(db.scalars(select(AgreementVersion).where(
        AgreementVersion.project_id == project.id
    ).order_by(AgreementVersion.created.desc())))
    for version in versions:
        version.url = ORIGIN + agreement_link(version)
    return page(request, "agreement_setup", code, project=project, agency=agency, interview=interview,
                topics=TOPICS, versions=versions, error=error)


@app.get("/projects/{project_id}/agreement")
def agreement_setup(request: Request, project_id: str):
    with Session() as db:
        project, agency = own_project(request, db, project_id)
        if agency.email is None and (not DEMO or not db.get(AgreementInterview, project.id)):
            raise HTTPException(403, "Create an agency workspace to build an agreement.")
        return agreement_editor(request, db, project, agency, db.get(AgreementInterview, project.id))


@app.post("/projects/{project_id}/agreement")
async def save_agreement(request: Request, project_id: str):
    data = await form(request)
    action = field(data, "action", 20)
    if action not in {"brief", "answers", "generate", "preview", "share"}:
        raise HTTPException(422, "Choose an agreement action.")
    with Session() as db:
        project, agency = own_project(request, db, project_id)
        if agency.email is None and (not DEMO or not db.get(AgreementInterview, project.id)):
            raise HTTPException(403, "Create an agency workspace to build an agreement.")
        if action == "brief":
            brief = field(data, "brief", 4000)
            throttle(request, "agreement-ai", 8)
            suggestions, label = await run_in_threadpool(extract_terms, brief)
        db.execute(select(Project.id).where(Project.id == project.id).with_for_update()).first()
        interview = db.get(AgreementInterview, project_id)
        if interview is None:
            interview = AgreementInterview(project_id=project_id, brief="", answers={}, suggestions={}, draft="", label="")
            db.add(interview)
        if action == "brief":
            interview.brief, interview.suggestions, interview.label = brief, suggestions, label
        elif action in {"answers", "generate"}:
            updated = {**interview.answers, **{
                topic: field(data, topic, 4000, required=False) for topic in TOPICS if topic in data
            }}
            if updated != interview.answers or action == "generate":
                interview.draft = statement(updated) if action == "generate" else ""
            interview.answers = updated
        else:
            interview.draft = field(data, "draft", 60000)
            if action == "share":
                if (not data.get("approve") or any(not interview.answers.get(topic) for topic in TOPICS)
                        or "[Needs review]" in interview.draft):
                    db.commit()
                    return agreement_editor(request, db, project, agency, interview,
                                            "Complete the interview, resolve review markers and approve the exact draft.", 422)
                db.execute(update(AgreementVersion).where(
                    AgreementVersion.project_id == project_id, AgreementVersion.accepted.is_(None)
                ).values(superseded=True))
                db.add(AgreementVersion(project_id=project_id, body=interview.draft))
        db.commit()
        return destination(f"/projects/{project_id}/agreement")


def shared_agreement(db, version_id, signature):
    if not re.fullmatch(r"[0-9a-f]{32}", version_id):
        raise HTTPException(404, "Agreement unavailable.")
    version = db.get(AgreementVersion, version_id)
    if not version or not hmac.compare_digest(agreement_link(version).rsplit("/", 1)[-1], signature):
        raise HTTPException(404, "Agreement unavailable.")
    if version.superseded:
        raise HTTPException(410, "This agreement was replaced. Ask the agency for its current link.")
    return version


@app.get("/agreements/{version_id}/{signature}")
def client_agreement(request: Request, version_id: str, signature: str):
    with Session() as db:
        version = shared_agreement(db, version_id, signature)
        project = db.get(Project, version.project_id)
        return page(request, "agreement_client", project=project, version=version, review_url=agreement_link(version))


@app.post("/agreements/{version_id}/{signature}")
async def accept_agreement(request: Request, version_id: str, signature: str):
    data = await form(request)
    if not data.get("accept"):
        raise HTTPException(422, "Confirm acceptance of this exact Statement of Work.")
    with Session() as db:
        version = shared_agreement(db, version_id, signature)
        project_id = version.project_id
        db.execute(select(Project.id).where(Project.id == project_id).with_for_update()).first()
        result = db.execute(update(AgreementVersion).where(
            AgreementVersion.id == version_id, AgreementVersion.accepted.is_(None),
            AgreementVersion.superseded.is_(False)
        ).values(accepted=now()))
        if not result.rowcount:
            db.refresh(version)
            if version.superseded:
                raise HTTPException(410, "This agreement was replaced.")
        db.commit()
        return destination(agreement_link(version))



@app.get("/projects/{project_id}")
def project_page(request: Request, project_id: str):
    with Session() as db:
        project, agency = own_project(request, db, project_id)
        return page(request, "project", project=project, agency=agency, history=project_changes(db, project.id), baseline=accepted_agreement(db, project.id),
                    has_interview=db.get(AgreementInterview, project.id) is not None)


@app.post("/projects/{project_id}/analyze")
async def analyze(request: Request, project_id: str):
    throttle(request, "analysis", 12)
    data = await form(request)
    with Session() as db:
        project, agency = own_project(request, db, project_id)
        baseline = accepted_agreement(db, project.id)
        agreement = baseline.body if baseline else field(data, "agreement", 60000, required=False)
        new_request = field(data, "new_request", 12000)
        try:
            upload = data.get("pdf")
            if not baseline and getattr(upload, "filename", ""):
                agreement = await run_in_threadpool(extract_pdf, await upload.read(4 * 1024 * 1024 + 1))
            project.agreement, project.new_request = agreement, new_request
            if not agreement or (not baseline and not data.get("confirmed")):
                raise ValueError("Provide the original agreement and confirm it reflects the agreed scope.")
            sample = is_sample_agreement(agreement) and is_sample_requests(new_request)
            if agency.email is None and not sample and not (DEMO and baseline):
                raise ValueError("The guest workspace accepts only the provided synthetic demo agreement and requests.")
            lines, label = await run_in_threadpool(lambda: review(agreement, new_request, sample=sample))
        except ValueError as error:
            return page(request, "project", 422, error=str(error), project=project, agency=agency,
                        history=project_changes(db, project.id), baseline=accepted_agreement(db, project.id),
                    has_interview=db.get(AgreementInterview, project.id) is not None)
        change = Change(project_id=project.id, agreement=agreement, new_request=new_request, lines=lines, label=label)
        db.add(change)
        db.commit()
        return destination(f"/changes/{change.id}")


@app.get("/changes/{change_id}")
def change_page(request: Request, change_id: str):
    with Session() as db:
        change, project, agency = own_change(request, db, change_id)
        change.share_url = f"{ORIGIN}/r/{share_token(change)}" if change.token_hash else ""
        return page(request, "change", project=project, change=change, agency=agency,
                    settings=db.get(AgencySettings, agency.id), counteroffer=db.get(Counteroffer, change.id))


@app.post("/changes/{change_id}/publish")
async def publish(request: Request, change_id: str):
    data = await form(request)
    with Session() as db:
        change, project, agency = own_change(request, db, change_id)
        db.execute(select(Project.id).where(Project.id == project.id).with_for_update()).first()
        baseline = accepted_agreement(db, project.id)
        if baseline and change.agreement != baseline.body:
            raise HTTPException(409, "The accepted scope changed. Review the request again before sharing.")
        lines = [dict(line) for line in change.lines]
        for line in lines:
            key = line["id"]
            if line["decision"] == "review":
                line["original_decision"] = "review"
                if data.get(f"defer_{key}"):
                    line["decision"] = "deferred"
                else:
                    decision = field(data, f"decision_{key}", 24, required=False)
                    excerpt = field(data, f"excerpt_{key}", 500, required=False)
                    reason = field(data, f"reason_{key}", 300, required=False)
                    normalized = " ".join(excerpt.split())
                    if (decision not in {"included", "previously_paid", "extra"} or not reason or
                            len(normalized) < 8 or normalized not in " ".join(change.agreement.split())):
                        raise HTTPException(422, "Resolve each review row with an exact agreement excerpt and reason, or defer it.")
                    line.update(decision=decision, excerpt=excerpt, reason=reason,
                                source="Agreement · agency verified", reviewed_at=now().isoformat() + "Z")
            if line["decision"] == "extra":
                try:
                    line["price"] = parse_dollars(data.get(f"price_{key}", ""))
                    if line["price"] < 200:
                        raise ValueError()
                except ValueError:
                    raise HTTPException(422, "Choose a price of at least $2.00 for each billable service.")
        if sum(line["decision"] == "extra" for line in lines) > 10:
            raise HTTPException(422, "Split the quotation into groups of at most ten billable services.")
        try:
            options(lines, None)
        except ValueError:
            raise HTTPException(422, "The total must be within the supported USD range.")
        result = db.execute(update(Change).where(Change.id == change.id, Change.state == "draft").values(
            state="published", lines=lines, token_hash=digest(share_token(change)), expires=now() + timedelta(days=7)))
        if not result.rowcount:
            raise HTTPException(409, "This quotation is already published.")
        settings = db.get(AgencySettings, agency.id)
        if settings:
            db.add(QuoteTerms(change_id=change.id, deposit_bps=settings.deposit_bps))
        db.execute(update(Change).where(Change.project_id == project.id, Change.id != change.id,
                                       Change.state == "published").values(state="superseded"))
        db.commit()
        return destination(f"/changes/{change.id}")


def quote_deposit(db, change):
    terms = db.get(QuoteTerms, change.id)
    return terms.deposit_bps if terms else 3000


def buyer_page(request, db, token, budget=None, required=(), quoted=None, preferred=None, chat_offer=False):
    change, project, agency = buy_context(db, token)
    if quoted is None and change.state == "published":
        quoted = options(change.lines, None, deposit_bps=quote_deposit(db, change))
    conversation = db.get(QuoteConversation, (change.id, digest(request.cookies.get("scopepay_csrf", ""))))
    return page(request, "buyer", change=change, project=project, agency=agency,
                token=token, options=quoted or {}, budget=budget, required=required, conversation=conversation, preferred=preferred, chat_offer=chat_offer,
                counteroffer=db.get(Counteroffer, change.id))


def priced(data, change, db):
    raw = str(data.get("budget", "")).strip()
    required = data.getlist("required")
    try:
        result = options(change.lines, parse_dollars(raw) if raw else None, required,
                         deposit_bps=quote_deposit(db, change),
                         discount_bps=0 if data.get("chat_offer") else 1000)
    except ValueError:
        raise HTTPException(422, "Enter a valid USD budget and choose services from this quotation.")
    return raw, required, result


@app.get("/r/{token}")
def buyer(request: Request, token: str):
    with Session() as db:
        return buyer_page(request, db, token)


@app.post("/r/{token}/options")
async def counter(request: Request, token: str):
    data = await form(request)
    with Session() as db:
        change, _, _ = buy_context(db, token)
        if change.state != "published":
            raise HTTPException(409, "This quotation is no longer open.")
        budget, required, quoted = priced(data, change, db)
        preferred = None
        if data.get("chat_offer"):
            preferred = next((key for key, offer in quoted.items() if not offer["over"] and not offer["discount"]), None)
        return buyer_page(request, db, token, budget, required, quoted, preferred, bool(data.get("chat_offer")))


@app.post("/api/r/{token}/chat")
async def buyer_chat(request: Request, token: str):
    data = await form(request)
    question = field(data, "question", 500)
    budget = field(data, "budget", 20, required=False)
    throttle(request, "buyer-chat", 12)
    with Session() as db:
        change, _, _ = buy_context(db, token)
        if change.state != "published":
            raise HTTPException(409, "This quotation is no longer open.")
        identifier = (change.id, digest(request.cookies["scopepay_csrf"]))
        conversation = db.get(QuoteConversation, identifier)
        budget = budget or (conversation.budget if conversation else "")
        required = data.getlist("required") or (conversation.required if conversation else [])
        answer, budget, required, offer = await run_in_threadpool(
            negotiate, question, change.lines, budget, required, quote_deposit(db, change)
        )
        state = db.scalar(select(Change.state).where(Change.id == change.id).with_for_update())
        if state != "published":
            raise HTTPException(409, "This quotation is no longer open.")
        conversation = db.get(QuoteConversation, identifier, populate_existing=True)
        turns = conversation.turns if conversation else []
        db.merge(QuoteConversation(change_id=change.id, browser=identifier[1], budget=budget,
                                   required=required, turns=[*turns, {"question": question, "answer": answer}][-12:],
                                   offer=offer))
        db.commit()
        if "text/html" in request.headers.get("accept", ""):
            return destination(f"/r/{token}#quote-chat-title")
        return {"answer": answer}


@app.post("/r/{token}/counteroffer")
async def submit_counteroffer(request: Request, token: str):
    data = await form(request)
    try:
        budget = parse_dollars(field(data, "budget", 20))
    except ValueError:
        raise HTTPException(422, "Enter a valid USD counteroffer budget.")
    note = field(data, "note", 1000)
    throttle(request, "counteroffer", 12)
    with Session() as db:
        change, _, _ = buy_context(db, token)
        state = db.scalar(select(Change.state).where(Change.id == change.id).with_for_update())
        if state != "published":
            raise HTTPException(409, "This quotation is no longer open.")
        db.merge(Counteroffer(change_id=change.id, budget=budget, note=note))
        db.commit()
        return destination(f"/r/{token}#counteroffer")


@app.post("/r/{token}/accept")
async def accept(request: Request, token: str):
    data = await form(request)
    name, email = field(data, "name", 120), email_field(data)
    if not data.get("agree"):
        raise HTTPException(422, "Confirm that you agree to the selected package.")
    with Session() as db:
        change, _, agency = buy_context(db, token)
        _, _, quoted = priced(data, change, db)
        selected = quoted.get(field(data, "choice", 20))
        if not selected:
            raise HTTPException(422, "Select an available package.")
        accepted = {**selected, "name": name, "email": email, "accepted_at": now().isoformat() + "Z",
                    "billing_email": "buyer@example.com" if agency.email is None else email}
        result = db.execute(update(Change).where(Change.id == change.id, Change.state == "published",
                                                Change.expires >= now()).values(
            state="accepted", acceptance=accepted, attempt_id=uid() if selected["deposit"] else None))
        if not result.rowcount:
            raise HTTPException(409, "This quotation has changed. Refresh to see the current status.")
        db.commit()
        return destination(f"/r/{token}/receipt")


@app.post("/r/{token}/decline")
async def decline(request: Request, token: str):
    await form(request)
    with Session() as db:
        change, _, _ = buy_context(db, token)
        result = db.execute(update(Change).where(Change.id == change.id, Change.state == "published").values(state="declined"))
        if not result.rowcount:
            raise HTTPException(409, "Only an open quotation can be declined.")
        db.commit()
        return destination(f"/r/{token}")


def attempt_for(change):
    return {"id": change.attempt_id, "customer": change.customer, "invoice": change.invoice,
            "deposit": change.acceptance["deposit"], "change_id": change.id, "revision": change.id,
            "item": change.item}


def start_payment(token):
    with Session() as db:
        change, project, _ = buy_context(db, token)
        if not change.attempt_id or change.payment_state in {"paid", "voided", "review"}:
            raise HTTPException(409, "This payment cannot be started.")
        if change.invoice_url:
            return change.invoice_url
        key, attempt = change.id, attempt_for(change)
        email, title = change.acceptance["billing_email"], project.name
    def checkpoint(**values):
        with Session() as db:
            db.execute(update(Change).where(Change.id == key).values(**values))
            db.commit()
    url = payments.create_invoice(attempt=attempt, email=email, deposit=attempt["deposit"],
                                  title=title, checkpoint=checkpoint)
    checkpoint(invoice_url=url)
    with Session() as db:
        db.execute(update(Change).where(Change.id == key, Change.payment_state == "unpaid").values(payment_state="pending"))
        db.commit()
    return url


@app.post("/r/{token}/pay")
async def pay(request: Request, token: str):
    await form(request)
    try:
        url = await run_in_threadpool(start_payment, token)
    except payments.PaymentError:
        with Session() as db:
            change, project, agency = buy_context(db, token)
            return page(request, "receipt", 503, error="Sandbox payment is unavailable. Try again later.",
                        change=change, project=project, agency=agency, token=token)
    return destination(url)


@app.get("/r/{token}/receipt")
def receipt(request: Request, token: str):
    with Session() as db:
        change, project, agency = buy_context(db, token)
        return page(request, "receipt", change=change, project=project, agency=agency, token=token)


@app.get("/api/r/{token}/status")
def status(token: str):
    with Session() as db:
        change, _, _ = buy_context(db, token)
        accepted = change.acceptance or {}
        return {"state": change.state, "payment_state": change.payment_state, "status": change.payment_state,
                "total": accepted.get("total", 0), "deposit": accepted.get("deposit", 0),
                "balance": accepted.get("balance", 0) if change.payment_state == "paid" else accepted.get("total", 0)}


def apply_event(event):
    kind = event["type"]
    if kind not in {"invoice.paid", "invoice.payment_failed", "invoice.voided"}:
        return
    invoice = event["data"]["object"]
    with Session() as db:
        if db.get(Event, event["id"]):
            return
        change = db.scalar(select(Change).where(Change.invoice == invoice["id"]))
        if not change:
            return
        attempt = attempt_for(change)
        target = {"invoice.payment_failed": "failed", "invoice.voided": "voided"}.get(kind, "review")
        if not payments.invoice_matches(invoice, attempt):
            target = "review"
        elif kind == "invoice.paid" and payments.verify_paid(invoice, attempt):
            target = "paid"
        db.add(Event(id=event["id"], change_id=change.id, kind=kind))
        allowed = Change.payment_state != "paid" if target == "paid" else Change.payment_state.not_in(
            ["paid", "review"] + (["voided"] if target == "failed" else []))
        db.execute(update(Change).where(Change.id == change.id, allowed).values(payment_state=target))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if not db.get(Event, event["id"]):
                raise


@app.post("/webhooks/stripe")
async def stripe_webhook(request: Request):
    raw = await request.body()
    if len(raw) > 512 * 1024:
        raise HTTPException(413, "Webhook too large.")
    try:
        event = payments.parse_event(raw, request.headers.get("Stripe-Signature", ""))
        await run_in_threadpool(apply_event, event)
    except payments.InvalidEvent:
        raise HTTPException(400, "Invalid Stripe event.")
    except payments.PaymentError:
        raise HTTPException(503, "Payment verification is temporarily unavailable.")
    return {"received": True}
