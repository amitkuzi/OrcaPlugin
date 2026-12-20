import importlib.util
import inspect
from pathlib import Path
import socket
from types import SimpleNamespace
import sys
import tomllib
import unittest
from unittest.mock import patch

import test_centauri_canvas_sync as base
ccs = base.ccs
ROOT = Path(__file__).resolve().parents[1]

def load_fixture(fake_orca=None):
    e = ROOT / "tests" / "centaurisync_test.py"
    spec = importlib.util.spec_from_file_location("centaurisync_test", e)
    module = importlib.util.module_from_spec(spec)
    if fake_orca is None:
        spec.loader.exec_module(module)
    else:
        with patch.dict(sys.modules, {"orca": fake_orca}):
            spec.loader.exec_module(module)
    return module

def metadata(path):
    text = path.read_text(encoding="utf-8").splitlines()
    i = text.index("# /// script")
    j = text.index("# ///", i+1)
    return tomllib.loads("\n".join(line[2:] for line in text[i+1:j]))["tool"]["orcaslicer"]["plugin"]

class CandidateContract(unittest.TestCase):
    def test_brand_link_and_upgrade_ids(self):
        p = metadata(ROOT / "centauri_canvas_sync" / "centauri_canvas_sync.py")
        self.assertEqual(p["id"], "centauri-canvas-sync")
        self.assertEqual(ccs.AGENT_ID, "elegoo-cc-canvas")
        self.assertEqual(p["name"], "CentauriSync")
        self.assertEqual(p["homepage"], ccs.AUTHOR_URL)
        self.assertIn('href="https://amitkuzi.github.io/"', ccs.PAGE)

    def test_test_plugin_isolated_fixture_and_registration(self):
        registry = []
        fake = SimpleNamespace(script=SimpleNamespace(ScriptPluginCapabilityBase=object),
                               plugin=lambda c: c, base=object,
                               register_capability=registry.append)
        t = load_fixture(fake)
        t.CentauriSyncSmokePackage().register_capabilities()
        self.assertEqual(registry, [t.CentauriSyncSmokeScript])
        self.assertIsNone(t.fixture_reply({"command":"other","host":"unused"}))
        msg = t.fixture_reply({"command":"fixture"})
        self.assertEqual([d["slot"] for d in msg["trays"]], ["A1","A2","A3","A4"])
        msg["trays"][0]["slot"] = "altered"
        self.assertEqual(t.fixture_reply({"command":"fixture"})["trays"][0]["slot"],"A1")
        data = metadata(ROOT / "tests" / "centaurisync_test.py")
        self.assertEqual(data["id"], "centaurisync-ui-smoke-test")
        self.assertEqual(data["version"], ccs.PLUGIN_VERSION)
        self.assertEqual(t.RELEASE_DATE, ccs.RELEASE_DATE)

    def test_print_upload_and_unknown_commands_are_denied_without_callbacks(self):
        agent = ccs.CentauriCanvasAgent()
        def no_callback(*_): self.fail("unsupported action invoked callback")
        methods = {"start_print":4,"start_send_gcode_to_sdcard":4, "start_local_print":3,
                   "start_local_print_with_record":4,"start_sdcard_print":3}
        for name,nargs in methods.items():
            f=getattr(agent,name)
            self.assertEqual(len(inspect.signature(f).parameters), nargs)
            self.assertEqual(f(*([no_callback]*nargs)), -7010)
        self.assertEqual(agent.send_message("printer",'{"other":{}}',0,0), -7010)
        self.assertTrue(agent.fetch_filament_info("printer", object()))
        self.assertTrue(agent._wake.is_set())

    def test_unrelated_preset_setup_does_not_change_presets_or_settings(self):
        from unittest.mock import Mock
        fake_orca = Mock()
        with patch.object(ccs, "orca", fake_orca), patch.object(ccs, "save_settings") as save:
            result = ccs.CentauriCanvasSetup()._handle(
                {"command":"setup","host":"127.0.0.1","preset_model":"Bambu Lab X1 Carbon"})
        self.assertIn("error", result)
        fake_orca.host.preset.printer.begin_update.assert_not_called()
        save.assert_not_called()

    def test_setup_refuses_a_preset_for_the_other_model(self):
        from unittest.mock import Mock
        fake_orca = Mock()
        known = dict(ccs.DEFAULT_SETTINGS, host="127.0.0.1", model=ccs.MODEL_CC, mainboard_id="mb")
        with patch.object(ccs, "orca", fake_orca), patch.object(ccs, "load_settings", return_value=known), \
                patch.object(ccs, "save_settings") as save:
            result = ccs.CentauriCanvasSetup()._handle(
                {"command":"setup","host":"127.0.0.1","preset_model":"Elegoo Centauri Carbon 2"})
        self.assertIn("is an Elegoo Centauri Carbon,", result["error"])
        fake_orca.host.preset.printer.begin_update.assert_not_called()
        save.assert_not_called()

    def test_carbon_2_setup_sets_agent_host_and_access_code(self):
        from unittest.mock import Mock, call
        fake_orca = Mock()
        transaction = fake_orca.host.preset.printer.begin_update.return_value
        transaction.commit.return_value = SimpleNamespace(target_name="CC2",dirty=True)
        other = dict(ccs.DEFAULT_SETTINGS, host="10.0.0.9", model=ccs.MODEL_CC, mainboard_id="old")
        with patch.object(ccs, "orca", fake_orca), patch.object(ccs, "load_settings", return_value=other), \
                patch.object(ccs, "save_settings") as save:
            result = ccs.CentauriCanvasSetup()._handle(
                {"command":"setup","host":"127.0.0.1","preset_model":"Elegoo Centauri Carbon 2",
                 "access_code":"TEST42","previous_access_code":"","previous_print_host":"10.0.0.9"})
        self.assertIn("message", result)
        self.assertEqual(transaction.set.call_args_list, [call("printer_agent", ccs.AGENT_ID),
                                                          call("print_host", "127.0.0.1"),
                                                          call("printhost_apikey", "TEST42")])
        saved = save.call_args.args[0]
        self.assertEqual((saved["host"], saved["model"], saved["mainboard_id"]), ("127.0.0.1", ccs.MODEL_CC2, ""))

    def test_centauri_2_preset_is_accepted_as_a_cc2(self):
        # Issue #6: the non-Carbon Centauri 2 (model_id Elegoo-C2) speaks the CC2 protocol.
        from unittest.mock import Mock
        fake_orca = Mock()
        transaction = fake_orca.host.preset.printer.begin_update.return_value
        transaction.commit.return_value = SimpleNamespace(target_name="C2",dirty=False)
        with patch.object(ccs, "orca", fake_orca), patch.object(ccs, "load_settings", return_value=dict(ccs.DEFAULT_SETTINGS)), \
                patch.object(ccs, "save_settings") as save:
            result = ccs.CentauriCanvasSetup()._handle(
                {"command":"setup","host":"10.0.0.18","preset_model":"Elegoo Centauri 2",
                 "access_code":"FQqcK0","previous_access_code":"","previous_print_host":""})
        self.assertIn("message", result)
        transaction.set.assert_any_call("printhost_apikey", "FQqcK0")
        saved = save.call_args.args[0]
        self.assertEqual((saved["model"], saved["printer_type"], saved["access_code"]),
                         (ccs.MODEL_CC2, "Elegoo-C2", "FQqcK0"))

    def test_centauri_preset_is_accepted_as_a_cc(self):
        from unittest.mock import Mock
        fake_orca = Mock()
        fake_orca.host.preset.printer.begin_update.return_value.commit.return_value = SimpleNamespace(target_name="C",dirty=False)
        with patch.object(ccs, "orca", fake_orca), patch.object(ccs, "load_settings", return_value=dict(ccs.DEFAULT_SETTINGS)), \
                patch.object(ccs, "save_settings") as save:
            result = ccs.CentauriCanvasSetup()._handle({"command":"setup","host":"10.0.0.5","preset_model":"Elegoo Centauri"})
        self.assertIn("message", result)
        self.assertEqual(save.call_args.args[0]["printer_type"], "Elegoo-C")
        self.assertNotIn("access_code", {k for k, v in save.call_args.args[0].items() if v})

    def test_printer_type_follows_the_preset_variant_of_the_same_protocol(self):
        settings = dict(ccs.DEFAULT_SETTINGS, host="10.0.0.18", printer_type="Elegoo-C2")
        self.assertEqual(ccs.printer_type_for(settings, "10.0.0.18", ccs.MODEL_CC2), "Elegoo-C2")
        self.assertEqual(ccs.printer_type_for(settings, "10.0.0.18", ccs.MODEL_CC), "Elegoo-CC")
        self.assertEqual(ccs.printer_type_for(settings, "10.0.0.19", ccs.MODEL_CC2), "Elegoo-CC2")

    def test_stored_access_code_belongs_to_one_host(self):
        settings = dict(ccs.DEFAULT_SETTINGS, host="10.0.0.18", access_code="FQqcK0")
        self.assertEqual(ccs.stored_access_code(settings, "10.0.0.18"), "FQqcK0")
        self.assertEqual(ccs.stored_access_code(settings, "10.0.0.19"), "")

    def test_carbon_2_setup_keeps_an_unchanged_access_code(self):
        from unittest.mock import Mock
        fake_orca = Mock()
        transaction = fake_orca.host.preset.printer.begin_update.return_value
        transaction.commit.return_value = SimpleNamespace(target_name="CC2",dirty=False)
        with patch.object(ccs, "orca", fake_orca), patch.object(ccs, "load_settings", return_value=dict(ccs.DEFAULT_SETTINGS)), \
                patch.object(ccs, "save_settings"):
            ccs.CentauriCanvasSetup()._handle(
                {"command":"setup","host":"127.0.0.1","preset_model":"Elegoo Centauri Carbon 2",
                 "access_code":"TEST42","previous_access_code":"TEST42","previous_print_host":"127.0.0.1"})
        transaction.set.assert_called_once_with("printer_agent", ccs.AGENT_ID)

    def test_setup_preserves_same_host_url_for_classic_printing(self):
        from unittest.mock import Mock
        fake_orca = Mock()
        transaction = fake_orca.host.preset.printer.begin_update.return_value
        transaction.commit.return_value = SimpleNamespace(target_name="Test",dirty=False)
        with patch.object(ccs, "orca", fake_orca), patch.object(ccs, "save_settings"):
            result = ccs.CentauriCanvasSetup()._handle(
                {"command":"setup","host":"127.0.0.1","preset_model":"Elegoo Centauri Carbon",
                 "previous_print_host":"http://127.0.0.1:3001/upload"})
        self.assertIn("message",result)
        transaction.set.assert_called_once_with("printer_agent", ccs.AGENT_ID)

    def test_setup_hint_only_for_unconfigured_centauri_presets(self):
        self.assertIn("Elegoo Centauri Carbon 2 printer preset", ccs.setup_hint("Elegoo Centauri Carbon 2", ""))
        self.assertIn(ccs.SETUP_NAME, ccs.setup_hint("Elegoo Centauri Carbon", "orca"))
        self.assertEqual(ccs.setup_hint("Elegoo Centauri Carbon 2", ccs.AGENT_ID), "")
        self.assertEqual(ccs.setup_hint("Bambu Lab X1 Carbon", ""), "")
        self.assertIn("Elegoo Centauri 2 printer preset", ccs.setup_hint("Elegoo Centauri 2", ""))
        self.assertIn("Elegoo Centauri printer preset", ccs.setup_hint("Elegoo Centauri", ""))

    def test_selecting_an_unconfigured_centauri_preset_notifies_once(self):
        from unittest.mock import Mock
        fake_orca = Mock()
        fake_orca.LifecycleEvent.PresetSelected = "PresetSelected"
        values = {"printer_model": "Elegoo Centauri Carbon 2", "printer_agent": "orca"}
        preset = fake_orca.host.preset_bundle.return_value.current_printer_preset.return_value
        preset.name = "CC2"
        preset.config_value.side_effect = values.get
        setup = ccs.CentauriCanvasSetup()
        printer = SimpleNamespace(msg="printer")
        with patch.object(ccs, "orca", fake_orca):
            setup.on_lifecycle_event("PresetSelected", printer)
            setup.on_lifecycle_event("PresetSelected", printer)
            setup.on_lifecycle_event("PresetSelected", SimpleNamespace(msg="filament"))
            setup.on_lifecycle_event("SliceStarted", printer)
            preset.name = "CC2 configured"
            values["printer_agent"] = ccs.AGENT_ID
            setup.on_lifecycle_event("PresetSelected", printer)
        fake_orca.host.ui.push_notification.assert_called_once()
        level, text = fake_orca.host.ui.push_notification.call_args.args
        self.assertIs(level, fake_orca.host.ui.NotificationLevel.RegularNotificationLevel)
        self.assertIn(ccs.SETUP_NAME, text)
        fake_orca.host.preset.printer.begin_update.assert_not_called()

    def test_a_failing_setup_reminder_never_reaches_orca(self):
        from unittest.mock import Mock
        fake_orca = Mock()
        fake_orca.LifecycleEvent.PresetSelected = "PresetSelected"
        preset = fake_orca.host.preset_bundle.return_value.current_printer_preset.return_value
        preset.name = "CC2"
        preset.config_value.side_effect = {"printer_model": "Elegoo Centauri Carbon 2", "printer_agent": ""}.get
        fake_orca.host.ui.push_notification.side_effect = AttributeError("no push_notification in this build")
        with patch.object(ccs, "orca", fake_orca), patch.object(ccs, "_log") as log:
            ccs.CentauriCanvasSetup().on_lifecycle_event("PresetSelected", SimpleNamespace(msg="printer"))
        self.assertIn("setup reminder failed: AttributeError", log.call_args.args[0])

    def test_handshake_requires_accept_and_closes_failed_connection(self):
        class MissingAccept:
            closed = False
            def settimeout(self, _): pass
            def sendall(self, _): pass
            def recv(self, _):
                return b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
            def close(self): self.closed = True
        conn = MissingAccept()
        with patch.object(socket, "create_connection", return_value=conn):
            with self.assertRaisesRegex(ccs.SdcpError, "handshake did not validate"):
                ccs.WebSocket("127.0.0.1", 1)
        self.assertTrue(conn.closed)

    def test_read_budget_rejection_closes_transport(self):
        from unittest.mock import Mock
        transport = Mock()
        ws = ccs.WebSocket.__new__(ccs.WebSocket)
        ws.sock = transport
        ws._buffer = b""
        ws.MAX_MESSAGE = 4
        transport.recv.side_effect = [bytes((0x81, 5))]
        with self.assertRaisesRegex(ccs.SdcpError, "size limit"):
            ws.recv_text(1)
        transport.close.assert_called_once()
        self.assertEqual(transport.recv.call_count, 1)

    def test_absolute_deadline_bounds_partial_frame(self):
        from unittest.mock import Mock
        transport = Mock()
        ws = ccs.WebSocket.__new__(ccs.WebSocket)
        ws.sock = transport
        ws._buffer = b""
        transport.recv.side_effect = [b"\x81", b"\x01"]
        with patch.object(ccs.time,"monotonic",side_effect=[10.0,10.3,11.1]):
            with self.assertRaises(socket.timeout):
                ws.recv_text(1.0)
        transport.close.assert_called_once()

if __name__ == "__main__":
    unittest.main()
