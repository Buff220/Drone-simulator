#!/usr/bin/env python3
"""
DRONE INTERCEPTOR PRO — FPV Edition (Simple Physics Rewrite)
+ Distance logging: saves diag0.json, diag1.json … diag100.json
Control: UDP :6060  or  TCP :6061
  echo '{"dir":"w","speed":100,"duration":0.5}' | nc -u localhost 6060
Directions: w=fwd s=back a=left d=right q=yaw-left e=yaw-right r=up f=down
View: http://localhost:8080
"""
import asyncio, json, math, time, threading, logging, random, os, glob
from http.server import HTTPServer, BaseHTTPRequestHandler

try:
    import websockets
    from websockets.server import serve as ws_serve
except ImportError:
    import subprocess, sys
    subprocess.check_call([sys.executable,"-m","pip","install","websockets","--break-system-packages","-q"])
    import websockets
    from websockets.server import serve as ws_serve

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("Drone")

# ──────────────────────────────────────────────────────────────
# DIAG LOGGER
# Saves one JSON file per session: diag0.json, diag1.json ...
# Each file is a self-contained session with metadata + samples.
# ──────────────────────────────────────────────────────────────
DIAG_DIR     = "diags"
DIAG_HZ      = 10          # samples per second to log
MAX_DIAG_IDX = 100         # diag0 … diag100

class DiagLogger:
    def __init__(self):
        os.makedirs(DIAG_DIR, exist_ok=True)
        self.idx      = self._next_index()
        self.path     = os.path.join(DIAG_DIR, f"diag{self.idx}.json")
        self.samples  = []          # list of sample dicts
        self.t_start  = time.time()
        self._last_t  = 0.0
        self._interval = 1.0 / DIAG_HZ
        self.meta = {
            "session_idx": self.idx,
            "started_at":  time.strftime("%Y-%m-%d %H:%M:%S"),
            "sample_hz":   DIAG_HZ,
            "method": "default",
            "notes":  "",
        }
        log.info(f"[DIAG] Logging to {self.path}  (idx={self.idx})")

    def _next_index(self):
        existing = glob.glob(os.path.join(DIAG_DIR, "diag*.json"))
        used = set()
        for p in existing:
            base = os.path.splitext(os.path.basename(p))[0]
            try: used.add(int(base[4:]))
            except: pass
        for i in range(MAX_DIAG_IDX + 1):
            if i not in used:
                return i
        # If all slots filled, overwrite oldest by modification time
        oldest = min(existing, key=os.path.getmtime)
        base = os.path.splitext(os.path.basename(oldest))[0]
        try:    return int(base[4:])
        except: return 0

    def tick(self, now: float, player_state: dict, bots_state: list):
        """Call every game loop tick. Samples at DIAG_HZ."""
        if now - self._last_t < self._interval:
            return
        self._last_t = now

        px, py, pz = player_state['x'], player_state['y'], player_state['z']

        bot_distances = []
        for b in bots_state:
            dx = b['x'] - px
            dy = b['y'] - py
            dz = b['z'] - pz
            dist_3d = math.sqrt(dx*dx + dy*dy + dz*dz)
            dist_2d = math.sqrt(dx*dx + dz*dz)
            bot_distances.append({
                "id":      b['id'],
                "dist_3d": round(dist_3d, 3),
                "dist_2d": round(dist_2d, 3),
                "dx":      round(dx, 3),
                "dy":      round(dy, 3),
                "dz":      round(dz, 3),
            })

        self.samples.append({
            "t":      round(now - self.t_start, 3),
            "px": px, "py": py, "pz": pz,
            "player_speed": player_state.get('speed', 0),
            "bots": bot_distances,
        })

    def flush(self):
        """Write to disk. Called periodically and on shutdown."""
        payload = {"meta": self.meta, "samples": self.samples}
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, separators=(',', ':'))
        os.replace(tmp, self.path)
        log.info(f"[DIAG] Flushed {len(self.samples)} samples → {self.path}")

    def set_meta(self, **kwargs):
        """Update metadata labels at any time before flush."""
        self.meta.update(kwargs)


# Global diag instance (created in main)
diag: DiagLogger = None


