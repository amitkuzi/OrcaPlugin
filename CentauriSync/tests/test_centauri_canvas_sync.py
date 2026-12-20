"""Offline tests: pure mapping, payload shape, and a full agent run against a mock SDCP printer.

Run:  python -m unittest discover -s tests -v   (from the repository root)
"""

import base64
import hashlib
import json
import re
import socket
import struct
import sys
import threading
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "centauri_canvas_sync"))

import centauri_canvas_sync as ccs  # noqa: E402  (orca is absent -> stub bases)


CANVAS_REPLY = {
    "Ack": 0,
    "active_canvas_id": 0,
    "active_tray_id": 1,
    "auto_refill": False,
    "canvas_list": [{
        "canvas_id": 0,
        "connected": 1,
        "tray_list": [
            {"tray_id": 1, "brand": "ELEGOO", "filament_type": "PLA", "filament_name": "PLA Matte",
             "filament_code": "0x0000", "filament_color": "#1A2B3C", "min_nozzle_temp": 190,
             "max_nozzle_temp": 230, "status": 2},
            {"tray_id": 0, "brand": "ELEGOO", "filament_type": "PETG", "filament_name": "PETG",
             "filament_color": "#FF0000", "status": 1},
            {"tray_id": 2, "brand": "", "filament_type": "", "filament_name": "",
             "filament_color": "", "status": 0},
            {"tray_id": 3, "brand": "Polymaker", "filament_type": "ABS", "filament_name": "PolyLite ABS",
             "filament_color": "0xFFFFFF", "status": 2},
        ],
    }],
}


# GetCanvasInfo (method 2005) result recorded from a Centauri Carbon 2 (firmware 02.01.01.13).
CC2_CANVAS_INFO = {
    "active_canvas_id": 0,
    "active_tray_id": 1,
    "auto_refill": False,
    "canvas_list": [{
        "canvas_id": 0,
        "connected": 1,
        "tray_list": [
            {"brand": "ELEGOO", "filament_code": "0x0009", "filament_color": "#000000", "filament_name": "PLA Basic",
             "filament_type": "PLA", "max_nozzle_temp": 230, "min_nozzle_temp": 190, "status": 1, "tray_id": 0},
            {"brand": "Generic", "filament_code": "0x0009", "filament_color": "#F72221", "filament_name": "PLA Basic",
             "filament_type": "PLA", "max_nozzle_temp": 230, "min_nozzle_temp": 190, "status": 2, "tray_id": 1},
            {"brand": "Generic", "filament_code": "0x0009", "filament_color": "#FFF242", "filament_name": "PLA Basic",
             "filament_type": "PLA", "max_nozzle_temp": 230, "min_nozzle_temp": 190, "status": 1, "tray_id": 2},
            {"brand": "ELEGOO", "filament_code": "0x0000", "filament_color": "#FFFFFF", "filament_name": "PLA",
             "filament_type": "PLA", "max_nozzle_temp": 230, "min_nozzle_temp": 190, "status": 1, "tray_id": 3},
        ],
    }],
}

CC2_DISCOVERY_RESULT = {"host_name": "Elegoo Centauri Carbon 2", "lan_status": 1, "machine_model": "Centauri Carbon 2",
                        "protocol_version": "1.0.0", "sn": "F01TESTSERIAL00", "token_status": 1}


