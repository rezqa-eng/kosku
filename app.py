"""KosKu: aplikasi pengelola kos (kamar, penghuni, pembayaran)."""
import logging
import re
import secrets
import sqlite3
from datetime import date
from itertools import groupby

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import keamanan
from database import AKUN_ENV, buat_akun_penghuni, buka_db, siapkan_db
from keamanan import ambil_secret, batas_login, catat, khusus_admin
from sewa import (buku_sewa, daftar_bulan, geser_bulan, hapus_tagihan, isi_tagihan, pakai_harga_baru,
                  terbitkan_tagihan, urut_kamar)

app = Flask(__name__)
app.logger.setLevel(logging.INFO)

app.secret_key = ambil_secret("SECRET_KEY")       # penanda tangan cookie session
app.config["SESSION_COOKIE_HTTPONLY"] = True      # cookie tidak bisa dibaca JavaScript
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"     # cookie tidak ikut POST dari situs lain
app.jinja_env.globals.update(token_csrf=keamanan.token_csrf, refresh_otomatis=keamanan.refresh_otomatis)

# Dipakai saat username tidak dikenal, supaya waktu jawabnya sama dengan username yang ada.
HASH_PALSU = generate_password_hash(secrets.token_hex(16))

NAMA_BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
              "Agustus", "September", "Oktober", "November", "Desember"]


# ---------- TAMPILAN ----------
@app.template_filter("rupiah")
def rupiah(angka):
    return f"Rp{angka:,}".replace(",", ".")


@app.template_filter("bulan")
def bulan_indo(teks):
    tahun, bulan = teks.split("-")
    return f"{NAMA_BULAN[int(bulan) - 1]} {tahun}"


@app.template_filter("tanggal")
def tanggal_indo(teks):
    tahun, bulan, hari = teks.split("-")
    return f"{int(hari)} {NAMA_BULAN[int(bulan) - 1][:3]} {tahun}"


@app.template_filter("bulan_pendek")
def bulan_pendek(teks):
    tahun, bulan = teks.split("-")
    return f"{NAMA_BULAN[int(bulan) - 1][:3]} {tahun[2:]}"


def bulan_ini():
    return date.today().strftime("%Y-%m")


# ---------- DATABASE ----------
def ambil_db():
    if "db" not in g:
        g.db = buka_db()
    return g.db


@app.teardown_appcontext
def tutup_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def cari(tabel, id):
    if id >= 2 ** 63:       # di luar batas angka SQLite
        abort(404)
    baris = ambil_db().execute(f"SELECT * FROM {tabel} WHERE id = ?", (id,)).fetchone()
    if baris is None:
        abort(404)
    return baris


# ---------- LOGIN ----------
@app.before_request
def sebelum_request():
    dialihkan = keamanan.periksa_login(ambil_db)
    if dialihkan:
        return dialihkan
    if request.method == "POST" and not keamanan.csrf_benar():
        catat("CSRF DITOLAK", f"{request.method} {request.path}")
        if request.endpoint == "login":      # biasanya karena halaman login dibiarkan terbuka lama
            return render_template("login.html", galat="Halaman ini sudah kedaluwarsa. Coba masuk lagi."), 400
        abort(400)


PESAN_GALAT = {
    400: ("Permintaan ditolak",
          "Formulir ini sudah kedaluwarsa atau tidak dikirim dari KosKu, jadi tidak ada data yang berubah."),
    404: ("Halaman tidak ditemukan", "Alamatnya salah, atau datanya sudah dihapus."),
    405: ("Halaman tidak bisa dibuka langsung", "Halaman ini hanya bisa dipakai lewat tombol di KosKu."),
    500: ("Ada gangguan", "KosKu gagal memproses permintaan ini. Rinciannya sudah dicatat di log."),
}


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(500)
def halaman_galat(error):
    judul, pesan = PESAN_GALAT[error.code]
    return render_template("galat.html", judul=judul, pesan=pesan), error.code


