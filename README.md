# KosKu: Aplikasi Pengelola Kos

KosKu adalah aplikasi web sederhana untuk mengelola kos: kamar, penghuni, dan
pembayaran sewa bulanan. Pengelola bisa melihat siapa yang menunggak dan berapa bulan,
sedangkan penghuni bisa mengecek kartu sewanya sendiri.

Dibuat oleh **Mochamad Rezqa Ruhimat (241351038)** untuk tugas *Secure Containerized
Application* mata kuliah Cloud Computing.

## Fitur

| Fitur | Admin (pengelola) | Penghuni |
|---|:---:|:---:|
| Ringkasan dan tunggakan | seluruh kos | kartu sewa sendiri |
| Daftar kamar | lihat, tambah, ubah, hapus | lihat |
| Data penghuni | lihat, tambah, ubah, hapus | data sendiri |
| Pembayaran | lihat semua, catat, hapus | riwayat sendiri |
| Akun penghuni | buat, ganti password | ditolak (403) |
| Halaman admin (daftar akun dan role) | ya | ditolak (403) |

Aturan yang dijaga aplikasi:

- Satu kamar hanya untuk satu penghuni, dan kamar yang dihuni tidak bisa dihapus.
- Satu penghuni hanya bisa punya satu pembayaran per bulan. Jumlahnya otomatis mengikuti tagihan, dan beberapa bulan bisa dibayar sekaligus.
- Setiap bulan sewa disimpan sebagai tagihan. Kalau harga kamar diubah, tagihan bulan ini yang belum dibayar ikut berubah, sedangkan bulan lalu tetap.
- Untuk penghuni lama, pengelola memilih bulan mulai ditagih, jadi bulan sebelumnya tidak dianggap menunggak.
- Penghuni baru otomatis dibuatkan username dan password. Password-nya hanya ditampilkan sekali.
- Halaman data diperbarui sendiri setiap 5 detik selama tab-nya terbuka.
- Menghapus penghuni mengosongkan kamar dan mencabut akunnya. Riwayat bayar dan utangnya tetap tercatat.

## Teknologi

Python 3.14, Flask 3.1, SQLite, dan Docker (`python:3.14-alpine`).

## Cara menjalankan

Yang dibutuhkan hanya Docker Desktop. Semua perintah dijalankan dari folder ini.

**1. Siapkan file `.env`**

```powershell
Copy-Item .env.example .env
```

Buka `.env`, lalu ganti ketiga nilainya (minimal 8 karakter). `SECRET_KEY` bisa dibuat dengan:

```powershell
docker run --rm python:3.14-alpine python -c "import secrets; print(secrets.token_hex(32))"
```

**2. Build image**

```powershell
docker build -t kosku .
```

**3. Jalankan container**

```powershell
docker run -d --name kosku -p 127.0.0.1:5001:5000 --env-file .env -v kosku-data:/app/data --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges kosku
```

- `-p 127.0.0.1:5001:5000` membuka aplikasi hanya untuk komputer ini. Port 5001 dipakai karena 5000 sering sudah dipakai Windows.
- `--env-file .env` mengirim secret saat container dijalankan, jadi tidak tersimpan di image.
- `-v kosku-data:/app/data` menyimpan database di Docker volume, jadi data tetap ada walau container dihapus.
- `--read-only --tmpfs /tmp` membuat isi container hanya bisa dibaca, kecuali folder database dan folder sementara `/tmp`.
- `--cap-drop ALL --security-opt no-new-privileges` mencabut hak khusus Linux dan melarang program menambah haknya.

**4. Buka http://localhost:5001**

| Username | Role | Password |
|---|---|---|
| `admin` | admin | nilai `ADMIN_PASSWORD` di `.env` |
| `budi` | penghuni | nilai `PENGHUNI_PASSWORD` di `.env` |

Akun penghuni lain dibuat admin dari menu Penghuni, dan password-nya bisa diganti di sana.

Untuk mengganti password `admin` dan `budi`, ubah `.env`, hapus container (`docker rm -f kosku`), lalu ulangi langkah 3.

**Menghentikan aplikasi**