class PureHelpers(unittest.TestCase):
    def test_version_matches_header(self):
        text = (ROOT / "centauri_canvas_sync" / "centauri_canvas_sync.py").read_text(encoding="utf-8")
        header = re.search(r'^# version = "([^"]+)"', text, re.M).group(1)
        self.assertEqual(header, ccs.PLUGIN_VERSION)
        self.assertRegex(ccs.RELEASE_DATE, r"^\d{4}-\d{2}-\d{2}$")

    def test_normalize_color(self):
        self.assertEqual(ccs.normalize_color("#1a2b3c"), "1A2B3CFF")
        self.assertEqual(ccs.normalize_color("0xffffff"), "FFFFFFFF")
        self.assertEqual(ccs.normalize_color("ABC"), "AABBCCFF")
        self.assertEqual(ccs.normalize_color("11223344"), "11223344")
        self.assertEqual(ccs.normalize_color("nope"), "")
        self.assertEqual(ccs.normalize_color(""), "")

    def test_parse_host(self):
        self.assertEqual(ccs.parse_host("http://192.168.1.12:3030/x"), "192.168.1.12")
        self.assertEqual(ccs.parse_host(" 192.168.1.12 "), "192.168.1.12")
        self.assertEqual(ccs.parse_host(""), "")

    def test_resolve_filament_id(self):
        self.assertEqual(ccs.resolve_filament_id("ELEGOO", "PLA Matte", "PLA"), ("OFsB2lxm", "elegoo"))
        self.assertEqual(ccs.resolve_filament_id("Elegoo", "", "PETG"), ("OFLcd093", "elegoo"))
        self.assertEqual(ccs.resolve_filament_id("Polymaker", "PolyLite ABS", "ABS"), ("OFY9muEs", "generic"))
        self.assertEqual(ccs.resolve_filament_id("Foo", "Bar", "PVA"), ("", "type-only"))
        overrides = {"polymaker|polylite abs": "GFB99"}
        self.assertEqual(ccs.resolve_filament_id("Polymaker", "PolyLite ABS", "ABS", overrides), ("GFB99", "override"))

    def test_canvas_to_trays_order_and_presence(self):
        trays = ccs.canvas_to_trays(CANVAS_REPLY)
        self.assertEqual([t["label"] for t in trays], ["A1", "A2", "A3", "A4"])
        self.assertEqual(trays[0]["filament_type"], "PETG")
        self.assertEqual(trays[1]["filament_id"], "OFsB2lxm")
        self.assertEqual(trays[1]["color"], "1A2B3CFF")
        self.assertFalse(trays[2]["present"])
        self.assertEqual(trays[3]["id_source"], "generic")

    def test_push_status_shape(self):
        msg = ccs.build_push_status(ccs.canvas_to_trays(CANVAS_REPLY), 7)
        ams = msg["print"]["ams"]
        self.assertEqual(msg["print"]["command"], "push_status")
        self.assertEqual(msg["print"]["printer_type"], "Elegoo-CC")
        self.assertEqual(ams["ams_exist_bits"], "1")
        self.assertEqual(ams["tray_exist_bits"], "B")  # slots 0,1,3
        tray = ams["ams"][0]["tray"]
        self.assertEqual(tray[1]["tray_color"], "1A2B3CFF")
        self.assertEqual(tray[1]["cols"], ["1A2B3CFF"])
        self.assertEqual(tray[2]["tray_slot_placeholder"], "1")

    def test_extract_nested(self):
        self.assertIs(ccs.extract_canvas_result({"Data": {"result": CANVAS_REPLY}}), CANVAS_REPLY)
        self.assertIsNone(ccs.extract_canvas_result({"Ack": 0}))

    def test_describe_errors_are_actionable(self):
        text = ccs.describe_network_error(socket.timeout("timed out"), "10.0.0.9")
        self.assertIn("10.0.0.9", text)
        self.assertIn("IP address", text)
        self.assertIn("refused", ccs.describe_network_error(ConnectionRefusedError(), "h"))
        self.assertIn("h:1883", ccs.describe_network_error(ConnectionRefusedError(), "h", ccs.CC2_MQTT_PORT))

    def test_discovery_replies_identify_the_model(self):
        cc = ccs.parse_discovery_reply({"Id": "x", "Data": {"Name": "CC", "MachineName": "Centauri Carbon",
                                                            "MainboardID": "abc", "FirmwareVersion": "V1.1"}}, "10.0.0.2")
        self.assertEqual((cc["model"], cc["mainboard_id"], cc["firmware"]), (ccs.MODEL_CC, "abc", "V1.1"))
        cc2 = ccs.parse_discovery_reply({"id": 0, "result": CC2_DISCOVERY_RESULT}, "10.0.0.3")
        self.assertEqual((cc2["model"], cc2["mainboard_id"], cc2["host"]), (ccs.MODEL_CC2, "F01TESTSERIAL00", "10.0.0.3"))
        self.assertEqual(cc2["machine"], "Centauri Carbon 2")
        self.assertIsNone(ccs.parse_discovery_reply({"id": 0, "result": {"lan_status": 1}}, "h"))
        self.assertIsNone(ccs.parse_discovery_reply([1], "h"))

    def test_access_code_ignores_orca_placeholder(self):
        self.assertEqual(ccs.effective_access_code(" TEST42 "), "TEST42")
        self.assertEqual(ccs.effective_access_code("88888888"), "")
        self.assertEqual(ccs.effective_access_code(None), "")
        self.assertEqual(ccs.Cc2Client("h", "88888888").access_code, ccs.CC2_DEFAULT_ACCESS_CODE)

    def test_stored_identity_belongs_to_one_host(self):
        settings = dict(ccs.DEFAULT_SETTINGS, host="http://10.0.0.3", model="cc2", mainboard_id="SN")
        self.assertEqual(ccs.stored_identity(settings, "10.0.0.3"), ("cc2", "SN"))
        self.assertEqual(ccs.stored_identity(settings, "10.0.0.4"), ("", ""))
        self.assertEqual(ccs.stored_identity(dict(settings, model="bogus"), "10.0.0.3"), ("", "SN"))

    def test_cc2_canvas_info_maps_like_the_cc(self):
        canvas = ccs.extract_canvas_result({"canvas_info": CC2_CANVAS_INFO, "error_code": 0})
        self.assertIs(canvas, CC2_CANVAS_INFO)
        trays = ccs.canvas_to_trays(canvas)
        self.assertEqual([t["label"] for t in trays], ["A1", "A2", "A3", "A4"])
        self.assertTrue(all(t["present"] for t in trays))
        self.assertEqual((trays[0]["filament_id"], trays[0]["id_source"]), ("OFm06H6V", "elegoo"))
        self.assertEqual((trays[1]["filament_id"], trays[1]["id_source"]), ("OFDSrzZ8", "generic"))
        self.assertEqual(trays[1]["color"], "F72221FF")
        msg = ccs.build_push_status(trays, 1, ccs.PRINTER_TYPES[ccs.MODEL_CC2])
        self.assertEqual(msg["print"]["printer_type"], "Elegoo-CC2")
        self.assertEqual(msg["print"]["ams"]["tray_exist_bits"], "F")