@app.errorhandler(403)
def akses_ditolak(error):
    return render_template("403.html"), 403


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")

    username = request.form.get("username", "").strip().lower()
    if batas_login.terkunci(username):
        catat("LOGIN TERKUNCI", f"username={username!r}")
        return render_template(
            "login.html", galat="Terlalu banyak percobaan. Coba lagi dalam 5 menit."), 429

    akun = ambil_db().execute("SELECT * FROM pengguna WHERE username = ?", (username,)).fetchone()
    # hash tetap dihitung walau akunnya tidak ada, supaya username tidak bisa ditebak dari waktu jawab
    cocok = check_password_hash(akun["password_hash"] if akun else HASH_PALSU, request.form.get("password", ""))
    if akun and cocok:
        batas_login.hapus(username)
        keamanan.mulai_login(ambil_db(), akun["id"])
        keamanan.token_csrf()       # token baru setiap kali login
        catat("LOGIN BERHASIL", f"username={username!r} role={akun['role']}")
        return redirect(url_for("beranda"))

    batas_login.catat_gagal(username)
    catat("LOGIN GAGAL", f"username={username!r}")
    # pesannya umum, tidak memberi tahu bagian mana yang salah
    return render_template("login.html", galat="Username atau password salah."), 401


@app.route("/logout", methods=["POST"])
def logout():
    catat("LOGOUT")
    keamanan.akhiri_login(ambil_db())
    return redirect(url_for("login"))


# ---------- PEMERIKSAAN ISIAN ----------
class IsianSalah(Exception):
    """Isian formulir tidak valid; pesannya ditampilkan ke pengguna."""


def baca_tanggal(teks, label):
    try:
        hari = date.fromisoformat(teks)
    except ValueError:
        raise IsianSalah(f"{label} tidak valid.")
    if hari > date.today():
        raise IsianSalah(f"{label} tidak boleh di masa depan.")
    if hari.year < 2000:
        raise IsianSalah(f"{label} paling lama tahun 2000.")
    return hari.isoformat()


def baca_bulan(teks, label):
    if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", teks):
        raise IsianSalah(f"{label} tidak valid.")
    return teks


def baca_kamar(form):
    nomor = form.get("nomor", "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9-]{1,6}", nomor):
        raise IsianSalah("Nomor kamar hanya boleh huruf, angka, dan tanda hubung (maksimal 6).")
    harga = form.get("harga", "").strip()
    if not re.fullmatch(r"[0-9]{1,9}", harga) or int(harga) == 0:
        raise IsianSalah("Harga sewa harus berupa angka lebih dari 0.")
    return nomor, int(harga)


def baca_penghuni(form):
    nama = form.get("nama", "").strip()
    if not 1 <= len(nama) <= 60:
        raise IsianSalah("Nama wajib diisi (maksimal 60 karakter).")
    no_hp = form.get("no_hp", "").strip()
    if not re.fullmatch(r"\+?[0-9]{8,15}", no_hp):
        raise IsianSalah("Nomor HP harus 8 sampai 15 angka.")
    tanggal_masuk = baca_tanggal(form.get("tanggal_masuk", ""), "Tanggal masuk")
    # kosong berarti ditagih sejak bulan masuk
    tagih_mulai = baca_bulan(form.get("tagih_mulai") or tanggal_masuk[:7], "Bulan mulai ditagih")
    if not tanggal_masuk[:7] <= tagih_mulai <= bulan_ini():
        raise IsianSalah("Bulan mulai ditagih harus di antara bulan masuk dan bulan ini.")
    kamar_id = form.get("kamar_id", "")
    ada = kamar_id.isdecimal() and ambil_db().execute(
        "SELECT 1 FROM kamar WHERE id = ?", (kamar_id,)).fetchone()
    if not ada:
        raise IsianSalah("Pilih kamar yang tersedia.")
    return nama, no_hp, tanggal_masuk, int(kamar_id), tagih_mulai


def kamar_kosong(kecuali_penghuni=0):
    """Kamar yang bisa dipilih: belum dihuni, atau kamar milik penghuni itu sendiri."""
    return urutkan(ambil_db().execute("""
        SELECT kamar.* FROM kamar
        LEFT JOIN penghuni ON penghuni.kamar_id = kamar.id
        WHERE penghuni.id IS NULL OR penghuni.id = ?""", (kecuali_penghuni,)))


