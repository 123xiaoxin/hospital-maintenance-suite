"""OPC UA read-only adapter, restricted to an explicitly configured local lab.

The native client remains private: the SPI has no Write, Call, subscription,
discovery broadcast, endpoint search, or production connection operation.
"""
import asyncio
import base64
import math
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .base import ConfigurationError, DependencyError, DeviceDriver, DriverError, integer, sample


ASYNCUA_VERSION = '2.0.1'
CLIENT_URI = 'urn:ecm:local-lab:client'
NUMERIC_TYPES = {'SByte', 'Byte', 'Int16', 'UInt16', 'Int32', 'UInt32',
                 'Int64', 'UInt64', 'Float', 'Double'}


def local_endpoint(value):
    """Validate before constructing any client or resolving any name."""
    if not isinstance(value, str):
        raise ConfigurationError('OPC UA endpoint is required')
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise ConfigurationError('invalid OPC UA endpoint') from exc
    if (url.scheme != 'opc.tcp' or url.hostname != '127.0.0.1' or
            not port or url.username or url.password or url.query or url.fragment):
        raise ConfigurationError('OPC UA lab endpoint must be opc.tcp://127.0.0.1:<port>/path')
    return value


def _library():
    try:
        import asyncua
        from importlib.metadata import version
        if version('asyncua') != ASYNCUA_VERSION:
            raise DependencyError(f'OPC UA requires asyncua=={ASYNCUA_VERSION}')
        return asyncua
    except ImportError as exc:
        raise DependencyError(f'install project requirements-opc.txt (asyncua=={ASYNCUA_VERSION})') from exc


