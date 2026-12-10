"""Unit tests for DNS-pinned SSRF allowlist, 32 MiB bounded read, and graceful errors."""

from __future__ import annotations

import gzip
import io
import json
import unittest
import urllib.error
from email.message import Message

from src.fetcher import (
    EndpointBlockedError,
    FetchError,
    HttpNotFoundError,
    RateLimitError,
    SSRFBlockedError,
    SafePricingFetcher,
    _decode_bounded_response,
    validate_and_resolve_feed_url,
)
from src.models import LITELLM_FEED_URL, OPENROUTER_FEED_URL


class _FakeResponse:
    def __init__(self, url: str, body: bytes, status: int = 200, headers: dict | None = None):
        self._url = url
        self._stream = io.BytesIO(body)
        self.status = status
        msg = Message()
        for k, v in (headers or {}).items():
            msg[k] = v
        self.headers = msg

    def geturl(self) -> str:
        return self._url

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _FakeOpener:
    def __init__(self, handler):
        self._handler = handler

    def open(self, req, timeout: float = 10.0):
        return self._handler(req, timeout)


class FetcherSecurityTests(unittest.TestCase):
    @staticmethod
    def _public_dns(_host: str, _port: int):
        return ["104.18.10.20"]

    def test_exact_official_feed_urls_pass(self) -> None:
        for url, expected_host in (
            (OPENROUTER_FEED_URL, "openrouter.ai"),
            (LITELLM_FEED_URL, "raw.githubusercontent.com"),
        ):
            cleaned, host, ips = validate_and_resolve_feed_url(
                url, resolve_dns=True, dns_resolver=self._public_dns
            )
            self.assertEqual(cleaned, url)
            self.assertEqual(host, expected_host)
            self.assertEqual(ips, ["104.18.10.20"])

    def test_ssrf_blocks_off_allowlist_hosts_paths_schemes_and_private_ips(self) -> None:
        blocked_urls = [
            "http://openrouter.ai/api/v1/models",
            "https://openrouter.ai/api/v1/chat/completions",
            "https://openrouter.ai/api/v1/models?redirect=http://127.0.0.1",
            "https://raw.githubusercontent.com/someone/other-repo/main/secrets.json",
            "https://api.github.com/repos/BerriAI/litellm",
            "https://evil.example.com/api/v1/models",
            "https://127.0.0.1/api/v1/models",
            "https://169.254.169.254/latest/meta-data/",
            "https://0x7f000001/api/v1/models",
            "https://2130706433/api/v1/models",
            "https://localhost/api/v1/models",
            "https://metadata.google.internal/api/v1/models",
            "https://user:pass@openrouter.ai/api/v1/models",
            "https://openrouter.ai:8443/api/v1/models",
        ]
        for bad in blocked_urls:
            with self.assertRaises(SSRFBlockedError, msg=f"Should block {bad}"):
                validate_and_resolve_feed_url(
                    bad, resolve_dns=True, dns_resolver=self._public_dns
                )

        for private_ip in ("127.0.0.1", "10.0.0.5", "100.64.0.1", "169.254.169.254", "::1", "fe80::1"):
            with self.assertRaises(SSRFBlockedError):
                validate_and_resolve_feed_url(
                    OPENROUTER_FEED_URL,
                    resolve_dns=True,
                    dns_resolver=lambda _h, _p, ip=private_ip: [ip],
                )

    def test_internal_redirect_target_blocked(self) -> None:
        fetcher = SafePricingFetcher(
            dns_resolver=self._public_dns,
            sleep_fn=lambda _s: None,
            opener_factory=lambda: _FakeOpener(
                lambda _req, _t: _FakeResponse(
                    "https://169.254.169.254/latest/meta-data/",
                    json.dumps({"data": []}).encode("utf-8"),
                )
            ),
        )
        with self.assertRaises(SSRFBlockedError):
            fetcher.get_json(OPENROUTER_FEED_URL)

    def test_bounded_32mib_read_and_gzip_bomb_protection(self) -> None:
        oversized = b'{"data": "' + b"a" * 2048 + b'"}'
        fetcher = SafePricingFetcher(
            max_response_bytes=1024,
            dns_resolver=self._public_dns,
            sleep_fn=lambda _s: None,
            opener_factory=lambda: _FakeOpener(
                lambda req, _t: _FakeResponse(req.full_url, oversized)
            ),
        )
        with self.assertRaises(FetchError):
            fetcher.get_json(OPENROUTER_FEED_URL)

        bomb = gzip.compress(b"x" * 20_000)
        with self.assertRaises(FetchError):
            _decode_bounded_response(bomb, "gzip", max_bytes=2048)

    def test_graceful_http_403_404_429_without_bypass(self) -> None:
        def _err_handler(code: int):
            def _open(req, _t):
                raise urllib.error.HTTPError(
                    req.full_url, code, f"HTTP {code}", Message(), None
                )

            return _open

        for status, exc_type in (
            (403, EndpointBlockedError),
            (404, HttpNotFoundError),
            (429, RateLimitError),
        ):
            fetcher = SafePricingFetcher(
                max_retries=0,
                dns_resolver=self._public_dns,
                sleep_fn=lambda _s: None,
                opener_factory=lambda s=status: _FakeOpener(_err_handler(s)),
            )
            with self.assertRaises(exc_type):
                fetcher.get_json(OPENROUTER_FEED_URL)


if __name__ == "__main__":
    unittest.main()
