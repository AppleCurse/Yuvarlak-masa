# Faz 13 — Kanıta dayalı öz değerlendirme ve üstbiliş telemetrisi

## Amaç

Faz 12'deki hedef/ilerleme takibinden sonra, ajanın kendi karar döngüsünü ölçülebilir
sinyallerle incelemesini sağlamak. Öz değerlendirme; öznel "iyi yaptım" beyanı
üretmemeli, gözlemlenebilir olayları sınıflandırmalı ve sonraki adım için gerekçeli
öneri vermelidir.

## Faz 12 tabanının denetimi

- Faz 12 arşivi açıldı; `FAZ12_DURUM.md`, `NEURO_INTEGRATION.md`, `AgentLoop`,
  `CuriosityPolicy`, `MemoryStore`, `SafetyVeto`, `EventJournal` ve mevcut testler
  incelendi.
- Değişiklik öncesi `python -m unittest discover -s tests -p 'test_*.py'`:
  **60/60 geçti**.
- Mevcut `AgentLoop` varsayılan executor'ının dry-run olduğu doğrulandı.
- Canlı konseyin LLM yanıt hattı ile çekirdek `AgentLoop` ayrı akışlardır; bu faz
  ikisini aynı sistemmiş gibi göstermemektedir.

## Uygulanan değişiklikler

### 1. Yeni `neurodynamic_agent/reflection.py`

- `ReflectionConfig`: kanıt yeterliliği ve tahmin sürprizi eşikleri.
- `ReflectionIssue`: kod, önem derecesi ve sayısal/olay tabanlı dayanak.
- `ReflectionMetrics`: kanıt yeterliliği, yürütme bütünlüğü, tahmin uyumu ve
  güvenlik bütünlüğü ayrı ayrı.
- `ReflectionReport`: incelenen sinyaller, sorunlar, sonraki adım önerisi,
  yeniden planlama önerisi, sinyal kapsamı ve açık sınırlamalar.
- `FeedbackReflection`: gecikmeli geri bildirimin özgün eyleme bağlı ayrı incelemesi.
- `ReflectionSummary`: doğrulanmış olay günlüğünden uzunlamasına sorun ve öneri
  frekansları ile yeniden planlama oranı.

### 2. Gerçek AgentLoop entegrasyonu

- Her adımın sonunda `ReflectionEngine.review_step()` çalışır.
- Eylem statüleri birbirinden ayrılır: yürütüldü, simüle edildi, engellendi,
  başarısız, reddedildi, iptal edildi.
- Güvenlik kapısının bir eylemi engellemesi, güvenlik açısından başarılı
  uygulama olarak işaretlenir; ancak eylem yürütme başarısı sayılmaz.
- Eylem yürütülmeden verilen ödül tahmin modeline aktarılmaz; bu durum ayrıca
  raporlanır.
- Gerçek yürütülmüş eylem için henüz sonuç yoksa sonuç kanıtı istenir.
- Yüksek tahmin hatası beklentinin tekrar incelenmesini önerir.
- Düşük giriş kanıtı ek kanıt toplamayı; yetersiz enerji dinlenip devam etmeyi;
  yüksek gerilim yeniden değerlendirmeyi önerir.

### 3. Gecikmeli geri bildirim

- Geri bildirim kendi `source_step`, `action_key` ve özgün bağlamsal
  `experience_key` kimliğiyle incelenir; tahmin anahtarıyla eşleşme zorunludur.
- Başarısız sonuç tekrar denemeden önce tanı koymayı önerir.
- Geri bildirim değerlendirmesi de olay günlüğüne eklenir.

### 4. Denetlenebilirlik

- Öz değerlendirme `reflection_completed` olayı olarak hash-zincirli günlüğe yazılır.
- Yalnızca kodlar, öneriler ve ölçüm değerleri yazılır; Reflection olayı ham
  gözlem metnini kopyalamaz.
- Deterministik replay imzası reflection raporunu da kapsar.
- `summarize_journal()` yalnızca bütünlüğü doğrulanmış `EventJournal` kabul eder.

## Doğrulama

- `python -m py_compile app.py engine.py neuro_bridge.py neurodynamic_agent/*.py tests/test_reflection.py`: başarılı.
- `bash -n tests/run_all.sh`: başarılı.
- `python -m unittest tests.test_reflection -v`: **19/19 geçti**.
- `PYTHONWARNINGS='ignore::ResourceWarning' python -m unittest discover -s tests -p 'test_*.py'`: **79/79 geçti**.
- `tests/run_all.sh` içindeki jsdom tarayıcı paketi çalıştırılmadı; çalışma
  ortamında `jsdom` kurulu değildi. `ruff` da ortamda bulunmadığından lint
  çalıştırılamadı. Bu kontroller başarılı olarak raporlanmıyor.

## Sınırlar ve açık işler

- Reflection, LLM'in ürettiği doğal dil yanıtını doğruluk/tamlık açısından
  değerlendirmez.
- Kullanıcı hedefinin tamamlandığını belirlemez; Faz 12'nin açık kullanıcı
  onayı kuralını değiştirmez.
- Öz değerlendirme kendi başına predictor veya bellek öğrenmesi yapmaz.
- `recommended_next_step` şu an raporlanır; sonraki adım orkestratörü bu tavsiyeyi
  otomatik olarak eyleme dönüştürmez.
- Canlı konsey `neuro_bridge.py` hattında yanıt/iddia/kaynak seviyesinde ayrı bir
  doğrulayıcı ve kullanıcıya gösterilen reflection telemetrisi henüz yoktur.
- Gerçek LLM üretiminde A/B deneyi yapılmamıştır.

## Sonuç

Faz 13, çekirdek `AgentLoop` içine gözlemlenebilir ve tekrar oynatılabilir bir
öz değerlendirme katmanı ekler. Bu, üstbiliş telemetrisi ve karar döngüsü
incelemesidir; bilinç, insan benzeri öz farkındalık veya doğal dil yanıtının
bağımsız doğruluğu iddiası değildir.
