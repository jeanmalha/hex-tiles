"""Claims: who is printing which service tile.

One person can *claim* a service (the owner). Anyone else can add themselves as a
*builder* who is also printing it. Either can later mark their print as printed.

There are no accounts: creating an entry returns a random token, which the
browser keeps and sends back to update or withdraw that entry. Only a hash of
the token is stored.

Contact details are optional and never sent to the public API; they're only
visible on the admin page / CSV, at /admin?key=<HEX_ADMIN_KEY>. Without that
env var (local runs) a key is generated once into data/admin_key.

Storage: DynamoDB when HEX_TABLE is set (production), otherwise SQLite in
data/claims.db (local).
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import os
import secrets
import sqlite3
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

DATA_DIR = Path(os.environ.get("HEX_DATA", Path(__file__).parent / "data"))
ADMIN_KEY = os.environ.get("HEX_ADMIN_KEY", "")
KEY_FILE = DATA_DIR / "admin_key"

Status = Literal["printing", "printed"]
Role = Literal["owner", "builder"]


class OwnerTaken(Exception):
    """Someone already owns this service."""


# ---------------------------------------------------------------- storage
class SqliteStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS entries (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                service    TEXT NOT NULL,
                role       TEXT NOT NULL CHECK (role IN ('owner', 'builder')),
                status     TEXT NOT NULL CHECK (status IN ('printing', 'printed')),
                name       TEXT NOT NULL,
                contact    TEXT NOT NULL DEFAULT '',
                token_hash TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            -- at most one owner per service
            CREATE UNIQUE INDEX IF NOT EXISTS one_owner ON entries(service) WHERE role = 'owner';
        """)

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        return {**dict(r), "id": str(r["id"])}

    def all(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM entries ORDER BY created_at").fetchall()
        return [self._row(r) for r in rows]

    def get(self, entry_id: str) -> dict | None:
        if not entry_id.isdigit():
            return None
        with self.lock:
            r = self.db.execute("SELECT * FROM entries WHERE id = ?", (int(entry_id),)).fetchone()
        return self._row(r) if r else None

    def create(self, e: dict) -> str:
        with self.lock:
            try:
                cur = self.db.execute(
                    "INSERT INTO entries (service, role, status, name, contact, token_hash, created_at, updated_at)"
                    " VALUES (:service, :role, :status, :name, :contact, :token_hash, :created_at, :updated_at)", e)
                self.db.commit()
            except sqlite3.IntegrityError as ex:
                raise OwnerTaken from ex
        return str(cur.lastrowid)

    def set_status(self, entry: dict, status: str) -> None:
        with self.lock:
            self.db.execute("UPDATE entries SET status = ?, updated_at = ? WHERE id = ?",
                            (status, time.time(), int(entry["id"])))
            self.db.commit()

    def set_token(self, entry: dict, token_hash: str) -> None:
        with self.lock:
            self.db.execute("UPDATE entries SET token_hash = ? WHERE id = ?", (token_hash, int(entry["id"])))
            self.db.commit()

    def merge(self, keep: dict, drop: list[dict], role: str, status: str, contact: str) -> None:
        with self.lock, self.db:  # one transaction
            for d in drop:  # first, so the unique owner index is free for `keep`
                self.db.execute("DELETE FROM entries WHERE id = ?", (int(d["id"]),))
            self.db.execute("UPDATE entries SET role = ?, status = ?, contact = ?, updated_at = ? WHERE id = ?",
                            (role, status, contact, time.time(), int(keep["id"])))

    def delete(self, entry: dict) -> None:
        with self.lock:
            self.db.execute("DELETE FROM entries WHERE id = ?", (int(entry["id"]),))
            self.db.commit()


class DynamoStore:
    """Single table, partition key `pk`:

    - ``E#<id>``       one item per entry (owner or builder)
    - ``O#<service>``  owner lock: written in the same transaction as the owner's
                       entry with attribute_not_exists, so a service can only be
                       claimed once even with concurrent requests.
    """

    def __init__(self, table: str):
        import boto3

        self.table = boto3.resource("dynamodb").Table(table)
        self.client = self.table.meta.client  # accepts plain Python types for this table
        self.name = table

    @staticmethod
    def _out(item: dict) -> dict:
        return {k: float(v) if isinstance(v, Decimal) else v for k, v in item.items() if k != "pk"}

    def all(self) -> list[dict]:
        items, kw = [], {}
        while True:
            # Strongly consistent so the board always includes writes that just happened.
            page = self.table.scan(FilterExpression="begins_with(pk, :e)", ConsistentRead=True,
                                   ExpressionAttributeValues={":e": "E#"}, **kw)
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                break
            kw["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return sorted((self._out(i) for i in items), key=lambda r: r["created_at"])

    def get(self, entry_id: str) -> dict | None:
        item = self.table.get_item(Key={"pk": f"E#{entry_id}"}, ConsistentRead=True).get("Item")
        return self._out(item) if item else None

    def create(self, e: dict) -> str:
        entry_id = secrets.token_hex(8)
        item = {"pk": f"E#{entry_id}", "id": entry_id,
                **{k: Decimal(str(v)) if isinstance(v, float) else v for k, v in e.items()}}
        if e["role"] != "owner":
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
            return entry_id
        try:
            self.client.transact_write_items(TransactItems=[
                {"Put": {"TableName": self.name, "ConditionExpression": "attribute_not_exists(pk)",
                         "Item": {"pk": f"O#{e['service']}", "entry_id": entry_id}}},
                {"Put": {"TableName": self.name, "Item": item}},
            ])
        except self.client.exceptions.TransactionCanceledException as ex:
            raise OwnerTaken from ex
        return entry_id

    def set_status(self, entry: dict, status: str) -> None:
        self.table.update_item(
            Key={"pk": f"E#{entry['id']}"}, ConditionExpression="attribute_exists(pk)",
            UpdateExpression="SET #s = :s, updated_at = :t",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": status, ":t": Decimal(str(time.time()))})

    def set_token(self, entry: dict, token_hash: str) -> None:
        self.table.update_item(
            Key={"pk": f"E#{entry['id']}"}, ConditionExpression="attribute_exists(pk)",
            UpdateExpression="SET token_hash = :h", ExpressionAttributeValues={":h": token_hash})

    def merge(self, keep: dict, drop: list[dict], role: str, status: str, contact: str) -> None:
        """One transaction: update `keep`, delete `drop`, and move the owner lock to
        `keep` if the claim was on one of the dropped entries."""
        ops = [{"Update": {
            "TableName": self.name, "Key": {"pk": f"E#{keep['id']}"},
            "ConditionExpression": "attribute_exists(pk)",
            "UpdateExpression": "SET #r = :r, #s = :s, contact = :c, updated_at = :t",
            "ExpressionAttributeNames": {"#r": "role", "#s": "status"},
            "ExpressionAttributeValues": {":r": role, ":s": status, ":c": contact,
                                          ":t": Decimal(str(time.time()))}}}]
        ops += [{"Delete": {"TableName": self.name, "Key": {"pk": f"E#{d['id']}"},
                            "ConditionExpression": "attribute_exists(pk)"}} for d in drop]
        old_owner = next((d for d in drop if d["role"] == "owner"), None)
        if old_owner:
            ops.append({"Update": {
                "TableName": self.name, "Key": {"pk": f"O#{keep['service']}"},
                "ConditionExpression": "entry_id = :old",
                "UpdateExpression": "SET entry_id = :new",
                "ExpressionAttributeValues": {":old": old_owner["id"], ":new": keep["id"]}}})
        self.client.transact_write_items(TransactItems=ops)

    def delete(self, entry: dict) -> None:
        ops = [{"Delete": {"TableName": self.name, "Key": {"pk": f"E#{entry['id']}"}}}]
        if entry["role"] == "owner":
            ops.append({"Delete": {"TableName": self.name, "Key": {"pk": f"O#{entry['service']}"},
                                   "ConditionExpression": "entry_id = :id",
                                   "ExpressionAttributeValues": {":id": entry["id"]}}})
        self.client.transact_write_items(TransactItems=ops)


store: SqliteStore | DynamoStore | None = None
_known_services: set[str] = set()


def init(services: set[str]) -> None:
    global store, ADMIN_KEY
    _known_services.update(services)
    table = os.environ.get("HEX_TABLE")
    store = DynamoStore(table) if table else SqliteStore(DATA_DIR / "claims.db")
    if not ADMIN_KEY:
        if table:
            raise RuntimeError("HEX_ADMIN_KEY must be set when using DynamoDB")
        # Local run without a configured key: make one once and keep it next to the database.
        if not KEY_FILE.exists():
            KEY_FILE.write_text(secrets.token_urlsafe(18))
            KEY_FILE.chmod(0o600)
        ADMIN_KEY = KEY_FILE.read_text().strip()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- rate limit
_hits: dict[str, deque] = defaultdict(deque)
_hits_lock = threading.Lock()


def client_ip(request: Request) -> str:
    # Behind CloudFront the real viewer is in CloudFront-Viewer-Address ("ip:port").
    # app.py only accepts requests that came through CloudFront when deployed.
    viewer = request.headers.get("cloudfront-viewer-address")
    if viewer:
        return viewer.rsplit(":", 1)[0]
    return request.client.host if request.client else "?"


def _rate_limit(request: Request, limit: int = 30, window: float = 600) -> None:
    """Cap writes per client IP (30 per 10 minutes). In-memory, so per server instance."""
    ip = client_ip(request)
    now = time.monotonic()
    with _hits_lock:
        q = _hits[ip]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(429, "Too many changes from this address. Try again in a few minutes.")
        q.append(now)


# ---------------------------------------------------------------- models
class NewEntry(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    contact: str = Field("", max_length=120)
    status: Status = "printing"

    @field_validator("name", "contact")
    @classmethod
    def _clean(cls, v: str) -> str:
        v = " ".join(v.split())  # collapse whitespace / strip control chars like newlines
        return "".join(ch for ch in v if ch.isprintable())

    @field_validator("name")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v:
            raise ValueError("name can't be blank")
        return v


class StatusUpdate(BaseModel):
    status: Status


# ---------------------------------------------------------------- router
router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}


def _public(row: dict) -> dict:
    return {"id": row["id"], "name": row["name"], "status": row["status"], "since": row["updated_at"]}


@router.get("/api/board")
def board(response: Response):
    """Every service that has activity, plus totals. No contact details.

    Cached for a few seconds at CloudFront so many open pages polling at once
    cost one Lambda call; clients add ?fresh=<n> after their own changes."""
    response.headers["Cache-Control"] = "public, max-age=5"
    rows = store.all()
    out: dict[str, dict] = {}
    for r in rows:
        s = out.setdefault(r["service"], {"owner": None, "builders": [], "printing": 0, "printed": 0})
        if r["role"] == "owner":
            s["owner"] = _public(r)
        else:
            s["builders"].append(_public(r))
        s[r["status"]] += 1
    return {"services": out, "totals": {
        "services": len(_known_services),
        "claimed": sum(1 for s in out.values() if s["owner"]),
        "printed_services": sum(1 for s in out.values() if s["printed"]),
        "builders": len({r["name"].lower() for r in rows}),
        "prints": sum(s["printed"] for s in out.values()),
    }, "leaders": _leaders(rows)}


def _leaders(rows: list[dict], top: int = 10) -> list[dict]:
    """Builders ranked by tiles printed, then tiles in progress, then who joined first.

    No accounts, so entries are grouped by name (case-insensitive); the first
    spelling seen is the one shown. Rows arrive oldest first."""
    agg: dict[str, dict] = {}
    for r in rows:
        a = agg.setdefault(r["name"].casefold(), {"name": r["name"], "printed": 0, "printing": 0,
                                                   "first": r["created_at"]})
        a[r["status"]] += 1
    ranked = sorted(agg.values(), key=lambda a: (-a["printed"], -a["printing"], a["first"]))[:top]
    return [{"name": a["name"], "printed": a["printed"], "printing": a["printing"]} for a in ranked]


def _create(service: str, role: Role, body: NewEntry) -> dict:
    if service not in _known_services:
        raise HTTPException(404, "unknown service")
    token = secrets.token_urlsafe(24)
    now = time.time()
    try:
        entry_id = store.create({"service": service, "role": role, "status": body.status,
                                 "name": body.name, "contact": body.contact,
                                 "token_hash": _hash(token), "created_at": now, "updated_at": now})
    except OwnerTaken:
        raise HTTPException(409, "Someone has just claimed this service. You can still print one too.")
    return {"id": entry_id, "token": token, "role": role, "service": service}


@router.post("/api/services/{service}/claim", status_code=201)
def claim(service: str, body: NewEntry, request: Request):
    _rate_limit(request)
    return _create(service, "owner", body)


@router.post("/api/services/{service}/builders", status_code=201)
def add_builder(service: str, body: NewEntry, request: Request):
    _rate_limit(request)
    return _create(service, "builder", body)


def _own(entry_id: str, token: str | None) -> dict:
    row = store.get(entry_id)
    if not row:
        raise HTTPException(404, "entry not found")
    if not token or not secrets.compare_digest(row["token_hash"], _hash(token)):
        raise HTTPException(403, "this entry was made from another browser")
    return row


@router.patch("/api/entries/{entry_id}")
def update(entry_id: str, body: StatusUpdate, request: Request,
           x_entry_token: str | None = Header(default=None)):
    _rate_limit(request)
    store.set_status(_own(entry_id, x_entry_token), body.status)
    return {"ok": True}


@router.delete("/api/entries/{entry_id}", status_code=204)
def withdraw(entry_id: str, request: Request, x_entry_token: str | None = Header(default=None)):
    _rate_limit(request)
    store.delete(_own(entry_id, x_entry_token))
    return Response(status_code=204)


# ---------------------------------------------------------------- admin
def _check_admin(key: str | None) -> None:
    if not ADMIN_KEY:
        raise HTTPException(404)
    if not key or not secrets.compare_digest(key, ADMIN_KEY):
        raise HTTPException(403, "wrong admin key")


def _all_rows() -> list[dict]:
    return sorted(store.all(), key=lambda r: (r["service"], r["role"] != "owner", r["created_at"]))


COLS = ["id", "service", "role", "status", "name", "contact", "created_at", "updated_at"]


def _fmt_time(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t))


@router.get("/admin/claims.csv")
def admin_csv(key: str | None = None):
    _check_admin(key)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLS)
    for r in _all_rows():
        w.writerow([r["id"], r["service"], r["role"], r["status"], r["name"], r["contact"],
                    _fmt_time(r["created_at"]), _fmt_time(r["updated_at"])])
    return Response(buf.getvalue(), media_type="text/csv", headers={
        **NO_STORE, "Content-Disposition": 'attachment; filename="hex-tile-claims.csv"'})


def _duplicates(rows: list[dict]) -> dict[str, str]:
    """Entries that share a service and a name (case-insensitive) with another entry.

    Returns {entry id: hint}. Usually someone joined twice, or claimed it on one
    device and joined on another; the stale one is the one still "printing"."""
    groups = defaultdict(list)
    for r in rows:
        groups[(r["service"], r["name"].casefold())].append(r)
    out = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        printed = any(r["status"] == "printed" for r in group)
        for r in group:
            out[r["id"]] = ("likely stale: same name already printed" if printed and r["status"] == "printing"
                            else f"same name ×{len(group)}")
    return out


@router.get("/admin", response_class=HTMLResponse)
def admin_page(key: str | None = None, dups: bool = False):
    _check_admin(key)
    rows = _all_rows()
    dup = _duplicates(rows)
    groups = defaultdict(list)
    for r in rows:
        groups[(r["service"], r["name"].casefold())].append(r)
    shown = [r for r in rows if r["id"] in dup] if dups else rows
    e = html.escape
    k = e(key or "")

    def row_html(r: dict) -> str:
        hint = dup.get(r["id"])
        stale = hint and hint.startswith("likely stale")
        what = f"{r['name']} · {r['service']} · {r['role']} · {r['status']}"
        warn = " This releases the claim, so someone else can claim the service." if r["role"] == "owner" else ""
        group = groups.get((r["service"], r["name"].casefold()), [])
        fix = ""
        if len(group) > 1:
            keep, role, status = _merge_plan(group)
            plan = (f"Merge {len(group)} entries for {r['name']} on {r['service']} into one: "
                    f"{'claim' if role == 'owner' else 'builder'}, {status}. "
                    f"The browser that last updated one (at {_fmt_time(keep['updated_at'])}) keeps it; "
                    f"other browsers lose it.")
            ids = ",".join(g["id"] for g in group)
            fix = (f"<form method='post' action='/admin/merge?ids={e(ids)}&amp;key={k}{'&amp;dups=1' if dups else ''}'"
                   f" data-plan='{e(plan)}' onsubmit='return confirm(this.dataset.plan)'>"
                   f"<button class='fix'>Fix it</button></form>")
        return (
            f"<tr class='{'stale' if stale else ''}'><td>{e(r['service'])}</td><td>{e(r['role'])}</td>"
            f"<td class='{e(r['status'])}'>{e(r['status'])}</td>"
            f"<td>{e(r['name'])}{f' <span class=dup>{e(hint)}</span>' if hint else ''}</td>"
            f"<td>{e(r['contact'])}</td><td>{_fmt_time(r['updated_at'])}</td>"
            f"<td class='acts'>{fix}<form method='post' action='/admin/entries/{e(r['id'])}/recover?key={k}'>"
            f"<button title='Make a link that hands this entry back to whoever opens it'>Recovery link</button></form>"
            f"<form method='post' action='/admin/entries/{e(r['id'])}/delete?key={k}{'&amp;dups=1' if dups else ''}'"
            f" data-what='{e(what)}' data-warn='{e(warn)}' onsubmit='return confirmDelete(this)'>"
            f"<button class='del'>Delete</button></form></td></tr>")

    body = "".join(row_html(r) for r in shown)
    n_dup = len(dup)
    dup_link = (f"<a href='/admin?key={k}'>Show all</a>" if dups else
                f"<a href='/admin?key={k}&amp;dups=1'>Show {n_dup} possible duplicate{'s' if n_dup != 1 else ''}</a>"
                if n_dup else "No duplicates")
    page = f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Claims admin</title><meta name="robots" content="noindex">
<style>
 body{{font:14px/1.4 ui-sans-serif,system-ui;margin:24px;background:#0e1012;color:#ece8df}}
 table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:6px 10px;border-bottom:1px solid #2a3036}}
 th{{color:#8b9198;font-weight:500}} .printed{{color:#7bd389}} .printing{{color:#ffb347}} a{{color:#ff9900}}
 .wrap{{overflow-x:auto}} button{{font:inherit;background:#22272c;color:#ece8df;border:1px solid #3a4148;border-radius:6px;padding:3px 8px;cursor:pointer}}
 .acts{{white-space:nowrap}} .acts form{{display:inline;margin-right:6px}} button.del{{color:#ff8a80;border-color:#5a3434}} button.fix{{background:#ff9900;color:#111;border-color:#ff9900;font-weight:600}}
 .dup{{font-size:12px;color:#ffb347;margin-left:6px}} tr.stale td{{background:#2a2115}}
</style>
<script>function confirmDelete(f){{return confirm("Delete this entry permanently?\n\n"+f.dataset.what+"\n"+f.dataset.warn);}}</script>
<h1>Claims · {len(rows)} entries</h1>
<p><a href="/admin/claims.csv?key={k}">Download CSV</a> · {dup_link}</p>
<div class="wrap"><table><tr><th>Service</th><th>Role</th><th>Status</th><th>Name</th><th>Contact</th><th>Updated</th><th></th></tr>
{body}</table></div>"""
    return HTMLResponse(page, headers=NO_STORE)


def _merge_plan(group: list[dict]) -> tuple[dict, str, str]:
    """Which entry survives a merge, and with what role and status.

    The survivor is the most recently updated entry: its token is the one a
    browser used last, so that browser keeps control. It takes the claim if any
    entry had it, and counts as printed if any entry was printed."""
    keep = max(group, key=lambda r: (r["updated_at"], r["created_at"]))
    role = "owner" if any(r["role"] == "owner" for r in group) else "builder"
    status = "printed" if any(r["status"] == "printed" for r in group) else "printing"
    return keep, role, status


@router.post("/admin/merge")
def admin_merge(ids: str, key: str | None = None, dups: bool = False):
    """Merge duplicate entries (same service, same name) into one. See _merge_plan."""
    _check_admin(key)
    group = [r for r in (store.get(i) for i in dict.fromkeys(ids.split(","))) if r]
    if len(group) < 2:
        raise HTTPException(409, "nothing to merge: the entries changed, go back and reload")
    if len({(r["service"], r["name"].casefold()) for r in group}) != 1:
        raise HTTPException(422, "only entries with the same service and name can be merged")
    keep, role, status = _merge_plan(group)
    drop = [r for r in group if r["id"] != keep["id"]]
    contact = keep["contact"] or next((r["contact"] for r in sorted(drop, key=lambda r: -r["updated_at"])
                                       if r["contact"]), "")
    store.merge(keep, drop, role, status, contact)
    print(f"admin merged {[d['id'] for d in drop]} into {keep['id']}: {keep['service']} {role} {status}")
    back = f"/admin?key={urllib.parse.quote(key or '')}" + ("&dups=1" if dups else "")
    return RedirectResponse(back, status_code=303, headers=NO_STORE)


@router.post("/admin/entries/{entry_id}/delete")
def admin_delete(entry_id: str, key: str | None = None, dups: bool = False):
    """Delete an entry (stale or duplicate). Deleting an owner frees the claim."""
    _check_admin(key)
    row = store.get(entry_id)
    if row:  # already gone is fine: e.g. a double-submitted form
        store.delete(row)
        print(f"admin deleted entry {row['id']}: {row['service']} {row['role']} {row['status']}")
    back = f"/admin?key={urllib.parse.quote(key or '')}" + ("&dups=1" if dups else "")
    return RedirectResponse(back, status_code=303, headers=NO_STORE)


@router.post("/admin/entries/{entry_id}/recover", response_class=HTMLResponse)
def admin_recover(entry_id: str, key: str | None = None):
    """Give an entry a new token and show a link that binds it to whoever opens it.

    For people who lost their browser's token (cleared storage, new device...).
    The old token stops working. The token is in the URL fragment, so it isn't
    sent to the server or written to access logs when the link is opened."""
    _check_admin(key)
    row = store.get(entry_id)
    if not row:
        raise HTTPException(404, "entry not found")
    token = secrets.token_urlsafe(24)
    store.set_token(row, _hash(token))
    e = html.escape
    frag = f"#recover={row['id']}.{token}"
    page = f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Recovery link</title><meta name="robots" content="noindex">
<style>body{{font:14px/1.5 ui-sans-serif,system-ui;margin:24px;background:#0e1012;color:#ece8df;max-width:720px}}
input{{width:100%;font:13px ui-monospace,monospace;padding:8px;background:#181b1f;color:#ece8df;border:1px solid #3a4148;border-radius:6px}}
a{{color:#ff9900}}</style>
<h1>Recovery link</h1>
<p><b>{e(row['name'])}</b> · {e(row['service'])} · {e(row['role'])} · {e(row['status'])}</p>
<p>Send this to them. Opening it hands the entry to that browser; any older link or browser for this
entry stops working.</p>
<input id="l" readonly value="{e(frag)}" onclick="this.select()">
<script>const l=document.getElementById("l"); l.value=location.origin+"/"+l.value;</script>
<p>Several entries for the same person can share one link: join the parts after
<code>recover=</code> with commas.</p>
<p><a href="/admin?key={e(key or '')}">Back to claims</a></p>"""
    return HTMLResponse(page, headers=NO_STORE)
