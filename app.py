from flask import Flask, request, jsonify
import serial
import logging
import struct
import os
from PIL import Image

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

app = Flask(__name__)

# ─── Printer Configuration ────────────────────────────────────────────────────
PORT        = "COM18"
BAUDRATE    = 9600
PAPER_CHARS = 32   # karakter per baris untuk kertas 58mm
MAX_IMG_PX  = 384  # lebar maksimal gambar dalam pixel untuk 58mm

LOGO_PATH = os.path.join(os.path.dirname(__file__), "public", "logo.png")

# ─── ESC/POS Command Bytes ────────────────────────────────────────────────────
INIT         = b"\x1b\x40"           # Initialize printer
ALIGN_LEFT   = b"\x1b\x61\x00"      # Rata kiri
ALIGN_CENTER = b"\x1b\x61\x01"      # Rata tengah
ALIGN_RIGHT  = b"\x1b\x61\x02"      # Rata kanan
BOLD_ON      = b"\x1b\x45\x01"      # Bold aktif
BOLD_OFF     = b"\x1b\x45\x00"      # Bold nonaktif
DOUBLE_ON    = b"\x1b\x21\x30"      # Double width + height
DOUBLE_OFF   = b"\x1b\x21\x00"      # Normal size
CUT          = b"\x1d\x56\x42\x00"  # Partial cut


# ─── Helper Functions ─────────────────────────────────────────────────────────

def image_to_escpos(image_path: str, max_width: int = MAX_IMG_PX) -> bytes:
    """Konversi file gambar ke byte stream ESC/POS (GS v 0 raster image)."""
    img = Image.open(image_path)

    # Composite ke background putih agar pixel transparan tidak jadi hitam
    bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
    if img.mode in ("RGBA", "LA", "PA"):
        bg.paste(img, mask=img.split()[-1])  # pakai alpha channel sebagai mask
    else:
        bg.paste(img)
    img = bg.convert("L")  # baru konversi ke grayscale

    w, h = img.size
    if w > max_width:
        h = int(h * max_width / w)
        w = max_width
        img = img.resize((w, h), Image.LANCZOS)

    width_bytes = (w + 7) // 8
    pixels = img.load()

    data = bytearray()
    for y in range(h):
        for xb in range(width_bytes):
            byte = 0
            for bit in range(8):
                x = xb * 8 + bit
                if x < w and pixels[x, y] < 128:  # gelap = hitam = 1
                    byte |= (1 << (7 - bit))
            data.append(byte)

    # GS v 0 — raster bit image
    cmd  = b"\x1d\x76\x30\x00"
    cmd += struct.pack("<HH", width_bytes, h)
    cmd += bytes(data)
    return cmd


def idr(amount: int | float) -> str:
    """Format angka sebagai Rupiah (e.g. Rp 250.000)."""
    return "Rp " + f"{int(amount):,}".replace(",", ".")


def left_right(left: str, right: str, width: int = PAPER_CHARS) -> str:
    """Buat baris dengan teks kiri dan kanan, diisi spasi di tengah."""
    gap = width - len(left) - len(right)
    return left + " " * max(1, gap) + right


def wrap_text(text: str, width: int = PAPER_CHARS) -> list[str]:
    """Pecah teks panjang agar muat di lebar kertas."""
    lines: list[str] = []
    while len(text) > width:
        split_at = text.rfind(" ", 0, width)
        if split_at == -1:
            split_at = width
        lines.append(text[:split_at])
        text = text[split_at:].lstrip()
    lines.append(text)
    return lines


# ─── Receipt Builder ──────────────────────────────────────────────────────────

