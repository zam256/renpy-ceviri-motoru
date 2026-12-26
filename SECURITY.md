# Güvenlik Politikası

Bu belge, **Ren'Py TR Studio** uygulamasının güvenlik mimarisini, bilinen güven sınırlarını ve güvenlik açığı bildirim sürecini açıklar.

## Güvenlik Mimarisi ve Uygulanan Korumalar

- **Kısıtlı `.rpa` ve `.rpyc` ayrıştırma:**
  - `.rpa` dizinleri `pickle.loads` yerine yalnız `codecs.encode` / `_codecs.encode` çağrılarına izin veren `_RestrictedRpaUnpickler` ile okunur; ofset/uzunluk sınırları ve 128 MB açılmış veri limiti uygulanır.
  - `.rpyc` dosyaları sıkı beyaz liste (`_ALLOWED_GLOBALS`) ve tehlikeli modül kara listesi (`os`, `subprocess`, `builtins`, `ctypes`, `socket` vb.) uygulayan `_StubUnpickler` ile yüklenir; `__...__` durum anahtarları filtrelenir ve 128 MB açılmış veri limiti uygulanır.
- **Yol geçişi (Path Traversal) korumaları:**
  - `RpaArchive.extract_matching`, `apply_patch`, `export_zip`, `uninstall_patch` ve `fonts._read_font_bytes_from_game` işlemlerinde `..`, mutlak yollar, NUL baytları, sürücü önekleri ve sembolik bağ kaçışları `Path.is_relative_to()` ile engellenir.
  - `uninstall_patch` yalnızca `game/tl/turkish/` içindeki veya `game/zz_renpy_tr_patch.rpy(c)` yardımcı dosyalarını siler; değiştirilmiş manifest kayıtları dış dizinlerdeki dosyaları silemez.
- **Yerel Web arayüzü ve API korumaları:**
  - DNS rebinding koruması için `Host` başlığı `127.0.0.1`, `localhost` ve `::1` ile sınırlandırılır.
  - CSRF koruması için `/api/*` isteklerinde `Sec-Fetch-Site: cross-site` ve loopback dışı `Origin` başlıkları reddedilir (`403`).
  - `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` ve kök HTML sayfasında `Content-Security-Policy` başlıkları gönderilir.
  - Dinamik oyun verileri arayüzde HTML-escape edilir ve renk değerleri hex formatıyla doğrulanır.
- **Kimlik bilgileri ve yerel depolama:**
  - `GET /api/settings` ve `PUT /api/settings` uç noktaları kayıtlı API anahtarlarını düz metin olarak geri döndürmez (`api_key: ""`, `api_key_set: true/false`).
  - SQLite veritabanı dosyası (`data/renpy_tr.db`) ve varsayılan `data/` dizini mümkün olduğunda `0600` / `0700` izinleriyle sınırlandırılır.
  - Ollama ve OpenAI-uyumlu uç nokta URL'leri yalnız `http`/`https` şemalarını kabul eder; Ollama model adları karakter deseniyle doğrulanır.
- **`.rpy` çıktı enjeksiyonu koruması:**
  - `serialize_tl_file` dil adı, çeviri kimliği, konum yorumları ve satır eklerinde satır sonu karakterlerini temizler.

## Güven Sınırı Uyarısı

- `extract` (varsayılan `native_shadow` modu) ve `lint` komutları, Ren'Py'nin kendi çeviri ve doğrulama araçlarını çalıştırmak için hedef oyun klasöründeki Linux `.sh` başlatıcısını yürütür.
- **Güvenmediğiniz veya kaynağı belirsiz bir oyun klasörünü** işlerken `.sh` dosyasının çalıştırılmasını önlemek için CLI'da `--no-native-exec` seçeneğini kullanın:
  ```bash
  ./renpy-ceviri extract "/oyun/klasoru" --no-native-exec
  ```
  Bu mod tamamen salt-Python AST ayrıştırıcısını kullanır ve oyun ikililerini çalıştırmaz.
- Web arayüzü (`./renpy-ceviri web`) yerel kullanım için tasarlanmıştır; loopback dışı ağ arayüzlerine açılmamalıdır.

## Güvenlik Açığı Bildirimi

Bir güvenlik açığı tespit ederseniz, lütfen herkese açık bir issue açmadan önce deponun GitHub **Security Advisories** bölümü üzerinden özel olarak bildirin:
https://github.com/zam256/renpy-ceviri-motoru/security/advisories/new
