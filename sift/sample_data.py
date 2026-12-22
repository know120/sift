"""Generate a realistic cross-format sample workspace so users can test Sift immediately."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


def create_sample_workspace(target_dir: Path) -> Path:
    """Create sample docs, code, spreadsheets, slides, PDFs, and images in target_dir."""
    root = target_dir.resolve()
    (root / "finance").mkdir(parents=True, exist_ok=True)
    (root / "projects").mkdir(parents=True, exist_ok=True)
    (root / "notes").mkdir(parents=True, exist_ok=True)
    (root / "screenshots").mkdir(parents=True, exist_ok=True)

    # 1. Markdown meeting notes
    (root / "notes" / "q4_product_sync.md").write_text(
        """# Q4 Product Sync — October Meeting Notes

## Attendees
Priya, David, Elena, Marcus

## Key Decisions
- Ship cross-platform desktop search app (Windows and Linux) by late November.
- Keep offline hybrid search enabled by default so users never need an API key.
- Offer optional Gemini and OpenAI enhancement for cloud reranking and image captioning.

## Action Items
- [ ] Finalize SQLite FTS5 schema and chunking overlap parameters.
- [ ] Benchmark startup time on low-memory Linux laptops.
- [ ] Prepare customer beta onboarding guide and release checklist.
""",
        encoding="utf-8",
    )

    # 2. Travel itinerary text file
    (root / "notes" / "kyoto_spring_trip.txt").write_text(
        """Kyoto & Osaka Spring Trip Itinerary

Day 1: Arrive at Kansai International Airport, train to Kyoto Station. Check into hotel near Gion.
Day 2: Early morning walk through Fushimi Inari torii gates, Nishiki Market street food lunch.
Day 3: Arashiyama bamboo grove, Tenryu-ji garden, matcha tea ceremony in the afternoon.
Day 4: Shinkansen day trip to Nara deer park and Todai-ji temple.
Budget reminder: keep rail pass receipt and hotel booking confirmation PDF for reimbursement.
""",
        encoding="utf-8",
    )

    # 3. Python source file
    (root / "projects" / "jwt_auth_middleware.py").write_text(
        '''"""FastAPI authentication middleware using signed JWT access tokens."""

import time
import hmac
import hashlib
import base64
import json


def verify_bearer_token(token: str, secret: str) -> dict | None:
    """Validate an HS256 JWT token and reject expired sessions."""
    try:
        header_b64, payload_b64, sig_b64 = token.split(".")
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual = base64.urlsafe_b64decode(sig_b64 + "==")
        if not hmac.compare_digest(expected, actual):
            return None
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + "==").decode("utf-8"))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None
''',
        encoding="utf-8",
    )

    # 4. SQL schema / database migration
    (root / "projects" / "billing_schema.sql").write_text(
        """-- PostgreSQL schema for subscription billing and customer invoices
