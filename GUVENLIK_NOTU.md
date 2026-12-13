# Güvenlik notu — Yuvarlak Masa / KONSÜL AI

Bu not, 2026-12-12 tarihinde kaynak koddan doğrulanan davranışı açıklar. Uygulama kodundaki değişiklikler dağıtımdaki ortam değişkenlerini veya mevcut SQLite dosyalarını kendiliğinden değiştirmez.

## Doğrulanan güvenlik sözleşmesi

| Konu | Mevcut davranış | Sınır / yapılması gereken |
|---|---|---|
| Genel API kimlik doğrulaması | `auth: none`; model çağrıları IP hız sınırı ve sunucu havuzu kotası ile korunur. Arşiv uçlarında ayrı owner token kontrolleri vardır. | Bu bir kullanıcı hesabı veya genel oturum yetkilendirmesi değildir. İnternete açık dağıtımlarda ters vekil/uygun erişim denetimi ve kota izleme gerekir. |
| BYOK anahtar saklama | Anahtar yeni ve eski istemci arayüzlerinde tarayıcı `localStorage`'ında tutulur; model çağrısında HTTPS istek gövdesiyle uygulama sunucusuna ve oradan seçilen sağlayıcıya iletilir. | `localStorage` şifreli kasa değildir ve aynı origin'deki XSS anahtarı okuyabilir. Arayüz artık anahtarın sunucuya hiç gitmediğini iddia etmez. TLS kullanın; uygulama/proxy loglarında request body'lerini kaydetmeyin. |
| Eski sunucu anahtarı kasası | `/api/credentials` uçları `410 Gone` döndürür; sohbet ve sağlayıcı durum kodu bu SQLite kasasını kullanmaz. | Eski dağıtımın `api_credentials` tablosunda önceden kaydedilmiş düz metin satırlar bulunabilir. Kod bunları otomatik silmez; dağıtım veritabanı operatörü satırları güvenli biçimde temizlemeli ve bu anahtarları sağlayıcı panelinden döndürmelidir. |
| Sağlayıcı testi | Anahtarlı test `POST /api/ping` JSON gövdesini kullanır. `GET /api/ping` URL içindeki `key` parametresini reddeder. | İstek gövdesi de hassas veridir; reverse-proxy/APM loglarında gövde redaksiyonu uygulayın. |
| Sağlayıcı çeşitliliği | Ana sayfa tartışmacı, nörodinamik ve hakem koltuklarında sağlayıcı ve model kimliklerinin farklılığını başlangıçta doğrular. Hızlı kurulum aynı sağlayıcıya anahtar dağıtır ve doğrulamayı geçmez. | Doğrulama UI sözleşmesidir; özel API istemcileri doğrudan uçları çağırabilir. Her konuşmacı kartında gerçek sağlayıcı/model gösterilir. Yedek sağlayıcı varsayılan olarak kapalıdır; açıkça istenirse yanıtta yedek kullanıldığı belirtilir. |
| Manuel yanıt denetimi | `/api/neuro/audit` yalnız oturum sahibiyle çalışır; denetim başına metin 12.000 karakterle ve IP sınırıyla kısıtlıdır. | IP ve metin sayaçları işlem-içidir; çok çalışanlı dağıtımda ortak kota için ters vekil seviyesinde de sınır uygulayın. |
| TTS ve IP sınırı | `KONSUL_TTS_API_KEY` yalnızca sunucu ortamından okunur; ses `no-store` ile döner ve arşivlenmez. | TTS metni üçüncü taraf ses sağlayıcısına gider. İstek/karakter ve işlem başına toplam sınırlar uygulanır. IP başlıkları yalnız `KONSUL_TRUSTED_PROXIES` içindeki ara sunuculardan kabul edilir; sayaçlar işlem-içidir ve çok çalışanlı dağıtımda çalışan başına ayrıdır. |
| SSRF | Sağlayıcı URL'leri mevcut `_validate_base_url()` kontrolünden geçer; özel/loopback erişimleri izinli portlarla sınırlıdır. | Yerel model kullanıyorsanız yalnız gereken portları `KONSUL_LOCAL_PORTS` içine ekleyin. |

## Operatör kontrol listesi

- Sağlayıcı ve TTS API anahtarlarını yalnızca HTTPS üzerinden taşıyın; proxy, APM ve hata izlerinde URL/gövde/başlık redaksiyonu yapın.
- Daha önce sunucu kasası kullanıldıysa eski anahtarları döndürün ve eski `api_credentials` satırlarını dağıtım veritabanından temizleyin. Bu kaynak kod değişikliği canlı DB'yi silmez.
- `KONSUL_TTS_API_KEY` tanımlandığında TTS endpoint'i sunucu hesabı üzerinden ses üretir; kotayı/harcamayı sağlayıcı panelinden izleyin.
- Uygulamayı internete açıyorsanız ters vekil erişim denetimi, TLS, IP hız sınırları ve sağlayıcı maliyet limitlerini ayrıca yapılandırın.
- TTS kullanmak istemiyorsanız `KONSUL_TTS_API_KEY` tanımlamayın; arayüz tarayıcı sesine döner.

## İlgili uygulama noktaları

- `app.py`: `/api/credentials` devre dışı uçları, POST sağlayıcı testi, model/TTS proxy'leri, sağlık alanları ve fallback metadata.
- `static/index.html`: ana arayüz BYOK akışı, sağlayıcı çeşitliliği doğrulaması, model kimliği görünürlüğü ve sesli dinleme kontrolleri.
- `static/classic.html`: eski konsolun yerel BYOK anahtarı ve tarayıcı TTS akışı.
- `engine.py`: geçmiş sürümlerin oluşturduğu `api_credentials` tablosu; aktif HTTP akışında kullanılmıyor.
