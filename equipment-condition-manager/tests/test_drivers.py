"""Read-only wire, decoding, transport fault and dependency acceptance tests."""
import asyncio
import importlib.util
import struct
import time
import unittest
from argparse import Namespace
from unittest.mock import MagicMock
from unittest.mock import patch

from ecm.drivers.base import ConfigurationError, DependencyError, DriverError
from ecm.drivers.decoding import decode, validate_mapping, read_request, read_groups
from ecm.drivers.modbus_tcp import ModbusTCPDriver
from ecm.drivers.modbus_rtu import ModbusRTUDriver, crc16
from ecm.drivers.bacnet_ip import BACnetIPDriver, quality_from_metadata, make_application
from ecm.drivers.registry import Registry
from ecm.drivers.simulation import ModbusSimulator, SimulatedSerial, SimulatedBACnet


def point(identifier='temperature', address=0, fc=3, dtype=None, **mapping):
    return {'id': identifier, 'device_id': 'test-device', 'name': identifier, 'unit': 'degC',
            'mapping_version': 7, 'source_id': 'test-source', 'mapping': {
                'function_code': fc, 'address': address, 'address_base': 0,
                'data_type': dtype or ('bool' if fc in (1, 2) else 'uint16'), **mapping}}


def bac_point(identifier='temperature', object_type='analog-input', **mapping):
    return {'id': identifier, 'unit': 'degC' if object_type.startswith('analog') else 'state',
            'mapping_version': 2, 'mapping': {'object_type': object_type, 'object_instance': 1, **mapping}}


class DecodingTests(unittest.TestCase):
    def test_signed_unsigned_and_scaled_values(self):
        cases = [('uint16', [65535], 65535), ('int16', [65535], -1),
                 ('uint32', [0xFFFF, 0xFFFE], 4294967294), ('int32', [0xFFFF, 0xFFFE], -2)]
        for dtype, registers, expected in cases:
            with self.subTest(dtype=dtype):
                self.assertEqual(decode(registers, {'data_type': dtype}), (expected, expected))
        self.assertEqual(decode([186], {'scale': 0.1, 'offset': 2}), (186, 20.6))

    def test_float_byte_and_word_orders(self):
        for byte_order, word_order, registers in [
            ('big', 'big', [0x4148, 0]), ('big', 'little', [0, 0x4148]),
            ('little', 'big', [0x4841, 0]), ('little', 'little', [0, 0x4841])]:
            with self.subTest(byte_order=byte_order, word_order=word_order):
                self.assertEqual(decode(registers, {'data_type': 'float32', 'byte_order': byte_order,
                    'word_order': word_order}), (12.5, 12.5))

    def test_nonfinite_float_is_bad_not_zero(self):
        with self.assertRaises(DriverError):
            decode([0x7FC0, 0], {'data_type': 'float32'})

    def test_address_base_never_inferred(self):
        mapping = {'address': 40001, 'address_base': 40001, 'function_code': 3}
        self.assertEqual(validate_mapping(mapping), (3, 0, 1, 1))
        self.assertEqual(validate_mapping({'address': 40001}), (3, 40001, 1, 1))

    def test_invalid_mappings_fail_before_transport(self):
        cases = [{'address': 0, 'function_code': 6}, {'address': 0, 'unit_id': 0},
                 {'address': 0, 'data_type': 'string'}, {'address': 0, 'count': 2},
                 {'address': 65535, 'data_type': 'uint32'}, {'address': 0, 'byte_order': 'guess'},
                 {'address': 0, 'word_order': 'guess'}, {'address': 0, 'scale': float('nan')},
                 {'address': 0, 'function_code': 1, 'data_type': 'float32'}]
        for mapping in cases:
            with self.subTest(mapping=mapping), self.assertRaises(ConfigurationError):
                validate_mapping(mapping)
        for fc in (0, 5, 6, 15, 16, 23, 43):
            with self.assertRaises(ConfigurationError):
                read_request(fc, 0, 1)

    def test_read_groups_merge_adjacent_but_not_gaps_or_units(self):
        groups, errors = read_groups([point('a', 0), point('b', 1), point('c', 3), point('d', 0, unit_id=2)])
        self.assertFalse(errors)
        self.assertEqual([(g['unit'], g['address'], g['count']) for g in groups], [(1, 0, 2), (1, 3, 1), (2, 0, 1)])

    def test_crc_known_read_request(self):
        # Standard request: station 1, FC03, offset 0, count 10 => CRC C5CD on wire.
        self.assertEqual(crc16(bytes.fromhex('01030000000a')), 0xCDC5)