# ──────────────────────────────────────────────────────────────
# SIMPLE PHYSICS — no gravity, no drag, stops exactly on time
# ──────────────────────────────────────────────────────────────
class DroneSimple:
    BOUNDS   = 450
    MAX_ALT  = 200
    MIN_ALT  = 1.5
    ANG_SPD  = 2.5   # rad/s yaw rate at speed=100
    MOVE_SPD = 80.0  # world-units/s at speed=100

    def __init__(self, x=0.0, y=20.0, z=0.0):
        self.pos  = [x, y, z]
        self.yaw  = 0.0
        self._moves = []

    def _clamp(self):
        self.pos[0] = max(-self.BOUNDS, min(self.BOUNDS, self.pos[0]))
        self.pos[1] = max(self.MIN_ALT, min(self.MAX_ALT, self.pos[1]))
        self.pos[2] = max(-self.BOUNDS, min(self.BOUNDS, self.pos[2]))

    def update(self, dt: float):
        now = time.time()
        for m in list(self._moves):
            # FIX: use `now` directly, not `now - dt`, to correctly measure remaining time
            remaining = m['end_time'] - now
            if remaining <= 0:
                self._moves.remove(m)
                continue
            active_dt = min(dt, remaining)
            self.pos[0] += m['dx'] * active_dt
            self.pos[1] += m['dy'] * active_dt
            self.pos[2] += m['dz'] * active_dt
            self.yaw    += m['dyaw'] * active_dt
        self._clamp()

    def control(self, direction: str, speed_pct: float = 100.0, duration: float = 0.1):
        spd  = (speed_pct / 100.0) * self.MOVE_SPD
        ayaw = (speed_pct / 100.0) * self.ANG_SPD

        fx = -math.sin(self.yaw)
        fz = -math.cos(self.yaw)
        rx =  math.cos(self.yaw)
        rz = -math.sin(self.yaw)

        dx = dy = dz = dyaw = 0.0
        d = direction.lower()
        if   d == 'w': dx, dz = fx*spd, fz*spd
        elif d == 's': dx, dz = -fx*spd, -fz*spd
        elif d == 'a': dx, dz = -rx*spd, -rz*spd
        elif d == 'd': dx, dz =  rx*spd,  rz*spd
        elif d == 'r': dy =  spd
        elif d == 'f': dy = -spd
        elif d == 'q': dyaw =  ayaw
        elif d == 'e': dyaw = -ayaw

        self._moves.append({
            'dx': dx, 'dy': dy, 'dz': dz, 'dyaw': dyaw,
            'end_time': time.time() + duration
        })
        self.update(0)
        return self.state()

    def state(self):
        spd_xy = math.hypot(
            sum(m['dx'] for m in self._moves),
            sum(m['dz'] for m in self._moves)
        )
        return dict(
            x=round(self.pos[0], 3),
            y=round(self.pos[1], 3),
            z=round(self.pos[2], 3),
            rotY=round(self.yaw, 4),
            speed=round(spd_xy, 2)
        )


# ──────────────────────────────────────────────────────────────
# BOT
# ──────────────────────────────────────────────────────────────
class Bot:
    SPEED  = 35.0
    BOUNDS = 380.0

    def __init__(self, bid: str):
        self.id    = bid
        self.pos   = [random.uniform(-200, 200), random.uniform(15, 70), random.uniform(-200, 200)]
        self.yaw   = random.uniform(0, math.pi * 2)
        self.color = random.choice([0xff3322, 0xdd6611, 0xcc2277, 0x6622cc, 0x2255cc, 0x22aacc])
        self._target = self._new_target()
        self._wait   = 0.0

    def _new_target(self):
        return [
            random.uniform(-self.BOUNDS, self.BOUNDS),
            random.uniform(12, 90),
            random.uniform(-self.BOUNDS, self.BOUNDS)
        ]

    def tick(self, dt: float):
        if self._wait > 0:
            self._wait -= dt
            return
        tx, ty, tz = self._target
        px, py, pz = self.pos
        dx = tx - px; dy = ty - py; dz = tz - pz
        dist = math.sqrt(dx*dx + dy*dy + dz*dz)
        if dist < 8.0:
            self._target = self._new_target()
            self._wait   = random.uniform(0.2, 1.5)
            return
        desired_yaw = math.atan2(-dx, -dz)
        err = ((desired_yaw - self.yaw) + math.pi) % (2 * math.pi) - math.pi
        self.yaw += max(-2.0 * dt, min(2.0 * dt, err))
        step = min(self.SPEED * dt, dist)
        ratio = step / dist
        self.pos[0] += dx * ratio
        self.pos[1] += dy * ratio
        self.pos[2] += dz * ratio
        self.pos[0] = max(-self.BOUNDS, min(self.BOUNDS, self.pos[0]))
        self.pos[1] = max(5.0, min(120.0, self.pos[1]))
        self.pos[2] = max(-self.BOUNDS, min(self.BOUNDS, self.pos[2]))

    def state(self):
        return dict(
            id=self.id,
            x=round(self.pos[0], 2),
            y=round(self.pos[1], 2),
            z=round(self.pos[2], 2),
            rotY=round(self.yaw, 3),
            color=self.color
        )


