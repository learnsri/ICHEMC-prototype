"""QR PNG generation for ticket tokens."""
import io

import qrcode


def qr_png(data):
    img = qrcode.make(data, box_size=8, border=4)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
