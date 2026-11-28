"""Encrypted OPC UA lab server on numeric loopback, never a production bridge.

Run: python scripts/opc_lab_server.py --directory .test-temp/opc-lab
The emitted config can be registered as an ECM simulation source. Generated
private keys are disposable local fixtures; they are never production trust.
"""
import argparse
import asyncio
import ipaddress
import json
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ecm  # scopes optional dependencies to this project's .deps
from ecm.drivers.opc_ua import CLIENT_URI, _library

SERVER_URI = 'urn:ecm:local-lab:server'
LAB_NAMESPACE = 'urn:ecm:local-lab:values'


def make_certificate(directory, name, uri, server=False, expired=False):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f'ECM disposable lab {name}')])
    now = datetime.now(timezone.utc)
    before, after = ((now - timedelta(days=3), now - timedelta(days=1)) if expired
                     else (now - timedelta(minutes=5), now + timedelta(days=7)))
    certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(before).not_valid_after(after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True,
            key_encipherment=True, data_encipherment=True, key_agreement=False,
            key_cert_sign=False, crl_sign=False, encipher_only=None, decipher_only=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH if server
                                             else ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri),
            x509.IPAddress(ipaddress.ip_address('127.0.0.1')), x509.DNSName(socket.gethostname())]), critical=False)
        .sign(key, hashes.SHA256()))
    certificate_path = folder / f'{name}.der'
    key_path = folder / f'{name}-key.pem'
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.DER))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(certificate_path.resolve()), str(key_path.resolve())


class OPCLabServer:
    """A real asyncua server; test values are internal lab fixtures only."""
    def __init__(self, directory, port=0, secure=True):
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError('port must be 0..65535')
        if port == 0:
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                port = reservation.getsockname()[1]
        self.directory = Path(directory)
        self.port, self.secure = port, secure
        self.endpoint = f'opc.tcp://127.0.0.1:{port}/ecm/lab/'
        self.server = None
        self.nodes = {}
        self.config = None

    async def start(self):
        lib = _library()
        ua = lib.ua
        server = lib.Server()
        await server.init()
        server.set_endpoint(self.endpoint)
        await server.set_application_uri(SERVER_URI)
        server.set_server_name('ECM disposable local OPC UA simulation')
        if self.secure:
            from cryptography.hazmat.primitives import hashes
            server_cert = str((self.directory / 'server.der').resolve())
            server_key = str((self.directory / 'server-key.pem').resolve())
            client_cert = str((self.directory / 'client.der').resolve())
            client_key = str((self.directory / 'client-key.pem').resolve())
            if not Path(server_cert).is_file() or not Path(server_key).is_file():
                server_cert, server_key = make_certificate(self.directory, 'server', SERVER_URI, server=True)
            if not Path(client_cert).is_file() or not Path(client_key).is_file():
                client_cert, client_key = make_certificate(self.directory, 'client', CLIENT_URI)
            await server.load_certificate(server_cert)
            await server.load_private_key(server_key)
            server.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
            from cryptography import x509
            client_pin = x509.load_der_x509_certificate(Path(client_cert).read_bytes()).fingerprint(hashes.SHA256())

            async def validate_client(certificate, application):
                if certificate.fingerprint(hashes.SHA256()) != client_pin:
                    from asyncua.common.utils import ServiceError
                    raise ServiceError(ua.StatusCodes.BadCertificateUntrusted)
                if application.ApplicationUri != CLIENT_URI:
                    from asyncua.common.utils import ServiceError
                    raise ServiceError(ua.StatusCodes.BadCertificateUriInvalid)

            server.set_certificate_validator(validate_client)
            self.config = {'simulation': True, 'endpoint': self.endpoint, 'timeout': 3,
                'security_policy': 'Basic256Sha256', 'security_mode': 'SignAndEncrypt',
                'server_application_uri': SERVER_URI, 'server_certificate': server_cert,
                'client_certificate': client_cert, 'client_private_key': client_key}
        else:
            server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
            self.config = {'simulation': True, 'endpoint': self.endpoint, 'timeout': 3,
                'security_policy': 'NoSecurity', 'security_mode': 'None', 'allow_insecure_lab': True}
        namespace = await server.register_namespace(LAB_NAMESPACE)
        root = await server.nodes.objects.add_object(ua.NodeId('ECM', namespace), 'ECM lab samples')
        fixtures = [('Zero', 0.0, ua.VariantType.Double), ('False', False, ua.VariantType.Boolean),
                    ('Scalar', 18.6, ua.VariantType.Float), ('Bad', 99.0, ua.VariantType.Double),
                    ('Uncertain', 7, ua.VariantType.Int16), ('Text', 'unmapped', ua.VariantType.String)]
        for name, value, data_type in fixtures:
            node = await root.add_variable(ua.NodeId(f'ECM.{name}', namespace), name,
                                           ua.Variant(value, data_type))
            # No set_writable call. Client writes remain forbidden at server.
            timestamp = datetime.now(timezone.utc)
            status = ua.StatusCodes.BadSensorFailure if name == 'Bad' else (
                ua.StatusCodes.UncertainLastUsableValue if name == 'Uncertain' else ua.StatusCodes.Good)
            await node.write_value(ua.DataValue(ua.Variant(value, data_type),
                StatusCode=ua.StatusCode(status), SourceTimestamp=timestamp, ServerTimestamp=timestamp))
            self.nodes[name] = node
        self.root_node_id = root.nodeid.to_string()
        self.config['confirmed_node_ids'] = [node.nodeid.to_string() for node in self.nodes.values()]
        self.server = server
        await server.start()
        return self

    async def stop(self):
        if self.server is not None:
            server, self.server = self.server, None
            await server.stop()

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *args):
        await self.stop()


async def main(args):
    async with OPCLabServer(args.directory, args.port) as lab:
        manifest = {'mode': 'SIMULATED', 'production_enabled': False, 'read_only': True,
            'root_node_id': lab.root_node_id, 'source_config': lab.config,
            'points': [{'id': name.lower(), 'name': name, 'unit': '', 'mapping_version': 1,
                        'mapping': {'node_id': node.nodeid.to_string(), 'semantic_status': 'UNVERIFIED'}}
                       for name, node in lab.nodes.items()]}
        if args.manifest:
            Path(args.manifest).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
        if args.duration:
            await asyncio.sleep(args.duration)
        else:
            await asyncio.Event().wait()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', default='.test-temp/opc-lab')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--manifest')
    parser.add_argument('--duration', type=float, default=0)
    arguments = parser.parse_args()
    if not 0 <= arguments.duration <= 86400:
        parser.error('duration must be 0..86400 seconds')
    try:
        asyncio.run(main(arguments))
    except KeyboardInterrupt:
        pass
