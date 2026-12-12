# EF-soundboard

Aplikasi soundboard desktop Windows yang **ringan, offline, dan hemat CPU/RAM** untuk kebutuhan gaming dan voice chat (Discord, Valorant, Dota 2, CS2, dll.). Dibangun dengan **Python + PySide6 (QtWidgets) + sounddevice + soundfile + pynput**, tanpa Electron/Chromium dan tanpa database server.

---

## Fitur Utama

- **Ringan & Hemat Resource** (dioptimalkan untuk i7-6700HQ, RAM 16 GB, GTX 960M):
  - Arsitektur **event-driven** (tanpa CPU polling).
  - Stream audio otomatis berhenti saat idle (**~0% CPU saat tidak memutar suara**).
  - Suara pendek (≤ 3 detik) di-cache terbatas (maks. 8 MB) untuk respon instan; file audio panjang (> 3 detik) di-**stream langsung dari disk** tanpa memenuhi RAM.
  - Tidak menggunakan GPU / WebEngine / animasi berat.
- **Audio Playback Lengkap**:
  - Mendukung **MP3, WAV, dan OGG** secara native (`libsndfile`, tanpa perlu FFmpeg eksternal).
  - **Polyphonic** (memutar beberapa suara bersamaan + soft limiter anti-clipping).
  - **Stop All**, **Stop Individual**, **Loop**, **Volume per suara (0–150%)**, dan **Master Volume + Mute**.
  - Resampling otomatis untuk campuran file 44.1 kHz & 48 kHz.
- **Global Hotkey**:
  - Tetap aktif saat aplikasi berada di background / sedang bermain game.
  - Mendukung `F1–F12`, `Ctrl + tombol`, `Alt + tombol`, `Ctrl + Shift + tombol`, `Numpad`, dll.
  - Deteksi konflik hotkey otomatis & halaman manajemen hotkey khusus.
- **Auto Connect VoiceMeeter Banana**:
  - Otomatis memeriksa apakah VoiceMeeter Banana sudah berjalan saat aplikasi dibuka; jika belum, langsung menjalankannya sekali (tidak pernah membuka instance ganda).
  - Deteksi lokasi executable secara dinamis (Registry Windows, Program Files, PATH) + opsi memilih file executable VoiceMeeter secara manual di halaman **Settings**.
  - Indikator status koneksi real-time (**Connected**, **Connecting**, **Disconnected**) beserta tombol **Connect**, **Reconnect**, dan **Disconnect**, serta deteksi otomatis bila VoiceMeeter tiba-tiba ditutup.
  - Tetap berjalan normal menggunakan headset/speaker biasa jika VoiceMeeter tidak terinstal, dan **tidak pernah mengubah perangkat audio default Windows secara otomatis**.
- **Minimize to System Tray & Single-Instance**:
  - Tombol Minimize (`_`) dan Close (`X`) menyembunyikan aplikasi ke Windows System Tray saat opsi *Minimize to Tray* aktif.
  - Menu tray: **Show EF-soundboard**, **Stop All Sounds**, **Connect VoiceMeeter**, dan **Exit** (keluar sepenuhnya).
  - Klik dua kali ikon tray (atau menjalankan ulang EXE) langsung menampilkan jendela yang sama tanpa membuat instance baru.
- **Halaman Settings & Start with Windows**:
  - Opsi *Auto Connect VoiceMeeter on Startup*, *Minimize to Tray*, *Start with Windows* (opsional, HKCU Run), pemilihan *Audio Output Device*, serta lokasi manual executable VoiceMeeter tersimpan otomatis di `data/config.json`.
- **Konfigurasi JSON + Backup/Restore**:
  - Seluruh pengaturan disimpan di `data/config.json` dan file suara disalin rapi ke `data/sounds/`.
  - Tersedia fitur **Backup Lengkap (.zip)**, **Backup Config (.json)**, dan **Restore**.

---

## Struktur Folder

