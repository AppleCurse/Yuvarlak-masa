# Faz 15 — Otonom Denetim ve Düzeltme Motoru

## Amaç

Faz 14'teki bağımsız `ResponseAudit` çekirdeğini canlı LLM yanıt üretim hattına (`/api/chat` ve `/api/chat/stream`) doğrudan bağlamak; sorun saptandığında oturum/konu/amaç bağlamında en fazla **2** sınırlı düzeltme denemesi çalıştırmak, tüm sürümleri ve telemetriyi kaydetmek ve yalnızca kalite ölçülebilir biçimde arttıysa düzeltmeyi başarılı saymak.

## Uygulanan Değişiklikler

1. **`neurodynamic_agent/response_audit.py` & `__init__.py`:**
   - `MAX_REPAIR_ATTEMPTS = 2` sabiti.
   - `AttemptTelemetry` ve `AutonomousAuditResult` veri yapıları (bilinmeyen token/maliyet değerleri `None` kalır, uydurulmaz).
   - `extract_user_input_evidence()` ve `ClaimItem.evidence_source_types` ile **kullanıcı girdisi (`user_input`)** ve **harici doğrulanmış kaynak (`external_fact_check`)** birbirinden açıkça ayrılır.
   - Türkçe belirsizlik çekimleri (`belirsizliği`, `belirsizliğine`) için `_UNCERTAINTY_RE` genişletildi.

2. **`engine.py`:**
   - `response_revisions` tablosu ve `idx_response_revisions_audit` indeksi eklendi; eski şema veritabanları için geriye dönük uyumlu migration doğrulandı.
   - `session_exists()`, `record_response_audit_run()`, `get_audit_revisions()` eklendi; `get_session_audits()` revizyon listesini de döndürür.

3. **`neuro_bridge.py`:**
   - `build_repair_messages()` ve `async def run_autonomous_audit_and_repair()` eklendi.
   - Maksimum 2 düzeltme denemesi ile sınırlandırılmıştır (`CAP = MAX_REPAIR_ATTEMPTS`).
   - Kalite artmadıysa `repair_succeeded=False` olarak işaretlenir; başarılı gösterilmez.
   - Arşivlenmemiş (sunucuda `sessions` satırı olmayan) oturumlarda veritabanına yazım yapılmaz (gizlilik sözleşmesi korunur).

4. **`app.py`:**
   - `ChatPayload.auto_audit: bool = True` eklendi.
   - `_extract_usage_telemetry()`, `_call_upstream_once()`, `_run_live_audit_and_repair()` eklendi; `import time` ve `_get_http()` kapalı istemci yenileme düzeltmesi eklendi.
   - `/api/chat` ve `/api/chat/stream` canlı akışlarına bağlandı.

## Doğrulama

- `python -m py_compile` (tüm `.py` dosyaları): başarılı.
- `python -m unittest tests.test_faz15_autonomous_audit -v`: **6/6 geçti** (sahte HTTP LLM sağlayıcısıyla uçtan uca: düzeltme gerekmeyen, başarılı düzeltme + telemetri, başarısız/maksimum 2 deneme sınırı, `user_input` vs `external_fact_check` ayrımı, eski DB migration ve arşivsiz oturum gizliliği).
- `python -m unittest discover -s tests -p "test_*.py"`: **91/91 geçti**.
- **Not:** Gerçek harici LLM sağlayıcısıyla (Groq/OpenRouter/OpenAI vb.) canlı A/B deneyi bu ortamda yapılmamıştır; uçtan uca testler `httpx.MockTransport` sahte sağlayıcısıyla doğrulanmıştır.
