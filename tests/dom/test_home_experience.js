/* v2.7 ana sayfa deneyimi testi — jsdom:
   - sabit demo sahnesi kaldırıldı; açılışta model çağrısı yapılmıyor
   - 3 adım ilk kullanım rayı
   - canlı akış: Moderatör → katılımcılar → Nörodinamik Ajan → Moderatör → Karar Hakemi
   - GİZLİLİK: arşiv varsayılan KAPALI → 0 sunucu yazması; açılınca owner_token +
     X-Owner-Token başlığıyla yazılır
   - ÖZEL KATILIMCI: G/H/I koltukları kurulur, öncelik ve gizlilik korunur
   - başlıkta API butonu yok; yazım hataları yok; yasal uyarı metni ekranda
   Çalıştırma: cd tests && node dom/test_home_experience.js */
const fs = require("fs");
const path = require("path");
const { JSDOM } = require(path.join(__dirname, "..", "node_modules", "jsdom"));

const REPO = path.join(__dirname, "..", "..");
const html = fs.readFileSync(path.join(REPO, "static", "index.html"), "utf-8");
let pass = 0, fail = 0;
function assert(cond, label) {
  if (cond) { pass++; console.log("  ✅ " + label); }
  else { fail++; console.log("  ❌ " + label); }
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

function setSeatKeys(w, includeCustom = false, sharedProvider = false) {
  const seats = ["A", "B", "C", "D", "E", "F", "I", "K", ...(includeCustom ? ["G", "H"] : [])];
  const cfg = {};
  seats.forEach((seat, i) => {
    cfg[seat] = {
      provider_id: sharedProvider ? "one-provider" : `provider-${seat}`,
      provider_name: sharedProvider ? "One provider" : `Provider ${seat}`,
      base_url: `https://${sharedProvider ? "shared" : seat.toLowerCase()}.example/v1`,
      api_key: `test-key-${seat}`,
      model: sharedProvider ? "same-model" : `model-${seat}`
    };
  });
  w.localStorage.setItem("ym_personal_seats_v2", JSON.stringify(cfg));
}

const posts = [];
function makeSSE(chunks) {
  const enc = new TextEncoder();
  return new ReadableStream({ start(c) { for (const x of chunks) c.enqueue(enc.encode(x)); c.close(); } });
}

function makeDom({ queueDelay = 0 } = {}) {
  return new JSDOM(html, {
    url: "http://localhost:8888/",
    runScripts: "dangerously",
    pretendToBeVisual: true,
    beforeParse(w) {
      w.YM_TEST_QUEUE_DELAY_MS = queueDelay;
      w.YM_STREAM_START_TIMES = [];
      w.YM_QUICK_CALL_START_TIMES = [];
      w.tailwind = { config: {} };
      w.Element.prototype.scrollIntoView = function () {};
      if (!w.crypto.subtle) Object.defineProperty(w, "crypto", { value: require("crypto").webcrypto });
      w.TextDecoder = TextDecoder; w.TextEncoder = TextEncoder;
      w.fetch = async (u, opts = {}) => {
        const s = String(u);
        const json = (obj, st = 200, responseHeaders = {}) => ({
          ok: st < 400,
          status: st,
          headers: { get: name => responseHeaders[name] || responseHeaders[String(name).toLowerCase()] || null },
          json: async () => obj,
          text: async () => JSON.stringify(obj)
        });
        try {
          posts.push({ url: s, body: opts.body ? JSON.parse(opts.body) : undefined, headers: opts.headers || {} });
        } catch (_) { posts.push({ url: s, headers: opts.headers || {} }); }
        if (s.includes("/api/characters")) return json({ ok: true, characters: [] });
        if (s.includes("/api/providers")) return json({ ok: true, providers: [{ id: "groq", name: "Groq", free: true, badge: "Ücretsiz", note: "test", base_url: "https://x", key_url: "https://x", models: [], default_model: "m", server_ready: false, multi_model: false }], server_pool_count: 0, seat_status: {} });
        if (s.includes("/api/neuro/state")) {
          // Oturum kimliği session/start yerine son akış çağrısından (arşiv kapalıyken start yok)
          const st = [...posts].reverse().find(p => p.url.includes("/api/chat/stream"));
          const sid = st && st.body ? st.body.cognitive_session_id : "none";
          return json({ ok: true, seats: { [`${sid}:norodinamik_ajan`]: { energy: 0.72, fatigue: 0.31, epistemic_uncertainty: 0.44, stance_label: "Derin Sorgulama", step_count: 3 } } });
        }
        if (s.includes("/api/chat/stream")) {
          const body = opts.body ? JSON.parse(opts.body) : {};
          w.YM_STREAM_START_TIMES.push(Date.now());
          if (Number(w.YM_MOCK_STREAM_429_REMAINING) > 0) {
            w.YM_MOCK_STREAM_429_REMAINING -= 1;
            const headers = w.YM_MOCK_RETRY_AFTER == null ? {} : { "Retry-After": String(w.YM_MOCK_RETRY_AFTER) };
            const errorCode = w.YM_MOCK_STREAM_429_CODE || "pool_rate_limit";
            return json({ ok: false, error: errorCode, error_code: errorCode }, 429, headers);
          }
          if ((w.YM_MOCK_FAIL_SEATS || []).includes(body.seat)) {
            return json({ ok: false, error: "upstream_error" }, 500);
          }
          const who = body.cognitive_character_id || body.seat;
          // SIRA KURALI satırındaki önceki konuşmacıyı yankıla → yanıt işareti test edilebilir
          const m = JSON.stringify(body.messages || []).match(/konuşan (.+?) \(/);
          const replyTo = m ? ` ${m[1]} iddiasına doğrudan yanıt veriyorum;` : "";
          let reply = `MOCK ${who}: Öncesindekini dikkate alıyorum.${replyTo} İddia kanıt durumuyla ele alınıyor.`;
          if (w.YM_MOCK_REPLY_BY_SEAT && w.YM_MOCK_REPLY_BY_SEAT[body.seat]) reply = w.YM_MOCK_REPLY_BY_SEAT[body.seat];
          if (who === "karar_hakemi") {
            reply = "## ÖNE ÇIKAN ARGÜMANLAR\n- mock madde bir\n- mock madde iki\n## UZLAŞILAN NOKTALAR\n- mock uzlaşı\n## GÖRÜŞ AYRILIKLARI\n- mock ayrılık\n## DOĞRULANMAMIŞ İDDİALAR\n- mock doğrulanamaz\n## RİSKLER\n- mock risk\n## EKSİK BİLGİLER\n- mock eksik\n## OLASI KARAR YOLLARI\n- mock seçenek A";
          }
          return { ok: true, status: 200, body: makeSSE([`data: ${JSON.stringify({ delta: reply })}\n`, "data: [DONE]\n"]) };
        }
        if (s.includes("/api/character/architect")) {
          return json({ ok: true, character: { id: "arch_test", name: "Usta Çırak", title: "Pratik Zeka", system_prompt: "Sen sahada öğrenmiş bir usta çırağısın; her tezde 'pratikte nasıl uygulanır?' diye sorarsın." } });
        }
        if (s.includes("/api/chat")) {
          w.YM_QUICK_CALL_START_TIMES.push(Date.now());
          return json({ ok: true, content: "MOCK quick", provider_label: "Mock" });
        }
        return json({ ok: true });
      };
    }
  });
}

async function runDebate(d, w, question) {
  posts.length = 0;
  d.getElementById("questionInput").value = question;
  d.getElementById("questionForm").dispatchEvent(new w.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(1600);
}

function addCustomSeat(d, w, name, role, brief = "") {
  d.getElementById("addCustomSeatBtnTop").click();
  d.getElementById("csName").value = name;
  d.getElementById("csRole").value = role;
  d.getElementById("csBrief").value = brief;
  d.getElementById("customSeatForm").dispatchEvent(new w.Event("submit", { cancelable: true, bubbles: true }));
}

(async () => {
  console.log("== v2.7 Ana Sayfa Deneyimi ==");
  const dom = makeDom();
  const w = dom.window, d = w.document;

  // ── 1) SABİT DEMO KALDIRILDI; SAYFA AÇILIŞI MODEL ÇAĞRISI YAPMAZ ──
  await sleep(400);
  const initialModelCalls = posts.filter(p => p.url.includes("/api/chat") || p.url.includes("/api/character/architect") || p.url.includes("/api/session"));
  assert(!d.querySelector("#landingStage, #demoTranscript, #liveTheologyDemoBtn, #liveDemoQuestionText") && !d.body.textContent.includes("Hiçbir şeye ihtiyacı olmayan Yaratıcı neden insanları yarattı?"), "1 demo: örnek tartışma sahnesi ve sabit dinî sorular arayüzden kaldırıldı");
  assert(initialModelCalls.length === 0, "2 açılış: kullanıcı başlatmadan model veya arşiv çağrısı yapılmaz");
  assert(!d.getElementById("firstRunSteps").classList.contains("hidden") && d.getElementById("questionForm"), "3 açılış: doğrudan ilk kullanım adımları ve soru formu görünür");

  // ── 2) 3 ADIM RAYI ──
  const steps = d.querySelectorAll("#firstRunSteps .step-card");
  assert(steps.length === 3, "15 üç adım rayı: 3 kart");
  const stepText = d.getElementById("firstRunSteps").textContent;
  assert(stepText.includes("Konunu belirle") && stepText.includes("Masanı kur") && stepText.includes("Tartıştır"), "16 üç adım: konu → masa → tartıştır");

  // ── 3) YARDIMCI: yanıt işareti mantığı ──
  assert(w.detectReplyTarget("Moderatörün sorusuna katılıyorum ama bir ekleme var", { speaker: "Moderatör" }) === "Moderatör", "17 yanıt işareti: önceki konuşmacı anılırsa");
  assert(w.detectReplyTarget("tamamen alakasız bir cümle", { speaker: "Moderatör" }) === null, "18 yanıt işareti: anılmazsa işaret yok (uydurma ok yok)");

  // ── 4) CANLI AKIŞ (arşiv varsayılan KAPALI) ──
  assert(d.getElementById("optArchive") && !d.getElementById("optArchive").checked, "19 gizlilik: arşiv onay kutusu varsayılan kapalı");
  assert((d.getElementById("archiveHint").textContent || "").length > 20, "20 gizlilik: arşiv ipucu metni görünür");

  // Tek sağlayıcı / anahtarsız havuz serbesttir; çoklu sağlayıcı öneridir.
  setSeatKeys(w, false, true);
  await runDebate(d, w, "İş değişikliği yapmalı mıyım?");
  assert(posts.some(p => p.url.includes("/api/chat/stream")) && d.getElementById("providersModal").classList.contains("hidden"), "20b tek sağlayıcı: aynı provider/model engellenmez, tartışma başlar");
  // Anahtarsız (Pollinations havuzu): kişisel anahtar yokken de başlar
  w.localStorage.removeItem("ym_personal_seats_v2");
  w.refreshSeatStatusFromLocal();
  await runDebate(d, w, "Ev mi kira mı?");
  assert(posts.some(p => p.url.includes("/api/chat/stream")) && d.getElementById("providersModal").classList.contains("hidden"), "20c anahtarsız: kişisel anahtar olmadan da tartışma başlar");
  setSeatKeys(w);
  await runDebate(d, w, "İş değişikliği yapmalı mıyım?");

  assert(d.getElementById("firstRunSteps").classList.contains("hidden") && !d.getElementById("debateWorkspace").classList.contains("hidden"), "21 canlı: ilk kullanım adımları kapanır, tartışma alanı açılır");
  const streamCalls = posts.filter(p => p.url.includes("/api/chat/stream")).map(p => p.body.cognitive_character_id || p.body.seat);
  const expected = ["moderator", "hesap_uzmani", "risk_kriz", "firsat_stratejist", "sokak_gercekcisi", "norodinamik_ajan", "moderator", "karar_hakemi"];
  assert(JSON.stringify(streamCalls) === JSON.stringify(expected), "22 canlı sıra: Moderatör → 4 uzman → Ajan → Moderatör → Hakem");
  const offPosts = posts.filter(p => p.url.includes("/api/session/start") || p.url.includes("/api/session/record_message") || p.url.includes("/api/session/conclude") || p.url.includes("/api/envelope/seal"));
  assert(offPosts.length === 0, "23 gizlilik: arşiv kapalıyken sunucuya 0 yazma (start/record/conclude/seal yok)");
  const cards = d.querySelectorAll("#messagesContainer article");
  assert(cards.length === 7, "24 canlı: 7 konuşma kartı");
  const replyMarks = [...d.querySelectorAll(".reply-el")].map(e => e.textContent).filter(t => t.length);
  assert(replyMarks.length >= 4, "25 canlı: yanıt işaretleri gerçekten önceki söze bağlanıyor");
  const neuroChips = [...d.querySelectorAll(".neuro-chip")].map(e => e.textContent).filter(t => t.length);
  assert(neuroChips.length === 1 && neuroChips[0].includes("Enerji %72") && neuroChips[0].includes("Derin Sorgulama"), "26 canlı: nörodinamik çip sunucudaki gerçek veriyle doldu");
  assert(!d.getElementById("outcomeSections").classList.contains("hidden"), "27 canlı: çıktı bölümleri görünür");
  assert(d.querySelectorAll("#outcomeSections .outcome-sec").length === 7, "28 canlı: 7 gerekçeli bölüm ayrıştırıldı");
  assert(d.getElementById("debateStatusPill").textContent.includes("Karar özeti hazır"), "29 canlı: durum çipi hazır diyor");
  assert(d.getElementById("messagesContainer").textContent.includes("YZ KARAKTER"), "30 canlı: kartlarda YZ etiketi");

  // ── 5) AYARLAR: API butonu başlıkta YOK, sağlayıcı modalı ayarlardan açılır ──
  assert(!d.getElementById("openProvidersBtn"), "31 başlık: korkutucu API butonu başlıktan kaldırıldı");
  d.getElementById("openProvidersInlineBtn").click();
  await sleep(50);
  const modalText = d.getElementById("providersModal").textContent;
  assert(modalText.includes("Moderatör (Operatör)") && modalText.includes("Nörodinamik Ajan"), "32 sağlayıcılar: E/F koltukları yapılandırılabilir");
  assert(modalText.includes("Özel Katılımcı G") && modalText.includes("Özel Katılımcı H") && modalText.includes("Özel Katılımcı I"), "33 sağlayıcılar: G/H/I özel koltuk satırları var");
  d.getElementById("closeProvidersBtn").click();

  // ── 6) YAZIM HATALARI + YASAL UYARI ──
  const bodyText = d.body.textContent;
  assert(!bodyText.includes("ilk6"), "34 yazım: 'ilk6' hatası yok");
  assert(!bodyText.includes("Çeleştirel"), "35 yazım: 'Çeleştirel' hatası yok");
  assert(bodyText.includes("yatırım, hukuk veya psikoloji tavsiyesi değildir"), "36 yasal: tavsiye değildir uyarısı sayfada");
  assert(bodyText.includes("yalnızca bu tarayıcıda kalır") || bodyText.includes("sunucuya yazılmaz"), "37 gizlilik: dürüst arşiv notu sayfada");

  // ── 7) ÖZEL KATILIMCI KUR (G koltuğu) ──
  d.getElementById("addCustomSeatBtn").click();
  await sleep(30);
  assert(!d.getElementById("customSeatModal").classList.contains("hidden"), "38 özel koltuk: kurulum modalı açılır");
  // YZ ile doldur: mimar alanları doldurur (persist işaretsiz → yalnızca tarayıcı)
  assert(!d.getElementById("csPersist").checked, "38b özel koltuk: kütüphane kaydı varsayılan işaretsiz");
  d.getElementById("csArchitectBtn").click();
  await sleep(120);
  assert(d.getElementById("csName").value === "Usta Çırak", "38c özel koltuk: YZ mimarı adı alanına yazar");
  d.getElementById("csName").value = "Usta Çırak";
  d.getElementById("csRole").value = "Pratik Zeka";
  d.getElementById("csBrief").value = "Sahadaki uygulama sorusunu sorar; her tezde pratik karşılığını ister.";
  d.getElementById("customSeatForm").dispatchEvent(new w.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(50);
  const gridText = d.getElementById("seatCardsGrid").textContent;
  assert(gridText.includes("Usta Çırak") && gridText.includes("SENİN"), "39 özel koltuk: kart masada görünür (SENİN rozeti)");
  assert(d.getElementById("customSeatModal").classList.contains("hidden"), "40 özel koltuk: eklemeden sonra modal kapanır");

  // ── 8) ARŞİV AÇ → owner_token ile yazma + özel koltuk akışta ──
  const optArchive = d.getElementById("optArchive");
  optArchive.checked = true;
  optArchive.dispatchEvent(new w.Event("change"));
  await sleep(30);

  setSeatKeys(w, true, false);
  await runDebate(d, w, "Kendi işimi kurmalı mıyım?");

  const startPosts = posts.filter(p => p.url.includes("/api/session/start"));
  assert(startPosts.length === 1, "41 arşiv açık: oturum sunucuda başlar");
  assert(startPosts[0].body && typeof startPosts[0].body.owner_token === "string" && startPosts[0].body.owner_token.length > 10, "42 arşiv açık: sahiplik anahtarı (owner_token) gönderilir");
  const recordPosts = posts.filter(p => p.url.includes("/api/session/record_message"));
  // arşiv açıkken ikinci tartışma: moderatör (2) + 5 tur katılımcısı (A–D, G, Ajan) = 8 kayıt
  assert(recordPosts.length === 8, `43 arşiv açık: 8 söz arşive yazılır (bulunan: ${recordPosts.length})`);
  assert(recordPosts.every(p => p.headers && p.headers["X-Owner-Token"]), "44 arşiv açık: her yazma sahiplik başlığı taşır");
  const concludePosts = posts.filter(p => p.url.includes("/api/session/conclude"));
  assert(concludePosts.length === 1 && concludePosts[0].headers["X-Owner-Token"], "45 arşiv açık: sonuç da sahiplik başlığıyla yazılır");

  const stream2 = posts.filter(p => p.url.includes("/api/chat/stream")).map(p => p.body.cognitive_character_id || p.body.seat);
  const expected2 = ["moderator", "custom_g_", "hesap_uzmani", "risk_kriz", "firsat_stratejist", "sokak_gercekcisi", "norodinamik_ajan", "moderator", "karar_hakemi"];
  const seqOk = stream2.length === expected2.length && expected2.every((e, i) => e === "custom_g_" ? String(stream2[i]).startsWith("custom_g_") : stream2[i] === e);
  assert(seqOk, "46 özel koltuk: kurduğun katılımcı hazır katılımcılardan önce konuşur");

  // ── Yeni masa kurulumu, özel koltuk sırası/gizliliği ve gerçek kuyruk ──
  assert(d.getElementById("expertsPanel").classList.contains("hidden") && d.getElementById("toggleExpertsBtn").textContent.includes("Gelişmiş Ayarlar") && d.getElementById("questionContextBox").closest("#expertsPanel"), "N1 ileri kontroller ve isteğe bağlı bağlam Gelişmiş Ayarlar altında kapalı başlar");
  assert(d.getElementById("messagesContainer").compareDocumentPosition(d.getElementById("verdictCard")) & w.Node.DOCUMENT_POSITION_FOLLOWING, "N2 Masanın Çıktısı konuşma alanından sonra yer alır");
  assert(!d.getElementById("ttsModeNote").textContent.includes("TTS API") && !d.getElementById("ttsModeNote").textContent.includes("yapılandırılmamış"), "N3 sesli okuma durumu teknik hata dili kullanmaz");
  assert(/: 1100;\s*const DEFAULT_POOL_RETRY_DELAY_MS = 2500/.test(html), "N4 gerçek konuşma kuyruğu 1–2 saniye, yedek bekleme 2,5 saniye");

  const setupDom = makeDom({ queueDelay: 35 });
  await sleep(400);
  const sw = setupDom.window, sd = sw.document;
  sd.getElementById("emptyTableBtn").click();
  const presetsCleared = [...sd.querySelectorAll("#seatCardsGrid .seat-toggle")].every(cb => !cb.checked);
  assert(presetsCleared && !sd.getElementById("restoreRecommendedSeatsBtn").classList.contains("hidden"), "N5 tek tıkla hazır masa boşalır ve geri yükleme görünür");
  addCustomSeat(sd, sw, "Gözcü", "Tarafsız gözlemci", "GİZLİ_BRIEF_TOKEN — model iç yönergesi kartta görünmemeli.");
  addCustomSeat(sd, sw, "Düşünür", "Etik bakış", "Bu katılımcının özel notu");
  addCustomSeat(sd, sw, "Uygulayıcı", "Saha uzmanı", "Uygulama ayrıntılarını düşünür");
  const storedCustoms = JSON.parse(sw.localStorage.getItem("ym_custom_seats_v1") || "[]");
  assert(storedCustoms.map(x => x.seat).join(",") === "G,H,I", "N6 üç özel koltuk G/H/I sırayla oluşturulur");
  const cardAndRosterText = sd.getElementById("seatCardsGrid").textContent + sd.getElementById("customSeatRosterItems").textContent;
  assert(cardAndRosterText.includes("Gözcü") && cardAndRosterText.includes("Tarafsız gözlemci") && !cardAndRosterText.includes("GİZLİ_BRIEF_TOKEN") && !cardAndRosterText.includes("model iç yönergesi"), "N7 özel kartlarda yalnızca temiz ad ve kısa rol görünür");
  sd.getElementById("addCustomSeatBtnTop").click();
  assert(sd.getElementById("customSeatModal").classList.contains("hidden"), "N8 dördüncü özel katılımcı eklenemez");
  sd.querySelector('[data-roster-remove="H"]').click();
  assert(JSON.parse(sw.localStorage.getItem("ym_custom_seats_v1") || "[]").map(x => x.seat).join(",") === "G,I", "N9 özel katılımcı tek dokunuşla listeden kaldırılır");
  addCustomSeat(sd, sw, "Düşünür", "Etik bakış", "Bu katılımcının özel notu");
  sw.YM_MOCK_REPLY_BY_SEAT = { G: "GİZLİ_BRIEF_TOKEN — model iç yönergesi kartta görünmemeli." };
  setSeatKeys(sw, true, false);
  posts.length = 0;
  sd.getElementById("questionInput").value = "Kendi seçtiğim iki kişi konuşsun.";
  sd.getElementById("questionForm").dispatchEvent(new sw.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(700);
  const setupStreams = posts.filter(p => p.url.includes("/api/chat/stream"));
  assert(setupStreams.map(p => p.body.seat).join(",") === "G,I,H,K", "N10 yalnızca seçili özel G/I/H katılımcıları sırayla konuşur, sonra karar özeti gelir");
  const seatIRequest = setupStreams.find(p => p.body.seat === "I");
  assert(seatIRequest && seatIRequest.body.api_key === "test-key-I" && seatIRequest.body.base_url === "https://i.example/v1", "N10b özel I koltuğu kendi yerel sağlayıcı anahtarını doğru model çağrısına ekler");
  const gözcüCard = [...sd.querySelectorAll("#messagesContainer article")].find(card => card.textContent.includes("Gözcü"));
  assert(gözcüCard && gözcüCard.textContent.includes("Bu katılımcı bu kez soruya doğrudan yanıt veremedi") && !gözcüCard.textContent.includes("GİZLİ_BRIEF_TOKEN"), "N11 gizli yönerge canlı konuşma kartına sızmadan temizlenir");
  const callTimes = sw.YM_STREAM_START_TIMES;
  assert(callTimes.length === 4 && callTimes[1] - callTimes[0] >= 25 && callTimes[2] - callTimes[1] >= 25 && callTimes[3] - callTimes[2] >= 25, "N12 uzman/hakem model çağrıları sırayla aralıklı çalışır");
  sd.querySelector('[data-roster-remove="H"]').click();
  sd.querySelector('[data-roster-remove="I"]').click();
  posts.length = 0;
  sd.getElementById("questionInput").value = "Tek kişiyle başla.";
  sd.getElementById("questionForm").dispatchEvent(new sw.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(80);
  assert(posts.filter(p => p.url.includes("/api/chat/stream")).length === 0 && sd.getElementById("toastMsg").textContent.includes("en az iki"), "N13 başlangıç için iki seçili uzman şartı uygulanır");
  setupDom.window.close();

  // ── 429: Retry-After'a uy, bir kez dene; sonra tek sade uyarıyla dur ──
  const retryDom = makeDom({ queueDelay: 0 });
  await sleep(400);
  const rw = retryDom.window, rd = rw.document;
  rw.YM_MOCK_STREAM_429_REMAINING = 2;
  rw.YM_MOCK_RETRY_AFTER = 0.04;
  posts.length = 0;
  rd.getElementById("questionInput").value = "Hizmet yoğunluğu denemesi.";
  rd.getElementById("questionForm").dispatchEvent(new rw.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(250);
  const retryAttempts = posts.filter(p => p.url.includes("/api/chat/stream"));
  const queueWarning = rd.querySelectorAll("#messagesContainer #modelQueueWarning");
  assert(retryAttempts.length === 2 && rw.YM_STREAM_START_TIMES[1] - rw.YM_STREAM_START_TIMES[0] >= 30, "N14 429 sonrası Retry-After kadar bekleyip yalnızca bir kez yeniden dener");
  assert(queueWarning.length === 1 && !rd.querySelector("#messagesContainer [data-inline-error-box]"), "N15 başarısız yeniden denemede tek uyarı kartı kalır, kırmızı hata kartı yığılmaz");
  assert(queueWarning[0] && !/429|pool|rate.limit|API/i.test(queueWarning[0].textContent), "N16 yoğunluk uyarısı teknik olmayan Türkçe kullanır");
  retryDom.window.close();

  // Durdur, Retry-After beklemesi sürerken kuyruğu iptal eder.
  const stopDom = makeDom({ queueDelay: 0 });
  await sleep(400);
  const stw = stopDom.window, std = stw.document;
  stw.YM_MOCK_STREAM_429_REMAINING = 2;
  stw.YM_MOCK_RETRY_AFTER = 5;
  posts.length = 0;
  std.getElementById("questionInput").value = "Bekleme sırasında durdur.";
  std.getElementById("questionForm").dispatchEvent(new stw.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(40);
  std.getElementById("stopDebateBtn").click();
  await sleep(80);
  assert(posts.filter(p => p.url.includes("/api/chat/stream")).length === 1 && std.getElementById("debateStatusPill").textContent.includes("Durduruldu"), "N17 Durdur düğmesi Retry-After beklerken ikinci çağrıyı engeller");
  stopDom.window.close();

  // Günlük deneme kotası dolduysa Retry-After beklemesi ya da ikinci çağrı yapılmaz.
  const quotaDom = makeDom({ queueDelay: 0 });
  await sleep(400);
  const qtw = quotaDom.window, qtd = qtw.document;
  qtw.YM_MOCK_STREAM_429_REMAINING = 1;
  qtw.YM_MOCK_STREAM_429_CODE = "daily_trial_limit";
  qtw.YM_MOCK_RETRY_AFTER = 0.04;
  posts.length = 0;
  qtd.getElementById("questionInput").value = "Günlük kota sınaması.";
  qtd.getElementById("questionForm").dispatchEvent(new qtw.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(120);
  const quotaAttempts = posts.filter(p => p.url.includes("/api/chat/stream"));
  const quotaWarning = qtd.querySelector("#messagesContainer #modelQueueWarning");
  assert(quotaAttempts.length === 1, "N23 günlük ücretsiz kota hatası boş yere yeniden denenmez");
  assert(quotaWarning && quotaWarning.textContent.includes("Bugün bu masanın ücretsiz kullanım sınırı doldu") && !/daily_trial_limit|429/.test(quotaWarning.textContent), "N24 kota uyarısı tek ve sade Türkçe karttır");
  quotaDom.window.close();

  // Tek bir katılımcının manuel yeniden denemesi de aynı kuyruk uyarısını kullanır.
  const manualRetryDom = makeDom({ queueDelay: 0 });
  await sleep(400);
  const mrw = manualRetryDom.window, mrd = mrw.document;
  mrw.YM_MOCK_FAIL_SEATS = ["A"];
  mrd.getElementById("questionInput").value = "Tek katılımcıyı tekrar dene.";
  mrd.getElementById("questionForm").dispatchEvent(new mrw.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(300);
  const manualRetryButton = mrd.querySelector("#messagesContainer [data-inline-error-box] .inline-retry-btn");
  assert(Boolean(manualRetryButton), "N25 tek katılımcı hata kartında yeniden dene seçeneği görünür");
  posts.length = 0;
  mrw.YM_MOCK_FAIL_SEATS = [];
  mrw.YM_MOCK_STREAM_429_REMAINING = 2;
  mrw.YM_MOCK_RETRY_AFTER = 0.04;
  manualRetryButton.click();
  await sleep(150);
  assert(posts.filter(p => p.url.includes("/api/chat/stream")).length === 2 && mrd.querySelectorAll("#messagesContainer #modelQueueWarning").length === 1 && !mrd.querySelector("#messagesContainer [data-inline-error-box]"), "N26 manuel yeniden denemede de bir kez bekler ve yalnızca sade kuyruk uyarısı bırakır");
  manualRetryDom.window.close();

  // Tek başarılı uzman yanıtı, ne moderatörün çelişki turunu ne de karar hakemini başlatır.
  const gateDom = makeDom({ queueDelay: 0 });
  await sleep(400);
  const gw = gateDom.window, gd = gw.document;
  addCustomSeat(gd, gw, "Birinci Özel", "Uzman A");
  addCustomSeat(gd, gw, "İkinci Özel", "Uzman B");
  for (const seat of ["A", "B", "C", "D"]) {
    const toggle = gd.querySelector(`[data-seat-toggle="${seat}"]`);
    toggle.checked = false;
    toggle.dispatchEvent(new gw.Event("change", { bubbles: true }));
  }
  gw.YM_MOCK_FAIL_SEATS = ["H"];
  posts.length = 0;
  gd.getElementById("questionInput").value = "Tek yanıtla fazları çalıştırma.";
  gd.getElementById("questionForm").dispatchEvent(new gw.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(350);
  const gateStreams = posts.filter(p => p.url.includes("/api/chat/stream"));
  assert(gw.countRespondingExperts() === 1, "N18 yanıt sayısı yalnızca başarıyla dönen iki farklı uzmanı sayar");
  assert(gateStreams.filter(p => p.body.cognitive_character_id === "moderator").length === 1 && !gateStreams.some(p => p.body.cognitive_character_id === "karar_hakemi"), "N19 bir uzman yanıt verince moderatör çelişki/hakem fazları çalışmaz");
  gateDom.window.close();

  // ── Takip önerileri soru/masa bağlamına göre değişir; inanç sorusuna yatırım önerisi yok ──
  const followDom = makeDom({ queueDelay: 0 });
  await sleep(400);
  const fw = followDom.window, fd = fw.document;
  fd.querySelector('[data-table-id="fikir"]').click();
  const faithOptions = fw.renderQuickFollowups("İnsanlığın ilk nesli ve kardeş evliliği hakkında ne düşünüyorsunuz?");
  assert(faithOptions.length === 2 && faithOptions.every(x => !/yatırım|faiz|bütçe|kredi/i.test(x.label + " " + x.text)), "N20 felsefi/dini soruda yatırım önerileri saklanır");
  fd.querySelector('[data-table-id="kariyer"]').click();
  const careerOptions = fw.renderQuickFollowups("İşimden ayrılmalı mıyım?");
  assert(careerOptions.some(x => x.label.includes("İlk küçük adım")) && !fd.getElementById("quickFollowupSuggestions").textContent.includes("yatırım"), "N21 takip önerileri seçilen masaya ve soruya uyarlanır");
  followDom.window.close();

  // /api/chat kullanan küçük model çağrıları da aynı tek-sıra kuyruğunu paylaşır.
  const quickQueueDom = makeDom({ queueDelay: 35 });
  await sleep(400);
  const qjw = quickQueueDom.window;
  posts.length = 0;
  await qjw.runBlindJury("Kısa bir karşılaştırma sorusu.", "");
  const quickTimes = qjw.YM_QUICK_CALL_START_TIMES;
  assert(quickTimes.length >= 2 && quickTimes.slice(1).every((t, i) => t - quickTimes[i] >= 25), "N22 hızlı sohbet çağrıları da aynı sırayla ve aralıklı kuyruğu kullanır");
  quickQueueDom.window.close();

  // ── 9) GEÇMİŞ SEKMESİ DÜRÜST KOPYA ──
  d.querySelector('.nav-tab[data-tab="history"]').click();
  await sleep(50);
  const histText = d.getElementById("view-history").textContent;
  assert(histText.includes("yalnızca bu tarayıcıda saklanır"), "47 geçmiş: sekme başlığı arşiv gerçeğini söylüyor");

  // ── Faz 1 düzeltmeleri (canlı kalite denetimi bulguları) ──
  posts.length = 0;
  d.getElementById("refreshVerdictBtn").click();
  await sleep(120);
  const judgePost = [...posts].reverse().find(p => p.url.includes("/api/chat/stream") && p.body && p.body.cognitive_character_id === "karar_hakemi");
  assert(judgePost && judgePost.body.max_tokens === 2048, "48 Faz1: hakem token sınırı 2048 (yarım cümle kesilmesi giderildi)");
  const expertPrompt = w.getExpertSystemPrompt({ id: "test_koltuk", name: "Test", role: "Rol" });
  assert(expertPrompt.includes("KANIT KURALI (Faz 1)") && expertPrompt.includes("DİL KURALI (Faz 1)"), "49 Faz1: tüm koltuklara kanıt + sade dil kuralı ekli");

  // ── Faz 2 — Soru derinliği (bağlam seçicileri + tek netleştirme) ──
  const qInp = d.getElementById("questionInput");
  const f2box = d.getElementById("questionContextBox");
  if (d.getElementById("expertsPanel").classList.contains("hidden")) d.getElementById("toggleExpertsBtn").click();

  qInp.value = "3 milyon TL birikimim var, faizler yükselirken ev mi almalıyım?";
  qInp.dispatchEvent(new w.Event("input", { bubbles: true }));
  assert(!f2box.classList.contains("hidden"), "F2-1 bağlam: finans sorusunda seçiciler görünür");
  assert([...d.querySelectorAll("#contextChips .ctx-chip")].some(c => c.getAttribute("data-ctx") === "risk"), "F2-2 risk seçicisi var");
  assert(d.getElementById("clarifyBox").classList.contains("hidden"), "F2-3 uzun sorda netleştirme sorusu gizli");

  const pickChip = (key, val) => [...d.querySelectorAll("#contextChips .ctx-chip")].find(c => c.getAttribute("data-ctx") === key && (val == null || c.getAttribute("data-val") === val));
  pickChip("risk", "Kaybı neredeyse hiç göze alamam").click();
  const ctxTxt = w.buildQuestionContext();
  assert(ctxTxt.includes("KULLANICI BAĞLAMI") && ctxTxt.includes("Kaybı neredeyse hiç göze alamam"), "F2-4 seçim bağlam bloğuna giriyor");
  pickChip("risk", "Kaybı neredeyse hiç göze alamam").click();
  assert(w.buildQuestionContext() === "", "F2-5 seçim kaldırılınca bağlam boş");

  qInp.value = "Acelem var, hemen karar versem";
  qInp.dispatchEvent(new w.Event("input", { bubbles: true }));
  assert(!d.getElementById("clarifyBox").classList.contains("hidden"), "F2-6 kısa soruda tek netleştirme görünür");
  d.querySelector("#clarifyChips [data-clarify]").click();
  assert(d.getElementById("clarifyBox").classList.contains("hidden"), "F2-7 cevaptan sonra netleştirme kaybolur");
  assert([...d.querySelectorAll("#contextChips .ctx-chip.ctx-on")].some(c => c.getAttribute("data-ctx") === "time"), "F2-8 cevap zaman seçicisine işlendi");
  const timeOn = pickChip("time", null);
  if (timeOn) timeOn.click();
  qInp.value = "";
  qInp.dispatchEvent(new w.Event("input", { bubbles: true }));
  assert(f2box.classList.contains("hidden"), "F2-9 soru temizlenince kutu gizlenir");

  // F2-10/11: seçili bağlamla gerçek tartışma → prompta giriyor mu?
  qInp.value = "İş değişikliği yapmalı mıyım, acele karar vermeliyim?";
  qInp.dispatchEvent(new w.Event("input", { bubbles: true }));
  const tChip = pickChip("time", null);
  assert(!!tChip, "F2-10 zaman seçicisi görünür");
  tChip.click();
  posts.length = 0;
  d.getElementById("questionForm").dispatchEvent(new w.Event("submit", { cancelable: true, bubbles: true }));
  await sleep(1600);
  const ctxInPrompt = posts.some(p => p.url.includes("/api/chat/stream") && JSON.stringify(p.body.messages || []).includes("KULLANICI BAĞLAMI"));
  assert(ctxInPrompt, "F2-11 bağlam gerçekten model promptuna girdi");
  const tOn = pickChip("time", null);
  if (tOn) tOn.click();
  qInp.value = "";
  qInp.dispatchEvent(new w.Event("input", { bubbles: true }));

  // ── Faz 3 — Müdahale: ek bilgi kanalı, itiraz, etki günlüğü ──
  const f3box = d.getElementById("followUpBox");
  assert(!f3box.classList.contains("hidden"), "F3-1 müdahale çubuğu tartışmada görünür");

  d.getElementById("evidenceToggleBtn").click();
  assert(!d.getElementById("evidencePanel").classList.contains("hidden"), "F3-2 ek bilgi paneli açılıyor");
  d.getElementById("evidenceInput").value = "Bankamın teklifi: 60 ay %2.9 faiz, aylık taksit 28.000 TL.";
  d.getElementById("saveEvidenceBtn").click();
  const evBlock = w.buildEvidenceBlock();
  assert(evBlock.includes("KULLANICI EK BİLGİSİ") && evBlock.includes("28.000"), "F3-3 ek bilgi prompt bloğuna giriyor");
  assert(d.getElementById("interventionCount").textContent === "1", "F3-4 etki günlüğü 1 kayıt gösteriyor");
  assert(!d.getElementById("interventionLog").classList.contains("hidden"), "F3-4b günlüğü kutusu açıldı");

  posts.length = 0;
  d.getElementById("followUpInput").value = "Faizler düşerse bu teklif geçersiz olur, erken kapama cezası da var.";
  d.getElementById("objectionBtn").click();
  assert(d.getElementById("interventionCount").textContent === "2", "F3-5 itiraz günlüğe 2. kayıt olarak düşüyor");
  await sleep(2600);
  const f3msgs = JSON.stringify(posts.filter(p => p.url.includes("/api/chat/stream")).map(p => p.body.messages || []));
  assert(f3msgs.includes("RESMİ İTİRAZ"), "F3-6 itiraz çerçeveli olarak prompta girdi");
  assert(f3msgs.includes("KULLANICI EK BİLGİSİ"), "F3-7 itiraz turunda ek bilgi de promptta");
  assert(f3msgs.includes("MÜDAHALE SONRASI DEĞİŞİM"), "F3-8 hakem promptu müdahale sonrası değişim bölümü istiyor");
  const logText = d.getElementById("interventionLogList").textContent;
  assert(logText.includes("İtiraz") && logText.includes("sonrası:"), "F3-9 günlük tür + etki sayacı gösteriyor");
  d.querySelector("#evidenceList .evidence-remove").click();
  assert(w.buildEvidenceBlock() === "", "F3-10 ek bilgi kaldırılınca blok boşalır");

  // ── Faz 5 — Karar çıktısı: ilk adım şeridi, paylaşım, 48 saat hatırlatma ──
  // F5-1: hakem promptu iki yeni bölüm istiyor
  posts.length = 0;
  d.getElementById("refreshVerdictBtn").click();
  await sleep(1500);
  const f5judge = JSON.stringify(posts.filter(p => p.url.includes("/api/chat/stream")).map(p => p.body.messages || []));
  assert(f5judge.includes("Masadaki görüşme tutanağı"), "F5-1 hakem çağrısı yapıldı");
  assert(f5judge.includes("ÖNERİLEN İLK ADIM") && f5judge.includes("BAŞARI GÖSTERGESİ"), "F5-2 hakem promptu ilk adım + başarı göstergesi istiyor");

  // F5-3: 9 bölümlü metin → ilk adım/öneri şeridi vurgulu ayrışır
  const nine = ["ÖNE ÇIKAN ARGÜMANLAR", "UZLAŞILAN NOKTALAR", "GÖRÜŞ AYRILIKLARI", "DOĞRULANMAMIŞ İDDİALAR", "RİSKLER", "EKSİK BİLGİLER", "OLASI KARAR YOLLARI", "ÖNERİLEN İLK ADIM", "BAŞARI GÖSTERGESİ"]
    .map(t => `## ${t}\n- madde`).join("\n");
  const html9 = w.renderStructuredOutcome(nine);
  assert((html9.match(/<div class="outcome-sec/g) || []).length === 9, "F5-3 dokuz bölüm ayrıştı");
  assert(html9.includes("outcome-sec-key"), "F5-4 ilk adım/öneri şeridi vurgulu sınıfı aldı");

  // F5-5: paylaş butonu → sahiplik başlıklı paylaşım çağrısı
  posts.length = 0;
  d.getElementById("shareVerdictBtn").click();
  await sleep(120);
  const sharePosts = posts.filter(p => p.url.includes("/api/session/share"));
  assert(sharePosts.length === 1 && sharePosts[0].headers && sharePosts[0].headers["X-Owner-Token"], "F5-5 paylaşım çağrısı sahiplik anahtarıyla gitti");

  // F5-6: 48 saat önce kaydedilmiş karar → hatırlatma banner'ı çıkar
  w.localStorage.setItem("ym_decision_ses_48s_test", JSON.stringify({ at: Date.now() - 49 * 60 * 60 * 1000, q: "Ev mi kira mı kararım", done: false }));
  w.checkDecisionReminders();
  const rBanner = d.getElementById("reminderBanner");
  assert(!rBanner.classList.contains("hidden"), "F5-6 48 saat sonra hatırlatma görünür");
  assert(d.getElementById("reminderText").textContent.includes("Ev mi kira mı"), "F5-7 hatırlatma doğru kararın sorusunu gösteriyor");

  // F5-8: sonuç bildirimi → /api/neuro/outcome (kanıt) + banner kapanır
  posts.length = 0;
  d.querySelector("#reminderActions [data-rem=\"1\"]").click();
  await sleep(80);
  const outcomePosts = posts.filter(p => p.url.includes("/api/neuro/outcome"));
  assert(outcomePosts.length === 1 && outcomePosts[0].body && outcomePosts[0].body.outcome === 1, "F5-8 hatırlatma sonucu outcome uçuna gitti");
  assert(rBanner.classList.contains("hidden"), "F5-9 bildirim sonrası banner kapandı");

  // ── Faz 6 — keşif sayfası soru ön-doldurma ──
  assert(w.prefillQuestion("Ev mi kira mı, 3 milyon birikimim var?"), "F6-1 ön-doldurma çalıştı");
  assert(d.getElementById("questionInput").value.includes("3 milyon"), "F6-2 soru kutusu doldu");
  d.getElementById("questionInput").value = "";
  d.getElementById("questionInput").dispatchEvent(new w.Event("input", { bubbles: true }));

  // ── Faz 7 — iddia etiketleri + veri kontrol paneli ──
  assert(d.getElementById("claimLegend"), "F7-1 iddia etiketi açıklaması sayfada");
  posts.length = 0;
  d.getElementById("refreshVerdictBtn").click();
  await sleep(1500);
  const f7msgs = JSON.stringify(posts.filter(p => p.url.includes("/api/chat/stream")).map(p => p.body.messages || []));
  assert(f7msgs.includes("VARSAYIM") && f7msgs.includes("[KAYNAK]"), "F7-2 hakem promptu kaynak/yorum/varsayım etiketleri istiyor");

  w.confirm = () => true;
  posts.length = 0;
  d.querySelector(".nav-tab[data-tab=\"history\"]").click();
  d.getElementById("dataOverviewBtn").click();
  await sleep(100);
  const ovPosts = posts.filter(p => p.url.includes("/api/data/overview"));
  assert(ovPosts.length === 1, "F7-3 veri özeti çağrısı gitti");
  assert(!d.getElementById("dataOverviewBox").classList.contains("hidden"), "F7-4 veri özeti kutusu açıldı");
  posts.length = 0;
  d.getElementById("exportDataBtn").click();
  await sleep(100);
  assert(posts.some(p => p.url.includes("/api/data/export")), "F7-6 veri dışa aktarma çağrısı gitti");

  posts.length = 0;
  d.getElementById("deleteMyDataBtn").click();
  await sleep(120);
  const delPosts = posts.filter(p => p.url.includes("/api/data/my"));
  assert(delPosts.length === 1 && delPosts[0].headers && delPosts[0].headers["X-Owner-Token"], "F7-5 veri silme sahiplik anahtarıyla gitti");


  console.log(`\nSONUÇ: ${pass} YEŞİL / ${fail} KIRMIZI`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error("TEST ÇÖKTÜ:", e); process.exit(1); });