# ──────────────────────────────────────────────────────────────
# GLOBALS
# ──────────────────────────────────────────────────────────────
player  = DroneSimple(0, 20, 0)
bots    = [Bot(f"bot{i}") for i in range(1)]
viewers = {}
VALID   = {'w','s','a','d','q','e','r','f'}

def apply_cmd(raw: str) -> str:
    try:
        data = json.loads(raw.strip())
    except Exception:
        return json.dumps({"error": "invalid json"})
    d = str(data.get("dir", data.get("direction", ""))).lower().strip()
    if d not in VALID:
        return json.dumps({"error": f"unknown dir '{d}', valid: {sorted(VALID)}"})
    spd = max(0.0, min(500.0, float(data.get("speed",    100.0))))
    dur = max(0.0, min(10.0,  float(data.get("duration", 0.1  ))))
    res = player.control(d, spd, dur)
    log.info(f"[CMD] {d} spd={spd:.0f} dur={dur:.2f}s → ({res['x']:.1f},{res['y']:.1f},{res['z']:.1f})")
    return json.dumps({"ok": True, "state": res})


# ──────────────────────────────────────────────────────────────
# UDP :6060
# ──────────────────────────────────────────────────────────────
class UDP(asyncio.DatagramProtocol):
    def connection_made(self, t): self.t = t; log.info("UDP :6060 ready")
    def datagram_received(self, data, addr):
        try:
            decoded = data.decode(errors='ignore')
            result = apply_cmd(decoded)
            self.t.sendto((result + "\n").encode(), addr)
        except Exception as e:
            log.error(f"[UDP] {e}")
    def error_received(self, e): log.warning(f"UDP: {e}")


# ──────────────────────────────────────────────────────────────
# TCP :6061
# ──────────────────────────────────────────────────────────────
async def tcp_handler(r, w):
    addr = w.get_extra_info('peername')
    log.info(f"[TCP] {addr}")
    w.write((json.dumps({"info":"DRONE INTERCEPTOR","example":{"dir":"w","speed":200,"duration":0.5}}) + "\n").encode())
    try:
        while True:
            line = await asyncio.wait_for(r.readline(), timeout=120)
            if not line: break
            raw = line.decode(errors='ignore').strip()
            if raw:
                w.write((apply_cmd(raw) + "\n").encode())
                await w.drain()
    except Exception:
        pass
    finally:
        log.info(f"[TCP] disconnected {addr}")
        try: w.close()
        except: pass


# ──────────────────────────────────────────────────────────────
# WS :8765
# ──────────────────────────────────────────────────────────────
async def ws_handler(ws):
    vid = id(ws); viewers[vid] = ws
    log.info(f"[WS] +viewer ({len(viewers)})")
    try:
        async for _ in ws: pass
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        viewers.pop(vid, None)
        log.info(f"[WS] -viewer ({len(viewers)})")


# ──────────────────────────────────────────────────────────────
# GAME LOOP  20 Hz  +  DIAG sampling
# ──────────────────────────────────────────────────────────────
FLUSH_INTERVAL = 30.0   # seconds between auto-saves to disk

async def game_loop():
    global diag
    last       = time.time()
    last_flush = time.time()

    while True:
        await asyncio.sleep(0.05)
        now = time.time()
        dt  = min(now - last, 0.1)
        last = now

        player.update(dt)
        for b in bots:
            b.tick(dt)

        if diag is not None:
            diag.tick(now, player.state(), [b.state() for b in bots])
            if now - last_flush >= FLUSH_INTERVAL:
                diag.flush()
                last_flush = now

        if not viewers:
            continue

        snap = json.dumps({
            "type":   "world",
            "t":      now,
            "player": player.state(),
            "bots":   [b.state() for b in bots]
        })
        dead = []
        for vid, ws in list(viewers.items()):
            try:
                await ws.send(snap)
            except Exception:
                dead.append(vid)
        for vid in dead:
            viewers.pop(vid, None)


