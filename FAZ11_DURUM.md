# Faz 11 — Açık oturum amacı ve görev farkındalığı

## Amaç
Oturum konusundan bağımsız olarak kullanıcının açıkça belirttiği çalışma amacını
öğrenme bağlamına ve canlı bilişsel direktife taşımak. Amaç, serbest metinden
çıkarılmaz; yalnızca izin listesinde bulunan bir kod olarak kabul edilir.

## Uygulama
- `sessions.purpose` sütunu için geriye dönük uyumlu SQLite şema göçü eklendi.
  Eski oturumlarda değer `NULL` kalır.
- `engine.create_session(..., purpose=...)` ve `get_session_purpose()` eklendi.
- Desteklenen amaçlar: `understand`, `explore`, `compare`, `assess_risks`,
  `decide`, `plan`.
- `POST /api/session/start` isteği isteğe bağlı `purpose` alanını kabul eder;
  bilinmeyen veya biçimi yanlış değerler 400 ile reddedilir.
- Konu ve amaç, yalnızca sabit etiketlerden oluşan birleşik deneyim anahtarına
  katılır. Aynı konu için farklı amaçlar farklı öğrenme kovaları kullanır.
- Canlı bilişsel direktif, amaç kodunu sabit ve denetlenebilir bir yönergeye
  dönüştürür. Kullanıcı metni doğrudan sistem direktifine eklenmez.
- `/api/neuro/outcome` aynı birleşik konu+amaç anahtarını kullanmaya devam eder;
  sonuç kanıtı farklı görev bağlamına taşınmaz.
- `purpose` verilmemiş eski istemler ve eski oturumlar geriye dönük uyumludur.

## Doğrulama
- `py_compile`: geçti.
- `tests.test_neuro_integration`: 17/17 geçti.
- `python -m unittest discover -s tests -p 'test_*.py'`: 54/54 geçti.
- Test sırasında mevcut SQLite bağlantılarına ilişkin `ResourceWarning` uyarıları görüldü; testler başarısız olmadı.

## Sınırlar
- Mevcut statik web istemcileri henüz amaç seçicisi göstermiyor ve `/api/session/start`
  çağrısına `purpose` göndermiyor. API ve bilişsel çekirdek hazır; kullanıcı arayüzünden
  amaç seçimi bir sonraki entegrasyon adımıdır.
- Amaç kodu öğrenme bağlamını ayırır ve prompt davranışını yönlendirir; tek başına
  gerçek karar kalitesinde artış kanıtı değildir.
- Canlı LLM A/B deneyi yapılmadı.
- Değişiklikler Faz 10 arşivinin çalışma kopyasına uygulandı; GitHub'a gönderilmedi.
