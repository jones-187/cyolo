import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from local_mcp.redaction import is_placeholder, redact_text


def assign(key, value, quote="'"):
    return key + " = " + quote + value + quote


def bare_assign(key, value):
    return key + "=" + value


def header(name, value):
    return name + ": " + value


def pem_header(kind="PRIVATE KEY"):
    return "-----BEGIN " + kind + "-----"


def pem_footer(kind="PRIVATE KEY"):
    return "-----END " + kind + "-----"


def json_assign(key, value):
    return "{" + '"' + key + '"' + ": " + '"' + value + '"' + "}"


class RedactionTests(unittest.TestCase):
    def assert_redacted(self, text, secrets, expected_markers=()):
        result, count = redact_text(text)
        self.assertGreater(count, 0, f"应发生脱敏：{text!r}")
        for secret in secrets:
            self.assertNotIn(secret, result)
        for marker in expected_markers:
            self.assertIn(marker, result)
        return result, count

    def test_github_token(self):
        token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
        self.assert_redacted(
            f"token: {token}\n",
            [token],
            ["[已脱敏:github_token]"],
        )

    def test_github_pat(self):
        pat = "github_pat_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
        self.assert_redacted(pat, [pat], ["[已脱敏:github_token]"])

    def test_api_and_cloud_keys(self):
        key = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
        aws = "AKIA" + "ABCDEFGHIJKLMNOP"
        google = "AIza" + "A1b2C3d4E5f6G7h8I9j0K1l2"
        slack = "xoxb-" + "1234567890-abcdefghij"
        result, count = redact_text(f"{key}\n{aws}\n{google}\n{slack}\n")
        self.assertEqual(count, 4)
        for value in (key, aws, google, slack):
            self.assertNotIn(value, result)
        self.assertIn("[已脱敏:api_key]", result)
        self.assertIn("[已脱敏:aws_key]", result)
        self.assertIn("[已脱敏:google_api_key]", result)
        self.assertIn("[已脱敏:slack_token]", result)

    def test_private_key_block(self):
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"
        key = pem_header() + "\n" + body + "\n" + pem_footer()
        result, count = redact_text(f"key file:\n{key}\nend")
        self.assertEqual(count, 1)
        self.assertNotIn(body, result)
        self.assertIn("[已脱敏:private_key]", result)

    def test_unclosed_private_key_header(self):
        text = pem_header("OPENSSH PRIVATE KEY") + "\nabcdef"
        result, count = redact_text(text)
        self.assertEqual(count, 1)
        self.assertIn("[已脱敏:private_key]", result)

    def test_authorization_and_cookie_headers(self):
        token = "real" + "token1234567890"
        session = "real" + "sessionvalue123"
        text = (
            header("Authorization", "Bear" + "er " + token) + "\n"
            + header("Cookie", "session=" + session) + "\n"
        )
        result, count = redact_text(text)
        self.assertEqual(count, 2)
        self.assertNotIn(token, result)
        self.assertNotIn(session, result)
        self.assertIn(header("Authorization", "[已脱敏:header]"), result)
        self.assertIn(header("Cookie", "[已脱敏:header]"), result)

    def test_bearer_without_header(self):
        text = "调用时带 Bear" + "er realtoken1234567890 即可"
        result, count = redact_text(text)
        self.assertEqual(count, 1)
        self.assertNotIn("realtoken1234567890", result)
        self.assertIn("Bear" + "er [已脱敏:bearer_token]", result)

    def test_secret_assignments_keep_key_and_lines(self):
        value1 = "real" + "secretvalue123"
        value2 = "real" + "secretvalue456"
        text = (
            "line1\n"
            + assign("api_key", value1) + "\n"
            + bare_assign("DB_PASSWORD", value2) + "\n"
            + "line5\n"
        )
        result, count = redact_text(text)
        self.assertEqual(count, 2)
        self.assertNotIn(value1, result)
        self.assertNotIn(value2, result)
        marker = "[已脱敏:secret_assignment]"
        self.assertIn(assign("api_key", marker), result)
        self.assertIn(bare_assign("DB_PASSWORD", marker), result)
        self.assertEqual(result.count("\n"), text.count("\n"))

    def test_url_credentials(self):
        text = (
            "https://user:supersecret@example.com/path\n"
            "https://abcdefghijklmnopqrstuv@example.com/x\n"
        )
        result, count = redact_text(text)
        self.assertEqual(count, 2)
        self.assertNotIn("supersecret", result)
        self.assertNotIn("abcdefghijklmnopqrstuv", result)
        self.assertIn("https://user:[已脱敏:url_password]@example.com/path", result)
        self.assertIn("https://[已脱敏:url_token]@example.com/x", result)

    def test_placeholders_are_preserved(self):
        samples = [
            "api_key = 'REPLACE_ME'",
            'password = "example-password"',
            "Authorization: Bearer <token>",
            "Authorization: Bearer example-token-12345",
            "https://user:example@example.com/x",
            "API_KEY=your_api_key_here",
            "token = 'test-only-value'",
            "fake_secret = ${API_KEY}",
            "password: example-password",
            "xoxb-example-token-123456",
            "sk-example000000000000000000",
            pem_header() + "\nexample\n" + pem_footer(),
        ]
        for sample in samples:
            result, count = redact_text(sample)
            self.assertEqual(result, sample, f"占位值不应脱敏：{sample!r}")
            self.assertEqual(count, 0)

    def test_placeholder_helper(self):
        self.assertTrue(is_placeholder("example-token"))
        self.assertTrue(is_placeholder("<value>"))
        self.assertTrue(is_placeholder("REPLACE_ME"))
        self.assertFalse(is_placeholder("ghp_" + "RealTokenValue1234567890"))
        self.assertTrue(is_placeholder("test-only-value"))
        self.assertTrue(is_placeholder("sk-example000000000000000000"))
        self.assertFalse(is_placeholder("attestation-signing-key"))
        self.assertFalse(is_placeholder("latest-prod-token-123"))

    def test_json_and_yaml_assignments_redacted(self):
        secret = "real" + "-secret-value"
        text = (
            json_assign("api_key", secret)
            + "\n"
            + "token" + ": " + secret + " # keep comment"
            + "\n"
        )
        result, count = redact_text(text)
        self.assertEqual(count, 2)
        self.assertNotIn(secret, result)
        self.assertIn(json_assign("api_key", "[已脱敏:secret_assignment]"), result)
        self.assertIn("token: [已脱敏:secret_assignment] # keep comment", result)

    def test_non_placeholder_word_containing_test_is_redacted(self):
        secret = "attestation" + "-signing-key-9f8e7d"
        text = assign("secret", secret)
        result, count = redact_text(text)
        self.assertEqual(count, 1)
        self.assertNotIn(secret, result)
        self.assertIn(assign("secret", "[已脱敏:secret_assignment]"), result)

    def test_line_numbers_and_context_kept(self):
        secret = "real" + "-secret-value-123"
        text = "src/app.py:12: " + assign("api_key", secret) + "\n"
        result, count = redact_text(text)
        self.assertEqual(count, 1)
        self.assertTrue(result.startswith("src/app.py:12: api_key = "))
        self.assertNotIn(secret, result)

    def test_does_not_redact_monkey_assignment(self):
        text = assign("monkey", "not-a-secret-value", '"')
        result, count = redact_text(text)
        self.assertEqual(result, text)
        self.assertEqual(count, 0)

    def test_empty_text(self):
        self.assertEqual(redact_text(""), ("", 0))


if __name__ == "__main__":
    unittest.main()
