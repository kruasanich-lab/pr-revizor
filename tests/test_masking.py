import pytest

from ru.kruasanich.pr_reviewer.masking import mask_secrets


@pytest.mark.parametrize(
    ("text", "path", "expected"),
    [
        ('const val FNS_PARTNER_USER_TOKEN = "e3f1c2d4"', "Client.kt", 'const val FNS_PARTNER_USER_TOKEN = "***"'),
        ('result.token = "abcd1234"', "Test.kt", 'result.token = "***"'),
        ("password: 's3cr3t-value'", "application.yml", "password: '***'"),
        ("  api-key: plain-value-123", "application.yml", "  api-key: ***"),
        ("+spring.datasource.password=hunter22", "application.properties", "+spring.datasource.password=***"),
        ("DB_PASSWORD=hunter22", ".env.local", "DB_PASSWORD=***"),
        ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload", "Client.kt", "Authorization: Bearer ***"),
        ("token ghp_" + "a" * 36, "notes.md", "token ***"),
        ("AKIAABCDEFGHIJKLMNOP", "config.kt", "***"),
    ],
)
def test_secret_values_are_masked(text: str, path: str, expected: str) -> None:
    masked = mask_secrets(text, path)

    assert masked.text == expected
    assert masked.count == 1


@pytest.mark.parametrize(
    ("text", "path"),
    [
        ('password: "${DB_PASSWORD}"', "application.yml"),
        ("password: ${DB_PASSWORD}", "application.yml"),
        ("val token = tokenProvider.issue(user)", "Service.kt"),
        ("password = request.password,", "Service.kt"),
        ("tokenTtl: 30s", "Service.kt"),
        ("private-key: |", "application.yml"),
    ],
)
def test_references_and_code_are_not_masked(text: str, path: str) -> None:
    assert mask_secrets(text, path).text == text


def test_private_key_block_is_masked_without_changing_line_count() -> None:
    text = "+-----BEGIN RSA PRIVATE KEY-----\n+MIIEowIBAAKCAQEAxyzxyzxyzxyzxyz\n+abcdefghijklmnopqrstuvwxyz0123\n+-----END RSA PRIVATE KEY-----\n"

    masked = mask_secrets(text, "key.txt")

    assert masked.text == "+-----BEGIN RSA PRIVATE KEY-----\n+***\n+***\n+-----END RSA PRIVATE KEY-----\n"
    assert masked.text.count("\n") == text.count("\n")