def urutkan(kamar):
    return sorted(kamar, key=lambda k: urut_kamar(k["nomor"]))


# ---------- RINGKASAN ----------
@app.route("/")
def beranda():
    db, bulan = ambil_db(), bulan_ini()
    if g.pengguna["role"] != "admin":
        # penghuni hanya melihat kartu sewanya sendiri, bukan ringkasan seluruh kos
        saya = buku_sewa(db, bulan, g.pengguna["penghuni_id"])[0]
        # kartu berisi 12 kotak, dan tunggakan yang lebih lama selalu ikut ditampilkan
        awal = min([max(saya["tagih_mulai"], geser_bulan(bulan, -8))] + saya["belum"][:1])
        kartu = daftar_bulan(awal, max(geser_bulan(awal, 11), bulan))
        return render_template("beranda_penghuni.html", saya=saya, bulan=bulan, kartu=kartu)

    buku = buku_sewa(db, bulan)
    # dihitung dari tanggal uangnya diterima, termasuk pelunasan tunggakan bulan lalu
    masuk = db.execute("SELECT COALESCE(SUM(jumlah), 0) FROM pembayaran WHERE substr(tanggal_bayar, 1, 7) = ?",
                       (bulan,)).fetchone()[0]
    return render_template(
        "beranda.html", bulan=bulan, masuk=masuk, buku=buku,
        kamar=urutkan(db.execute("SELECT * FROM kamar")),
        penghuni={p["kamar_id"]: p for p in buku if p["nomor"]},
        menunggak=[p for p in buku if p["belum"]],
        tunggakan=sum(p["tunggakan"] for p in buku),
        enam_bulan=[geser_bulan(bulan, -mundur) for mundur in range(5, -1, -1)])


# ---------- KAMAR ----------
@app.route("/kamar")
def daftar_kamar():
    # nama penghuni sengaja tidak diambil, karena halaman ini juga dibuka oleh penghuni lain
    kamar = ambil_db().execute("""
        SELECT kamar.*, penghuni.id IS NOT NULL AS terisi FROM kamar
        LEFT JOIN penghuni ON penghuni.kamar_id = kamar.id""")
    return render_template("kamar.html", kamar=urutkan(kamar))


@app.route("/kamar/tambah", methods=["GET", "POST"])
@khusus_admin
def tambah_kamar():
    galat = None
    if request.method == "POST":
        try:
            nomor, harga = baca_kamar(request.form)
            db = ambil_db()
            db.execute("INSERT INTO kamar (nomor, harga) VALUES (?, ?)", (nomor, harga))
            db.commit()
            catat("TAMBAH KAMAR", f"nomor={nomor} harga={harga}")
            flash(f"Kamar {nomor} ditambahkan.")
            return redirect(url_for("daftar_kamar"))
        except IsianSalah as salah:
            galat = str(salah)
        except sqlite3.IntegrityError:
            galat = "Nomor kamar itu sudah dipakai."
    return render_template("form_kamar.html", judul="Tambah kamar", nilai=request.form, galat=galat)


@app.route("/kamar/<int:id>/ubah", methods=["GET", "POST"])
@khusus_admin
def ubah_kamar(id):
    nilai, galat = cari("kamar", id), None
    if request.method == "POST":
        nilai = request.form
        try:
            nomor, harga = baca_kamar(request.form)
            db = ambil_db()
            terbitkan_tagihan(db, bulan_ini())       # kunci dulu tagihan lama dengan harga lama
            db.execute("UPDATE kamar SET nomor = ?, harga = ? WHERE id = ?", (nomor, harga, id))
            for p in db.execute("SELECT id FROM penghuni WHERE kamar_id = ?", (id,)).fetchall():
                pakai_harga_baru(db, p["id"], bulan_ini())
            db.commit()
            catat("UBAH KAMAR", f"id={id} nomor={nomor} harga={harga}")
            flash(f"Kamar {nomor} diperbarui.")
            return redirect(url_for("daftar_kamar"))
        except IsianSalah as salah:
            galat = str(salah)
        except sqlite3.IntegrityError:
            galat = "Nomor kamar itu sudah dipakai."
    return render_template("form_kamar.html", judul="Ubah kamar", nilai=nilai, galat=galat)


