import http.server
import hashlib
import re
import socketserver
import os
import sys
import json
import sqlite3
import datetime
import urllib.parse
import urllib.request
import socket
import shutil
import threading
import signal
import time
import random

try:
    import printer_service
except Exception as e:
    printer_service = None
    print(f"[WARN] Module printer_service tidak dapat dimuat: {e}")

def get_store_settings_dict():
    """Mengambil setting toko & printer dari database pembukuan.db"""
    res = {
        "store_name": "AUTOCASH SERVIS",
        "store_address": "",
        "store_phone": "",
        "nota_paper_size": "78x98",
        "label_paper_size": "40x30",
        "nota_printer_name": "80Label Printer ( USB )",
        "label_printer_name": "",
        "label_mode": "tspl",
        "print_density": "high",
        "print_delay_ms": 600,
        "marquee_enabled": "true",
        "marquee_text": "DHANZCELL SMARTPHONE  -   MENGATASI MASALAH TANPA MASALAH BARU",
        "marquee_speed": "20"
    }
    try:
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute("SELECT key, value FROM settings")
        for k, v in cursor.fetchall():
            res[k] = v
        conn.close()
    except Exception:
        pass
    return res


def hash_password(password: str) -> str:
    """Hash password menggunakan SHA-256 (0 library eksternal)"""
    if not password:
        return ""
    return hashlib.sha256(password.encode('utf-8')).hexdigest()

PORT = 8080
DIRECTORY = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(DIRECTORY, "pembukuan.db")
OLD_DATA_FILE = os.path.join(DIRECTORY, "transactions.json")
BACKUP_DIR = os.path.join(DIRECTORY, "backup")

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    # Tabel transaksi
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tanggal TEXT NOT NULL,
            omset REAL DEFAULT 0,
            spp REAL DEFAULT 0,
            opp REAL DEFAULT 0,
            jasa REAL DEFAULT 0,
            hasil REAL DEFAULT 0,
            catatan TEXT DEFAULT ''
        )
    ''')
    
    # Tabel settings (untuk menyimpan kunci Opp Toko, dll secara permanen di server)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    ''')

    # Tabel master data pelanggan (Auto-saved)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nama TEXT NOT NULL,
            no_hp TEXT NOT NULL,
            alamat TEXT DEFAULT '',
            total_servis INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Tabel transaksi jual/beli HP
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS phone_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kode TEXT UNIQUE NOT NULL,
            tipe TEXT NOT NULL,
            tanggal TEXT NOT NULL,
            nama_pelanggan TEXT NOT NULL,
            no_hp TEXT DEFAULT '',
            merk_model TEXT NOT NULL,
            imei_sn TEXT DEFAULT '',
            kondisi TEXT DEFAULT '',
            harga_jual REAL DEFAULT 0,
            modal_beli REAL DEFAULT 0,
            metode_pembayaran TEXT DEFAULT 'Tunai',
            garansi TEXT DEFAULT '7 Hari',
            catatan TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()

    # Tabel tiket & antrean servis
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS services (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kode_servis TEXT UNIQUE NOT NULL,
            customer_id INTEGER,
            nama_pelanggan TEXT NOT NULL,
            no_hp TEXT NOT NULL,
            jenis_perangkat TEXT NOT NULL,
            merk_model TEXT NOT NULL,
            keluhan TEXT NOT NULL,
            catatan_teknisi TEXT DEFAULT '',
            menu_servis TEXT NOT NULL,
            status_servis TEXT DEFAULT 'Baru',
            estimasi_biaya REAL DEFAULT 0,
            biaya_akhir REAL DEFAULT 0,
            status_pembayaran TEXT DEFAULT 'Belum Bayar',
            tanggal_masuk TEXT NOT NULL,
            tanggal_selesai TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()

    # Tabel pengguna (users) & otorisasi role (Superadmin, Admin, Teknisi, Mitra)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            fullname TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'admin',
            phone TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            approved_by TEXT DEFAULT '',
            approved_at TEXT DEFAULT '',
            notes TEXT DEFAULT ''
        )
    ''')
    conn.commit()

    # Seed akun Superadmin utama jika belum ada
    cursor.execute("SELECT COUNT(*) FROM users WHERE role = 'superadmin'")
    if cursor.fetchone()[0] == 0:
        cursor.execute('''
            INSERT INTO users (username, fullname, password_hash, role, phone, status, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', ('superadmin', 'Super Admin (Owner)', hash_password('super123'), 'superadmin', '0812-9876-5432', 'active', 'Akun Utama Master Toko'))
        conn.commit()

    # Seed akun Admin kasir bawaan jika belum ada
    cursor.execute("SELECT COUNT(*) FROM users WHERE username = 'admin'")
    if cursor.fetchone()[0] == 0:
        cursor.execute('''
            INSERT INTO users (username, fullname, password_hash, role, phone, status, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', ('admin', 'Kasir / Admin Toko', hash_password('admin123'), 'admin', '', 'active', 'Akun Kasir Bawaan Toko'))
        conn.commit()

    # Migrasi kolom teknisi_nama pada services
    cursor.execute("PRAGMA table_info(services)")
    s_cols_check = [col[1] for col in cursor.fetchall()]
    if "teknisi_nama" not in s_cols_check:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN teknisi_nama TEXT DEFAULT ''")
            conn.commit()
        except Exception:
            pass
    if "teknisi_nama_2" not in s_cols_check:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN teknisi_nama_2 TEXT DEFAULT ''")
            conn.commit()
            print("[INFO] Kolom 'teknisi_nama_2' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi teknisi_nama_2: {e}")

    # Migrasi kolom catatan jika tabel sudah ada dari versi sebelumnya
    cursor.execute("PRAGMA table_info(transactions)")
    cols = [col[1] for col in cursor.fetchall()]
    if "catatan" not in cols:
        try:
            cursor.execute("ALTER TABLE transactions ADD COLUMN catatan TEXT DEFAULT ''")
            conn.commit()
            print("[INFO] Kolom 'catatan' berhasil ditambahkan ke tabel transactions.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi kolom catatan: {e}")
    if "service_id" not in cols:
        try:
            cursor.execute("ALTER TABLE transactions ADD COLUMN service_id INTEGER DEFAULT NULL")
            conn.commit()
            print("[INFO] Kolom 'service_id' berhasil ditambahkan ke tabel transactions.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi kolom service_id: {e}")

    # Migrasi kolom sparepart & metode bayar pada services
    cursor.execute("PRAGMA table_info(services)")
    s_cols = [col[1] for col in cursor.fetchall()]
    if "sparepart_nama" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN sparepart_nama TEXT DEFAULT ''")
            conn.commit()
        except Exception as e:
            print(f"[WARNING] Gagal migrasi sparepart_nama: {e}")
    if "sparepart_biaya" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN sparepart_biaya REAL DEFAULT 0")
            conn.commit()
        except Exception as e:
            print(f"[WARNING] Gagal migrasi sparepart_biaya: {e}")
    if "metode_pembayaran" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN metode_pembayaran TEXT DEFAULT 'Tunai'")
            conn.commit()
        except Exception as e:
            print(f"[WARNING] Gagal migrasi metode_pembayaran: {e}")
    if "mitra_nama" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN mitra_nama TEXT DEFAULT ''")
            conn.commit()
            print("[INFO] Kolom 'mitra_nama' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi mitra_nama: {e}")
    if "created_by" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN created_by TEXT DEFAULT ''")
            conn.commit()
            print("[INFO] Kolom 'created_by' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi created_by: {e}")

    # Migrasi kolom updated_at pada services
    if "updated_at" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN updated_at TEXT DEFAULT ''")
            cursor.execute("UPDATE services SET updated_at = COALESCE(NULLIF(created_at, ''), CURRENT_TIMESTAMP)")
            conn.commit()
            print("[INFO] Kolom 'updated_at' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi updated_at pada services: {e}")

    # Default setting pembagian komisi teknisi pendamping
    try:
        cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ('shareTeknisiPendamping', '50'))
        conn.commit()
    except Exception:
        pass

    # Migrasi kolom garansi pada services
    if "garansi" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN garansi TEXT DEFAULT '7 Hari'")
            cursor.execute("UPDATE services SET garansi = '7 Hari' WHERE garansi IS NULL OR garansi = ''")
            conn.commit()
            print("[INFO] Kolom 'garansi' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi garansi pada services: {e}")

    # Migrasi kolom imei_sn pada services
    if "imei_sn" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN imei_sn TEXT DEFAULT ''")
            conn.commit()
            print("[INFO] Kolom 'imei_sn' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi imei_sn: {e}")

    # Migrasi kolom passcode pada services
    if "passcode" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN passcode TEXT DEFAULT ''")
            conn.commit()
            print("[INFO] Kolom 'passcode' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi passcode: {e}")

    # Migrasi kolom tanggal_diambil pada services (memisahkan tanggal selesai servis vs tanggal pengambilan unit)
    if "tanggal_diambil" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN tanggal_diambil TEXT DEFAULT ''")
            conn.commit()
            print("[INFO] Kolom 'tanggal_diambil' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi tanggal_diambil: {e}")

    # Migrasi kolom tanggal_dikerjakan pada services (mencatat kapan teknisi mulai mengerjakan unit)
    if "tanggal_dikerjakan" not in s_cols:
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN tanggal_dikerjakan TEXT DEFAULT ''")
            conn.commit()
            print("[INFO] Kolom 'tanggal_dikerjakan' berhasil ditambahkan ke tabel services.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi tanggal_dikerjakan: {e}")

    # Backfill aman untuk tiket lama berstatus Diambil yang belum punya tanggal_diambil
    try:
        cursor.execute('''
            UPDATE services
            SET tanggal_diambil = COALESCE(
                NULLIF((SELECT t.tanggal FROM transactions t WHERE t.service_id = services.id ORDER BY t.id DESC LIMIT 1), ''),
                NULLIF(tanggal_selesai, ''),
                tanggal_masuk
            )
            WHERE status_servis = 'Diambil' AND (tanggal_diambil IS NULL OR TRIM(tanggal_diambil) = '')
        ''')
        cursor.execute('''
            UPDATE services
            SET tanggal_dikerjakan = COALESCE(NULLIF(substr(updated_at, 1, 10), ''), tanggal_masuk)
            WHERE status_servis = 'Sedang Dikerjakan' AND (tanggal_dikerjakan IS NULL OR TRIM(tanggal_dikerjakan) = '')
        ''')
        conn.commit()
    except Exception as e:
        print(f"[WARNING] Gagal backfill tanggal status: {e}")

    # Migrasi kolom updated_at & created_at pada transactions
    cursor.execute("PRAGMA table_info(transactions)")
    tx_cols = [col[1] for col in cursor.fetchall()]
    if "updated_at" not in tx_cols:
        try:
            cursor.execute("ALTER TABLE transactions ADD COLUMN updated_at TEXT DEFAULT ''")
            cursor.execute("UPDATE transactions SET updated_at = tanggal || ' 12:00:00'")
            conn.commit()
            print("[INFO] Kolom 'updated_at' berhasil ditambahkan ke tabel transactions.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi updated_at pada transactions: {e}")
    if "created_at" not in tx_cols:
        try:
            cursor.execute("ALTER TABLE transactions ADD COLUMN created_at TEXT DEFAULT ''")
            cursor.execute("UPDATE transactions SET created_at = tanggal || ' 12:00:00'")
            conn.commit()
            print("[INFO] Kolom 'created_at' berhasil ditambahkan ke tabel transactions.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi created_at pada transactions: {e}")

    # Migrasi kolom pos_kas pada transactions (Master Kas: 'umum', 'aset', 'owner', 'investor', 'bonus')
    if "pos_kas" not in tx_cols:
        try:
            cursor.execute("ALTER TABLE transactions ADD COLUMN pos_kas TEXT DEFAULT 'umum'")
            cursor.execute("UPDATE transactions SET pos_kas = 'umum' WHERE pos_kas IS NULL OR pos_kas = ''")
            conn.commit()
            print("[INFO] Kolom 'pos_kas' berhasil ditambahkan ke tabel transactions.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi pos_kas pada transactions: {e}")

    # Migrasi kolom updated_at pada users
    cursor.execute("PRAGMA table_info(users)")
    usr_cols = [col[1] for col in cursor.fetchall()]
    if "updated_at" not in usr_cols:
        try:
            cursor.execute("ALTER TABLE users ADD COLUMN updated_at TEXT DEFAULT ''")
            cursor.execute("UPDATE users SET updated_at = COALESCE(NULLIF(created_at, ''), CURRENT_TIMESTAMP)")
            conn.commit()
            print("[INFO] Kolom 'updated_at' berhasil ditambahkan ke tabel users.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi updated_at pada users: {e}")

    # Migrasi kolom persen_jasa pada users (default 20.0%)
    if "persen_jasa" not in usr_cols:
        try:
            cursor.execute("ALTER TABLE users ADD COLUMN persen_jasa REAL DEFAULT 20.0")
            cursor.execute("UPDATE users SET persen_jasa = 20.0 WHERE persen_jasa IS NULL")
            conn.commit()
            print("[INFO] Kolom 'persen_jasa' berhasil ditambahkan ke tabel users.")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi persen_jasa pada users: {e}")

    # Seed default persentase jasa teknisi pada tabel settings
    cursor.execute("SELECT COUNT(*) FROM settings WHERE key = 'persen_jasa_default'")
    if cursor.fetchone()[0] == 0:
        cursor.execute("INSERT INTO settings (key, value) VALUES ('persen_jasa_default', '20')")
        conn.commit()

    # Migrasi otomatis dari transactions.json lama jika database masih kosong
    cursor.execute("SELECT COUNT(*) FROM transactions")
    count = cursor.fetchone()[0]
    if count == 0 and os.path.exists(OLD_DATA_FILE):
        try:
            with open(OLD_DATA_FILE, 'r', encoding='utf-8') as f:
                old_data = json.load(f)
                for t in old_data:
                    cursor.execute('''
                        INSERT INTO transactions (tanggal, omset, spp, opp, jasa, hasil, catatan)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        t.get('tanggal', ''),
                        float(t.get('omset', 0) or 0),
                        float(t.get('spp', 0) or 0),
                        float(t.get('opp', 0) or 0),
                        float(t.get('jasa', 0) or 0),
                        float(t.get('hasil', 0) or 0),
                        str(t.get('catatan', '') or '')
                    ))
            conn.commit()
            print("[INFO] Berhasil mengimpor data lama dari transactions.json ke pembukuan.db")
        except Exception as e:
            print(f"[WARNING] Gagal migrasi data lama: {e}")

    auto_insert_daily_locked_opp(cursor, conn)
    conn.close()