CREATE TABLE customers (
    id BIGSERIAL PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE invoices (
    id BIGSERIAL PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES customers(id),
    amount_cents INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    status TEXT NOT NULL CHECK (status IN ('draft', 'open', 'paid', 'void')),
    due_date DATE NOT NULL
);
""",
        encoding="utf-8",
    )

    # 5. CSV expense log
    (root / "finance" / "monthly_cloud_expenses.csv").write_text(
        """date,vendor,category,amount_usd,notes
2026-01-12,AWS,Infrastructure,412.50,Production EC2 and S3 backup buckets
2026-01-28,Cloudflare,Security,60.00,DNS and WAF pro plan
2026-02-05,GitHub,Developer Tools,84.00,Team seats and Actions minutes
2026-02-19,Linear,Productivity,48.00,Issue tracker workspace
2026-03-02,Figma,Design,45.00,Product mockups and design system
""",
        encoding="utf-8",
    )

    # 6. DOCX contract/proposal if python-docx is installed
    try:
        import docx

        d = docx.Document()
        d.core_properties.title = "Vendor Security Assessment Checklist"
        d.core_properties.author = "Elena Vance"
        d.add_heading("Vendor Security Assessment & NDA Overview", level=1)
        d.add_paragraph(
            "All third-party SaaS vendors processing customer data must complete annual SOC 2 Type II "
            "attestation, enforce multi-factor authentication, and sign the mutual non-disclosure agreement."
        )
        d.add_paragraph(
            "Data encryption requirements: TLS 1.3 in transit and AES-256 at rest with automated key rotation."
        )
        d.save(str(root / "finance" / "vendor_security_nda.docx"))
    except Exception:
        pass

    # 7. XLSX budget workbook if openpyxl is installed
    try:
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Q1 Budget Forecast"
        ws.append(["Department", "Planned USD", "Actual USD", "Variance"])
        ws.append(["Engineering", 42000, 39850, 2150])
        ws.append(["Marketing", 15000, 16200, -1200])
        ws.append(["Operations", 9500, 9100, 400])
        ws.append(["Customer Support", 11000, 10800, 200])
        wb.save(str(root / "finance" / "q1_budget_forecast.xlsx"))
    except Exception:
        pass

    # 8. PPTX pitch deck if python-pptx is installed
    try:
        from pptx import Presentation

        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = "Sift Desktop Search Architecture"
        slide.placeholders[1].text = (
            "Cross-platform Python engine for Windows and Linux\n"
            "Hybrid SQLite FTS5 + local embeddings + optional Gemini/OpenAI reranking\n"
            "Zero cloud lock-in with instant file preview and OS integration"
        )
        prs.save(str(root / "projects" / "sift_architecture_deck.pptx"))
    except Exception:
        pass

    # 9. Valid minimal PDF invoice generated without external PDF writer deps
    _write_simple_pdf(
        root / "finance" / "invoice_acme_2026_03.pdf",
        title="ACME Design Studio - Invoice #2026-0318",
        lines=[
            "ACME Design Studio",
            "Invoice Number: 2026-0318",
            "Date Issued: March 18, 2026",
            "Client: Northwind Software Labs",
            "Service: Brand Identity and Web UI Mockups",
            "Subtotal: $3,200.00",
            "Tax (GST 18%): $576.00",
            "Total Due: $3,776.00",
            "Payment Terms: Net 15 days via bank transfer.",
        ],
    )

    # 10. Visual screenshot (blue revenue chart)
    chart = Image.new("RGB", (1280, 720), (244, 247, 251))
    draw = ImageDraw.Draw(chart)
    draw.rectangle([0, 0, 1280, 72], fill=(24, 62, 108))
    draw.rectangle([80, 130, 1200, 640], fill=(255, 255, 255), outline=(212, 222, 235), width=2)
    bars = [180, 260, 230, 340, 410, 385, 450]
    for idx, bh in enumerate(bars):
        x0 = 170 + idx * 140
        draw.rectangle([x0, 580 - bh, x0 + 84, 580], fill=(38, 118, 195))
    draw.text((40, 26), "Q1 Revenue Analytics Dashboard", fill=(255, 255, 255))
    draw.text((120, 155), "Monthly Recurring Revenue (USD thousands)", fill=(35, 48, 68))
    chart.save(str(root / "screenshots" / "revenue_chart_screenshot.png"))

    # 11. Dark terminal mockup image
    term = Image.new("RGB", (1280, 720), (22, 26, 32))
    tdraw = ImageDraw.Draw(term)
    tdraw.rectangle([0, 0, 1280, 48], fill=(34, 40, 48))
    tdraw.ellipse([20, 16, 34, 30], fill=(230, 90, 80))
    tdraw.ellipse([44, 16, 58, 30], fill=(235, 185, 65))
    tdraw.ellipse([68, 16, 82, 30], fill=(75, 190, 105))
    tdraw.text((52, 92), "$ pytest tests/test_sift.py -v", fill=(102, 217, 178))
    tdraw.text((52, 130), "collected 14 items — 14 passed in 0.82s", fill=(220, 228, 236))
    term.save(str(root / "screenshots" / "dark_terminal_test_run.png"))

    # 12. Warm sunset landscape placeholder artwork
    sky = Image.new("RGB", (1200, 800), (235, 132, 62))
    sdraw = ImageDraw.Draw(sky)
    for y in range(800):
        r = min(255, int(235 - y * 0.12))
        g = max(40, int(145 - y * 0.11))
        b = min(140, int(62 + y * 0.06))
        sdraw.line([(0, y), (1200, y)], fill=(r, g, b))
    sdraw.ellipse([480, 240, 720, 480], fill=(250, 218, 112))
    sdraw.polygon([(0, 620), (280, 430), (560, 620)], fill=(64, 48, 52))
    sdraw.polygon([(380, 620), (760, 390), (1200, 640)], fill=(48, 36, 42))
    sdraw.rectangle([0, 620, 1200, 800], fill=(32, 24, 30))
    sky.save(str(root / "screenshots" / "orange_mountain_sunset.jpg"), quality=90)

    return root


def _write_simple_pdf(path: Path, title: str, lines: list[str]) -> None:
    """Write a valid single-page PDF with selectable text using only Python stdlib."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    stream_lines = ["BT", "/F1 14 Tf", "50 760 Td", f"({esc(title)}) Tj", "/F1 11 Tf", "0 -28 Td"]
    for line in lines:
        stream_lines.append(f"({esc(line)}) Tj")
        stream_lines.append("0 -18 Td")
    stream_lines.append("ET")
    content = "\n".join(stream_lines).encode("latin-1", errors="replace")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(bytes(buf))