@app.route("/kamar/<int:id>/hapus", methods=["POST"])
@khusus_admin
def hapus_kamar(id):
    kamar = cari("kamar", id)
    db = ambil_db()
    try:
        db.execute("DELETE FROM kamar WHERE id = ?", (id,))
        db.commit()
        catat("HAPUS KAMAR", f"id={id} nomor={kamar['nomor']}")
        flash(f"Kamar {kamar['nomor']} dihapus.")
    except sqlite3.IntegrityError:   # ditolak foreign key: masih ada penghuninya
        flash(f"Kamar {kamar['nomor']} masih dihuni, jadi tidak bisa dihapus.", "galat")
    return redirect(url_for("daftar_kamar"))


# ---------- PENGHUNI ----------
@app.route("/penghuni")
@khusus_admin
def daftar_penghuni():
    db = ambil_db()
    akun = {a["penghuni_id"]: a["username"] for a in db.execute("SELECT penghuni_id, username FROM pengguna")}
    buku = buku_sewa(db, bulan_ini())
    return render_template("penghuni.html", akun=akun,
                           penghuni=[p for p in buku if p["nomor"]], keluar=[p for p in buku if not p["nomor"]],
                           akun_env={penghuni_id for *_, penghuni_id in AKUN_ENV})


def tampilkan_akun(penghuni, username, sandi):
    """Password hanya muncul di halaman ini, sekali. Browser juga diminta tidak menyimpannya."""
    jawab = app.make_response(render_template(
        "akun_baru.html", penghuni=penghuni, username=username, sandi=sandi))
    jawab.headers["Cache-Control"] = "no-store"
    return jawab


@app.route("/penghuni/tambah", methods=["GET", "POST"])
@khusus_admin
def tambah_penghuni():
    galat = None
    if request.method == "POST":
        try:
            data = baca_penghuni(request.form)
            db = ambil_db()
            id = db.execute("""INSERT INTO penghuni (nama, no_hp, tanggal_masuk, kamar_id, tagih_mulai)
                               VALUES (?, ?, ?, ?, ?)""", data).lastrowid
            isi_tagihan(db, id, data[4], bulan_ini())
            penghuni = cari("penghuni", id)
            username, sandi = buat_akun_penghuni(db, penghuni)
            db.commit()
            catat("TAMBAH PENGHUNI", f"nama={data[0]!r} kamar_id={data[3]} username={username!r}")
            return tampilkan_akun(penghuni, username, sandi)
        except IsianSalah as salah:
            galat = str(salah)
        except sqlite3.IntegrityError:
            galat = "Kamar itu sudah ada penghuninya."
    nilai = request.form or {"tagih_mulai": bulan_ini()}
    return render_template("form_penghuni.html", judul="Tambah penghuni", nilai=nilai,
                           kamar=kamar_kosong(), galat=galat)


@app.route("/penghuni/<int:id>/ubah", methods=["GET", "POST"])
@khusus_admin
def ubah_penghuni(id):
    nilai, galat = cari("penghuni", id), None
    if nilai["kamar_id"] is None:   # sudah keluar dari kos
        abort(404)
    if request.method == "POST":
        nilai = request.form
        try:
            data = baca_penghuni(request.form)
            db = ambil_db()
            terbitkan_tagihan(db, bulan_ini())       # kunci dulu tagihan lama dengan harga kamar lama
            db.execute("""UPDATE penghuni SET nama = ?, no_hp = ?, tanggal_masuk = ?, kamar_id = ?, tagih_mulai = ?
                          WHERE id = ?""", (*data, id))
            hapus_tagihan(db, id, sebelum=data[4])
            isi_tagihan(db, id, data[4], bulan_ini())
            pakai_harga_baru(db, id, bulan_ini())
            db.commit()
            catat("UBAH PENGHUNI", f"id={id} nama={data[0]!r} kamar_id={data[3]}")
            flash(f"Data {data[0]} diperbarui.")
            return redirect(url_for("daftar_penghuni"))
        except IsianSalah as salah:
            galat = str(salah)
        except sqlite3.IntegrityError:
            galat = "Kamar itu sudah ada penghuninya."
    return render_template("form_penghuni.html", judul="Ubah penghuni", nilai=nilai,
                           kamar=kamar_kosong(id), galat=galat)


