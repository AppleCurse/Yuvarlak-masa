# Konseyde nörodinamik köprü — mevcut durum

Gerçek konsey konuşmalarında istemci karakter ve oturum kimliğini gönderir; enerji, yorgunluk, tahmin ve politika hesapları modele verilen sistem istemini etkiler. Demo, iç ses, yardımcı istekler ve diğer odalar bu entegrasyonun kapsamı dışındadır. Yeni karakterler mevcut konsey koltuklarına atanırsa çalışır; yeni koltuklar otomatik oluşturulmaz.

## Ödül ve güvenli geçiş

Onay/itiraz sözcükleri ödül değildir. Arayüzdeki Faydalı/Kısmen/Faydasız değerlendirmeleri **öznel geri bildirimdir** ve `neuro_subjective_ratings` tablosuna kaydedilir; tahmin modelini eğitmez. Kimlik, oturum ve istemci mesaj kimliğiyle saklanır. Bu kimlikler istemciden geldiği için sunucu tarafından doğrulanmış kanıt veya güvenilir bir kimlik sistemi değildir. Kimlik doğrulama ve yetkilendirme olmadan internete açık çok kullanıcılı kullanım güvenli değildir.

Önceki sürümün `neuro_estimates` ve `neuro_feedback_queue` tabloları silinmez veya dönüştürülmez. Onay kelimeleri ve öznel puanlarla kirlenmiş olabileceğinden aktif öğrenmeye aktarılmaz. Yeni tahmin alanı `neuro_evidence_estimates_v1` ayrı tutulur. Kanıtı doğrulayacak ve belirli bir tamamlanmış yanıta/tutuma bağlayacak güvenilir bir mekanizma henüz entegre edilmediğinden **konsey köprüsü şu anda tahmin güncellemesi yapmaz**. Eski bekleyen puanlar da tüketilmez.

Yeni bir kanıta dayalı mekanizma için en azından kaynak/köken, iddia, kanıtın bağımsız değerlendirmesi, değerlendirilen yanıt/tutum kimliği, idempotent uygulama ve değerlendirme ile tahmin güncellemesini kapsayan tek bir işlem gerekir. Kullanıcı puanı veya modelin kendi beyanı tek başına doğrulama sayılamaz. Bu, planlanan bir çalışma olup henüz uygulanmamıştır.

## Diğer sınırlamalar

Enerji, duygulanım ve çalışma belleği süreç içinde oturum+karakter bazındadır; yeniden başlatmada sıfırlanır, 512 etkin kimlikle sınırlıdır ve sunucu çalışanları arasında paylaşılmaz. Kütüphane ID'si olmayan üyeler adlarıyla tanımlanır; aynı isim çakışabilir, isim değişikliği yeni kimlik oluşturur. Kalıcı veritabanı için `KONSUL_DB_PATH` ve kalıcı disk/backup gereklidir. `/api/neuro/reset` yalnızca süreçteki geçici durumu siler. Sistem istemindeki direktif, LLM'in buna uyacağını veya gerçekten düşündüğünü garanti etmez.


## Canlı karar politikasında deneyim izleri

Gecikmeli ve doğrulanmış eylem sonuçları `approach` ve `caution` izlerini
günceller. Bu izler artık canlı `AgentLoop` karar döngüsünde aday eylem başına
okunur ve `CuriosityPolicy` puanına sınırlı katkı yapar:

`toplam = beklenen_ödül + merak_bonusu + yaklaşma_bonusu - enerji_cezası - kaçınma_cezası`

Varsayılan katsayılar yaklaşma için `0.12`, kaçınma için `0.28`'dir.
İz değerleri `[0, 1]` aralığında doğrulanır; eksik iz sıfır kabul edilir.
Bu, öğrenilmiş deneyimin canlı karara geri beslenmesini sağlar; tek başına
eylem doğruluğunu veya bağlamlar arası genellenebilirliği kanıtlamaz. İzler
isteğe bağlı `ActionCandidate.context_key` ile ayrıştırılabilir. Bu anahtar ham kullanıcı
metninden çıkarılmaz; çağıran katman tarafından açıkça ve hassas olmayan sabit bir
etiket olarak verilmelidir. Bağlam verilmezse eski eylem-genel anahtarı korunur.
Gecikmeli geri bildirim, eylemin gerçekleştiği adımda kaydedilen bağlam anahtarına
bağlanır; sonraki adımlardaki bağlam değişikliği geçmiş geri bildirimin hedefini
değiştirmez. Bu kapsam yalnızca yaklaşma/kaçınma deneyim izleri içindir; `PredictionCore`
beklenen ödül istatistikleri hâlâ eylem anahtarı bazında tutulur.