# ---------------------------------------------------------------------------------------------
# Mock SDCP printer (WebSocket server on an ephemeral port)
# ---------------------------------------------------------------------------------------------

class MockPrinter:
    MAINBOARD = "2063141701045b4000000c0000000000"

    def __init__(self):
        self.server = socket.socket()
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(4)
        self.port = self.server.getsockname()[1]
        self.requests = []
        self.canvas = json.loads(json.dumps(CANVAS_REPLY))
        self.stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self.stop:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _send(conn, text, fragment=False):
        data = text.encode()
        def frame(op, payload, fin=True):
            head = bytes([(0x80 if fin else 0) | op])
            n = len(payload)
            head += bytes([n]) if n < 126 else (bytes([126]) + struct.pack("!H", n) if n < 65536 else bytes([127]) + struct.pack("!Q", n))
            return head + payload
        if fragment:
            mid = len(data) // 2
            conn.sendall(frame(0x1, data[:mid], False) + frame(0x9, b"hi") + frame(0x0, data[mid:], True))
        else:
            conn.sendall(frame(0x1, data))

    @staticmethod
    def _recv_frame(conn, buf):
        def need(n):
            nonlocal buf
            while len(buf) < n:
                chunk = conn.recv(65536)
                if not chunk:
                    raise ConnectionError
                buf += chunk
            out, buf = buf[:n], buf[n:]
            return out
        h = need(2)
        op, n = h[0] & 0x0F, h[1] & 0x7F
        if n == 126:
            n = struct.unpack("!H", need(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", need(8))[0]
        assert h[1] & 0x80, "client frames must be masked"
        mask = need(4)
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(need(n)))
        return op, payload, buf

    def _serve(self, conn):
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                head += conn.recv(4096)
            key = re.search(rb"Sec-WebSocket-Key: (\S+)", head).group(1).decode()
            accept = base64.b64encode(hashlib.sha1((key + ccs.WebSocket.GUID).encode()).digest()).decode()
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode())
            # unsolicited status push, like the real printer
            self._send(conn, json.dumps({"Status": {"CurrentStatus": [0]}, "MainboardID": self.MAINBOARD,
                                         "Topic": "sdcp/status/" + self.MAINBOARD}))
            buf = b""
            count = 0
            while not self.stop:
                op, payload, buf = self._recv_frame(conn, buf)
                if op == 0x8:
                    return
                if op != 0x1:
                    continue
                req = json.loads(payload)
                self.requests.append(req)
                data = req["Data"]
                body = {"Ack": 0}
                if data["Cmd"] == ccs.CMD_CANVAS_STATUS:
                    body = self.canvas
                elif data["Cmd"] == ccs.CMD_ATTRIBUTES:
                    self._send(conn, json.dumps({"Attributes": {"Name": "Mock CC", "MainboardID": self.MAINBOARD,
                                                                "FirmwareVersion": "V1.4.49"}}))
                    continue
                count += 1
                reply = {"Id": "x", "Data": {"Cmd": data["Cmd"], "Data": body, "RequestID": data["RequestID"],
                                              "MainboardID": self.MAINBOARD, "TimeStamp": 0},
                         "Topic": "sdcp/response/" + self.MAINBOARD}
                self._send(conn, json.dumps(reply), fragment=(count == 2))
        except (OSError, ConnectionError, AssertionError):
            pass
        finally:
            conn.close()

    def close(self):
        self.stop = True
        self.server.close()