@app.route("/penghuni/<int:id>/hapus", methods=["POST"])
@khusus_admin
def hapus_penghuni(id):
    """Kosongkan kamarnya dan cabut akunnya. Riwayat bayar dan utangnya tetap tersimpan."""
    penghuni = cari("penghuni", id)
    db = ambil_db()
    terbitkan_tagihan(db, bulan_ini())
    db.execute("UPDATE penghuni SET kamar_id = NULL WHERE id = ?", (id,))
    db.execute("DELETE FROM pengguna WHERE penghuni_id = ?", (id,))
    db.commit()
    catat("HAPUS PENGHUNI", f"id={id} nama={penghuni['nama']!r}")
    utang = sum(p["tunggakan"] for p in buku_sewa(db, bulan_ini(), id))
    flash(f"{penghuni['nama']} dihapus dari daftar penghuni."
          + (f" Utangnya {rupiah(utang)} masih tercatat di bawah." if utang else ""))
    return redirect(url_for("daftar_penghuni"))


@app.route("/penghuni/<int:id>/hapus-tagihan", methods=["POST"])
@khusus_admin
def hapus_utang(id):
    """Untuk penghuni yang sudah keluar dan utangnya tidak akan ditagih lagi."""
    penghuni = cari("penghuni", id)
    if penghuni["kamar_id"] is not None:
        abort(404)
    db = ambil_db()
    utang = sum(p["tunggakan"] for p in buku_sewa(db, bulan_ini(), id))
    hapus_tagihan(db, id)
    db.commit()
    catat("HAPUS TAGIHAN", f"penghuni={penghuni['nama']!r} jumlah={utang}")
    flash(f"Tagihan {penghuni['nama']} dihapus.")
    return redirect(url_for("daftar_penghuni"))


@app.route("/penghuni/<int:id>/akun", methods=["POST"])
@khusus_admin
def akun_penghuni(id):
    """Buat akun untuk penghuni yang belum punya, atau beri password baru kalau ia lupa."""
    penghuni = cari("penghuni", id)
    if penghuni["kamar_id"] is None:   # sudah keluar dari kos
        abort(404)
    if any(id == penghuni_id for *_, penghuni_id in AKUN_ENV):
        flash(f"Password {penghuni['nama']} diatur lewat file .env, bukan dari sini.", "galat")
        return redirect(url_for("daftar_penghuni"))
    db = ambil_db()
    username, sandi = buat_akun_penghuni(db, penghuni)
    db.commit()
    catat("BUAT AKUN", f"penghuni={penghuni['nama']!r} username={username!r}")
    return tampilkan_akun(penghuni, username, sandi)


# ---------- PEMBAYARAN ----------
@app.route("/pembayaran")
def daftar_pembayaran():
    # admin melihat semua, penghuni hanya baris miliknya sendiri
    pembayaran = ambil_db().execute("""
        SELECT pembayaran.*, penghuni.nama FROM pembayaran
        JOIN penghuni ON penghuni.id = pembayaran.penghuni_id
        WHERE ? = 'admin' OR pembayaran.penghuni_id = ?
        ORDER BY pembayaran.bulan DESC, pembayaran.tanggal_bayar DESC, pembayaran.id DESC""",
        (g.pengguna["role"], g.pengguna["penghuni_id"])).fetchall()
    per_bulan = [(bulan, list(isi)) for bulan, isi in groupby(pembayaran, key=lambda p: p["bulan"])]
    return render_template("pembayaran.html", per_bulan=per_bulan)


