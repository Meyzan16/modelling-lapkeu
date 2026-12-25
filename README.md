# Telaah Bank

Terminal analisis investasi berbasis data terbuka, dengan empat agen:

- **Laporan keuangan**: ringkasan, bedah bank, valuasi, model analis, dan aliran asing untuk BBCA, BBRI, BMRI, BBNI, BBTN.
- **Ekonomi**: BI-Rate, bunga The Fed, inflasi, kurva SBN dan Treasury AS, rupiah, dan dolar.
- **Diversifikasi**: dampak variabel global (dolar, bunga The Fed, Treasury, BI-Rate, SBN, minyak, emas, saham AS, VIX) ke lima bank, kas, dan obligasi, serta proyeksi portofolio. Dana saham hanya untuk Himbara dan BCA.
- **Berita global**: berita dari 7 kanal RSS, dikelompokkan per tema dan dikaitkan dengan kas, saham, dan obligasi.

## Menjalankan

Klik dua kali `Jalankan.bat`. Browser terbuka di http://localhost:8765. Aplikasi hanya bisa dibuka dari komputer ini.

## Pembaruan otomatis

Selama aplikasi terbuka, data diperiksa sendiri. Tidak ada unggahan dan tidak ada persetujuan.

| Data | Sumber | Jadwal |
|---|---|---|
| Harga saham, kurs, yield, komoditas | Yahoo Finance (saham BEI tertunda 10 menit) | 30 detik |
| BI-Rate, JISDOR, inflasi | Bank Indonesia | 6 jam |
| Kurva SBN | PHEI | 6 jam |
| Bunga The Fed, inflasi AS, kurva Treasury | New York Fed, BLS, Departemen Keuangan AS | 6 jam |
| Berita | RSS The Fed, BBC, The Guardian, CNBC Indonesia, CNN Indonesia, Antara | 10 menit |
| Analisis berita | Agen AI | 12 jam |
| Laba 12 bulan, neraca, konsensus analis | Yahoo Finance | harian |
| Laporan resmi BCA, BRI, Mandiri | PDF di situs bank, dibaca kode tanpa AI | harian |
| Riset manajemen, serta rasio BNI dan BTN | Agen AI | 30 hari, atau saat laporan baru terbit |
| Aliran asing | Agen AI | mingguan |

Laporan ditolak bila rasio di luar kisaran wajar, berubah lebih dari dua kali lipat dari tahun lalu, atau labanya tidak cocok dengan Yahoo.
Angka lama tetap dipakai dan alasannya muncul di menu Status data. Situs BNI dan BTN menolak akses otomatis, jadi laporan resminya tidak dibaca.

## Menyambungkan agen AI

Agen memakai API Claude (`claude-opus-5-6`), berbayar per pemakaian dan terpisah dari langganan claude.ai.
Model ini mensyaratkan retensi data 30 hari. Bila Claude menolak suatu permintaan, API otomatis mencoba model cadangan.

    ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart

Setelah login, agen berjalan sendiri sesuai jadwal di atas dan pemakaiannya ditagih. Untuk mematikannya, isi `AGEN_OTOMATIS=0` di `.env`.

## Menyambungkan Telegram

1. Di Telegram, buka @BotFather, kirim `/newbot`, dan ikuti langkahnya.
2. Salin `.env.example` menjadi `.env`, lalu isi `TELEGRAM_BOT_TOKEN`.
3. Kirim pesan "halo" ke bot Anda.
4. Jalankan `.venv\Scripts\python -m app.notify --chat-id`, lalu salin hasilnya ke `.env`.

## Menyambungkan Gmail

1. Aktifkan verifikasi dua langkah di akun Google.
2. Buat App Password di https://myaccount.google.com/apppasswords.
3. Isi `GMAIL_ADDRESS` dan `GMAIL_APP_PASSWORD` di `.env`.

## Cara kerja model

