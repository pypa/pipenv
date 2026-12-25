import ssl
from unittest.mock import patch

import pytest

from pipenv.patched.pip._internal.network import session as pip_session
from pipenv.patched.pip._vendor import certifi
from pipenv.patched.pip._vendor.distlib import util


@pytest.mark.parametrize("suppress_logging", [False, True])
def test_trusted_host_does_not_log_credentials(suppress_logging):
    host = "user:host-secret@example.org:8443"
    source = "line 1 of https://user:source-secret@example.org/requirements.txt"
    with (
        pip_session.PipSession() as session,
        patch.object(pip_session, "logger") as logger,
    ):
        session.add_trusted_host(host, source=source, suppress_logging=suppress_logging)
        assert ("example.org", 8443) in session.pip_trusted_origins
    if suppress_logging:
        logger.info.assert_not_called()
    else:
        logger.info.assert_called_once_with("adding trusted host")
    assert "host-secret" not in str(logger.mock_calls)
    assert "source-secret" not in str(logger.mock_calls)


def test_missing_trusted_host_does_not_echo_credentials():
    with (
        pip_session.PipSession() as session,
        pytest.raises(ValueError, match="host part") as exc,
    ):
        session.add_trusted_host("user:host-secret@")
    assert "host-secret" not in str(exc.value)


@pytest.mark.parametrize(
    ("ca_certs", "check_domain"),
    [(None, True), (certifi.where(), True), (certifi.where(), False)],
)
def test_distlib_https_context(ca_certs, check_domain):
    connection = util.HTTPSConnection("example.org")
    connection.ca_certs = ca_certs
    connection.check_domain = check_domain
    with (
        patch.object(util.socket, "create_connection") as connect,
        patch.object(ssl.SSLContext, "wrap_socket", autospec=True) as wrap,
    ):
        connection.connect()
    context = wrap.call_args.args[0]
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is check_domain
    wrap.assert_called_once_with(
        context, connect.return_value, server_hostname="example.org"
    )