```text
c:\Project mandiri\
├── main.py                     # Entry point aplikasi
├── requirements.txt            # Daftar library Python
├── build.bat                   # Script build Windows EXE (PyInstaller)
├── ef_soundboard.spec          # Konfigurasi PyInstaller ringan (tanpa WebEngine)
├── README.md                   # Dokumentasi & panduan setup audio
├── assets/
│   ├── icon.ico                # Ikon aplikasi Windows
│   ├── icon.png
│   └── samples/                # 4 suara sampel bawaan (WAV & OGG)
├── data/
│   ├── config.json             # Konfigurasi tersimpan otomatis
│   └── sounds/                 # Folder lokal penyimpanan audio soundboard
├── src/
│   ├── paths.py                # Path helper (dev & PyInstaller EXE)
│   ├── models.py               # Model data JSON
│   ├── config_manager.py       # Simpan/muat JSON & backup/restore ZIP/JSON
│   ├── audio_devices.py        # Enumerasi perangkat & deteksi VB-CABLE/VoiceMeeter
│   ├── audio_engine.py         # Mesin audio polyphonic + streaming hemat RAM/CPU
│   ├── hotkey_manager.py       # Global hotkey event-driven (pynput)
│   └── ui/
│       ├── theme.py            # Dark mode QSS (tanpa animasi berat)
│       ├── main_window.py      # Dashboard utama + sidebar + status bar
│       ├── sound_card.py       # Tombol grid soundboard
│       ├── dialogs.py          # Dialog tambah/edit suara, kategori & rekam hotkey
│       ├── hotkeys_view.py     # Halaman pengaturan hotkey global
│       └── audio_setup_view.py # Pemilihan output, status VB-CABLE/VoiceMeeter & panduan
└── tests/
    └── test_soundboard.py      # Pengujian otomatis & benchmark CPU/RAM
```

---

## 1. Cara Menjalankan Aplikasi

### Opsi A — Langsung Menjalankan EXE (Tanpa Python / IDE)
Buka folder `dist\` dan klik ganda:
```text
dist\EF-soundboard.exe
```

### Opsi B — Menjalankan dari Source Code Python
Pastikan **Python 3.11+** (atau versi terbaru yang kompatibel) telah terpasang, lalu jalankan di PowerShell / CMD:
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

---

## 2. Alur Routing Audio Minimalis (VoiceMeeter Banana — Tanpa VB-CABLE)

Cukup menggunakan **VoiceMeeter Banana** saja (tidak wajib memasang VB-CABLE tambahan) agar suara mikrofon asli dan soundboard masuk bersamaan ke Discord atau game voice chat:

```text
EF-soundboard Audio
          ↓
Voicemeeter Input (atau Voicemeeter AUX Input)
          ↓
  VoiceMeeter Banana  ◄──── Mikrofon Asli Anda
     ├── Bus A1 ──────────► Headset / Speaker Anda (Monitor)
     └── Bus B1 ──────────► Voicemeeter Out B1 (Virtual Mic)
                                      ↓
                           Discord / Game Voice Chat
```

> **Catatan:** Jika VoiceMeeter tidak terpasang, cukup pilih headset/speaker biasa di menu **Audio & Setup** — EF-soundboard tetap dapat digunakan normal secara lokal. EF-soundboard **tidak pernah mengubah perangkat audio default Windows secara otomatis**.

---

## 3. Cara Mengatur VoiceMeeter Banana (Tanpa Wajib VB-CABLE)

1. Unduh & pasang **VoiceMeeter Banana** dari situs resmi `https://vb-audio.com/Voicemeeter/banana.htm`, lalu **Restart Windows**.
2. Buka **VoiceMeeter Banana** dan atur:
   - **HARDWARE OUT (kanan atas) → A1**: pilih headset atau speaker utama Anda dengan mode **`MME:`** (penting: hindari `WDM:` jika headset yang sama dipakai sebagai Default Output Windows, karena mode WDM dapat mengunci audio desktop/YouTube).
   - **HARDWARE INPUT 1 (Mikrofon Asli Anda)**:
     - Pilih mikrofon fisik Anda (disarankan **`MME:`**).
     - Aktifkan **B1** (mengirim suara mic ke Discord/game), **matikan A1** agar tidak echo.
   - **VIRTUAL INPUT (`Voicemeeter VAIO` untuk `Voicemeeter Input`, atau `Voicemeeter AUX` untuk `Voicemeeter AUX Input`)**:
     - Aktifkan **A1** (agar Anda mendengar soundboard di headset) DAN **B1** (agar teman di Discord/game mendengar soundboard bersamaan dengan suara mikrofon Anda).
3. Buka **EF-soundboard → menu Audio & VoiceMeeter**:
   - Pilih **Output Soundboard**: **`Voicemeeter Input (VB-Audio Voicemeeter VAIO)`** (atau klik tombol **Pilih VoiceMeeter Input**).
   - Pilih **Input / Mikrofon**: pilih mikrofon fisik Anda sebagai referensi.
   - Klik **▶ Test Output** untuk memastikan meter suara di VoiceMeeter Banana bergerak.
   - *(Opsional)* Anda juga dapat mengklik tombol **Terapkan Routing ke VoiceMeeter Banana** di aplikasi untuk menerapkan pengaturan A1/B1 di atas secara otomatis (tanpa mengubah default audio Windows).

