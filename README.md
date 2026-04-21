# 🚁 Drone Interceptor Pro — FPV Edition

A real-time 3D drone simulator with a browser-based FPV (first-person view) renderer, UDP/TCP control interfaces, diagnostic logging, and session comparison tools.

---

## Overview

Drone Interceptor Pro simulates a player-controlled drone flying through a 3D environment populated by autonomous bot drones. You control the player drone by sending JSON commands over UDP or TCP. A Three.js-powered browser view streams the live world state over WebSocket. Every session is automatically logged to a `diags/` directory for later analysis and comparison.

```
┌─────────────────────────────────────────────────────┐
│                    server.py                        │
│                                                     │
│  ┌──────────┐   ┌──────────┐   ┌────────────────┐  │
│  │ DroneSimple│  │   Bot[]  │   │  DiagLogger    │  │
│  │ (player)  │  │ (AI bots)│   │  diag0.json …  │  │
│  └─────┬─────┘  └────┬─────┘   └────────────────┘  │
│        │              │                              │
│  ┌─────▼──────────────▼──────┐                      │
│  │       game_loop (20 Hz)   │                      │
│  └─────────────┬─────────────┘                      │
│                │ WebSocket :8765                     │
└────────────────┼────────────────────────────────────┘
                 │
     ┌───────────▼───────────┐
     │   Browser :8080        │
     │   Three.js FPV View    │
     │   + Radar + HUD        │
     └───────────────────────┘

Control input:
  UDP :6060   ◄── control.py / nc / ESP32 / any script
  TCP :6061   ◄── nc localhost 6061
```

---

## Files

| File | Description |
|---|---|
| `server.py` | Main server — game loop, physics, bots, WebSocket, HTTP, UDP, TCP, diagnostics |
| `control.py` | Keyboard controller — sends UDP commands in real time |
| `diagview.py` | Interactive chart viewer for a single diag session |
| `compare_diag.py` | Multi-session comparator with scoring and radar chart |

---

## Quick Start

### 1. Install dependencies

```bash
pip install websockets matplotlib numpy --break-system-packages
```

### 2. Start the server

```bash
python server.py
```

The server starts:
- **HTTP** on `:8080` — open `http://localhost:8080` in your browser for the FPV view
- **WebSocket** on `:8765` — browser connects automatically
- **UDP** on `:6060` — send control commands here
- **TCP** on `:6061` — alternative control interface

### 3. Fly the drone

**Option A — keyboard controller (recommended):**
```bash
python control.py
```

**Option B — one-shot UDP command:**
```bash
echo '{"dir":"w","speed":200,"duration":0.5}' | nc -u localhost 6060
```

**Option C — interactive TCP session:**
```bash
nc localhost 6061
```

---

## Control Reference

All control commands are JSON objects with three fields:

```json
{ "dir": "w", "speed": 100, "duration": 0.5 }
```

| Field | Type | Range | Description |
|---|---|---|---|
| `dir` | string | see below | Direction of movement |
| `speed` | float | 0 – 500 | Speed as % of max (100 = ~80 units/s) |
| `duration` | float | 0 – 10 | How long the movement lasts (seconds) |

### Direction Keys

| Key | Action |
|---|---|
| `w` | Forward |
| `s` | Backward |
| `a` | Strafe left |
| `d` | Strafe right |
| `r` | Ascend |
| `f` | Descend |
| `q` | Yaw left (rotate CCW) |
| `e` | Yaw right (rotate CW) |

> Movement is **drone-relative** — forward always means the direction the drone is facing, regardless of world orientation.

---

## `control.py` — Keyboard Controller

```
control.py  →  UDP socket  →  server.py  →  game_loop
```

`control.py` reads single keystrokes from the terminal (no Enter required) and immediately fires a UDP packet to `localhost:6060`. Each packet moves the drone for `DURATION` seconds at `SPEED` percent throttle.

