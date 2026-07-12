# Nova Chat — Real-Time Chat Application

An advanced real-time chat application built on **FastAPI** with native
WebSockets (no Socket.IO dependency). Same "Nova" dark/green look as the
earlier versions of this project.

## Features

- **User authentication** — register / log in / log out, passwords hashed
  with Werkzeug's `generate_password_hash`, session stored in a signed
  cookie (Starlette `SessionMiddleware`).
- **Multiple chat rooms** — a default "General" room plus create-your-own
  rooms from the sidebar. Every connected browser is subscribed to all
  rooms' events so unread badges and notifications work even for rooms
  you're not currently viewing.
- **Multimedia sharing** — upload images (png/jpg/gif/webp) or videos
  (mp4/webm/mov) via the 📎 button; they're saved to `static/uploads/` and
  rendered inline in the chat.
- **Persistent message history** — every text/image/video message is
  stored in SQLite (`nova_chat.db`) and reloaded when you open a room.
- **Emoji picker** — the 😀 button opens a grid of emoji you can insert
  into the message box.
- **Notifications** — desktop notifications (browser Notification API)
  for messages in other rooms or while the tab isn't focused, plus an
  in-app toast and an unread-count badge per room in the sidebar.
- **Typing indicator** and a live connection status readout, with
  automatic WebSocket reconnect if the connection drops.

## Project layout

```
nova_fastapi/
  app.py                 FastAPI app: auth, REST API, WebSocket handler
  requirements.txt
  templates/
    login.html
    register.html
    chat.html
  static/
    css/style.css
    js/chat.js            client-side WebSocket wrapper + UI logic
    uploads/               shared media lands here at runtime
  nova_chat.db             created automatically on first run
```

## Run it

1. Install dependencies (ideally in a virtual environment):
   ```
   pip install -r requirements.txt
   ```

2. Start the server:
   ```
   uvicorn app:app --reload --host 0.0.0.0 --port 8000
   ```
   (or just `python app.py`, which does the same thing).

3. Open **http://127.0.0.1:8000** in a browser, register an account, and
   log in. Open a second browser (or an incognito window) and register a
   second account to chat between the two.

4. To let other devices on your network connect, use your machine's LAN
   IP instead of `127.0.0.1` (see the notes from earlier in this project
   about LAN vs. internet access — the same applies here).

## How the pieces fit together

- **Auth**: `SessionMiddleware` signs a cookie holding `user_id`. Two
  FastAPI dependencies, `require_user_page` (redirects to `/login`) and
  `require_user_api` (returns 401 JSON), gate the HTML and API routes.
- **Realtime transport**: a single `/ws` WebSocket per browser tab.
  Messages are plain JSON envelopes like `{"type": "send_message",
  "room_id": 1, "content": "hi"}`; the server dispatches on `type` inside
  `handle_ws_message`. The client wraps this in a small `NovaSocket`
  class (in `chat.js`) that mimics `socket.emit(...)` / `socket.on(...)`
  so the rest of the front-end code reads like it's using Socket.IO.
- **Rooms**: an in-memory `ConnectionManager` tracks which WebSocket
  connections belong to which room id. On connect, a socket auto-joins
  *every* existing room (so background notifications work); switching
  the active room in the UI just changes what's rendered and asks for
  that room's history — it doesn't unsubscribe you from the others.
- **Uploads**: `POST /api/upload` is a normal HTTP endpoint (multipart
  form), because browsers can't stream `<input type=file>` data over a
  WebSocket easily. After saving the file it inserts a message row and
  then broadcasts a `receive_message` event over the WebSocket so every
  connected client sees the new image/video immediately.
- **History**: stored in SQLite (`messages` table). Sent to a client on
  demand via a `get_history` WebSocket message.

## Notes / things you may want to extend

- Uploaded files aren't scanned or resized — for production use you'd
  want size/type validation hardening and maybe thumbnailing for large
  images/videos.
- Rooms are open to any logged-in user (no private/invite-only rooms yet).
- The SQLite connection is opened fresh per operation for simplicity;
  for heavier concurrent load you'd want a connection pool or to switch
  to `asyncpg`/Postgres.
- There's no "forgot password" flow or email verification — usernames
  and passwords only.