class RegistryTests(unittest.TestCase):
    def test_registry_lists_versions_and_readonly(self):
        listing = Registry().list()
        self.assertEqual({d['driver_id'] for d in listing}, {'modbus_tcp', 'modbus_rtu', 'bacnet_ip', 'simulation_site', 'opc_ua', 'opc_da'})
        self.assertTrue(all(d['driver_version'] == ('0.2.0' if d['driver_id'] in ('opc_ua', 'opc_da') else '0.1.0')
                            and d['read_only'] for d in listing))

    def test_dependency_failure_does_not_disable_other_drivers(self):
        registry = Registry()
        with patch('ecm.drivers.registry.metadata.version', side_effect=__import__('importlib').metadata.PackageNotFoundError):
            with self.assertRaises(DependencyError):
                registry.create('bacnet_ip', {'host': '127.0.0.1', 'local_address': '127.0.0.1:0', 'simulation': False})
            self.assertIsInstance(registry.create('modbus_tcp', {'host': '127.0.0.1', 'simulation': True}), ModbusTCPDriver)
            self.assertIsInstance(registry.create('bacnet_ip', {'host': '127.0.0.1', 'simulation': True}), BACnetIPDriver)

    def test_version_mismatch_is_visible(self):
        with patch('ecm.drivers.registry.metadata.version', return_value='999.0'):
            item = next(d for d in Registry().list() if d['driver_id'] == 'modbus_rtu')
            self.assertFalse(item['available'])
            self.assertEqual(item['dependencies'][0]['installed_version'], '999.0')

    def test_disable_enable_and_custom_registration(self):
        registry = Registry()
        registry.disable('modbus_tcp', 'isolated fault')
        with self.assertRaises(ConfigurationError):
            registry.create('modbus_tcp', {'host': '127.0.0.1', 'simulation': True})
        registry.enable('modbus_tcp')
        self.assertIsInstance(registry.create('modbus_tcp', {'host': '127.0.0.1', 'simulation': True}), ModbusTCPDriver)
        registry.register('test', ModbusTCPDriver, '5.0')
        self.assertEqual(registry.list()[-1]['driver_version'], '5.0')
        with self.assertRaises(ConfigurationError):
            registry.register('test', ModbusTCPDriver)

    def test_explicit_simulation_and_numeric_unicast_endpoint_required(self):
        for config in [{'host': '127.0.0.1'}, {'host': '127.0.0.1', 'simulation': 'false'},
                       {'host': '192.0.2.2', 'simulation': True},
                       {'host': '255.255.255.255', 'simulation': False},
                       {'host': '224.0.0.1', 'simulation': False},
                       {'host': 'controller.local', 'simulation': False}]:
            with self.subTest(config=config), self.assertRaises(ConfigurationError):
                ModbusTCPDriver(config)


class TCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_loopback_wire_all_read_functions_and_grouping(self):
        async with ModbusSimulator(fragment=True) as server:
            driver = ModbusTCPDriver({'host': '127.0.0.1', 'port': server.port, 'simulation': True})
            await driver.connect()
            try:
                points = [point('a', 0, scale=0.1), point('b', 1, scale=0.1),
                          point('input', 2, fc=4), point('coil', 0, fc=1), point('discrete', 1, fc=2)]
                rows = await driver.read_points(points)
                self.assertEqual([r['value'] for r in rows], [18.6, 23.400000000000002, 500, 1, 0])
                self.assertTrue(all(r['quality'] == 'good' and r['mapping_version'] == 7 for r in rows))
                self.assertEqual(len(server.requests), 4)
                self.assertEqual({pdu[0] for _, pdu in server.requests}, {1, 2, 3, 4})
                self.assertEqual(struct.unpack('>BHH', server.requests[2][1]), (3, 0, 2))
            finally:
                await driver.disconnect()

    async def test_decode_float_over_wire(self):
        async with ModbusSimulator() as server:
            driver = ModbusTCPDriver({'host': '127.0.0.1', 'port': server.port, 'simulation': True})
            await driver.connect()
            try:
                row = (await driver.read_points([point(address=3, dtype='float32')]))[0]
                self.assertEqual(row['raw_value'], 12.5)
            finally:
                await driver.disconnect()

    async def test_production_authorization_precedes_network_request(self):
        driver = ModbusTCPDriver({'host': '127.0.0.1', 'simulation': False})
        with patch('asyncio.open_connection') as connect:
            with self.assertRaises(ConfigurationError):
                await driver.connect()
            connect.assert_not_called()

    async def test_illegal_function_never_sent(self):
        async with ModbusSimulator() as server:
            driver = ModbusTCPDriver({'host': '127.0.0.1', 'port': server.port, 'simulation': True})
            await driver.connect()
            try:
                row = (await driver.read_points([point(fc=6)]))[0]
                self.assertEqual(row['quality'], 'bad')
                self.assertIsNone(row['value'])
                self.assertEqual(server.requests, [])
            finally:
                await driver.disconnect()

    async def test_protocol_exception_is_visible_and_next_valid_point_reads(self):
        async with ModbusSimulator() as server:
            driver = ModbusTCPDriver({'host': '127.0.0.1', 'port': server.port, 'simulation': True})
            await driver.connect()
            try:
                bad = (await driver.read_points([point(address=100)]))[0]
                good = (await driver.read_points([point()]))[0]
                self.assertEqual(bad['quality'], 'bad')
                self.assertIsNone(bad['value'])
                self.assertIn('exception 2', bad['error'])
                self.assertEqual(good['value'], 186)
            finally:
                await driver.disconnect()

    async def test_disconnect_timeout_mbap_and_byte_count_are_bad_without_old_value(self):
        for fault in ('disconnect', 'timeout', 'transaction', 'byte_count'):
            with self.subTest(fault=fault):
                async with ModbusSimulator(fault=fault) as server:
                    driver = ModbusTCPDriver({'host': '127.0.0.1', 'port': server.port, 'timeout': 0.1, 'simulation': True})
                    await driver.connect()
                    try:
                        row = (await driver.read_points([point()]))[0]
                        self.assertEqual(row['quality'], 'bad')
                        self.assertIsNone(row['value'])
                        self.assertIsNone(row['raw_value'])
                        self.assertTrue((await driver.health_check())['last_error'])
                    finally:
                        await driver.disconnect()