def auto_insert_daily_locked_opp(cursor, conn):
    """
    Otomatis mencatat pengeluaran operasional toko (Opp) yang sudah dikunci
    ke riwayat buku toko (transactions) setiap hari baru jika belum tercatat.
    """
    try:
        cursor.execute("SELECT value FROM settings WHERE key = 'is_opp_locked'")
        row_lock = cursor.fetchone()
        is_locked = (row_lock and str(row_lock[0]).strip().lower() == 'true')
        if not is_locked:
            return

        cursor.execute("SELECT value FROM settings WHERE key = 'locked_opp_value'")
        row_val = cursor.fetchone()
        opp_val = float(row_val[0]) if (row_val and row_val[0]) else 0.0
        if opp_val <= 0:
            return

        today_str = datetime.date.today().strftime('%Y-%m-%d')
        # Cek apakah sudah ada catatan operasional toko harian pada tanggal hari ini
        cursor.execute("""
            SELECT id FROM transactions 
            WHERE tanggal = ? AND (catatan LIKE '%Operasional Toko Harian%' OR (opp = ? AND omset = 0 AND spp = 0 AND jasa = 0))
        """, (today_str, opp_val))
        row_exist = cursor.fetchone()

        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not row_exist:
            cursor.execute("""
                INSERT INTO transactions (tanggal, omset, spp, opp, jasa, hasil, catatan, service_id, created_at, updated_at, pos_kas)
                VALUES (?, 0, 0, ?, 0, ?, 'Operasional Toko Harian (Otomatis)', NULL, ?, ?, 'umum')
            """, (today_str, opp_val, -opp_val, now_str, now_str))
            conn.commit()
            print(f"[INFO] Auto-insert Opp Toko Harian Rp {opp_val:,.0f} untuk tanggal {today_str}.")
        else:
            # Jika ada catatan otomatis tapi nominalnya berbeda dari locked_opp_value terkini, perbarui
            cursor.execute("""
                UPDATE transactions 
                SET opp = ?, hasil = -?, updated_at = ?
                WHERE tanggal = ? AND catatan = 'Operasional Toko Harian (Otomatis)' AND opp != ?
            """, (opp_val, opp_val, now_str, today_str, opp_val))
            if cursor.rowcount > 0:
                conn.commit()
    except Exception as e:
        print(f"[WARNING] Gagal auto-insert Opp Toko Harian: {e}")

def generate_service_code(cursor):
    """Generate kode servis otomatis format: SRV-YYYYMMDD-001"""
    today_str = datetime.date.today().strftime("%Y%m%d")
    prefix = f"SRV-{today_str}-"
    cursor.execute("SELECT kode_servis FROM services WHERE kode_servis LIKE ? ORDER BY id DESC LIMIT 1", (f"{prefix}%",))
    row = cursor.fetchone()
    if row and row[0]:
        last_code = row[0]
        try:
            last_num = int(last_code.split("-")[-1])
            new_num = last_num + 1
        except Exception:
            new_num = 1
    else:
        new_num = 1
    return f"{prefix}{new_num:03d}"

def capitalize_words(text):
    """Mengubah huruf pertama setiap kata menjadi huruf besar (Title Case)"""
    if not text or not isinstance(text, str):
        return text
    import re
    return re.sub(r'(?:^|[\s\-\/\(\[\{\.\,\:\;])([a-z])', lambda m: m.group(0).upper(), text)

