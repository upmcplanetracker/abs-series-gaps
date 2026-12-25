"""0.6.2: a key quoted in an error reply is masked also where the message is cut off."""

import io
import unittest
import urllib.error
from email.message import Message
from unittest import mock

from abs_series_gaps import http, notify, redact

KEY = "abs-key-0123456789abcdef"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl"


def reply(body, status=403):
    return urllib.error.HTTPError("https://abs/api", status, "no", Message(), io.BytesIO(body.encode()))


class CutOffErrorTests(unittest.TestCase):
    def setUp(self):
        redact.add_secret(KEY)
        self.addCleanup(redact._known.clear)

    def test_no_part_of_a_key_survives_the_cut(self):
        for secret, start in ((KEY, KEY[:8]), (JWT, "eyJhbGci"), ('"token": "s3cr3t-value-123"', "s3cr3t")):
            # The secret straddles the limit at every possible point.
            for room in range(1, len(secret)):
                with self.subTest(secret=secret, room=room):
                    text = http.error_body(reply("x" * (300 - room - 1) + " " + secret + " tail"))
                    self.assertLessEqual(len(text), 300)
                    self.assertNotIn(start, text)

    def test_request_error(self):
        body = "x" * 280 + " " + KEY
        with mock.patch("urllib.request.urlopen", side_effect=reply(body)), self.assertRaises(http.ApiError) as caught:
            http.request_json("https://abs/api", KEY)
        self.assertIn("HTTP 403", str(caught.exception))
        self.assertNotIn(KEY[:8], str(caught.exception))

    def test_notification_error(self):
        target = notify.Target("webhook", "https://hook/x", lambda message: {})
        with mock.patch("urllib.request.urlopen", side_effect=reply("x" * 185 + " " + KEY)), \
                self.assertRaises(notify.NotifyError) as caught:
            notify._post(target, notify.test(), lambda seconds: None)
        self.assertNotIn(KEY[:8], str(caught.exception))


if __name__ == "__main__":
    unittest.main()
