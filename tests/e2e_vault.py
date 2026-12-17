# -*- coding: utf-8 -*-
"""E2E: BYOK-only credentials, POST key validation, no silent vault/fallback, TTS proxy.
   Runs a local FastAPI process against a mock OpenAI-compatible upstream only.
"""
import json, os, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO)
import engine

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p

PORT_APP = free_port()
PORT_UP = free_port()
BASE = f"http://127.0.0.1:{PORT_APP}"
UPSTREAM_AUTH = {}
UPSTREAM_TTS = {}

class Up(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _json(self, status, obj):
        out = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        if self.path.endswith("/models"):
            UPSTREAM_AUTH["ping_auth"] = self.headers.get("Authorization", "")
            self._json(200, {"data": [{"id": "test-model"}]})
        else:
            self.send_response(404); self.end_headers()

    def do_POST(self):
        ln = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(ln) or b"{}")
        if self.path.endswith("/audio/speech"):
            UPSTREAM_TTS.update({"auth": self.headers.get("Authorization", ""), "body": body})
            payload = b"mock-audio"
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif self.path.endswith("/chat/completions"):
            UPSTREAM_AUTH.update({
                "auth": self.headers.get("Authorization", ""),
                "model": body.get("model"),
                "messages": body.get("messages", []),
            })
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = {"choices": [{"delta": {"content": "BYOK-DENEME"}}]}
                self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
            else:
                self._json(200, {"choices": [{"message": {"content": "BYOK-DENEME"}}]})
        else:
            self.send_response(404); self.end_headers()

def req(method, path, payload=None, raw=False):
    url = BASE + path
    data = json.dumps(payload).encode() if payload is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(r, timeout=25) as resp:
            b = resp.read()
            if raw: return resp.status, b.decode(errors="replace")
            try: return resp.status, json.loads(b)
            except Exception: return resp.status, b.decode(errors="replace")
    except urllib.error.HTTPError as e:
        b = e.read()
        if raw: return e.code, b.decode(errors="replace")
        try: return e.code, json.loads(b)
        except Exception: return e.code, b.decode(errors="replace")