class SdcpAgainstMock(unittest.TestCase):
    def setUp(self):
        self.printer = MockPrinter()
        self._port = ccs.SDCP_PORT
        ccs.SDCP_PORT = self.printer.port
        self._discover = ccs.discover_printers
        ccs.discover_printers = lambda *a, **k: []  # no UDP in tests
        self._load_settings = ccs.load_settings

    def tearDown(self):
        ccs.SDCP_PORT = self._port
        ccs.discover_printers = self._discover
        ccs.load_settings = self._load_settings
        self.printer.close()

    def test_client_learns_mainboard_and_reads_canvas(self):
        client = ccs.SdcpClient("127.0.0.1")
        client.connect()
        try:
            self.assertEqual(client.mainboard_id, MockPrinter.MAINBOARD)
            self.assertEqual(client.printer_name, "Mock CC")
            for _ in range(3):  # second reply is fragmented with a ping in between
                canvas = client.get_canvas()
                self.assertEqual(len(canvas["canvas_list"][0]["tray_list"]), 4)
        finally:
            client.close()
        cmd_req = [r for r in self.printer.requests if r["Data"]["Cmd"] == ccs.CMD_CANVAS_STATUS][0]
        self.assertEqual(cmd_req["Topic"], "sdcp/request/" + MockPrinter.MAINBOARD)
        self.assertEqual(cmd_req["Data"]["MainboardID"], MockPrinter.MAINBOARD)

    def test_agent_pushes_ams_and_reports_connect(self):
        ccs.load_settings = lambda: dict(ccs.DEFAULT_SETTINGS, poll_seconds=1.0)
        agent = ccs.CentauriCanvasAgent()
        events, messages = [], []
        got = threading.Event()
        agent.set_on_local_connect_fn(lambda s, d, m: events.append((s, d, m)))
        def on_msg(dev, text):
            messages.append((dev, json.loads(text)))
            got.set()
        agent.set_on_local_message_fn(on_msg)

        class Params:
            dev_id = "127.0.0.1_8080"
            host = "127.0.0.1"
        self.assertEqual(agent.connect_printer(Params()), 0)
        self.addCleanup(agent.disconnect_printer)
        self.assertTrue(got.wait(5), "no push_status received")
        self.assertEqual(events[0][0], ccs.CONNECT_OK)
        self.assertEqual(events[0][1], "127.0.0.1_8080")
        dev, msg = messages[0]
        self.assertEqual(dev, "127.0.0.1_8080")
        self.assertEqual(msg["print"]["ams"]["ams"][0]["tray"][1]["tray_info_idx"], "OFsB2lxm")

        # colour change on the printer + pushall from Orca -> fresh push
        tray0 = [t for t in self.printer.canvas["canvas_list"][0]["tray_list"] if t["tray_id"] == 0][0]
        tray0["filament_color"] = "#00FF00"
        got.clear()
        before = len(messages)
        agent.send_message_to_printer("127.0.0.1_8080", json.dumps({"pushing": {"command": "pushall"}}), 0, 0)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any(
                m["print"]["ams"]["ams"][0]["tray"][0]["tray_color"] == "00FF00FF" for _, m in messages[before:]):
            time.sleep(0.05)
        self.assertTrue(any(m["print"]["ams"]["ams"][0]["tray"][0]["tray_color"] == "00FF00FF"
                            for _, m in messages[before:]))
        t0 = time.monotonic()
        agent.disconnect_printer()
        self.assertLess(time.monotonic() - t0, 3.0)

    def test_agent_reports_failure_with_reason(self):
        ccs.load_settings = lambda: dict(ccs.DEFAULT_SETTINGS)
        self.printer.close()
        agent = ccs.CentauriCanvasAgent()
        done = threading.Event()
        events = []
        agent.set_on_local_connect_fn(lambda s, d, m: (events.append((s, d, m)), done.set()))

        class Params:
            dev_id = "dev"
            host = "127.0.0.1"
        agent.connect_printer(Params())
        self.assertTrue(done.wait(10))
        state, dev, msg = events[0]
        self.assertEqual(state, ccs.CONNECT_FAILED)
        self.assertIn("127.0.0.1", msg)
        agent.disconnect_printer()

    def test_agent_preserves_legacy_mainboard_id_when_discovery_is_silent(self):
        settings = {"host": "127.0.0.1", "mainboard_id": MockPrinter.MAINBOARD}
        agent = ccs.CentauriCanvasAgent()
        received = threading.Event()
        agent.set_on_local_message_fn(lambda *_: received.set())
        with unittest.mock.patch.object(ccs, "load_settings", return_value=settings), \
                unittest.mock.patch.object(ccs, "discover_printers", return_value=[]) as discover:
            try:
                self.assertEqual(agent.connect_printer(SimpleNamespace(host=settings["host"])), ccs.NETWORK_SUCCESS)
                self.assertTrue(received.wait(5), "no CANVAS status received")
            finally:
                agent.disconnect_printer()
        discover.assert_called_once()
        first = self.printer.requests[0]["Data"]
        self.assertEqual(first["Cmd"], ccs.CMD_CANVAS_STATUS)
        self.assertEqual(first["MainboardID"], MockPrinter.MAINBOARD)


