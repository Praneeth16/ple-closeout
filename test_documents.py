import io
import os
import unittest
import xml.etree.ElementTree as ET
import zipfile
from unittest.mock import AsyncMock, patch

from openpyxl import Workbook

import serve
import taskbridge


def workbook():
    book = Workbook()
    sheet = book.active
    sheet.title = "Loads"
    sheet.merge_cells("A1:C1")
    sheet["A1"] = "Feeder schedule (kW)"
    sheet.append(["Circuit", "FY2025", "FY2026"])
    sheet["A25"] = "Return"
    sheet["B25"] = -2.5
    sheet["B25"].number_format = '0.0 "kW"'
    sheet["C25"] = "=B25*1000"
    sheet["C26"] = "=SUM(C25:C25)"
    book.create_sheet("Costs")["A1"] = "Currency (USD)"
    data = io.BytesIO()
    book.save(data)
    # Excel-style cache for just one formula; openpyxl itself never calculates.
    patched = io.BytesIO()
    with zipfile.ZipFile(data) as source, zipfile.ZipFile(patched, "w") as dest:
        for item in source.infolist():
            value = source.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml = ET.fromstring(value)
                xml.find(".//{*}c[@r='C25']/{*}v").text = "-2500"
                value = ET.tostring(xml)
            dest.writestr(item, value)
    return patched.getvalue()


def drawing():
    stream = b"BT /F 12 Tf 20 140 Td (FEEDER 25 kW) Tj 0 -100 Td (OTHER 40 MW) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R"
            b" /Resources << /Font << /F 5 0 R >> >> >>"
        ),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (i, obj)
    start = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n"
    data += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return data + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % start


class DocumentTests(unittest.IsolatedAsyncioTestCase):
    def agent(self, mode, data):
        session = taskbridge.Session(
            None, {"instruction": "Inspect", "workdir": "/app"}
        )
        session.read_file = AsyncMock(return_value=data)
        session.log = AsyncMock()
        with patch.dict(os.environ, DOCUMENT_READER=mode):
            return serve.Agent(session)

    async def test_source_header_sign_formula_and_cache(self):
        agent = self.agent("xlsx", workbook())
        text = await agent.run_tool(
            "read_file", {"path": "data.xlsx", "sheet": "Loads", "cells": "B25:C26"}
        )
        for value in (
            "/app/data.xlsx",
            "Loads",
            "A1:C1",
            "Feeder schedule (kW)",
            "FY2025",
            "FY2026",
            "A25",
            "Return",
            "B25",
            "-2.5",
            '0.0 "kW"',
            "C25",
            "=B25*1000",
            "cached=-2500",
            "C26",
            "cached=unavailable",
        ):
            self.assertIn(value, text)
        self.assertNotIn("Currency (USD)", text)
        agent.session.read_file.assert_awaited_once_with("/app/data.xlsx")

    async def test_overview_and_control(self):
        data = workbook()
        for mode in ("off", "pdf"):
            agent = self.agent(mode, data)
            self.assertIn("binary file", await agent.read_file("data.xlsx"))
        agent = self.agent("xlsx", data)
        text = await agent.read_file("data.XLSX")
        self.assertIn("Currency (USD)", text)
        self.assertIn("Feeder schedule (kW)", text)
        self.assertNotIn("Return", text)
        self.assertLessEqual(len(text), 12000)
        self.assertEqual(self.agent("off", b"").tools[1], serve.TOOLS[1])

    async def test_header_rows_without_sheet_apply_across_workbook(self):
        agent = self.agent("xlsx", workbook())
        text = await agent.run_tool(
            "read_file",
            {"path": "data.xlsx", "sheet": None, "cells": None, "header_rows": [1]},
        )
        self.assertIn("Feeder schedule (kW)", text)
        self.assertIn("Currency (USD)", text)
        self.assertNotIn("FY2025", text)
        self.assertNotIn("Return", text)
        agent.session.log.assert_any_await(f"reader: xlsx returned {len(text)} chars")

    async def test_bad_requests_do_not_silently_select_other_cells(self):
        agent = self.agent("xlsx", workbook())
        for params in (
            {"sheet": "Unknown"},
            {"cells": "A1"},
            {"sheet": "Loads", "cells": "C5:A1"},
            {"sheet": "Loads", "cells": "B0"},
            {"sheet": "Loads", "cells": "A1:ZZ99999"},
        ):
            text = await agent.run_tool("read_file", {"path": "data.xlsx", **params})
            self.assertTrue(text.startswith("error:"), text[:100])
        agent = self.agent("xlsx", b"not a zip")
        self.assertTrue(
            (await agent.run_tool("read_file", {"path": "x.xlsx"})).startswith("error:")
        )
        self.assertEqual(await self.agent("both", b"plain").read_file("a.txt"), "plain")

    async def test_drawing_callouts_stay_in_the_selected_region(self):
        agent = self.agent("pdf", drawing())
        full = await agent.read_file("plan.pdf")
        self.assertIn("OTHER 40 MW", full)
        crop = await agent.run_tool(
            "read_file", {"path": "plan.pdf", "page": 1, "box": [0, 100, 220, 190]}
        )
        self.assertIn("FEEDER 25 kW", crop)
        self.assertNotIn("OTHER", crop)
        self.assertIn("/app/plan.pdf", crop)
        self.assertIn("page 1/1", crop)
        self.assertIn(
            "No extractable text",
            await agent.read_file("plan.pdf", box=[200, 0, 250, 90]),
        )
        for params in ({"page": 2}, {"box": [50, 0, 0, 40]}, {"page": False}):
            result = await agent.run_tool("read_file", {"path": "plan.pdf", **params})
            self.assertTrue(result.startswith("error:"), result[:100])
