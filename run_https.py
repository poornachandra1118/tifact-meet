"""
Run Tifact Meet (Django + Channels + WebRTC) over HTTPS on your local Wi-Fi/LAN.

Browsers require HTTPS to allow microphone, camera, and screen sharing when
accessed via a LAN IP like https://192.168.x.x:8000 from another laptop/phone.

Usage:
    python run_https.py
    python run_https.py 8000
"""

import datetime
import ipaddress
import socket
import subprocess
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

BASE_DIR = Path(__file__).resolve().parent
CERTS_DIR = BASE_DIR / 'certs'
CERT_FILE = CERTS_DIR / 'cert.pem'
KEY_FILE = CERTS_DIR / 'key.pem'


def get_lan_ips() -> list[str]:
    ips = {'127.0.0.1'}
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(ips)


def ensure_self_signed_cert(lan_ips: list[str]) -> None:
    CERTS_DIR.mkdir(exist_ok=True)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, 'Tifact Meet Local HTTPS'),
    ])

    san_entries = [x509.DNSName('localhost')]
    for ip_str in lan_ips:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            pass

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )

    KEY_FILE.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    CERT_FILE.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    lan_ips = get_lan_ips()
    ensure_self_signed_cert(lan_ips)

    primary_lan = next((ip for ip in lan_ips if ip != '127.0.0.1'), '127.0.0.1')

    print('=' * 68)
    print('  Tifact Meet HTTPS ASGI Server (WebRTC + WebSockets Enabled)')
    print('=' * 68)
    print(f'  Local PC  : https://127.0.0.1:{port}/')
    for ip in lan_ips:
        if ip != '127.0.0.1':
            print(f'  Wi-Fi/LAN : https://{ip}:{port}/')
    print('-' * 68)
    print(f'  Trainer Login : https://{primary_lan}:{port}/trainer/login/')
    print(f'  Student Login : https://{primary_lan}:{port}/student/login/')
    print('-' * 68)
    print('  Note: First time you open the https:// link, your browser will')
    print('  show a self-signed certificate warning. Click:')
    print('  "Advanced" -> "Proceed to ... (unsafe)" to enable mic/camera/screen.')
    print('=' * 68)

    import uvicorn
    uvicorn.run(
        'tifact_meet.asgi:application',
        host='0.0.0.0',
        port=port,
        ssl_keyfile=str(KEY_FILE),
        ssl_certfile=str(CERT_FILE),
        ws='websockets',
    )


if __name__ == '__main__':
    main()
