# Ren'Py TR Studio — Türkçe Çeviri Motoru

Ren'Py (7.x / 8.x) tabanlı görsel romanları salt-okunur analiz eden, diyalog ve arayüz metinlerini çıkaran, yerel veya bulut çeviri motorlarıyla Türkçeye çeviren, etiket/değişken/font doğrulaması (QA) yapan ve güvenli yama olarak uygulayan masaüstü uygulaması (Tkinter), CLI ve isteğe bağlı yerel Web arayüzüdür.

## Özellikler

- **Hibrit metin çıkarma:** RPA-2.0/3.0/3.2 arşivleri, derlenmiş `.rpyc` (Python 2 ve 3) dosyaları, `*_ren.py` modülleri, SL2 ekran metinleri ve `tl/english` köprüsü desteği.
- **Çoklu çeviri motorları:**
  - **Lokal GPU/CPU NMT (`local_nmt`):** CTranslate2 ile çevrimdışı `opus-en-tr`, `nllb-600m` ve `nllb-1.3b`.
  - **Google Translate (`google`):** Ek kurulum veya API anahtarı gerektirmeyen yedekli uç nokta desteği.
  - **Ollama (`ollama`):** Yerel LLM modelleriyle (`qwen2.5:7b`, `gemma3:4b`, `translategemma:4b`) bağlama duyarlı çeviri.
  - **OpenAI uyumlu API'ler:** Gemini, Groq, OpenRouter veya özel yerel sunucular.
- **Güvenlik ve QA:** `[var]`, `{tag}`, `%s` ve `strftime` koruma/doğrulama, çevrimdışı `.rpy` sözdizimi kontrolü ve tek komutla geri alınabilir güvenli yama.
- **Türkçe font entegrasyonu:** Eksik glif tespiti ve otomatik Türkçe destekli font eşleme (`DejaVu Sans`, `Noto Sans` vb. veya özel `.ttf`/`.otf`).
- **Üç arayüz:** Yerel Tkinter masaüstü arayüzü (KDE Plasma Breeze uyumlu), CLI ve yerel FastAPI Web arayüzü.

## Hazır Kurulum / İndirme (Windows, macOS, Linux)

Derlenmiş hazır paketleri [GitHub Releases](https://github.com/zam256/renpy-ceviri-motoru/releases) sayfasından indirebilirsiniz (`SHA256SUMS.txt` dahil):

- **Windows (`RenPy-TR-Studio-windows-x64.zip`):** Arşivi çıkarın; masaüstü arayüzü için `RenPy-TR-Studio.exe`, CLI / Web arayüzü için `renpy-ceviri.exe` dosyasını çalıştırın.
- **macOS (`RenPy-TR-Studio-macos-*.zip`):** Arşivi çıkarıp `RenPy-TR-Studio.app` uygulamasını **Uygulamalar** klasörüne taşıyın. İlk açılışta imzasız uygulama uyarısı görürseniz uygulamaya sağ tıklayıp **Aç** seçeneğini kullanın.
- **Linux (`RenPy-TR-Studio-linux-x64.tar.gz`):** Arşivi çıkarın ve `./RenPy-TR-Studio/RenPy-TR-Studio` dosyasını çalıştırın.

> Paketlenmiş sürümde veritabanı ve yerel modeller platformun standart kullanıcı veri klasöründe saklanır (`%LOCALAPPDATA%\RenPyTRStudio`, `~/Library/Application Support/RenPyTRStudio`, `~/.local/share/renpy-tr-studio`). İsterseniz `RENPY_TR_DATA_DIR` ortam değişkeniyle özel klasör belirleyebilirsiniz.

## Kurulum (Kaynak Koddan)

```bash
git clone https://github.com/zam256/renpy-ceviri-motoru.git
cd renpy-ceviri-motoru
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
chmod +x renpy-ceviri Baslat-Renpy-Ceviri.sh
```

> `uv` yoksa standart Python ile de kurabilirsiniz:
> - **Linux / macOS:** `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`
> - **Windows (PowerShell):** `py -3 -m venv .venv; .venv\Scripts\pip install -e ".[dev]"; .venv\Scripts\renpy-ceviri`

Linux sistemlerde masaüstü arayüzü için `python3-tk` (ve Türkçe yedek font için `fonts-dejavu-core` / `ttf-dejavu`) kurulu olmalıdır.

## Kullanım

### Masaüstü Uygulaması (Varsayılan)

```bash
./renpy-ceviri
# veya
./Baslat-Renpy-Ceviri.sh
```

### Komut Satırı (CLI)

```bash
# 1. Oyunu salt-okunur analiz et
./renpy-ceviri inspect "/oyun/klasoru"

# 2. Metinleri çıkar (orijinal oyun dosyalarına dokunmaz)
./renpy-ceviri extract "/oyun/klasoru"

# Güvenilmeyen oyunlarda .sh başlatıcısını çalıştırmadan salt-Python AST ile çıkar:
./renpy-ceviri extract "/oyun/klasoru" --no-native-exec

# 3. Çeviri başlat (duraklatılabilir/devam edebilir)
./renpy-ceviri translate "/oyun/klasoru" --engine google --workers 6
# veya yerel NMT ile:
./renpy-ceviri download-nmt opus-en-tr
./renpy-ceviri translate "/oyun/klasoru" --engine local_nmt --model opus-en-tr

# 4. Etiket/değişken/font QA kontrolü ve otomatik onarım
./renpy-ceviri qa "/oyun/klasoru" --fix

# 5. Güvenli Türkçe yamayı uygula (varsayılan Türkçe + Alt+L dil geçişi)
./renpy-ceviri apply "/oyun/klasoru"

# 6. İsteğe bağlı: Canlı eksik yakalama (oyun içi Alt+Shift+C) ve içe aktarma
./renpy-ceviri apply "/oyun/klasoru" --live-capture
./renpy-ceviri import-captured "/oyun/klasoru" --clear

# 7. Ren'Py lint ile doğrula veya paylaşılabilir ZIP yama üret
./renpy-ceviri lint "/oyun/klasoru"
./renpy-ceviri export-zip "/oyun/klasoru"

# Yamayı tek komutla kaldır
./renpy-ceviri uninstall "/oyun/klasoru"
```

### Yerel Web Arayüzü (İsteğe Bağlı)

```bash
./renpy-ceviri web
```

Tarayıcıda `http://127.0.0.1:8765` adresinde açılır (`--host`, `--port`, `--no-browser` seçeneklerini destekler).

## Güvenlik

Kısıtlı `.rpa`/`.rpyc` ayrıştırma, yol geçişi (path traversal) korumaları, yerel web sunucusu Host/Origin/CSRF/CSP doğrulamaları, API anahtarı maskeleme ve güven sınırı ayrıntıları için [SECURITY.md](SECURITY.md) dosyasına bakın.

## Testler

```bash
.venv/bin/pytest -v
```

Ekransız (headless) Linux ortamlarında Tkinter GUI testlerini de çalıştırmak için:

```bash
xvfb-run -a .venv/bin/pytest -v
```

## Lisans

Bu proje [MIT Lisansı](LICENSE) ile lisanslanmıştır.
