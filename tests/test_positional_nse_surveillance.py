"""Regression tests for the NSE REG1 daily surveillance archive downloader."""
from datetime import date
from unittest import TestCase

from india_trader import positional_nse_surveillance as surveillance


class Reg1DownloadTests(TestCase):
    def test_download_uses_official_reg1_archive_path_and_referer(self):
        day = date(2026, 11, 30)
        expected_url = (
            "https://nsearchives.nseindia.com/archives/equities/mkt/"
            "REG1_IND301126.csv"
        )
        payload = b"X" * 10_000
        observed = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, limit):
                observed["limit"] = limit
                return payload

            def geturl(self):
                return expected_url

        def opener(request, timeout):
            observed["url"] = request.full_url
            observed["referer"] = request.get_header("Referer")
            observed["user_agent"] = request.get_header("User-agent")
            observed["timeout"] = timeout
            return Response()

        result = surveillance.download(day, opener=opener)

        self.assertEqual(result, payload)
        self.assertEqual(observed["url"], expected_url)
        self.assertEqual(
            observed["referer"], "https://www.nseindia.com/all-reports"
        )
        self.assertEqual(observed["user_agent"], "Mozilla/5.0")
        self.assertEqual(observed["timeout"], 20)
        self.assertEqual(observed["limit"], surveillance.MAX_BYTES + 1)

    def test_url_for_rejects_datetime(self):
        from datetime import datetime

        with self.assertRaisesRegex(
            surveillance.SurveillanceUnavailable, "NSE_REPORT_INVALID_DAY"
        ):
            surveillance.url_for(datetime(2026, 11, 30))
