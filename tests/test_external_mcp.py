"""External URL validation and secret-safe log handling."""

import logging
import unittest

import httpx

from gateway.log_redaction import protect_secret, protect_url
from gateway.upstream_config import ConfigError, masked_url, validate_url


class ExternalMCPTests(unittest.TestCase):
    def test_url_validation_and_masking(self):
        url = "https://example.test/private_secret"
        validate_url(url)
        self.assertEqual("https://example.test/[hidden]", masked_url(url))
        with self.assertRaises(ConfigError):
            validate_url("http://user:secret@example.test/mcp")

    def test_uvicorn_access_formatter_keeps_five_arguments_and_redacts_secrets(self):
        from uvicorn.logging import AccessFormatter

        protect_url("http://example.test/private_access_test?token=access_secret")
        protect_secret("bearer_testing_secret")
        logger = logging.getLogger("uvicorn.access")
        args = (
            "192.0.2.1:4321", "GET",
            "/private_access_test?token=access_secret",
            "1.1", 200,
        )
        record = logger.makeRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '%s - "%s %s HTTP/%s" %d', args, None,
        )
        self.assertEqual(5, len(record.args))
        self.assertEqual(200, record.args[4])
        fmt = AccessFormatter(
            '%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            use_colors=False,
        )
        rendered = fmt.format(record)
        self.assertIn("GET", rendered)
        self.assertIn("200 OK", rendered)
        self.assertNotIn("private_access_test", rendered)
        self.assertNotIn("access_secret", rendered)

        generic = logger.makeRecord(
            "test", logging.ERROR, __file__, 1, "Authorization: %s",
            ("Bearer bearer_testing_secret",), None,
        )
        self.assertEqual("Authorization: Bearer [hidden]", generic.getMessage())

    def test_httpx_url_arguments_and_raw_messages_are_redacted(self):
        secret_url = "https://private.example.test/private_httpx_path?token=httpx_secret_42"
        protect_url(secret_url)
        logger = logging.getLogger("httpx")
        url = httpx.URL(secret_url)

        # httpx sends URL objects, not necessarily strings, into %-style logs.
        record = logger.makeRecord(
            "httpx", logging.INFO, __file__, 1,
            "HTTP Request: %s %s", ("GET", url), None,
        )
        self.assertIsInstance(record.args, tuple)
        self.assertEqual(2, len(record.args))
        rendered = record.getMessage()
        self.assertIn("HTTP Request: GET", rendered)
        self.assertNotIn("httpx_secret_42", rendered)
        self.assertNotIn("private_httpx_path", rendered)

        # %r must also be safe, and a standalone URL must not bypass redaction.
        repr_record = logger.makeRecord(
            "httpx", logging.INFO, __file__, 1, "url=%r", (url,), None,
        )
        self.assertNotIn("httpx_secret_42", repr_record.getMessage())
        raw_record = logger.makeRecord(
            "httpx", logging.INFO, __file__, 1, url, (), None,
        )
        self.assertNotIn("httpx_secret_42", raw_record.getMessage())

        # For ordinary object arguments, preserve identity and formatting.
        public_url = httpx.URL("https://example.org/public")
        public_record = logger.makeRecord(
            "httpx", logging.INFO, __file__, 1, "url=%s %d",
            (public_url, 201), None,
        )
        self.assertIs(public_record.args[0], public_url)
        self.assertEqual(201, public_record.args[1])
        self.assertIn("201", public_record.getMessage())

    def test_log_records_redact_urls_added_later(self):
        protect_url("http://example.test/private_first")
        protect_url("http://example.test/private_second?token=secret")
        record = logging.getLogger("test").makeRecord(
            "test", logging.ERROR, __file__, 1, "private_second?token=secret", (), None)
        self.assertNotIn("secret", record.getMessage())


if __name__ == "__main__":
    unittest.main()