class RTUTests(unittest.IsolatedAsyncioTestCase):
    async def test_crc_station_configuration_and_fragmented_serial_reads(self):
        serial = SimulatedSerial(unit_id=17)
        driver = ModbusRTUDriver({'simulation': True, 'port': 'COM-TEST', 'unit_id': 17,
            'baudrate': 19200, 'parity': 'O', 'stopbits': 2}, serial_factory=lambda **settings: serial)
        await driver.connect()
        try:
            rows = await driver.read_points([point(scale=0.1), point('bit', fc=2)])
            self.assertEqual([r['value'] for r in rows], [18.6, 1])
            self.assertTrue(all(request[0] == 17 for request in serial.requests))
            self.assertTrue(all(crc16(request[:-2]) == struct.unpack('<H', request[-2:])[0] for request in serial.requests))
        finally:
            await driver.disconnect()
        self.assertFalse(serial.is_open)

    async def test_default_simulation_still_uses_crc_frames(self):
        driver = ModbusRTUDriver({'simulation': True, 'port': 'SIMULATED'})
        await driver.connect()
        try:
            row = (await driver.read_points([point()]))[0]
            self.assertEqual(row['value'], 186)
            self.assertEqual(len(driver.serial.requests[0]), 8)
        finally:
            await driver.disconnect()

    async def test_crc_station_timeout_and_truncated_frames_fail(self):
        for fault in ('crc', 'station', 'timeout', 'truncate'):
            with self.subTest(fault=fault):
                serial = SimulatedSerial(fault=fault)
                driver = ModbusRTUDriver({'simulation': True, 'port': 'SIM', 'timeout': 0.1},
                    serial_factory=lambda **_: serial)
                await driver.connect()
                try:
                    row = (await driver.read_points([point()]))[0]
                    self.assertEqual(row['quality'], 'bad')
                    self.assertIsNone(row['value'])
                    self.assertTrue(row['error'])
                finally:
                    await driver.disconnect()

    async def test_production_authorization_precedes_serial_open(self):
        factory = MagicMock()
        driver = ModbusRTUDriver({'simulation': False, 'port': 'COM3'}, serial_factory=factory)
        with self.assertRaises(ConfigurationError):
            await driver.connect()
        factory.assert_not_called()

    async def test_cancellation_finishes_serial_exchange_before_closing_port(self):
        class SlowSerial(SimulatedSerial):
            read_after_close = False

            def read(self, size):
                time.sleep(0.01)
                self.read_after_close = self.read_after_close or not self.is_open
                return super().read(size)

        serial = SlowSerial()
        driver = ModbusRTUDriver({'simulation': True, 'port': 'SIM', 'timeout': 0.2},
            serial_factory=lambda **_: serial)
        await driver.connect()
        reading = asyncio.create_task(driver.read_points([point()]))
        await asyncio.sleep(0.005)
        reading.cancel()
        await driver.disconnect()
        with self.assertRaises(asyncio.CancelledError):
            await reading
        self.assertFalse(serial.is_open)
        self.assertFalse(serial.read_after_close)
        self.assertIsNone(driver._io_task)


