"""
Nova Chat - Advanced chat application built on FastAPI.

Features:
- User authentication (register / login / logout) with hashed passwords
  and cookie-based sessions
- Multiple chat rooms (create, list, join, switch)
- Real-time messaging over a native WebSocket (no Socket.IO dependency)
- Multimedia sharing (images & videos, uploaded and rendered inline)
- Persistent message history (SQLite), loaded when a room is opened
- Emoji picker
- Notifications: desktop notifications (browser Notification API) +
  in-app unread badges per room, driven by events pushed from here

Run:
    uvicorn app:app --reload --host 0.0.0.0 --port 8000
Then open http://127.0.0.1:8000 in a browser. Open a second browser (or an
incognito window) to chat as a different user.
"""

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional

from fastapi import (
    FastAPI, Request, Form, File, UploadFile, WebSocket, WebSocketDisconnect,
    Depends, HTTPException
)
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from werkzeug.security import generate_password_hash, check_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "nova_chat.db")
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads")
ALLOWED_IMAGE = {"png", "jpg", "jpeg", "gif", "webp"}
ALLOWED_VIDEO = {"mp4", "webm", "mov"}
HISTORY_PAGE_SIZE = 60

NAME_COLORS = [
    "#2ecc87", "#4fa8e0", "#e0a84f", "#c96fe0", "#e0704f",
    "#5fd6c8", "#e0c04f", "#8f7be0",
]

os.makedirs(UPLOAD_DIR, exist_ok=True)

app = FastAPI(title="Nova Chat")
app.add_middleware(SessionMiddleware, secret_key=os.environ.get("NOVA_SECRET_KEY", "nova-chat-dev-secret-change-me"))
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------
@contextmanager
def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with db_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                color TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                created_by INTEGER,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                user_id INTEGER,
                username TEXT NOT NULL,
                color TEXT NOT NULL,
                msg_type TEXT NOT NULL,      -- 'text' | 'image' | 'video'
                content TEXT,
                media_url TEXT,
                timestamp TEXT NOT NULL,
                FOREIGN KEY (room_id) REFERENCES rooms (id)
            );
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO rooms (name, created_by, created_at) VALUES (?, NULL, ?)",
            ("General", now_iso()),
        )


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def display_time(iso_ts):
    try:
        dt = datetime.fromisoformat(iso_ts)
    except ValueError:
        return iso_ts
    return dt.strftime("%I:%M %p")


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
def get_current_user(request: Request) -> Optional[dict]:
    uid = request.session.get("user_id")
    if not uid:
        return None
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    return dict(row) if row else None


def require_user_page(request: Request) -> dict:
    """Dependency for HTML pages: redirect to /login if not authenticated."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def require_user_api(request: Request) -> dict:
    """Dependency for JSON endpoints: 401 if not authenticated."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def pop_flash(request: Request):
    flash = request.session.pop("flash", None)
    return [flash] if flash else []


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
@app.get("/")
def index(request: Request):
    user = get_current_user(request)
    return RedirectResponse("/chat" if user else "/login")


@app.get("/register")
def register_page(request: Request):
    if get_current_user(request):
        return RedirectResponse("/chat")
    return templates.TemplateResponse(
        request, "register.html", {"flashes": pop_flash(request)}
    )


@app.post("/register")
def register_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    confirm: str = Form(...),
):
    username = username.strip()
    error = None
    if len(username) < 3:
        error = "Username must be at least 3 characters."
    elif len(password) < 6:
        error = "Password must be at least 6 characters."
    elif password != confirm:
        error = "Passwords do not match."
    else:
        with db_conn() as conn:
            existing = conn.execute(
                "SELECT id FROM users WHERE username = ?", (username,)
            ).fetchone()
            if existing:
                error = "That username is already taken."
            else:
                count = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
                color = NAME_COLORS[count % len(NAME_COLORS)]
                conn.execute(
                    "INSERT INTO users (username, password_hash, color, created_at) VALUES (?, ?, ?, ?)",
                    (username, generate_password_hash(password), color, now_iso()),
                )

    if error:
        request.session["flash"] = {"category": "error", "message": error}
        return RedirectResponse("/register", status_code=303)

    request.session["flash"] = {"category": "success", "message": "Account created! You can log in now."}
    return RedirectResponse("/login", status_code=303)


