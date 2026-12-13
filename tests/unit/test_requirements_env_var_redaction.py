from pipenv.utils.requirements import redact_auth_from_url, redact_netloc


def test_redact_netloc_preserves_env_var_username():
    assert redact_netloc("${ENV_VAR}:pass@example.com") == "${ENV_VAR}:****@example.com"


def test_redact_auth_from_url_preserves_env_var_username():
    url = "https://${ENV_VAR}:pass@example.com/pkg"
    assert redact_auth_from_url(url) == "https://${ENV_VAR}:****@example.com/pkg"


def test_redact_netloc_still_quotes_ordinary_usernames():
    assert redact_netloc("user name:pass@example.com") == "user%20name:****@example.com"


def test_redact_netloc_preserves_env_var_password():
    assert redact_netloc("user:${ENV_VAR}@example.com") == "user:${ENV_VAR}@example.com"


def test_redact_netloc_redacts_literal_suffix_after_env_var_username():
    # Only the placeholder itself is safe to keep. A literal suffix after
    # it is still part of the credential.
    assert redact_netloc("${ENV_VAR}secret@example.com") == "****@example.com"


def test_redact_netloc_redacts_literal_suffix_after_env_var_password():
    assert redact_netloc("user:${ENV_VAR}secret@example.com") == "user:****@example.com"


def test_redact_auth_from_url_redacts_literal_suffix_after_env_var_password():
    url = "https://user:${ENV_VAR}secret@example.com/pkg"
    assert redact_auth_from_url(url) == "https://user:****@example.com/pkg"
