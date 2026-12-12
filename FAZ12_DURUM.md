# Faz 12 — Kullanıcı hedefi ve görev ilerlemesi

## Amaç
Oturumun açık amacını (Faz 11) görev ilerlemesinden ayırmak. Ajan; kayıtlı durumu,
mevcut aşamayı, eksik bilgi başlıklarını ve sıradaki adımı görebilir. Tamamlanma
serbest metinden veya model tahmininden çıkarılmaz. Kanıt doğrulamalı otomatik tamamlanma henüz yoktur; bu sürümde yalnızca açık kullanıcı onayı tamamlanma işareti olabilir.

## Uygulama
- `session_progress` tablosu eklendi; eski oturumlar için ilerleme varsayılanı
  `not_started` olarak döner. Var olan oturum ve amaç kayıtları değiştirilmez.
- Durumlar: `not_started`, `in_progress`, `blocked`, `completed`.
- Aşamalar: `framing`, `gathering`, `analysis`, `synthesis`, `decision`,
  `planning`, `review`.
- Eksik bilgi etiketleri kontrollü listedendir: `constraints`, `budget`,
  `timeline`, `alternatives`, `evidence`, `preferences`, `risks`,
  `success_criteria`.
- Sıradaki adım kontrollü listedendir; ham kullanıcı metni sistem direktifine
  veya öğrenme anahtarına eklenmez.
- `GET /api/session/{sid}/progress` ve `PUT /api/session/progress` uçları eklendi.
  Her iki uç da oturum sahipliği kilidini uygular.
- `completed` durumu ancak `completion_basis=user_confirmed` açıkça verilirse kabul edilir; eksik bilgi
  listesi boş olmalıdır.
- Kayıtlı ilerleme, bilişsel direktife aktarılır. Tamamlanma teyidi yoksa ajan
  hedefin tamamlandığını iddia etmemesi konusunda uyarılır.
- Bozuk tarihsel ilerleme kaydı tamamlanmış sayılmaz; güvenli biçimde doğrulama
  aşamasına alınır.

## Doğrulama
- `py_compile app.py engine.py neuro_bridge.py`: başarılı.
- `tests/test_faz12_goal_progress.py`: 6/6 geçti.
- `python -m unittest discover -s tests -p 'test_*.py'`: 60/60 geçti.

## Sınırlar
- İlerleme durumunu şu aşamada API istemcisi açıkça günceller; model kendi başına
  `completed` yazamaz veya eksik bilgileri serbest metinden kaydedemez.
- Ana web arayüzüne ilerleme kontrol paneli eklenmedi.
- Gerçek LLM oturumlarında görev tamamlama kalitesi ve A/B etkisi ölçülmedi.
- Değişiklikler yerel çalışma arşivine uygulanmıştır; GitHub'a gönderilmemiştir.
