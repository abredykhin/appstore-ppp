"""End-to-end CLI tests for init, validate, plan, apply, and export-table."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

from appstore_ppp.asc_client import AscClient
from appstore_ppp.cli import main


class FullFakeAscRunner:
    """Fake asc CLI backend supporting both subscription and IAP commands."""

    def __init__(self) -> None:
        self.calls: List[List[str]] = []

    def __call__(self, args: List[str], expect_json: bool = True) -> Dict[str, Any]:
        self.calls.append(list(args))

        if args[:4] == ["subscriptions", "pricing", "price-points", "list"]:
            terr = args[args.index("--territory") + 1]
            if "--price" in args:
                return {"data": [{"id": "sub_pp_usa_599", "attributes": {"customerPrice": "5.99"}}]}
            if terr == "BRA":
                return {"data": [{"id": "sub_pp_bra_2490", "attributes": {"customerPrice": "24.9"}}]}
            if terr == "IND":
                return {"data": [{"id": "sub_pp_ind_299", "attributes": {"customerPrice": "299"}}]}

        if args[:4] == ["subscriptions", "pricing", "price-points", "equalizations"]:
            return {
                "data": [
                    {
                        "id": "sub_eq_bra",
                        "attributes": {"customerPrice": "34.9"},
                        "relationships": {"territory": {"data": {"id": "BRA"}}},
                    },
                    {
                        "id": "sub_eq_ind",
                        "attributes": {"customerPrice": "599"},
                        "relationships": {"territory": {"data": {"id": "IND"}}},
                    },
                ]
            }

        if args[:4] == ["subscriptions", "pricing", "prices", "list"]:
            return {
                "data": [
                    {
                        "id": "sp_bra",
                        "attributes": {"startDate": None},
                        "relationships": {
                            "territory": {"data": {"id": "BRA"}},
                            "subscriptionPricePoint": {"data": {"id": "sub_pp_bra_2490"}},
                        },
                    }
                ],
                "included": [
                    {
                        "type": "subscriptionPricePoints",
                        "id": "sub_pp_bra_2490",
                        "attributes": {"customerPrice": "24.9"},
                    }
                ],
            }

        if args[:4] == ["subscriptions", "pricing", "prices", "import"]:
            return {"total": 1, "created": 1, "failed": 0, "dryRun": "--dry-run" in args}

        if args[:4] == ["iap", "pricing", "price-points", "list"]:
            terr = args[args.index("--territory") + 1]
            if "--price" in args:
                return {"data": [{"id": "iap_pp_usa_1299", "attributes": {"customerPrice": "12.99"}}]}
            if terr == "BRA":
                return {"data": [{"id": "iap_pp_bra_4990", "attributes": {"customerPrice": "49.9"}}]}
            if terr == "IND":
                return {"data": [{"id": "iap_pp_ind_649", "attributes": {"customerPrice": "649"}}]}

        if args[:4] == ["iap", "pricing", "price-points", "equalizations"]:
            return {
                "data": [
                    {
                        "id": "iap_eq_bra",
                        "attributes": {"customerPrice": "74.9"},
                        "relationships": {"territory": {"data": {"id": "BRA"}}},
                    },
                    {
                        "id": "iap_eq_ind",
                        "attributes": {"customerPrice": "1299"},
                        "relationships": {"territory": {"data": {"id": "IND"}}},
                    },
                ]
            }

        if args[:4] == ["iap", "pricing", "schedules", "view"]:
            return {"data": {"id": "sched_1"}}

        if args[:4] == ["iap", "pricing", "schedules", "manual-prices"]:
            return {
                "prices": [
                    {"territory": "USA", "customerPrice": "12.99", "manual": True},
                    {"territory": "BRA", "customerPrice": "74.9", "manual": False},
                    {"territory": "IND", "customerPrice": "1299", "manual": False},
                ]
            }

        if args[:4] == ["iap", "pricing", "schedules", "create"]:
            return {"data": {"id": "sched_2"}}

        raise AssertionError(f"Unexpected asc command: {args}")


def _write_test_config(path: Path) -> None:
    cfg = {
        "schemaVersion": 1,
        "baseTerritory": "USA",
        "tiers": {
            "tier1": {"label": "Tier 1", "multiplier": 1.0, "mode": "apple_equalized"},
            "tier2": {
                "label": "Tier 2",
                "multiplier": 0.65,
                "mode": "manual_ppp",
                "territories": ["BRA"],
            },
            "tier3": {
                "label": "Tier 3",
                "multiplier": 0.50,
                "mode": "manual_ppp",
                "territories": ["IND"],
            },
        },
        "territories": {
            "BRA": {
                "name": "Brazil",
                "currency": "BRL",
                "tier": "tier2",
                "snapRules": [{"step": 5.0, "offset": -0.10, "maxDrift": 0.09}],
            },
            "IND": {
                "name": "India",
                "currency": "INR",
                "tier": "tier3",
                "snapRules": [{"step": 50.0, "offset": -1.0, "maxDrift": 0.09}],
            },
        },
        "products": [
            {
                "app": "example-app",
                "name": "Pro Annual",
                "kind": "subscription",
                "ascId": "6400000101",
                "productId": "com.example.app.pro.annual",
                "period": "ONE_YEAR",
                "basePrice": "5.99",
            },
            {
                "app": "example-app",
                "name": "Pro Lifetime",
                "kind": "iap",
                "ascId": "6400000201",
                "productId": "com.example.app.pro.lifetime",
                "basePrice": "12.99",
            },
        ],
    }
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


class TestCli(unittest.TestCase):
    def test_init_and_validate_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "pricing.json"
            out, err = io.StringIO(), io.StringIO()
            code = main(["init", "--output", str(cfg_path)], stdout=out, stderr=err)
            self.assertEqual(code, 0)
            self.assertTrue(cfg_path.exists())

            # Refuses to overwrite without --force
            out2, err2 = io.StringIO(), io.StringIO()
            code2 = main(["init", "--output", str(cfg_path)], stdout=out2, stderr=err2)
            self.assertEqual(code2, 2)
            self.assertIn("already exists", err2.getvalue())

            # Validates generated starter config cleanly
            out3, err3 = io.StringIO(), io.StringIO()
            code3 = main(["validate", "--config", str(cfg_path)], stdout=out3, stderr=err3)
            self.assertEqual(code3, 0)
            self.assertIn("manual_territories=20", out3.getvalue())

    def test_plan_text_markdown_and_json_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "pricing.json"
            _write_test_config(cfg_path)
            client = AscClient(runner=FullFakeAscRunner())

            out_txt, err = io.StringIO(), io.StringIO()
            self.assertEqual(
                main(["plan", "--config", str(cfg_path), "--workers", "1"], client=client, stdout=out_txt, stderr=err),
                0,
            )
            self.assertIn("Pro Annual", out_txt.getvalue())
            self.assertIn("Pro Lifetime", out_txt.getvalue())

            out_json = io.StringIO()
            self.assertEqual(
                main(
                    ["plan", "--config", str(cfg_path), "--format", "json", "--workers", "1"],
                    client=client,
                    stdout=out_json,
                    stderr=err,
                ),
                0,
            )
            parsed = json.loads(out_json.getvalue())
            self.assertEqual(len(parsed), 2)
            self.assertEqual(parsed[0]["rows"][0]["status"], "UNCHANGED")
            self.assertEqual(parsed[0]["rows"][1]["status"], "NEW")

    def test_apply_dry_run_and_live_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "pricing.json"
            _write_test_config(cfg_path)

            runner_dry = FullFakeAscRunner()
            out_dry, err_dry = io.StringIO(), io.StringIO()
            code_dry = main(
                ["apply", "--config", str(cfg_path), "--dry-run", "--workers", "1"],
                client=AscClient(runner=runner_dry),
                stdout=out_dry,
                stderr=err_dry,
            )
            self.assertEqual(code_dry, 0)
            self.assertIn("dry_run_ok", out_dry.getvalue())
            self.assertFalse(any(c[:4] == ["iap", "pricing", "schedules", "create"] for c in runner_dry.calls))

            runner_live = FullFakeAscRunner()
            out_live, err_live = io.StringIO(), io.StringIO()
            code_live = main(
                ["apply", "--config", str(cfg_path), "--workers", "1"],
                client=AscClient(runner=runner_live),
                stdout=out_live,
                stderr=err_live,
            )
            self.assertEqual(code_live, 0)
            self.assertIn("applied", out_live.getvalue())
            self.assertTrue(any(c[:4] == ["iap", "pricing", "schedules", "create"] for c in runner_live.calls))

    def test_export_table_to_stdout_and_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "pricing.json"
            md_path = Path(tmp) / "PRICING.md"
            _write_test_config(cfg_path)
            client = AscClient(runner=FullFakeAscRunner())

            out, err = io.StringIO(), io.StringIO()
            code = main(
                ["export-table", "--config", str(cfg_path), "--output", str(md_path), "--workers", "1"],
                client=client,
                stdout=out,
                stderr=err,
            )
            self.assertEqual(code, 0)
            text = md_path.read_text(encoding="utf-8")
            self.assertIn("| `USA` | Base Storefront |", text)
            self.assertIn("| `IND` | India |", text)

            # Also verify diff mode to stdout
            out_diff = io.StringIO()
            code2 = main(
                ["export-table", "--config", str(cfg_path), "--mode", "diff", "--workers", "1"],
                client=client,
                stdout=out_diff,
                stderr=err,
            )
            self.assertEqual(code2, 0)
            self.assertIn("com.example.app.pro.annual", out_diff.getvalue())


if __name__ == "__main__":
    unittest.main()
