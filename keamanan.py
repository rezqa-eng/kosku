"""Kontrol keamanan KosKu: secret, login, role, token CSRF, batas percobaan login, dan log."""
import hashlib
import hmac
import os
import secrets
import time
from functools import wraps
from threading import Lock

from flask import abort, current_app, g, redirect, request, session, url_for

# Halaman yang boleh dibuka tanpa login. Semua halaman lain otomatis tertutup.
HALAMAN_TERBUKA = {"login", "static"}

# Login berakhir sendiri setelah 30 menit tidak dipakai.
DETIK_DIAM = 30 * 60


# ---------- SECRET MANAGEMENT ----------
def ambil_secret(nama):
    """Baca secret dari environment variable. Aplikasi menolak menyala kalau
    nilainya kosong, terlalu pendek, atau masih contoh dari .env.example."""
    nilai = os.environ.get(nama, "")
    if len(nilai) < 8 or nilai.startswith("ganti-"):
        raise RuntimeError(f"Environment variable {nama} belum diisi dengan benar (minimal 8 karakter)")
    return nilai


# ---------- LOG KEAMANAN ----------
def catat(kejadian, keterangan=""):
    """Tulis ke log container: siapa melakukan apa. Lihat dengan `docker logs kosku`."""
    pelaku = g.pengguna["username"] if g.get("pengguna") else "-"
    current_app.logger.info("%s | oleh=%s | %s", kejadian, pelaku, keterangan)


# ---------- BATAS PERCOBAAN LOGIN ----------
class BatasLogin:
    """Kunci sebuah username sementara setelah beberapa kali salah password."""

    def __init__(self, maksimal=5, detik_kunci=300, jam=time.monotonic):
        self.maksimal = maksimal
        self.detik_kunci = detik_kunci
        self.jam = jam
        self.kunci = Lock()     # Flask melayani beberapa request sekaligus
        self.gagal = {}         # username -> (jumlah gagal, waktu gagal terakhir)

    def _buang_yang_lama(self):
        batas = self.jam() - self.detik_kunci
        self.gagal = {u: data for u, data in self.gagal.items() if data[1] > batas}

    def terkunci(self, username):
        with self.kunci:
            self._buang_yang_lama()
            return self.gagal.get(username, (0, 0))[0] >= self.maksimal

    def catat_gagal(self, username):
        with self.kunci:
            self._buang_yang_lama()
            jumlah = self.gagal.get(username, (0, 0))[0] + 1
            self.gagal[username] = (jumlah, self.jam())

    def hapus(self, username):
        with self.kunci:
            self.gagal.pop(username, None)

    def kosongkan(self):
        with self.kunci:
            self.gagal.clear()


batas_login = BatasLogin()


# ---------- AUTHENTICATION ----------
# Setiap login dicatat di tabel sesi. Cookie hanya membawa kode acaknya, dan yang disimpan
# di database cuma hash dari kode itu. Begitu barisnya dihapus, semua salinan cookie mati.
def _hash_kode():
    return hashlib.sha256(session.get("sesi", "").encode()).hexdigest()


def mulai_login(db, id_pengguna):
    akhiri_login(db)
    db.execute("DELETE FROM sesi WHERE terakhir <= ?", (time.time() - DETIK_DIAM,))
    session["sesi"] = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sesi (kode, pengguna_id, terakhir) VALUES (?, ?, ?)",
               (_hash_kode(), id_pengguna, time.time()))
    db.commit()


def akhiri_login(db):
    db.execute("DELETE FROM sesi WHERE kode = ?", (_hash_kode(),))
    db.commit()
    session.clear()


def periksa_login(ambil_db):
    """Dijalankan sebelum SETIAP request.

    Role selalu dibaca ulang dari database, jadi akun yang dihapus atau diganti
    role-nya langsung kehilangan akses."""
    g.pengguna = None
    if "sesi" in session:
        g.pengguna = ambil_db().execute("""
            SELECT pengguna.id, username, role, penghuni_id FROM sesi
            JOIN pengguna ON pengguna.id = sesi.pengguna_id
            WHERE sesi.kode = ? AND sesi.terakhir > ?""", (_hash_kode(), time.time() - DETIK_DIAM)).fetchone()
    if g.pengguna is None and request.endpoint not in HALAMAN_TERBUKA:
        return redirect(url_for("login"))
    # Refresh otomatis tidak dihitung sebagai aktivitas, jadi layar yang ditinggal tetap keluar.
    if g.pengguna and request.endpoint != "static" and not refresh_otomatis():
        ambil_db().execute("UPDATE sesi SET terakhir = ? WHERE kode = ?", (time.time(), _hash_kode()))
        ambil_db().commit()


def refresh_otomatis():
    """True kalau permintaan ini dikirim kosku.js, bukan dibuka oleh orangnya."""
    return "X-Segar" in request.headers


# ---------- TOKEN CSRF ----------
def token_csrf():
    """Nilai acak milik session ini. Ditaruh di setiap formulir."""
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def csrf_benar():
    """Situs lain bisa mengirim formulir ke KosKu, tetapi tidak bisa tahu isi token ini."""
    asli, kiriman = session.get("csrf", ""), request.form.get("csrf", "")
    return bool(asli) and hmac.compare_digest(asli.encode(), kiriman.encode())


# ---------- AUTHORIZATION (RBAC) ----------
def khusus_admin(fungsi):
    """Pasang di halaman yang hanya boleh dipakai role admin."""
    @wraps(fungsi)
    def pembungkus(*args, **kwargs):
        if g.pengguna["role"] != "admin":
            catat("AKSES DITOLAK", f"{request.method} {request.path}")
            abort(403)
        return fungsi(*args, **kwargs)
    return pembungkus
