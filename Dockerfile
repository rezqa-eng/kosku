# Image dasar: Python versi Alpine, paket sistemnya sedikit.
FROM python:3.14-alpine

# Folder kerja di dalam container.
WORKDIR /app

# Zona waktu WIB, untuk pergantian bulan dan jam di log.
ENV TZ=Asia/Jakarta

# HARDENING: pasang perbaikan keamanan paket sistem.
RUN apk upgrade --no-cache

# Daftar library disalin lebih dulu supaya cache terpakai.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Salin source code. Isi .dockerignore (seperti .env) tidak ikut.
COPY . .

# HARDENING: user biasa, hanya boleh menulis di /app/data.
RUN adduser -D -H -u 1000 -s /sbin/nologin kosku \
    && mkdir /app/data \
    && chown kosku:kosku /app/data
USER kosku

# Port yang dipakai aplikasi (dibuka lewat docker run -p).
EXPOSE 5000

# Perintah saat container dinyalakan.
CMD ["python", "app.py"]
