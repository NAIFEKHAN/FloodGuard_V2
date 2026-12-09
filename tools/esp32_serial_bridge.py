"""Windows/Laptop USB-to-HTTPS Serial Bridge for FloodGuard ESP32 soil sensors.

Architecture:
    ESP32 -> USB Serial (115200 baud) -> Laptop Bridge -> HTTPS POST -> FloodGuard EC2

Security & Safety:
- Reads SENSOR_API_KEY from environment/CLI; never logs or stores the secret.
- Always uses strict TLS certificate verification for HTTPS endpoints.
- Preserves bench isolation: leaves village_lgd_code omitted for FG-BENCH-001
  unless explicitly assigned.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import ssl
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_BAUD = 115200
DEFAULT_SENSOR_ID = "FG-BENCH-001"
DEFAULT_API_URL = "https://floodguard-porject.duckdns.org"
DEFAULT_SERIAL_TIMEOUT_SEC = 2.0
DEFAULT_MIN_UPLOAD_INTERVAL_SEC = 5.0
DEFAULT_DEDUP_WINDOW_SEC = 30.0
DEFAULT_RECONNECT_BASE_SEC = 2.0
DEFAULT_RECONNECT_MAX_SEC = 30.0

KNOWN_ESP_VID_PIDS = {
    (0x10C4, 0xEA60): "Silicon Labs CP210x USB-to-UART",
    (0x1A86, 0x7523): "WCH CH340 USB-Serial",
    (0x1A86, 0x55D4): "WCH CH9102 USB-Serial",
    (0x0403, 0x6001): "FTDI FT232R USB-UART",
    (0x303A, 0x1001): "Espressif ESP32 Native USB JTAG/Serial",
}

RAW_ADC_RE = re.compile(r"^Raw\s+ADC:\s*(-?\d+)\s*$", re.IGNORECASE)
MOISTURE_RE = re.compile(r"^Moisture:\s*(-?\d+(?:\.\d+)?)\s*%?\s*$", re.IGNORECASE)
STATUS_RE = re.compile(r"^Status:\s*([A-Za-z_]+)\s*$", re.IGNORECASE)


def _import_pyserial() -> tuple[Any, Any]:
    try:
        import serial  # type: ignore[import-untyped]
        from serial.tools import list_ports  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError(
            "pyserial is required for live COM port access. "
            "Install with: pip install pyserial"
        ) from exc
    return serial, list_ports


def list_serial_ports() -> list[dict[str, Any]]:
    """Return metadata for currently attached serial ports."""
    _, list_ports = _import_pyserial()
    ports: list[dict[str, Any]] = []
    for port in sorted(list_ports.comports(), key=lambda item: item.device):
        vid = getattr(port, "vid", None)
        pid = getattr(port, "pid", None)
        likely_esp32 = (vid, pid) in KNOWN_ESP_VID_PIDS or any(
            token in (port.description or "").upper()
            for token in ("CP210", "CH340", "CH910", "FTDI", "ESP32", "UART", "SERIAL")
        )
        ports.append(
            {
                "device": port.device,
                "description": port.description or "",
                "hwid": port.hwid or "",
                "manufacturer": getattr(port, "manufacturer", None),
                "vid": f"0x{vid:04X}" if isinstance(vid, int) else None,
                "pid": f"0x{pid:04X}" if isinstance(pid, int) else None,
                "chip_hint": KNOWN_ESP_VID_PIDS.get((vid, pid))
                if isinstance(vid, int) and isinstance(pid, int)
                else None,
                "likely_esp32": likely_esp32,
            }
        )
    return ports


def resolve_serial_port(explicit_port: str | None = None) -> str:
    """Resolve an explicit COM port or auto-detect a single likely ESP32 USB-UART port."""
    if explicit_port and explicit_port.strip():
        return explicit_port.strip()
    ports = list_serial_ports()
    if not ports:
        raise RuntimeError(
            "No active serial COM ports detected. Connect the ESP32 via a data-capable USB cable and retry."
        )
    esp_candidates = [port for port in ports if port["likely_esp32"]]
    if len(esp_candidates) == 1:
        return str(esp_candidates[0]["device"])
    if len(ports) == 1:
        return str(ports[0]["device"])
    formatted = ", ".join(
        f"{port['device']} ({port['description'] or 'unknown'})" for port in ports
    )
    raise RuntimeError(
        f"Multiple serial ports detected ({formatted}). Specify --port explicitly."
    )


def sanitize_secret(text: str, secret: str | None) -> str:
    cleaned = str(text)
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


@dataclass
class ParsedReading:
    sensor_id: str
    soil_moisture_percent: float
    raw_value: int | None
    device_status: str | None = None
    source_format: str = "unknown"
    recorded_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat()
    )


def validate_reading(
    *,
    sensor_id: str,
    soil_moisture_percent: Any,
    raw_value: Any = None,
    device_status: str | None = None,
    source_format: str = "serial",
    recorded_at: str | None = None,
) -> ParsedReading:
    """Validate parsed firmware values against FloodGuard SensorReading schema."""
    cleaned_id = str(sensor_id or "").strip()
    if not cleaned_id or len(cleaned_id) > 64:
        raise ValueError("sensor_id must be a non-empty string up to 64 chars.")

    if isinstance(soil_moisture_percent, bool):
        raise ValueError("soil_moisture_percent must be numeric, not bool.")
    try:
        moisture = float(soil_moisture_percent)
    except (TypeError, ValueError) as exc:
        raise ValueError("soil_moisture_percent must be numeric.") from exc
    if not math.isfinite(moisture) or not 0.0 <= moisture <= 100.0:
        raise ValueError("soil_moisture_percent must be finite and within 0..100.")

    parsed_raw: int | None = None
    if raw_value is not None:
        if isinstance(raw_value, bool):
            raise ValueError("raw_value must be an integer, not bool.")
        try:
            parsed_raw = int(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError("raw_value must be an integer.") from exc
        if not 0 <= parsed_raw <= 4095:
            raise ValueError("raw_value must be within 12-bit ESP32 ADC range 0..4095.")

    return ParsedReading(
        sensor_id=cleaned_id,
        soil_moisture_percent=round(moisture, 1),
        raw_value=parsed_raw,
        device_status=device_status,
        source_format=source_format,
        recorded_at=recorded_at or datetime.now(UTC).isoformat(),
    )


class SerialTelemetryParser:
    """Incremental line parser supporting both JSON and FloodGuard text serial output."""

    def __init__(self, *, default_sensor_id: str = DEFAULT_SENSOR_ID) -> None:
        self.default_sensor_id = default_sensor_id
        self._pending_raw: int | None = None
        self._pending_moisture: float | None = None
        self._pending_status: str | None = None
        self._suppress_next_json = False

    def _reset_block(self) -> None:
        self._pending_raw = None
        self._pending_moisture = None
        self._pending_status = None

    def _try_parse_json(self, raw_json: str, *, source_format: str) -> ParsedReading | None:
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        if "soil_moisture_percent" not in payload:
            return None
        return validate_reading(
            sensor_id=str(payload.get("sensor_id") or self.default_sensor_id),
            soil_moisture_percent=payload["soil_moisture_percent"],
            raw_value=payload.get("raw_value"),
            device_status=str(payload["status"]) if payload.get("status") else None,
            source_format=source_format,
        )

    def feed_line(self, line: str) -> ParsedReading | None:
        """Consume one serial line and return a validated ParsedReading when ready."""
        text = line.strip()
        if not text:
            return None

        if text.startswith("FG_SERIAL:"):
            self._reset_block()
            self._suppress_next_json = False
            return self._try_parse_json(
                text[len("FG_SERIAL:") :].strip(), source_format="fg_serial_json"
            )

        if text == "Payload:":
            return None

        if text.startswith("{") and text.endswith("}"):
            if self._suppress_next_json:
                self._suppress_next_json = False
                return None
            parsed = self._try_parse_json(text, source_format="serial_json")
            if parsed is not None:
                self._reset_block()
                return parsed

        raw_match = RAW_ADC_RE.match(text)
        if raw_match:
            self._reset_block()
            self._pending_raw = int(raw_match.group(1))
            return None

        moisture_match = MOISTURE_RE.match(text)
        if moisture_match:
            self._pending_moisture = float(moisture_match.group(1))
            if self._pending_raw is not None:
                reading = validate_reading(
                    sensor_id=self.default_sensor_id,
                    soil_moisture_percent=self._pending_moisture,
                    raw_value=self._pending_raw,
                    device_status=self._pending_status,
                    source_format="text_block",
                )
                self._reset_block()
                # Existing firmware prints Raw ADC + Moisture right before Payload:{json}
                self._suppress_next_json = True
                return reading
            return None

        status_match = STATUS_RE.match(text)
        if status_match:
            self._pending_status = status_match.group(1).upper()
            return None

        return None


class ReadingDeduplicator:
    """Rate-limit and suppress identical consecutive sensor readings."""

    def __init__(
        self,
        *,
        min_interval_seconds: float = DEFAULT_MIN_UPLOAD_INTERVAL_SEC,
        dedup_window_seconds: float = DEFAULT_DEDUP_WINDOW_SEC,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.min_interval_seconds = max(0.0, min_interval_seconds)
        self.dedup_window_seconds = max(0.0, dedup_window_seconds)
        self.clock = clock
        self._last_sent_at: float | None = None
        self._last_fingerprint: tuple[str, float, int | None] | None = None

    def should_send(self, reading: ParsedReading) -> tuple[bool, str]:
        now = self.clock()
        fingerprint = (
            reading.sensor_id,
            round(reading.soil_moisture_percent, 1),
            reading.raw_value,
        )
        if self._last_sent_at is not None:
            elapsed = now - self._last_sent_at
            if elapsed < self.min_interval_seconds:
                return False, f"throttled ({elapsed:.1f}s < {self.min_interval_seconds:.1f}s)"
            if (
                self._last_fingerprint == fingerprint
                and elapsed < self.dedup_window_seconds
            ):
                return (
                    False,
                    f"duplicate reading suppressed within {self.dedup_window_seconds:.0f}s window",
                )
        return True, "ready"

    def mark_sent(self, reading: ParsedReading) -> None:
        self._last_sent_at = self.clock()
        self._last_fingerprint = (
            reading.sensor_id,
            round(reading.soil_moisture_percent, 1),
            reading.raw_value,
        )


def build_ingestion_payload(
    reading: ParsedReading,
    *,
    village_lgd_code: str | None = None,
    is_test: bool = True,
) -> dict[str, Any]:
    """Build exact JSON body accepted by POST /api/sensors/readings."""
    payload: dict[str, Any] = {
        "sensor_id": reading.sensor_id,
        "soil_moisture_percent": reading.soil_moisture_percent,
        "recorded_at": reading.recorded_at,
        "is_test": is_test,
    }
    if reading.raw_value is not None:
        payload["raw_value"] = reading.raw_value
    if village_lgd_code is not None and village_lgd_code.strip():
        payload["village_lgd_code"] = village_lgd_code.strip()
    return payload


def upload_reading(
    *,
    api_url: str,
    api_key: str,
    reading: ParsedReading,
    village_lgd_code: str | None = None,
    is_test: bool = True,
    timeout_seconds: float = 10.0,
) -> tuple[int, dict[str, Any]]:
    """Send one validated reading to FloodGuard EC2 with strict TLS certificate verification."""
    if not api_key or not api_key.strip():
        raise RuntimeError("SENSOR_API_KEY is required for authenticated sensor ingestion.")

    endpoint = f"{api_url.rstrip('/')}/api/sensors/readings"
    body = json.dumps(
        build_ingestion_payload(
            reading,
            village_lgd_code=village_lgd_code,
            is_test=is_test,
        )
    ).encode("utf-8")
    request = Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Sensor-Key": api_key.strip(),
        },
        method="POST",
    )
    ssl_context = ssl.create_default_context()
    try:
        with urlopen(request, timeout=timeout_seconds, context=ssl_context) as response:
            raw = response.read()
            parsed = json.loads(raw) if raw else {}
            return response.status, parsed
    except HTTPError as error:
        raw = error.read()
        try:
            detail = json.loads(raw) if raw else {"detail": error.reason}
        except json.JSONDecodeError:
            detail = {"detail": str(error.reason)}
        return error.code, detail
    except URLError as error:
        raise RuntimeError(
            sanitize_secret(f"Backend upload failed: {error.reason}", api_key)
        ) from error


def run_bridge(
    *,
    port: str | None,
    baud: int = DEFAULT_BAUD,
    sensor_id: str = DEFAULT_SENSOR_ID,
    village_lgd_code: str | None = None,
    api_url: str = DEFAULT_API_URL,
    api_key: str | None = None,
    is_test: bool = True,
    dry_run: bool = False,
    min_upload_interval: float = DEFAULT_MIN_UPLOAD_INTERVAL_SEC,
    dedup_window: float = DEFAULT_DEDUP_WINDOW_SEC,
    serial_timeout: float = DEFAULT_SERIAL_TIMEOUT_SEC,
    once: bool = False,
    max_reconnect_attempts: int | None = None,
) -> int:
    """Connect to the ESP32 COM port, parse live readings, and forward them over HTTPS."""
    serial_mod, _ = _import_pyserial()
    resolved_key = (api_key or os.environ.get("SENSOR_API_KEY") or "").strip()
    if not dry_run and not resolved_key:
        print(
            "Error: SENSOR_API_KEY environment variable (or --api-key) is required unless --dry-run is set.",
            file=sys.stderr,
        )
        return 2

    stop_requested = False

    def _handle_stop(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    parser = SerialTelemetryParser(default_sensor_id=sensor_id)
    dedup = ReadingDeduplicator(
        min_interval_seconds=min_upload_interval,
        dedup_window_seconds=dedup_window,
    )
    reconnect_delay = DEFAULT_RECONNECT_BASE_SEC
    failures = 0

    print(
        f"[FloodGuard USB Bridge] Starting | target={api_url} | sensor_id={sensor_id} "
        f"| baud={baud} | mode={'DRY-RUN' if dry_run else 'LIVE UPLOAD'}"
    )
    print("[FloodGuard USB Bridge] Press Ctrl+C to stop cleanly.")

    while not stop_requested:
        active_port: str | None = None
        try:
            active_port = resolve_serial_port(port)
            print(f"[ESP32 USB: CONNECTED] Opening {active_port} @ {baud} baud...")
            with serial_mod.Serial(active_port, baudrate=baud, timeout=serial_timeout) as ser:
                reconnect_delay = DEFAULT_RECONNECT_BASE_SEC
                failures = 0
                while not stop_requested:
                    try:
                        raw_line = ser.readline()
                    except serial_mod.SerialException as exc:
                        print(f"[ESP32 USB: DISCONNECTED] Serial read error on {active_port}: {exc}")
                        break
                    if not raw_line:
                        continue
                    decoded = raw_line.decode("utf-8", errors="replace").strip()
                    if not decoded:
                        continue
                    try:
                        reading = parser.feed_line(decoded)
                    except ValueError as validation_err:
                        print(f"[Sensor Signal: INVALID] Ignored malformed reading: {validation_err}")
                        continue
                    if reading is None:
                        continue

                    print(
                        f"[Sensor Signal: VALID] sensor={reading.sensor_id} "
                        f"moisture={reading.soil_moisture_percent:.1f}% raw_adc={reading.raw_value}"
                    )
                    should_send, reason = dedup.should_send(reading)
                    if not should_send:
                        print(f"[EC2 Upload: SKIPPED] {reason}")
                        if once:
                            return 0
                        continue

                    if dry_run:
                        dedup.mark_sent(reading)
                        print("[EC2 Upload: DRY-RUN] Validation passed; upload skipped.")
                        if once:
                            return 0
                        continue

                    try:
                        status_code, body = upload_reading(
                            api_url=api_url,
                            api_key=resolved_key,
                            reading=reading,
                            village_lgd_code=village_lgd_code,
                            is_test=is_test,
                        )
                        if status_code == 202:
                            dedup.mark_sent(reading)
                            print(
                                f"[EC2 Upload: 202 ACCEPTED] sensor_status={body.get('sensor_status')} "
                                f"received_at={body.get('received_at')}"
                            )
                        else:
                            print(
                                f"[EC2 Upload: REJECTED HTTP {status_code}] "
                                f"{sanitize_secret(json.dumps(body), resolved_key)}"
                            )
                    except RuntimeError as upload_err:
                        print(f"[EC2 Upload: ERROR] {sanitize_secret(str(upload_err), resolved_key)}")

                    if once:
                        return 0

        except RuntimeError as detect_err:
            failures += 1
            print(f"[ESP32 USB: DISCONNECTED] {detect_err}")
        except serial_mod.SerialException as conn_err:
            failures += 1
            print(
                f"[ESP32 USB: DISCONNECTED] Could not open {active_port or port or 'COM port'}: {conn_err}"
            )

        if stop_requested or (
            max_reconnect_attempts is not None and failures >= max_reconnect_attempts
        ):
            break
        print(f"[ESP32 USB: RECONNECTING] Retrying in {reconnect_delay:.0f}s...")
        deadline = time.monotonic() + reconnect_delay
        while not stop_requested and time.monotonic() < deadline:
            time.sleep(0.2)
        reconnect_delay = min(DEFAULT_RECONNECT_MAX_SEC, reconnect_delay * 1.5)

    print("[FloodGuard USB Bridge] Stopped.")
    return 1 if failures > 0 else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Forward ESP32 soil-moisture readings from USB Serial to FloodGuard HTTPS API."
    )
    parser.add_argument("--list-ports", action="store_true", help="List detected COM ports and exit.")
    parser.add_argument("--port", default=os.environ.get("ESP32_SERIAL_PORT"), help="COM port (e.g. COM7). Auto-detected if omitted.")
    parser.add_argument("--baud", type=int, default=int(os.environ.get("ESP32_SERIAL_BAUD", DEFAULT_BAUD)), help="Serial baud rate (default: 115200).")
    parser.add_argument("--sensor-id", default=os.environ.get("ESP32_SENSOR_ID", DEFAULT_SENSOR_ID), help="Registered FloodGuard sensor ID (default: FG-BENCH-001).")
    parser.add_argument("--village-code", default=os.environ.get("ESP32_VILLAGE_LGD_CODE"), help="Optional village LGD code (leave unset for unassigned bench sensors).")
    parser.add_argument("--api-url", default=os.environ.get("FLOODGUARD_API_URL", DEFAULT_API_URL), help="FloodGuard base URL (default: https://floodguard-porject.duckdns.org).")
    parser.add_argument("--api-key", default=None, help="Sensor API key (prefer SENSOR_API_KEY env var).")
    parser.add_argument("--no-test", action="store_true", help="Mark readings with is_test=false (production village sensor only).")
    parser.add_argument("--min-interval", type=float, default=DEFAULT_MIN_UPLOAD_INTERVAL_SEC, help="Minimum seconds between uploads (default: 5).")
    parser.add_argument("--dedup-window", type=float, default=DEFAULT_DEDUP_WINDOW_SEC, help="Suppress identical repeated readings inside window seconds (default: 30).")
    parser.add_argument("--serial-timeout", type=float, default=DEFAULT_SERIAL_TIMEOUT_SEC, help="Serial read timeout seconds (default: 2).")
    parser.add_argument("--dry-run", action="store_true", help="Read and validate serial readings without posting to EC2.")
    parser.add_argument("--once", action="store_true", help="Exit after processing one valid reading or initial failure.")
    args = parser.parse_args(argv)

    if args.list_ports:
        try:
            ports = list_serial_ports()
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps({"port_count": len(ports), "ports": ports}, indent=2))
        return 0

    return run_bridge(
        port=args.port,
        baud=args.baud,
        sensor_id=args.sensor_id,
        village_lgd_code=args.village_code,
        api_url=args.api_url,
        api_key=args.api_key,
        is_test=not args.no_test,
        dry_run=args.dry_run,
        min_upload_interval=args.min_interval,
        dedup_window=args.dedup_window,
        serial_timeout=args.serial_timeout,
        once=args.once,
    )


if __name__ == "__main__":
    raise SystemExit(main())
