"""Regression tests using current GHL source and simulated device responses."""
from __future__ import annotations

import asyncio
import ast
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from enum import StrEnum
from inspect import signature
from unittest.mock import Mock

from support import COMPONENT, load_definitions, production_namespace

NS = production_namespace()
GHLAPI = NS["GHLAPI"]
APIError = NS["GHLAPIError"]
ConnectionError = NS["GHLConnectionError"]
UncertainError = NS["GHLCommandUncertainError"]
GHLResponseType = NS["GHLResponseType"]


class SimulatedReader:
    def __init__(self, replies):
        self.replies = iter(replies)

    async def read(self, size):
        reply = next(self.replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class SimulatedWriter:
    def __init__(self):
        self.commands = []
        self.closed = 0
        self.waited = 0

    def write(self, data):
        self.commands.append(data)

    async def drain(self):
        pass

    def close(self):
        self.closed += 1

    async def wait_closed(self):
        self.waited += 1


class APITests(unittest.IsolatedAsyncioTestCase):
    def client(self, replies):
        api = GHLAPI("simulated.local", 10002)
        reader = SimulatedReader(replies)
        writer = SimulatedWriter()

        async def connect(*args, **kwargs):
            api._reader, api._writer = reader, writer

        api._async_connect = AsyncMock(side_effect=connect)
        # Avoid real delays while preserving the production retry logic.
        real_asyncio = asyncio
        NS["asyncio"] = SimpleNamespace(
            Lock=real_asyncio.Lock, wait_for=real_asyncio.wait_for,
            TimeoutError=real_asyncio.TimeoutError, sleep=AsyncMock(),
        )
        self.addCleanup(NS.__setitem__, "asyncio", real_asyncio)
        return api, writer

    async def test_read_retries_after_timeout(self):
        api, writer = self.client([asyncio.TimeoutError(), b"ACK <7.2>"])
        self.assertEqual(await api.async_command("GET SENSOR[0] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "ACK <7.2>")
        self.assertEqual(len(writer.commands), 2)

    async def test_read_fails_after_two_attempts(self):
        api, writer = self.client([asyncio.TimeoutError(), asyncio.TimeoutError()])
        with self.assertRaises(ConnectionError):
            await api.async_command("GET SENSOR[0] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE)
        self.assertEqual(len(writer.commands), 2)

    async def test_uncertain_action_is_not_repeated(self):
        api, writer = self.client([asyncio.TimeoutError(), b"ACK"])
        with self.assertRaises(UncertainError):
            await api.async_command("SET SPECIALFUNCTION WATERCHANGE[0] 1", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(len(writer.commands), 1)

    async def test_closed_connection_after_write_is_uncertain(self):
        api, writer = self.client([b"", b"ACK"])
        with self.assertRaises(UncertainError):
            await api.async_command("SET SPECIALFUNCTION MAINTENANCE[0] 1", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(len(writer.commands), 1)

    async def test_explicitly_safe_write_can_retry(self):
        api, writer = self.client([asyncio.TimeoutError(), b"ACK"])
        self.assertEqual(await api.async_command("SET ILLUMINATION MASTERBRIGHTNESS 50", expected_response=GHLResponseType.ACK_ONLY, retry_safe=True), "ACK")
        self.assertEqual(len(writer.commands), 2)

    async def test_nack_is_returned_without_retry(self):
        api, writer = self.client([b"NACK (-105)"])
        self.assertEqual(await api.async_command("SET ILLUMINATION MASTERBRIGHTNESS 50", expected_response=GHLResponseType.ACK_ONLY), "NACK (-105)")
        self.assertEqual(len(writer.commands), 1)

    async def test_malformed_write_reply_is_uncertain(self):
        api, writer = self.client([b"ACK <unexpected>"])
        with self.assertRaises(UncertainError):
            await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(len(writer.commands), 1)

    async def test_nack_after_uncertain_safe_write_stays_uncertain(self):
        api, writer = self.client([asyncio.TimeoutError(), b"NACK (-105)"])
        with self.assertRaises(UncertainError):
            await api.async_command("SET ILLUMINATION MASTERBRIGHTNESS 50", expected_response=GHLResponseType.ACK_ONLY, retry_safe=True)
        self.assertEqual(len(writer.commands), 2)

    async def test_invalid_description_character_is_replaced(self):
        api, writer = self.client([b'ACK <"Bad\x81name">'])
        with self.assertLogs("ghl-regression", "WARNING"):
            self.assertEqual(await api.async_get("SENSOR[0]", "DESCRIPTION", expected_response=GHLResponseType.ACK_TEXT), "Bad\ufffdname")
        self.assertEqual(len(writer.commands), 1)

    async def test_valid_description_characters_survive(self):
        api, _ = self.client(['ACK <"Süßwasser">'.encode("cp1252")])
        self.assertEqual(await api.async_get("SENSOR[0]", "DESCRIPTION", expected_response=GHLResponseType.ACK_TEXT), "Süßwasser")

    async def test_invalid_numeric_encoding_is_not_cleaned(self):
        api, writer = self.client([b"ACK <2\x815>", b"ACK <25>"])
        self.assertEqual(await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "25")
        self.assertEqual(len(writer.commands), 2)

    async def test_invalid_write_encoding_never_repeats_action(self):
        api, writer = self.client([b"ACK\x81", b"ACK"])
        with self.assertRaises(UncertainError):
            await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(len(writer.commands), 1)

    async def test_control_characters_never_reach_device(self):
        api, writer = self.client([])
        with self.assertRaises(APIError):
            await api.async_command("GET SENSOR[0] ACTVALUE\nSET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_VALUE)
        self.assertEqual(writer.commands, [])

    async def test_close_is_idempotent(self):
        api, writer = self.client([])
        await api._async_connect()
        await api.async_close()
        await api.async_close()
        self.assertEqual((writer.closed, writer.waited), (1, 1))
        self.assertIsNone(api._reader)
        self.assertIsNone(api._writer)

    async def test_commands_do_not_overlap(self):
        api, writer = self.client([b"ACK <1>", b"ACK <2>"])
        active = 0
        peak = 0

        async def read(size):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return b"ACK <1>"

        api._async_connect.side_effect = None
        api._reader = SimpleNamespace(read=read)
        api._writer = writer
        await asyncio.gather(api.async_command("GET SENSOR[0] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), api.async_command("GET SENSOR[1] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE))
        self.assertEqual(peak, 1)
        self.assertEqual(len(writer.commands), 2)


    async def test_n02_fragmented_plain_ack(self):
        api, writer = self.client([b"A", b"C", b"K"])
        self.assertEqual(await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY), "ACK")
        self.assertEqual(len(writer.commands), 1)

    async def test_n02_fragmented_numeric_ack(self):
        api, writer = self.client([b"AC", b"K <", b"-2.", b"500", b">"])
        self.assertEqual(await api.async_command("GET SENSOR[0] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "ACK <-2.500>")
        self.assertEqual(len(writer.commands), 1)

    async def test_n02_fragmented_text_ack(self):
        api, writer = self.client([b"ACK <", b'"S\xfc', b'\xdfwasser"', b">"])
        self.assertEqual(await api.async_command("GET SENSOR[0] DESCRIPTION", expected_response=GHLResponseType.ACK_TEXT), 'ACK <"Süßwasser">')
        self.assertEqual(len(writer.commands), 1)

    async def test_n02_empty_text_ack(self):
        api, _ = self.client([b'ACK <"', b'">'])
        self.assertEqual(await api.async_command("GET SENSOR[0] DESCRIPTION", expected_response=GHLResponseType.ACK_TEXT), 'ACK <"">')

    async def test_n02_fragmented_nack_on_get(self):
        api, writer = self.client([b"NA", b"CK (", b"-10", b"4)"])
        self.assertEqual(await api.async_command("GET SENSOR[0] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "NACK (-104)")
        self.assertEqual(len(writer.commands), 1)

    async def test_n02_fragmented_nack_on_set(self):
        api, writer = self.client([b"N", b"ACK (", b"-102", b")"])
        self.assertEqual(await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY), "NACK (-102)")
        self.assertEqual(len(writer.commands), 1)

    async def test_n02_invalid_numeric_reply_is_retried(self):
        api, writer = self.client([b"ACK <abc>", b"ACK <7.2>"])
        self.assertEqual(await api.async_command("GET SENSOR[0] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "ACK <7.2>")
        self.assertEqual(len(writer.commands), 2)

    async def test_n02_unexpected_set_reply_is_uncertain(self):
        api, writer = self.client([b"ACK <7.2>"])
        with self.assertRaises(UncertainError):
            await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(len(writer.commands), 1)

    async def test_n02_incomplete_get_reply_times_out_and_retries(self):
        api, writer = self.client([])
        real_asyncio = asyncio
        chunks = iter([b"ACK <7.", None, b"ACK <7.2>"])
        async def read(size):
            chunk = next(chunks)
            if chunk is None:
                await real_asyncio.sleep(1)
            return chunk
        reader = SimpleNamespace(read=read)
        api._reader = reader
        api._writer = writer
        async def connect(*args, **kwargs):
            api._reader = reader
            api._writer = writer
        api._async_connect = AsyncMock(side_effect=connect)
        original_timeout = NS["API_COMMAND_TIMEOUT_SECONDS"]
        NS["API_COMMAND_TIMEOUT_SECONDS"] = 0.01
        self.addCleanup(NS.__setitem__, "API_COMMAND_TIMEOUT_SECONDS", original_timeout)
        self.assertEqual(await api.async_command("GET SENSOR[0] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "ACK <7.2>")
        self.assertEqual(len(writer.commands), 2)

    async def test_n02_incomplete_set_reply_times_out_without_retry(self):
        api, writer = self.client([])
        real_asyncio = asyncio
        chunks = iter([b"AC", None])
        async def read(size):
            chunk = next(chunks)
            if chunk is None:
                await real_asyncio.sleep(1)
            return chunk
        reader = SimpleNamespace(read=read)
        api._reader = reader
        api._writer = writer
        async def connect(*args, **kwargs):
            api._reader = reader
            api._writer = writer
        api._async_connect = AsyncMock(side_effect=connect)
        original_timeout = NS["API_COMMAND_TIMEOUT_SECONDS"]
        NS["API_COMMAND_TIMEOUT_SECONDS"] = 0.01
        self.addCleanup(NS.__setitem__, "API_COMMAND_TIMEOUT_SECONDS", original_timeout)
        with self.assertRaises(UncertainError):
            await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(len(writer.commands), 1)

    async def test_n02_fragmented_numeric_reply_closed_before_end(self):
        api, writer = self.client([b"ACK <7.", b"", b"ACK <7.2>"])
        self.assertEqual(await api.async_command("GET SENSOR[0] ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "ACK <7.2>")
        self.assertEqual(len(writer.commands), 2)

class ValueTests(unittest.TestCase):
    def test_pointcount_accepts_whole_counts(self):
        for value, expected in (("0", 0), ("24.000", 24), ("25", 25), ("200", 200)):
            with self.subTest(value=value):
                self.assertEqual(NS["parse_pointcount"](value), expected)

    def test_pointcount_rejects_invalid_counts(self):
        for value in ("-1", "2.5", "nan", "inf", "-inf", "abc"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                NS["parse_pointcount"](value)

    def test_description_validation(self):
        for value in ("", "Aquarium", "a" * 16, "<Test>", "Süßwasser"):
            self.assertTrue(NS["is_valid_description"](value), value)
        for value in ('Bad"name', "a" * 17, "Bad\nname", "Bad\tname"):
            self.assertFalse(NS["is_valid_description"](value), value)

    def test_device_info_preserves_empty_name_and_identity(self):
        load_definitions("functions.py", {"device_identifier"}, NS)
        for title in ("P4", ""):
            entry = SimpleNamespace(entry_id="stable", title=title, data={"host": "test.local", "device_identifier": "stable"})
            info = NS["device_info"](entry)
            self.assertEqual(info, {"identifiers": {("pcs_ghl", "stable")}, "name": title, "manufacturer": "GHL", "configuration_url": "http://test.local"})

    def test_identity_object_id_with_old_and_new_device_info(self):
        ns = production_namespace()
        load_definitions("functions.py", {"device_identifier", "GHLIdentityMixin"}, ns)

        @dataclass
        class DataclassDeviceInfo:
            identifiers: set[tuple[str, str]]
            name: str
            manufacturer: str
            configuration_url: str

        class BaseEntity:
            suggested_object_id = None

        class TestEntity(ns["GHLIdentityMixin"], BaseEntity):
            pass

        for factory in (dict, DataclassDeviceInfo):
            ns["DeviceInfo"] = factory
            for title in ("P4", ""):
                entry = SimpleNamespace(entry_id="stable", title=title, data={
                    "host": "test.local", "device_identifier": "profilux_4_123",
                })
                for name, expected in (("firmware", "profilux_4_123_firmware"),
                                       (None, "profilux_4_123_system_firmware"),
                                       ("", "profilux_4_123_system_firmware")):
                    with self.subTest(device_info=factory.__name__, title=title, name=name):
                        BaseEntity.suggested_object_id = name
                        entity = TestEntity()
                        entity._attr_device_info = ns["device_info"](entry)
                        entity._attr_unique_id = "profilux_4_123_system_firmware"
                        self.assertEqual(entity.suggested_object_id, expected)

    def test_percentage_unit_legacy_home_assistant(self):
        ns = production_namespace()
        self.assertIs(type(ns["UNIT_PERCENTAGE"]), str)
        self.assertEqual(ns["UNIT_PERCENTAGE"], "%")
        self._assert_percentage_units(ns, ns["UNIT_PERCENTAGE"])

    def test_percentage_unit_modern_home_assistant(self):
        class UnitOfRatio(StrEnum):
            PERCENTAGE = "%"

        ns = production_namespace(unit_of_ratio=UnitOfRatio)
        self.assertIs(ns["UNIT_PERCENTAGE"], UnitOfRatio.PERCENTAGE)
        self._assert_percentage_units(ns, UnitOfRatio.PERCENTAGE)

    def _assert_percentage_units(self, ns, expected):
        class CoordinatorEntity:
            @classmethod
            def __class_getitem__(cls, item):
                return cls

        ns.update(
            GHLIdentityMixin=type("GHLIdentityMixin", (), {}),
            GHLDescriptionNameMixin=type("GHLDescriptionNameMixin", (), {}),
            CoordinatorEntity=CoordinatorEntity,
            GHLDataUpdateCoordinator=object,
            SensorEntity=type("SensorEntity", (), {}),
            NumberEntity=type("NumberEntity", (), {}),
            RestoreEntity=type("RestoreEntity", (), {}),
            SensorStateClass=SimpleNamespace(MEASUREMENT="measurement"),
            SensorDeviceClass=SimpleNamespace(HUMIDITY="humidity"),
            NumberMode=SimpleNamespace(BOX="box"),
        )
        sensor_classes = {
            "GHLSensor",
            "GHLDoserFillLevelPercentageSensor",
            "GHLIlluminationMasterBrightnessSensor",
            "GHLIlluminationBrightnessSensor",
        }
        number_classes = {
            "GHLIlluminationMasterBrightnessNumber",
            "GHLSensorSetpointNumber",
        }
        for filename, definitions in (
            ("sensor.py", sensor_classes),
            ("number.py", number_classes),
            ("history.py", {"_configured_measurement_unit"}),
        ):
            with self.subTest(filename=filename):
                tree = ast.parse((COMPONENT / filename).read_text(encoding="utf-8"))
                self.assertTrue(any(
                    isinstance(node, ast.ImportFrom)
                    and node.level == 1 and node.module == "functions"
                    and any(alias.name == "UNIT_PERCENTAGE" for alias in node.names)
                    for node in tree.body
                ))
                self.assertFalse(any(
                    isinstance(node, ast.ImportFrom)
                    and node.module == "homeassistant.const"
                    and any(alias.name == "PERCENTAGE" for alias in node.names)
                    for node in tree.body
                ))
                load_definitions(filename, definitions, ns)

        for name in (
            "GHLDoserFillLevelPercentageSensor",
            "GHLIlluminationMasterBrightnessSensor",
            "GHLIlluminationBrightnessSensor",
            "GHLIlluminationMasterBrightnessNumber",
        ):
            with self.subTest(entity=name):
                self.assertIs(ns[name]._attr_native_unit_of_measurement, expected)
                self.assertEqual(ns[name]._attr_native_unit_of_measurement, "%")

        humidity = SimpleNamespace(_sensor_type=ns["SENSOR_TYPE_HUMIDITY"])
        ns["GHLSensor"]._configure_sensor_type(humidity)
        self.assertIs(humidity._attr_native_unit_of_measurement, expected)

        humidity._resource = SimpleNamespace(resource="SENSOR", index=0)
        self.assertIs(
            ns["GHLSensorSetpointNumber"].native_unit_of_measurement.fget(humidity),
            expected,
        )
        entry = SimpleNamespace(options={
            ns["CONF_SENSOR_TYPES"]: {"0": ns["SENSOR_TYPE_HUMIDITY"]},
        })
        self.assertIs(ns["_configured_measurement_unit"](entry, humidity._resource), expected)

    def test_numeric_and_documented_switch_states(self):
        ns = production_namespace()
        load_definitions("coordinator.py", {"_convert_value", "_convert_switch_state"}, ns)
        for value in ("nan", "inf", "-inf", "abc"):
            with self.subTest(value=value), self.assertLogs("ghl-regression", "WARNING"):
                self.assertIsNone(ns["_convert_value"](value))
        self.assertEqual(ns["_convert_value"]("24.5"), 24.5)
        self.assertFalse(ns["_convert_switch_state"]("0.000", binary_only=True))
        self.assertTrue(ns["_convert_switch_state"]("1.000", binary_only=True))
        with self.assertLogs("ghl-regression", "WARNING"):
            self.assertIsNone(ns["_convert_switch_state"]("2", binary_only=True))
        self.assertTrue(ns["_convert_switch_state"]("2"))


class HistoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = production_namespace()
        load_definitions("history.py", {"GHLHistoryRecord", "_parse_history_record", "_parse_ack_value", "_api_resource_name", "_async_read_history", "_build_measurement_statistics"}, self.ns)
        self.resource = SimpleNamespace(resource="SENSOR", index=0)

    def api(self, replies):
        replies = iter(replies)
        return SimpleNamespace(async_command=AsyncMock(side_effect=lambda command, *, expected_response: next(replies)))

    async def test_bad_record_is_skipped_and_next_record_imported(self):
        api = self.api(['ACK <"1700000000,1,2,3,0">', 'ACK <"bad,1,2,3,0">', 'ACK <"1700003600,4,5,6,0">', "NACK (-104)"])
        with self.assertLogs("ghl-regression", "WARNING"):
            result = await self.ns["_async_read_history"](api, self.resource)
        self.assertEqual([r.values[0] for r in result], [1.0, 4.0])
        self.assertEqual(api.async_command.call_count, 4)
        self.assertIn("DATARECORD[2]", api.async_command.call_args_list[2].args[0])

    async def test_empty_history_ends_normally(self):
        api = self.api(["NACK (-104)"])
        self.assertEqual(await self.ns["_async_read_history"](api, self.resource), [])

    async def test_other_nack_is_not_end_of_history(self):
        api = self.api(["NACK (-102)"])
        with self.assertLogs("ghl-regression", "WARNING"):
            self.assertIsNone(await self.ns["_async_read_history"](api, self.resource))

    async def test_duplicate_timestamps_are_removed(self):
        api = self.api(['ACK <"1700000000,1,2,3,0">'] * 2 + ["NACK (-104)"])
        self.assertEqual(len(await self.ns["_async_read_history"](api, self.resource)), 1)

    async def test_communication_error_propagates(self):
        api = SimpleNamespace(async_command=AsyncMock(side_effect=self.ns["GHLConnectionError"]("test")))
        with self.assertRaises(self.ns["GHLAPIError"]):
            await self.ns["_async_read_history"](api, self.resource)

    async def test_unrepresentable_timestamp_is_rejected(self):
        self.assertIsNone(self.ns["_parse_history_record"]("-99999999999999999999999999,1,2,3,0"))
        self.assertIsNotNone(self.ns["_parse_history_record"]("1700000000,1,2,3,0"))


class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_registers_cleanup_before_connection_and_discovery(self):
        # Execute the actual setup until a simulated discovery failure. The
        # harness invokes callbacks when setup fails, as HA's lifecycle does.
        ns = production_namespace()
        load_definitions("__init__.py", {"_async_setup_entry"}, ns)
        ns["_async_migrate_device_identity"] = AsyncMock()
        callbacks = []
        clients = []
        writer = SimulatedWriter()

        class Client(ns["GHLAPI"]):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                clients.append(self)

            async def async_check_connection(self):
                self._reader = object()
                self._writer = writer

        async def discover(**kwargs):
            self.assertIn(clients[0].async_close, callbacks)
            raise RuntimeError("simulated discovery failure")

        ns.update(GHLAPI=Client, async_discover_resources=discover, CONF_HOST="host", CONF_PORT="port", ConfigEntryNotReady=RuntimeError)
        entry = SimpleNamespace(entry_id="entry", title="P4", data={"host": "test.local", "port": 10002, "device_type": "profilux_4"}, options={}, async_on_unload=callbacks.append)
        try:
            with self.assertRaisesRegex(RuntimeError, "simulated discovery failure"):
                await ns["_async_setup_entry"](SimpleNamespace(), entry)
        finally:
            for cleanup in callbacks:
                await cleanup()
        self.assertEqual(writer.closed, 1)
        self.assertIsNone(clients[0]._writer)


class SourceChecks(unittest.TestCase):
    def test_all_production_python_files_compile(self):
        for path in COMPONENT.glob("*.py"):
            with self.subTest(file=path.name):
                compile(path.read_bytes(), str(path), "exec")

    def test_translations_are_valid_json_without_duplicate_keys(self):
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise AssertionError(f"Duplicate JSON key: {key}")
                result[key] = value
            return result
        for path in (COMPONENT / "translations").glob("*.json"):
            with self.subTest(file=path.name):
                json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)


class ResponseTypeTests(unittest.IsolatedAsyncioTestCase):
    client = APITests.client

    async def test_numeric_ack_on_first_attempt(self):
        """ACK with a numeric value succeeds on the first attempt."""
        for raw, expected in ((b"ACK <7.200>", "7.200"), (b"ACK <0.000>", "0.000"), (b"ACK <-2.500>", "-2.500")):
            with self.subTest(reply=raw):
                api, writer = self.client([raw])
                self.assertEqual(await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), expected)
                self.assertEqual(writer.commands, [b"GET SENSOR[0] ACTVALUE\n"])
                self.assertEqual(writer.closed, 0)

    async def test_quoted_text_ack_on_first_attempt(self):
        """ACK with quoted text returns the text without surrounding quotes."""
        api, writer = self.client([b'ACK <"Aquarium">'])
        self.assertEqual(await api.async_get("SENSOR[0]", "DESCRIPTION", expected_response=GHLResponseType.ACK_TEXT), "Aquarium")
        self.assertEqual(len(writer.commands), 1)

    async def test_empty_quoted_description(self):
        """An empty quoted description remains an empty string."""
        api, _ = self.client([b'ACK <"">'])
        self.assertEqual(await api.async_get("SENSOR[0]", "DESCRIPTION", expected_response=GHLResponseType.ACK_TEXT), "")

    async def test_ack_with_surrounding_whitespace(self):
        """Unexpected whitespace around ACK is rejected by the strict TCP parser."""
        api, writer = self.client([b" \r\nACK <7.200>\r\n"] * 2)
        with self.assertRaises(ConnectionError):
            await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE)
        self.assertEqual(len(writer.commands), 2)

    async def test_action_ack_on_first_attempt(self):
        """An action succeeds with a plain ACK and is sent once."""
        api, writer = self.client([b"ACK"])
        self.assertEqual(await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY), "ACK")
        self.assertEqual(len(writer.commands), 1)
        self.assertEqual(writer.closed, 0)

    async def test_safe_write_ack_on_first_attempt(self):
        """A safe value write succeeds with ACK without a retry."""
        api, writer = self.client([b"ACK"])
        self.assertEqual(await api.async_command("SET ILLUMINATION MASTERBRIGHTNESS 50", expected_response=GHLResponseType.ACK_ONLY, retry_safe=True), "ACK")
        self.assertEqual(len(writer.commands), 1)

    async def test_read_nacks_return_no_value(self):
        """Documented read errors and an unknown error code return no value."""
        for code in (-1, -2, -101, -102, -103, -104, -105, -999):
            with self.subTest(code=code):
                api, writer = self.client([f"NACK ({code})".encode()])
                self.assertIsNone(await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE))
                self.assertEqual(len(writer.commands), 1)

    async def test_write_nacks_preserve_the_error_code(self):
        """Write rejections preserve the returned NACK for caller evaluation."""
        for code in (-101, -102, -105, -999):
            with self.subTest(code=code):
                reply = f"NACK ({code})"
                api, writer = self.client([reply.encode()])
                self.assertEqual(await api.async_command("SET ILLUMINATION MASTERBRIGHTNESS 50", expected_response=GHLResponseType.ACK_ONLY), reply)
                self.assertEqual(len(writer.commands), 1)

    async def test_unexpected_read_reply_is_an_api_error(self):
        """Malformed GET replies fail after the configured retry attempts."""
        for reply in (b"HELLO", b"ERROR", b"   \r\n"):
            with self.subTest(reply=reply):
                api, writer = self.client([reply] * 2)
                with self.assertRaises(ConnectionError):
                    await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE)
                self.assertEqual(len(writer.commands), 2)

    async def test_ack_without_complete_value_returns_none(self):
        """Incomplete or malformed numeric ACKs fail rather than returning a value."""
        for reply in (b"ACK", b"ACK <7.2", b"ACK 7.2>"):
            with self.subTest(reply=reply):
                api, writer = self.client([reply, b"", reply, b""])
                with self.assertRaises(ConnectionError):
                    await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE)
                self.assertEqual(len(writer.commands), 2)

    async def test_empty_unquoted_ack_value(self):
        """An empty unquoted numeric ACK is rejected by the strict parser."""
        api, writer = self.client([b"ACK <>", b"", b"ACK <>", b""])
        with self.assertRaises(ConnectionError):
            await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE)
        self.assertEqual(len(writer.commands), 2)

    async def test_malformed_write_confirmations_are_uncertain(self):
        """An unexpected write reply never counts as successful confirmation."""
        for reply in (b"HELLO", b"ACK <1>", b"   "):
            with self.subTest(reply=reply):
                api, writer = self.client([reply])
                with self.assertRaises(UncertainError):
                    await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY)
                self.assertEqual(len(writer.commands), 1)

    async def test_read_retries_after_eof(self):
        """A closed connection on a read is reconnected and retried."""
        api, writer = self.client([b"", b"ACK <1>"])
        self.assertEqual(await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "1")
        self.assertEqual(len(writer.commands), 2)

    async def test_read_retries_after_socket_error(self):
        """A socket error on a read permits a retry."""
        api, writer = self.client([OSError("simulated"), b"ACK <1>"])
        self.assertEqual(await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE), "1")
        self.assertEqual(len(writer.commands), 2)

    async def test_socket_error_after_action_does_not_retry(self):
        """A socket error after an action is sent leaves execution uncertain."""
        api, writer = self.client([OSError("simulated")])
        with self.assertRaises(UncertainError):
            await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(len(writer.commands), 1)

    async def test_connection_failure_before_sending_action_can_retry(self):
        """Failure before sending an action allows a connection retry."""
        api, writer = self.client([b"ACK"])
        connect = api._async_connect.side_effect
        attempts = 0

        async def fail_once():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectionError("not connected")
            await connect()

        api._async_connect.side_effect = fail_once
        self.assertEqual(await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY), "ACK")
        self.assertEqual((attempts, len(writer.commands)), (2, 1))

    async def test_two_connection_failures_send_nothing(self):
        """Repeated connection failure is not a possibly executed action."""
        api, writer = self.client([])
        api._async_connect.side_effect = ConnectionError("not connected")
        with self.assertRaises(ConnectionError):
            await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(writer.commands, [])
        self.assertEqual(api._async_connect.await_count, 2)

    async def test_repeated_bad_numeric_encoding_fails(self):
        """Repeated invalid encoding is reported instead of silently cleaned."""
        api, writer = self.client([b"ACK <2\x815>"] * 2)
        with self.assertRaises(ConnectionError):
            await api.async_get("SENSOR[0]", "ACTVALUE", expected_response=GHLResponseType.ACK_VALUE)
        self.assertEqual(len(writer.commands), 2)

    async def test_damaged_description_envelope_is_not_repaired(self):
        """Only a complete quoted description envelope permits replacement."""
        api, writer = self.client([b'ACK <"Bad\x81', b"", b'ACK <"Bad\x81', b""])
        with self.assertRaises(ConnectionError):
            await api.async_get("SENSOR[0]", "DESCRIPTION", expected_response=GHLResponseType.ACK_TEXT)
        self.assertEqual(len(writer.commands), 2)

    async def test_cancelled_action_is_not_repeated_and_unlocks(self):
        """Cancellation does not repeat an action or leave the command lock held."""
        api, writer = self.client([asyncio.CancelledError()])
        with self.assertRaises(asyncio.CancelledError):
            await api.async_command("SET SPECIALFUNCTION THUNDERSTORM 5", expected_response=GHLResponseType.ACK_ONLY)
        self.assertEqual(len(writer.commands), 1)
        self.assertFalse(api._lock.locked())

    async def test_close_tolerates_socket_close_error(self):
        """Closing remains safe if waiting for socket closure raises OSError."""
        api, writer = self.client([])
        await api._async_connect()
        writer.wait_closed = AsyncMock(side_effect=OSError("already closed"))
        await api.async_close()
        self.assertIsNone(api._reader)
        self.assertIsNone(api._writer)

    async def test_close_without_connection(self):
        """Closing an unused client succeeds without connecting."""
        api, writer = self.client([])
        await api.async_close()
        api._async_connect.assert_not_awaited()
        self.assertEqual(writer.closed, 0)


class ConnectionSetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = production_namespace()
        self.open_connection = AsyncMock()
        self.ns["asyncio"] = SimpleNamespace(
            Lock=asyncio.Lock, wait_for=asyncio.wait_for, TimeoutError=asyncio.TimeoutError,
            sleep=AsyncMock(), open_connection=self.open_connection,
        )
        self.api = self.ns["GHLAPI"]("test.local", 10002)

    async def test_connect_success(self):
        """A new connection stores reader and writer returned by asyncio."""
        reader, writer = object(), SimulatedWriter()
        self.open_connection.return_value = (reader, writer)
        await self.api._async_connect()
        self.assertIs(self.api._reader, reader)
        self.assertIs(self.api._writer, writer)
        self.open_connection.assert_awaited_once_with("test.local", 10002)

    async def test_open_connection_is_reused(self):
        """An existing usable connection is not opened again."""
        self.api._reader = object()
        self.api._writer = SimpleNamespace(is_closing=lambda: False)
        await self.api._async_connect()
        self.open_connection.assert_not_awaited()

    async def test_closing_connection_is_replaced(self):
        """A connection whose writer is closing is replaced."""
        self.api._reader = object()
        self.api._writer = SimpleNamespace(is_closing=lambda: True)
        reader, writer = object(), SimulatedWriter()
        self.open_connection.return_value = (reader, writer)
        await self.api._async_connect()
        self.assertIs(self.api._writer, writer)
        self.open_connection.assert_awaited_once()

    async def test_connect_errors_are_wrapped(self):
        """Socket failures and timeouts become GHL connection errors."""
        for error in (OSError("refused"), asyncio.TimeoutError()):
            with self.subTest(error=type(error).__name__):
                self.open_connection.side_effect = error
                with self.assertRaises(self.ns["GHLConnectionError"]):
                    await self.api._async_connect()
                self.assertIsNone(self.api._reader)
                self.assertIsNone(self.api._writer)

    async def test_initial_check_succeeds_first_attempt(self):
        """Initial connection checking succeeds without another attempt."""
        self.api._async_connect = AsyncMock()
        await self.api.async_check_connection()
        self.api._async_connect.assert_awaited_once()

    async def test_initial_check_retries_until_success(self):
        """Initial setup retries a failed connection and then succeeds."""
        self.api._async_connect = AsyncMock(side_effect=[self.ns["GHLConnectionError"]("failed"), None])
        await self.api.async_check_connection()
        self.assertEqual(self.api._async_connect.await_count, 2)

    async def test_initial_check_stops_at_configured_limit(self):
        """Initial setup stops after its configured number of attempts."""
        self.api._async_connect = AsyncMock(side_effect=self.ns["GHLConnectionError"]("failed"))
        with self.assertRaises(self.ns["GHLConnectionError"]):
            await self.api.async_check_connection()
        self.assertEqual(self.api._async_connect.await_count, self.ns["SETUP_CONNECTION_ATTEMPTS"])


class DiscoveryReplyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = production_namespace()
        load_definitions("discovery.py", {"GHLDiscoveredResource", "_parse_ack_value", "_get_effective_maximum_index", "_async_probe_illumination_resources"}, self.ns)
        self.ns["_async_get_description"] = AsyncMock(return_value="Aquarium")
        self.ns["_async_get_feature_available"] = AsyncMock(return_value=True)

    def api(self, replies):
        replies = iter(replies)
        return SimpleNamespace(async_command=AsyncMock(side_effect=lambda cmd, *, expected_response: next(replies)))

    async def test_normal_two_point_curve(self):
        """A normal curve reads point count and two time/brightness pairs."""
        api = self.api(["ACK <2.000>", "ACK <480>", "ACK <0>", "ACK <600>", "ACK <80>"])
        resources = await self.ns["_async_probe_illumination_resources"](api, 0)
        self.assertEqual(resources[0].data, {"point_count": 2, "curve": [{"time": 480, "brightness": 0.0}, {"time": 600, "brightness": 80.0}]})
        self.assertEqual(api.async_command.await_count, 5)

    async def test_zero_points_hidden_by_default(self):
        """A zero-point illumination channel stays hidden by default."""
        api = self.api(["ACK <0.000>"])
        self.assertEqual(await self.ns["_async_probe_illumination_resources"](api, 0), [])
        self.ns["_async_get_description"].assert_not_awaited()

    async def test_zero_points_shown_when_requested(self):
        """Show-all includes a zero-point channel with an empty curve."""
        api = self.api(["ACK <0.000>"])
        resources = await self.ns["_async_probe_illumination_resources"](api, 0, True)
        self.assertEqual(resources[0].data, {"point_count": 0, "curve": []})

    async def test_oversized_count_is_limited_to_24(self):
        """An oversized count warns and reads only indices 0 through 23."""
        api = self.api(["ACK <200>"] + ["ACK <1>"] * 48)
        with self.assertLogs("ghl-regression", "WARNING"):
            resources = await self.ns["_async_probe_illumination_resources"](api, 0)
        self.assertEqual(resources[0].data["point_count"], 24)
        self.assertEqual(len(resources[0].data["curve"]), 24)
        self.assertEqual(api.async_command.await_count, 49)
        self.assertTrue(api.async_command.call_args.args[0].endswith("BRIGHTNESS[23]"))

    async def test_fractional_and_nonfinite_counts_skip_channel(self):
        """Fractional, negative and non-finite counts skip the channel with a warning."""
        for value in ("2.5", "-1", "nan", "inf", "text"):
            with self.subTest(value=value):
                api = self.api([f"ACK <{value}>"])
                with self.assertLogs("ghl-regression", "WARNING"):
                    self.assertEqual(await self.ns["_async_probe_illumination_resources"](api, 0), [])
                self.assertEqual(api.async_command.await_count, 1)

    async def test_nack_skips_unavailable_channel(self):
        """An unavailable illumination channel is skipped on NACK."""
        api = self.api(["NACK (-101)"])
        self.assertEqual(await self.ns["_async_probe_illumination_resources"](api, 0), [])

    async def test_unexpected_count_response_warns(self):
        """An unknown response to POINTCOUNT warns and skips the channel."""
        api = self.api(["HELLO"])
        with self.assertLogs("ghl-regression", "WARNING"):
            self.assertEqual(await self.ns["_async_probe_illumination_resources"](api, 0), [])

    async def test_missing_count_value_skips_channel(self):
        """ACK without a point count does not create a curve."""
        for reply in ("ACK", "ACK <>", 'ACK <"">'):
            with self.subTest(reply=reply):
                self.assertEqual(await self.ns["_async_probe_illumination_resources"](self.api([reply]), 0), [])

    async def test_count_communication_error_warns(self):
        """Communication failure for POINTCOUNT warns and skips the channel."""
        api = SimpleNamespace(async_command=AsyncMock(side_effect=self.ns["GHLConnectionError"]("simulated")))
        with self.assertLogs("ghl-regression", "WARNING"):
            self.assertEqual(await self.ns["_async_probe_illumination_resources"](api, 0), [])

    async def test_malformed_point_does_not_hide_other_valid_points(self):
        """Discovery skips a malformed numeric point but reads the following point."""
        api = self.api(["ACK <2>", "ACK <bad>", "ACK <80>", "ACK <600>", "ACK <50>"])
        with self.assertLogs("ghl-regression", "WARNING"):
            resources = await self.ns["_async_probe_illumination_resources"](api, 0)
        self.assertEqual(resources[0].data["curve"], [{"time": 600, "brightness": 50.0}])


class HistoricalReplyTests(unittest.IsolatedAsyncioTestCase):
    setUp = HistoryTests.setUp
    api = HistoryTests.api

    async def test_normal_historical_record(self):
        """A complete historical record returns timestamp, three values and status."""
        api = self.api(['ACK <"1700000000,24.41,75.94,0,0">', "NACK (-104)"])
        records = await self.ns["_async_read_history"](api, self.resource)
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0].timestamp, records[0].values, records[0].status), (1700000000, (24.41, 75.94, 0.0), 0))

    async def test_wrong_field_count_is_skipped(self):
        """DATARECORD with too few or too many fields is skipped."""
        for value in ("1700000000,1,2,0", "1700000000,1,2,3,0,extra"):
            with self.subTest(value=value):
                api = self.api([f'ACK <"{value}">', 'ACK <"1700003600,1,2,3,0">', "NACK (-104)"])
                with self.assertLogs("ghl-regression", "WARNING"):
                    records = await self.ns["_async_read_history"](api, self.resource)
                self.assertEqual(len(records), 1)

    async def test_bad_numeric_fields_are_skipped(self):
        """Invalid value or status fields do not prevent reading the next record."""
        for value in ("1700000000,bad,2,3,0", "1700000000,1,2,3,bad"):
            with self.subTest(value=value):
                api = self.api([f'ACK <"{value}">', 'ACK <"1700003600,1,2,3,0">', "NACK (-104)"])
                with self.assertLogs("ghl-regression", "WARNING"):
                    records = await self.ns["_async_read_history"](api, self.resource)
                self.assertEqual(len(records), 1)

    async def test_missing_ack_envelope_stops_source(self):
        """A missing protocol envelope stops the source instead of inventing a record."""
        for reply in ("HELLO", "ACK", 'ACK <"incomplete'):
            with self.subTest(reply=reply), self.assertLogs("ghl-regression", "WARNING"):
                self.assertIsNone(await self.ns["_async_read_history"](self.api([reply]), self.resource))

    async def test_records_are_sorted_oldest_first(self):
        """Newest-first device records are returned in chronological order."""
        api = self.api(['ACK <"1700003600,2,0,0,0">', 'ACK <"1700000000,1,0,0,0">', "NACK (-104)"])
        records = await self.ns["_async_read_history"](api, self.resource)
        self.assertEqual([r.timestamp for r in records], [1700000000, 1700003600])

    async def test_progress_advances_over_skipped_record(self):
        """Progress advances across a skipped record without repeating its index."""
        callback = AsyncMock()
        api = self.api(['ACK <"bad,1,2,3,0">', 'ACK <"1700000000,1,2,3,0">', "NACK (-104)"])
        with self.assertLogs("ghl-regression", "WARNING"):
            await self.ns["_async_read_history"](api, self.resource, callback)
        self.assertEqual([call.args[0] for call in callback.call_args_list], [1, 2])

    async def test_completed_hour_statistics(self):
        """Valid measurements produce hourly mean, minimum and maximum."""
        result = self.ns["_build_measurement_statistics"]([(1699999200, 10.0), (1699999260, 20.0)])
        self.assertEqual(len(result), 1)
        self.assertEqual((result[0]["mean"], result[0]["min"], result[0]["max"]), (15.0, 10.0, 20.0))

    async def test_future_and_missing_values_do_not_make_statistics(self):
        """Future timestamps and missing values do not become completed-hour statistics."""
        future = int(self.ns["datetime"].now(self.ns["timezone"].utc).timestamp()) + 7200
        self.assertEqual(self.ns["_build_measurement_statistics"]([(1700000000, None), (future, 10.0)]), [])

    async def test_singleton_resource_has_no_index(self):
        """KH Director history uses an unindexed resource command."""
        api = self.api(["NACK (-104)"])
        resource = SimpleNamespace(resource="KHDIRECTOR", index=None)
        self.assertEqual(await self.ns["_async_read_history"](api, resource), [])
        api.async_command.assert_awaited_once_with("GET KHDIRECTOR DATARECORD[0]", expected_response=self.ns["GHLResponseType"].ACK_TEXT)

    async def test_indexed_director_command(self):
        """ION Director history retains its resource index."""
        api = self.api(["NACK (-104)"])
        resource = SimpleNamespace(resource="IONDIRECTOR", index=2)
        await self.ns["_async_read_history"](api, resource)
        api.async_command.assert_awaited_once_with("GET IONDIRECTOR[2] DATARECORD[0]", expected_response=self.ns["GHLResponseType"].ACK_TEXT)


class HistoryImportResultTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = production_namespace()
        load_definitions("history.py", {"GHLHistoryRecord", "GHLHistoryImportResult", "async_import_resource_history", "_build_measurement_statistics"}, self.ns)
        self.imported = []
        self.ns.update(
            history_resource_key=lambda resource: "SENSOR:0",
            _async_read_history=AsyncMock(return_value=[]),
            _measurement_entity_id=lambda **kwargs: "sensor.test",
            _value_index=lambda entry, resource: 0,
            _configured_measurement_unit=lambda entry, resource: "pH",
            _unit_class=lambda unit: None,
            _SENSOR_ERROR_MASK=512 | 1024,
            StatisticMeanType=SimpleNamespace(ARITHMETIC=1),
            async_import_statistics=lambda *args: self.imported.append(args),
        )
        self.hass = SimpleNamespace(config=SimpleNamespace(components={"recorder"}))
        self.resource = SimpleNamespace(resource="SENSOR", index=0)

    async def run_import(self):
        return await self.ns["async_import_resource_history"](self.hass, SimpleNamespace(), None, self.resource)

    async def test_valid_data_is_submitted_to_recorder(self):
        """Valid historical data is submitted to the simulated Recorder."""
        self.ns["_async_read_history"].return_value = [self.ns["GHLHistoryRecord"](1700000000, (7.2, 0, 0), 0)]
        result = await self.run_import()
        self.assertTrue(result.success)
        self.assertEqual((result.records_found, result.records_filtered, result.statistics_hours), (1, 0, 1))
        self.assertEqual(len(self.imported), 1)

    async def test_sensor_error_masks_are_filtered(self):
        """Historical sensor-error and communication-error flags filter measurements."""
        for status in (512, 1024, 1536):
            with self.subTest(status=status):
                self.ns["_async_read_history"].return_value = [self.ns["GHLHistoryRecord"](1700000000, (7.2, 0, 0), status)]
                result = await self.run_import()
                self.assertEqual((result.records_found, result.records_filtered, result.statistics_hours), (1, 1, 0))
        self.assertEqual(self.imported, [])

    async def test_nonfinite_history_values_are_filtered(self):
        """Historical NaN and infinite selected measurements are filtered."""
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                self.ns["_async_read_history"].return_value = [self.ns["GHLHistoryRecord"](1700000000, (value, 0, 0), 0)]
                result = await self.run_import()
                self.assertEqual((result.records_filtered, result.statistics_hours), (1, 0))
        self.assertEqual(self.imported, [])

    async def test_recorder_missing_reports_failure(self):
        """Missing Recorder prevents reading and reports an unsuccessful import."""
        self.hass.config.components = set()
        with self.assertLogs("ghl-regression", "WARNING"):
            result = await self.run_import()
        self.assertFalse(result.success)
        self.ns["_async_read_history"].assert_not_awaited()

    async def test_missing_entity_reports_failure(self):
        """An unregistered sensor prevents statistics submission."""
        self.ns["_async_read_history"].return_value = [self.ns["GHLHistoryRecord"](1700000000, (7.2, 0, 0), 0)]
        self.ns["_measurement_entity_id"] = lambda **kwargs: None
        with self.assertLogs("ghl-regression", "WARNING"):
            result = await self.run_import()
        self.assertFalse(result.success)
        self.assertEqual(self.imported, [])

    async def test_empty_history_is_successful_without_statistics(self):
        """An empty history is successful and does not write statistics."""
        result = await self.run_import()
        self.assertTrue(result.success)
        self.assertEqual((result.records_found, result.statistics_hours), (0, 0))
        self.assertEqual(self.imported, [])

    async def test_failed_history_read_reports_failure(self):
        """An unusable history response produces an unsuccessful import result."""
        self.ns["_async_read_history"].return_value = None
        result = await self.run_import()
        self.assertFalse(result.success)
        self.assertEqual(self.imported, [])

    async def test_history_connection_error_reports_failure(self):
        """A history connection error is converted to an unsuccessful import result."""
        self.ns["_async_read_history"].side_effect = self.ns["GHLConnectionError"]("simulated")
        with self.assertLogs("ghl-regression", "WARNING"):
            result = await self.run_import()
        self.assertFalse(result.success)
        self.assertEqual(self.imported, [])


class SetupRestartTests(unittest.IsolatedAsyncioTestCase):
    """Check deliberate setup cancellation without cancelling HA's setup task."""

    def make_case(self, worker=None):
        from copy import deepcopy
        from unittest.mock import Mock
        ns = production_namespace()
        ns.update(deepcopy=deepcopy, CONF_HOST="host", CONF_PORT="port")
        load_definitions("__init__.py", {"async_setup_entry"}, ns)
        started, release = asyncio.Event(), asyncio.Event()
        events, tasks, reloads = [], [], []
        entry = SimpleNamespace(
            entry_id="test-entry", title="Example device",
            data={"host": "old.example", "port": 10002, "access_mode": "full_access"},
            options={}, update_listeners=[],
        )
        def add_listener(callback):
            entry.update_listeners.append(callback)
            def remove():
                entry.update_listeners.remove(callback)
            return remove
        entry.add_update_listener = add_listener
        async def default_worker(hass, entry):
            started.set()
            try:
                await release.wait()
                return True
            finally:
                events.append("worker finished")
        ns["_async_setup_entry"] = worker or default_worker
        def create_task(coro, name):
            task = asyncio.create_task(coro, name=name)
            tasks.append(task)
            return task
        def reload(entry_id):
            reloads.append((entry_id, dict(entry.data)))
            events.append("reload")
        hass = SimpleNamespace(
            data={}, async_create_task=create_task,
            config_entries=SimpleNamespace(async_schedule_reload=reload),
        )
        async def cleanup(hass, entry):
            events.append("cleanup")
            hass.data.pop("pcs_ghl", None)
            return True
        ns["async_unload_entry"] = AsyncMock(side_effect=cleanup)
        task = asyncio.create_task(ns["async_setup_entry"](hass, entry))
        tasks.append(task)
        async def finish():
            for pending in tasks:
                if not pending.done():
                    pending.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.addAsyncCleanup(finish)
        return SimpleNamespace(ns=ns, hass=hass, entry=entry, started=started,
                               release=release, events=events, tasks=tasks,
                               reloads=reloads, task=task)

    async def notify(self, case):
        for listener in list(case.entry.update_listeners):
            await listener(case.hass, case.entry)

    async def test_success_removes_temporary_listener(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.release.set()
        self.assertTrue(await c.task)
        self.assertEqual(c.entry.update_listeners, [])
        self.assertEqual(c.reloads, [])

    async def test_host_change_cancels_only_worker_then_schedules_reload(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        self.assertFalse(await c.task)
        self.assertEqual(c.events, ["worker finished", "reload"])
        self.assertEqual(c.reloads[0][1]["host"], "new.example")
        self.assertFalse(c.task.cancelled())
        self.assertTrue(c.tasks[1].cancelled())
        self.assertEqual(c.entry.update_listeners, [])

    async def test_port_change_cancels_worker(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.data["port"] = 10003
        await self.notify(c)
        self.assertFalse(await c.task)
        self.assertEqual(c.reloads[0][1]["port"], 10003)

    async def test_unchanged_address_does_not_cancel_or_reload(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        await self.notify(c)
        self.assertFalse(c.tasks[1].done())
        self.assertEqual(c.reloads, [])
        c.release.set()
        self.assertTrue(await c.task)

    async def test_device_name_change_preserves_running_setup(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.title = "Renamed example"
        await self.notify(c)
        self.assertFalse(c.tasks[1].done())
        self.assertEqual(c.reloads, [])
        c.release.set()
        self.assertTrue(await c.task)
        self.assertEqual(c.reloads, [])

    async def test_option_change_preserves_running_setup(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.options = {"show_all_resources": True}
        await self.notify(c)
        self.assertFalse(c.tasks[1].done())
        self.assertEqual(c.reloads, [])
        c.release.set()
        self.assertTrue(await c.task)
        self.assertEqual(len(c.reloads), 1)

    async def test_access_mode_change_does_not_cancel_worker(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.data["access_mode"] = "read_only"
        await self.notify(c)
        self.assertFalse(c.tasks[1].done())
        self.assertEqual(c.reloads, [])
        c.release.set()
        self.assertTrue(await c.task)
        self.assertEqual(len(c.reloads), 1)

    async def test_internal_history_data_does_not_reload(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.data["history_present_resources"] = ["sensor:0"]
        await self.notify(c)
        self.assertEqual(c.reloads, [])
        c.release.set()
        self.assertTrue(await c.task)

    async def test_managed_history_options_do_not_reload(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        options = {"import_historical_data": True}
        c.hass.data["pcs_ghl"] = {c.entry.entry_id: {"history_flow_options": options}}
        c.entry.options = options
        await self.notify(c)
        self.assertEqual(c.reloads, [])
        c.release.set()
        self.assertTrue(await c.task)

    async def test_partial_setup_is_unloaded_before_reload(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.hass.data["pcs_ghl"] = {c.entry.entry_id: {"api": object()}}
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        self.assertFalse(await c.task)
        self.assertEqual(c.events, ["worker finished", "cleanup", "reload"])
        self.assertNotIn("pcs_ghl", c.hass.data)

    async def test_real_unload_closes_api_before_reload(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        load_definitions("__init__.py", {"async_unload_entry"}, c.ns)
        async def unload_platforms(*args):
            c.events.append("platforms unloaded")
            return True
        async def close():
            c.events.append("connection closed")
        c.hass.config_entries.async_unload_platforms = AsyncMock(side_effect=unload_platforms)
        c.entry.options = {"show_all_resources": True}
        c.hass.data["pcs_ghl"] = {c.entry.entry_id: {"api": SimpleNamespace(async_close=AsyncMock(side_effect=close))}}
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        self.assertFalse(await c.task)
        self.assertEqual(c.events, ["worker finished", "platforms unloaded", "connection closed", "reload"])

    async def test_reload_waits_for_partial_cleanup(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.hass.data["pcs_ghl"] = {c.entry.entry_id: {}}
        cleaning, finish_cleanup = asyncio.Event(), asyncio.Event()
        async def cleanup(hass, entry):
            cleaning.set()
            await finish_cleanup.wait()
            return True
        c.ns["async_unload_entry"].side_effect = cleanup
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        await asyncio.wait_for(cleaning.wait(), timeout=5)
        self.assertEqual(c.reloads, [])
        self.assertFalse(c.task.done())
        finish_cleanup.set()
        self.assertFalse(await c.task)
        self.assertEqual(len(c.reloads), 1)

    async def test_failed_cleanup_does_not_start_new_setup(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.hass.data["pcs_ghl"] = {c.entry.entry_id: {}}
        c.ns["async_unload_entry"].return_value = False
        c.ns["async_unload_entry"].side_effect = None
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        with self.assertLogs("ghl-regression", "ERROR"):
            self.assertFalse(await c.task)
        self.assertEqual(c.reloads, [])

    async def test_rapid_host_changes_schedule_one_reload_with_latest_data(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        for host in ["first.example", "second.example", "third.example"]:
            c.entry.data["host"] = host
            await self.notify(c)
        self.assertFalse(await c.task)
        self.assertEqual(len(c.reloads), 1)
        self.assertEqual(c.reloads[0][1]["host"], "third.example")

    async def test_pending_reload_request_is_not_duplicated(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.options = {"show_all_resources": True}
        await self.notify(c)
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        self.assertFalse(await c.task)
        self.assertEqual(len(c.reloads), 1)

    async def test_original_setup_failure_is_propagated(self):
        async def failure(hass, entry):
            raise RuntimeError("simulated setup failure")
        c = self.make_case(failure)
        with self.assertRaisesRegex(RuntimeError, "simulated setup failure"):
            await c.task
        self.assertEqual(c.entry.update_listeners, [])
        self.assertEqual(c.reloads, [])

    async def test_external_cancellation_is_propagated(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await c.task
        self.assertEqual(c.reloads, [])
        self.assertEqual(c.entry.update_listeners, [])

    async def test_shutdown_wins_over_address_change(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        c.task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await c.task
        self.assertEqual(c.reloads, [])

    async def test_other_entry_setup_is_not_cancelled(self):
        first, second = self.make_case(), self.make_case()
        await asyncio.wait_for(first.started.wait(), timeout=5)
        await asyncio.wait_for(second.started.wait(), timeout=5)
        first.entry.data["host"] = "new.example"
        await self.notify(first)
        self.assertFalse(await first.task)
        self.assertFalse(second.tasks[1].done())
        second.release.set()
        self.assertTrue(await second.task)
        self.assertEqual(second.reloads, [])

    async def test_failed_cleanup_overrides_an_earlier_reload_request(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.options = {"show_all_resources": True}
        await self.notify(c)
        c.hass.data["pcs_ghl"] = {c.entry.entry_id: {}}
        c.ns["async_unload_entry"].side_effect = None
        c.ns["async_unload_entry"].return_value = False
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        with self.assertLogs("ghl-regression", "ERROR"):
            self.assertFalse(await c.task)
        self.assertEqual(c.reloads, [])

    async def test_pending_option_reload_survives_setup_failure(self):
        release, started = asyncio.Event(), asyncio.Event()
        async def worker(hass, entry):
            started.set()
            await release.wait()
            raise RuntimeError("simulated setup failure")
        c = self.make_case(worker)
        await asyncio.wait_for(started.wait(), timeout=5)
        c.entry.options = {"show_all_resources": True}
        await self.notify(c)
        release.set()
        with self.assertRaisesRegex(RuntimeError, "simulated setup failure"):
            await c.task
        self.assertEqual(len(c.reloads), 1)

    async def test_actual_setup_discovery_is_cancelled_and_registered_api_closes(self):
        c = self.make_case()
        load_definitions("__init__.py", {"_async_setup_entry"}, c.ns)
        c.ns["_async_migrate_device_identity"] = AsyncMock()
        callbacks, clients = [], []
        c.entry.async_on_unload = callbacks.append
        writer = SimulatedWriter()
        base = c.ns["GHLAPI"]
        class Client(base):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self._reader, self._writer = object(), writer
                clients.append(self)
            async def async_check_connection(self):
                pass
        discovering = asyncio.Event()
        async def discover(**kwargs):
            discovering.set()
            await asyncio.Future()
        c.ns.update(GHLAPI=Client, async_discover_resources=discover, ConfigEntryNotReady=RuntimeError)
        c.entry.data["device_type"] = "profilux_4"
        try:
            await asyncio.wait_for(discovering.wait(), timeout=5)
        except TimeoutError:
            if c.task.done():
                await c.task
            raise
        self.assertEqual(clients[0].host, "old.example")
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        self.assertFalse(await c.task)
        # HA runs these callbacks after a false setup result and before releasing
        # its setup lock, which allows the requested reload to start.
        for cleanup in callbacks:
            await cleanup()
        self.assertEqual(writer.closed, 1)
        self.assertIsNone(clients[0]._reader)
        self.assertIsNone(clients[0]._writer)
        self.assertEqual(len(c.reloads), 1)


    async def test_history_toggle_during_setup_does_not_reload(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.options = {"import_historical_data": True}
        await self.notify(c)
        self.assertFalse(c.tasks[1].done())
        c.release.set()
        self.assertTrue(await c.task)
        self.assertEqual(c.reloads, [])

    async def test_history_toggle_and_host_change_during_setup_restart(self):
        c = self.make_case()
        await asyncio.wait_for(c.started.wait(), timeout=5)
        c.entry.options = {"import_historical_data": True}
        c.entry.data["host"] = "new.example"
        await self.notify(c)
        self.assertFalse(await c.task)
        self.assertEqual(len(c.reloads), 1)


class RenameReloadTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the production config listener after a completed setup."""

    def make_listener(self):
        import copy

        tree = ast.parse((COMPONENT / "__init__.py").read_text(encoding="utf-8"))
        setup = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "_async_setup_entry")
        listener = next(node for node in setup.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_reload_on_config_change")
        factory = ast.parse(
            "def make_listener():\n"
            "    entry_title = 'Example device'\n"
            "    entry_options = {}\n"
            "    connection_data = ('device.example', 10001, 'full_access')\n"
            "    entry_runtime = {}\n"
        ).body[0]
        factory.body.extend([listener, ast.Return(value=ast.Name(id=listener.name, ctx=ast.Load()))])
        ns = {"deepcopy": copy.deepcopy, "CONF_HOST": "host", "CONF_PORT": "port", "CONF_ACCESS_MODE": "access_mode", "CONF_IMPORT_HISTORICAL_DATA": "import_historical_data"}
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), factory], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "production-config-listener", "exec"), ns)
        reloads = []
        hass = SimpleNamespace(config_entries=SimpleNamespace(async_schedule_reload=reloads.append))
        entry = SimpleNamespace(entry_id="example-entry", title="Example device", options={}, data={"host": "device.example", "port": 10001, "access_mode": "full_access"})
        return ns["make_listener"](), hass, entry, reloads

    async def test_rename_only_does_not_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        for title in ["Renamed device", "", "Another name"]:
            entry.title = title
            await listener(hass, entry)
        self.assertEqual(reloads, [])

    async def test_rename_and_connection_change_still_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        entry.title = "Renamed device"
        entry.data["host"] = "new.example"
        await listener(hass, entry)
        self.assertEqual(reloads, [entry.entry_id])

    async def test_rename_and_options_change_still_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        entry.title = "Renamed device"
        entry.options = {"show_all_resources": True}
        await listener(hass, entry)
        self.assertEqual(reloads, [entry.entry_id])

    async def test_options_change_after_rename_still_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        entry.title = "Renamed device"
        await listener(hass, entry)
        entry.options = {"show_all_resources": True}
        await listener(hass, entry)
        self.assertEqual(reloads, [entry.entry_id])

    async def test_name_is_not_a_fallback_reload_trigger(self):
        tree = ast.parse((COMPONENT / "config_flow.py").read_text(encoding="utf-8"))
        options = next(node for node in tree.body if isinstance(node, ast.ClassDef) and any(isinstance(child, ast.AsyncFunctionDef) and child.name == "async_step_general" for child in node.body))
        general = next(node for node in options.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_step_general")
        assignment = next(node for node in ast.walk(general) if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "data_changed" for target in node.targets))
        self.assertNotIn("name_changed", {node.id for node in ast.walk(assignment.value) if isinstance(node, ast.Name)})

    async def test_history_option_toggles_do_not_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        for enabled in [True, False, True]:
            entry.options = {"import_historical_data": enabled}
            await listener(hass, entry)
        self.assertEqual(reloads, [])

    async def test_history_option_and_name_do_not_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        entry.title = "Renamed device"
        entry.options = {"import_historical_data": True}
        await listener(hass, entry)
        self.assertEqual(reloads, [])

    async def test_history_option_and_other_option_still_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        entry.options = {"import_historical_data": True, "show_all_resources": True}
        await listener(hass, entry)
        self.assertEqual(reloads, [entry.entry_id])

    async def test_history_option_and_connection_still_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        entry.options = {"import_historical_data": True}
        entry.data["host"] = "new.example"
        await listener(hass, entry)
        self.assertEqual(reloads, [entry.entry_id])

    async def test_other_option_after_history_toggle_still_reload(self):
        listener, hass, entry, reloads = self.make_listener()
        entry.options = {"import_historical_data": True}
        await listener(hass, entry)
        entry.options = {"import_historical_data": True, "show_all_resources": True}
        await listener(hass, entry)
        self.assertEqual(reloads, [entry.entry_id])


class RediscoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from unittest.mock import Mock
        self.ns = production_namespace()
        self.ns["_TASKS_KEY"] = f"{self.ns['DOMAIN']}_manual_rediscovery"
        load_definitions("config_flow.py", {"_rediscovery_entries", "async_start_manual_rediscovery", "_async_rediscover"}, self.ns)
        async def translations(hass, language, category, integrations):
            language = language.replace("_", "-").split("-", 1)[0]
            path = COMPONENT / "translations" / f"{language}.json"
            if not path.exists():
                return {}
            values = json.loads(path.read_text())["selector"]["manual_rediscovery"]["options"]
            return {f"component.pcs_ghl.selector.manual_rediscovery.options.{key}": value for key, value in values.items()}
        self.ns["async_get_translations"] = AsyncMock(side_effect=translations)
        self.rows = []
        self.notifications = Mock()
        self.ns.update(
            er=SimpleNamespace(async_get=lambda hass: None, async_entries_for_config_entry=lambda registry, entry_id: self.rows),
            persistent_notification=SimpleNamespace(async_create=self.notifications),
            device_identifier=lambda entry: "profilux_4_123",
        )
        self.entry = SimpleNamespace(entry_id="one", title="ProfiLux", data={}, options={})
        self.tasks = []
        def create_task(coro, name):
            task = asyncio.create_task(coro, name=name)
            self.tasks.append(task)
            return task
        self.hass = SimpleNamespace(
            data={self.ns["DOMAIN"]: {"one": {"resources": []}}},
            config=SimpleNamespace(language="de"),
            states=SimpleNamespace(get=lambda entity_id: None),
            async_create_task=create_task,
            config_entries=SimpleNamespace(async_reload=AsyncMock(return_value=True), async_schedule_reload=Mock()),
        )

    def entity(self, domain, unique_id, name, disabled=False, platform="pcs_ghl"):
        return SimpleNamespace(domain=domain, unique_id=unique_id, entity_id=f"{domain}.{unique_id}", name=None, original_name=name, disabled_by="user" if disabled else None, platform=platform)

    async def run_search(self):
        self.ns["async_start_manual_rediscovery"](self.hass, self.entry)
        await asyncio.gather(*self.tasks)
        return self.notifications.call_args.args[1]

    async def test_sensor_and_director_maintenance_are_reported(self):
        self.rows = [self.entity("sensor", "old", "Existing")]
        async def reload(entry_id):
            self.rows.extend([
                self.entity("sensor", "calcium", "Calcium"),
                self.entity("button", "empty", "ION Director Messzelle leeren"),
                self.entity("button", "kh_empty", "KH Director Messzelle leeren"),
                self.entity("number", "target", "Sollwert"),
            ])
            return True
        self.hass.config_entries.async_reload.side_effect = reload
        message = await self.run_search()
        for name in ("Calcium", "ION Director Messzelle leeren", "KH Director Messzelle leeren", "Sollwert"):
            self.assertIn(name, message)
        self.assertNotIn("Existing", message)
        self.assertIn("Neue Aktionen und Wartungsfunktionen", message)

    async def test_no_new_entities_has_explicit_result(self):
        self.assertIn("Keine neuen Sensoren", await self.run_search())

    async def test_false_reload_reports_failure(self):
        self.hass.config_entries.async_reload.return_value = False
        self.assertIn("nicht erfolgreich", await self.run_search())

    async def test_exception_reports_failure_and_clears_pending_task(self):
        self.hass.config_entries.async_reload.side_effect = RuntimeError("setup failed")
        with self.assertLogs("ghl-regression", "ERROR"):
            self.assertIn("nicht erfolgreich", await self.run_search())
        self.assertEqual(self.hass.data[self.ns["_TASKS_KEY"]], {})

    async def test_initial_setup_does_not_send_notification(self):
        self.entry.data[self.ns["CONF_INITIAL_HISTORY_PENDING"]] = True
        self.ns["async_start_manual_rediscovery"](self.hass, self.entry)
        self.notifications.assert_not_called()
        self.hass.config_entries.async_reload.assert_not_awaited()
        self.hass.config_entries.async_schedule_reload.assert_called_once_with("one")

    async def test_unloaded_entry_does_not_send_notification(self):
        self.hass.data.clear()
        self.ns["async_start_manual_rediscovery"](self.hass, self.entry)
        self.notifications.assert_not_called()
        self.assertEqual(self.tasks, [])

    async def test_duplicate_request_only_reloads_once(self):
        self.ns["async_start_manual_rediscovery"](self.hass, self.entry)
        self.ns["async_start_manual_rediscovery"](self.hass, self.entry)
        await asyncio.gather(*self.tasks)
        self.hass.config_entries.async_reload.assert_awaited_once()
        self.notifications.assert_called_once()

    async def test_unconfigured_sensor_and_disabled_action(self):
        self.hass.data[self.ns["DOMAIN"]]["one"]["resources"] = [SimpleNamespace(resource="SENSOR", index=1)]
        async def reload(entry_id):
            self.rows.extend([
                self.entity("sensor", "profilux_4_123_sensor_1_actvalue", "Sensor 2"),
                self.entity("button", "maintenance", "Wartung", disabled=True),
                self.entity("sensor", "foreign", "Foreign", platform="other"),
            ])
            return True
        self.hass.config_entries.async_reload.side_effect = reload
        message = await self.run_search()
        self.assertIn("Konfigurationsbedarf", message)
        self.assertIn("Reparaturhinweis", message)
        self.assertIn("deaktiviert", message)
        self.assertNotIn("Foreign", message)

    async def test_language_fallback_and_stable_notification_id(self):
        self.hass.config.language = "it"
        self.assertIn("No new sensors", await self.run_search())
        self.assertEqual(self.notifications.call_args.kwargs["notification_id"], "pcs_ghl_rediscovery_one")

    async def test_cancelled_search_does_not_report_success(self):
        self.hass.config_entries.async_reload.side_effect = asyncio.CancelledError()
        self.ns["async_start_manual_rediscovery"](self.hass, self.entry)
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.gather(*self.tasks)
        self.notifications.assert_not_called()
        self.assertEqual(self.hass.data[self.ns["_TASKS_KEY"]], {})


class DisplayTranslationTests(unittest.IsolatedAsyncioTestCase):
    """Keep display text in translation files, with an English fallback."""

    def setUp(self):
        self.ns = production_namespace()
        load_definitions("config_flow.py", {"_async_get_display_translations"}, self.ns)
        self.hass = SimpleNamespace(config=SimpleNamespace(language="de"))

    async def test_missing_localized_key_uses_english_text(self):
        self.ns["async_get_translations"] = AsyncMock(side_effect=[
            {"sensor": "Sensor {index}", "hint": "English hint"},
            {"hint": "Deutscher Hinweis"},
        ])
        result = await self.ns["_async_get_display_translations"](self.hass, "entity")
        self.assertEqual(result, {"sensor": "Sensor {index}", "hint": "Deutscher Hinweis"})
        self.assertEqual(self.ns["async_get_translations"].await_args_list[0].args[1], "en")
        self.assertEqual(self.ns["async_get_translations"].await_args_list[1].args[1], "de")

    async def test_unsupported_language_uses_english_text(self):
        self.hass.config.language = "it"
        self.ns["async_get_translations"] = AsyncMock(side_effect=[{"hint": "English hint"}, {}])
        self.assertEqual(await self.ns["_async_get_display_translations"](self.hass, "options"), {"hint": "English hint"})

    async def test_english_does_not_load_twice(self):
        self.hass.config.language = "en"
        self.ns["async_get_translations"] = AsyncMock(return_value={"hint": "English hint"})
        self.assertEqual(await self.ns["_async_get_display_translations"](self.hass, "options"), {"hint": "English hint"})
        self.ns["async_get_translations"].assert_awaited_once()

    async def test_display_templates_exist_in_all_supported_languages(self):
        for language in ("de", "en", "fr", "es"):
            with self.subTest(language=language):
                data = json.loads((COMPONENT / "translations" / f"{language}.json").read_text())
                self.assertTrue(data["options"]["step"]["history_import_progress"]["description"])
                for key in self.ns["DESCRIPTION_RESOURCE_TRANSLATION_KEYS"].values():
                    self.assertIn("4", data["entity"]["select"][key]["name"].format(index=4))
                template = data["selector"]["display_text"]["options"]["history_records_summary"]
                result = template.format(resource_name="Example", records_count=27)
                self.assertIn("Example", result)
                self.assertIn("27", result)

    async def test_resource_select_uses_english_file_for_missing_labels(self):
        from unittest.mock import Mock
        data = json.loads((COMPONENT / "translations" / "en.json").read_text())
        translations = {
            f"component.pcs_ghl.entity.select.{key}.name": data["entity"]["select"][key]["name"]
            for key in self.ns["DESCRIPTION_RESOURCE_TRANSLATION_KEYS"].values()
        }
        self.ns.update(
            async_get_translations=AsyncMock(side_effect=[{}, translations]),
            GHLDescriptionResourceSelect=Mock(return_value="select"),
        )
        load_definitions("select.py", {"async_setup_entry"}, self.ns)
        entry = SimpleNamespace(entry_id="test", data={
            self.ns["CONF_ACCESS_MODE"]: self.ns["ACCESS_MODE_FULL_ACCESS"],
            self.ns["CONF_DEVICE_TYPE"]: self.ns["DEVICE_TYPE_PROFILUX_4"],
        })
        self.hass.data = {self.ns["DOMAIN"]: {"test": {"description_editor": {"resource_order": ["SENSOR"]}}}}
        added = Mock()
        await self.ns["async_setup_entry"](self.hass, entry, added)
        templates = self.ns["GHLDescriptionResourceSelect"].call_args.kwargs["resource_templates"]
        self.assertEqual(templates["SENSOR"], data["entity"]["select"]["description_resource_sensor"]["name"])
        added.assert_called_once_with(["select"])


class RemainingDisplayTextTests(unittest.IsolatedAsyncioTestCase):
    """Cover translated repair names and migration errors."""

    def setUp(self):
        self.ns = production_namespace()
        load_definitions("functions.py", {"async_sensor_display_name", "repair_issue_config_entry_kwargs"}, self.ns)
        self.ns["signature"] = signature
        self.hass = SimpleNamespace(config=SimpleNamespace(language="fr"))
        self.key = "component.pcs_ghl.entity.select.description_resource_sensor.name"

    async def test_sensor_name_uses_selected_language(self):
        self.ns["async_get_translations"] = AsyncMock(return_value={self.key: "Capteur {index}"})
        resource = SimpleNamespace(description=None, index=2)
        self.assertEqual(await self.ns["async_sensor_display_name"](self.hass, resource), "Capteur 3")

    async def test_missing_sensor_name_uses_english_translation(self):
        self.ns["async_get_translations"] = AsyncMock(side_effect=[{}, {self.key: "Sensor {index}"}])
        resource = SimpleNamespace(description=None, index=2)
        self.assertEqual(await self.ns["async_sensor_display_name"](self.hass, resource), "Sensor 3")
        self.assertEqual(self.ns["async_get_translations"].await_args_list[1].args[1], "en")

    async def test_device_description_including_empty_string_is_preserved(self):
        self.ns["async_get_translations"] = AsyncMock()
        for name in ("Custom name", ""):
            resource = SimpleNamespace(description=name, index=0)
            self.assertEqual(await self.ns["async_sensor_display_name"](self.hass, resource), name)
        self.ns["async_get_translations"].assert_not_awaited()

    async def test_repair_issue_uses_translated_sensor_name(self):
        from unittest.mock import Mock
        self.ns["async_sensor_display_name"] = AsyncMock(return_value="Capteur 3")
        self.ns["ir"] = Mock()
        self.ns["ir"].IssueSeverity.WARNING = "warning"
        load_definitions("__init__.py", {"_async_check_new_sensors"}, self.ns)
        entry = SimpleNamespace(entry_id="entry", options={self.ns["CONF_SENSOR_TYPES"]: {}})
        resource = SimpleNamespace(resource="SENSOR", index=2, description=None)
        await self.ns["_async_check_new_sensors"](self.hass, entry, [resource])
        self.assertEqual(self.ns["ir"].async_create_issue.call_args.kwargs["translation_placeholders"], {"sensor_names": "Capteur 3"})
        self.ns["async_sensor_display_name"].assert_awaited_once_with(self.hass, resource)

    async def test_repair_issue_legacy_api_without_config_entry_id(self):
        calls = []

        def create_issue(hass, domain, issue_id, *, is_fixable, is_persistent,
                         severity, translation_key, translation_placeholders, data):
            calls.append((hass, domain, issue_id, {
                "is_fixable": is_fixable, "is_persistent": is_persistent,
                "severity": severity, "translation_key": translation_key,
                "translation_placeholders": translation_placeholders, "data": data,
            }))

        await self._assert_repair_issue_config_entry(create_issue, calls, False)

    async def test_repair_issue_modern_api_with_config_entry_id(self):
        calls = []

        def create_issue(hass, domain, issue_id, *, config_entry_id=None,
                         is_fixable, is_persistent, severity, translation_key,
                         translation_placeholders, data):
            calls.append((hass, domain, issue_id, {
                "is_fixable": is_fixable, "is_persistent": is_persistent,
                "severity": severity, "translation_key": translation_key,
                "translation_placeholders": translation_placeholders, "data": data,
                "config_entry_id": config_entry_id,
            }))

        await self._assert_repair_issue_config_entry(create_issue, calls, True)

    async def _assert_repair_issue_config_entry(self, create_issue, calls, supports_link):
        self.ns["async_sensor_display_name"] = AsyncMock(return_value="Capteur 3")
        self.ns["ir"] = SimpleNamespace(
            async_create_issue=create_issue,
            async_delete_issue=Mock(),
            IssueSeverity=SimpleNamespace(WARNING="warning"),
        )
        load_definitions("__init__.py", {"_async_check_new_sensors"}, self.ns)
        resource = SimpleNamespace(resource="SENSOR", index=2, description=None)
        for entry_id in ("first_device", "second_device"):
            with self.subTest(entry_id=entry_id):
                entry = SimpleNamespace(entry_id=entry_id, options={self.ns["CONF_SENSOR_TYPES"]: {}})
                await self.ns["_async_check_new_sensors"](self.hass, entry, [resource])
                expected = {
                    "is_fixable": True,
                    "is_persistent": False,
                    "severity": "warning",
                    "translation_key": "new_sensors",
                    "translation_placeholders": {"sensor_names": "Capteur 3"},
                    "data": {"entry_id": entry_id},
                }
                if supports_link:
                    expected["config_entry_id"] = entry_id
                self.assertEqual(calls[-1], (self.hass, self.ns["DOMAIN"], f"new_sensors_{entry_id}", expected))

                entry.options[self.ns["CONF_SENSOR_TYPES"]]["2"] = "ph"
                await self.ns["_async_check_new_sensors"](self.hass, entry, [resource])
                self.ns["ir"].async_delete_issue.assert_called_with(
                    self.hass, self.ns["DOMAIN"], f"new_sensors_{entry_id}"
                )
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.ns["ir"].async_delete_issue.call_count, 2)

    async def test_initial_or_fully_configured_sensors_do_not_create_issue(self):
        from unittest.mock import Mock
        self.ns["async_sensor_display_name"] = AsyncMock()
        self.ns["ir"] = Mock()
        load_definitions("__init__.py", {"_async_check_new_sensors"}, self.ns)
        resource = SimpleNamespace(resource="SENSOR", index=2, description=None)
        for options in ({}, {self.ns["CONF_SENSOR_TYPES"]: {"2": "ph"}}):
            entry = SimpleNamespace(entry_id="entry", options=options)
            await self.ns["_async_check_new_sensors"](self.hass, entry, [resource])
        self.ns["ir"].async_create_issue.assert_not_called()
        self.ns["async_sensor_display_name"].assert_not_awaited()

    async def test_migration_errors_use_translation_keys_and_placeholders(self):
        from unittest.mock import Mock
        class NotReady(Exception):
            def __init__(self, **kwargs):
                self.details = kwargs
        self.ns.update(ConfigEntryNotReady=NotReady, slugify=lambda value: value)
        load_definitions("__init__.py", {"_async_migrate_device_identity"}, self.ns)
        prefix = "profilux_4_123"
        registered = SimpleNamespace(unique_id="entry_sensor_0", entity_id="sensor.old", domain="sensor")
        scenarios = (
            ("serial_error", "migration_serial_unavailable", None),
            ("serial_empty", "migration_serial_unavailable", None),
            ("device", "migration_device_collision", None),
            ("entity_collision", "migration_entity_collision", None),
            ("entity_exists", "migration_entity_id_exists", "sensor.profilux_4_123_sensor_0"),
            ("unique_exists", "migration_unique_id_exists", "profilux_4_123_sensor_0"),
        )
        for scenario, key, identifier in scenarios:
            with self.subTest(scenario=scenario):
                entry = SimpleNamespace(entry_id="entry", title="", data={self.ns["CONF_DEVICE_IDENTIFIER"]: prefix, self.ns["CONF_DEVICE_TYPE"]: "profilux_4"})
                api = SimpleNamespace(async_get=AsyncMock(return_value=""))
                registry, devices = Mock(), Mock()
                devices.async_get_device_by_identifier.side_effect = [None, None]
                registry.entities = {}
                registry.async_get_entity_id.return_value = None
                self.ns["er"] = SimpleNamespace(async_get=lambda hass: registry, async_entries_for_config_entry=lambda registry, entry_id: [registered, registered] if scenario == "entity_collision" else [registered])
                self.ns["dr"] = SimpleNamespace(async_get=lambda hass: devices)
                if scenario.startswith("serial_"):
                    entry.data.pop(self.ns["CONF_DEVICE_IDENTIFIER"])
                    if scenario == "serial_error":
                        api.async_get.side_effect = self.ns["GHLAPIError"]("simulated")
                elif scenario == "device":
                    devices.async_get_device_by_identifier.side_effect = [SimpleNamespace(id="old"), SimpleNamespace(id="new")]
                elif scenario == "entity_exists":
                    registry.entities = {identifier: object()}
                elif scenario == "unique_exists":
                    registry.async_get_entity_id.return_value = "sensor.other"
                with self.assertRaises(NotReady) as raised:
                    await self.ns["_async_migrate_device_identity"](self.hass, entry, api)
                self.assertEqual(raised.exception.details["translation_domain"], "pcs_ghl")
                self.assertEqual(raised.exception.details["translation_key"], key)
                if identifier is not None:
                    self.assertEqual(raised.exception.details["translation_placeholders"], {"identifier": identifier})
                registry.async_update_entity.assert_not_called()

    async def test_migration_messages_exist_in_all_languages(self):
        keys = {"migration_serial_unavailable", "migration_device_collision", "migration_entity_collision", "migration_entity_id_exists", "migration_unique_id_exists"}
        for language in ("de", "en", "fr", "es"):
            data = json.loads((COMPONENT / "translations" / f"{language}.json").read_text())
            for key in keys:
                with self.subTest(language=language, key=key):
                    text = data["exceptions"][key]["message"]
                    self.assertTrue(text)
                    if key.endswith("_exists"):
                        self.assertIn("example", text.format(identifier="example"))


class AdvancedCheckFrequencyTests(unittest.IsolatedAsyncioTestCase):
    def method_namespace(self, filename, class_name, method_names):
        ns = production_namespace()
        tree = ast.parse((COMPONENT / filename).read_text())
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
        nodes = [node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in method_names]
        module = ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *nodes], type_ignores=[]))
        exec(compile(module, filename, "exec"), ns)
        return ns

    async def test_options_save_and_reset_preserve_other_options(self):
        ns = self.method_namespace("config_flow.py", "GHLOptionsFlow", {"async_step_advanced_settings"})
        keys = [ns["CONF_DESCRIPTION_CHECK_EVERY_N_UPDATES"], ns["CONF_ILLUMINATION_CURVE_CHECK_EVERY_N_UPDATES"]]
        for reset in (False, True):
            flow = SimpleNamespace(
                _advanced_settings=True,
                config_entry=SimpleNamespace(options={"unrelated": "preserved", keys[0]: 17, keys[1]: 23}),
                async_create_entry=lambda **kwargs: kwargs,
            )
            result = await ns["async_step_advanced_settings"](flow, {
                ns["CONF_UPDATE_INTERVAL_SECONDS"]: 45,
                keys[0]: 1, keys[1]: 1000, "reset_advanced_settings": reset,
            })
            self.assertEqual(result["data"], {
                "unrelated": "preserved", keys[0]: 5 if reset else 1,
                keys[1]: 60 if reset else 1000,
                ns["CONF_UPDATE_INTERVAL_SECONDS"]: 30 if reset else 45,
            })

    async def test_configured_frequencies_control_checks_and_countdowns(self):
        ns = self.method_namespace("coordinator.py", "GHLDataUpdateCoordinator", {
            "_async_update_data", "description_updates_remaining", "curve_updates_remaining",
        })
        ns["connection_status_key"] = lambda: "connection_status"
        ns["last_update_key"] = lambda: "last_update"
        coordinator = SimpleNamespace(
            entry=SimpleNamespace(options={}, entry_id="entry", title="GHL"),
            resources=[], data=None,
            _description_update_count=0, _curve_update_count=0,
            _description_check_every_n_updates=2, _curve_check_every_n_updates=3,
            _async_check_descriptions=AsyncMock(return_value=[]),
            _async_check_illumination_curves=AsyncMock(return_value=[]),
        )
        coordinator.hass = SimpleNamespace(data={ns["DOMAIN"]: {"entry": {"coordinator": coordinator}}})
        for cycle in range(1, 7):
            await ns["_async_update_data"](coordinator)
            self.assertEqual(coordinator._async_check_descriptions.await_count, cycle // 2)
            self.assertEqual(coordinator._async_check_illumination_curves.await_count, cycle // 3)
            self.assertEqual(ns["description_updates_remaining"].fget(coordinator), 2 - cycle % 2)
            self.assertEqual(ns["curve_updates_remaining"].fget(coordinator), 3 - cycle % 3)

    async def test_check_frequency_labels_and_descriptions_in_all_languages(self):
        for language in ("de", "en", "fr", "es"):
            data = json.loads((COMPONENT / "translations" / f"{language}.json").read_text())
            step = data["options"]["step"]["advanced_settings"]
            for key in ("description_check_every_n_updates", "illumination_curve_check_every_n_updates"):
                with self.subTest(language=language, key=key):
                    self.assertTrue(step["data"][key])
                    self.assertTrue(step["data_description"][key])

    async def test_coordinator_initializes_saved_and_default_frequencies(self):
        ns = production_namespace()
        class CoordinatorBase:
            def __init__(self, hass, logger, **kwargs):
                self.update_interval = kwargs["update_interval"]
        ns["CoordinatorBase"] = CoordinatorBase
        ns["er"] = SimpleNamespace(async_get=lambda hass: None)
        tree = ast.parse((COMPONENT / "coordinator.py").read_text())
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "GHLDataUpdateCoordinator")
        cls.bases = [ast.Name(id="CoordinatorBase", ctx=ast.Load())]
        cls.body = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "__init__"]
        module = ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), cls], type_ignores=[]))
        exec(compile(module, "coordinator.py", "exec"), ns)
        for options, expected in [({}, (5, 60)), ({"description_check_every_n_updates": 1, "illumination_curve_check_every_n_updates": 1000}, (1, 1000))]:
            coordinator = ns["GHLDataUpdateCoordinator"](SimpleNamespace(), SimpleNamespace(options=options), None, [])
            self.assertEqual((coordinator._description_check_every_n_updates, coordinator._curve_check_every_n_updates), expected)
            self.assertEqual(coordinator.update_interval.total_seconds(), 30)


NOW = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz)


class FakeClientError(Exception):
    pass


class Response:
    def __init__(self, status=200, *, modified=None, payload=None, content_type=None):
        self.status = status
        self.headers = {}
        if modified is not None:
            self.headers["Last-Modified"] = modified
        if content_type is not None:
            self.headers["Content-Type"] = content_type
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def firmware_namespace():
    ns = production_namespace()
    load_definitions("functions.py", {"device_identifier"}, ns)
    ns.update({
        "ClientError": FakeClientError,
        "ClientTimeout": lambda **kwargs: kwargs,
        "parsedate_to_datetime": parsedate_to_datetime,
        "datetime": FixedDatetime,
    })
    load_definitions("firmware.py", {
        "GHLFirmwareError", "_manifest_version", "_last_modified",
        "_async_firmware_file", "async_check_firmware",
    }, ns)
    return ns


def modified(days):
    return format_datetime(NOW - timedelta(days=days), usegmt=True)


class FirmwareSourceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = firmware_namespace()
        self.manifest = {
            "GhlDevice": [
                {"DeviceClass": 7, "Version": 122},
                {"DeviceClass": 8, "Version": 753},
                {"DeviceClass": 11, "Version": 205},
            ],
            "EspModule": {"Firmware": {"ESP32": {"Version": 7624}}},
        }

    def session(self, responses, manifest=None):
        return SimpleNamespace(
            get=Mock(return_value=Response(payload=self.manifest if manifest is None else manifest)),
            head=Mock(side_effect=responses),
        )

    async def test_each_device_uses_its_own_paths_and_versions(self):
        for model, folder, name, base, expected in (
            ("profilux_4", "ProfiLux%204", "ProfiLux4", 753, "7.54"),
            ("mitras_lx7", "Mitras%20LX7", "Mitras_LX7", 122, "1.23"),
            ("mitras_lx8", "Mitras%20LX8", "Mitras_LX8", 205, "2.06"),
        ):
            with self.subTest(model=model):
                http = self.session([Response(modified=modified(9)), Response(404), Response(404)])
                result = await self.ns["async_check_firmware"](http, model)
                self.assertEqual(result, (expected, (NOW - timedelta(days=9)).isoformat()))
                self.assertEqual(http.get.call_args.args[0], self.ns["FIRMWARE_MANIFEST_URL"])
                self.assertEqual(
                    [call.args[0] for call in http.head.call_args_list],
                    [f"https://api.myghl.com/firmware/GHL-Device/{folder}/{name}_V{i}.mhx"
                     for i in range(base + 1, base + 4)],
                )

    async def test_highest_eligible_version_after_404(self):
        http = self.session([Response(404), Response(modified=modified(7)), Response(modified=modified(8))])
        self.assertEqual(await self.ns["async_check_firmware"](http, "profilux_4"),
                         ("7.56", (NOW - timedelta(days=8)).isoformat()))

    async def test_seven_days_exactly_eligible(self):
        http = self.session([Response(modified=modified(7)), Response(404), Response(404)])
        self.assertEqual((await self.ns["async_check_firmware"](http, "profilux_4"))[0], "7.54")

    async def test_young_and_missing_dates_excluded_manifest_valid_without_age(self):
        http = self.session([
            Response(modified=modified(6.999)), Response(), Response(modified="invalid"),
            Response(modified=modified(1)),
        ])
        self.assertEqual(await self.ns["async_check_firmware"](http, "profilux_4"),
                         ("7.53", (NOW - timedelta(days=1)).isoformat()))
        self.assertEqual(http.head.call_count, 4)

    async def test_manifest_valid_without_date_or_file(self):
        for response in (Response(), Response(404)):
            http = self.session([Response(404), Response(404), Response(404), response])
            self.assertEqual(await self.ns["async_check_firmware"](http, "profilux_4"), ("7.53", None))

    async def test_base_plus_three_only_and_numeric_rollover(self):
        http = self.session([Response(404), Response(404), Response(modified=modified(8))],
                            {"GhlDevice": [{"DeviceClass": 8, "Version": 799}]})
        self.assertEqual((await self.ns["async_check_firmware"](http, "profilux_4"))[0], "8.02")
        self.assertTrue(http.head.call_args.args[0].endswith("_V802.mhx"))

    async def test_future_timestamp_excluded(self):
        http = self.session([Response(modified=modified(-1)), Response(404), Response(404), Response()])
        self.assertEqual(await self.ns["async_check_firmware"](http, "profilux_4"), ("7.53", None))

    async def test_http_errors_are_not_missing_versions(self):
        for response in (Response(403), Response(429), Response(500), Response(content_type="text/html"), TimeoutError(), FakeClientError()):
            with self.subTest(response=response):
                http = self.session([response])
                with self.assertRaises(self.ns["GHLFirmwareError"]):
                    await self.ns["async_check_firmware"](http, "profilux_4")

    async def test_manifest_errors_and_ambiguous_classes(self):
        for manifest in (
            {},
            {"GhlDevice": [{"DeviceClass": 7, "Version": 123}]},
            {"GhlDevice": [{"DeviceClass": 8, "Version": "753"}]},
            {"GhlDevice": [{"DeviceClass": 8, "Version": 753}, {"DeviceClass": 8, "Version": 754}]},
            ValueError("invalid JSON"),
        ):
            with self.subTest(manifest=manifest):
                http = self.session([], manifest)
                with self.assertRaises(self.ns["GHLFirmwareError"]):
                    await self.ns["async_check_firmware"](http, "profilux_4")
                http.head.assert_not_called()
        http = self.session([])
        http.get.return_value = Response(503)
        with self.assertRaises(self.ns["GHLFirmwareError"]):
            await self.ns["async_check_firmware"](http, "profilux_4")


def coordinator_namespace():
    ns = firmware_namespace()
    ns["async_get_clientsession"] = lambda hass: "session"
    ns["async_check_firmware"] = AsyncMock(return_value=("7.54", "2026-11-11T10:14:37+00:00"))
    load_definitions("coordinator.py", {
        "system_firmware_key", "system_serialnumber_key", "system_unixtime_key",
        "connection_status_key", "last_update_key",
    }, ns)
    tree = ast.parse((COMPONENT / "coordinator.py").read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "GHLDataUpdateCoordinator")
    methods = {"_async_update_data", "_async_check_firmware", "async_request_firmware_check",
               "firmware_check_minutes_remaining"}
    nodes = [n for n in cls.body if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name in methods]
    module = ast.fix_missing_locations(ast.Module(body=[
        ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *nodes,
    ], type_ignores=[]))
    exec(compile(module, "coordinator.py", "exec"), ns)
    return ns


class FirmwareCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = coordinator_namespace()
        self.clock = 100.0
        self.ns["perf_counter"] = lambda: self.clock
        self.coordinator = SimpleNamespace(
            entry=SimpleNamespace(options={}, entry_id="entry", title="GHL", data={
                self.ns["CONF_DEVICE_TYPE"]: "profilux_4",
                self.ns["CONF_DEVICE_IDENTIFIER"]: "profilux_4_123",
            }),
            resources=[SimpleNamespace(resource="SYSTEM", features={"FIRMWARE": True, "SERIALNUMBER": True})],
            data=None, _firmware_next_check=0.0, _firmware_check_requested=False,
            _firmware_latest_version=None, _firmware_last_modified=None,
            _description_update_count=0, _curve_update_count=0,
            _description_check_every_n_updates=999, _curve_check_every_n_updates=999,
            _entity_is_enabled=Mock(return_value=False), async_set_updated_data=Mock(),
        )
        self.coordinator.api = SimpleNamespace(async_get=AsyncMock(
            side_effect=lambda resource, feature, **kw: {"FIRMWARE": "7.53", "SERIALNUMBER": "123"}[feature]
        ))
        self.coordinator.hass = SimpleNamespace(data={})
        self.coordinator._async_check_firmware = lambda: self.ns["_async_check_firmware"](self.coordinator)
        self.coordinator.async_refresh = self.refresh
        self.lock = asyncio.Lock()

    async def refresh(self):
        # Model HA's serialized coordinator refresh lock.
        async with self.lock:
            self.coordinator.data = await self.ns["_async_update_data"](self.coordinator)

    def mark_loaded(self):
        self.coordinator.hass.data = {
            self.ns["DOMAIN"]: {"entry": {"coordinator": self.coordinator}},
        }

    async def test_serial_check_independent_of_entities(self):
        self.mark_loaded()
        self.ns["asyncio"] = SimpleNamespace(sleep=AsyncMock())
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                self.coordinator._entity_is_enabled.return_value = enabled
                self.coordinator.api.async_get.reset_mock()
                await self.refresh()
                serial_calls = [call for call in self.coordinator.api.async_get.await_args_list
                                if call.args == ("SYSTEM", "SERIALNUMBER")]
                self.assertEqual(len(serial_calls), 1)
                self.assertEqual(self.coordinator.data["system_serialnumber"], "123")
                self.assertEqual(self.coordinator.data["connection_status"], "ok")

        self.coordinator._entity_is_enabled.return_value = False

        async def disconnected(resource, feature, **kwargs):
            if feature == "SERIALNUMBER":
                raise self.ns["GHLAPIError"]("offline")
            return "7.53"

        self.coordinator.api.async_get.side_effect = disconnected
        self.coordinator.api.async_get.reset_mock()
        with self.assertLogs("ghl-regression", "WARNING"):
            await self.refresh()
        serial_calls = [call for call in self.coordinator.api.async_get.await_args_list
                        if call.args == ("SYSTEM", "SERIALNUMBER")]
        self.assertEqual(len(serial_calls), 3)
        self.assertEqual(self.ns["asyncio"].sleep.await_count, 2)
        self.assertIsNone(self.coordinator.data["system_serialnumber"])
        self.assertEqual(self.coordinator.data["connection_status"], "no_connection")

        self.coordinator.api.async_get.side_effect = (
            lambda resource, feature, **kw: {"FIRMWARE": "7.53", "SERIALNUMBER": "123"}[feature]
        )
        await self.refresh()
        self.assertEqual(self.coordinator.data["connection_status"], "ok")
        self.assertEqual(self.coordinator.data["system_serialnumber"], "123")

    async def test_firmware_check_countdown(self):
        remaining = self.ns["firmware_check_minutes_remaining"].fget
        self.assertEqual(remaining(self.coordinator), 0)
        self.mark_loaded()
        await self.refresh()
        self.assertEqual(remaining(self.coordinator), 1440)
        self.clock += 61
        self.assertEqual(remaining(self.coordinator), 1439)
        self.coordinator._firmware_check_requested = True
        self.assertEqual(remaining(self.coordinator), 0)
        await self.refresh()
        self.assertEqual(remaining(self.coordinator), 1440)
        self.clock += 86401
        self.assertEqual(remaining(self.coordinator), 0)
        self.ns["async_check_firmware"].side_effect = self.ns["GHLFirmwareError"]("offline")
        with self.assertLogs("ghl-regression", "WARNING"):
            await self.refresh()
        self.assertEqual(remaining(self.coordinator), 720)

    async def test_first_regular_refresh_and_24_hour_interval(self):
        await self.refresh()
        self.assertEqual(self.coordinator.data["system_firmware"], "7.53")
        self.assertIsNone(self.coordinator.data["system_firmware_latest"])
        self.ns["async_check_firmware"].assert_not_awaited()
        self.mark_loaded()
        await self.refresh()
        self.assertEqual(self.coordinator.data["system_firmware_latest"], "7.54")
        self.assertEqual(self.coordinator.data["connection_status"], "ok")
        self.assertEqual(self.coordinator._firmware_next_check, 100 + 86400)
        self.clock += 86399
        await self.refresh()
        self.ns["async_check_firmware"].assert_awaited_once()
        self.clock += 1
        await self.refresh()
        self.assertEqual(self.ns["async_check_firmware"].await_count, 2)

    async def test_failed_checks_keep_cached_values_and_retry_after_12_hours(self):
        self.mark_loaded()
        await self.refresh()
        self.clock += 86400
        self.ns["async_check_firmware"].side_effect = self.ns["GHLFirmwareError"]("offline")
        with self.assertLogs("ghl-regression", "WARNING"):
            await self.refresh()
        self.assertEqual(self.coordinator.data["system_firmware_latest"], "7.54")
        self.assertEqual(self.coordinator.data["system_firmware_last_modified"], "2026-11-11T10:14:37+00:00")
        self.assertEqual(self.coordinator.data["connection_status"], "ok")
        self.assertEqual(self.coordinator._firmware_next_check, self.clock + 43200)
        self.clock += 43199
        await self.refresh()
        self.assertEqual(self.ns["async_check_firmware"].await_count, 2)
        self.clock += 1
        self.ns["async_check_firmware"].side_effect = None
        self.ns["async_check_firmware"].return_value = ("7.55", None)
        await self.refresh()
        self.assertEqual(self.coordinator.data["system_firmware_latest"], "7.55")
        self.assertIsNone(self.coordinator.data["system_firmware_last_modified"])

    async def test_manual_forces_check_after_running_refresh(self):
        self.mark_loaded()
        await self.refresh()
        serial_started = asyncio.Event()
        release = asyncio.Event()

        async def slow_query(resource, feature, **kwargs):
            if feature == "SERIALNUMBER" and not serial_started.is_set():
                serial_started.set()
                await release.wait()
            return {"SERIALNUMBER": "123", "FIRMWARE": "7.53"}[feature]

        self.coordinator.api.async_get.side_effect = slow_query
        current = asyncio.create_task(self.refresh())
        await serial_started.wait()
        manual = asyncio.create_task(self.ns["async_request_firmware_check"](self.coordinator))
        await asyncio.sleep(0)
        self.assertFalse(manual.done())
        self.assertEqual(self.ns["async_check_firmware"].await_count, 1)
        release.set()
        await current
        await manual
        self.assertEqual(self.ns["async_check_firmware"].await_count, 2)
        self.assertFalse(self.coordinator._firmware_check_requested)


class FirmwareEntityTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_sensor_removed_and_update_entity_added(self):
        ns = production_namespace()
        load_definitions("functions.py", {"device_identifier"}, ns)
        registry = Mock()
        registry.async_get_entity_id.return_value = "sensor.old_firmware"
        ns.update({"er": SimpleNamespace(async_get=lambda hass: registry), "GHLSystemFirmwareUpdate": Mock(return_value="update")})
        load_definitions("update.py", {"async_setup_entry"}, ns)
        entry = SimpleNamespace(entry_id="entry", data={ns["CONF_DEVICE_IDENTIFIER"]: "device"})
        hass = SimpleNamespace(data={ns["DOMAIN"]: {"entry": {
            "resources": [SimpleNamespace(resource="SYSTEM", features={"FIRMWARE": True})],
            "coordinator": "coordinator",
        }}})
        add = Mock()
        await ns["async_setup_entry"](hass, entry, add)
        registry.async_get_entity_id.assert_called_once_with("sensor", ns["DOMAIN"], "device_system_firmware")
        registry.async_remove.assert_called_once_with("sensor.old_firmware")
        add.assert_called_once_with(["update"])

    async def test_manual_button_is_created_in_read_only_mode(self):
        ns = production_namespace()
        ns.update({"_async_remove_obsolete_write_buttons": Mock(), "GHLFirmwareCheckButton": Mock(return_value="button")})
        load_definitions("button.py", {"async_setup_entry"}, ns)
        entry = SimpleNamespace(entry_id="entry", data={ns["CONF_ACCESS_MODE"]: ns["ACCESS_MODE_READ_ONLY"]})
        hass = SimpleNamespace(data={ns["DOMAIN"]: {"entry": {
            "resources": [SimpleNamespace(resource="SYSTEM", features={"FIRMWARE": True})],
            "coordinator": "coordinator",
        }}})
        add = Mock()
        await ns["async_setup_entry"](hass, entry, add)
        add.assert_called_once_with(["button"])
        ns["GHLFirmwareCheckButton"].assert_called_once_with(coordinator="coordinator", entry=entry)


class DiagnosticEntityTests(unittest.IsolatedAsyncioTestCase):
    def test_category_and_initial_enablement(self):
        expected_disabled = {
            "GHLSystemSerialNumberSensor", "GHLSystemTimeSensor",
            "GHLSystemTimeAbsoluteSensor", "GHLLastUpdateSensor",
            "GHLDescriptionUpdatesRemainingSensor", "GHLCurveUpdatesRemainingSensor",
            "GHLLastUpdateDurationSensor", "GHLFirmwareCheckRemainingSensor",
            "GHLFirmwareCheckButton",
        }
        expected_config = {"GHLSystemFirmwareUpdate", "GHLFirmwareCheckButton"}
        disabled = set()
        config = set()
        diagnostic = set()
        for path in COMPONENT.glob("*.py"):
            for cls in ast.parse(path.read_text(encoding="utf-8")).body:
                if not isinstance(cls, ast.ClassDef):
                    continue
                attrs = {target.id: node.value for node in cls.body
                         if isinstance(node, ast.Assign) for target in node.targets
                         if isinstance(target, ast.Name)}
                category = attrs.get("_attr_entity_category")
                default = attrs.get("_attr_entity_registry_enabled_default")
                if isinstance(category, ast.Attribute) and category.attr == "DIAGNOSTIC":
                    diagnostic.add(cls.name)
                if isinstance(category, ast.Attribute) and category.attr == "CONFIG":
                    config.add(cls.name)
                if isinstance(default, ast.Constant) and default.value is False:
                    disabled.add(cls.name)
        self.assertEqual(disabled, expected_disabled)
        self.assertEqual(diagnostic, (expected_disabled - {"GHLFirmwareCheckButton"}) | {"GHLConnectionStatusSensor"})
        self.assertTrue(expected_config <= config)

    async def test_firmware_countdown_created_only_if_supported(self):
        ns = production_namespace()
        registry = Mock()
        ns["er"] = SimpleNamespace(async_get=lambda hass: registry)
        names = (
            "GHLConnectionStatusSensor", "GHLSystemSerialNumberSensor",
            "GHLLastUpdateSensor", "GHLLastUpdateDurationSensor",
            "GHLDescriptionUpdatesRemainingSensor", "GHLCurveUpdatesRemainingSensor",
            "GHLFirmwareCheckRemainingSensor",
        )
        for name in names:
            ns[name] = Mock(return_value=name)
        load_definitions("sensor.py", {"async_setup_entry"}, ns)
        entry = SimpleNamespace(entry_id="entry", options={})
        for supported in (False, True):
            with self.subTest(supported=supported):
                hass = SimpleNamespace(data={ns["DOMAIN"]: {"entry": {
                    "resources": [SimpleNamespace(resource="SYSTEM", features={
                        "SERIALNUMBER": True, "FIRMWARE": supported,
                    })],
                    "coordinator": "coordinator",
                }}})
                add = Mock()
                await ns["async_setup_entry"](hass, entry, add)
                entities = add.call_args.args[0]
                self.assertEqual("GHLFirmwareCheckRemainingSensor" in entities, supported)
                self.assertIn("GHLConnectionStatusSensor", entities)

    def test_firmware_countdown_translations(self):
        for lang in ("de", "en", "fr", "es"):
            translations = json.loads((COMPONENT / "translations" / f"{lang}.json").read_text(encoding="utf-8"))
            self.assertTrue(translations["entity"]["sensor"]["firmware_check_remaining"]["name"])