```python
# Tunable at the top of control.py
HOST     = "127.0.0.1"
PORT     = 6060
SPEED    = 70       # 0–500
DURATION = 0.2      # seconds per keypress burst
```

Press `k` to quit the controller cleanly.

**How it works internally:**
1. `tty.setraw()` puts the terminal into raw mode so each keypress is captured instantly.
2. The key is packed into a JSON object and sent via a persistent UDP socket (no handshake overhead).
3. `server.py` receives the datagram, calls `player.control(dir, speed, duration)`, and responds with the updated drone state.
4. The browser view updates automatically via WebSocket at 20 Hz.

---

## Physics Model

The drone uses a simple, no-gravity physics model (`DroneSimple`):

- Movement is immediate — no inertia or drag.
- Commands create timed "move vectors" that expire after `duration` seconds.
- Multiple overlapping commands stack (you can move and yaw simultaneously).
- World bounds: ±450 units on X/Z, altitude 1.5 – 200 m.
- Yaw rate: 2.5 rad/s at speed=100.
- Move speed: 80 world-units/s at speed=100.

---

## Diagnostic Logging

Every server run automatically creates a new `diags/diag{N}.json` file (up to `diag100`). The logger samples the game state at **10 Hz** and records:

- Player position (x, y, z) and speed
- Per-bot: 3D distance, 2D ground distance, and delta components (dx, dy, dz)

Auto-flush to disk happens every 30 seconds and on clean shutdown.

You can tag sessions with metadata at runtime:
```python
diag.set_meta(method="manual_keyboard", notes="baseline run")
```

### View a single session

```bash
python diagview.py diags/diag3.json
# or omit the path for a file picker dialog:
python diagview.py
```

Shows five charts: 3D distance, 2D ground distance, altitude delta, east/west delta, north/south delta — all over time.

### Compare all sessions

```bash
python compare_diag.py
# or specify a different diags folder:
python compare_diag.py path/to/diags/
```

Ranks every session by a composite score:

| Metric | Weight | Direction |
|---|---|---|
| Average 3D distance | 40% | Lower = better |
| Minimum 3D distance | 25% | Lower = better |
| % time within 50 units | 20% | Higher = better |
| Approach rate (m/s) | 15% | Higher = better |

Outputs a ranked table in the terminal and plots: a time-series overlay, score bar chart, average distance bar chart, and a radar/spider chart across all sessions.

---

## Browser FPV View

Open `http://localhost:8080` in any modern browser. The view renders with Three.js and includes:

- **FPV camera** — follows the drone's position and yaw with smooth interpolation
- **HUD** — altitude, speed, heading, X/Z coordinates, bot count
- **Radar** — top-down minimap showing player (green) and bots (red) with compass directions
- **Landmark towers** — coloured buildings at cardinal directions for spatial orientation

The browser connects to the WebSocket server at `:8765` and receives world snapshots at 20 Hz. It reconnects automatically if the connection drops.

---

## Architecture Notes

- The game loop runs at **20 Hz** (`asyncio.sleep(0.05)`).
- UDP and TCP handlers call `apply_cmd()` which is synchronous and thread-safe for single-player use.
- Bot AI uses simple waypoint navigation with smooth yaw tracking and randomised pause times.
- The HTTP server runs in a background daemon thread (standard library `HTTPServer`) separate from the asyncio event loop.
- Diagnostic sampling is decoupled from the render rate and runs at a fixed 10 Hz regardless of viewer connections.

---

## Extending

**Add more bots:**
```python
bots = [Bot(f"bot{i}") for i in range(5)]   # change 1 → 5
```

**Control from an ESP32 / microcontroller:**
Send UDP packets to port 6060 with the same JSON format. The server responds with the updated drone state on the same socket.

**Automate control:**
Any script that can send UDP JSON can drive the drone — useful for testing path-following algorithms, PID controllers, or reinforcement learning agents. Each session's performance is automatically captured in the diag logs for comparison.
