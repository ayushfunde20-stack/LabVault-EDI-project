from __future__ import annotations

from pathlib import Path
from typing import Optional
import time

import cv2
import numpy as np
import qrcode
from PIL import Image

from database.db_setup import get_connection

PROJECT_ROOT = Path(__file__).resolve().parent.parent
QR_DIR = PROJECT_ROOT / "qr_codes"


def generate_component_qr(
    component_id: str,
    label: Optional[str] = None,
    update_db: bool = True,
) -> Path:
    """Generate a QR PNG for a component ID and optionally save its path in SQLite."""
    QR_DIR.mkdir(parents=True, exist_ok=True)
    safe_id = component_id.strip().replace("/", "_").replace("\\", "_")
    out_path = QR_DIR / f"{safe_id}.png"

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(component_id.strip())
    qr.make(fit=True)

    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    img.save(out_path)

    if update_db:
        rel_path = str(out_path.relative_to(PROJECT_ROOT))
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE components
                SET qr_path = ?, updated_at = CURRENT_TIMESTAMP
                WHERE component_id = ?
                """,
                (rel_path, component_id.strip()),
            )
            conn.commit()

    return out_path


def generate_all_component_qrs() -> list[Path]:
    """Generate QR PNGs for every component currently in SQLite."""
    with get_connection() as conn:
        rows = conn.execute("SELECT component_id FROM components").fetchall()

    generated: list[Path] = []
    for row in rows:
        generated.append(generate_component_qr(row["component_id"], update_db=True))
    return generated


def _decode_with_pyzbar(bgr_image: np.ndarray) -> Optional[str]:
    try:
        from pyzbar.pyzbar import decode as pyzbar_decode  # type: ignore
    except Exception:
        return None

    results = pyzbar_decode(bgr_image)
    if not results:
        return None
    return results[0].data.decode("utf-8", errors="replace").strip()


def _decode_with_opencv(bgr_image: np.ndarray) -> Optional[str]:
    detector = cv2.QRCodeDetector()
    data, points, _ = detector.detectAndDecode(bgr_image)
    if points is not None and data:
        return data.strip()
    return None


def decode_qr_frame(bgr_image: np.ndarray) -> Optional[str]:
    """Decode a QR code from a BGR OpenCV frame using pyzbar, with OpenCV fallback."""
    if bgr_image is None or bgr_image.size == 0:
        return None

    decoded = _decode_with_pyzbar(bgr_image)
    if decoded:
        return decoded

    return _decode_with_opencv(bgr_image)


def decode_qr_image(image_path: str | Path) -> Optional[str]:
    """Decode a QR code from a saved image file."""
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Image not found: {path}")

    bgr_image = cv2.imread(str(path))
    if bgr_image is not None:
        return decode_qr_frame(bgr_image)

    with Image.open(path) as pil_img:
        rgb = np.array(pil_img.convert("RGB"))
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        return decode_qr_frame(bgr)


def scan_qr_from_webcam(
    camera_index: int = 0,
    timeout_seconds: float = 20.0,
    show_window: bool = True,
) -> Optional[str]:
    """Open a webcam feed until a QR code is decoded or timeout/ESC is reached."""
    cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        raise RuntimeError(f"Could not open webcam at index {camera_index}.")

    start_time = time.monotonic()
    detected_value: Optional[str] = None

    try:
        while (time.monotonic() - start_time) < timeout_seconds:
            ok, frame = cap.read()
            if not ok or frame is None:
                continue

            payload = decode_qr_frame(frame)
            if payload:
                detected_value = payload
                break

            if show_window:
                cv2.putText(
                    frame,
                    "Align QR code in frame (ESC to cancel)",
                    (16, 32),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.7,
                    (0, 255, 0),
                    2,
                )
                cv2.imshow("LabVault QR Scanner", frame)
                if (cv2.waitKey(1) & 0xFF) == 27:
                    break
    finally:
        cap.release()
        if show_window:
            cv2.destroyAllWindows()

    return detected_value


if __name__ == "__main__":
    paths = generate_all_component_qrs()
    print(f"Generated {len(paths)} QR codes in {QR_DIR}")
    for p in paths:
        print(f"  - {p.name} -> decoded: {decode_qr_image(p)}")