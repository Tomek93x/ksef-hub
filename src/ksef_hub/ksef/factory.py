"""Build the KSeF gateway from settings: the TEST environment when a certificate is
configured, otherwise the simulator."""

from ksef_hub.config import Settings
from ksef_hub.ksef.auth import KsefAuthenticator
from ksef_hub.ksef.certs import load_pem
from ksef_hub.ksef.client import KsefClient
from ksef_hub.ksef.gateway import KsefGateway, KsefTestGateway
from ksef_hub.ksef.simulator import SimulatedKsef


def make_gateway(settings: Settings) -> KsefGateway:
    if settings.effective_ksef_mode == "simulator":
        return SimulatedKsef(settings.ksef_nip)
    password = settings.ksef_key_password
    credentials = load_pem(
        settings.ksef_cert_bytes(),
        settings.ksef_key_bytes(),
        password.get_secret_value().encode() if password else None,
    )
    client = KsefClient(settings.ksef_base_url)
    return KsefTestGateway(client, KsefAuthenticator(client, credentials, settings.ksef_nip))