# ──────────────────────────────────────────────────────────────
# HTML
# ──────────────────────────────────────────────────────────────
GAME_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>DRONE INTERCEPTOR PRO — FPV</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
<style>
@import url('https://fonts.googleapis.com/css2?family=Share+Tech+Mono&family=Orbitron:wght@700;900&display=swap');
*{margin:0;padding:0;box-sizing:border-box}
:root{--g:#00ff88;--r:#ff3344;--bg:#020b08}
body{background:var(--bg);overflow:hidden;font-family:'Share Tech Mono',monospace;color:var(--g)}
canvas{display:block}
#hud{position:fixed;inset:0;pointer-events:none;z-index:50}
#dot{position:absolute;top:50%;left:50%;width:6px;height:6px;margin:-3px 0 0 -3px;
     border-radius:50%;background:rgba(0,255,136,.9);box-shadow:0 0 8px var(--g)}
#telem{position:absolute;top:18px;left:18px;font-size:.72rem;line-height:2;letter-spacing:.05em}
.cs{font-family:'Orbitron',sans-serif;font-size:.88rem;font-weight:700;letter-spacing:.18em;margin-bottom:.2rem}
.tv{color:#fff}.dim{opacity:.36}
#status{position:absolute;top:18px;right:18px;text-align:right;font-size:.64rem;line-height:1.9;letter-spacing:.08em}
#sig{font-family:'Orbitron',sans-serif;font-size:.95rem;font-weight:700}
#info{position:absolute;bottom:18px;left:18px;font-size:.56rem;line-height:1.85;opacity:.3;letter-spacing:.06em}
#radar{position:absolute;bottom:18px;right:18px}
#rc{border-radius:50%}
.vign{position:fixed;inset:0;background:radial-gradient(ellipse at center,transparent 40%,rgba(0,0,0,.65) 100%);pointer-events:none;z-index:5}
.scan{position:fixed;inset:0;pointer-events:none;z-index:6;background:repeating-linear-gradient(0deg,transparent,transparent 2px,rgba(0,0,0,.03) 3px)}
#hint{position:absolute;top:16px;left:50%;transform:translateX(-50%);font-size:.56rem;letter-spacing:.2em;
      padding:.18rem .7rem;border:1px solid rgba(0,255,136,.15);background:rgba(0,0,0,.55);white-space:nowrap;opacity:.55}
#compass-legend{position:absolute;bottom:18px;left:50%;transform:translateX(-50%);
  display:flex;gap:12px;font-size:.55rem;letter-spacing:.1em;opacity:.65;
  padding:.2rem .7rem;border:1px solid rgba(0,255,136,.1);background:rgba(0,0,0,.45)}
.cl-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px;vertical-align:middle}
</style>
</head>
<body>
<div id="hud">
  <div id="dot"></div>
  <div id="hint">UDP:6060 · TCP:6061 &nbsp;|&nbsp; {"dir":"w","speed":200,"duration":0.5}</div>
  <div id="telem">
    <div class="cs">ALPHA-1</div>
    <div>ALT <span class="tv" id="ta">20.0</span>m</div>
    <div>SPD <span class="tv" id="ts">0.0</span>m/s</div>
    <div>HDG <span class="tv" id="th">000</span>°</div>
    <div>X <span class="tv" id="tx">0.0</span> &nbsp; Z <span class="tv" id="tz">0.0</span></div>
  </div>
  <div id="status">
    <div id="sig">--</div>
    <div id="tbots">1 HOSTILE</div>
    <div id="tping" style="opacity:.35">--ms</div>
  </div>
  <div id="info">
    UDP :6060 &nbsp;·&nbsp; TCP :6061<br>
    {"dir":"w/s/a/d/q/e/r/f","speed":0-500,"duration":0-10}<br>
    W/S=FWD/BACK &nbsp; A/D=STRAFE &nbsp; Q/E=YAW &nbsp; R/F=UP/DOWN
  </div>
  <div id="radar"><canvas id="rc" width="130" height="130"></canvas></div>
  <div id="compass-legend">
    <span><span class="cl-dot" style="background:#ff4400"></span>NORTH</span>
    <span><span class="cl-dot" style="background:#0088ff"></span>SOUTH</span>
    <span><span class="cl-dot" style="background:#ffcc00"></span>EAST</span>
    <span><span class="cl-dot" style="background:#aa00ff"></span>WEST</span>
  </div>