def build_receipt(data: dict) -> bytes:
    """Bangun byte stream ESC/POS untuk struk."""
    gym       = data.get("gym", {})
    gym_name  = gym.get("name", "")
    gym_addr  = gym.get("address", "")
    items     = data.get("item_details", [])
    total     = data.get("total_price", 0)
    fee       = data.get("fee", 0)
    total_pay = data.get("total_pay", 0)

    W   = PAPER_CHARS
    out = bytearray()

    def w(data):
        if isinstance(data, (bytes, bytearray)):
            out.extend(data)
        else:
            out.extend(str(data).encode("cp437", errors="replace"))

    def nl(text: str = ""):
        w(text[:W] + "\n")

    # ── Inisialisasi ──────────────────────────────────────────────────────────
    w(INIT)

    # ── Header (logo) ──────────────────────────────────────────────────────────
    w(ALIGN_CENTER)
    if os.path.isfile(LOGO_PATH):
        try:
            w(image_to_escpos(LOGO_PATH, MAX_IMG_PX))
            nl()
        except Exception as e:
            logger.warning(f"Gagal muat logo: {e}")

    # ── Header (nama gym & alamat) ────────────────────────────────────────────
    w(ALIGN_CENTER)
    w(BOLD_ON)
    nl(gym_name.center(W))
    w(BOLD_OFF)
    for line in wrap_text(gym_addr, W):
        nl(line.center(W))
    nl("=" * W)

    # ── Daftar Item ───────────────────────────────────────────────────────────
    w(ALIGN_LEFT)
    for item in items:
        name     = item.get("item_name", "")
        price    = item.get("item_price", 0)
        qty      = item.get("item_quantity", 1)
        subtotal = item.get("subtotal", 0)

        # Nama item (wrap jika terlalu panjang)
        for line in wrap_text(name, W):
            nl(line)

        # Baris qty × harga  →  subtotal
        qty_price = f"  {qty}x {idr(price)}"
        nl(left_right(qty_price, idr(subtotal), W))

    nl("-" * W)

    # ── Ringkasan Harga ───────────────────────────────────────────────────────
    nl(left_right("Subtotal", idr(total), W))
    nl(left_right("Biaya Layanan", idr(fee), W))
    nl("=" * W)

    w(BOLD_ON)
    nl(left_right("TOTAL BAYAR", idr(total_pay), W))
    w(BOLD_OFF)

    nl("=" * W)

    # ── Footer ────────────────────────────────────────────────────────────────
    w(ALIGN_CENTER)
    nl()
    nl("Terima Kasih!")
    nl("Sampai jumpa kembali :)")
    nl()
    nl()
    nl()

    # ── Potong Kertas ─────────────────────────────────────────────────────────
    w(CUT)

    return bytes(out)


# ─── Printer I/O ──────────────────────────────────────────────────────────────

def print_receipt(data: dict) -> tuple[bool, str]:
    """Kirim struk ke printer via serial port."""
    try:
        receipt = build_receipt(data)
        with serial.Serial(PORT, BAUDRATE, timeout=3) as ser:
            ser.write(receipt)
        logger.info("Struk berhasil dicetak.")
        return True, "Struk berhasil dicetak"
    except serial.SerialException as e:
        logger.error(f"Serial error: {e}")
        return False, f"Gagal terhubung ke printer ({PORT}): {e}"
    except Exception as e:
        logger.error(f"Error tidak terduga: {e}")
        return False, f"Error: {e}"


# ─── API Endpoints ────────────────────────────────────────────────────────────

@app.route("/print", methods=["POST"])
def endpoint_print():
    """
    POST /print
    Body JSON:
    {
      "gym": { "name": "...", "address": "..." },
      "total_price": 369000,
      "fee": 5000,
      "total_pay": 374000,
      "item_details": [
        { "item_name": "...", "item_price": 250000, "item_quantity": 1, "subtotal": 250000 }
      ]
    }
    """
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "message": "Body JSON tidak valid"}), 400

    success, message = print_receipt(data)
    return jsonify({"success": success, "message": message}), (200 if success else 500)


@app.route("/preview", methods=["POST"])
def endpoint_preview():
    """
    POST /preview  — Tampilkan preview struk dalam bentuk teks (tanpa cetak).
    Body JSON sama dengan /print.
    """
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"success": False, "message": "Body JSON tidak valid"}), 400

    try:
        receipt_bytes = build_receipt(data)
        preview = receipt_bytes.decode("cp437", errors="replace")
        return jsonify({"success": True, "preview": preview})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@app.route("/health", methods=["GET"])
def endpoint_health():
    """GET /health — Cek apakah server berjalan."""
    return jsonify({"status": "ok", "port": PORT, "baudrate": BAUDRATE})


# ─── Entry Point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    logger.info(f"Server berjalan di http://0.0.0.0:5000")
    logger.info(f"Printer  : {PORT} @ {BAUDRATE} baud | Lebar kertas: {PAPER_CHARS} karakter")
    app.run(host="0.0.0.0", port=5000, debug=False)
