"""Tests for the ESP32 USB-to-HTTPS serial bridge."""

from __future__ import annotations

import ssl
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app import sensor_api
from backend.app.main import app
from tools import esp32_serial_bridge as bridge


def test_parser_reads_existing_text_block_and_suppresses_echoed_payload() -> None:
    parser = bridge.SerialTelemetryParser(default_sensor_id="FG-BENCH-001")
    assert parser.feed_line("Raw ADC: 2208") is None
    reading = parser.feed_line("Moisture: 93.7%")
    assert reading is not None
    assert reading.sensor_id == "FG-BENCH-001"
    assert reading.raw_value == 2208
    assert reading.soil_moisture_percent == 93.7
    assert reading.source_format == "text_block"

    # Existing firmware prints Payload: + JSON immediately after; parser must not emit twice
    assert parser.feed_line("Status: WET") is None
    assert parser.feed_line("Payload:") is None
    assert (
        parser.feed_line(
            '{"sensor_id":"FG-BENCH-001","soil_moisture_percent":93.7,"raw_value":2208}'
        )
        is None
    )


def test_parser_reads_fg_serial_json_and_rejects_invalid_values() -> None:
    parser = bridge.SerialTelemetryParser(default_sensor_id="FG-BENCH-001")
    reading = parser.feed_line(
        'FG_SERIAL:{"sensor_id":"FG-BENCH-001","soil_moisture_percent":52.4,"raw_value":3040}'
    )
    assert reading is not None
    assert reading.sensor_id == "FG-BENCH-001"
    assert reading.soil_moisture_percent == 52.4
    assert reading.raw_value == 3040
    assert reading.source_format == "fg_serial_json"

    with pytest.raises(ValueError):
        parser.feed_line(
            'FG_SERIAL:{"sensor_id":"FG-BENCH-001","soil_moisture_percent":120.0,"raw_value":2000}'
        )
    with pytest.raises(ValueError):
        parser.feed_line(
            'FG_SERIAL:{"sensor_id":"FG-BENCH-001","soil_moisture_percent":40.0,"raw_value":5000}'
        )


def test_deduplicator_suppresses_identical_reading_inside_window_and_allows_heartbeat() -> None:
    now = {"t": 100.0}
    dedup = bridge.ReadingDeduplicator(
        min_interval_seconds=5.0,
        dedup_window_seconds=30.0,
        clock=lambda: now["t"],
    )
    r1 = bridge.validate_reading(
        sensor_id="FG-BENCH-001", soil_moisture_percent=42.5, raw_value=3240
    )
    r_changed = bridge.validate_reading(
        sensor_id="FG-BENCH-001", soil_moisture_percent=43.0, raw_value=3230
    )

    ok, _ = dedup.should_send(r1)
    assert ok is True
    dedup.mark_sent(r1)

    now["t"] = 102.0
    ok, reason = dedup.should_send(r_changed)
    assert ok is False
    assert "throttled" in reason

    now["t"] = 110.0
    ok, reason = dedup.should_send(r1)
    assert ok is False
    assert "duplicate" in reason

    # Changed value after min_interval sends immediately
    ok, _ = dedup.should_send(r_changed)
    assert ok is True

    # Identical value after dedup_window sends as heartbeat
    now["t"] = 131.0
    ok, _ = dedup.should_send(r1)
    assert ok is True


def test_build_payload_ingests_cleanly_into_fastapi_for_bench_sensor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SENSOR_DATABASE_PATH", str(tmp_path / "bridge-test.sqlite3"))
    monkeypatch.setenv("SENSOR_API_KEY", "bridge-secret-key")
    sensor_api._village_codes.cache_clear()

    reading = bridge.validate_reading(
        sensor_id="FG-BENCH-001", soil_moisture_percent=61.2, raw_value=2862
    )
    payload = bridge.build_ingestion_payload(reading, village_lgd_code=None, is_test=True)
    assert "village_lgd_code" not in payload

    with TestClient(app) as client:
        reg = client.post(
            "/api/sensors",
            headers={"X-Sensor-Key": "bridge-secret-key"},
            json={
                "sensor_id": "FG-BENCH-001",
                "sensor_name": "FloodGuard Chennai Bench Sensor",
                "sensor_type": "soil_moisture",
                "is_test": True,
                "village_lgd_code": None,
            },
        )
        assert reg.status_code == 201

        post = client.post(
            "/api/sensors/readings",
            headers={"X-Sensor-Key": "bridge-secret-key"},
            json=payload,
        )
        assert post.status_code == 202, post.text
        data = post.json()
        assert data["sensor_id"] == "FG-BENCH-001"
        assert data["soil_moisture_percent"] == 61.2
        assert data["sensor_status"] == "online"
        assert data["is_test"] is True


def test_upload_reading_uses_strict_tls_and_redacts_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class DummyResp:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"status":"accepted","sensor_status":"online"}'

    def fake_urlopen(request, timeout=10.0, context=None):
        captured["url"] = request.full_url
        captured["key"] = request.get_header("X-sensor-key")
        captured["context"] = context
        return DummyResp()

    monkeypatch.setattr(bridge, "urlopen", fake_urlopen)
    reading = bridge.validate_reading(
        sensor_id="FG-BENCH-001", soil_moisture_percent=50.0, raw_value=3088
    )
    status, body = bridge.upload_reading(
        api_url="https://floodguard-porject.duckdns.org",
        api_key="super-secret-sensor-key",
        reading=reading,
    )
    assert status == 202
    assert body["status"] == "accepted"
    assert isinstance(captured["context"], ssl.SSLContext)
    assert captured["context"].verify_mode == ssl.CERT_REQUIRED
    assert bridge.sanitize_secret("Error with super-secret-sensor-key", "super-secret-sensor-key") == "Error with [REDACTED]"


def test_bridge_reconnects_after_serial_disconnect(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attempts = {"count": 0}

    class FakeSerialException(Exception):
        pass

    class FakeSerial:
        def __init__(self, port, baudrate=115200, timeout=2.0):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise FakeSerialException("Port busy or unplugged")
            self._lines = [
                b"Raw ADC: 2900\r\n",
                b"Moisture: 59.4%\r\n",
            ]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def readline(self):
            return self._lines.pop(0) if self._lines else b""

    fake_serial_mod = SimpleNamespace(
        Serial=FakeSerial,
        SerialException=FakeSerialException,
    )
    monkeypatch.setattr(bridge, "_import_pyserial", lambda: (fake_serial_mod, None))
    monkeypatch.setattr(bridge.time, "sleep", lambda _secs: None)

    rc = bridge.run_bridge(
        port="COM7",
        dry_run=True,
        once=True,
    )
    assert rc == 0
    assert attempts["count"] == 2
    out = capsys.readouterr().out
    assert "[ESP32 USB: RECONNECTING]" in out
    assert "[Sensor Signal: VALID] sensor=FG-BENCH-001 moisture=59.4% raw_adc=2900" in out