</div>
<div class="vign"></div>
<div class="scan"></div>
<script>
const drone={x:0,y:20,z:0,rotY:0,speed:0};
const srv={x:0,y:20,z:0,rotY:0,fresh:false};
let bots=[],lastFrame=performance.now(),renderer,scene,camera;
const POS_LERP=0.15,YAW_LERP=0.15,cam={x:0,y:20,z:0,yaw:0};
function initThree(){
  renderer=new THREE.WebGLRenderer({antialias:true});
  renderer.setPixelRatio(devicePixelRatio);renderer.setSize(innerWidth,innerHeight);
  renderer.setClearColor(0x020b08);document.body.appendChild(renderer.domElement);
  scene=new THREE.Scene();scene.fog=new THREE.FogExp2(0x020b08,0.0028);
  camera=new THREE.PerspectiveCamera(80,innerWidth/innerHeight,0.1,1500);
  scene.add(new THREE.AmbientLight(0x00ff88,0.25));
  const sun=new THREE.DirectionalLight(0x00ff88,1.0);sun.position.set(80,150,80);scene.add(sun);
  const ground=new THREE.Mesh(new THREE.PlaneGeometry(1000,1000),new THREE.MeshLambertMaterial({color:0x010e06}));
  ground.rotation.x=-Math.PI/2;scene.add(ground);
  scene.add(new THREE.GridHelper(1000,100,0x00ff88,0x001a0a));
  const lms=[
    {x:0,z:350,color:0xff2200,emissive:0x660800,h:90,w:14},{x:-60,z:300,color:0xff3300,emissive:0x550a00,h:55,w:10},
    {x:60,z:320,color:0xdd1100,emissive:0x440400,h:70,w:8},{x:0,z:-350,color:0x0055ff,emissive:0x001a88,h:85,w:14},
    {x:70,z:-300,color:0x0033cc,emissive:0x001155,h:60,w:10},{x:-70,z:-320,color:0x0077ff,emissive:0x002299,h:65,w:9},
    {x:350,z:0,color:0xffcc00,emissive:0x664400,h:80,w:14},{x:310,z:-60,color:0xffaa00,emissive:0x553300,h:50,w:10},
    {x:320,z:60,color:0xffdd22,emissive:0x665500,h:68,w:9},{x:-350,z:0,color:0xaa00ff,emissive:0x330088,h:88,w:14},
    {x:-300,z:60,color:0x8800cc,emissive:0x280055,h:52,w:10},{x:-320,z:-60,color:0xcc22ff,emissive:0x440088,h:72,w:9},
    {x:0,z:0,color:0x00ffff,emissive:0x006666,h:120,w:6}
  ];
  lms.forEach(lm=>{
    const geo=new THREE.BoxGeometry(lm.w,lm.h,lm.w);
    const mat=new THREE.MeshLambertMaterial({color:lm.color,emissive:lm.emissive});
    const mesh=new THREE.Mesh(geo,mat);mesh.position.set(lm.x,lm.h/2,lm.z);scene.add(mesh);
    const pt=new THREE.PointLight(lm.color,1.2,80);pt.position.set(lm.x,lm.h+1,lm.z);scene.add(pt);
    const beacon=new THREE.Mesh(new THREE.SphereGeometry(lm.w*0.35,8,6),new THREE.MeshBasicMaterial({color:lm.color}));
    beacon.position.set(lm.x,lm.h+lm.w*0.35+0.5,lm.z);
    beacon.userData.phase=Math.random()*Math.PI*2;beacon.userData.baseY=beacon.position.y;beacon.userData.isBeacon=true;
    scene.add(beacon);
  });
  for(let i=0;i<25;i++){
    const h=10+Math.random()*45;
    const m=new THREE.Mesh(new THREE.BoxGeometry(6+Math.random()*8,h,6+Math.random()*8),new THREE.MeshLambertMaterial({color:0x001a09,emissive:0x000a04}));
    const angle=Math.random()*Math.PI*2,dist=80+Math.random()*180;
    m.position.set(Math.cos(angle)*dist,h/2,Math.sin(angle)*dist);scene.add(m);
  }
  window.addEventListener('resize',()=>{renderer.setSize(innerWidth,innerHeight);camera.aspect=innerWidth/innerHeight;camera.updateProjectionMatrix();});
}
const botSprites={};
const textureLoader=new THREE.TextureLoader();
let droneTexture=null;
textureLoader.load('/drone.png', (tex) => {
  droneTexture=tex;
  droneTexture.needsUpdate=true;
  // Update all existing sprites once texture arrives
  Object.values(botSprites).forEach(sprite => {
    sprite.material.map=droneTexture;
    sprite.material.needsUpdate=true;
  });
});
function getOrCreateSprite(id){
  if(botSprites[id]) return botSprites[id];
  const mat=new THREE.SpriteMaterial({
    map: droneTexture,   // may be null until loaded; sprite will be invisible until texture arrives
    transparent: true
  });
  const sprite=new THREE.Sprite(mat);
  sprite.scale.set(8,8,1);
  scene.add(sprite);
  botSprites[id]=sprite;
  return sprite;
}
function frame(){
  requestAnimationFrame(frame);
  const now=performance.now();lastFrame=now;
  if(srv.fresh){
    drone.x+=(srv.x-drone.x)*POS_LERP;drone.y+=(srv.y-drone.y)*POS_LERP;drone.z+=(srv.z-drone.z)*POS_LERP;
    drone.speed=srv.speed;let dy=((srv.rotY-drone.rotY)+Math.PI)%(2*Math.PI)-Math.PI;drone.rotY+=dy*YAW_LERP;
  }
  scene.traverse(obj=>{if(obj.userData.isBeacon){obj.position.y=obj.userData.baseY+Math.sin(now*0.003+obj.userData.phase)*0.8;}});
  cam.x+=(drone.x-cam.x)*0.1;cam.y+=(drone.y-cam.y)*0.1;cam.z+=(drone.z-cam.z)*0.1;
  let yd=((drone.rotY-cam.yaw)+Math.PI)%(2*Math.PI)-Math.PI;cam.yaw+=yd*0.12;
  const sy=Math.sin(cam.yaw),cy2=Math.cos(cam.yaw);
  camera.position.set(cam.x,cam.y,cam.z);camera.up.set(0,1,0);camera.lookAt(cam.x-sy*20,cam.y,cam.z-cy2*20);
  const liveIds=new Set(bots.map(b=>b.id));
  bots.forEach(b=>{
    // FIX: always get/create sprite; no null-return path anymore
    const sp=getOrCreateSprite(b.id);
    sp.position.set(b.x,b.y,b.z);
    const dist=Math.max(5,camera.position.distanceTo(sp.position));
    sp.scale.set(Math.max(4,Math.min(20,dist*0.14)),Math.max(4,Math.min(20,dist*0.14)),1);
  });
  Object.keys(botSprites).forEach(id=>{if(!liveIds.has(id)){scene.remove(botSprites[id]);botSprites[id].material.dispose();delete botSprites[id];}});
  updateHUD();updateRadar();renderer.render(scene,camera);
}
function updateHUD(){
  const hdg=(((Math.atan2(Math.sin(drone.rotY),Math.cos(drone.rotY))*180/Math.PI)%360)+360)%360;
  document.getElementById('ta').textContent=drone.y.toFixed(1);
  document.getElementById('ts').textContent=drone.speed.toFixed(1);
  document.getElementById('th').textContent=String(Math.round(hdg)).padStart(3,'0');
  document.getElementById('tx').textContent=drone.x.toFixed(1);
  document.getElementById('tz').textContent=drone.z.toFixed(1);
  document.getElementById('tbots').textContent=bots.length+' HOSTILE'+(bots.length!==1?'S':'');
}
function updateRadar(){
  const cv=document.getElementById('rc'),ctx=cv.getContext('2d');
  const W=cv.width,H=cv.height,cx=W/2,cy=H/2,R=W/2-4;
  ctx.clearRect(0,0,W,H);
  ctx.beginPath();ctx.arc(cx,cy,R,0,Math.PI*2);ctx.fillStyle='rgba(0,16,8,.88)';ctx.fill();
  [R*.4,R*.7,R].forEach(r=>{ctx.beginPath();ctx.arc(cx,cy,r,0,Math.PI*2);ctx.strokeStyle='rgba(0,255,136,.08)';ctx.lineWidth=1;ctx.stroke();});
  ctx.strokeStyle='rgba(0,255,136,.1)';ctx.lineWidth=.5;
  ctx.beginPath();ctx.moveTo(cx-R,cy);ctx.lineTo(cx+R,cy);ctx.stroke();
  ctx.beginPath();ctx.moveTo(cx,cy-R);ctx.lineTo(cx,cy+R);ctx.stroke();
  ctx.font='bold 8px monospace';
  ctx.fillStyle='rgba(255,60,0,.7)';ctx.fillText('N',cx-3,cy-R+10);
  ctx.fillStyle='rgba(0,100,255,.7)';ctx.fillText('S',cx-3,cy+R-3);
  ctx.fillStyle='rgba(255,200,0,.7)';ctx.fillText('E',cx+R-9,cy+4);
  ctx.fillStyle='rgba(170,0,255,.7)';ctx.fillText('W',cx-R+2,cy+4);
  ctx.strokeStyle='rgba(0,255,136,.4)';ctx.lineWidth=1;
  ctx.beginPath();ctx.moveTo(cx,cy);ctx.lineTo(cx-Math.sin(drone.rotY)*R*.7,cy-Math.cos(drone.rotY)*R*.7);ctx.stroke();
  ctx.beginPath();ctx.arc(cx,cy,4,0,Math.PI*2);ctx.fillStyle='#00ff88';ctx.fill();
  const RNG=350;
  bots.forEach(b=>{const dx=(b.x-drone.x)/RNG*R,dz=(b.z-drone.z)/RNG*R;if(Math.hypot(dx,dz)>R)return;
    ctx.beginPath();ctx.arc(cx+dx,cy+dz,3,0,Math.PI*2);ctx.fillStyle='#ff3344';ctx.fill();});
  ctx.beginPath();ctx.arc(cx,cy,R,0,Math.PI*2);ctx.strokeStyle='rgba(0,255,136,.35)';ctx.lineWidth=1.5;ctx.stroke();
}
let ws,pingStart=0,pingIv=null;
function connect(){
  ws=new WebSocket(`ws://${location.hostname}:8765`);
  ws.onopen=()=>{document.getElementById('sig').textContent='ONLINE';
    pingIv=setInterval(()=>{if(ws.readyState===1){pingStart=performance.now();ws.send('ping');}},3000);};
  ws.onmessage=e=>{if(e.data==='pong'){document.getElementById('tping').textContent=Math.round(performance.now()-pingStart)+'ms';return;}
    try{const msg=JSON.parse(e.data);if(msg.type==='world'){const p=msg.player;
      srv.x=p.x;srv.y=p.y;srv.z=p.z;srv.rotY=p.rotY;srv.speed=p.speed;srv.fresh=true;bots=msg.bots||[];}}catch(e){}};
  ws.onclose=()=>{document.getElementById('sig').textContent='LOST';clearInterval(pingIv);setTimeout(connect,2000);};
  ws.onerror=()=>ws.close();
}
initThree();frame();connect();
</script>
</body>
</html>"""


# ──────────────────────────────────────────────────────────────
# HTTP
# ──────────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ('/', '/index.html'):
            d = GAME_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(d)))
            self.end_headers()
            self.wfile.write(d)
        elif self.path == '/drone.png':
            img_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'drone.png')
            if os.path.exists(img_path):
                with open(img_path, 'rb') as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *a): pass


def run_http():
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()


# ──────────────────────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────────────────────
async def main():
    global diag

    diag = DiagLogger()

    log.info("="*55)
    log.info("  DRONE INTERCEPTOR PRO — Logging Edition")
    log.info(f"  Diag file : {diag.path}")
    log.info("="*55)
    log.info("  Browser : http://localhost:8080")
    log.info('  UDP     : echo \'{"dir":"w","speed":200,"duration":0.5}\' | nc -u localhost 6060')
    log.info("  TCP     : nc localhost 6061")
    log.info("="*55)

    loop = asyncio.get_running_loop()
    threading.Thread(target=run_http, daemon=True).start()
    await loop.create_datagram_endpoint(UDP, local_addr=("0.0.0.0", 6060))
    tcp = await asyncio.start_server(tcp_handler, "0.0.0.0", 6061)

    try:
        async with ws_serve(ws_handler, "0.0.0.0", 8765, ping_interval=None):
            await asyncio.gather(game_loop(), tcp.serve_forever())
    finally:
        if diag:
            diag.flush()
            log.info(f"[DIAG] Final flush complete → {diag.path}")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Stopped.")