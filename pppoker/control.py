"""Centro de control web del bot PPPoker.

Uso: python3 -m pppoker.control  →  abre http://127.0.0.1:8765

Botones para arrancar y pausar el auto, estado en vivo, estadísticas de la
sesión, perfiles de rivales acumulados y salud de la lectura. El servidor
lanza el auto como subproceso (con el overlay) y lo detiene con el stop-file.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import profiles
from .digest import build as build_digest
from .auto import _live_status_path

ROOT = Path(__file__).resolve().parents[1]
STOP_FILE = Path("/tmp/stop")
DB = ROOT / "runs" / "pppoker.sqlite3"
PROFILE = ROOT / "perfil-mi-club.json"
LOG = ROOT / "runs" / "auto-launcher.log"
COACH_LOG = ROOT / "runs" / "coach.log"
VALIDATE_LOG = ROOT / "runs" / "validate.log"
COACH_JSON = ROOT / "runs" / "coach-proposals.json"
VERDICTS = ROOT / "runs" / "validaciones" / "veredictos.json"

PAGE = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><title>Panel de poker</title>
<style>
 body{background:#0d1117;color:#c9d1d9;font:14px/1.5 ui-monospace,Menlo,monospace;margin:0}
 header{padding:16px 24px;border-bottom:1px solid #21262d;display:flex;gap:12px;align-items:center}
 h1{font-size:18px;margin:0;flex:1}
 button{background:#1f6feb;border:0;color:#fff;padding:10px 20px;border-radius:6px;font-size:15px;cursor:pointer}
 button.stop{background:#da3633}
 button.ghost{background:#21262d;color:#8b949e}
 .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:16px;padding:16px 24px}
 .card{background:#161b22;border:1px solid #21262d;border-radius:8px;padding:14px 16px}
 .card h2{font-size:13px;color:#8b949e;margin:0 0 10px;text-transform:uppercase;letter-spacing:.06em}
 table{width:100%;border-collapse:collapse;font-size:13px}
 td,th{text-align:left;padding:4px 6px;border-bottom:1px solid #21262d}
 th{color:#8b949e;font-weight:normal}
 .big{font-size:26px;color:#58a6ff}
 .ok{color:#3fb950}.warn{color:#d29922}.bad{color:#f85149}.dim{color:#8b949e}
 .pill{display:inline-block;padding:2px 8px;border-radius:10px;background:#21262d;margin:1px 2px}
</style></head><body>
<header>
 <h1>♠ Panel de poker — <span id="state" class="dim">○ pausado</span></h1>
 <form method="post" action="/api/start?redir=1" style="display:inline"><button type="submit">▶ Iniciar bot</button></form>
 <form method="post" action="/api/stop?redir=1" style="display:inline"><button type="submit" class="stop">⏸ Pausar</button></form>
 <form method="post" action="/api/coach?redir=1" style="display:inline"><button type="submit" class="ghost">🧠 Coach</button></form>
 <form method="post" action="/api/validate?redir=1" style="display:inline"><button type="submit" class="ghost">⚖ Validar propuestas</button></form>
 <form method="post" action="/api/apply-verdicts?redir=1" style="display:inline"><button type="submit" class="ghost">✅ Aplicar aprobadas</button></form>
 <form method="post" action="/api/reset-rivals?redir=1" style="display:inline"><button type="submit" class="ghost">Resetear rivales</button></form>
</header>
<div class="grid">
 <div class="card"><h2>Última lectura</h2><div id="live">—</div></div>
 <div class="card"><h2>Sesión</h2><div id="session">—</div></div>
 <div class="card"><h2>Sesiones</h2><div id="sessions">—</div></div>
 <div class="card"><h2>Rivales (acumulado)</h2><div id="rivals">—</div></div>
 <div class="card"><h2>Salud de lectura</h2><div id="health">—</div></div>
 <div class="card"><h2>Log del lanzador</h2><pre id="log" style="white-space:pre-wrap;font-size:12px;color:#8b949e;max-height:180px;overflow:auto">—</pre></div>
 <div class="card"><h2>Coach</h2><pre id="coach" style="white-space:pre-wrap;font-size:12px;color:#c9d1d9;max-height:220px;overflow:auto">—</pre></div>
 <div class="card"><h2>Validador</h2><pre id="verdicts" style="white-space:pre-wrap;font-size:12px;color:#c9d1d9;max-height:220px;overflow:auto">—</pre></div>
 <div class="card"><h2>Cambios aplicados</h2><div id="history">—</div></div>
</div>
<script>
async function get(url){const r=await fetch(url);return r.json();}
function act(op){fetch('/api/'+op,{method:'POST'}).then(()=>refresh());}
function esc(s){return String(s??'—').replace(/[<>&]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]));}
function kv(list){return list.map(([k,v])=>`<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join('')||'<span class="dim">—</span>';}
const INITIAL={};
function render(s){
  document.getElementById('state').textContent=s.running?'● corriendo':'○ pausado';
  const t=s.live&&s.live.last_turn||{};
  const lv=[['Acción',t.label],['Cartas',(t.cards||[]).join(' ')],['Board',(t.board||[]).join(' ')],
    ['Mano',t.hand_class+' · '+t.position],['Calle',t.street],['Bote',t.pot],['A igualar',t.to_call],
    ['Stack',t.stack],['BB',t.effective_bb],['Supuestos',(t.assumed||[]).join(', ')],
    ['Motivo',t.reason||''],['Tamaño real',t.amount||'']];
  document.getElementById('live').innerHTML='<table>'+kv(lv)+'</table>';
  document.getElementById('session').innerHTML='<div class="big">'+esc(s.digest.bb_per_100)+' <span class="dim">BB/100</span></div>'+
   '<p>'+esc(s.digest.hands_with_result)+' manos · '+esc(s.digest.bb_won)+' BB · '+esc(s.digest.decisions)+' decisiones</p>'+
   '<p class="dim">acciones: '+Object.entries(s.digest.hero_actions||{}).map(([k,v])=>k+' '+v).join(' · ')+'</p>';
  const sv=(s.sessions||[]).map(x=>`<tr><td>${esc(x.session)}</td><td>${esc(x.hands)}</td><td>${esc(x.chips)}</td><td>${esc(x.bb_per_100)}</td></tr>`).join('');
  document.getElementById('sessions').innerHTML='<table><tr><th>Sesión</th><th>Manos</th><th>Chips</th><th>BB/100</th></tr>'+sv+'</table>';
  const rv=(s.rivals||[]).map(r=>`<tr><td>${esc(r.name)}</td><td>${esc(r.hands)}</td><td>${esc(r.vpip)}</td><td>${esc(r.pfr)}</td></tr>`).join('');
  document.getElementById('rivals').innerHTML='<table><tr><th>Rival</th><th>Manos</th><th>VPIP</th><th>PFR</th></tr>'+rv+'</table>';
  const h=s.digest.reading_health||{};
  document.getElementById('health').innerHTML='<table>'+kv(Object.entries(h))+'</table>';
  document.getElementById('log').textContent=s.log||'—';
  document.getElementById('coach').textContent=s.coach||'—';
  document.getElementById('verdicts').textContent=s.verdicts||'—';
  const hist=(s.history||[]).map(h=>`${h.name}: ${h.from} → ${h.to} (${h.source})`).join('\\n');
  document.getElementById('history').innerHTML='<pre style="white-space:pre-wrap;font-size:12px">'+(hist||'—')+'</pre>';
}
async function refresh(){
 try{render(await get('/api/state'));}
 catch(e){render(INITIAL);document.getElementById('state').textContent='sin conexión: '+e.message;}
}
render(INITIAL);refresh();setInterval(refresh,3000);
</script></body></html>"""


