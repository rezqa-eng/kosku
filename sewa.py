"""Hitungan sewa: tagihan tiap bulan, dan bulan mana yang sudah atau belum dibayar.

Setiap bulan sewa disimpan sebagai satu tagihan beserta jumlahnya. Karena itu, utang lama
tidak berubah saat harga kamar naik, dan tidak hilang saat penghuninya keluar."""
import re


def geser_bulan(bulan, jarak):
    """Maju atau mundur beberapa bulan, contoh: ('2026-01', -1) -> '2025-12'."""
    tahun, nomor = map(int, bulan.split("-"))
    urutan = tahun * 12 + (nomor - 1) + jarak
    return f"{urutan // 12:04d}-{urutan % 12 + 1:02d}"


def daftar_bulan(mulai, sampai):
    """Semua bulan dari `mulai` sampai `sampai`, termasuk keduanya."""
    hasil = []
    while mulai <= sampai:
        hasil.append(mulai)
        mulai = geser_bulan(mulai, 1)
    return hasil


def urut_kamar(nomor):
    """Kunci pengurutan supaya C2 muncul sebelum C10: ('C10') -> ['C', 10, '']."""
    return [int(b) if b.isdecimal() else b for b in re.split(r"(\d+)", nomor)]


# ---------- TAGIHAN ----------
def isi_tagihan(db, penghuni_id, mulai, sampai):
    """Buat tagihan yang belum ada, dengan harga kamar saat ini. Yang sudah ada tidak diubah."""
    for bulan in daftar_bulan(mulai, sampai):
        # bulan yang sudah dibayar di muka memakai jumlah yang dibayarkan
        db.execute("""
            INSERT OR IGNORE INTO tagihan (penghuni_id, bulan, jumlah)
            SELECT penghuni.id, :bulan, COALESCE(
                (SELECT jumlah FROM pembayaran WHERE penghuni_id = penghuni.id AND bulan = :bulan), kamar.harga)
            FROM penghuni JOIN kamar ON kamar.id = penghuni.kamar_id
            WHERE penghuni.id = :id""", {"bulan": bulan, "id": penghuni_id})


def terbitkan_tagihan(db, bulan_ini):
    """Setiap ganti bulan, buat tagihan baru untuk semua penghuni yang masih tinggal."""
    belum_ada = db.execute("""
        SELECT id, tagih_mulai FROM penghuni
        WHERE kamar_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM tagihan WHERE penghuni_id = penghuni.id AND bulan = ?)""", (bulan_ini,)).fetchall()
    for p in belum_ada:
        isi_tagihan(db, p["id"], p["tagih_mulai"], bulan_ini)
    if belum_ada:
        db.commit()


def hapus_tagihan(db, penghuni_id, sebelum="9999-12"):
    """Hapus tagihan yang belum dibayar, semuanya atau hanya yang sebelum bulan tertentu."""
    db.execute("""DELETE FROM tagihan WHERE penghuni_id = ? AND bulan < ? AND bulan NOT IN (
                      SELECT bulan FROM pembayaran WHERE penghuni_id = tagihan.penghuni_id)""",
               (penghuni_id, sebelum))


def pakai_harga_baru(db, penghuni_id, bulan_ini):
    """Tagihan bulan ini yang belum dibayar mengikuti harga kamar sekarang. Bulan lalu tetap."""
    db.execute("""UPDATE tagihan SET jumlah = (
                      SELECT harga FROM kamar JOIN penghuni ON penghuni.kamar_id = kamar.id WHERE penghuni.id = :id)
                  WHERE penghuni_id = :id AND bulan = :bulan AND NOT EXISTS (
                      SELECT 1 FROM pembayaran WHERE penghuni_id = :id AND bulan = :bulan)""",
               {"id": penghuni_id, "bulan": bulan_ini})


# ---------- BUKU SEWA ----------
def buku_sewa(db, bulan_ini, penghuni_id=None):
    """Catatan sewa semua penghuni, atau satu penghuni saja kalau id-nya diisi.

    Penghuni yang sudah keluar (nomor kamarnya None) hanya ikut kalau masih punya utang."""
    terbitkan_tagihan(db, bulan_ini)
    lunas, tagihan = {}, {}
    for bayar in db.execute("SELECT penghuni_id, bulan, tanggal_bayar FROM pembayaran"):
        lunas.setdefault(bayar["penghuni_id"], {})[bayar["bulan"]] = bayar["tanggal_bayar"]
    for t in db.execute("SELECT penghuni_id, bulan, jumlah FROM tagihan ORDER BY bulan"):
        tagihan.setdefault(t["penghuni_id"], {})[t["bulan"]] = t["jumlah"]

    buku = []
    for p in db.execute("""
            SELECT penghuni.*, kamar.nomor, kamar.harga FROM penghuni
            LEFT JOIN kamar ON kamar.id = penghuni.kamar_id
            WHERE ? IS NULL OR penghuni.id = ?""", (penghuni_id, penghuni_id)):
        sudah, semua = lunas.get(p["id"], {}), tagihan.get(p["id"], {})
        belum = [bulan for bulan in semua if bulan not in sudah]
        if p["nomor"] is None and not belum:
            continue
        buku.append({**dict(p), "tagihan": semua, "lunas": sudah, "belum": belum,
                     "tunggakan": sum(semua[bulan] for bulan in belum)})
    return sorted(buku, key=lambda p: (p["nomor"] is None, urut_kamar(p["nomor"] or p["nama"])))