# ---------------------------------------------------------------------------------------------
# Mock Centauri Carbon 2 (MQTT 3.1.1 broker + the printer's JSON-RPC API on an ephemeral port)
# ---------------------------------------------------------------------------------------------

def mqtt_packet(first_byte, body):
    length, out = len(body), b""
    while True:
        length, digit = divmod(length, 128)
        out += bytes([digit | (0x80 if length else 0)])
        if not length:
            return bytes([first_byte]) + out + body


def mqtt_str(text):
    data = text.encode()
    return struct.pack("!H", len(data)) + data


class MockCc2Printer:
    SERIAL = CC2_DISCOVERY_RESULT["sn"]

    def __init__(self, access_code="TEST42", register_error="ok"):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(4)
        self.port = self.server.getsockname()[1]
        self.access_code = access_code
        self.register_error = register_error
        self.connects = []
        self.requests = []
        self.canvas = json.loads(json.dumps(CC2_CANVAS_INFO))
        self.stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self.stop:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _read(conn, buf):
        def need(n):
            nonlocal buf
            while len(buf) < n:
                chunk = conn.recv(65536)
                if not chunk:
                    raise ConnectionError
                buf += chunk
        need(2)
        length, scale, i = 0, 1, 1
        while True:
            need(i + 1)
            digit = buf[i]
            length += (digit & 0x7F) * scale
            scale *= 128
            i += 1
            if not digit & 0x80:
                break
        need(i + length)
        first, body, buf = buf[0], buf[i:i + length], buf[i + length:]
        return first >> 4, first & 0x0F, body, buf

    @staticmethod
    def _strings(body, count):
        out = []
        for _ in range(count):
            n = struct.unpack("!H", body[:2])[0]
            out.append(body[2:2 + n].decode())
            body = body[2 + n:]
        return out, body

    def _publish(self, conn, topic, payload, packet_id=None):
        flags = 0x30 if packet_id is None else 0x32
        pid = b"" if packet_id is None else struct.pack("!H", packet_id)
        conn.sendall(mqtt_packet(flags, mqtt_str(topic) + pid + json.dumps(payload).encode()))

    def _serve(self, conn):
        buf, packet_id = b"", 0
        try:
            while not self.stop:
                kind, flags, body, buf = self._read(conn, buf)
                if kind == 1:  # CONNECT
                    (_proto,), rest = self._strings(body, 1)
                    (client_id, user, password), _ = self._strings(rest[4:], 3)
                    self.connects.append((client_id, user, password))
                    ok = user == "elegoo" and password == self.access_code
                    conn.sendall(bytes([0x20, 2, 0, 0 if ok else 5]))
                    if not ok:
                        return
                elif kind == 8:  # SUBSCRIBE
                    assert flags == 0x2, "SUBSCRIBE must carry flags 0010"
                    conn.sendall(bytes([0x90, 3]) + body[:2] + b"\x01")
                elif kind == 3:  # PUBLISH
                    (topic,), payload = self._strings(body, 1)
                    message = json.loads(payload)
                    self.requests.append((topic, message))
                    parts = topic.split("/")
                    if topic == "elegoo/%s/api_register" % self.SERIAL:
                        cid = message["client_id"]
                        self._publish(conn, "elegoo/%s/%s/register_response" % (self.SERIAL, cid),
                                      {"client_id": cid, "error": self.register_error})
                    elif parts[-1] == "api_request" and self.register_error in ("ok", "already registered"):
                        reply_topic = "/".join(parts[:-1] + ["api_response"])
                        if message.get("method") == ccs.CC2_METHOD_CANVAS_INFO:
                            result = {"canvas_info": self.canvas, "error_code": 0}
                        else:
                            result = {"error_code": 1001}
                        # A stale answer first: the client must match on its request id.
                        self._publish(conn, reply_topic, {"id": 999999, "method": 0, "result": {}})
                        packet_id += 1
                        self._publish(conn, reply_topic, {"id": message["id"], "method": message["method"],
                                                          "result": result}, packet_id)
                elif kind == 14:  # DISCONNECT
                    return
        except (OSError, ConnectionError, AssertionError, ValueError):
            pass
        finally:
            conn.close()

    def close(self):
        self.stop = True
        self.server.close()


