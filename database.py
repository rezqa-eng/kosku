"""Database KosKu: koneksi, tabel, data contoh, dan akun awal."""
import os
import secrets
import sqlite3
import string
import unicodedata
from datetime import date
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from keamanan import ambil_secret
from sewa import geser_bulan, terbitkan_tagihan

LOKASI_DB = Path(os.environ.get(
    "KOSKU_DB", Path(__file__).resolve().parent / "data" / "kosku.db"))

# Tanpa huruf dan angka yang mirip (0 dan o, 1 dan l), supaya mudah disalin.
HURUF_SANDI = "abcdefghjkmnpqrstuvwxyz23456789"

TABEL = """
CREATE TABLE IF NOT EXISTS kamar (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    nomor TEXT    NOT NULL UNIQUE,
    harga INTEGER NOT NULL CHECK (harga > 0)
);

-- kamar_id kosong (NULL) berarti penghuni sudah keluar dari kos.
-- UNIQUE memastikan satu kamar hanya diisi satu penghuni.
-- tagih_mulai adalah bulan pertama yang ditagih KosKu, contoh: 2026-12.
CREATE TABLE IF NOT EXISTS penghuni (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    nama          TEXT    NOT NULL,
    no_hp         TEXT    NOT NULL,
    tanggal_masuk TEXT    NOT NULL,
    kamar_id      INTEGER UNIQUE REFERENCES kamar (id),
    tagih_mulai   TEXT    NOT NULL
);

-- Satu baris untuk setiap bulan sewa. Jumlahnya dikunci saat tagihan dibuat.
CREATE TABLE IF NOT EXISTS tagihan (
    penghuni_id INTEGER NOT NULL REFERENCES penghuni (id),
    bulan       TEXT    NOT NULL,
    jumlah      INTEGER NOT NULL CHECK (jumlah > 0),
    PRIMARY KEY (penghuni_id, bulan)
);

-- UNIQUE (penghuni_id, bulan) mencegah satu bulan dibayar dua kali.
CREATE TABLE IF NOT EXISTS pembayaran (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    penghuni_id   INTEGER NOT NULL REFERENCES penghuni (id),
    bulan         TEXT    NOT NULL,
    jumlah        INTEGER NOT NULL CHECK (jumlah > 0),
    tanggal_bayar TEXT    NOT NULL,
    UNIQUE (penghuni_id, bulan)
);

-- Password disimpan sebagai hash. Akun penghuni terhubung ke satu data penghuni.
CREATE TABLE IF NOT EXISTS pengguna (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL UNIQUE,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL CHECK (role IN ('admin', 'penghuni')),
    penghuni_id   INTEGER UNIQUE REFERENCES penghuni (id),
    CHECK (role = 'admin' OR penghuni_id IS NOT NULL)
);

-- Login yang sedang aktif. Kalau akunnya dihapus, login-nya ikut terhapus.
CREATE TABLE IF NOT EXISTS sesi (
    kode        TEXT    PRIMARY KEY,
    pengguna_id INTEGER NOT NULL REFERENCES pengguna (id) ON DELETE CASCADE,
    terakhir    REAL    NOT NULL
);
"""


def buka_db():
    LOKASI_DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(LOKASI_DB)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def siapkan_db():
    """Buat tabel, lalu isi data contoh sekali saja, yaitu saat database baru dibuat."""
    db = buka_db()
    perbarui_tabel_lama(db)
    db.executescript(TABEL)

    # user_version adalah angka penanda bawaan SQLite: 0 berarti belum pernah diisi
    if db.execute("PRAGMA user_version").fetchone()[0] == 0:
        isi_data_contoh(db)
        db.execute("PRAGMA user_version = 1")
    siapkan_akun(db)
    terbitkan_tagihan(db, date.today().strftime("%Y-%m"))

    db.commit()
    db.close()


def perbarui_tabel_lama(db):
    """Database dari versi sebelumnya belum punya kolom tagih_mulai. Isinya tidak dihapus."""
    kolom = [k["name"] for k in db.execute("PRAGMA table_info(penghuni)")]
    if kolom and "tagih_mulai" not in kolom:
        db.execute("ALTER TABLE penghuni ADD COLUMN tagih_mulai TEXT NOT NULL DEFAULT ''")
    if kolom:
        db.execute("UPDATE penghuni SET tagih_mulai = substr(tanggal_masuk, 1, 7) WHERE tagih_mulai = ''")


