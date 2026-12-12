# Faz 9 — Bağlama duyarlı deneyim izleri

## Amaç
Aynı eylemin farklı konu/durum bağlamlarında edindiği yaklaşma ve kaçınma
izlerinin birbirine karışmasını önlemek.

## Uygulama
- `ActionCandidate` için isteğe bağlı `context_key` alanı eklendi.
- Bağlam anahtarı boş olamaz ve en fazla 128 karakterdir.
- Deneyim izleri için çakışmasız `ctx:v1:` JSON bileşik anahtarı üretilir.
- Bağlam verilmezse eski eylem anahtarı kullanılır; mevcut kayıtlar ve çağrılar
  geriye dönük uyumludur.
- `AgentLoop`, adayın bağlamına ait izleri karar puanına aktarır.
- Başarılı eylemde bağlam anahtarı adım kimliğiyle birlikte bellekte tutulur;
  gecikmeli geri bildirim, sonraki adımların bağlamından bağımsız olarak özgün
  eylemin deneyim izini günceller.
- Olay günlüğü bağlam anahtarını kaydeder ve deterministik tekrar oynatma bunu
  yeniden oluşturur.
- Ham kullanıcı metni bağlam anahtarı olarak otomatik kullanılmaz. Çağıran katman
  hassas olmayan, kararlı ve açık bir etiket sağlamalıdır.

## Doğrulama
- Python derleme kontrolü: geçti.
- `tests/test_live_experience_traces.py`: 7/7 geçti.
- `tests/test_neuro_integration.py`: 11/11 geçti.
- `python -m unittest discover -s tests -p 'test_*.py'`: 47/47 geçti.
- Testlerde bazı mevcut SQLite `ResourceWarning` uyarıları görüldü; testler başarılı.

## Sınırlar
- Bağlam anahtarı şu an üst katman tarafından sağlanmalıdır; konu/amaç sınıflandırıcısı
  veya güvenilir bağlam çıkarımı eklenmedi.
- `PredictionCore` beklenen ödül ve belirsizlik istatistiklerini hâlâ eylem anahtarı
  bazında tutar. Bu faz bağlam ayrımını yalnızca yaklaşma/kaçınma deneyim izlerine ekler.
- Bağlam anahtarlarının gerçek kullanımda tutarlı taksonomiyle üretilmesi gerekir.
- Bu testler mekanik ayrımı ve gecikmeli atfı doğrular; gerçek kullanıcı performansını
  veya daha yüksek karar doğruluğunu kanıtlamaz.