class Cc2AgainstMock(unittest.TestCase):
    def setUp(self):
        self.printer = MockCc2Printer()
        self.addCleanup(self.printer.close)
        patcher = unittest.mock.patch.object(ccs, "CC2_MQTT_PORT", self.printer.port)
        patcher.start()
        self.addCleanup(patcher.stop)
        discover = unittest.mock.patch.object(ccs, "discover_printers", return_value=[
            ccs.parse_discovery_reply({"id": 0, "result": CC2_DISCOVERY_RESULT}, "127.0.0.1")])
        self.discover = discover.start()
        self.addCleanup(discover.stop)

    def test_client_registers_and_reads_canvas(self):
        client = ccs.Cc2Client("127.0.0.1", "TEST42", client_id="0clitest01")
        client.connect()
        try:
            self.assertEqual(client.mainboard_id, MockCc2Printer.SERIAL)
            self.assertEqual(client.printer_name, "Elegoo Centauri Carbon 2")
            for _ in range(2):
                canvas = client.get_canvas()
                self.assertEqual(len(canvas["canvas_list"][0]["tray_list"]), 4)
            with self.assertRaisesRegex(ccs.SdcpError, "rejected request 1002"):
                client.request(1002)
        finally:
            client.close()
        self.assertEqual(self.printer.connects[0], ("0clitest01", "elegoo", "TEST42"))
        topics = [t for t, _ in self.printer.requests]
        self.assertEqual(topics[0], "elegoo/%s/api_register" % MockCc2Printer.SERIAL)
        self.assertEqual(self.printer.requests[0][1], {"request_id": "0clitest01", "client_id": "0clitest01"})
        self.assertEqual(self.printer.requests[1], ("elegoo/%s/0clitest01/api_request" % MockCc2Printer.SERIAL,
                                                    {"method": 2005, "id": 1}))

    def test_wrong_access_code_is_explained(self):
        client = ccs.Cc2Client("127.0.0.1", "WRONG1", serial=MockCc2Printer.SERIAL)
        with self.assertRaisesRegex(ccs.SdcpError, "access code"):
            client.connect()
        client.close()

    def test_stale_preset_code_falls_back_to_the_confirmed_code(self):
        # Issue #5: Orca hands the agent the code it first stored for the device, not the preset's.
        client = ccs.Cc2Client("127.0.0.1", "STALE1", serial=MockCc2Printer.SERIAL,
                               fallback_codes=("TEST42", ccs.CC2_DEFAULT_ACCESS_CODE))
        try:
            client.connect()
            self.assertEqual(client.access_code, "TEST42")
        finally:
            client.close()
        self.assertEqual([c[2] for c in self.printer.connects], ["STALE1", "TEST42"])

    def test_all_rejected_codes_explain_the_next_step(self):
        client = ccs.Cc2Client("127.0.0.1", "STALE1", serial=MockCc2Printer.SERIAL,
                               fallback_codes=("STALE1", "", ccs.CC2_DEFAULT_ACCESS_CODE))
        with self.assertRaisesRegex(ccs.AccessCodeRejected, "every fallback.*Test & preview"):
            client.connect()
        client.close()
        self.assertEqual([c[2] for c in self.printer.connects], ["STALE1", ccs.CC2_DEFAULT_ACCESS_CODE])

    def test_agent_uses_the_code_confirmed_by_setup_when_orca_passes_a_stale_one(self):
        settings = dict(ccs.DEFAULT_SETTINGS, host="127.0.0.1", model=ccs.MODEL_CC2,
                        mainboard_id=MockCc2Printer.SERIAL, access_code="TEST42", printer_type="Elegoo-C2")
        agent = ccs.CentauriCanvasAgent()
        got = threading.Event()
        events, messages = [], []
        agent.set_on_local_connect_fn(lambda s, d, m: events.append((s, d, m)))
        agent.set_on_local_message_fn(lambda d, m: (messages.append(json.loads(m)), got.set()))
        with unittest.mock.patch.object(ccs, "load_settings", return_value=settings), \
                unittest.mock.patch.object(ccs, "load_overrides", return_value={}):
            try:
                agent.connect_printer(SimpleNamespace(host="127.0.0.1", dev_id="d", password="88888888"))
                self.assertTrue(got.wait(10), agent.last_error)
            finally:
                agent.disconnect_printer()
        self.assertEqual(events[0][0], ccs.CONNECT_OK)
        self.assertEqual(messages[0]["print"]["printer_type"], "Elegoo-C2")

    def test_client_limit_is_explained(self):
        self.printer.register_error = "too many clients"
        client = ccs.Cc2Client("127.0.0.1", "TEST42", serial=MockCc2Printer.SERIAL)
        try:
            with self.assertRaisesRegex(ccs.SdcpError, "maximum number of LAN clients"):
                client.connect()
        finally:
            client.close()

    def test_agent_detects_cc2_and_pushes_cc2_type(self):
        agent = ccs.CentauriCanvasAgent()
        got = threading.Event()
        events, messages = [], []
        agent.set_on_local_connect_fn(lambda s, d, m: events.append((s, d, m)))
        agent.set_on_local_message_fn(lambda dev, text: (messages.append(json.loads(text)), got.set()))

        class Params:
            dev_id = "127.0.0.1"
            host = "127.0.0.1"
            password = "TEST42"
        with unittest.mock.patch.object(ccs, "load_settings", return_value=dict(ccs.DEFAULT_SETTINGS, poll_seconds=1.0)):
            self.assertEqual(agent.connect_printer(Params()), 0)
            self.addCleanup(agent.disconnect_printer)
            self.assertTrue(got.wait(5), "no push_status received")
        self.assertEqual(events[0][0], ccs.CONNECT_OK)
        status = messages[0]["print"]
        self.assertEqual(status["printer_type"], "Elegoo-CC2")
        self.assertEqual([t["tray_info_idx"] for t in status["ams"]["ams"][0]["tray"]],
                         ["OFm06H6V", "OFDSrzZ8", "OFDSrzZ8", "OFvgE0Zh"])
        self.assertEqual(self.printer.connects[0], (ccs.CC2_CLIENT_IDS["agent"], "elegoo", "TEST42"))

        self.printer.canvas["canvas_list"][0]["tray_list"][0]["filament_color"] = "#00FF00"
        before = len(messages)
        agent.fetch_filament_info("127.0.0.1", None)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any(
                m["print"]["ams"]["ams"][0]["tray"][0]["tray_color"] == "00FF00FF" for m in messages[before:]):
            time.sleep(0.05)
        self.assertTrue(any(m["print"]["ams"]["ams"][0]["tray"][0]["tray_color"] == "00FF00FF" for m in messages[before:]))
        agent.disconnect_printer()

    def _closed_sdcp_port(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        patcher = unittest.mock.patch.object(ccs, "SDCP_PORT", port)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_agent_finds_cc2_when_the_first_discovery_reply_is_lost(self):
        self._closed_sdcp_port()
        reply = self.discover.return_value
        self.discover.return_value = None
        self.discover.side_effect = [[], reply, reply]  # probe lost; the SDCP and CC2 clients look again
        agent = ccs.CentauriCanvasAgent()
        got = threading.Event()
        events, messages = [], []
        agent.set_on_local_connect_fn(lambda s, d, m: events.append(s))
        agent.set_on_local_message_fn(lambda dev, text: (messages.append(json.loads(text)), got.set()))
        with unittest.mock.patch.object(ccs, "load_settings", return_value=dict(ccs.DEFAULT_SETTINGS)):
            agent.connect_printer(SimpleNamespace(dev_id="cc2", host="127.0.0.1", password="TEST42"))
            self.addCleanup(agent.disconnect_printer)
            self.assertTrue(got.wait(10), "no push_status received")
        self.assertEqual(events[0], ccs.CONNECT_OK)
        self.assertEqual(messages[0]["print"]["printer_type"], "Elegoo-CC2")

    def test_setup_test_explains_both_models_when_nothing_answers(self):
        self._closed_sdcp_port()
        self.discover.return_value = []
        with unittest.mock.patch.object(ccs, "load_settings", return_value=dict(ccs.DEFAULT_SETTINGS)), \
                unittest.mock.patch.object(ccs, "save_settings") as save:
            result = ccs.CentauriCanvasSetup()._handle({"command": "test", "host": "127.0.0.1", "access_code": ""})
        self.assertIn("did not answer discovery, so both models were tried", result["error"])
        self.assertIn("As a Centauri Carbon: The printer at 127.0.0.1:%d refused" % ccs.SDCP_PORT, result["error"])
        self.assertIn("As a Centauri Carbon 2: The Centauri Carbon 2 at 127.0.0.1 did not answer discovery",
                      result["error"])
        save.assert_not_called()

    def test_agent_closes_old_cc2_session_before_opening_replacement(self):
        agent = ccs.CentauriCanvasAgent()
        old_connect_started = threading.Event()
        release_old_connect = threading.Event()
        old_closed = threading.Event()
        replacement_received = threading.Event()
        opened_before_old_closed = threading.Event()
        agent.set_on_local_message_fn(lambda device, _: replacement_received.set() if device == "replacement" else None)
        settings = dict(ccs.DEFAULT_SETTINGS, host="127.0.0.1", model=ccs.MODEL_CC2,
                        mainboard_id=MockCc2Printer.SERIAL)
        first = unittest.mock.Mock(mainboard_id=MockCc2Printer.SERIAL, printer_name="Mock CC2")
        second = unittest.mock.Mock(mainboard_id=MockCc2Printer.SERIAL, printer_name="Mock CC2")
        first.get_canvas.return_value = CANVAS_REPLY
        second.get_canvas.return_value = CANVAS_REPLY

        def connect_old():
            old_connect_started.set()
            release_old_connect.wait(5)

        def connect_replacement():
            if not old_closed.is_set():
                opened_before_old_closed.set()

        first.connect.side_effect = connect_old
        first.close.side_effect = old_closed.set
        second.connect.side_effect = connect_replacement
        with unittest.mock.patch.object(ccs, "load_settings", return_value=settings), \
                unittest.mock.patch.object(ccs, "make_client", side_effect=[first, second]):
            try:
                agent.connect_printer(SimpleNamespace(host=settings["host"], dev_id="old"))
                self.assertTrue(old_connect_started.wait(5))
                old_worker = agent._worker
                agent.connect_printer(SimpleNamespace(host=settings["host"], dev_id="replacement"))
                self.assertFalse(opened_before_old_closed.wait(0.2), "the old MQTT session still owned the client ID")
                release_old_connect.set()
                self.assertTrue(replacement_received.wait(5), "replacement did not receive CANVAS status")
                old_worker.join(timeout=5)
                self.assertFalse(old_worker.is_alive())
                first.get_canvas.assert_not_called()
                second.connect.assert_called_once()
                self.assertFalse(opened_before_old_closed.is_set())
            finally:
                release_old_connect.set()
                agent.disconnect_printer()

    def test_preview_and_apply_use_the_default_when_custom_access_code_is_cleared(self):
        self.printer.access_code = ccs.CC2_DEFAULT_ACCESS_CODE
        fake_orca = unittest.mock.Mock()
        transaction = fake_orca.host.preset.printer.begin_update.return_value
        transaction.commit.return_value = SimpleNamespace(target_name="CC2", dirty=True)
        setup = ccs.CentauriCanvasSetup()
        with unittest.mock.patch.object(ccs, "orca", fake_orca), \
                unittest.mock.patch.object(ccs, "load_settings", return_value=ccs.DEFAULT_SETTINGS), \
                unittest.mock.patch.object(ccs, "save_settings"):
            preview = setup._handle({"command": "test", "host": "127.0.0.1", "access_code": ""})
            applied = setup._handle({"command": "setup", "host": "127.0.0.1", "access_code": "",
                                     "preset_model": "Elegoo Centauri Carbon 2", "previous_access_code": "OLD-CODE",
                                     "previous_print_host": "127.0.0.1"})
        self.assertIn("trays", preview)
        self.assertIn("message", applied)
        self.assertEqual(self.printer.connects[0][2], ccs.CC2_DEFAULT_ACCESS_CODE)
        transaction.set.assert_any_call("printhost_apikey", ccs.CC2_DEFAULT_ACCESS_CODE)

    def test_malformed_length_closes_transport(self):
        transport = unittest.mock.Mock()
        client = ccs.MqttClient.__new__(ccs.MqttClient)
        client.sock = transport
        client._buffer = b"\x30\xff\xff\xff\xff\x01"
        with self.assertRaisesRegex(ccs.SdcpError, "malformed"):
            client.recv(1)
        transport.close.assert_called_once()

    def test_oversized_packet_is_rejected(self):
        transport = unittest.mock.Mock()
        client = ccs.MqttClient.__new__(ccs.MqttClient)
        client.sock = transport
        client._buffer = b"\x30\x80\x80\x80\x01"  # 2 MiB remaining length
        with self.assertRaisesRegex(ccs.SdcpError, "size limit"):
            client.recv(1)
        transport.close.assert_called_once()
        transport.recv.assert_not_called()


if __name__ == "__main__":
    unittest.main()