## Faz 10 — Canlı oturum bağlamı

Canlı konsey hattı, `session_id` üzerinden `sessions.topic` değerini okur. Dört
önceden tanımlı konu sabit `topic:<slug>` etiketlerine eşlenir; serbest konular
`topic:general` kullanır. Ham konu metni öğrenme anahtarı yapılmaz. Aynı etiket hem
`/api/chat` karar döngüsüne hem de `/api/neuro/outcome` açık sonuç öğrenmesine aktarılır.
Tahmin anahtarı `ActionCandidate.experience_key` olduğundan farklı konu etiketleri
aynı duruş için ayrı beklenen ödül/belirsizlik istatistikleri tutar. Çekirdek
`AgentLoop` içinde anlık ve gecikmeli geri bildirim de özgün `experience_key`
üzerinden güncellenir; konu değişimi önceki eylemin öğrenmesini başka bağlama taşımaz. Ayrı amaç/goal
alanı henüz mevcut olmadığından bu fazda kullanılmaz. Ayrıntılar: `FAZ10_DURUM.md`.


## Faz 11 — Açık oturum amacı

`POST /api/session/start` isteği, aşağıdaki isteğe bağlı `purpose` alanını kabul eder:

- `understand` — konuyu anlamak
- `explore` — bilgi ve seçenekleri keşfetmek
- `compare` — seçenekleri karşılaştırmak
- `assess_risks` — riskleri değerlendirmek
- `decide` — karar üretmek
- `plan` — uygulanabilir plan oluşturmak

Örnek: `{"session_id":"s1","topic":"İş değişikliği","purpose":"compare"}`.

Amaç ham metinden çıkarılmaz. İzin listesi dışındaki değerler HTTP 400 döndürür.
Amaç, konu etiketiyle birleştirilerek deneyim izlerinin bağlamına eklenir ve canlı
bilişsel direktifte sabit bir yönerge olarak kullanılır. Eski istemler `purpose`
göndermeden çalışmayı sürdürür.

## Faz 13 — Kanıta dayalı öz değerlendirme (çekirdek AgentLoop)

`neurodynamic_agent/reflection.py`, her `AgentLoop.step()` sonunda karar döngüsünü
ölçülebilir çalışma sinyalleri üzerinden değerlendirir. İncelenen sinyaller:

- Algı güveni × kalite çarpımı (yalnızca giriş kanıtı vekil ölçüsü),
- politika durumu ve eylem yürütme sonucu (`executed`, `simulated`, `blocked`,
  `failed`, `rejected`, `cancelled`),
- bağımsız güvenlik kapısının izin/ret sonucu,
- varsa gerçek yürütmeye bağlı ödül ve tahmin hatası,
- enerji ve duygulanım kontrol durumları.

Öz değerlendirme ayrı eksenler döndürür: `evidence_adequacy`,
`execution_integrity`, `outcome_alignment` ve `safety_integrity`. Bilinmeyen
ölçümler `null` kalır; tek bir genel kalite puanına indirgenmez. Sonraki adım
önerileri arasında `gather_evidence`, `verify_execution`,
`resolve_blocking_condition`, `diagnose_and_replan`, `review_expectation` ve
`collect_outcome_evidence` bulunur.

Gecikmeli geri bildirim ayrıca özgün `source_step` ve eyleme bağlanarak incelenir.
Öz değerlendirme bulguları hash-zincirli `EventJournal` içine metin içeriği
olmayan kodlar ve sayısal ölçümler olarak kaydedilir. `ReflectionEngine.summarize_journal`
doğrulanmış günlükten hata türü, öneri dağılımı ve yeniden planlama oranını
çıkarır.

**Önemli güvenlik sınırı:** Öz değerlendirme salt-okunurdur. Kendi raporunu ödül
olarak kullanmaz; `PredictionCore`, bellek izleri, politika katsayıları veya
kullanıcı hedefini değiştirmez. Bir sonraki eylem için öneri üretir, fakat bu
öneriyi uygulayacak üst görev orkestratörü henüz eklenmemiştir. Bu nedenle
"ajan kendi stratejisini otomatik değiştirdi" denemez.

**Kapsam sınırı:** Bu entegrasyon `neurodynamic_agent.AgentLoop` karar/eylem
prototipine bağlıdır. Canlı konseydeki LLM yanıt metnini değerlendirmez; doğruluk,
tamlık, çelişki ve kullanıcı amacına uygunluk için yanıt + iddia + kaynak
bağlantılı bağımsız değerlendirici henüz yoktur. `AgentLoop` varsayılan olarak
dry-run çalışır; `simulated` eylem gerçek yürütme sayılmaz.