*(Catatan: VB-CABLE tetap didukung secara opsional jika Anda memang sudah memasangnya dan ingin memilih `CABLE Input` secara manual.)*

---

## 4. Cara Mengatur Discord (dan Game Voice Chat)

1. Buka **Discord → User Settings (ikon gir) → Voice & Video**.
2. **Input Device**: pilih **`Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)`** *(pada versi VoiceMeeter lama bernama `VoiceMeeter Output (VB-Audio VoiceMeeter VAIO)`)* — ini adalah output gabungan Bus **B1** (Mikrofon Asli + Soundboard).
3. **Output Device**: pilih headset/speaker utama Anda.
4. **Input Sensitivity & Voice Processing** (penting agar suara soundboard tidak terpotong):
   - Matikan *Automatically determine input sensitivity* dan geser slider ke kiri (sekitar `-60 dB` s/d `-70 dB`) jika suara soundboard pelan terpotong.
   - Jika musik/SFX terdengar teredam oleh filter suara, matikan **Noise Suppression (Krisp)** atau ubah ke *None/Standard*.
5. **Di Game Voice Chat** (Valorant, CS2, Apex, dll.):
   - Masuk ke pengaturan Audio / Voice Chat game → ubah **Input / Microphone Device** ke **`Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)`**.
6. Uji dengan fitur **Let's Check (Mic Test)** di Discord: bicara sambil menekan tombol soundboard — keduanya terdengar bersamaan.

---

## 6. Cara Menambahkan Sound

- **Cara 1 (Tombol)**: Klik **`+ Tambah Suara`** di bar atas → pilih file `.mp3`, `.wav`, atau `.ogg` → isi Nama, Kategori, Hotkey (opsional), Volume, dan Loop → klik **Simpan**.
- **Cara 2 (Drag & Drop)**: Tarik satu atau beberapa file `.mp3` / `.wav` / `.ogg` dari File Explorer langsung ke jendela **EF-soundboard**.
- File audio otomatis disalin ke folder lokal `data/sounds/` sehingga aman meski file aslinya dipindahkan atau dihapus.
- Untuk **Edit / Ganti Nama / Ubah Kategori / Hapus**, klik ikon **`⋮`** pada kartu suara atau klik kanan kartu tersebut.

---

## 7. Cara Menggunakan Hotkey

1. Buka menu **⌨ Pengaturan Hotkey** di sidebar (atau saat Edit/Tambah suara).
2. Klik **Ubah** → klik **Rekam Hotkey** → tekan tombol yang diinginkan (mis. `F1`, `F2`, `F3`, `F4`, `Ctrl+1`, `Ctrl+Shift+A`, `Alt+Numpad1`).
3. Tekan `Esc` untuk membatalkan perekaman, atau klik **Hapus** untuk mengosongkan hotkey.
4. Anda juga dapat mengatur **Hotkey Global Stop All** (default: `Ctrl+Shift+S`) untuk menghentikan seluruh suara secara instan saat bermain game.
5. Jika suatu suara sedang dalam mode **Loop**, menekan hotkey suara tersebut lagi akan langsung menghentikannya.

> **Catatan Game Elevated:** Jika sebuah game dijalankan sebagai *Administrator*, jalankan juga `EF-soundboard.exe` dengan *Run as Administrator* agar Windows mengizinkan global hotkey terbaca di dalam game tersebut.

---

## 8. Cara Membuat File EXE

Jalankan script `build.bat` (klik ganda di Explorer atau jalankan via terminal):

```cmd
build.bat
```

Script ini akan:
1. Menggunakan/membuat virtual environment `.venv`.
2. Memanggil PyInstaller dengan konfigurasi `ef_soundboard.spec` (otomatis mengecualikan modul berat seperti QtWebEngine/Chromium dan menyertakan DLL PortAudio, libsndfile, ikon, serta sampel audio).
3. Menghasilkan executable mandiri di:
   ```text
   dist\EF-soundboard.exe
   ```

---

## 9. Pengujian & Verifikasi

Untuk menjalankan seluruh unit test, pengujian playback audio polyphonic, hotkey, backup/restore, dan benchmark CPU/RAM:

```powershell
.\.venv\Scripts\python.exe -m unittest tests\test_soundboard.py -v
```
