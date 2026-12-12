# Faz 10 — Konsey akışında bağlam anahtarı entegrasyonu

## Amaç
Faz 9'da eklenen bağlama duyarlı deneyim anahtarlarını yalnızca çekirdek testlerinde
bırakmayıp gerçek konsey mesajı hazırlama ve açık sonuç öğrenme yollarına taşımak.

## Uygulama
- `engine.get_session_topic()` mevcut oturumun konusunu okur; bulunmayan oturumlar
  bağlamsız kalır.
- `app._cognitive_context_key_for_session()` yalnızca önceden tanımlı dört konu
  sorusunu sabit etiketlere (`topic:ev-mi-kira-mi`, `topic:is-degisikligi`,
  `topic:borc-kapatma`, `topic:tasinma-sehir`) eşler.
- Serbest konular ham metin, hash veya kullanıcı içeriği olarak saklanmaz; ortak
  `topic:general` kovasına gider. Bu nedenle hassas metin deneyim anahtarına sızmaz.
- `_prepare_cognitive_messages()` her canlı karar öncesinde oturumun bağlam etiketini
  `step_character()` fonksiyonuna aktarır.
- `CuriosityPolicy` tahmin durumunu `ActionCandidate.experience_key` üzerinden okur;
  aynı duruşun farklı konu etiketlerindeki tahminleri ayrılır. `AgentLoop` anlık ve
  gecikmeli sonuçları da aynı bağlam anahtarına yazar; deneyim izi ve tahmin öğrenmesi
  aynı özgün eylem bağlamında kalır.
- `/api/neuro/outcome` aynı oturumdan aynı bağlam etiketini alır. Yalnızca açık ve
  doğrulanmış [0,1] sonuç kanıtı, ilgili bağlam+duruş tahminini günceller.
- Öznel beğeni/katılım geri bildirimi öğrenme kanalı olmaya devam etmez.
- Bağlam etiketi snapshot ve bilişsel direktifte görünür; ham konu metni görünmez.
- Eski çağrılar `context_key=None` ile çalışır ve eylem-geneli eski anahtar davranışını
  korur.

## Doğrulama
- `py_compile`: geçti.
- `tests.test_neuro_integration`: 13/13 geçti.
- `tests.test_live_experience_traces`: 8/8 geçti.
- `python -m unittest discover -s tests -p 'test_*.py'`: 50/50 geçti.
- Test sırasında mevcut SQLite bağlantılarına ilişkin `ResourceWarning` uyarıları
  görüldü; testlerin tamamı başarılı.

## Sınırlar ve açık işler
- Şu an dört tanımlı keşif konusu ayrı etiketlenir; serbest konular tek `topic:general`
  etiketini paylaşır. Serbest metinden otomatik konu sınıflandırması yapılmaz.
- Oturum sözleşmesinde ayrı bir `purpose/goal` alanı henüz yoktur; amaç boyutu bu fazda
  tahmin edilmez veya uydurulmaz.
- Enerji/duygulanım durumu oturum bazlı geçicidir; tahmin istatistikleri karakter
  bazında kalıcıdır ve bağlam anahtarlarıyla ayrılır.
- Testler veri akışını ve ayrımı doğrular; gerçek kullanıcı başarısını veya daha iyi
  karar kalitesini kanıtlamaz. Canlı LLM ile kontrollü A/B deneyi ayrıca gerekir.
- Bu çalışma ZIP kopyasında yapıldı; Git deposu metadata'sı bu arşivde bulunmadığından
  commit/branch işlemi yapılmadı.