class Server(ThreadingHTTPServer):
    daemon_threads = True
    auto_process = None


def build_state():
    """The dashboard data (shared by the page and /api/state)."""
    live = None
    try:
        live = json.loads(_live_status_path().read_text())
    except (FileNotFoundError, ValueError):
        pass
    try:
        digest = build_digest(DB) if DB.exists() else {}
    except Exception:
        digest = {}
    try:
        rivals = profiles.summaries()
    except Exception:
        rivals = []
    coach = verdicts = ""
    try:
        coach = COACH_LOG.read_text()[-1500:]
    except (FileNotFoundError, OSError):
        pass
    try:
        verdicts = VERDICTS.read_text()[-1500:]
    except (FileNotFoundError, OSError):
        pass
    history = []
    try:
        from cash_strategy.knobs import change_history
        history = change_history()[-6:]
    except Exception:
        pass
    sessions = []
    try:
        from .digest import session_list
        sessions = session_list(DB)
    except Exception:
        sessions = []
    return {"live": live, "digest": digest, "rivals": rivals,
            "coach": coach, "verdicts": verdicts, "history": history,
            "sessions": sessions[-8:], "log": "", "running": False}


def render_page(state):
    embedded = json.dumps(state, ensure_ascii=False, default=str).replace("<", "\\u003c")
    return PAGE.replace(
        "const INITIAL={};",
        "const INITIAL=" + embedded + ";")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        with open(ROOT / "runs" / "panel-access.log", "a") as access:
            access.write(f"{time.strftime('%H:%M:%S')} {self.client_address[0]} "
                         f"{format % args}\n")

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._cors()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path == "/":
            body = render_page(build_state()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/state":
            state = build_state()
            process = self.server.auto_process
            state["running"] = process is not None and process.poll() is None
            if not state["running"]:
                try:
                    state["log"] = "\n".join(LOG.read_text().splitlines()[-12:])
                except (FileNotFoundError, OSError):
                    pass
            self._json(state)
            return
        self._json({"error": "not found"}, 404)

    def _done(self, payload, redir=False):
        if redir:
            self.send_response(303)
            self.send_header("Location", "/")
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(payload)

    def do_POST(self):
        redir = "redir=1" in self.path
        path = self.path.split("?", 1)[0]
        if path == "/api/start":
            if self.server.auto_process is not None and self.server.auto_process.poll() is None:
                self._done({"ok": False, "error": "ya está corriendo"}, redir)
                return
            STOP_FILE.unlink(missing_ok=True)
            _live_status_path().unlink(missing_ok=True)  # quitar estado obsoleto
            command = [sys.executable, "-m", "pppoker.auto", "--profile", str(PROFILE),
                       "--mode", "auto", "--overlay", "--stop-file", str(STOP_FILE),
                       "--interval", "1.2"]
            with open(LOG, "w") as log:
                self.server.auto_process = subprocess.Popen(
                    command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            self._done({"ok": True, "pid": self.server.auto_process.pid}, redir)
            return
        if path == "/api/stop":
            STOP_FILE.touch(exist_ok=True)
            process = self.server.auto_process
            if process is not None and process.poll() is None:
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.terminate()
            self._done({"ok": True}, redir)
            return
        if path == "/api/reset-rivals":
            profiles.reset()
            self._done({"ok": True}, redir)
            return
        if path == "/api/coach":
            offline = "--offline" if not (Path.home() / ".config" / "poker-practica" /
                                          "openai.key").is_file() else ""
            command = [sys.executable, "-m", "pppoker.coach"] + ([offline] if offline else [])
            with open(COACH_LOG, "w") as log:
                subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            self._done({"ok": True}, redir)
            return
        if path == "/api/validate":
            command = [sys.executable, "-m", "experiments.validate_knob",
                       "--blocks", "256", "--workers", "3"]
            with open(VALIDATE_LOG, "w") as log:
                subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            self._done({"ok": True}, redir)
            return
        if path == "/api/apply-verdicts":
            from cash_strategy.knobs import apply as apply_knob
            applied, skipped = [], []
            try:
                verdicts = json.loads(VERDICTS.read_text())["resultados"]
            except (FileNotFoundError, ValueError):
                verdicts = []
            for verdict in verdicts:
                proposal = verdict.get("propuesta") or {}
                if verdict.get("estado") != "aprobada":
                    skipped.append(proposal.get("perilla", "?"))
                    continue
                try:
                    apply_knob(proposal["seccion"], proposal["perilla"],
                               proposal["valor_propuesto"], source="validador")
                    applied.append(f"{proposal['seccion']}.{proposal['perilla']}")
                except ValueError as error:
                    skipped.append(f"{proposal.get('perilla', '?')} ({error})")
            self._done({"ok": True, "aplicadas": applied, "omitidas": skipped}, redir)
            return
        self._done({"error": "not found"}, redir)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = Server(("127.0.0.1", args.port), Handler)
    print(f"Panel de poker: http://127.0.0.1:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
