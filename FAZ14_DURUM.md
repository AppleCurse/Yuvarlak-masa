# Faz 14 — Bütünleşik Bilişsel Mimari: Yanıt, Kanıt ve Strateji Denetimi

## Amaç

Faz 13'teki `AgentLoop` öz değerlendirmesini tamamlayacak şekilde, canlı konseyde üretilen doğal dil yanıtlarını bağımsız kanıt, önceki turlarla çelişki, oturum amacı, eksik bilgi ve düzeltme stratejisi ölçütleriyle denetlemek.

**Temel ilke:** Modelin kendi yanıtını onaylaması veya başka bir modelin desteksiz katılması bağımsız kanıt sayılmaz (`model_self_confirmation` ve `peer_model_agreement` açıkça reddedilir).

## Uygulanan Değişiklikler

1. **`neurodynamic_agent/response_audit.py`:**
   - `decompose_claims()`: Yanıtı `factual_claim`, `recommendation`, `assumption`, `uncertainty` türlerine ve desteksiz kesinlik (`unhedged_certainty`) işaretlerine ayırır.
   - `link_claims_to_evidence()`: İddiaları bağımsız kanıtlarla (`external_fact_check`, `user_input`, `verified_document`) eşler; sayısal uyuşmazlıkta çelişki işaretler ve öz-onayı reddeder.
   - `detect_contradictions()`: Oturumdaki önceki konuşmalarla sayısal (`numeric_conflict`) ve yönetsel/hüküm (`stance_conflict`) çelişkilerini yakalar.
   - `measure_purpose_alignment()`: Faz 11 oturum amacına (`understand`, `explore`, `compare`, `assess_risks`, `decide`, `plan`) uyumu ölçer; Faz 12 onayı olmadan tamamlanma iddiasını (`premature_completion`) cezalandırır.
   - `detect_missing_info_gaps()`: Faz 12 `missing_items` listesindeki başlıkların yanıtta ele alınıp alınmadığını saptar.
   - `select_repair_strategy()`: Baskın hata türüne göre (`resolve_contradiction`, `block_premature_completion`, `gather_or_hedge_evidence`, `align_to_purpose`, `surface_missing_info`) düzeltme stratejisi seçer.
   - `compare_audits()`: İlk yanıt ile düzeltilmiş yanıt arasındaki `quality_delta`, `grounding_delta`, `purpose_delta` ve çözülen sorunları ölçer.

2. **`neuro_bridge.py` & `engine.py` & `app.py`:**
   - `engine.py`: `response_audits` tablosu, `get_session_fact_checks()`, `record_response_audit()`, `get_session_audits()`, `get_latest_repair_strategy()`.
   - `neuro_bridge.py`: `audit_council_response()` ve `compare_council_revisions()`.
   - `app.py`: Oturum sahipliği kilidiyle korunan `POST /api/neuro/audit` ve `GET /api/session/{sid}/audits` uçları; `_prepare_cognitive_messages()` içinde aynı `context_key` için en son düzeltme stratejisi direktifinin eklenmesi.

3. **Hijyen & Paket:**
   - `.gitignore` içine `.env` eklendi.
   - `tests/run_all.sh` içine `test_faz12_goal_progress.py` ve `test_faz14_response_audit.py` eklendi.

## Sınırlar

- İddia ayrıştırma ve çelişki tespiti deterministik kural/belirteç tabanlıdır; karmaşık mecazi ifadelerde kaçırma olabilir.
- Doğrudan dış web araması bu modül içinde otomatik tetiklenmez; oturumdaki `fact_checks` ve sağlanan bağımsız kanıt kayıtlarını kullanır.
- Gerçek LLM oturumlarında A/B üretim deneyi henüz yapılmamıştır.