def baca_bulan_dibayar(form, orang):
    """Kembalikan {bulan: jumlah}. Jumlahnya dari tagihan atau harga kamar, bukan dari formulir."""
    bulan = baca_bulan(form.get("bulan", ""), "Bulan sewa")
    sampai = baca_bulan(form.get("sampai") or bulan, "Bulan terakhir")
    if sampai < bulan:
        raise IsianSalah("Urutan bulannya terbalik.")
    if bulan < orang["tagih_mulai"]:
        raise IsianSalah(f"{orang['nama']} baru ditagih mulai {bulan_indo(orang['tagih_mulai'])}.")
    if sampai > geser_bulan(bulan_ini(), 12):
        raise IsianSalah("Pembayaran di muka paling jauh 12 bulan ke depan.")
    pilihan = [b for b in daftar_bulan(bulan, sampai) if b not in orang["lunas"]]
    if not pilihan:
        raise IsianSalah("Bulan itu sudah dibayar oleh penghuni ini.")
    if orang["nomor"] is None:       # sudah keluar, jadi yang bisa dibayar hanya utangnya
        pilihan = [b for b in pilihan if b in orang["belum"]]
        if not pilihan:
            raise IsianSalah(f"{orang['nama']} sudah keluar dan tidak punya tagihan untuk bulan itu.")
    return {b: orang["tagihan"].get(b, orang["harga"]) for b in pilihan}


@app.route("/pembayaran/catat", methods=["GET", "POST"])
@khusus_admin
def catat_pembayaran():
    db, galat = ambil_db(), None
    penghuni = buku_sewa(db, bulan_ini())
    if request.method == "POST":
        try:
            dipilih = [p for p in penghuni if str(p["id"]) == request.form.get("penghuni_id")]
            if not dipilih:
                raise IsianSalah("Pilih penghuni yang membayar.")
            orang = dipilih[0]
            tanggal = baca_tanggal(request.form.get("tanggal_bayar", ""), "Tanggal bayar")
            jumlah = baca_bulan_dibayar(request.form, orang)
            db.executemany("INSERT INTO pembayaran (penghuni_id, bulan, jumlah, tanggal_bayar) VALUES (?, ?, ?, ?)",
                           [(orang["id"], bulan, uang, tanggal) for bulan, uang in jumlah.items()])
            db.commit()
            catat("CATAT PEMBAYARAN", f"penghuni={orang['nama']!r} bulan={','.join(jumlah)} jumlah={sum(jumlah.values())}")
            if len(jumlah) == 1:
                flash(f"Pembayaran {orang['nama']} untuk {bulan_indo(*jumlah)} dicatat.")
            else:
                flash(f"Pembayaran {orang['nama']} untuk {len(jumlah)} bulan dicatat, total {rupiah(sum(jumlah.values()))}.")
            return redirect(url_for("daftar_pembayaran"))
        except IsianSalah as salah:
            galat = str(salah)
        except sqlite3.IntegrityError:
            galat = "Bulan itu sudah dibayar oleh penghuni ini."
    hari_ini = date.today().isoformat()
    # request.args terisi kalau dibuka dari tagihan, misalnya ?penghuni_id=3&bulan=2026-11
    nilai = request.form or {"bulan": hari_ini[:7], "tanggal_bayar": hari_ini, **request.args}
    return render_template("form_pembayaran.html", penghuni=penghuni, nilai=nilai, galat=galat)


@app.route("/pembayaran/<int:id>/hapus", methods=["POST"])
@khusus_admin
def hapus_pembayaran(id):
    bayar = cari("pembayaran", id)
    db = ambil_db()
    db.execute("DELETE FROM pembayaran WHERE id = ?", (id,))
    db.commit()
    catat("HAPUS PEMBAYARAN", f"id={id} penghuni_id={bayar['penghuni_id']} bulan={bayar['bulan']} jumlah={bayar['jumlah']}")
    flash("Pembayaran dihapus.")
    return redirect(url_for("daftar_pembayaran"))


# ---------- HALAMAN ADMIN ----------
@app.route("/admin")
@khusus_admin
def halaman_admin():
    akun = ambil_db().execute("""
        SELECT pengguna.username, pengguna.role, penghuni.nama FROM pengguna
        LEFT JOIN penghuni ON penghuni.id = pengguna.penghuni_id
        ORDER BY pengguna.id""").fetchall()
    return render_template("admin.html", akun=akun)


siapkan_db()

if __name__ == "__main__":
    # 0.0.0.0 supaya aplikasi bisa dibuka dari luar container
    app.run(host="0.0.0.0", port=5000, debug=False)