def isi_data_contoh(db):
    ini = date.today().strftime("%Y-%m")

    db.executemany("INSERT INTO kamar (id, nomor, harga) VALUES (?, ?, ?)", [
        (1, "A1", 750000), (2, "A2", 750000), (3, "A3", 750000), (4, "A4", 800000),
        (5, "B1", 950000), (6, "B2", 950000), (7, "B3", 950000), (8, "B4", 900000),
    ])
    # (id, nama, kamar, masuk berapa bulan lalu, berapa bulan yang belum dibayar)
    for id, nama, kamar_id, masuk, menunggak in [
            (1, "Budi Santoso", 1, 4, 0), (2, "Sari Wulandari", 2, 4, 1), (3, "Andi Pratama", 5, 3, 2),
            (4, "Rina Marlina", 4, 5, 0), (5, "Fajar Nugroho", 6, 1, 0), (6, "Maya Putri", 8, 2, 0)]:
        mulai = geser_bulan(ini, -masuk)
        db.execute("""INSERT INTO penghuni (id, nama, no_hp, tanggal_masuk, kamar_id, tagih_mulai)
                      VALUES (?, ?, ?, ?, ?, ?)""", (id, nama, f"08120000000{id}", mulai + "-01", kamar_id, mulai))
        for mundur in range(masuk, menunggak - 1, -1):
            bulan = geser_bulan(ini, -mundur)
            tanggal = f"{bulan}-01" if mundur == 0 else f"{bulan}-{id + 1:02d}"
            db.execute("""INSERT INTO pembayaran (penghuni_id, bulan, jumlah, tanggal_bayar)
                          SELECT ?, ?, harga, ? FROM kamar WHERE id = ?""", (id, bulan, tanggal, kamar_id))


# ---------- AKUN ----------
# Akun awal: (username, nama secret di .env, role, id penghuni)
AKUN_ENV = [("admin", "ADMIN_PASSWORD", "admin", None),
            ("budi", "PENGHUNI_PASSWORD", "penghuni", 1)]


def siapkan_akun(db):
    """Buat dua akun awal. Kalau password di .env diganti, hash-nya ikut diperbarui."""
    masih_kosong = db.execute("SELECT COUNT(*) FROM pengguna").fetchone()[0] == 0

    for username, nama_secret, role, penghuni_id in AKUN_ENV:
        sandi = ambil_secret(nama_secret)
        # penghuni_id ikut dicocokkan, karena username "budi" bisa dipakai Budi lain nanti
        akun = db.execute("SELECT * FROM pengguna WHERE username = ? AND penghuni_id IS ?",
                          (username, penghuni_id)).fetchone()
        if masih_kosong:
            db.execute("""INSERT INTO pengguna (username, password_hash, role, penghuni_id)
                          VALUES (?, ?, ?, ?)""",
                       (username, generate_password_hash(sandi), role, penghuni_id))
        elif akun and not check_password_hash(akun["password_hash"], sandi):
            db.execute("UPDATE pengguna SET password_hash = ? WHERE id = ?",
                       (generate_password_hash(sandi), akun["id"]))
            db.execute("DELETE FROM sesi WHERE pengguna_id = ?", (akun["id"],))


def username_baru(db, nama):
    """Nama depan dengan huruf kecil. Kalau sudah dipakai, diberi angka: budi, budi2, budi3."""
    huruf = unicodedata.normalize("NFKD", nama.split()[0]).lower()
    dasar = "".join(h for h in huruf if h in string.ascii_lowercase)[:20] or "penghuni"
    username, nomor = dasar, 1
    while db.execute("SELECT 1 FROM pengguna WHERE username = ?", (username,)).fetchone():
        nomor += 1
        username = f"{dasar}{nomor}"
    return username


def buat_akun_penghuni(db, penghuni):
    """Buat akun, atau ganti password-nya kalau akunnya sudah ada. Kembalikan (username, password).

    Password hanya dikembalikan sekali ini. Yang disimpan cuma hash-nya. Akun lama dihapus dan
    dibuat ulang dengan id baru, jadi login lama di perangkat lain langsung tidak berlaku."""
    lama = db.execute("SELECT username FROM pengguna WHERE penghuni_id = ?", (penghuni["id"],)).fetchone()
    username = lama["username"] if lama else username_baru(db, penghuni["nama"])
    sandi = "".join(secrets.choice(HURUF_SANDI) for _ in range(12))
    db.execute("DELETE FROM pengguna WHERE penghuni_id = ?", (penghuni["id"],))
    db.execute("""INSERT INTO pengguna (username, password_hash, role, penghuni_id)
                  VALUES (?, ?, 'penghuni', ?)""", (username, generate_password_hash(sandi), penghuni["id"]))
    return username, sandi