def node_id(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048:
        raise ConfigurationError('explicit NodeId string is required')
    # ExpandedNodeIds can contain a different server; accept ordinary IDs only.
    if value.startswith(('nsu=', 'svr=', 'srv=')) or any(token in value for token in (';nsu=', ';svr=', ';srv=')):
        raise ConfigurationError('remote/expanded NodeIds are forbidden')
    try:
        parsed = _library().ua.NodeId.from_string(value)
    except (ValueError, TypeError, KeyError) as exc:
        raise ConfigurationError('invalid NodeId') from exc
    if parsed.NamespaceIndex < 0:
        raise ConfigurationError('invalid NodeId namespace')
    return parsed.to_string()


def _certificate(path, purpose, application_uri):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID
    try:
        contents = Path(path).read_bytes()
        certificate = (x509.load_pem_x509_certificate(contents) if b'-----BEGIN' in contents
                       else x509.load_der_x509_certificate(contents))
        now = datetime.now(timezone.utc)
        if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
            raise ConfigurationError(f'{purpose} certificate is expired or not yet valid')
        if not isinstance(certificate.public_key(), rsa.RSAPublicKey) or certificate.public_key().key_size < 2048:
            raise ConfigurationError(f'{purpose} certificate requires RSA with at least 2048 bits')
        if certificate.signature_hash_algorithm is None or certificate.signature_hash_algorithm.digest_size < 32:
            raise ConfigurationError(f'{purpose} certificate requires a SHA-256 or stronger signature')
        san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if application_uri not in san.get_values_for_type(x509.UniformResourceIdentifier):
            raise ConfigurationError(f'{purpose} certificate ApplicationUri does not match')
        usage = certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        expected = ExtendedKeyUsageOID.SERVER_AUTH if purpose == 'server' else ExtendedKeyUsageOID.CLIENT_AUTH
        if expected not in usage:
            raise ConfigurationError(f'{purpose} certificate ExtendedKeyUsage does not match')
        if purpose == 'server':
            if '127.0.0.1' not in [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]:
                raise ConfigurationError('server certificate must contain lab IP 127.0.0.1')
        return certificate, certificate.fingerprint(hashes.SHA256())
    except ConfigurationError:
        raise
    except (OSError, TypeError, ValueError, x509.ExtensionNotFound) as exc:
        raise ConfigurationError(f'invalid {purpose} certificate: {exc}') from exc


def _timestamp(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)  # UA DateTime is defined as UTC.
    return value.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _json_raw(value):
    """Preserve known scalars and explicitly encode unsupported UA raw types."""
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else {'non_finite': repr(value)}
    if isinstance(value, datetime):
        return {'ua_datetime': _timestamp(value)}
    if isinstance(value, (bytes, bytearray)):
        return {'ua_bytes_base64': base64.b64encode(value).decode('ascii')}
    if isinstance(value, (list, tuple)):
        return [_json_raw(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_raw(item) for key, item in value.items()}
    representation = repr(value)
    return {'ua_unsupported_type': type(value).__name__, 'representation': representation[:4000],
            'truncated': len(representation) > 4000}


def ua_sample(point, data_value):
    """Keep raw scalar and status; a Bad value never masquerades as current."""
    status = data_value.StatusCode
    quality = 'good' if status.is_good() else ('uncertain' if status.is_uncertain() else 'bad')
    variant = data_value.Value
    raw = variant.Value if variant is not None else None
    raw_type = variant.VariantType.name if variant is not None else 'Null'
    value = None
    error = None
    if quality != 'bad':
        if raw_type == 'Boolean' and type(raw) is bool:
            value = int(raw)
        elif raw_type in NUMERIC_TYPES and type(raw) in (int, float) and math.isfinite(raw):
            mapping = point.get('mapping', {})
            scale, offset = mapping.get('scale', 1), mapping.get('offset', 0)
            if (type(scale) not in (int, float) or type(offset) not in (int, float)
                    or not math.isfinite(scale) or not math.isfinite(offset)):
                quality, error = 'bad', 'invalid explicit scale/offset'
            else:
                value = raw * scale + offset
                if not math.isfinite(value):
                    value, quality, error = None, 'bad', 'non-finite normalized value'
        else:
            quality, error = 'bad', (f'non-finite raw numeric value: {raw_type}'
                if raw_type in NUMERIC_TYPES and type(raw) in (int, float) else f'unsupported raw type: {raw_type}')
    if quality == 'bad' and error is None:
        error = str(status)
    return sample(point, value=value, raw_value=_json_raw(raw), quality=quality, error=error,
                  raw_type=raw_type, source_type='opc_ua', sample_origin='SIMULATED',
                  source_timestamp=_timestamp(data_value.SourceTimestamp),
                  server_timestamp=_timestamp(data_value.ServerTimestamp),
                  source_status_code=status.value, native_tag=point.get('mapping', {}).get('node_id'))


class OPCUADriver(DeviceDriver):
    driver_id = 'opc_ua'
    version = '0.2.0'

    def __init__(self, config):
        super().__init__(config)
        if self.config['simulation'] is not True:
            raise ConfigurationError('production OPC UA is BLOCKED; only an isolated local lab is enabled')
        self.url = local_endpoint(config.get('endpoint'))
        ids = config.get('confirmed_node_ids', [])
        if not isinstance(ids, list) or len(ids) > 1000:
            raise ConfigurationError('confirmed_node_ids must be a list of at most 1000 NodeIds')
        self.confirmed_node_ids = {node_id(value) for value in ids}
        self.security_policy = config.get('security_policy', 'Basic256Sha256')
        self.security_mode = config.get('security_mode', 'SignAndEncrypt')
        self.client_uri = config.get('client_application_uri', CLIENT_URI)
        if not isinstance(self.client_uri, str) or not self.client_uri.startswith('urn:'):
            raise ConfigurationError('client_application_uri must be an explicit URN')
        self.server_uri = config.get('server_application_uri')
        self._client = None
        self._lock = asyncio.Lock()
        self._server_pin = None
        if self.security_policy == 'NoSecurity':
            if config.get('allow_insecure_lab') is not True or self.security_mode != 'None':
                raise ConfigurationError('NoSecurity requires explicit allow_insecure_lab=true and mode=None')
        elif self.security_policy == 'Basic256Sha256' and self.security_mode == 'SignAndEncrypt':
            if not isinstance(self.server_uri, str) or not self.server_uri.startswith('urn:'):
                raise ConfigurationError('encrypted OPC UA requires server_application_uri')
            for field in ('server_certificate', 'client_certificate', 'client_private_key'):
                if not isinstance(config.get(field), str) or not config[field]:
                    raise ConfigurationError(f'encrypted OPC UA requires {field}')
        else:
            raise ConfigurationError('only Basic256Sha256/SignAndEncrypt is supported by default')

    async def _validate_peer(self, certificate, application):
        from cryptography.hazmat.primitives import hashes
        ua = _library().ua
        if certificate.fingerprint(hashes.SHA256()) != self._server_pin:
            raise ua.UaStatusCodeError(ua.StatusCodes.BadCertificateUntrusted)
        now = datetime.now(timezone.utc)
        if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
            raise ua.UaStatusCodeError(ua.StatusCodes.BadCertificateTimeInvalid)
        if application.ApplicationUri != self.server_uri:
            raise ua.UaStatusCodeError(ua.StatusCodes.BadCertificateUriInvalid)

    async def connect(self):
        await self.disconnect()
        lib = _library()
        client = lib.Client(self.url, timeout=self.timeout, auto_reconnect=False)
        client.application_uri = self.client_uri
        self._client = client
        try:
            async with asyncio.timeout(self.timeout):
                if self.security_policy != 'NoSecurity':
                    _, self._server_pin = _certificate(self.config['server_certificate'], 'server', self.server_uri)
                    cert, _ = _certificate(self.config['client_certificate'], 'client', self.client_uri)
                    from cryptography.hazmat.primitives import serialization
                    key = serialization.load_pem_private_key(Path(self.config['client_private_key']).read_bytes(), password=None)
                    if key.public_key().public_numbers() != cert.public_key().public_numbers():
                        raise ConfigurationError('client private key does not match client certificate')
                    from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256
                    await client.set_security(SecurityPolicyBasic256Sha256,
                        self.config['client_certificate'], self.config['client_private_key'],
                        server_certificate=self.config['server_certificate'],
                        mode=lib.ua.MessageSecurityMode.SignAndEncrypt)
                    client.certificate_validator = self._validate_peer
                await client.connect()
            self.connected, self.last_error = True, None
        except (Exception, asyncio.CancelledError) as exc:
            self.last_error = str(exc) or type(exc).__name__
            await self.disconnect()
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, ConfigurationError):
                raise
            raise DriverError(f'OPC UA connection failed: {self.last_error}') from exc
        return await self.health_check()

    async def read_points(self, points):
        if not isinstance(points, list) or len(points) > 1000:
            raise ConfigurationError('read requires at most 1000 explicitly confirmed points')
        async with self._lock:
            rows = []
            for point in points:
                try:
                    identity = node_id(point.get('mapping', {}).get('node_id'))
                    if identity not in self.confirmed_node_ids:
                        raise ConfigurationError('NodeId has not been confirmed for this source')
                    if not self.connected or self._client is None:
                        raise DriverError('OPC UA is disconnected')
                    async with asyncio.timeout(self.timeout):
                        result = await self._client.get_node(identity).read_data_value(raise_on_bad_status=False)
                    rows.append(ua_sample(point, result))
                except Exception as exc:
                    self.last_error = str(exc) or type(exc).__name__
                    rows.append(sample(point, quality='bad', error=self.last_error,
                        source_type='opc_ua', sample_origin='SIMULATED', source_timestamp=None))
                    if not isinstance(exc, ConfigurationError):
                        await self.disconnect()
            return rows

    async def browse(self, root_node_id, max_depth=2, max_nodes=100):
        """Browse a user-specified root with server-side result and time limits."""
        identity = node_id(root_node_id)
        integer(max_depth, 'max_depth', 0, 5)
        integer(max_nodes, 'max_nodes', 1, 500)
        if not self.connected or self._client is None:
            raise DriverError('OPC UA is disconnected')
        ua = _library().ua
        async with self._lock:
            queue, seen, nodes = [(identity, 0)], {identity}, []
            truncated = False
            try:
                async with asyncio.timeout(self.timeout):
                    while queue and len(nodes) < max_nodes:
                        current, depth = queue.pop(0)
                        node = self._client.get_node(current)
                        name, kind = await node.read_browse_name(), await node.read_node_class()
                        nodes.append({'node_id': current, 'browse_name': name.Name,
                                      'node_class': kind.name, 'depth': depth,
                                      'data_origin': 'SIMULATED', 'verification_status': 'UNVERIFIED'})
                        if depth >= max_depth or len(nodes) >= max_nodes:
                            continue
                        params = ua.BrowseParameters()
                        params.RequestedMaxReferencesPerNode = max_nodes - len(nodes)
                        description = ua.BrowseDescription()
                        description.NodeId = node.nodeid
                        description.BrowseDirection = ua.BrowseDirection.Forward
                        description.ReferenceTypeId = ua.NodeId(ua.ObjectIds.HierarchicalReferences)
                        description.IncludeSubtypes = True
                        description.NodeClassMask = int(ua.NodeClass.Object | ua.NodeClass.Variable)
                        description.ResultMask = int(ua.BrowseResultMask.All)
                        params.NodesToBrowse = [description]
                        response = (await self._client.uaclient.browse(params))[0]
                        response.StatusCode.check()
                        if response.ContinuationPoint:
                            truncated = True
                            release = ua.BrowseNextParameters()
                            release.ReleaseContinuationPoints = True
                            release.ContinuationPoints = [response.ContinuationPoint]
                            await self._client.uaclient.browse_next(release)
                        for ref in response.References:
                            if getattr(ref.NodeId, 'ServerIndex', 0) or getattr(ref.NodeId, 'NamespaceUri', None):
                                continue
                            child = ref.NodeId.to_string()
                            if child not in seen:
                                if len(nodes) + len(queue) >= max_nodes:
                                    truncated = True
                                    continue
                                seen.add(child)
                                queue.append((child, depth + 1))
                    truncated = truncated or bool(queue)
            except Exception as exc:
                self.last_error = str(exc) or type(exc).__name__
                await self.disconnect()
                raise DriverError(f'OPC UA bounded browse failed: {self.last_error}') from exc
        return {'root_node_id': identity, 'nodes': nodes, 'max_depth': max_depth,
                'max_nodes': max_nodes, 'truncated': truncated, 'read_only': True,
                'data_origin': 'SIMULATED', 'production_enabled': False}

    async def health_check(self):
        result = await super().health_check()
        result.update(endpoint=self.url, security_policy=self.security_policy,
                      security_mode=self.security_mode, read_only=True, production_enabled=False)
        return result

    async def disconnect(self):
        client, self._client = self._client, None
        self.connected = False
        if client is None:
            return
        protocol = client.uaclient.protocol
        transport = getattr(protocol, 'transport', None)
        # An interrupted Hello/OpenSecureChannel has no symmetric encryptor.
        # Do not emit a CloseSecureChannel message for a channel never opened.
        channel_open = client.uaclient.state.name in ('CHANNEL_OPEN', 'CONNECTED')
        try:
            async with asyncio.timeout(min(self.timeout, 1)):
                try:
                    # This also stops the library's watchdog, supervisor and
                    # renewal tasks, including after a partially created session.
                    await client.close_session()
                finally:
                    if channel_open:
                        await client.close_secure_channel()
        except Exception:
            # An unresponsive peer cannot prevent local teardown below.
            pass
        finally:
            client.disconnect_socket()
            if transport is not None and not transport.is_closing():
                transport.close()
            # The project pins asyncua==2.0.1; cancel and join its three client
            # background tasks even if bounded close_session was interrupted.
            tasks = [getattr(client, name, None) for name in
                     ('_stale_watchdog_task', '_supervisor_task', '_renew_channel_task')]
            tasks = [task for task in tasks if task is not None and task is not asyncio.current_task()]
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            # Permit the actual socket connection_lost callback to run before
            # returning to a caller that is about to close its event loop.
            await asyncio.sleep(0)