@app.get("/login")
def login_page(request: Request):
    if get_current_user(request):
        return RedirectResponse("/chat")
    return templates.TemplateResponse(
        request, "login.html", {"flashes": pop_flash(request)}
    )


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ?", (username.strip(),)
        ).fetchone()

    if row and check_password_hash(row["password_hash"], password):
        request.session["user_id"] = row["id"]
        return RedirectResponse("/chat", status_code=303)

    request.session["flash"] = {"category": "error", "message": "Invalid username or password."}
    return RedirectResponse("/login", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login")


# ---------------------------------------------------------------------------
# Chat page + REST API (rooms, uploads)
# ---------------------------------------------------------------------------
@app.get("/chat")
def chat_page(request: Request, user: dict = Depends(require_user_page)):
    return templates.TemplateResponse(
        request, "chat.html", {"username": user["username"], "color": user["color"]}
    )


@app.get("/api/rooms")
def list_rooms(user: dict = Depends(require_user_api)):
    with db_conn() as conn:
        rows = conn.execute("SELECT id, name FROM rooms ORDER BY name ASC").fetchall()
    return [{"id": r["id"], "name": r["name"]} for r in rows]


@app.post("/api/rooms")
async def create_room(request: Request, user: dict = Depends(require_user_api)):
    body = await request.json()
    name = (body or {}).get("name", "").strip()
    if not name or len(name) > 40:
        return JSONResponse({"error": "Room name must be 1-40 characters."}, status_code=400)

    with db_conn() as conn:
        try:
            conn.execute(
                "INSERT INTO rooms (name, created_by, created_at) VALUES (?, ?, ?)",
                (name, user["id"], now_iso()),
            )
        except sqlite3.IntegrityError:
            return JSONResponse({"error": "A room with that name already exists."}, status_code=409)
        room = conn.execute("SELECT id, name FROM rooms WHERE name = ?", (name,)).fetchone()

    payload = {"type": "room_created", "id": room["id"], "name": room["name"]}
    await manager.broadcast_all(payload)
    return {"id": room["id"], "name": room["name"]}


def _classify_file(filename: str):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in ALLOWED_IMAGE:
        return "image", ext
    if ext in ALLOWED_VIDEO:
        return "video", ext
    return None, ext


@app.post("/api/upload")
async def upload_media(
    request: Request,
    room_id: str = Form(...),
    file: UploadFile = File(...),
    user: dict = Depends(require_user_api),
):
    kind, ext = _classify_file(file.filename or "")
    if not kind:
        return JSONResponse(
            {"error": "Only images (png/jpg/gif/webp) and videos (mp4/webm/mov) are allowed."},
            status_code=400,
        )

    safe_name = f"{uuid.uuid4().hex}.{ext}"
    dest_path = os.path.join(UPLOAD_DIR, safe_name)
    content = await file.read()
    with open(dest_path, "wb") as f:
        f.write(content)
    media_url = f"/static/uploads/{safe_name}"

    ts = now_iso()
    with db_conn() as conn:
        cur = conn.execute(
            "INSERT INTO messages (room_id, user_id, username, color, msg_type, content, media_url, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (int(room_id), user["id"], user["username"], user["color"], kind, None, media_url, ts),
        )
        message_id = cur.lastrowid

    payload = {
        "type": "receive_message",
        "id": message_id,
        "room_id": int(room_id),
        "username": user["username"],
        "color": user["color"],
        "kind": kind,
        "content": None,
        "media_url": media_url,
        "time": display_time(ts),
    }
    await manager.broadcast(int(room_id), payload)
    return {"ok": True}


# ---------------------------------------------------------------------------
# WebSocket connection manager
# ---------------------------------------------------------------------------
class ConnectionManager:
    def __init__(self):
        self.connections: set[WebSocket] = set()
        self.rooms: dict[int, set[WebSocket]] = {}

    def register(self, ws: WebSocket):
        self.connections.add(ws)

    def join(self, ws: WebSocket, room_id: int):
        self.rooms.setdefault(room_id, set()).add(ws)

    def disconnect(self, ws: WebSocket):
        self.connections.discard(ws)
        for members in self.rooms.values():
            members.discard(ws)

    async def broadcast(self, room_id: int, payload: dict, exclude: Optional[WebSocket] = None):
        dead = []
        for ws in list(self.rooms.get(room_id, set())):
            if ws is exclude:
                continue
            try:
                await ws.send_text(json.dumps(payload))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)

    async def broadcast_all(self, payload: dict):
        dead = []
        for ws in list(self.connections):
            try:
                await ws.send_text(json.dumps(payload))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


manager = ConnectionManager()


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    user_id = websocket.session.get("user_id")
    if not user_id:
        await websocket.close(code=4401)
        return

    with db_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        await websocket.close(code=4401)
        return
    user = dict(row)

    await websocket.accept()
    manager.register(websocket)

    with db_conn() as conn:
        room_rows = conn.execute("SELECT id FROM rooms").fetchall()
    for r in room_rows:
        manager.join(websocket, r["id"])

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            await handle_ws_message(websocket, user, data)
    except WebSocketDisconnect:
        manager.disconnect(websocket)


async def handle_ws_message(websocket: WebSocket, user: dict, data: dict):
    msg_type = data.get("type")

    if msg_type == "join_rooms":
        for room_id in data.get("room_ids", []):
            manager.join(websocket, int(room_id))

    elif msg_type == "get_history":
        room_id = int(data.get("room_id"))
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT ?",
                (room_id, HISTORY_PAGE_SIZE),
            ).fetchall()
        history = [
            {
                "id": r["id"],
                "room_id": room_id,
                "username": r["username"],
                "color": r["color"],
                "kind": r["msg_type"],
                "content": r["content"],
                "media_url": r["media_url"],
                "time": display_time(r["timestamp"]),
            }
            for r in reversed(rows)
        ]
        await websocket.send_text(json.dumps({"type": "history", "room_id": room_id, "messages": history}))

    elif msg_type == "typing":
        room_id = int(data.get("room_id"))
        await manager.broadcast(
            room_id,
            {"type": "typing", "username": user["username"], "room_id": room_id},
            exclude=websocket,
        )

    elif msg_type == "send_message":
        room_id = int(data.get("room_id"))
        text = (data.get("content") or "").strip()[:2000]
        if not text:
            return
        ts = now_iso()
        with db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO messages (room_id, user_id, username, color, msg_type, content, media_url, timestamp) "
                "VALUES (?, ?, ?, ?, 'text', ?, NULL, ?)",
                (room_id, user["id"], user["username"], user["color"], text, ts),
            )
            message_id = cur.lastrowid
        await manager.broadcast(
            room_id,
            {
                "type": "receive_message",
                "id": message_id,
                "room_id": room_id,
                "username": user["username"],
                "color": user["color"],
                "kind": "text",
                "content": text,
                "media_url": None,
                "time": display_time(ts),
            },
        )


@app.on_event("startup")
def on_startup():
    init_db()


if __name__ == "__main__":
    import uvicorn
    init_db()
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
