# Faz 8 — Öğrenilmiş deneyim izlerinin canlı karara bağlanması

## Amaç
Simülasyon ve gecikmeli öğrenme katmanında üretilen yaklaşma/kaçınma izlerinin
canlı `AgentLoop` kararlarında gerçekten kullanılması.

## Değişiklikler
- `CuriosityPolicy` aday puanına `approach_bonus` ve `caution_penalty` bileşenleri eklendi.
- Varsayılan katsayılar: yaklaşma `0.12`, kaçınma `0.28`.
- `AgentLoop`, her aday eylem için bellekteki izleri okur ve karar politikasına iletir.
- İz değerleri sonlu `[0, 1]` aralığında doğrulanır.
- Karar günlüğü iz katkılarını sıfır olmayan değerlerde kaydeder; iz bulunmayan eski
  kararların imza biçimi korunur.
- Yeni regresyon testleri canlı döngüde yaklaşma/kaçınma izlerinin sıralamayı
  etkilediğini, iz yokken deterministik eşitlik bozmanın korunduğunu ve geçersiz
  izlerin reddedildiğini doğrular.

## Doğrulama
- `py_compile`: geçti.
- `tests/test_live_experience_traces.py`: 3/3 geçti.
- `tests/test_neuro_integration.py`: 11/11 geçti.
- `bash tests/run_all.sh`: bu çalışma ortamındaki 60 saniyelik otomatik
  kesinti nedeniyle tamamlanamadı; tam paket sonucu **doğrulanmadı**.

## Sınırlar
- İzler eylem anahtarı bazındadır; konu veya durum bağlamına göre ayrışmaz.
- Katsayılar başlangıç varsayılanıdır; gerçek kullanım verisiyle kalibre edilmiş
  değildir.
- Bu değişiklik öğrenme sinyalini karar puanına bağlar; gerçek dünyada daha iyi
  sonuç ürettiğini tek başına göstermez.