def main():
    up = HTTPServer(("127.0.0.1", PORT_UP), Up)
    threading.Thread(target=up.serve_forever, daemon=True).start()

    os.chdir(REPO)
    venv = os.path.join(REPO, ".venv", "bin", "python")
    PY = venv if os.path.exists(venv) else sys.executable
    tmpdir = tempfile.mkdtemp(prefix="konsul_e2e_")
    env = dict(os.environ)
    env["KONSUL_DB_PATH"] = os.path.join(tmpdir, "konsul_e2e.db")
    env["KONSUL_LOCAL_PORTS"] = "1234,11434,20128," + str(PORT_UP)
    for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "DEEPSEEK_API_KEY", "MISTRAL_API_KEY", "ARENA_API_KEY"):
        env.pop(key, None)
    env["KONSUL_TTS_BASE_URL"] = f"http://127.0.0.1:{PORT_UP}/v1"
    env["KONSUL_TTS_API_KEY"] = "tts-test-only"
    env["KONSUL_TTS_RATE_LIMIT_PER_MIN"] = "1"
    p = subprocess.Popen([PY, "-c",
        "import uvicorn, app; uvicorn.run(app.app, host='127.0.0.1', port=%d, log_level='warning')" % PORT_APP],
        cwd=REPO, env=env)
    for _ in range(60):
        try:
            s, j = req("GET", "/api/health")
            if s == 200: break
        except Exception:
            time.sleep(0.5)
    else:
        p.terminate(); print("SERVER BAŞLAMIYORDI"); sys.exit(1)

    results = []
    def check(label, cond, extra=""):
        results.append((label, bool(cond), extra))
        print(("  ✅ " if cond else "  ❌ ") + label + ((" — " + str(extra)) if extra and not cond else ""))

    s, j = req("GET", "/api/health")
    check("public chat auth durumu dürüst", j.get("auth") == "none", j)
    check("eski sunucu anahtarı kasası kapalı", j.get("credential_vault") == "disabled", j)
    check("BYOK aktarım ve eski DB uyarısı health'te", "request-transit" in j.get("key_storage", "") and "legacy-sqlite-table-inert" in j.get("key_storage", ""), j)
    check("TTS yapılandırması anahtarı sızdırmadan raporlanıyor", j.get("tts_api") == "configured", j)

    s, j = req("POST", "/api/credentials", {"seat": "A", "api_key": "must-not-store"})
    check("eski kasa yazımı 410 ile kapalı", s == 410 and j.get("error_code") == "credential_vault_disabled", f"{s} {j}")
    s, j = req("GET", "/api/credentials")
    check("eski kasa listesi 410 ile kapalı", s == 410, f"{s} {j}")
    s, j = req("DELETE", "/api/credentials/A")
    check("eski kasa silme ucu kapalı", s == 410, f"{s} {j}")

    s, j = req("POST", "/api/ping", {"url": f"http://127.0.0.1:{PORT_UP}/v1", "key": "ping-secret"})
    check("POST ping anahtarla başarılı", s == 200 and j.get("ok") and j.get("models") == ["test-model"], f"{s} {j}")
    check("ping anahtarı sağlayıcıya Bearer olarak gider", UPSTREAM_AUTH.get("ping_auth") == "Bearer ping-secret", UPSTREAM_AUTH.get("ping_auth"))
    s, j = req("GET", f"/api/ping?url=http%3A%2F%2F127.0.0.1%3A{PORT_UP}%2Fv1&key=secret-in-url")
    check("GET ping URL içindeki anahtarı reddeder", s == 400 and "POST" in j.get("error", ""), f"{s} {j}")
    s, j = req("POST", "/api/ping", {"url": "http://169.254.169.254/latest", "key": "x"})
    check("ping SSRF metadata hedefini reddeder", s == 200 and j.get("ok") is False, f"{s} {j}")

    s, j = req("GET", "/api/providers")
    statuses = j.get("seat_status", {})
    check("havuzun tek sağlayıcı olduğu doğru bildirilir", statuses.get("A", {}).get("provider_id") == "pollinations" and statuses.get("K", {}).get("provider_id") == "pollinations", statuses)
    check("üçüncü özel koltuk I yedek sağlayıcı durumunda listelenir", statuses.get("I", {}).get("provider_id") == "pollinations" and not statuses.get("I", {}).get("has_key"), statuses.get("I"))
    check("G/H/I özel koltukları kimlik yapılandırmasına açıktır", all(seat in engine.VALID_CRED_SEATS for seat in ("G", "H", "I")), engine.VALID_CRED_SEATS)

    s, j = req("POST", "/api/chat", {"seat": "A", "messages": [{"role": "user", "content": "merhaba"}]})
    check("kasa devre dışıyken anahtarsız özel chat reddedilir", s == 400, f"{s} {j}")
    direct = {"base_url": f"http://127.0.0.1:{PORT_UP}/v1", "api_key": "direct-secret", "model": "test-model", "seat": "A", "messages": [{"role": "user", "content": "merhaba"}]}
    s, j = req("POST", "/api/chat", direct)
    check("BYOK anahtarı POST gövdesinden çalışır", s == 200 and j.get("ok") and j.get("content") == "BYOK-DENEME", f"{s} {j}")
    check("chat anahtarı upstream'e gönderilir", UPSTREAM_AUTH.get("auth") == "Bearer direct-secret", UPSTREAM_AUTH.get("auth"))
    check("gerçek sağlayıcı/model kimliği yanıtta görünür", j.get("provider_id", "").startswith("custom:") and j.get("model") == "test-model", j)

    direct_i = dict(direct)
    direct_i["seat"] = "I"
    s, j = req("POST", "/api/chat", direct_i)
    check("üçüncü özel koltuk I kişisel anahtarla /api/chat üzerinden çalışır", s == 200 and j.get("ok") and j.get("content") == "BYOK-DENEME", f"{s} {j}")
    check("I koltuğunun BYOK anahtarı upstream'e aktarılır", UPSTREAM_AUTH.get("auth") == "Bearer direct-secret", UPSTREAM_AUTH.get("auth"))

    UPSTREAM_AUTH.clear()
    direct_stream = dict(direct)
    direct_stream["allow_provider_fallback"] = False
    s, b = req("POST", "/api/chat/stream", direct_stream, raw=True)
    check("BYOK stream çalışır ve model kimliğini bildirir", s == 200 and "BYOK-DENEME" in b and '"model": "test-model"' in b and '"provider_id"' in b, b[:300])
    check("stream anahtarı upstream'e gider", UPSTREAM_AUTH.get("auth") == "Bearer direct-secret", UPSTREAM_AUTH.get("auth"))

    UPSTREAM_AUTH.clear()
    direct_i_stream = dict(direct_i)
    direct_i_stream["allow_provider_fallback"] = False
    s, b = req("POST", "/api/chat/stream", direct_i_stream, raw=True)
    check("üçüncü özel koltuk I kişisel anahtarla stream üzerinden çalışır", s == 200 and "BYOK-DENEME" in b and '"model": "test-model"' in b, b[:300])
    check("I koltuğu stream anahtarını upstream'e aktarır", UPSTREAM_AUTH.get("auth") == "Bearer direct-secret", UPSTREAM_AUTH.get("auth"))

    s, b = req("POST", "/api/tts", {"seat": "C", "text": "Türkçe ses testi."}, raw=True)
    check("TTS proxy mock ses döndürür", s == 200 and b == "mock-audio", f"{s} {b}")
    check("TTS anahtarı URL yerine upstream başlığına gider", UPSTREAM_TTS.get("auth") == "Bearer tts-test-only", UPSTREAM_TTS.get("auth"))
    check("TTS koltuk sesi ve model ile çağrılır", UPSTREAM_TTS.get("body", {}).get("voice") == "fable" and UPSTREAM_TTS.get("body", {}).get("model"), UPSTREAM_TTS)
    s, j = req("POST", "/api/tts", {"seat": "C", "text": "ikinci istek"})
    check("TTS ayrı IP hız sınırını uygular", s == 429 and j.get("error_code") == "tts_rate_limit", f"{s} {j}")

    p.terminate()
    try: p.wait(timeout=6)
    except Exception: p.kill(); p.wait(timeout=6)
    up.shutdown()
    shutil.rmtree(tmpdir, ignore_errors=True)

    red = [r for r in results if not r[1]]
    print(f"\nSONUÇ: {'HATA VAR ❌ (' + str(len(red)) + ' kırmızı)' if red else 'TÜMÜ YEŞİL ✅ (' + str(len(results)) + '/' + str(len(results)) + ')'}")
    sys.exit(1 if red else 0)

if __name__ == "__main__":
    main()