def auto_save_customer(cursor, nama, no_hp, alamat=""):
    """Simpan atau perbarui data pelanggan otomatis ke tabel customers"""
    nama = capitalize_words(nama.strip())
    no_hp = no_hp.strip()
    alamat = capitalize_words(alamat.strip()) if alamat else ""
    if not nama:
        return None
    # Kunci: Cegah penyimpanan nama pelanggan yang mengandung kata 'user' (case-insensitive)
    import re
    if re.search(r'user', nama, re.IGNORECASE):
        return None

    cursor.execute("SELECT id, total_servis FROM customers WHERE (nama = ? AND no_hp = ?) OR (no_hp != '' AND no_hp = ?)", (nama, no_hp, no_hp))
    cust = cursor.fetchone()
    if cust:
        cust_id = cust[0]
        total = (cust[1] or 0) + 1
        cursor.execute("UPDATE customers SET nama = ?, no_hp = ?, total_servis = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (nama, no_hp, total, cust_id))
        return cust_id
    else:
        cursor.execute("INSERT INTO customers (nama, no_hp, alamat, total_servis) VALUES (?, ?, ?, 1)", (nama, no_hp, alamat))
        return cursor.lastrowid

def make_db_backup(prefix="pembukuan_pre_sync"):
    """Buat salinan backup pembukuan.db secara aman menggunakan SQLite backup API"""
    try:
        if not os.path.exists(BACKUP_DIR):
            os.makedirs(BACKUP_DIR, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_filename = f"{prefix}_{ts}.db"
        backup_path = os.path.join(BACKUP_DIR, backup_filename)

        src_conn = sqlite3.connect(DB_FILE)
        dst_conn = sqlite3.connect(backup_path)
        src_conn.backup(dst_conn)
        dst_conn.close()
        src_conn.close()

        # Bersihkan backup lama jika melebihi batas simpan (maksimal 40 snapshot)
        try:
            all_backups = sorted([f for f in os.listdir(BACKUP_DIR) if f.startswith("pembukuan_") and f.endswith(".db")])
            if len(all_backups) > 40:
                for old_f in all_backups[:-40]:
                    try:
                        os.remove(os.path.join(BACKUP_DIR, old_f))
                    except Exception:
                        pass
        except Exception:
            pass

        return backup_filename
    except Exception as e:
        print(f"[WARNING] Gagal membuat backup database otomatis: {e}")
        return None

def get_peer_url(cursor=None):
    """Mendapatkan URL server peer (Ubuntu 192.168.1.8 atau PC Lokal 192.168.1.50)"""
    if cursor:
        try:
            cursor.execute("SELECT value FROM settings WHERE key = 'sync_peer_url'")
            row = cursor.fetchone()
            if row and row[0] and row[0].strip():
                val = row[0].strip().rstrip('/')
                # Jika di Linux (Ubuntu), jangan biarkan mengarah ke diri sendiri (192.168.1.8 / localhost)
                if (os.name != 'nt') and ('192.168.1.8' in val or 'localhost' in val or '127.0.0.1' in val):
                    return "http://192.168.1.50:8080"
                return val
        except Exception:
            pass

    env_peer = os.environ.get("SYNC_PEER_URL", "").strip()
    if env_peer:
        return env_peer.rstrip('/')

    # Auto-detect berdasarkan OS & platform
    if os.name == 'nt' or 'win' in sys.platform.lower():
        return "http://192.168.1.8:8080"
    else:
        return "http://192.168.1.50:8080"

ACTIVE_PRINTER_AGENTS = {}
ACTIVE_PRINTER_AGENTS_BY_IP = {}
PAIRING_CODES = {}          # 6-digit code -> {"device_id": did, "expires": ts}
PRINTER_JOB_QUEUES = {}     # device_id -> [job, ...]
PRINTER_JOB_RESULTS = {}    # job_id -> result_dict

def get_real_client_ip(handler):
    """Mendapatkan alamat IP asli klien, mendukung Cloudflare Tunnel (CF-Connecting-IP) dan reverse proxy"""
    cf_ip = handler.headers.get("CF-Connecting-IP")
    if cf_ip:
        return cf_ip.strip()
    xff = handler.headers.get("X-Forwarded-For")
    if xff:
        return xff.split(",")[0].strip()
    x_real = handler.headers.get("X-Real-IP")
    if x_real:
        return x_real.strip()
    return handler.client_address[0]

def get_agent_for_request(device_id=None, client_ip=None):
    now = time.time()
    if device_id and device_id in ACTIVE_PRINTER_AGENTS:
        ag = ACTIVE_PRINTER_AGENTS[device_id]
        if now - ag.get("last_seen", 0) < 180:
            return ag
    if client_ip and client_ip in ACTIVE_PRINTER_AGENTS_BY_IP:
        if client_ip not in ("127.0.0.1", "localhost", "::1"):
            ag = ACTIVE_PRINTER_AGENTS_BY_IP[client_ip]
            if now - ag.get("last_seen", 0) < 180:
                return ag
    return None

def queue_and_wait_for_job(device_id, endpoint, data_dict, timeout=8.0):
    """Menempatkan print job ke antrean agen PC klien dan menunggu respon cetak selesai (NAT traversal)"""
    job_id = f"job_{int(time.time() * 1000)}_{random.randint(100, 999)}"
    job = {
        "job_id": job_id,
        "endpoint": endpoint,
        "type": data_dict.get("type", "receipt"),
        "printer_name": data_dict.get("printer_name"),
        "paper_width": data_dict.get("paper_width"),
        "data": data_dict,
        "created_at": time.time()
    }
    PRINTER_JOB_QUEUES.setdefault(device_id, []).append(job)

    start_t = time.time()
    while time.time() - start_t < timeout:
        if job_id in PRINTER_JOB_RESULTS:
            res = PRINTER_JOB_RESULTS.pop(job_id)
            return res
        time.sleep(0.2)

    return {
        "success": False,
        "message": "Print job telah dikirim ke agen PC Anda tetapi respon belum diterima (timeout). Pastikan jendela KasToko Printer Agent di komputer Anda tetap terbuka."
    }

def forward_print_to_peer(endpoint, post_data_bytes, device_id=None, client_ip=None, is_public_req=False):
    """Meneruskan request cetak dari server Linux ke hardware agent di PC klien atau server Windows kasir"""
    data_dict = {}
    try:
        data_dict = json.loads(post_data_bytes.decode('utf-8'))
    except Exception:
        pass

    target_dev_id = device_id or data_dict.get("device_id")

    # 1. Coba teruskan via antrean Job Queue ke agen PC klien (BEBAS NAT / FIREWALL / MIXED CONTENT)
    ag = get_agent_for_request(target_dev_id, client_ip)
    if ag and target_dev_id:
        return queue_and_wait_for_job(target_dev_id, endpoint, data_dict, timeout=8.0)

    # 2. Jika request memiliki device_id tertentu tetapi agennya belum aktif:
    if target_dev_id:
        raise RuntimeError("Tool KasToko Printer Agent belum aktif di komputer Anda. Silakan jalankan 'Jalankan_Printer_Agent.bat' di komputer Anda agar dapat mencetak langsung.")

    # 3. Fallback ke Windows kasir utama (192.168.1.50) HANYA untuk akses dari LAN lokal toko (bukan dari internet)
    if is_public_req:
        raise RuntimeError("Printer belum terhubung di PC ini. Silakan unduh & jalankan KasToko Printer Agent di komputer ini.")

    is_local_lan = (client_ip and (client_ip.startswith("192.168.") or client_ip.startswith("10.") or client_ip.startswith("172.16.") or client_ip in ("127.0.0.1", "localhost")))
    if not is_local_lan:
        raise RuntimeError("Printer belum terhubung di PC ini. Silakan unduh & jalankan KasToko Printer Agent di komputer ini.")

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    peer_url = get_peer_url(cursor)
    conn.close()

    if not peer_url:
        raise RuntimeError("Printer hardware di PC ini belum terdeteksi. Silakan jalankan KasToko Printer Agent.")

    target_url = f"{peer_url.rstrip('/')}{endpoint}"
    req = urllib.request.Request(
        target_url,
        data=post_data_bytes,
        headers={'Content-Type': 'application/json', 'User-Agent': 'KasTokoPrinterForwarder/1.0'},
        method='POST'
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode('utf-8'))

def get_sync_export_data():
    """Mengambil seluruh data pembukuan, servis, pelanggan, users, dan settings dalam format JSON standar"""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # 1. Services
    cursor.execute("SELECT * FROM services ORDER BY id ASC")
    services = [dict(r) for r in cursor.fetchall()]

    # 2. Transactions (dilengkapi kode_servis jika terkait dengan tiket servis)
    cursor.execute('''
        SELECT t.*, s.kode_servis as service_kode
        FROM transactions t
        LEFT JOIN services s ON t.service_id = s.id
        ORDER BY t.id ASC
    ''')
    transactions = [dict(r) for r in cursor.fetchall()]

    # 3. Customers
    cursor.execute("SELECT * FROM customers ORDER BY id ASC")
    customers = [dict(r) for r in cursor.fetchall()]

    # 4. Users (kecuali password plaintext, password_hash aman disertakan)
    cursor.execute("SELECT id, username, fullname, password_hash, role, phone, status, created_at, approved_by, approved_at, notes, updated_at, COALESCE(persen_jasa, 20.0) as persen_jasa FROM users ORDER BY id ASC")
    users = [dict(r) for r in cursor.fetchall()]

    # 5. Settings (kecuali sync_peer_url agar masing-masing node punya peer target sendiri)
    cursor.execute("SELECT key, value FROM settings")
    settings = {r["key"]: r["value"] for r in cursor.fetchall() if r["key"] != "sync_peer_url"}

    conn.close()
    return {
        "services": services,
        "transactions": transactions,
        "customers": customers,
        "users": users,
        "settings": settings,
        "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }

def execute_smart_merge(remote_data):
    """
    Melakukan smart merge data dari remote ke database lokal.
    Aturan konflik: Data dengan inputan / updated_at terakhir (paling baru) yang menang.
    Data yang belum ada di lokal otomatis ditambahkan (INSERT).
    """
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    stats = {
        "services_inserted": 0,
        "services_updated": 0,
        "transactions_inserted": 0,
        "transactions_updated": 0,
        "customers_inserted": 0,
        "customers_updated": 0,
        "users_inserted": 0,
        "users_updated": 0,
        "settings_updated": 0
    }

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 1. MERGE CUSTOMERS
    remote_customers = remote_data.get("customers", [])
    for rc in remote_customers:
        nama = str(rc.get("nama") or "").strip()
        no_hp = str(rc.get("no_hp") or "").strip()
        alamat = str(rc.get("alamat") or "").strip()
        r_total = int(rc.get("total_servis") or 1)
        r_updated = str(rc.get("updated_at") or rc.get("created_at") or "")

        if not nama:
            continue

        if no_hp:
            cursor.execute("SELECT * FROM customers WHERE no_hp = ?", (no_hp,))
        else:
            cursor.execute("SELECT * FROM customers WHERE nama = ?", (nama,))
        lc = cursor.fetchone()

        if not lc:
            cursor.execute('''
                INSERT INTO customers (nama, no_hp, alamat, total_servis, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (nama, no_hp, alamat, r_total, rc.get("created_at") or now_str, r_updated or now_str))
            stats["customers_inserted"] += 1
        else:
            l_updated = str(lc["updated_at"] or lc["created_at"] or "")
            l_total = int(lc["total_servis"] or 0)
            max_total = max(l_total, r_total)
            if r_updated > l_updated:
                cursor.execute('''
                    UPDATE customers SET
                        nama = ?,
                        no_hp = ?,
                        alamat = CASE WHEN ? != '' THEN ? ELSE alamat END,
                        total_servis = ?,
                        updated_at = ?
                    WHERE id = ?
                ''', (nama, no_hp, alamat, alamat, max_total, r_updated, lc["id"]))
                stats["customers_updated"] += 1
            elif max_total > l_total:
                cursor.execute("UPDATE customers SET total_servis = ? WHERE id = ?", (max_total, lc["id"]))

    # 2. MERGE SERVICES
    remote_services = remote_data.get("services", [])
    for rs in remote_services:
        kode_servis = str(rs.get("kode_servis") or "").strip()
        if not kode_servis:
            continue

        r_updated = str(rs.get("updated_at") or rs.get("created_at") or "")
        r_created = str(rs.get("created_at") or rs.get("tanggal_masuk") or now_str)

        cust_id = None
        c_nama = str(rs.get("nama_pelanggan") or "").strip()
        c_hp = str(rs.get("no_hp") or "").strip()
        if c_hp:
            cursor.execute("SELECT id FROM customers WHERE no_hp = ?", (c_hp,))
        elif c_nama:
            cursor.execute("SELECT id FROM customers WHERE nama = ?", (c_nama,))
        crow = cursor.fetchone()
        if crow:
            cust_id = crow[0]

        cursor.execute("SELECT * FROM services WHERE kode_servis = ?", (kode_servis,))
        ls = cursor.fetchone()

        if not ls:
            cursor.execute('''
                INSERT INTO services (
                    kode_servis, customer_id, nama_pelanggan, no_hp,
                    jenis_perangkat, merk_model, keluhan, catatan_teknisi,
                    menu_servis, status_servis, estimasi_biaya, biaya_akhir,
                    status_pembayaran, sparepart_nama, sparepart_biaya,
                    metode_pembayaran, teknisi_nama, teknisi_nama_2, mitra_nama, created_by,
                    tanggal_masuk, tanggal_dikerjakan, tanggal_selesai, tanggal_diambil, garansi, imei_sn, passcode, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                kode_servis, cust_id, rs.get("nama_pelanggan", ""), rs.get("no_hp", ""),
                rs.get("jenis_perangkat", ""), rs.get("merk_model", ""), rs.get("keluhan", ""),
                rs.get("catatan_teknisi", ""), rs.get("menu_servis", ""), rs.get("status_servis", "Baru"),
                float(rs.get("estimasi_biaya") or 0), float(rs.get("biaya_akhir") or 0),
                rs.get("status_pembayaran", "Belum Bayar"), rs.get("sparepart_nama", ""),
                float(rs.get("sparepart_biaya") or 0), rs.get("metode_pembayaran", "Tunai"),
                rs.get("teknisi_nama", ""), rs.get("teknisi_nama_2", ""), rs.get("mitra_nama", ""), rs.get("created_by", ""),
                rs.get("tanggal_masuk", ""), rs.get("tanggal_dikerjakan", ""), rs.get("tanggal_selesai", ""), rs.get("tanggal_diambil", ""),
                rs.get("garansi", "7 Hari") or "7 Hari",
                rs.get("imei_sn", ""),
                rs.get("passcode", ""),
                r_created, r_updated or now_str
            ))
            stats["services_inserted"] += 1
        else:
            l_updated = str(ls["updated_at"] or ls["created_at"] or "")
            status_order = {'Diambil': 4, 'Selesai': 3, 'Instan': 3, 'Proses': 2, 'Claim Garansi': 1, 'Pending': 1, 'Baru': 1, 'Batal': 0}
            r_status_val = status_order.get(rs.get("status_servis"), 0)
            l_status_val = status_order.get(ls["status_servis"], 0)

            if r_updated > l_updated or (r_updated == l_updated and r_status_val > l_status_val):
                r_status_str = str(rs.get("status_servis") or "Baru")
                r_dikerjakan_str = str(rs.get("tanggal_dikerjakan") or "")
                r_diambil_str = str(rs.get("tanggal_diambil") or "")
                cursor.execute('''
                    UPDATE services SET
                        customer_id = COALESCE(?, customer_id),
                        nama_pelanggan = ?,
                        no_hp = ?,
                        jenis_perangkat = ?,
                        merk_model = ?,
                        keluhan = ?,
                        catatan_teknisi = ?,
                        menu_servis = ?,
                        status_servis = ?,
                        estimasi_biaya = ?,
                        biaya_akhir = ?,
                        status_pembayaran = ?,
                        sparepart_nama = ?,
                        sparepart_biaya = ?,
                        metode_pembayaran = ?,
                        teknisi_nama = CASE WHEN ? != '' THEN ? ELSE teknisi_nama END,
                        teknisi_nama_2 = CASE WHEN ? != '' THEN ? ELSE COALESCE(teknisi_nama_2,'') END,
                        mitra_nama = CASE WHEN ? != '' THEN ? ELSE mitra_nama END,
                        created_by = CASE WHEN ? != '' THEN ? ELSE created_by END,
                        tanggal_masuk = ?,
                        tanggal_dikerjakan = CASE WHEN ? != '' THEN ? ELSE COALESCE(tanggal_dikerjakan, '') END,
                        tanggal_selesai = CASE WHEN ? != '' THEN ? ELSE tanggal_selesai END,
                        tanggal_diambil = CASE WHEN ? != '' THEN ? WHEN ? = 'Diambil' THEN COALESCE(tanggal_diambil, '') ELSE '' END,
                        garansi = COALESCE(NULLIF(?, ''), garansi),
                        imei_sn = ?,
                        passcode = ?,
                        updated_at = ?
                    WHERE id = ?
                ''', (
                    cust_id, rs.get("nama_pelanggan", ""), rs.get("no_hp", ""),
                    rs.get("jenis_perangkat", ""), rs.get("merk_model", ""), rs.get("keluhan", ""),
                    rs.get("catatan_teknisi", ""), rs.get("menu_servis", ""), r_status_str,
                    float(rs.get("estimasi_biaya") or 0), float(rs.get("biaya_akhir") or 0),
                    rs.get("status_pembayaran", "Belum Bayar"), rs.get("sparepart_nama", ""),
                    float(rs.get("sparepart_biaya") or 0), rs.get("metode_pembayaran", "Tunai"),
                    rs.get("teknisi_nama", ""), rs.get("teknisi_nama", ""),
                    rs.get("teknisi_nama_2", ""), rs.get("teknisi_nama_2", ""),
                    rs.get("mitra_nama", ""), rs.get("mitra_nama", ""),
                    rs.get("created_by", ""), rs.get("created_by", ""),
                    rs.get("tanggal_masuk", ""), r_dikerjakan_str, r_dikerjakan_str,
                    rs.get("tanggal_selesai", ""), rs.get("tanggal_selesai", ""),
                    r_diambil_str, r_diambil_str, r_status_str,
                    rs.get("garansi", "7 Hari") or "7 Hari",
                    rs.get("imei_sn", ""),
                    rs.get("passcode", ""),
                    r_updated, ls["id"]
                ))
                stats["services_updated"] += 1

    # 3. MERGE TRANSACTIONS
    remote_transactions = remote_data.get("transactions", [])
    seen_matched_tx_ids = set()
    for rt in remote_transactions:
        t_tanggal = str(rt.get("tanggal") or "").strip()
        t_omset = float(rt.get("omset") or 0)
        t_spp = float(rt.get("spp") or 0)
        t_opp = float(rt.get("opp") or 0)
        t_jasa = float(rt.get("jasa") or 0)
        t_hasil = float(rt.get("hasil") or 0)
        t_catatan = str(rt.get("catatan") or "").strip()
        t_pos_kas = str(rt.get("pos_kas") or "umum").strip().lower()
        t_srv_kode = str(rt.get("service_kode") or "").strip()
        r_updated = str(rt.get("updated_at") or rt.get("created_at") or f"{t_tanggal} 12:00:00")
        r_created = str(rt.get("created_at") or f"{t_tanggal} 12:00:00")

        if not t_tanggal:
            continue

        local_service_id = None
        if t_srv_kode:
            cursor.execute("SELECT id FROM services WHERE kode_servis = ?", (t_srv_kode,))
            srow = cursor.fetchone()
            if srow:
                local_service_id = srow[0]

        lt = None
        if local_service_id:
            cursor.execute("SELECT * FROM transactions WHERE service_id = ?", (local_service_id,))
            lt = cursor.fetchone()
        else:
            # 1. Pencocokan case-insensitive berdasarkan tanggal & catatan
            if t_catatan:
                cursor.execute("""
                    SELECT * FROM transactions 
                    WHERE service_id IS NULL 
                      AND tanggal = ? 
                      AND TRIM(catatan) = TRIM(?) COLLATE NOCASE
                """, (t_tanggal, t_catatan))
                candidates = cursor.fetchall()
                for cand in candidates:
                    if cand["id"] not in seen_matched_tx_ids:
                        lt = cand
                        break

            # 2. Jika catatan kosong di kedua sisi
            if not lt and not t_catatan:
                cursor.execute("""
                    SELECT * FROM transactions 
                    WHERE service_id IS NULL 
                      AND tanggal = ? 
                      AND (catatan IS NULL OR TRIM(catatan) = '')
                """, (t_tanggal,))
                candidates = cursor.fetchall()
                for cand in candidates:
                    if cand["id"] not in seen_matched_tx_ids:
                        lt = cand
                        break

            # 3. Fallback cerdas: Jika ada transaksi manual di tanggal sama dengan nominal identik (mencegah duplikasi SPP / Opp / Beban)
            if not lt and (t_omset != 0 or t_spp != 0 or t_opp != 0):
                cursor.execute("""
                    SELECT * FROM transactions 
                    WHERE service_id IS NULL 
                      AND tanggal = ? 
                      AND ABS(COALESCE(omset, 0) - ?) < 0.01
                      AND ABS(COALESCE(spp, 0) - ?) < 0.01
                      AND ABS(COALESCE(opp, 0) - ?) < 0.01
                """, (t_tanggal, t_omset, t_spp, t_opp))
                candidates = cursor.fetchall()
                for cand in candidates:
                    if cand["id"] not in seen_matched_tx_ids:
                        lt = cand
                        break

        if not lt:
            cursor.execute('''
                INSERT INTO transactions (tanggal, omset, spp, opp, jasa, hasil, catatan, service_id, created_at, updated_at, pos_kas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (t_tanggal, t_omset, t_spp, t_opp, t_jasa, t_hasil, t_catatan, local_service_id, r_created, r_updated, t_pos_kas))
            new_id = cursor.lastrowid
            seen_matched_tx_ids.add(new_id)
            stats["transactions_inserted"] += 1
        else:
            seen_matched_tx_ids.add(lt["id"])
            l_updated = str(lt["updated_at"] or lt["created_at"] or f"{lt['tanggal']} 12:00:00")
            if r_updated > l_updated:
                cursor.execute('''
                    UPDATE transactions SET
                        tanggal = ?,
                        omset = ?,
                        spp = ?,
                        opp = ?,
                        jasa = ?,
                        hasil = ?,
                        catatan = ?,
                        service_id = COALESCE(?, service_id),
                        pos_kas = CASE WHEN ? != '' AND ? != 'umum' THEN ? ELSE COALESCE(pos_kas, 'umum') END,
                        updated_at = ?
                    WHERE id = ?
                ''', (t_tanggal, t_omset, t_spp, t_opp, t_jasa, t_hasil, t_catatan, local_service_id, t_pos_kas, t_pos_kas, t_pos_kas, r_updated, lt["id"]))
                stats["transactions_updated"] += 1

    # 4. MERGE USERS
    remote_users = remote_data.get("users", [])
    for ru in remote_users:
        u_name = str(ru.get("username") or "").strip()
        if not u_name:
            continue
        cursor.execute("SELECT * FROM users WHERE username = ?", (u_name,))
        lu = cursor.fetchone()
        r_updated = str(ru.get("updated_at") or ru.get("created_at") or "")
        r_created = str(ru.get("created_at") or now_str)

        if not lu:
            cursor.execute('''
                INSERT INTO users (username, fullname, password_hash, role, phone, status, created_at, approved_by, approved_at, notes, updated_at, persen_jasa)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                u_name, ru.get("fullname", ""), ru.get("password_hash", ""), ru.get("role", "admin"),
                ru.get("phone", ""), ru.get("status", "pending"), r_created,
                ru.get("approved_by", ""), ru.get("approved_at", ""), ru.get("notes", ""), r_updated or now_str,
                float(ru.get("persen_jasa", 20.0) or 20.0)
            ))
            stats["users_inserted"] += 1
        else:
            l_updated = str(lu["updated_at"] or lu["created_at"] or "")
            if r_updated > l_updated:
                new_role = ru.get("role", lu["role"])
                if lu["role"] == "superadmin":
                    new_role = "superadmin"
                cursor.execute('''
                    UPDATE users SET
                        fullname = ?,
                        password_hash = CASE WHEN ? != '' THEN ? ELSE password_hash END,
                        role = ?,
                        phone = ?,
                        status = ?,
                        approved_by = ?,
                        approved_at = ?,
                        notes = ?,
                        persen_jasa = COALESCE(?, persen_jasa),
                        updated_at = ?
                    WHERE username = ?
                ''', (
                    ru.get("fullname", lu["fullname"]),
                    ru.get("password_hash", ""), ru.get("password_hash", ""),
                    new_role, ru.get("phone", lu["phone"]),
                    ru.get("status", lu["status"]),
                    ru.get("approved_by", lu["approved_by"]),
                    ru.get("approved_at", lu["approved_at"]),
                    ru.get("notes", lu["notes"]),
                    ru.get("persen_jasa"),
                    r_updated, u_name
                ))
                stats["users_updated"] += 1

    # 5. MERGE SETTINGS
    remote_settings = remote_data.get("settings", {})
    if isinstance(remote_settings, dict):
        for sk, sv in remote_settings.items():
            if sk in ("sync_peer_url",):
                continue
            cursor.execute("SELECT value FROM settings WHERE key = ?", (sk,))
            l_set = cursor.fetchone()
            if not l_set:
                cursor.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (sk, str(sv)))
                stats["settings_updated"] += 1
            elif (not l_set[0] or l_set[0] == '') and sv:
                cursor.execute("UPDATE settings SET value = ? WHERE key = ?", (str(sv), sk))
                stats["settings_updated"] += 1

    conn.commit()
    conn.close()
    return stats

def handle_bidirectional_sync(custom_peer_url=None):
    """
    Eksekusi sinkronisasi dua arah otomatis antara PC Lokal dan Server Ubuntu.
    1. Backup lokal
    2. Pull data dari peer -> Smart merge lokal
    3. Push data gabungan lokal ke peer -> Smart merge peer
    """
    backup_file = make_db_backup(prefix="pembukuan_pre_sync")

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    peer_url = custom_peer_url or get_peer_url(cursor)
    conn.close()

    peer_url = peer_url.rstrip('/')

    # 3. Ping peer untuk verifikasi koneksi jaringan LAN
    ping_url = f"{peer_url}/api/sync/ping"
    try:
        req = urllib.request.Request(ping_url, headers={'User-Agent': 'KasTokoSync/1.0'})
        with urllib.request.urlopen(req, timeout=4) as resp:
            ping_data = json.loads(resp.read().decode('utf-8'))
            if not ping_data.get("success"):
                raise Exception("Respon ping server peer tidak valid.")
    except Exception as e:
        return {
            "success": False,
            "message": f"Tidak dapat terhubung ke server target ({peer_url}). Pastikan server Ubuntu menyala dan berada dalam 1 jaringan Wi-Fi/LAN.",
            "error_detail": str(e),
            "peer_url": peer_url
        }

    # 4. PULL DATA DARI PEER
    export_url = f"{peer_url}/api/sync/export"
    try:
        req = urllib.request.Request(export_url, headers={'User-Agent': 'KasTokoSync/1.0'})
        with urllib.request.urlopen(req, timeout=20) as resp:
            remote_export = json.loads(resp.read().decode('utf-8'))
            if not remote_export.get("success"):
                raise Exception(remote_export.get("message", "Gagal export data dari peer."))
            remote_data = remote_export.get("data", {})
    except Exception as e:
        return {
            "success": False,
            "message": f"Gagal mengunduh (pull) data dari server {peer_url}: {e}",
            "peer_url": peer_url
        }

    # 5. LOCAL SMART MERGE
    pulled_stats = execute_smart_merge(remote_data)

    # 6. PUSH DATA GABUNGAN KE PEER
    merged_local_export = get_sync_export_data()
    import_url = f"{peer_url}/api/sync/import"
    try:
        payload = json.dumps({"data": merged_local_export}).encode('utf-8')
        req = urllib.request.Request(
            import_url,
            data=payload,
            headers={'Content-Type': 'application/json', 'User-Agent': 'KasTokoSync/1.0'},
            method='POST'
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            peer_import_resp = json.loads(resp.read().decode('utf-8'))
            if not peer_import_resp.get("success"):
                raise Exception(peer_import_resp.get("message", "Gagal import data di server peer."))
            pushed_stats = peer_import_resp.get("stats", {})
    except Exception as e:
        return {
            "success": False,
            "message": f"Data berhasil diperbarui di lokal, namun gagal mengirim (push) ke server {peer_url}: {e}",
            "pulled": pulled_stats,
            "peer_url": peer_url
        }

    return {
        "success": True,
        "message": f"Sinkronisasi database dua arah berhasil dengan server {peer_url}!",
        "peer_url": peer_url,
        "backup_created": backup_file,
        "pulled": pulled_stats,
        "pushed": pushed_stats,
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }

init_db()

class CustomHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIRECTORY, **kwargs)

    def end_headers(self):
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS, PUT, DELETE')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-Requested-With, Access-Control-Request-Private-Network')
        self.send_header('Access-Control-Allow-Private-Network', 'true')
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/api/sync/ping":
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            import socket
            res = {
                "success": True,
                "server": "KasToko",
                "hostname": socket.gethostname(),
                "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            self.wfile.write(json.dumps(res).encode('utf-8'))
            return

        elif path == "/api/printer-agent/code":
            dev_id = query.get("device_id", [None])[0]
            if not dev_id:
                dev_id = f"dev_{int(time.time()*1000)}"
            now = time.time()
            active_code = None
            for c, info in list(PAIRING_CODES.items()):
                if info.get("device_id") == dev_id and info.get("expires", 0) > now:
                    active_code = c
                    break
            if not active_code:
                active_code = str(random.randint(100000, 999999))
                PAIRING_CODES[active_code] = {"device_id": dev_id, "expires": now + 900}

            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"success": True, "code": active_code, "device_id": dev_id}).encode('utf-8'))
            return

        elif path == "/api/printer-agent/jobs":
            dev_id = query.get("device_id", [None])[0]
            pairing_code = query.get("pairing_code", [None])[0]
            if pairing_code and str(pairing_code) in PAIRING_CODES:
                dev_id = PAIRING_CODES[str(pairing_code)]["device_id"]

            if dev_id and dev_id in ACTIVE_PRINTER_AGENTS:
                ACTIVE_PRINTER_AGENTS[dev_id]["last_seen"] = time.time()

            job = None
            if dev_id and dev_id in PRINTER_JOB_QUEUES and len(PRINTER_JOB_QUEUES[dev_id]) > 0:
                job = PRINTER_JOB_QUEUES[dev_id].pop(0)

            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                "success": True,
                "has_job": (job is not None),
                "job": job
            }).encode('utf-8'))
            return

        elif path == "/api/download/printer-agent":
            import zipfile
            import io
            try:
                zip_buffer = io.BytesIO()
                tools_path = os.path.join(DIRECTORY, "tools")
                agent_ps1 = os.path.join(tools_path, "KasToko_Printer_Agent.ps1")
                agent_bat = os.path.join(tools_path, "Jalankan_Printer_Agent.bat")
                petunjuk = os.path.join(tools_path, "PETUNJUK_PENGGUNAAN.txt")

                target_dev_id = query.get("device_id", [None])[0] or ""
                if not target_dev_id:
                    target_dev_id = f"dev_{int(time.time()*1000)}"

                with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
                    if os.path.exists(agent_ps1):
                        zf.write(agent_ps1, "KasToko_Printer_Agent.ps1")
                    if os.path.exists(agent_bat):
                        zf.write(agent_bat, "Jalankan_Printer_Agent.bat")
                    if os.path.exists(petunjuk):
                        zf.write(petunjuk, "PETUNJUK_PENGGUNAAN.txt")

                    # Buat file config.json otomatis ter-pair dengan device_id browser klien ini
                    cfg_json = json.dumps({
                        "device_id": target_dev_id,
                        "central_server": "https://autocash.dhanzcell.my.id"
                    }, indent=2)
                    zf.writestr("config.json", cfg_json)

                zip_buffer.seek(0)
                zip_data = zip_buffer.getvalue()

                self.send_response(200)
                self.send_header('Content-Type', 'application/zip')
                self.send_header('Content-Disposition', 'attachment; filename="KasToko_Printer_Agent.zip"')
                self.send_header('Content-Length', str(len(zip_data)))
                self.end_headers()
                self.wfile.write(zip_data)
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))
            return

        elif path == "/api/sync/export":
            try:
                data = get_sync_export_data()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "data": data}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))
            return

        elif path == "/api/transactions":
            try:
                role_req = str(query.get('role', [None])[0] or '').strip().lower()
                if role_req in ('teknisi', 'mitra'):
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": True, "transactions": []}).encode('utf-8'))
                    return

                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                auto_insert_daily_locked_opp(cursor, conn)
                cursor.execute("SELECT id, tanggal, omset, spp, opp, jasa, hasil, catatan, service_id, created_at, updated_at, pos_kas FROM transactions ORDER BY id ASC")
                rows = cursor.fetchall()
                
                transactions = []
                for row in rows:
                    transactions.append({
                        "id": row["id"],
                        "tanggal": row["tanggal"],
                        "omset": float(row["omset"] or 0),
                        "spp": float(row["spp"] or 0),
                        "opp": float(row["opp"] or 0),
                        "jasa": float(row["jasa"] or 0),
                        "hasil": float(row["hasil"] or 0),
                        "catatan": row["catatan"] or "",
                        "service_id": row["service_id"] if "service_id" in row.keys() else None,
                        "created_at": row["created_at"] if "created_at" in row.keys() else "",
                        "updated_at": row["updated_at"] if "updated_at" in row.keys() else "",
                        "pos_kas": row["pos_kas"] if ("pos_kas" in row.keys() and row["pos_kas"]) else "umum"
                    })
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "transactions": transactions}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))


        elif path == "/api/settings":
            try:
                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT key, value FROM settings")
                rows = cursor.fetchall()
                
                settings = {}
                for row in rows:
                    settings[row["key"]] = row["value"]
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "settings": settings}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/backups":
            try:
                if not os.path.exists(BACKUP_DIR):
                    os.makedirs(BACKUP_DIR, exist_ok=True)
                
                files = []
                for f in os.listdir(BACKUP_DIR):
                    if f.endswith('.json'):
                        file_path = os.path.join(BACKUP_DIR, f)
                        files.append({
                            "filename": f,
                            "size": os.path.getsize(file_path),
                            "time": os.path.getmtime(file_path)
                        })
                files.sort(key=lambda x: x['time'], reverse=True)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "backups": files}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/logo":
            try:
                logo_path = os.path.join(DIRECTORY, "logo.ico")
                has_custom = os.path.exists(logo_path)
                mtime = int(os.path.getmtime(logo_path)) if has_custom else 0
                logo_url = f"/logo.ico?t={mtime}" if has_custom else "/default_logo.ico"

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "has_custom_logo": has_custom,
                    "logo_url": logo_url
                }).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/services":
            try:
                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                status_filter = query.get('status', [None])[0]
                search_q = query.get('q', [None])[0]

                sql = "SELECT * FROM services"
                clauses = []
                args = []
                if status_filter and status_filter != 'Semua':
                    clauses.append("status_servis = ?")
                    args.append(status_filter)
                if search_q:
                    clauses.append("(nama_pelanggan LIKE ? OR no_hp LIKE ? OR merk_model LIKE ? OR kode_servis LIKE ? OR keluhan LIKE ? OR imei_sn LIKE ? OR passcode LIKE ?)")
                    q_like = f"%{search_q}%"
                    args.extend([q_like, q_like, q_like, q_like, q_like, q_like, q_like])
                role_filter = str(query.get('role', [None])[0] or '').strip().lower()
                actor_filter = str(query.get('actor', [None])[0] or '').strip()
                username_filter = str(query.get('username', [None])[0] or '').strip()
                if role_filter == 'mitra' and actor_filter:
                    clauses.append("(mitra_nama = ? OR created_by = ?)")
                    args.extend([actor_filter, actor_filter])
                # Role teknisi: Tetap tampilkan semua riwayat servis (tidak dibatasi di SQL WHERE)
                if clauses:
                    sql += " WHERE " + " AND ".join(clauses)
                sql += " ORDER BY id DESC"

                cursor.execute(sql, args)
                rows = cursor.fetchall()
                services = [dict(row) for row in rows]
                conn.close()

                # Aturan Privasi Teknisi:
                # 1. Belum ada teknisi ambil servis (unassigned) -> HARGA TETAP DITAMPILKAN
                # 2. Servisan milik teknisi sendiri -> HARGA TETAP DITAMPILKAN
                # 3. Dikerjakan oleh teknisi lain -> ESTIMASI HARGA TIDAK TAMPAK (dimasking)
                if role_filter == 'teknisi':
                    actor_l = actor_filter.lower()
                    user_l = username_filter.lower()
                    for srv in services:
                        s_tek = (srv.get('teknisi_nama') or '').strip().lower()
                        s_crt = (srv.get('created_by') or '').strip().lower()
                        is_unassigned = not s_tek or s_tek in ('-', 'null')
                        is_my_srv = (s_tek == actor_l or s_tek == user_l or s_crt == user_l)
                        if is_unassigned:
                            # Belum ada teknisi ambil servis: harga tetap tampak
                            srv['is_other_tech_locked'] = False
                        elif is_my_srv:
                            # Tiket miliknya sendiri: harga tetap tampak
                            srv['is_other_tech_locked'] = False
                        else:
                            # Dikerjakan teknisi lain: estimasi harga TIDAK TAMPAK
                            srv['estimasi_biaya'] = 0
                            srv['biaya_akhir'] = 0
                            srv['sparepart_biaya'] = 0
                            srv['is_other_tech_locked'] = True

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "services": services}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/printers":
            try:
                printers = []
                def_printer = None
                source = "none"
                agent_name = ""

                # 1. Cek apakah ada agen printer aktif dari PC klien ini (via device_id atau IP klien)
                dev_id = query.get("device_id", [None])[0]
                client_ip = get_real_client_ip(self)
                ag = get_agent_for_request(dev_id, client_ip)
                if ag and ag.get("printers"):
                    printers = ag["printers"]
                    def_printer = ag.get("default")
                    source = "client_agent"
                    agent_name = ag.get("machine_name", "")

                # 2. Cek apakah request datang dari internet/publik (domain publik / Cloudflare Tunnel)
                host_val = self.headers.get("Host", "").lower()
                is_public_req = ("autocash.dhanzcell.my.id" in host_val or self.headers.get("CF-Connecting-IP") is not None)
                allow_peer = query.get("allow_peer", ["false"])[0] == "true"
                is_local = (not is_public_req) and (client_ip.startswith("192.168.") or client_ip.startswith("10.") or client_ip in ("127.0.0.1", "localhost"))

                # Jika akses dari internet/publik dan belum ada agen di PC ini, JANGAN PERNAH fallback ke printer toko kasir!
                if not printers and (not is_public_req) and (not dev_id or (allow_peer and is_local)):
                    # Coba deteksi printer lokal (Windows winspool di host server)
                    if printer_service and hasattr(printer_service, 'winspool') and printer_service.winspool:
                        printers = printer_service.get_installed_printers()
                        def_printer = printer_service.get_default_printer()
                        source = "local_server"

                    # Jika di server Linux/Ubuntu, hubungi Windows kasir utama toko
                    if not printers and (os.name != 'nt' or not (printer_service and getattr(printer_service, 'winspool', None))):
                        conn = sqlite3.connect(DB_FILE)
                        cursor = conn.cursor()
                        peer_url = get_peer_url(cursor)
                        conn.close()

                        if peer_url:
                            try:
                                req = urllib.request.Request(f"{peer_url}/api/printers", headers={'User-Agent': 'KasTokoPrinterBridge/1.0'})
                                with urllib.request.urlopen(req, timeout=2.5) as resp:
                                    peer_data = json.loads(resp.read().decode('utf-8'))
                                    if peer_data.get("success") and peer_data.get("printers"):
                                        printers = peer_data["printers"]
                                        def_printer = peer_data.get("default")
                                        source = "peer_windows"
                                        try:
                                            conn_c = sqlite3.connect(DB_FILE)
                                            cur_c = conn_c.cursor()
                                            cur_c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('cached_windows_printers', ?)", (json.dumps(printers),))
                                            if def_printer:
                                                cur_c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('cached_default_printer', ?)", (str(def_printer),))
                                            conn_c.commit()
                                            conn_c.close()
                                        except Exception:
                                            pass
                            except Exception as peer_err:
                                print(f"[PRINTER-BRIDGE] Info: Gagal kontak peer {peer_url} ({peer_err})")

                        # Fallback cache settings hanya untuk akses lokal toko
                        if not printers:
                            try:
                                conn_c = sqlite3.connect(DB_FILE)
                                cur_c = conn_c.cursor()
                                cur_c.execute("SELECT value FROM settings WHERE key = 'cached_windows_printers'")
                                row_c = cur_c.fetchone()
                                if row_c and row_c[0]:
                                    printers = json.loads(row_c[0])
                                    source = "cache"
                                cur_c.execute("SELECT value FROM settings WHERE key = 'cached_default_printer'")
                                row_d = cur_c.fetchone()
                                if row_d and row_d[0]:
                                    def_printer = row_d[0]
                                conn_c.close()
                            except Exception:
                                pass

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "printers": printers,
                    "default": def_printer,
                    "source": source,
                    "agent_name": agent_name
                }).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))


        elif path == "/api/phone":
            try:
                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM phone_trades ORDER BY id DESC")
                rows = cursor.fetchall()
                conn.close()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "phone_trades": [dict(r) for r in rows]}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/users":
            try:
                status_filter = query.get("status", [None])[0]
                role_req = str(query.get("role", [None])[0] or '').strip().lower()
                actor_req = str(query.get("actor", [None])[0] or '').strip().lower()

                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                if status_filter and status_filter != "all":
                    cursor.execute("SELECT id, username, fullname, role, phone, status, created_at, approved_by, approved_at, notes, COALESCE(persen_jasa, 20.0) as persen_jasa FROM users WHERE status = ? ORDER BY id DESC", (status_filter,))
                else:
                    cursor.execute("SELECT id, username, fullname, role, phone, status, created_at, approved_by, approved_at, notes, COALESCE(persen_jasa, 20.0) as persen_jasa FROM users ORDER BY id DESC")
                rows = cursor.fetchall()
                users_list = []
                for row in rows:
                    u_dict = dict(row)
                    # Privasi: Jika requester adalah role teknisi, sembunyikan persen_jasa akun teknisi rekan lainnya
                    if role_req == 'teknisi' and actor_req and u_dict['username'].lower() != actor_req:
                        u_dict['persen_jasa'] = None
                    users_list.append(u_dict)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "users": users_list}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/users/me":
            try:
                user_id = query.get("id", [None])[0]
                username = query.get("username", [None])[0]
                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                if user_id:
                    cursor.execute("SELECT id, username, fullname, role, phone, status, COALESCE(persen_jasa, 20.0) as persen_jasa FROM users WHERE id = ?", (user_id,))
                elif username:
                    cursor.execute("SELECT id, username, fullname, role, phone, status, COALESCE(persen_jasa, 20.0) as persen_jasa FROM users WHERE LOWER(username) = ?", (username.strip().lower(),))
                else:
                    conn.close()
                    raise Exception("Parameter id atau username diperlukan.")
                row = cursor.fetchone()
                conn.close()
                if not row:
                    self.send_response(404)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": False, "message": "User tidak ditemukan"}).encode('utf-8'))
                    return

                u_dict = dict(row)
                u_dict["persen_jasa"] = float(u_dict["persen_jasa"] if u_dict["persen_jasa"] is not None else 20.0)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "user": u_dict}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/users/pending_count":
            try:
                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) FROM users WHERE status = 'pending'")
                count = cursor.fetchone()[0]
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "pending_count": count}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/customers":
            try:
                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                search_q = query.get('q', [None])[0]
                base_sql = """
                    SELECT 
                        c.*,
                        (SELECT COUNT(*) FROM services s WHERE s.customer_id = c.id OR (c.no_hp != '' AND c.no_hp != '0' AND s.no_hp = c.no_hp) OR s.nama_pelanggan = c.nama) as real_servis_count,
                        (SELECT MAX(created_at) FROM services s WHERE s.customer_id = c.id OR (c.no_hp != '' AND c.no_hp != '0' AND s.no_hp = c.no_hp) OR s.nama_pelanggan = c.nama) as last_servis_date
                    FROM customers c
                """
                if search_q:
                    cursor.execute(base_sql + " WHERE c.nama LIKE ? OR c.no_hp LIKE ? OR c.alamat LIKE ? ORDER BY c.total_servis DESC, c.nama ASC", (f"%{search_q}%", f"%{search_q}%", f"%{search_q}%"))
                else:
                    cursor.execute(base_sql + " ORDER BY c.total_servis DESC, c.id DESC")
                rows = cursor.fetchall()
                customers = [dict(row) for row in rows]
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "customers": customers}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/customers/history":
            try:
                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cust_id = query.get('id', [None])[0]
                phone = query.get('phone', [None])[0]
                name = query.get('name', [None])[0]

                clauses = []
                args = []
                if cust_id:
                    clauses.append("customer_id = ?")
                    args.append(cust_id)
                if phone and phone != '0':
                    clauses.append("no_hp = ?")
                    args.append(phone)
                if name:
                    clauses.append("nama_pelanggan = ?")
                    args.append(name)

                if clauses:
                    sql = "SELECT * FROM services WHERE " + " OR ".join(clauses) + " ORDER BY id DESC"
                else:
                    sql = "SELECT * FROM services WHERE 1=0"

                cursor.execute(sql, args)
                rows = cursor.fetchall()
                services = [dict(row) for row in rows]
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "services": services}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path.lower() in ("/lacak", "/lacak/", "/lacak.html"):
            lacak_file = os.path.join(DIRECTORY, "lacak.html")
            if os.path.exists(lacak_file):
                with open(lacak_file, "rb") as f:
                    content_html = f.read()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(content_html)))
                self.end_headers()
                self.wfile.write(content_html)
                return
            else:
                super().do_GET()

        elif path.lower() == "/api/public/tracking":
            try:
                # Ambil nomor nota/kode secara case-insensitive
                nota_q = None
                for param_k, param_v in query.items():
                    if param_k.lower() in ('nota', 'kode', 'ticket', 'tiket') and param_v and param_v[0]:
                        nota_q = param_v[0]
                        break
                if not nota_q:
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": False, "message": "Nomor tiket/nota wajib diisi."}).encode('utf-8'))
                    return

                nota_clean = str(nota_q).strip()

                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()

                # Ambil profil toko dari tabel settings
                cursor.execute("SELECT key, value FROM settings WHERE key IN ('store_name', 'store_address', 'store_phone')")
                store_cfg = {r['key']: r['value'] for r in cursor.fetchall()}
                store_data = {
                    "name": store_cfg.get('store_name', 'AUTOCASH SERVIS'),
                    "address": store_cfg.get('store_address', ''),
                    "phone": store_cfg.get('store_phone', '')
                }

                # Cari tiket servis: pertama exact match
                cursor.execute("""
                    SELECT id, kode_servis, nama_pelanggan, no_hp, jenis_perangkat, merk_model, 
                           keluhan, catatan_teknisi, menu_servis, status_servis, estimasi_biaya, 
                           biaya_akhir, status_pembayaran, tanggal_masuk, tanggal_dikerjakan, tanggal_selesai, tanggal_diambil, teknisi_nama, teknisi_nama_2, garansi
                    FROM services 
                    WHERE LOWER(TRIM(kode_servis)) = LOWER(?)
                    ORDER BY id DESC LIMIT 1
                """, (nota_clean,))
                srv = cursor.fetchone()

                if not srv:
                    # Coba cari berakhiran / mengandung nomor yang dicari
                    cursor.execute("""
                        SELECT id, kode_servis, nama_pelanggan, no_hp, jenis_perangkat, merk_model, 
                               keluhan, catatan_teknisi, menu_servis, status_servis, estimasi_biaya, 
                               biaya_akhir, status_pembayaran, tanggal_masuk, tanggal_dikerjakan, tanggal_selesai, tanggal_diambil, teknisi_nama, teknisi_nama_2, garansi
                        FROM services 
                        WHERE kode_servis LIKE ?
                        ORDER BY id DESC LIMIT 1
                    """, (f"%{nota_clean}%",))
                    srv = cursor.fetchone()

                conn.close()

                if not srv:
                    self.send_response(404)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "success": False,
                        "message": f"Tiket servis '{nota_clean}' tidak ditemukan. Mohon periksa kembali nomor nota Anda."
                    }).encode('utf-8'))
                    return

                # Masking nama pelanggan demi privasi
                raw_nama = srv['nama_pelanggan'] or ""
                nama_parts = raw_nama.strip().split()
                masked_nama_parts = []
                for p in nama_parts:
                    if len(p) <= 2:
                        masked_nama_parts.append(p[0] + "*")
                    else:
                        masked_nama_parts.append(p[:2] + "*" * (len(p) - 2))
                masked_nama = " ".join(masked_nama_parts) if masked_nama_parts else "-"

                # Masking nomor HP pelanggan
                raw_hp = re.sub(r'\D', '', srv['no_hp'] or "")
                if len(raw_hp) >= 8:
                    masked_hp = raw_hp[:4] + "-****-" + raw_hp[-4:]
                elif len(raw_hp) >= 4:
                    masked_hp = raw_hp[:2] + "****" + raw_hp[-2:]
                else:
                    masked_hp = "****"

                ticket_dict = {
                    "id": srv["id"],
                    "kode_servis": srv["kode_servis"],
                    "nama_pelanggan": masked_nama,
                    "no_hp": masked_hp,
                    "jenis_perangkat": srv["jenis_perangkat"] or "",
                    "merk_model": srv["merk_model"] or "",
                    "keluhan": srv["keluhan"] or "",
                    "catatan_teknisi": srv["catatan_teknisi"] or "",
                    "menu_servis": srv["menu_servis"] or "",
                    "status_servis": srv["status_servis"] or "Baru",
                    "estimasi_biaya": float(srv["estimasi_biaya"] or 0),
                    "biaya_akhir": float(srv["biaya_akhir"] or 0),
                    "status_pembayaran": srv["status_pembayaran"] or "Belum Bayar",
                    "tanggal_masuk": srv["tanggal_masuk"] or "",
                    "tanggal_dikerjakan": (srv["tanggal_dikerjakan"] if "tanggal_dikerjakan" in srv.keys() else "") or "",
                    "tanggal_selesai": srv["tanggal_selesai"] or "",
                    "tanggal_diambil": (srv["tanggal_diambil"] if "tanggal_diambil" in srv.keys() else "") or "",
                    "garansi": srv["garansi"] if "garansi" in srv.keys() and srv["garansi"] else "7 Hari",
                    "teknisi_nama": srv["teknisi_nama"] or "",
                    "teknisi_nama_2": (srv["teknisi_nama_2"] if "teknisi_nama_2" in srv.keys() else "") or ""
                }

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "store": store_data,
                    "ticket": ticket_dict
                }).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))
        else:
            super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/printer-agent/register":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8')) if post_data else {}
                dev_id = data.get("device_id")
                pairing_code = str(data.get("pairing_code", "")).strip()
                if pairing_code and pairing_code in PAIRING_CODES:
                    dev_id = PAIRING_CODES[pairing_code]["device_id"]

                real_ip = get_real_client_ip(self)
                if not dev_id:
                    dev_id = f"dev_{real_ip.replace('.', '_')}"

                p_list = data.get("printers", [])
                if isinstance(p_list, dict):
                    p_list = [p_list]

                agent_info = {
                    "device_id": dev_id,
                    "machine_name": data.get("machine_name") or f"PC-{real_ip}",
                    "client_ip": real_ip,
                    "agent_port": data.get("agent_port") or 18080,
                    "printers": p_list,
                    "default": data.get("default"),
                    "last_seen": time.time()
                }
                ACTIVE_PRINTER_AGENTS[dev_id] = agent_info
                if real_ip not in ("127.0.0.1", "localhost", "::1"):
                    ACTIVE_PRINTER_AGENTS_BY_IP[real_ip] = agent_info

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "device_id": dev_id,
                    "machine_name": agent_info["machine_name"],
                    "printers_count": len(agent_info["printers"])
                }).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))
            return

        elif path == "/api/printer-agent/jobs/finish":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8')) if post_data else {}
                j_id = data.get("job_id")
                if j_id:
                    PRINTER_JOB_RESULTS[j_id] = data
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))
            return

        elif path == "/api/sync/import":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                req_json = json.loads(post_data.decode('utf-8'))
                remote_data = req_json.get("data", {})
                
                # Buat safety backup otomatis sebelum import data
                make_db_backup(prefix="pembukuan_pre_import")
                
                stats = execute_smart_merge(remote_data)
                
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "stats": stats, "message": "Import smart merge berhasil."}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))
            return

        elif path == "/api/sync/bidirectional":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                req_json = json.loads(post_data.decode('utf-8')) if post_data else {}
                custom_peer_url = req_json.get("peer_url")
                
                result = handle_bidirectional_sync(custom_peer_url)
                
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(result).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))
            return

        elif path == "/api/phone":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            data = json.loads(post_data.decode('utf-8'))
            conn = sqlite3.connect(DB_FILE)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            today_str = datetime.date.today().strftime('%Y-%m-%d')
            now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            try:
                tipe = str(data.get('tipe', 'jual')).strip().lower()
                nama = str(data.get('nama_pelanggan', '')).strip()
                no_hp = str(data.get('no_hp', '')).strip()
                merk = str(data.get('merk_model', '')).strip()
                imei = str(data.get('imei_sn', '')).strip()
                kondisi = str(data.get('kondisi', '')).strip()
                harga_jual = float(data.get('harga_jual', 0) or 0)
                modal_beli = float(data.get('modal_beli', 0) or 0)
                metode = str(data.get('metode_pembayaran', 'Tunai')).strip()
                garansi = str(data.get('garansi', '7 Hari')).strip() or '7 Hari'
                catatan = str(data.get('catatan', '')).strip()

                if not nama:
                    raise Exception("Nama pelanggan wajib diisi.")
                if not merk:
                    raise Exception("Merk/model HP wajib diisi.")
                if tipe not in ('jual', 'beli'):
                    tipe = 'jual'

                import random
                kode = 'HP' + today_str.replace('-', '') + str(random.randint(0, 99)).zfill(2)
                while cursor.execute("SELECT id FROM phone_trades WHERE kode = ?", (kode,)).fetchone():
                    kode = 'HP' + today_str.replace('-', '') + str(random.randint(0, 99)).zfill(2)

                if tipe == 'jual':
                    omset = harga_jual
                    spp = modal_beli
                    hasil = omset - spp
                    desc = f"Jual HP {kode} - {merk} - {nama}"
                else:
                    omset = 0
                    spp = modal_beli
                    hasil = -spp
                    desc = f"Beli HP {kode} - {merk} - {nama}"

                cursor.execute('''
                    INSERT INTO phone_trades (kode, tipe, tanggal, nama_pelanggan, no_hp, merk_model, imei_sn, kondisi, harga_jual, modal_beli, metode_pembayaran, garansi, catatan, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (kode, tipe, today_str, nama, no_hp, merk, imei, kondisi, harga_jual, modal_beli, metode, garansi, catatan, now_str, now_str))
                trade_id = cursor.lastrowid

                cursor.execute('''
                    INSERT INTO transactions (tanggal, omset, spp, opp, jasa, hasil, catatan, service_id, created_at, updated_at)
                    VALUES (?, ?, ?, 0, 0, ?, ?, NULL, ?, ?)
                ''', (today_str, omset, spp, hasil, desc, now_str, now_str))

                conn.commit()
                trade = {
                    "id": trade_id, "kode": kode, "tipe": tipe, "tanggal": today_str,
                    "nama_pelanggan": nama, "no_hp": no_hp, "merk_model": merk, "imei_sn": imei,
                    "kondisi": kondisi, "harga_jual": harga_jual, "modal_beli": modal_beli,
                    "metode_pembayaran": metode, "garansi": garansi, "catatan": catatan,
                    "created_at": now_str, "updated_at": now_str
                }
                conn.close()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "trade": trade, "message": "Transaksi HP tersimpan."}).encode('utf-8'))
            except Exception as e:
                conn.close()
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))
            return

        elif path == "/api/transactions":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            
            try:
                data = json.loads(post_data.decode('utf-8'))
                transactions = data.get('transactions', [])

                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()
                now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                
                # Replace all transactions
                cursor.execute("DELETE FROM transactions")
                for t in transactions:
                    t_tanggal = str(t.get('tanggal', '')).strip()
                    cursor.execute('''
                        INSERT INTO transactions (tanggal, omset, spp, opp, jasa, hasil, catatan, service_id, created_at, updated_at, pos_kas)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        t_tanggal,
                        float(t.get('omset', 0) or 0),
                        float(t.get('spp', 0) or 0),
                        float(t.get('opp', 0) or 0),
                        float(t.get('jasa', 0) or 0),
                        float(t.get('hasil', 0) or 0),
                        capitalize_words(str(t.get('catatan', '') or '')),
                        t.get('service_id'),
                        t.get('created_at') or f"{t_tanggal} 12:00:00",
                        t.get('updated_at') or now_str,
                        str(t.get('pos_kas', 'umum') or 'umum').strip().lower()
                    ))
                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                # Buat file backup JSON snapshot otomatis di folder backup/
                if not os.path.exists(BACKUP_DIR):
                    os.makedirs(BACKUP_DIR, exist_ok=True)
                
                timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                backup_filename = f"db_backup_{timestamp}.json"
                backup_path = os.path.join(BACKUP_DIR, backup_filename)
                with open(backup_path, 'w', encoding='utf-8') as bf:
                    json.dump(transactions, bf, ensure_ascii=False, indent=4)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "message": "Data berhasil disimpan ke database SQLite & dibackup."}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))


        elif path == "/api/auth/register":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                username = str(data.get('username', '')).strip().lower()
                fullname = str(data.get('fullname', '')).strip()
                password = str(data.get('password', '')).strip()
                role = str(data.get('role', 'teknisi')).strip().lower()
                phone = str(data.get('phone', '')).strip()

                if not username or len(username) < 3:
                    raise Exception("Username minimal 3 karakter (hanya huruf, angka, underscore).")
                if not re.match(r'^[a-z0-9_]+$', username):
                    raise Exception("Username hanya boleh berisi huruf kecil, angka, dan garis bawah (_).")
                if not fullname:
                    raise Exception("Nama lengkap wajib diisi.")
                if not password or len(password) < 4:
                    raise Exception("Password minimal 4 karakter.")
                if role not in ('admin', 'teknisi', 'mitra'):
                    role = 'teknisi'

                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()
                cursor.execute("SELECT id FROM users WHERE LOWER(username) = ?", (username,))
                if cursor.fetchone():
                    conn.close()
                    raise Exception(f"Username '{username}' sudah terdaftar. Silakan gunakan username lain.")

                pass_hash = hash_password(password)
                now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                cursor.execute('''
                    INSERT INTO users (username, fullname, password_hash, role, phone, status, created_at, notes)
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, 'Pendaftaran mandiri pengguna baru')
                ''', (username, fullname, pass_hash, role, phone, now_str))
                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "Pendaftaran berhasil! Akun Anda sedang menunggu persetujuan Super Admin."
                }).encode('utf-8'))
            except Exception as e:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/auth/login":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                username = str(data.get('username', '')).strip().lower()
                password = str(data.get('password', '')).strip()

                if not username or not password:
                    raise Exception("Username dan password wajib diisi.")

                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT id, username, fullname, password_hash, role, phone, status, COALESCE(persen_jasa, 20.0) as persen_jasa FROM users WHERE LOWER(username) = ?", (username,))
                user_row = cursor.fetchone()
                conn.close()

                if not user_row:
                    raise Exception(f"Akun dengan username '{username}' tidak ditemukan.")

                pass_hash = hash_password(password)
                if user_row["password_hash"] != pass_hash:
                    # Cek juga jika password disimpan plain (backward compatibility)
                    if user_row["password_hash"] != password:
                        raise Exception("Password yang Anda masukkan salah!")

                status = user_row["status"]
                if status == "pending":
                    self.send_response(403)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "success": False,
                        "status": "pending",
                        "message": f"⏳ Akun '{user_row['username']}' ({user_row['fullname']}) masih MENUNGGU PERSETUJUAN Super Admin toko.\n\nSilakan hubungi Super Admin untuk mengaktifkan akun Anda."
                    }).encode('utf-8'))
                    return
                elif status == "rejected":
                    self.send_response(403)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "success": False,
                        "status": "rejected",
                        "message": f"❌ Pendaftaran akun '{user_row['username']}' DITOLAK oleh Super Admin toko."
                    }).encode('utf-8'))
                    return
                elif status != "active":
                    raise Exception("Status akun Anda saat ini tidak aktif.")

                user_dict = {
                    "id": user_row["id"],
                    "username": user_row["username"],
                    "fullname": user_row["fullname"],
                    "role": user_row["role"],
                    "phone": user_row["phone"],
                    "persen_jasa": float(user_row["persen_jasa"]) if user_row["persen_jasa"] is not None else 20.0
                }

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": True,
                    "message": "Login berhasil!",
                    "user": user_dict
                }).encode('utf-8'))
            except Exception as e:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/users/action":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                action = str(data.get('action', '')).strip()
                user_id = data.get('user_id')
                actor = str(data.get('actor', 'superadmin')).strip()
                new_role = str(data.get('role', '')).strip().lower()
                new_pass = str(data.get('new_password', '')).strip()
                notes = str(data.get('notes', '')).strip()

                if not user_id or not action:
                    raise Exception("user_id dan action diperlukan.")

                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
                target_user = cursor.fetchone()
                if not target_user:
                    conn.close()
                    raise Exception("Pengguna tidak ditemukan.")

                cursor.execute("SELECT role FROM users WHERE username = ?", (actor,))
                actor_row = cursor.fetchone()
                if not actor_row or actor_row['role'] != 'superadmin':
                    conn.close()
                    raise Exception("Akses Ditolak: Hanya Superadmin yang berwenang mengelola akun pengguna.")

                now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

                if action == "approve":
                    assigned_role = new_role if new_role in ('superadmin', 'admin', 'teknisi', 'mitra') else target_user['role']
                    cursor.execute('''
                        UPDATE users SET
                            status = 'active',
                            role = ?,
                            approved_by = ?,
                            approved_at = ?,
                            notes = CASE WHEN ? != '' THEN ? ELSE notes END
                        WHERE id = ?
                    ''', (assigned_role, actor, now_str, notes, notes, user_id))
                    msg = f"Akun '{target_user['username']}' berhasil DISETUJUI dan aktif sebagai role {assigned_role.upper()}."

                elif action == "reject":
                    cursor.execute('''
                        UPDATE users SET
                            status = 'rejected',
                            approved_by = ?,
                            approved_at = ?,
                            notes = CASE WHEN ? != '' THEN ? ELSE 'Ditolak oleh Super Admin' END
                        WHERE id = ?
                    ''', (actor, now_str, notes, notes, user_id))
                    msg = f"Pendaftaran akun '{target_user['username']}' berhasil DITOLAK."

                elif action == "delete":
                    if target_user["username"] == "superadmin":
                        conn.close()
                        raise Exception("Akun master superadmin tidak boleh dihapus!")
                    cursor.execute("DELETE FROM users WHERE id = ?", (user_id,))
                    msg = f"Akun '{target_user['username']}' berhasil DIHAPUS dari sistem."

                elif action == "change_role":
                    if new_role not in ('superadmin', 'admin', 'teknisi', 'mitra'):
                        raise Exception("Pilihan role tidak valid.")
                    if target_user["username"] == "superadmin" and new_role != "superadmin":
                        raise Exception("Role akun master superadmin tidak boleh diubah!")
                    cursor.execute("UPDATE users SET role = ? WHERE id = ?", (new_role, user_id))
                    msg = f"Role akun '{target_user['username']}' diubah menjadi {new_role.upper()}."

                elif action == "reset_password":
                    if not new_pass or len(new_pass) < 4:
                        raise Exception("Password baru minimal 4 karakter.")
                    new_hash = hash_password(new_pass)
                    cursor.execute("UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, user_id))
                    msg = f"Password akun '{target_user['username']}' berhasil diperbarui."

                elif action == "update_commission":
                    try:
                        persen_val = float(data.get('persen_jasa', 20.0))
                    except (ValueError, TypeError):
                        raise Exception("Format persentase jasa tidak valid.")
                    if persen_val < 0 or persen_val > 100:
                        raise Exception("Persentase jasa harus berada di antara 0% hingga 100%.")
                    cursor.execute("UPDATE users SET persen_jasa = ?, updated_at = ? WHERE id = ?", (persen_val, now_str, user_id))
                    msg = f"Persentase bagi hasil jasa untuk '{target_user['fullname']}' berhasil diperbarui menjadi {persen_val:.1f}%."

                else:
                    conn.close()
                    raise Exception(f"Action '{action}' tidak dikenal.")

                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": msg}).encode('utf-8'))
            except Exception as e:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/settings":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            
            try:
                data = json.loads(post_data.decode('utf-8'))
                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()

                if "settings" in data and isinstance(data["settings"], dict):
                    for k, v in data["settings"].items():
                        cursor.execute('''
                            INSERT INTO settings (key, value) VALUES (?, ?)
                            ON CONFLICT(key) DO UPDATE SET value = ?
                        ''', (k, str(v) if v is not None else '', str(v) if v is not None else ''))
                else:
                    key = data.get('key')
                    value = data.get('value')
                    if not key:
                        conn.close()
                        raise Exception("Setting key is required")
                    cursor.execute('''
                        INSERT INTO settings (key, value) VALUES (?, ?)
                        ON CONFLICT(key) DO UPDATE SET value = ?
                    ''', (key, str(value) if value is not None else '', str(value) if value is not None else ''))

                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "message": "Setting tersimpan permanen di server."}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))

        elif path == "/api/restore":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            
            try:
                data = json.loads(post_data.decode('utf-8'))
                filename = data.get('filename', '')

                if not filename:
                    raise Exception("Nama file backup tidak valid.")

                backup_path = os.path.join(BACKUP_DIR, filename)
                if not os.path.exists(backup_path):
                    raise Exception("File backup tidak ditemukan.")

                with open(backup_path, 'r', encoding='utf-8') as f:
                    backup_data = json.load(f)

                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()
                cursor.execute("DELETE FROM transactions")
                for t in backup_data:
                    cursor.execute('''
                        INSERT INTO transactions (tanggal, omset, spp, opp, jasa, hasil, catatan)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        t.get('tanggal', ''),
                        float(t.get('omset', 0) or 0),
                        float(t.get('spp', 0) or 0),
                        float(t.get('opp', 0) or 0),
                        float(t.get('jasa', 0) or 0),
                        float(t.get('hasil', 0) or 0),
                        str(t.get('catatan', '') or '')
                    ))
                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "message": f"Berhasil memulihkan database SQLite dari {filename}"}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))

        elif path == "/api/logo":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            
            try:
                import base64
                data = json.loads(post_data.decode('utf-8'))
                action = data.get('action', '')
                logo_path = os.path.join(DIRECTORY, "logo.ico")

                if action == 'reset':
                    if os.path.exists(logo_path):
                        os.remove(logo_path)
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    response = {
                        "success": True,
                        "has_custom_logo": False,
                        "logo_url": "/default_logo.ico",
                        "message": "Logo berhasil dikembalikan ke logo bawaan KasToko."
                    }
                    self.wfile.write(json.dumps(response).encode('utf-8'))
                    return

                image_data = data.get('image', '')
                if not image_data:
                    raise Exception("Data gambar logo tidak boleh kosong.")
                
                if ',' in image_data:
                    header, encoded = image_data.split(',', 1)
                else:
                    encoded = image_data

                binary_data = base64.b64decode(encoded)
                with open(logo_path, 'wb') as f:
                    f.write(binary_data)

                mtime = int(os.path.getmtime(logo_path))
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {
                    "success": True,
                    "has_custom_logo": True,
                    "logo_url": f"/logo.ico?t={mtime}",
                    "message": "Logo berhasil disimpan secara permanen di server."
                }
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))

        elif path == "/api/services":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                srv_id = data.get('id')
                user_role = str(data.get('role', '')).strip().lower()

                # Blokir jika role teknisi mencoba mengedit/update tiket servis
                if srv_id and user_role == 'teknisi':
                    self.send_response(403)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": False, "message": "Akses Ditolak: Role Teknisi tidak diizinkan mengedit tiket servis."}).encode('utf-8'))
                    return
                nama_pelanggan = capitalize_words(str(data.get('nama_pelanggan', '')).strip())
                no_hp = str(data.get('no_hp', '')).strip()
                jenis_perangkat = capitalize_words(str(data.get('jenis_perangkat', '')).strip())
                merk_model = capitalize_words(str(data.get('merk_model', '')).strip())
                keluhan = capitalize_words(str(data.get('keluhan', '')).strip())
                catatan_teknisi = capitalize_words(str(data.get('catatan_teknisi', '')).strip())
                menu_servis = str(data.get('menu_servis', 'Diagnosa')).strip()
                status_servis = str(data.get('status_servis', 'Baru')).strip()
                estimasi_biaya = float(data.get('estimasi_biaya', 0) or 0)
                biaya_akhir = float(data.get('biaya_akhir', estimasi_biaya) or 0)
                status_pembayaran = str(data.get('status_pembayaran', 'Belum Bayar')).strip()
                sparepart_nama = capitalize_words(str(data.get('sparepart_nama', '')).strip())
                sparepart_biaya = float(data.get('sparepart_biaya', 0) or 0)
                metode_pembayaran = str(data.get('metode_pembayaran', 'Tunai')).strip()
                teknisi_nama = str(data.get('teknisi_nama', '')).strip()
                teknisi_nama_2 = str(data.get('teknisi_nama_2', '')).strip()
                mitra_nama = str(data.get('mitra_nama', '')).strip()
                created_by = str(data.get('created_by', '')).strip()
                tanggal_masuk = str(data.get('tanggal_masuk', datetime.date.today().strftime('%Y-%m-%d'))).strip()
                tanggal_dikerjakan = str(data.get('tanggal_dikerjakan', '')).strip()
                tanggal_selesai = str(data.get('tanggal_selesai', '')).strip()
                tanggal_diambil = str(data.get('tanggal_diambil', '')).strip()
                garansi = str(data.get('garansi', '7 Hari')).strip() or '7 Hari'
                imei_sn = str(data.get('imei_sn', '')).strip()
                passcode = str(data.get('passcode', '')).strip()

                if not nama_pelanggan:
                    raise Exception("Nama pelanggan wajib diisi.")
                # Kunci: Validasi anti-user ketat
                import re
                if re.search(r'user', nama_pelanggan, re.IGNORECASE):
                    raise Exception("Nama pelanggan tidak valid: Dilarang menggunakan nama yang mengandung kata 'user'. Harap masukkan nama pelanggan asli.")
                if not jenis_perangkat or not merk_model:
                    raise Exception("Jenis perangkat dan merk/model unit wajib diisi.")

                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()

                # Simpan otomatis data pelanggan ke tabel customers
                cust_id = auto_save_customer(cursor, nama_pelanggan, no_hp)

                today_str = datetime.date.today().strftime('%Y-%m-%d')
                now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if status_servis == 'Diambil' and not tanggal_diambil:
                    tanggal_diambil_fallback = today_str
                else:
                    tanggal_diambil_fallback = ''

                if srv_id:
                    cursor.execute('''
                        UPDATE services SET
                            customer_id = ?,
                            nama_pelanggan = ?,
                            no_hp = ?,
                            jenis_perangkat = ?,
                            merk_model = ?,
                            keluhan = ?,
                            catatan_teknisi = ?,
                            menu_servis = ?,
                            status_servis = ?,
                            estimasi_biaya = ?,
                            biaya_akhir = ?,
                            status_pembayaran = ?,
                            sparepart_nama = ?,
                            sparepart_biaya = ?,
                            metode_pembayaran = ?,
                            teknisi_nama = CASE WHEN ? != '' THEN ? ELSE teknisi_nama END,
                            teknisi_nama_2 = ?,
                            mitra_nama = CASE WHEN ? != '' THEN ? ELSE mitra_nama END,
                            tanggal_masuk = ?,
                            tanggal_dikerjakan = CASE WHEN ? != '' THEN ? ELSE COALESCE(tanggal_dikerjakan, '') END,
                            tanggal_selesai = CASE WHEN ? != '' THEN ? ELSE tanggal_selesai END,
                            tanggal_diambil = CASE
                                WHEN ? != '' THEN ?
                                WHEN ? = 'Diambil' AND COALESCE(tanggal_diambil, '') = '' THEN ?
                                WHEN ? != 'Diambil' THEN ''
                                ELSE tanggal_diambil
                            END,
                            garansi = ?,
                            imei_sn = ?,
                            passcode = ?,
                            updated_at = ?
                        WHERE id = ?
                    ''', (
                        cust_id, nama_pelanggan, no_hp, jenis_perangkat, merk_model,
                        keluhan, catatan_teknisi, menu_servis, status_servis,
                        estimasi_biaya, biaya_akhir, status_pembayaran,
                        sparepart_nama, sparepart_biaya, metode_pembayaran,
                        teknisi_nama, teknisi_nama, teknisi_nama_2, mitra_nama, mitra_nama,
                        tanggal_masuk, tanggal_dikerjakan, tanggal_dikerjakan,
                        tanggal_selesai, tanggal_selesai,
                        tanggal_diambil, tanggal_diambil, status_servis, today_str, status_servis,
                        garansi, imei_sn, passcode, now_str, srv_id
                    ))
                    saved_id = srv_id
                    msg = "Data servis berhasil diperbarui."
                else:
                    kode_servis = generate_service_code(cursor)
                    init_diambil = tanggal_diambil or tanggal_diambil_fallback
                    init_dikerjakan = tanggal_dikerjakan or (today_str if status_servis == 'Sedang Dikerjakan' else '')
                    init_selesai = tanggal_selesai or (today_str if status_servis in ('Instan', 'Selesai', 'Diambil') else '')
                    cursor.execute('''
                        INSERT INTO services (
                            kode_servis, customer_id, nama_pelanggan, no_hp,
                            jenis_perangkat, merk_model, keluhan, catatan_teknisi,
                            menu_servis, status_servis, estimasi_biaya, biaya_akhir,
                            status_pembayaran, sparepart_nama, sparepart_biaya,
                            metode_pembayaran, teknisi_nama, teknisi_nama_2, mitra_nama, created_by,
                            tanggal_masuk, tanggal_dikerjakan, tanggal_selesai, tanggal_diambil, garansi, imei_sn, passcode, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        kode_servis, cust_id, nama_pelanggan, no_hp,
                        jenis_perangkat, merk_model, keluhan, catatan_teknisi,
                        menu_servis, status_servis, estimasi_biaya, biaya_akhir,
                        status_pembayaran, sparepart_nama, sparepart_biaya,
                        metode_pembayaran, teknisi_nama, teknisi_nama_2, mitra_nama, created_by,
                        tanggal_masuk, init_dikerjakan, init_selesai, init_diambil, garansi, imei_sn, passcode, now_str, now_str
                    ))
                    saved_id = cursor.lastrowid
                    msg = f"Tiket servis baru #{kode_servis} berhasil disimpan."

                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "id": saved_id, "message": msg}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))

        elif path == "/api/services/status":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                srv_id = data.get('id')
                new_status = data.get('status_servis')
                biaya_akhir = data.get('biaya_akhir')
                status_pembayaran = data.get('status_pembayaran')
                sparepart_nama = data.get('sparepart_nama')
                sparepart_biaya = data.get('sparepart_biaya')
                metode_pembayaran = data.get('metode_pembayaran')
                catatan_teknisi = data.get('catatan_teknisi')

                if not srv_id or not new_status:
                    raise Exception("ID dan status servis diperlukan.")

                # Validasi Hak Akses Role terhadap Perubahan Status
                user_role = str(data.get('role', '')).strip().lower()
                if user_role == 'admin' and new_status not in ('Baru', 'Instan', 'Diambil'):
                    raise Exception("Akses Ditolak: Role Admin hanya berwenang mengubah status ke Baru, Instan, atau Diambil.")
                elif user_role == 'teknisi' and new_status not in ('Sedang Dikerjakan', 'Selesai', 'Batal', 'Baru'):
                    raise Exception("Akses Ditolak: Role Teknisi hanya berwenang mengubah status ke Diproses, Selesai, Batal, atau Lepas Job (Baru).")

                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                today_str = datetime.date.today().strftime('%Y-%m-%d')

                # Ambil data tiket saat ini
                cursor.execute("SELECT * FROM services WHERE id = ?", (srv_id,))
                srv_row = cursor.fetchone()
                if not srv_row:
                    conn.close()
                    raise Exception("Data servis tidak ditemukan.")

                # Validasi isolasi akun teknisi: tidak boleh mengubah tiket teknisi lain
                if user_role == 'teknisi':
                    curr_tek = (srv_row['teknisi_nama'] or '').strip().lower()
                    actor_req = str(data.get('actor', '') or data.get('teknisi_nama', '')).strip().lower()
                    username_req = str(data.get('username', '')).strip().lower()
                    if curr_tek and curr_tek not in ('-', 'null'):
                        if actor_req and curr_tek != actor_req and curr_tek != username_req:
                            conn.close()
                            raise Exception("Akses Ditolak: 1 Akun Teknisi hanya dapat mengelola servisan mereka sendiri.")

                updates = ["status_servis = ?"]
                params = [new_status]

                if new_status == 'Sedang Dikerjakan':
                    updates.append("tanggal_dikerjakan = CASE WHEN COALESCE(tanggal_dikerjakan, '') = '' THEN ? ELSE tanggal_dikerjakan END")
                    params.append(today_str)
                    updates.append("tanggal_diambil = ''")
                elif new_status in ('Baru', 'Batal', 'Claim Garansi'):
                    updates.append("tanggal_dikerjakan = ''")
                    updates.append("tanggal_selesai = ''")
                    updates.append("tanggal_diambil = ''")
                elif new_status in ('Instan', 'Selesai'):
                    updates.append("tanggal_selesai = CASE WHEN tanggal_selesai = '' OR tanggal_selesai IS NULL THEN ? ELSE tanggal_selesai END")
                    params.append(today_str)
                    updates.append("tanggal_diambil = ''")
                elif new_status == 'Diambil':
                    updates.append("tanggal_selesai = CASE WHEN tanggal_selesai = '' OR tanggal_selesai IS NULL THEN ? ELSE tanggal_selesai END")
                    params.append(today_str)
                    prev_status = str(srv_row['status_servis'] or '').strip()
                    prev_diambil = str(srv_row['tanggal_diambil'] or '').strip() if 'tanggal_diambil' in srv_row.keys() else ''
                    if prev_status != 'Diambil' or not prev_diambil:
                        updates.append("tanggal_diambil = ?")
                        params.append(today_str)
                else:
                    # Misal 'Konfirmasi': pertahankan tanggal aksi sebelumnya, hanya kosongkan tanggal_diambil jika status bukan Diambil
                    updates.append("tanggal_diambil = ''")
                if biaya_akhir is not None:
                    updates.append("biaya_akhir = ?")
                    params.append(float(biaya_akhir or 0))
                if status_pembayaran:
                    updates.append("status_pembayaran = ?")
                    params.append(str(status_pembayaran))
                if sparepart_nama is not None:
                    updates.append("sparepart_nama = ?")
                    params.append(capitalize_words(str(sparepart_nama).strip()))
                if sparepart_biaya is not None:
                    updates.append("sparepart_biaya = ?")
                    params.append(float(sparepart_biaya or 0))
                if metode_pembayaran is not None:
                    updates.append("metode_pembayaran = ?")
                    params.append(str(metode_pembayaran).strip())
                if catatan_teknisi is not None:
                    updates.append("catatan_teknisi = ?")
                    params.append(capitalize_words(str(catatan_teknisi).strip()))
                if data.get('teknisi_nama') is not None:
                    updates.append("teknisi_nama = ?")
                    params.append(str(data.get('teknisi_nama', '')).strip())
                if data.get('teknisi_nama_2') is not None:
                    updates.append("teknisi_nama_2 = ?")
                    params.append(str(data.get('teknisi_nama_2', '')).strip())
                if data.get('garansi') is not None:
                    updates.append("garansi = ?")
                    params.append(str(data.get('garansi', '7 Hari')).strip() or '7 Hari')

                now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                updates.append("updated_at = ?")
                params.append(now_str)

                params.append(srv_id)
                cursor.execute(f"UPDATE services SET {', '.join(updates)} WHERE id = ?", params)

                # Ambil data terbaru setelah update untuk sinkronisasi ke pembukuan
                cursor.execute("SELECT * FROM services WHERE id = ?", (srv_id,))
                updated_srv = cursor.fetchone()
                kode_servis = updated_srv["kode_servis"]
                nama_pelanggan = updated_srv["nama_pelanggan"]
                s_spp_biaya = float(updated_srv["sparepart_biaya"] or 0)
                s_spp_nama = str(updated_srv["sparepart_nama"] or "").strip()
                s_biaya_akhir = float(updated_srv["biaya_akhir"] or updated_srv["estimasi_biaya"] or 0)
                s_status_bayar = str(updated_srv["status_pembayaran"] or "Belum Bayar").strip()

                # Persentase jasa & bagi hasil aktual berdasarkan teknisi tiket dari database users
                cursor.execute("SELECT value FROM settings WHERE key = 'persen_jasa_default'")
                def_row = cursor.fetchone()
                default_persen_jasa = 20.0
                if def_row and def_row[0]:
                    try:
                        default_persen_jasa = float(def_row[0])
                    except Exception:
                        default_persen_jasa = 20.0

                def _lookup_tech_pct(tech_name):
                    norm_t = (tech_name or '').strip().lower()
                    if not norm_t or norm_t in ('-', 'null', 'tanpa teknisi', '⚠️ tanpa teknisi', 'toko / tanpa teknisi'):
                        return None
                    cursor.execute(
                        "SELECT COALESCE(persen_jasa, ?) as pct FROM users WHERE LOWER(TRIM(fullname)) = ? OR LOWER(TRIM(username)) = ? ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, id DESC LIMIT 1",
                        (default_persen_jasa, norm_t, norm_t)
                    )
                    urow = cursor.fetchone()
                    if urow and urow[0] is not None:
                        try:
                            return float(urow[0])
                        except Exception:
                            return default_persen_jasa
                    return default_persen_jasa

                def _calc_jasa_for_service(srv_obj, base_jasa_amount):
                    if base_jasa_amount <= 0:
                        return 0
                    t1 = str(srv_obj['teknisi_nama'] or '').strip()
                    t2 = str(srv_obj['teknisi_nama_2'] or '').strip() if 'teknisi_nama_2' in srv_obj.keys() else ''
                    pct1 = _lookup_tech_pct(t1)
                    pct2 = _lookup_tech_pct(t2)
                    tech_pairs = []
                    if pct1 is not None:
                        tech_pairs.append((t1.lower(), pct1))
                    if pct2 is not None and t2.lower() not in [tp[0] for tp in tech_pairs]:
                        tech_pairs.append((t2.lower(), pct2))
                    if not tech_pairs:
                        return 0
                    if len(tech_pairs) == 1:
                        return round(base_jasa_amount * (tech_pairs[0][1] / 100.0))
                    cursor.execute("SELECT value FROM settings WHERE key = 'shareTeknisiPendamping'")
                    sh_row = cursor.fetchone()
                    share_pend_pct = 50.0
                    if sh_row and sh_row[0] is not None:
                        try:
                            share_pend_pct = max(0.0, min(100.0, float(sh_row[0])))
                        except Exception:
                            share_pend_pct = 50.0
                    share2 = share_pend_pct / 100.0
                    share1 = 1.0 - share2
                    return round(base_jasa_amount * share1 * (tech_pairs[0][1] / 100.0)) + round(base_jasa_amount * share2 * (tech_pairs[1][1] / 100.0))

                was_already_picked_lunas = (str(srv_row['status_servis'] or '') == 'Diambil' and str(srv_row['status_pembayaran'] or '') == 'LUNAS')

                # Sinkronisasi ke tabel transactions (Pembukuan Toko) untuk Instan, Selesai, dan Diambil
                if new_status in ('Instan', 'Selesai', 'Diambil'):
                    if s_status_bayar == 'LUNAS':
                        omset_val = s_biaya_akhir
                        spp_val = s_spp_biaya
                        base_jasa = max(0.0, omset_val - spp_val)
                        jasa_val = _calc_jasa_for_service(updated_srv, base_jasa)
                        hasil_val = round(omset_val - spp_val - jasa_val)
                        if new_status == 'Instan':
                            desc = f"Servis Instan Lunas #{kode_servis} - {nama_pelanggan}"
                        elif new_status == 'Diambil':
                            desc = f"Servis Lunas #{kode_servis} - {nama_pelanggan}"
                        else:
                            desc = f"Servis Selesai (Lunas) #{kode_servis} - {nama_pelanggan}"
                        if s_spp_nama:
                            desc += f" ({s_spp_nama})"

                        cursor.execute("SELECT id, tanggal FROM transactions WHERE service_id = ?", (srv_id,))
                        trans_row = cursor.fetchone()
                        if trans_row:
                            tx_tanggal = trans_row["tanggal"] if (was_already_picked_lunas and trans_row["tanggal"]) else today_str
                            cursor.execute('''
                                UPDATE transactions SET
                                    tanggal = ?,
                                    omset = ?,
                                    spp = ?,
                                    jasa = ?,
                                    hasil = ?,
                                    catatan = ?,
                                    updated_at = ?
                                WHERE service_id = ?
                            ''', (tx_tanggal, omset_val, spp_val, jasa_val, hasil_val, desc, now_str, srv_id))
                        else:
                            cursor.execute('''
                                INSERT INTO transactions (tanggal, omset, spp, opp, jasa, hasil, catatan, service_id, created_at, updated_at)
                                VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
                            ''', (today_str, omset_val, spp_val, jasa_val, hasil_val, desc, srv_id, now_str, now_str))
                    else:
                        # Jika belum lunas, catat modal sparepart (SPP) jika ada
                        desc_prefix = "Servis Instan" if new_status == 'Instan' else ("Servis Diambil" if new_status == 'Diambil' else "SPP Servis")
                        desc = f"{desc_prefix} (Belum Lunas) #{kode_servis} - {nama_pelanggan}"
                        if s_spp_nama:
                            desc += f" ({s_spp_nama})"

                        cursor.execute("SELECT id, tanggal FROM transactions WHERE service_id = ?", (srv_id,))
                        trans_row = cursor.fetchone()
                        if s_spp_biaya > 0:
                            if trans_row:
                                tx_tanggal = trans_row["tanggal"] if (str(srv_row['status_servis'] or '') == 'Diambil' and trans_row["tanggal"]) else today_str
                                cursor.execute('''
                                    UPDATE transactions SET
                                        tanggal = ?,
                                        omset = 0,
                                        spp = ?,
                                        jasa = 0,
                                        hasil = -?,
                                        catatan = ?,
                                        updated_at = ?
                                    WHERE service_id = ?
                                ''', (tx_tanggal, s_spp_biaya, s_spp_biaya, desc, now_str, srv_id))
                            else:
                                cursor.execute('''
                                    INSERT INTO transactions (tanggal, omset, spp, opp, jasa, hasil, catatan, service_id, created_at, updated_at)
                                    VALUES (?, 0, ?, 0, 0, ?, ?, ?, ?, ?)
                                ''', (today_str, s_spp_biaya, -s_spp_biaya, desc, srv_id, now_str, now_str))
                        elif trans_row:
                            cursor.execute("DELETE FROM transactions WHERE service_id = ?", (srv_id,))

                elif new_status in ('Baru', 'Batal'):
                    # Jika dibatalkan atau dikembalikan ke baru, hapus transaksi pembukuan terkait
                    cursor.execute("DELETE FROM transactions WHERE service_id = ?", (srv_id,))

                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "message": f"Status servis berhasil diubah ke '{new_status}'."}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))

        elif path == "/api/services/delete":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                role = str(data.get('role', '')).strip().lower()
                if role != 'superadmin':
                    raise Exception("Akses Ditolak: Hanya Superadmin yang berhak menghapus data tiket servis.")
                srv_id = data.get('id')
                if not srv_id:
                    raise Exception("ID servis diperlukan.")

                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()
                cursor.execute("DELETE FROM services WHERE id = ?", (srv_id,))
                cursor.execute("DELETE FROM transactions WHERE service_id = ?", (srv_id,))
                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "message": "Data servis berhasil dihapus."}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))

        elif path == "/api/services/clear":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                data = json.loads(post_data.decode('utf-8')) if post_data else {}
                role = str(data.get('role', '')).strip().lower()
                if role != 'superadmin':
                    raise Exception("Akses Ditolak: Hanya Superadmin yang berhak mereset data servis & nomor nota.")

                conn = sqlite3.connect(DB_FILE)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()

                # Safety: Buat snapshot cadangan sebelum clear data
                if not os.path.exists(BACKUP_DIR):
                    os.makedirs(BACKUP_DIR, exist_ok=True)
                cursor.execute("SELECT * FROM services")
                s_rows = [dict(r) for r in cursor.fetchall()]
                cursor.execute("SELECT * FROM customers")
                c_rows = [dict(r) for r in cursor.fetchall()]
                timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                backup_path = os.path.join(BACKUP_DIR, f"backup_pre_clear_services_{timestamp}.json")
                with open(backup_path, 'w', encoding='utf-8') as bf:
                    json.dump({"services": s_rows, "customers": c_rows}, bf, ensure_ascii=False, indent=2)

                # Reset data servis, pelanggan, transaksi terkait servis, dan reset urutan nomor nota ke 001
                cursor.execute("DELETE FROM services")
                cursor.execute("DELETE FROM customers")
                cursor.execute("DELETE FROM transactions WHERE service_id IS NOT NULL")
                cursor.execute("DELETE FROM sqlite_sequence WHERE name IN ('services', 'customers')")
                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "message": "Seluruh data servis & pelanggan berhasil di-reset! Nomor nota kembali ke 001."}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))




        elif path == "/api/customers":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                nama = capitalize_words(data.get('nama', '').strip())
                no_hp = data.get('no_hp', '').strip()
                alamat = capitalize_words(data.get('alamat', '').strip())
                if not nama:
                    raise Exception("Nama pelanggan wajib diisi.")
                import re
                if re.search(r'user', nama, re.IGNORECASE):
                    raise Exception("Nama pelanggan tidak valid: Dilarang menggunakan nama yang mengandung kata 'user'. Harap masukkan nama pelanggan asli.")

                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()
                cust_id = auto_save_customer(cursor, nama, no_hp, alamat)
                conn.commit()
                auto_insert_daily_locked_opp(cursor, conn)
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "id": cust_id, "message": "Data pelanggan berhasil disimpan."}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))

        elif path == "/api/customers/update":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                cust_id = data.get('id')
                nama = capitalize_words(data.get('nama', '').strip())
                no_hp = data.get('no_hp', '').strip()
                alamat = capitalize_words(data.get('alamat', '').strip())
                if not cust_id:
                    raise Exception("ID Pelanggan wajib diisi.")
                if not nama:
                    raise Exception("Nama Pelanggan wajib diisi.")

                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()
                cursor.execute("UPDATE customers SET nama = ?, no_hp = ?, alamat = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (nama, no_hp, alamat, cust_id))
                conn.commit()
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": "Data pelanggan berhasil diperbarui."}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/customers/delete":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                data = json.loads(post_data.decode('utf-8'))
                cust_id = data.get('id')
                if not cust_id:
                    raise Exception("ID Pelanggan wajib diisi.")

                conn = sqlite3.connect(DB_FILE)
                cursor = conn.cursor()
                cursor.execute("DELETE FROM customers WHERE id = ?", (cust_id,))
                conn.commit()
                conn.close()

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": "Data pelanggan berhasil dihapus."}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/export":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            
            try:
                data = json.loads(post_data.decode('utf-8'))
                filename = data.get('filename', f"Laporan_{datetime.date.today()}.xls")
                html_content = data.get('html', '')

                if not os.path.exists(BACKUP_DIR):
                    os.makedirs(BACKUP_DIR, exist_ok=True)

                export_path = os.path.join(BACKUP_DIR, filename)
                with open(export_path, 'w', encoding='utf-8') as f:
                    f.write(html_content)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": True, "message": f"Tersimpan di backup/{filename}"}
                self.wfile.write(json.dumps(response).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                response = {"success": False, "message": str(e)}
                self.wfile.write(json.dumps(response).encode('utf-8'))

        elif path == "/api/print/test":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                if os.name != 'nt' or not (printer_service and getattr(printer_service, 'winspool', None)):
                    dev_id = None
                    try:
                        dev_id = json.loads(post_data.decode('utf-8')).get('device_id')
                    except Exception:
                        pass
                    c_ip = get_real_client_ip(self)
                    is_pub = ("autocash.dhanzcell.my.id" in self.headers.get("Host", "").lower() or self.headers.get("CF-Connecting-IP") is not None)
                    forward_res = forward_print_to_peer(path, post_data, device_id=dev_id, client_ip=c_ip, is_public_req=is_pub)
                    self.send_response(200 if forward_res.get("success") else 500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps(forward_res).encode('utf-8'))
                    return

                data = json.loads(post_data.decode('utf-8')) if post_data else {}
                p_name = data.get('printer_name') or (printer_service.get_default_printer() if printer_service else None)
                p_type = data.get('type', 'receipt')
                paper_w = str(data.get('paper_width', '58'))
                lbl_size = str(data.get('label_size') or '40x20')
                lbl_mode = str(data.get('mode', 'tspl'))
                density = str(data.get('density', 'high'))

                if not p_name:
                    raise Exception("Printer tidak ditemukan atau belum dipilih.")

                if p_type == 'label':
                    raw_bytes = printer_service.format_label_test_page(p_name, label_size=lbl_size, mode=lbl_mode)
                    doc_title = "KasToko Test Label"
                else:
                    raw_bytes = printer_service.format_receipt_test_page(p_name, paper_width=paper_w, density=density)
                    doc_title = "KasToko Test Receipt"

                printer_service.send_raw_to_printer(p_name, raw_bytes, doc_name=doc_title)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": f"Uji cetak berhasil dikirim langsung ke '{p_name}'!"}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/print/receipt":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                if os.name != 'nt' or not (printer_service and getattr(printer_service, 'winspool', None)):
                    dev_id = None
                    try:
                        dev_id = json.loads(post_data.decode('utf-8')).get('device_id')
                    except Exception:
                        pass
                    c_ip = get_real_client_ip(self)
                    is_pub = ("autocash.dhanzcell.my.id" in self.headers.get("Host", "").lower() or self.headers.get("CF-Connecting-IP") is not None)
                    forward_res = forward_print_to_peer(path, post_data, device_id=dev_id, client_ip=c_ip, is_public_req=is_pub)
                    self.send_response(200 if forward_res.get("success") else 500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps(forward_res).encode('utf-8'))
                    return

                data = json.loads(post_data.decode('utf-8')) if post_data else {}
                settings = get_store_settings_dict()
                srv_id = data.get('service_id')
                srv_obj = data.get('service')
                p_name = data.get('printer_name') or settings.get('nota_printer_name') or (printer_service.get_default_printer() if printer_service else None)
                paper_w = str(data.get('paper_width') or settings.get('nota_paper_size') or '78x98')
                density = str(data.get('density') or settings.get('print_density') or 'high')
                receipt_type = str(data.get('receipt_type') or 'terima')
                is_ambil = (receipt_type == 'ambil')

                if not p_name:
                    if printer_service:
                        p_name = printer_service.get_default_printer()
                if not p_name:
                    raise Exception("Printer Nota belum terdeteksi. Pastikan kabel USB printer terhubung dan printer menyala.")

                if not srv_obj and srv_id:
                    conn = sqlite3.connect(DB_FILE)
                    conn.row_factory = sqlite3.Row
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM services WHERE id = ?", (srv_id,))
                    row = cursor.fetchone()
                    conn.close()
                    if row:
                        srv_obj = dict(row)

                if not srv_obj:
                    raise Exception("Data servis tidak ditemukan untuk dicetak.")

                store_prof = data.get('store_profile') or {
                    "name": settings.get('store_name', 'AUTOCASH SERVIS'),
                    "address": settings.get('store_address', ''),
                    "phone": settings.get('store_phone', '')
                }

                # Optimasi Cetak Grafis Bitmap Presisi 100% Identik Layar (jika dikirim gambar) atau Fallback Direct TSPL/ESC-POS
                image_data = data.get('image_data')
                is_tspl = (str(paper_w) != "58") and ("78" in str(paper_w) or "label" in str(p_name).lower() or data.get('mode') == 'tspl')
                if image_data and hasattr(printer_service, 'format_image_receipt'):
                    raw_bytes = printer_service.format_image_receipt(image_data, paper_width=paper_w, is_tspl=is_tspl, density=density)
                elif is_tspl:
                    raw_bytes = printer_service.format_tspl_receipt(srv_obj, store_profile=store_prof, is_ambil=is_ambil, width_mm=78, height_mm=98)
                else:
                    raw_bytes = printer_service.format_escpos_receipt(srv_obj, store_profile=store_prof, paper_width=paper_w, density=density, is_ambil=is_ambil)

                doc_title = f"Nota {srv_obj.get('kode_servis', '')}"
                printer_service.send_raw_to_printer(p_name, raw_bytes, doc_name=doc_title)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": f"Nota berhasil dicetak langsung ke printer '{p_name}'!"}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/print/label":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                if os.name != 'nt' or not (printer_service and getattr(printer_service, 'winspool', None)):
                    dev_id = None
                    try:
                        dev_id = json.loads(post_data.decode('utf-8')).get('device_id')
                    except Exception:
                        pass
                    c_ip = get_real_client_ip(self)
                    is_pub = ("autocash.dhanzcell.my.id" in self.headers.get("Host", "").lower() or self.headers.get("CF-Connecting-IP") is not None)
                    forward_res = forward_print_to_peer(path, post_data, device_id=dev_id, client_ip=c_ip, is_public_req=is_pub)
                    self.send_response(200 if forward_res.get("success") else 500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps(forward_res).encode('utf-8'))
                    return

                data = json.loads(post_data.decode('utf-8')) if post_data else {}
                settings = get_store_settings_dict()
                srv_id = data.get('service_id')
                srv_obj = data.get('service')
                p_name = data.get('printer_name') or settings.get('label_printer_name') or (printer_service.get_default_printer() if printer_service else None)
                lbl_size = str(data.get('label_size') or settings.get('label_paper_size') or '40x20')
                lbl_mode = str(data.get('mode') or settings.get('label_mode') or 'tspl')

                if not p_name:
                    raise Exception("Printer Label belum dipilih. Silakan atur printer di menu Pengaturan.")

                if not srv_obj and srv_id:
                    conn = sqlite3.connect(DB_FILE)
                    conn.row_factory = sqlite3.Row
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM services WHERE id = ?", (srv_id,))
                    row = cursor.fetchone()
                    conn.close()
                    if row:
                        srv_obj = dict(row)

                if not srv_obj:
                    raise Exception("Data tiket servis tidak ditemukan untuk dicetak.")

                store_prof = data.get('store_profile') or {
                    "name": settings.get('store_name', 'AUTOCASH SERVIS')
                }

                image_data = data.get('image_data')
                if image_data and hasattr(printer_service, 'format_image_label') and data.get('render_mode') == 'bitmap':
                    raw_bytes = printer_service.format_image_label(image_data, label_size=lbl_size, is_tspl=(lbl_mode != 'escpos'))
                elif lbl_mode == 'escpos':
                    raw_bytes = printer_service.format_escpos_label(srv_obj, label_size=lbl_size, store_profile=store_prof)
                else:
                    raw_bytes = printer_service.format_tspl_label(srv_obj, label_size=lbl_size, store_profile=store_prof)

                doc_title = f"Label {srv_obj.get('kode_servis', '')}"
                printer_service.send_raw_to_printer(p_name, raw_bytes, doc_name=doc_title)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": f"Label stiker berhasil dicetak langsung ke '{p_name}'!"}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        elif path == "/api/print/both":
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                if os.name != 'nt' or not (printer_service and getattr(printer_service, 'winspool', None)):
                    dev_id = None
                    try:
                        dev_id = json.loads(post_data.decode('utf-8')).get('device_id')
                    except Exception:
                        pass
                    c_ip = get_real_client_ip(self)
                    is_pub = ("autocash.dhanzcell.my.id" in self.headers.get("Host", "").lower() or self.headers.get("CF-Connecting-IP") is not None)
                    forward_res = forward_print_to_peer(path, post_data, device_id=dev_id, client_ip=c_ip, is_public_req=is_pub)
                    self.send_response(200 if forward_res.get("success") else 500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps(forward_res).encode('utf-8'))
                    return

                data = json.loads(post_data.decode('utf-8')) if post_data else {}
                settings = get_store_settings_dict()
                srv_id = data.get('service_id')
                srv_obj = data.get('service')

                nota_p = data.get('receipt_printer') or settings.get('nota_printer_name') or (printer_service.get_default_printer() if printer_service else None)
                label_p = data.get('label_printer') or settings.get('label_printer_name') or (printer_service.get_default_printer() if printer_service else None)
                paper_w = str(data.get('paper_width') or settings.get('nota_paper_size') or '58')
                density = str(data.get('density') or settings.get('print_density') or 'high')
                receipt_type = str(data.get('receipt_type') or 'terima')
                is_ambil = (receipt_type == 'ambil')
                lbl_size = str(data.get('label_size') or settings.get('label_paper_size') or '40x30')
                lbl_mode = str(data.get('label_mode') or settings.get('label_mode') or 'tspl')
                delay_ms = int(data.get('delay_ms') or settings.get('print_delay_ms') or 600)

                if not nota_p or not label_p:
                    raise Exception("Printer Nota atau Printer Label belum dikonfigurasi.")

                if not srv_obj and srv_id:
                    conn = sqlite3.connect(DB_FILE)
                    conn.row_factory = sqlite3.Row
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM services WHERE id = ?", (srv_id,))
                    row = cursor.fetchone()
                    conn.close()
                    if row:
                        srv_obj = dict(row)

                if not srv_obj:
                    raise Exception("Data servis tidak ditemukan.")

                store_prof = data.get('store_profile') or {
                    "name": settings.get('store_name', 'AUTOCASH SERVIS'),
                    "address": settings.get('store_address', ''),
                    "phone": settings.get('store_phone', '')
                }

                # 1. Cetak Nota ke Printer 1 (Grafis Bitmap Presisi atau TSPL/ESC-POS)
                image_data = data.get('image_data')
                is_tspl_nota = (str(paper_w) != "58") and ("78" in str(paper_w) or "label" in str(nota_p).lower() or data.get('mode') == 'tspl')
                if image_data and hasattr(printer_service, 'format_image_receipt'):
                    receipt_bytes = printer_service.format_image_receipt(image_data, paper_width=paper_w, is_tspl=is_tspl_nota, density=density)
                elif is_tspl_nota:
                    receipt_bytes = printer_service.format_tspl_receipt(srv_obj, store_profile=store_prof, is_ambil=is_ambil, width_mm=78, height_mm=98)
                else:
                    receipt_bytes = printer_service.format_escpos_receipt(srv_obj, store_profile=store_prof, paper_width=paper_w, density=density, is_ambil=is_ambil)
                printer_service.send_raw_to_printer(nota_p, receipt_bytes, doc_name=f"Nota {srv_obj.get('kode_servis', '')}")

                # Jeda waktu (delay)
                if delay_ms > 0:
                    time.sleep(delay_ms / 1000.0)

                # 2. Cetak Label ke Printer 2
                if lbl_mode == 'escpos':
                    label_bytes = printer_service.format_escpos_label(srv_obj, label_size=lbl_size, store_profile=store_prof)
                else:
                    label_bytes = printer_service.format_tspl_label(srv_obj, label_size=lbl_size, store_profile=store_prof)

                printer_service.send_raw_to_printer(label_p, label_bytes, doc_name=f"Label {srv_obj.get('kode_servis', '')}")

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, "message": f"Nota tercetak di '{nota_p}', Label tercetak di '{label_p}' bergiliran!"}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "message": str(e)}).encode('utf-8'))

        else:
            self.send_response(404)
            self.end_headers()

if __name__ == "__main__":
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("", PORT), CustomHandler) as httpd:
        httpd.daemon_threads = True
        print(f"==============================================================")
        print(f"  KasToko - Server Pembukuan Toko")
        print(f"  Port: {PORT}")
        print(f"  URL : http://localhost:{PORT}")
        print(f"  Database : {DB_FILE}")
        print(f"==============================================================")
        print(f"[INFO] Server aktif. Minimize jendela ini untuk berjalan di background.")
        print(f"[INFO] Klik kanan icon Tray untuk 'Open' atau 'Quit'.\n")

        # Inisialisasi System Tray & Minimize-to-Tray Manager
        tray = None
        try:
            from tray_manager import init_tray_manager
            def on_server_quit():
                threading.Thread(target=httpd.shutdown, daemon=True).start()
            tray = init_tray_manager(PORT, on_quit=on_server_quit)
        except Exception as e:
            print(f"[WARN] Tray manager tidak dapat diaktifkan: {e}")

        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[INFO] Menghentikan server...")
        finally:
            if tray:
                tray.stop()