```powershell
docker rm -f kosku
```

Untuk ikut menghapus datanya: `docker volume rm kosku-data`.

## Kontrol keamanan

| Area | Penerapan |
|---|---|
| Authentication | Login username dan password. Password disimpan sebagai hash. Salah 5 kali, akun terkunci 5 menit. Login dicatat di server dan berakhir saat logout atau setelah 30 menit diam. |
| Authorization (RBAC) | Role `admin` dan `penghuni`, diperiksa di server lewat `khusus_admin`. |
| Least privilege | Penghuni hanya bisa membaca datanya sendiri. Aplikasi hanya bisa menulis ke `/app/data`. |
| Verifikasi | Semua halaman tertutup kecuali login. Role dibaca ulang dari database di setiap request. |
| CSRF | Setiap formulir membawa token acak. Tanpa token yang benar, permintaan ditolak (400). |
| Secret | `SECRET_KEY`, `ADMIN_PASSWORD`, dan `PENGHUNI_PASSWORD` dari environment variable. Aplikasi menolak menyala kalau belum diisi. |
| Log | Login, akun terkunci, akses ditolak, CSRF ditolak, dan setiap perubahan data (`docker logs kosku`). |
| Container | Image Alpine dengan paket sistem yang diperbarui saat build, user non-root (UID 1000), `.dockerignore`, port hanya di localhost, isi container read-only, tanpa hak khusus Linux. |

## Tes

73 tes memeriksa login, hak akses, CSRF, batas waktu, secret, log, tunggakan, akun, dan fitur:

```powershell
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

## Pindai celah image

Daftar paket di dalam image dicocokkan dengan database publik [OSV](https://osv.dev). Butuh internet dan Docker.

```powershell
python tests/pindai_image.py kosku
```

Kalau ada celah yang sudah bisa diperbaiki, build ulang dengan `docker build --pull --no-cache -t kosku .`

![Hasil pindai image](screenshots/21-pindai-image.png)

## Struktur

```
kosku/
├── app.py              halaman dan fitur
├── database.py         tabel, data contoh, akun
├── sewa.py             tagihan dan tunggakan
├── keamanan.py         secret, login, role, CSRF, batas login, log
├── templates/          halaman HTML
├── static/             tampilan, gambar, dan refresh otomatis (kosku.js)
├── tests/              tes keamanan dan fitur, alat pindai image
├── screenshots/        bukti aplikasi dan pengujian
├── Dockerfile
├── .dockerignore
├── .env.example        contoh isi .env, tanpa nilai asli
└── requirements.txt
```

## Screenshot

| | |
|---|---|
| **Halaman login** ![Halaman login](screenshots/07-halaman-login.png) | **Login gagal** ![Login gagal](screenshots/08-login-gagal.png) |
| **Ringkasan admin** ![Ringkasan admin](screenshots/09-login-berhasil-admin.png) | **Catat pembayaran** ![Catat pembayaran](screenshots/10-catat-pembayaran.png) |
| **Kamar** ![Kamar](screenshots/12-kelola-kamar.png) | **Penghuni dan akunnya** ![Penghuni](screenshots/23-kelola-penghuni.png) |
| **Tampilan penghuni** ![Tampilan penghuni](screenshots/14-tampilan-penghuni.png) | **Akses ditolak** ![Akses ditolak](screenshots/15-akses-ditolak.png) |

**Build dan menjalankan container**

![Proses docker build](screenshots/03-docker-build.png)
![docker run dan docker ps](screenshots/05-docker-run-ps.png)

**Container non-root dan log keamanan**

![Container non-root](screenshots/18-container-non-root.png)
![Log keamanan](screenshots/17-log-keamanan.png)

Bukti lainnya ada di folder [`screenshots/`](screenshots/).

## Keterbatasan

- Belum memakai HTTPS. Karena itu port hanya dibuka di komputer sendiri.
- Belum ada MFA, dan penghuni belum bisa mengganti password sendiri.
- Orang yang sengaja salah password 5 kali bisa membuat akun itu terkunci 5 menit.
- Masih memakai server bawaan Flask, belum server produksi.
