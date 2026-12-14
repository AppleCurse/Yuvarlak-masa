# Faz 16 — Sağlayıcı doğruluğu, güvenli BYOK ve sesli masa

**Tarih:** 2026-12-13

## Amaç

Çoklu model iddiasını gerçek sağlayıcı/model kimliğiyle doğrulamak; anahtarların URL ve eski açık sunucu kasası üzerinden sızmasını önlemek; tartışmayı isteğe bağlı doğal sesle dinlenebilir kılmak.

## Uygulananlar

1. **Model/sağlayıcı dürüstlüğü**
   - Oturum başlangıcında etkin model koltuklarının ve hakemin gerçek sağlayıcı ve model kimlikleri farklı değilse ana sayfa oturumu başlatmaz.
   - Moderatör dahil tüm model rolleri kontrol edilir; etkin özel koltuklar da doğrulamaya dahildir.
   - Hızlı tek-anahtar kurulumu aynı sağlayıcıyı kullandığı için çoklu sağlayıcı doğrulamasını geçmez; arayüz bu farkı açıkça belirtir.
   - Varsayılan yedek sağlayıcı geçişi kapatıldı. API istemcisi açıkça `allow_provider_fallback=true` gönderirse yanıt sağlayıcı/model ve yedek kullanımı bilgisini bildirir.
   - Sağlayıcı ve model kimliği her canlı konuşmacı kartında gösterilir. Sağlayıcı kataloğuna DeepSeek eklendi ve varsayılan koltuk haritası yedi farklı API sağlayıcısına göre düzenlendi.

2. **BYOK güvenliği**
   - Anahtarlı `/api/ping` testi POST gövdesine taşındı; GET URL'sinde `key` parametresi 400 ile reddedilir.
   - Eski `/api/credentials` sunucu kasası uçları `410 Gone` döndürür ve chat/provider çözümlemesi bu kasayı kullanmaz.
   - Klasik arayüzdeki anahtar saklama ve sohbet istekleri de tarayıcı BYOK akışına taşındı.
   - Health, anahtarın tarayıcıda saklandığını ve istek sırasında proxy'den geçtiğini; eski SQLite satırlarının kalmış olabileceğini belirtir.
   - **Eski DB satırları otomatik silinmez.** Yerel proje `konsul.db` dosyasını salt okunur kontrol ettim: `api_credentials` tablosu mevcut fakat **0 satır** içeriyor. Canlı dağıtım veritabanına erişmedim; orada önceden kasaya konmuş anahtarlar varsa sağlayıcı panellerinden döndürülmeli ve eski DB satırları operatör tarafından temizlenmelidir.

3. **Sesli dinleme**
   - Ana sayfaya her yanıt için Dinle, isteğe bağlı otomatik sırayla okuma, kuyruğu durdurma ve karar özetini dinleme kontrolleri eklendi.
   - `POST /api/tts`, yapılandırılmış OpenAI-compatible TTS API'sine istek proxy'ler. Ses arşivlenmez ve yanıt `no-store` ile döner.
   - API ayarlı değilse arayüz Türkçe tarayıcı sesine döner. Konuşma metninin TTS sağlayıcısına gönderileceği açıkça belirtilir.
   - TTS için istek/süre ve karakter sınırları vardır (`KONSUL_TTS_RATE_LIMIT_PER_MIN`, `KONSUL_TTS_MAX_CHARS_PER_MIN`, `KONSUL_TTS_GLOBAL_MAX_CHARS_PER_MIN`). Sayaçlar işlem-içidir; çok çalışanlı dağıtımda çalışan başına ayrı limit uygulanır.

4. **Son güvenlik ve hata düzeltmeleri**
   - Sahiplik anahtarı olmadan başka bir arşivli oturumun sohbetine istek atılması engellendi.
   - Denetim, bütün istem mesajlarından değil ayrı gönderilen kullanıcı metinlerinden bağlam alıyor. Sorular ve genel doğrulanmamış iddialar kanıt sayılmıyor; kişisel bilgiler `user_provided` olarak işaretleniyor, dış kaynakla doğrulanmış gibi puanlanmıyor. Konuşmacı alıntıları kullanıcı kanıtı sayılmıyor.
   - Olumsuz/doğrulanmamış kaynak sonuçları “destekli” sayılmıyor; ters anlamlı kanıt iddiayı destekleyemiyor.
   - Belirsizlik cümlesindeki ayrı sayısal iddialar denetimden kaçmıyor; IP başlıkları yalnızca güvenilen vekillerden kabul ediliyor, TTS sayaçlarının kayıt sayısı sınırlandırılıyor.
   - Sayısal çelişki yalnızca tekil değerler kıyaslanabildiğinde raporlanıyor; olumsuz tavır kalıpları ayrı sınıflandırılıyor.
   - JSON döndüren akış sağlayıcılarında da denetim çalışıyor; uzun denetimde akış canlı tutuluyor.
   - Denetim kaydı veritabanına yazılamazsa cevap kaybolmuyor; denetim kaydının yazılamadığı açıkça bildiriliyor. Denetim ve revizyon kayıtları tek işlemde yazılıyor.

## Doğrulama

- `python -m py_compile app.py engine.py neuro_bridge.py`: başarılı.
- Ana sayfa jsdom: **91/91**.
- Faz15 hedefli testleri (sahiplik, kullanıcı kanıtı, kota hesabı, manuel denetim sınırı, veritabanı hatası, JSON/SSE akışı, IP sınırı ve kanıt kutbu): **23/23**.
- Faz16 E2E (BYOK, kapalı kasa, POST ping, SSRF, sağlayıcı kimliği ve mock TTS): **22/22**.
- `bash tests/run_all.sh`: **TÜMÜ YEŞİL**. Windows sonunda bazı eski testler geçici SQLite dosyalarını silerken zararsız `PermissionError` uyarısı yazıyor; test süreci başarıyla bitiyor.
- Bu doğrulamada gerçek dış LLM veya gerçek TTS sağlayıcısına istek gönderilmedi.

## Operasyon notları / açık işler

- TTS API'si varsayılan olarak yapılandırılmaz; doğal ses için `.env.example` içindeki `KONSUL_TTS_BASE_URL`, `KONSUL_TTS_API_KEY`, `KONSUL_TTS_MODEL` değerleri dağıtım ortamında ayarlanmalıdır.
- Kod değişiklikleri canlı ortam değişkenlerini veya canlı SQLite dosyasını değiştirmez. Eski sunucu kasasında önceden tutulmuş anahtarları ayrıca döndürüp temizleyin.
- Genel API'de kullanıcı hesabı/genel auth hâlâ yoktur (`auth: none`). İnternete açık dağıtımda ters vekil erişim denetimi, TLS, maliyet kotası ve log redaksiyonu gereklidir.
- Sağlayıcı çeşitliliği doğrulaması web arayüzünde uygulanır; doğrudan özel API istemcileri bu UI kontrolünü atlayabilir.
