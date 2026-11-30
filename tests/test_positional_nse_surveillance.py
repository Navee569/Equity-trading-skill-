"""Regression tests for the NSE REG1 daily surveillance report API."""
from datetime import date, datetime
import csv
import io
from urllib.parse import parse_qs, urlsplit
from unittest import TestCase

from india_trader import positional_nse_surveillance as surveillance


class Reg1DownloadTests(TestCase):
    def test_download_warms_portal_then_requests_dated_report_api(self):
        day = date(2026, 11, 30)
        payload = (
            b"ScripCode,Symbol,Nse Exclusive,Status,Series,GSM,"
            b"Long_Term_Additional_Surveillance_Measure (Long Term ASM),"
            b"Short_Term_Additional_Surveillance_Measure (Short Term ASM)\n"
            + b"X" * 10_000
        )
        observed = []

        class Response:
            def __init__(self, url, content):
                self.url = url
                self.content = content

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, limit):
                observed[-1]["read_limit"] = limit
                return self.content[:limit]

            def geturl(self):
                return self.url

        def opener(request, timeout):
            observed.append({
                "url": request.full_url,
                "referer": request.get_header("Referer"),
                "user_agent": request.get_header("User-agent"),
                "timeout": timeout,
            })
            content = b"portal" if len(observed) == 1 else payload
            return Response(request.full_url, content)

        self.assertEqual(surveillance.download(day, opener=opener), payload)
        self.assertEqual(len(observed), 2)
        self.assertEqual(observed[0]["url"], surveillance.PORTAL)
        self.assertEqual(observed[0]["timeout"], 20)
        self.assertEqual(observed[1]["url"], surveillance.url_for(day))
        self.assertEqual(observed[1]["referer"], surveillance.PORTAL)
        self.assertEqual(observed[1]["user_agent"], "Mozilla/5.0")
        self.assertEqual(observed[1]["timeout"], 30)
        self.assertEqual(
            observed[1]["read_limit"], surveillance.MAX_BYTES + 1
        )

        query = parse_qs(urlsplit(observed[1]["url"]).query)
        self.assertEqual(query["date"], ["30-Nov-2026"])
        self.assertEqual(query["type"], ["equities"])
        self.assertEqual(query["mode"], ["single"])
        self.assertEqual(
            query["archives"],
            ['[{"name": "Surveillance Indicator New", '
             '"type": "daily-reports", "category": "capital-market", '
             '"section": "equities"}]'],
        )

    def test_api_header_maps_symbol_status_series_and_surveillance_stages(self):
        members = {f"SYM{i:03d}.NS" for i in range(495)}
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "ScripCode", "Symbol", "Nse Exclusive", "Status", "Series",
            "GSM",
            "Long_Term_Additional_Surveillance_Measure (Long Term ASM)",
            "Short_Term_Additional_Surveillance_Measure (Short Term ASM)",
        ])
        for index in range(495):
            writer.writerow([
                index, f"SYM{index:03d}", "N", "A", "EQ", "100", "100", "100"
            ])

        result = surveillance.parse(
            output.getvalue().encode("utf-8"),
            date(2026, 11, 30),
            members,
        )
        self.assertEqual(result["count"], 495)
        self.assertEqual(result["stocks"]["SYM000.NS"]["asm_stage"], 0)
        self.assertEqual(result["stocks"]["SYM000.NS"]["gsm_stage"], 0)
        self.assertFalse(result["stocks"]["SYM000.NS"]["t2t"])

    def test_url_for_rejects_datetime(self):
        with self.assertRaisesRegex(
            surveillance.SurveillanceUnavailable, "NSE_REPORT_INVALID_DAY"
        ):
            surveillance.url_for(datetime(2026, 11, 30))