- **Skor kualitas (0–100)**: tujuh komponen berbobot, tanpa harga saham dan tanpa aliran asing. Ambang ada di `SCALES` di `app/model.py`.
- **Janji manajemen**: target dan visi dibandingkan dengan realisasi. "Melenceng" juga berlaku bila target hanya tercapai setelah dipangkas. Tidak mengubah skor secara otomatis; agen mempertimbangkannya di nilai manajemen.
- **Riwayat dan asumsi otomatis**: laporan tahunan 2021–2025 ada di `annual` pada `app/data/banks.json` dan bertambah sendiri tiap tahun buku. Pertumbuhan kredit awal = titik tengah antara rata-rata riwayat dan 7%. Biaya kredit jangka panjang = rata-rata pencadangan ÷ kredit. Porsi dividen = dividen ÷ laba tiga tahun terakhir. Tahun bertanda * di grafik adalah 12 bulan terakhir.
- **Arsip kuartal**: `quarters` di `app/data/banks.json` menyimpan 23 kuartal per bank sejak K1 2021, sebagai jumlah sejak Januari, lengkap dengan jenis sumber dan tautannya. Kuartal baru ditambahkan otomatis. Baris lama hanya dilengkapi, atau diganti oleh sumber yang lebih kuat (laporan resmi mengalahkan pemberitaan). Data yang belum punya sumber dibiarkan kosong.
- **Proyeksi**: kredit tumbuh, lalu margin, biaya kredit, dan efisiensi menentukan laba. Bila CAR turun ke bawah 17%, dividen dipangkas.
- **Nilai model**: metode residual income. Modal sekarang ditambah laba di atas biaya modal.
- **Nilai intrinsik**: nilai tengah dari tiga metode (residual income, dividen/DDM, dan PBV wajar). Kisarannya dari skenario pesimis sampai optimis. PER bank lain hanya pembanding.
- **Margin of safety**: (nilai intrinsik − harga) ÷ nilai intrinsik. "Di bawah kisaran" berarti harga lebih rendah dari perkiraan terendah.
- **Dampak global**: regresi mingguan 5 tahun, satu variabel setiap kali, terhadap lima bank, kas dolar, Treasury, dan EMB. Dampak aktual = gerak pasar yang benar-benar terjadi × kepekaan, dengan ketujuh variabel dihitung bersama agar tidak terhitung ganda; semuanya otomatis, tanpa geseran. Hubungan lemah (|t| < 2) diberi tanda ≈. Baris SBN berasal dari model: bank lewat biaya modal, obligasi lewat durasi. BI-Rate dan bunga The Fed hanya dijelaskan jalurnya karena jarang berubah. Lonjakan palsu di riwayat USD/IDR Yahoo dibuang lebih dulu.
- **Proyeksi portofolio**: 4.000 simulasi. Kas dan obligasi memakai yield hari ini. Saham bank memakai yield SBN + beta terukur × premi 5,5%, yaitu hasil yang wajar diminta, bukan ramalan. Kenaikan dolar bawaan adalah titik impas SBN dan Treasury. Gejolak SBN juga asumsi. Semuanya di `app/invest.py`.
- **Target laba dan ROI**: EPS, PE masa depan, dividen, dan hasil per tahun bila dibeli di harga sekarang. PER saat menjual: 80%, 100%, atau 115% dari PER sekarang untuk skenario pesimis, dasar, dan optimis. Pajak dan biaya transaksi belum dihitung.
- **Kisaran**: 3.000 simulasi, dengan peluang tahun krisis 8% per tahun.
- **Asumsi yang paling berpengaruh**: beta, premi risiko 5,5%, dan imbal hasil SBN. Semuanya ada di `app/data/banks.json`.

Rasio BCA, BRI, dan Mandiri berasal dari laporan resmi. Rasio BNI dan BTN berasal dari pemberitaan.
Ini alat bantu analisis, bukan rekomendasi investasi.

## Uji

    .venv\Scripts\python -m pip install pytest
    .venv\Scripts\python -m pytest

## Versi publik di Vercel
`index.py` menjalankan aplikasi yang sama dalam mode baca saja. Tombol pembaruan dan pengiriman pesan ditolak, dan agen AI tidak dijalankan. Data yang diperbarui di sana bersifat sementara: setiap server baru mulai lagi dari data di repositori ini.