class BACnetTests(unittest.IsolatedAsyncioTestCase):
    async def test_object_value_metadata_and_known_address(self):
        transport = SimulatedBACnet()
        driver = BACnetIPDriver({'simulation': True, 'host': '127.0.0.1', 'port': 47899},
            transport_factory=lambda *_: transport)
        await driver.connect()
        try:
            rows = await driver.read_points([bac_point(), bac_point('binary', 'binary-input'),
                                            bac_point('mode', 'multi-state-value')])
            self.assertEqual([r['value'] for r in rows], [18.6, 1, 2])
            self.assertEqual([r['quality'] for r in rows], ['good'] * 3)
            self.assertEqual(rows[0]['device_unit'], 'degrees-celsius')
            self.assertTrue(all(address == '127.0.0.1:47899' for address, _, _ in transport.requests))
            self.assertEqual({prop for _, _, prop in transport.requests}, {'presentValue', 'statusFlags', 'units', 'reliability'})
        finally:
            await driver.disconnect()

    async def test_unsupported_quality_is_uncertain_not_good(self):
        driver = BACnetIPDriver({'simulation': True, 'host': '127.0.0.1', 'objects': {
            'analog-input,1': {'presentValue': 0}}})
        await driver.connect()
        try:
            row = (await driver.read_points([bac_point()]))[0]
            self.assertEqual(row['value'], 0)
            self.assertEqual(row['quality'], 'uncertain')
        finally:
            await driver.disconnect()

    async def test_missing_object_is_bad_and_disabled_quality_uncertain(self):
        driver = BACnetIPDriver({'simulation': True, 'host': '127.0.0.1'})
        await driver.connect()
        try:
            rows = await driver.read_points([bac_point(object_instance=999), bac_point(read_quality=False)])
            self.assertEqual([r['quality'] for r in rows], ['bad', 'uncertain'])
            self.assertIsNone(rows[0]['value'])
        finally:
            await driver.disconnect()

    async def test_flag_reliability_unit_mismatch_and_fault_mapping(self):
        self.assertEqual(quality_from_metadata([0, 0, 0, 0], 0), 'good')
        self.assertEqual(quality_from_metadata([0, 1, 0, 0], 0), 'bad')
        self.assertEqual(quality_from_metadata([0, 0, 0, 1], 0), 'bad')
        self.assertEqual(quality_from_metadata([1, 0, 0, 0], 0), 'uncertain')
        self.assertEqual(quality_from_metadata([0, 0, 1, 0], 0), 'uncertain')
        self.assertEqual(quality_from_metadata([0, 0, 0, 0], 1), 'bad')
        driver = BACnetIPDriver({'simulation': True, 'host': '127.0.0.1'})
        await driver.connect()
        try:
            p = bac_point()
            p['unit'] = 'Pa'
            self.assertEqual((await driver.read_points([p]))[0]['quality'], 'uncertain')
        finally:
            await driver.disconnect()

    async def test_production_authorization_precedes_application_creation(self):
        with patch('ecm.drivers.bacnet_ip.make_application') as factory:
            driver = BACnetIPDriver({'simulation': False, 'host': '127.0.0.1', 'local_address': '127.0.0.1:0'})
            with self.assertRaises(ConfigurationError):
                await driver.connect()
            factory.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec('bacpypes3'), 'optional BACpypes3 not installed')
    async def test_real_library_application_blocks_write_and_discovery_apdus(self):
        from bacpypes3.apdu import WhoIsRequest, WritePropertyRequest
        from bacpypes3.pdu import Address, GlobalBroadcast
        transport = make_application({'local_address': '127.0.0.1:0'}, '127.0.0.1:47899')
        try:
            await transport.ready()
            with self.assertRaises(DriverError):
                transport.application.request(WhoIsRequest(destination=GlobalBroadcast()))
            with self.assertRaises(DriverError):
                transport.application.request(WritePropertyRequest(destination=Address('127.0.0.1:47899')))
        finally:
            await transport.close()

    @unittest.skipUnless(importlib.util.find_spec('bacpypes3'), 'optional BACpypes3 not installed')
    async def test_real_bacpypes3_udp_loopback_read_property_no_discovery(self):
        from bacpypes3.app import Application
        from bacpypes3.apdu import ReadPropertyRequest
        from bacpypes3.local.analog import AnalogInputObject

        class LaboratoryDevice(Application):
            async def indication(self, apdu):
                self.received.append(apdu)
                await super().indication(apdu)

        args = Namespace(address='127.0.0.1:0', instance=12345, name='ECM laboratory DDC',
            vendoridentifier=999, network=None, foreign=None, ttl=0, bbmd=None)
        device = LaboratoryDevice.from_args(args)
        device.received = []
        device.add_object(AnalogInputObject(objectIdentifier=('analog-input', 1), objectName='Lab temperature',
            presentValue=18.6, units='degrees-celsius', statusFlags=[0, 0, 0, 0], reliability='no-fault-detected'))
        tasks = [task for layer in device.link_layers.values() for task in layer.server._transport_tasks]
        await asyncio.gather(*tasks)
        layer = next(iter(device.link_layers.values()))
        await layer.server._local_transport_ready.wait()
        server_port = layer.server.local_transport.get_extra_info('socket').getsockname()[1]
        driver = BACnetIPDriver({'host': '127.0.0.1', 'port': server_port, 'local_address': '127.0.0.1:0',
            'device_instance': 12345, 'vendor_id': 0, 'simulation': False, 'authorized': True, 'timeout': 1})
        try:
            await driver.connect()
            row = (await driver.read_points([bac_point()]))[0]
            self.assertAlmostEqual(row['value'], 18.6, places=4)
            self.assertEqual(row['quality'], 'good')
            self.assertEqual(row['mapping_version'], 2)
            self.assertEqual(len(device.received), 4)
            self.assertTrue(all(isinstance(apdu, ReadPropertyRequest) for apdu in device.received))
            self.assertEqual(driver.transport.application.device_info_cache.address_cache[
                __import__('bacpypes3.pdu', fromlist=['Address']).Address(driver.target)].device_instance, 12345)
        finally:
            await driver.disconnect()
            device.close()
            await asyncio.sleep(0)
