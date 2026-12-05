"""Tests for taking Printbuddy's failure history over into "Report failed print"."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import select

from backend.app.models.custom_failure_report import CustomFailureReason, CustomFailureReport
from backend.app.models.print_log import PrintLogEntry
from backend.app.services import failure_reason_mapping as mapping
from backend.app.services.failure_history_import import run_failure_history_sync, sync_failure_history

# The print_error codes the reason mapping was written against: Printbuddy's
# former hand-written table, which the HMS catalog (hms_catalog.json) replaced.
KNOWN_PRINT_ERROR_CODES = (
    "0300_4000",
    "0300_4001",
    "0300_4002",
    "0300_4005",
    "0300_4006",
    "0300_4008",
    "0300_4009",
    "0300_400A",
    "0300_400B",
    "0300_400C",
    "0300_400D",
    "0300_400E",
    "0300_400F",
    "0300_4010",
    "0300_4011",
    "0300_4013",
    "0300_4014",
    "0300_4015",
    "0300_4016",
    "0300_401F",
    "0300_4020",
    "0300_4021",
    "0300_4042",
    "0300_4044",
    "0300_404B",
    "0300_404D",
    "0300_4050",
    "0300_4052",
    "0300_4057",
    "0300_4066",
    "0300_4067",
    "0300_4068",
    "0300_8000",
    "0300_8001",
    "0300_8002",
    "0300_8003",
    "0300_8004",
    "0300_8005",
    "0300_8006",
    "0300_8007",
    "0300_8008",
    "0300_8009",
    "0300_800A",
    "0300_800B",
    "0300_800C",
    "0300_800D",
    "0300_800E",
    "0300_800F",
    "0300_8010",
    "0300_8011",
    "0300_8013",
    "0300_8014",
    "0300_8015",
    "0300_8016",
    "0300_8017",
    "0300_8018",
    "0300_8019",
    "0300_801A",
    "0300_801B",
    "0300_801C",
    "0300_801D",
    "0300_801E",
    "0300_8021",
    "0300_8022",
    "0300_8028",
    "0300_8041",
    "0300_8042",
    "0300_8043",
    "0300_8044",
    "0300_8045",
    "0300_8046",
    "0300_8047",
    "0300_8048",
    "0300_8049",
    "0300_804A",
    "0300_804B",
    "0300_804E",
    "0300_804F",
    "0300_8050",
    "0300_8051",
    "0300_8053",
    "0300_8054",
    "0300_8055",
    "0300_8057",
    "0300_8058",
    "0300_8061",
    "0300_8062",
    "0300_8063",
    "0300_8064",
    "0300_8065",
    "0300_8071",
    "0300_807D",
    "0300_807E",
    "0300_807F",
    "0300_8080",
    "0300_8081",
    "0300_8082",
    "0300_C012",
    "0300_C056",
    "0300_C070",
    "0500_4001",
    "0500_4002",
    "0500_4003",
    "0500_4004",
    "0500_4005",
    "0500_4006",
    "0500_4007",
    "0500_4008",
    "0500_4009",
    "0500_400A",
    "0500_400B",
    "0500_400C",
    "0500_400D",
    "0500_400E",
    "0500_400F",
    "0500_4010",
    "0500_4011",
    "0500_4012",
    "0500_4013",
    "0500_4014",
    "0500_4015",
    "0500_4016",
    "0500_4017",
    "0500_4018",
    "0500_4019",
    "0500_401A",
    "0500_401B",
    "0500_401C",
    "0500_401D",
    "0500_401E",
    "0500_401F",
    "0500_4020",
    "0500_4021",
    "0500_4022",
    "0500_4023",
    "0500_4024",
    "0500_4025",
    "0500_4026",
    "0500_4027",
    "0500_4028",
    "0500_4029",
    "0500_402A",
    "0500_402B",
    "0500_402C",
    "0500_402D",
    "0500_402E",
    "0500_402F",
    "0500_4030",
    "0500_4031",
    "0500_4033",
    "0500_4034",
    "0500_4035",
    "0500_4037",
    "0500_4038",
    "0500_4039",
    "0500_403A",
    "0500_403B",
    "0500_403C",
    "0500_403D",
    "0500_403E",
    "0500_403F",
    "0500_4040",
    "0500_4041",
    "0500_4042",
    "0500_4043",
    "0500_4044",
    "0500_4045",
    "0500_4050",
    "0500_4052",
    "0500_4054",
    "0500_405D",
    "0500_4065",
    "0500_4070",
    "0500_4075",
    "0500_4076",
    "0500_4097",
    "0500_4098",
    "0500_4099",
    "0500_409A",
    "0500_409B",
    "0500_409D",
    "0500_409E",
    "0500_409F",
    "0500_40A0",
    "0500_40A1",
    "0500_40A3",
    "0500_40A4",
    "0500_40A5",
    "0500_8013",
    "0500_8036",
    "0500_803C",
    "0500_8040",
    "0500_8041",
    "0500_8048",
    "0500_8051",
    "0500_8053",
    "0500_8055",
    "0500_8056",
    "0500_8058",
    "0500_8059",
    "0500_805A",
    "0500_805B",
    "0500_805C",
    "0500_805E",
    "0500_8060",
    "0500_8061",
    "0500_8062",
    "0500_8063",
    "0500_8064",
    "0500_8066",
    "0500_8067",
    "0500_8068",
    "0500_8069",
    "0500_806A",
    "0500_806B",
    "0500_806C",
    "0500_806D",
    "0500_806E",
    "0500_806F",
    "0500_8071",
    "0500_8072",
    "0500_8073",
    "0500_8074",
    "0500_8077",
    "0500_8078",
    "0500_8079",
    "0500_807A",
    "0500_807B",
    "0500_807C",
    "0500_807D",
    "0500_807E",
    "0500_8080",
    "0500_8081",
    "0500_8082",
    "0500_8083",
    "0500_8084",
    "0500_8085",
    "0500_8086",
    "0500_8087",
    "0500_8088",
    "0500_8089",
    "0500_808A",
    "0500_808B",
    "0500_808C",
    "0500_808D",
    "0500_808E",
    "0500_808F",
    "0500_8090",
    "0500_8091",
    "0500_8092",
    "0500_8093",
    "0500_80A0",
    "0500_C010",
    "0500_C032",
    "0500_C036",
    "0500_C07F",
    "0501_4017",
    "0501_4018",
    "0501_4019",
    "0501_401A",
    "0501_401B",
    "0501_401C",
    "0501_401D",
    "0501_401E",
    "0501_401F",
    "0501_4020",
    "0501_4021",
    "0501_4022",
    "0501_4023",
    "0501_4024",
    "0501_4025",
    "0501_4026",
    "0501_4027",
    "0501_4028",
    "0501_4029",
    "0501_4031",
    "0501_4032",
    "0501_4033",
    "0501_4034",
    "0501_4035",
    "0501_4038",
    "0501_4039",
    "0501_4098",
    "0501_409D",
    "0501_40A3",
    "0502_4001",
    "0502_4002",
    "0502_4003",
    "0502_4004",
    "0502_4005",
    "0502_4006",
    "0502_400D",
    "0502_400E",
    "0502_4013",
    "0502_4098",
    "0502_409D",
    "0502_40A3",
    "0502_C00F",
    "0502_C010",
    "0502_C011",
    "0502_C012",
    "0502_C014",
    "0502_C024",
    "0503_4098",
    "0503_409D",
    "0503_40A3",
    "0580_4096",
    "0580_409C",
    "0580_40A2",
    "0581_4096",
    "0581_409C",
    "0581_40A2",
    "0582_4096",
    "0582_409C",
    "0582_40A2",
    "0583_4096",
    "0583_409C",
    "0583_40A2",
    "0584_4096",
    "0584_409C",
    "0584_40A2",
    "0585_4096",
    "0585_409C",
    "0585_40A2",
    "0586_4096",
    "0586_409C",
    "0586_40A2",
    "0587_4096",
    "0587_409C",
    "0587_40A2",
    "05FE_8053",
    "05FE_8069",
    "05FE_806A",
    "05FE_8080",
    "05FE_8081",
    "05FF_8053",
    "05FF_8069",
    "05FF_806A",
    "05FF_8080",
    "05FF_8081",
    "0700_4001",
    "0700_4025",
    "0700_8001",
    "0700_8002",
    "0700_8003",
    "0700_8004",
    "0700_8005",
    "0700_8006",
    "0700_8007",
    "0700_800A",
    "0700_8010",
    "0700_8011",
    "0700_8012",
    "0700_8013",
    "0700_8016",
    "0700_8017",
    "0700_8021",
    "0700_8023",
    "0700_C069",
    "0700_C06A",
    "0700_C06B",
    "0700_C06C",
    "0700_C06D",
    "0700_C06E",
    "0701_4001",
    "0701_4025",
    "0701_8001",
    "0701_8002",
    "0701_8003",
    "0701_8004",
    "0701_8005",
    "0701_8006",
    "0701_8007",
    "0701_800A",
    "0701_8010",
    "0701_8011",
    "0701_8012",
    "0701_8013",
    "0701_8016",
    "0701_8017",
    "0701_8021",
    "0701_8023",
    "0701_C069",
    "0701_C06A",
    "0701_C06B",
    "0701_C06C",
    "0701_C06D",
    "0701_C06E",
    "0702_4001",
    "0702_4025",
    "0702_8001",
    "0702_8002",
    "0702_8003",
    "0702_8004",
    "0702_8005",
    "0702_8006",
    "0702_8007",
    "0702_800A",
    "0702_8010",
    "0702_8011",
    "0702_8012",
    "0702_8013",
    "0702_8016",
    "0702_8017",
    "0702_8021",
    "0702_8023",
    "0702_C069",
    "0702_C06A",
    "0702_C06B",
    "0702_C06C",
    "0702_C06D",
    "0702_C06E",
    "0703_4001",
    "0703_4025",
    "0703_8001",
    "0703_8002",
    "0703_8003",
    "0703_8004",
    "0703_8005",
    "0703_8006",
    "0703_8007",
    "0703_800A",
    "0703_8010",
    "0703_8011",
    "0703_8012",
    "0703_8013",
    "0703_8016",
    "0703_8017",
    "0703_8021",
    "0703_8023",
    "0703_C069",
    "0703_C06A",
    "0703_C06B",
    "0703_C06C",
    "0703_C06D",
    "0703_C06E",
    "0704_4025",
    "0704_8003",
    "0704_8004",
    "0704_8005",
    "0704_8006",
    "0704_8007",
    "0704_800A",
    "0704_8010",
    "0704_8011",
    "0704_8012",
    "0704_8013",
    "0704_8016",
    "0704_8021",
    "0704_8023",
    "0705_4025",
    "0705_8003",
    "0705_8004",
    "0705_8005",
    "0705_8006",
    "0705_8007",
    "0705_800A",
    "0705_8010",
    "0705_8011",
    "0705_8012",
    "0705_8013",
    "0705_8016",
    "0705_8021",
    "0705_8023",
    "0706_4025",
    "0706_8003",
    "0706_8004",
    "0706_8005",
    "0706_8006",
    "0706_8007",
    "0706_800A",
    "0706_8010",
    "0706_8011",
    "0706_8012",
    "0706_8013",
    "0706_8016",
    "0706_8021",
    "0706_8023",
    "0707_4025",
    "0707_8003",
    "0707_8004",
    "0707_8005",
    "0707_8006",
    "0707_8007",
    "0707_800A",
    "0707_8010",
    "0707_8011",
    "0707_8012",
    "0707_8013",
    "0707_8016",
    "0707_8021",
    "0707_8023",
    "07FE_8001",
    "07FE_8002",
    "07FE_8003",
    "07FE_8004",
    "07FE_8005",
    "07FE_8006",
    "07FE_8007",
    "07FE_8010",
    "07FE_8011",
    "07FE_8012",
    "07FE_8013",
    "07FE_8020",
    "07FE_8021",
    "07FE_8024",
    "07FE_8025",
    "07FE_8030",
    "07FE_C003",
    "07FE_C006",
    "07FE_C008",
    "07FE_C009",
    "07FE_C00A",
    "07FE_C010",
    "07FE_C011",
    "07FE_C012",
    "07FF_4001",
    "07FF_8001",
    "07FF_8002",
    "07FF_8003",
    "07FF_8004",
    "07FF_8005",
    "07FF_8006",
    "07FF_8007",
    "07FF_8010",
    "07FF_8011",
    "07FF_8012",
    "07FF_8013",
    "07FF_8020",
    "07FF_8021",
    "07FF_8024",
    "07FF_8025",
    "07FF_8030",
    "07FF_C003",
    "07FF_C006",
    "07FF_C008",
    "07FF_C009",
    "07FF_C00A",
    "07FF_C010",
    "07FF_C011",
    "07FF_C012",
    "0C00_4020",
    "0C00_4021",
    "0C00_4022",
    "0C00_4024",
    "0C00_4025",
    "0C00_4026",
    "0C00_4027",
    "0C00_4029",
    "0C00_402A",
    "0C00_402C",
    "0C00_402D",
    "0C00_403D",
    "0C00_403E",
    "0C00_4041",
    "0C00_8001",
    "0C00_8005",
    "0C00_8009",
    "0C00_800B",
    "0C00_8015",
    "0C00_8016",
    "0C00_8017",
    "0C00_8018",
    "0C00_8033",
    "0C00_8034",
    "0C00_803F",
    "0C00_8040",
    "0C00_8042",
    "0C00_8043",
    "0C00_C003",
    "0C00_C004",
    "0C00_C006",
    "1000_C001",
    "1000_C002",
    "1000_C003",
    "1001_4001",
    "1001_4002",
    "1001_8003",
    "1001_8004",
    "1200_4001",
    "1200_8001",
    "1200_8002",
    "1200_8003",
    "1200_8004",
    "1200_8005",
    "1200_8006",
    "1200_8007",
    "1200_8010",
    "1200_8011",
    "1200_8012",
    "1200_8013",
    "1200_8014",
    "1200_8015",
    "1200_8016",
    "1201_4001",
    "1201_8001",
    "1201_8002",
    "1201_8003",
    "1201_8004",
    "1201_8005",
    "1201_8006",
    "1201_8007",
    "1201_8010",
    "1201_8011",
    "1201_8012",
    "1201_8013",
    "1201_8014",
    "1201_8015",
    "1201_8016",
    "1202_4001",
    "1202_8001",
    "1202_8002",
    "1202_8003",
    "1202_8004",
    "1202_8005",
    "1202_8006",
    "1202_8007",
    "1202_8010",
    "1202_8011",
    "1202_8012",
    "1202_8013",
    "1202_8014",
    "1202_8015",
    "1202_8016",
    "1203_4001",
    "1203_8001",
    "1203_8002",
    "1203_8003",
    "1203_8004",
    "1203_8005",
    "1203_8006",
    "1203_8007",
    "1203_8010",
    "1203_8011",
    "1203_8012",
    "1203_8013",
    "1203_8014",
    "1203_8015",
    "1203_8016",
    "12FF_4001",
    "12FF_8001",
    "12FF_8002",
    "12FF_8003",
    "12FF_8004",
    "12FF_8005",
    "12FF_8006",
    "12FF_8007",
    "12FF_8010",
    "12FF_8011",
    "12FF_8012",
    "12FF_8013",
    "12FF_C003",
    "12FF_C006",
    "1800_4025",
    "1800_8003",
    "1800_8004",
    "1800_8005",
    "1800_8006",
    "1800_8007",
    "1800_800A",
    "1800_8010",
    "1800_8011",
    "1800_8012",
    "1800_8013",
    "1800_8016",
    "1800_8017",
    "1800_8021",
    "1800_8023",
    "1800_C069",
    "1800_C06A",
    "1800_C06B",
    "1800_C06C",
    "1800_C06D",
    "1800_C06E",
    "1801_4025",
    "1801_8003",
    "1801_8004",
    "1801_8005",
    "1801_8006",
    "1801_8007",
    "1801_800A",
    "1801_8010",
    "1801_8011",
    "1801_8012",
    "1801_8013",
    "1801_8016",
    "1801_8017",
    "1801_8021",
    "1801_8023",
    "1801_C069",
    "1801_C06A",
    "1801_C06B",
    "1801_C06C",
    "1801_C06D",
    "1801_C06E",
    "1802_4025",
    "1802_8003",
    "1802_8004",
    "1802_8005",
    "1802_8006",
    "1802_8007",
    "1802_800A",
    "1802_8010",
    "1802_8011",
    "1802_8012",
    "1802_8013",
    "1802_8016",
    "1802_8017",
    "1802_8021",
    "1802_8023",
    "1802_C069",
    "1802_C06A",
    "1802_C06B",
    "1802_C06C",
    "1802_C06D",
    "1802_C06E",
    "1803_4025",
    "1803_8003",
    "1803_8004",
    "1803_8005",
    "1803_8006",
    "1803_8007",
    "1803_800A",
    "1803_8010",
    "1803_8011",
    "1803_8012",
    "1803_8013",
    "1803_8016",
    "1803_8017",
    "1803_8021",
    "1803_8023",
    "1803_C069",
    "1803_C06A",
    "1803_C06B",
    "1803_C06C",
    "1803_C06D",
    "1803_C06E",
    "1804_4025",
    "1804_8003",
    "1804_8004",
    "1804_8005",
    "1804_8006",
    "1804_8007",
    "1804_800A",
    "1804_8010",
    "1804_8011",
    "1804_8012",
    "1804_8013",
    "1804_8016",
    "1804_8021",
    "1804_8023",
    "1804_C069",
    "1804_C06A",
    "1804_C06B",
    "1804_C06C",
    "1804_C06D",
    "1804_C06E",
    "1805_4025",
    "1805_8003",
    "1805_8004",
    "1805_8005",
    "1805_8006",
    "1805_8007",
    "1805_800A",
    "1805_8010",
    "1805_8011",
    "1805_8012",
    "1805_8013",
    "1805_8016",
    "1805_8021",
    "1805_8023",
    "1805_C069",
    "1805_C06A",
    "1805_C06B",
    "1805_C06C",
    "1805_C06D",
    "1805_C06E",
    "1806_4025",
    "1806_8003",
    "1806_8004",
    "1806_8005",
    "1806_8006",
    "1806_8007",
    "1806_800A",
    "1806_8010",
    "1806_8011",
    "1806_8012",
    "1806_8013",
    "1806_8016",
    "1806_8021",
    "1806_8023",
    "1806_C069",
    "1806_C06A",
    "1806_C06B",
    "1806_C06C",
    "1806_C06D",
    "1806_C06E",
    "1807_4025",
    "1807_8003",
    "1807_8004",
    "1807_8005",
    "1807_8006",
    "1807_8007",
    "1807_800A",
    "1807_8010",
    "1807_8011",
    "1807_8012",
    "1807_8013",
    "1807_8016",
    "1807_8021",
    "1807_8023",
    "1807_C069",
    "1807_C06A",
    "1807_C06B",
    "1807_C06C",
    "1807_C06D",
    "1807_C06E",
    "18FE_8001",
    "18FE_8002",
    "18FE_8003",
    "18FE_8004",
    "18FE_8005",
    "18FE_8006",
    "18FE_8007",
    "18FE_8011",
    "18FE_8012",
    "18FE_8013",
    "18FE_8020",
    "18FE_8021",
    "18FE_8024",
    "18FE_C003",
    "18FE_C006",
    "18FE_C008",
    "18FE_C009",
    "18FE_C00A",
    "18FF_8001",
    "18FF_8002",
    "18FF_8003",
    "18FF_8004",
    "18FF_8005",
    "18FF_8006",
    "18FF_8007",
    "18FF_8011",
    "18FF_8012",
    "18FF_8013",
    "18FF_8020",
    "18FF_8021",
    "18FF_8024",
    "18FF_C003",
    "18FF_C006",
    "18FF_C008",
    "18FF_C009",
    "18FF_C00A",
)

API = "/api/v1/custom-failure-reports"


@pytest.fixture(autouse=True)
async def _seed_default_reasons(db_session):
    """The app seeds the default reasons at startup (init_db), which the test client skips."""
    from backend.app.services.custom_failure_reasons import ensure_default_reasons

    await ensure_default_reasons(db_session)


START = datetime(2026, 10, 5, 8, 0)


class _SyncingClient:
    """Runs the history sync before every GET, as startup / a finished print / an archive edit would."""

    def __init__(self, client, db):
        self._client = client
        self._db = db

    async def get(self, *args, **kwargs):
        await sync_failure_history(self._db)
        return await self._client.get(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


@pytest.fixture
def async_client(async_client, db_session):
    return _SyncingClient(async_client, db_session)


def _printer_status(state: str = "IDLE", hms: list[tuple[int, str]] | None = None):
    errors = [SimpleNamespace(attr=module << 16, code=code) for module, code in (hms or [])]
    return patch(
        "backend.app.api.routes.custom_failure_reports.printer_manager.get_status",
        return_value=SimpleNamespace(state=state, hms_errors=errors),
    )


async def _failed(archive_factory, printer_id: int, hours: int, **kwargs):
    defaults = {
        "status": "failed",
        "started_at": START + timedelta(hours=hours),
        "completed_at": START + timedelta(hours=hours, minutes=30),
    }
    defaults.update(kwargs)
    return await archive_factory(printer_id, **defaults)


async def _stats(client, **params) -> dict:
    response = await client.get(f"{API}/stats", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _counts(stats: dict) -> dict:
    return {r["reason"]: r["count"] for r in stats["reasons"] if r["count"]}


class TestMapping:
    def test_manual_labels_in_every_language(self):
        assert mapping.reason_for_text("Verstopfte Düse") == mapping.R01_CLOGGED_NOZZLE
        assert mapping.reason_for_text("Défaut d'adhésion") == mapping.R02_WARPING
        assert mapping.reason_for_text("拉丝") == mapping.R10_POOR_QUALITY  # zh-CN "stringing"
        assert mapping.reason_for_text("拉丝 / 脱落") == mapping.R12_SPAGHETTI  # zh-CN "spaghetti / detached"
        assert mapping.reason_for_text("  stromausfall ") == mapping.R07_EXTERNAL
        assert mapping.reason_for_text("Sonstiges") == mapping.R11_OTHER

    def test_cancel_and_stale_are_not_failure_causes(self):
        assert mapping.reason_for_text("User cancelled") == mapping.SKIP
        assert mapping.reason_for_text("Vom Benutzer abgebrochen") == mapping.SKIP
        assert mapping.reason_for_text("Stale - print likely cancelled or failed without status update") == mapping.SKIP

    def test_unknown_or_empty_text(self):
        assert mapping.reason_for_text("Katze auf dem Drucker") is None
        assert mapping.reason_for_text(None) is None
        assert mapping.reason_for_text("  ") is None

    def test_every_known_hms_code_has_a_decision(self):
        undecided = [code for code in KNOWN_PRINT_ERROR_CODES if mapping.reason_for_hms(code) is None]
        assert undecided == []

    def test_hms_unit_variants_share_a_rule(self):
        assert mapping.reason_for_hms("0703_8011") == mapping.R05_RUN_OUT  # AMS D runs out
        assert mapping.reason_for_hms("1805_800A") == mapping.R13_FEEDING  # AMS-HT F PTFE tube
        assert mapping.reason_for_hms("07FF_8010") == mapping.R08_TANGLED  # external spool stuck
        assert mapping.reason_for_hms("0300_8001") == mapping.SKIP  # paused by the user
        assert mapping.reason_for_hms("nonsense") is None

    def test_severe_code_wins_over_info(self):
        reason, code = mapping.reason_for_hms_list(["0C00_C004", "0300_4006"])
        assert (reason, code) == (mapping.R01_CLOGGED_NOZZLE, "0300_4006")
        assert mapping.reason_for_hms_list(["0300_8001"]) == (None, None)

    def test_codes_in_queue_error_message(self):
        text = "[0300_4006] The nozzle is clogged.; [0700_8010]"
        assert mapping.hms_codes_in_text(text) == ["0300_4006", "0700_8010"]


class TestHistoryImport:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_imports_failed_runs_and_never_touches_printbuddy_data(
        self, async_client, printer_factory, archive_factory, db_session
    ):
        printer = await printer_factory(name="P1S Links")
        await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")  # automatic text
        await _failed(archive_factory, printer.id, 2, failure_reason="Fadenziehen")  # picked in Edit Archive
        await _failed(archive_factory, printer.id, 3, status="aborted", failure_reason="User cancelled")
        await _failed(archive_factory, printer.id, 4)  # failed, no reason
        await _failed(archive_factory, printer.id, 5, failure_reason="Mein eigener Text")
        await _failed(archive_factory, printer.id, 6, status="completed")
        await _failed(archive_factory, printer.id, 7, status="cancelled", failure_reason="User cancelled")
        before = [
            (e.id, e.status, e.failure_reason) for e in (await db_session.execute(select(PrintLogEntry))).scalars()
        ]

        stats = await _stats(async_client)
        assert stats["total"] == 4
        assert stats["automatic_total"] == 2
        assert _counts(stats) == {"fail_reason_01": 1, "fail_reason_10": 1, "unassigned": 2}

        reports = {r["original_reason"]: r for r in (await async_client.get(f"{API}/")).json()}
        assert reports["Clogged nozzle"]["source"] == "auto"
        assert reports["Fadenziehen"]["source"] == "imported"
        assert reports["Mein eigener Text"]["custom_failure_reason"] == "unassigned"
        assert reports[None]["source"] == "auto"
        assert reports["Clogged nozzle"]["print_name"] == "Test Print"  # snapshot from log + archive
        assert reports["Clogged nozzle"]["print_time_seconds"] == 3600

        # Running again creates nothing new; Printbuddy's log is unchanged.
        assert (await _stats(async_client))["total"] == 4
        db_session.expire_all()
        after = [
            (e.id, e.status, e.failure_reason) for e in (await db_session.execute(select(PrintLogEntry))).scalars()
        ]
        assert after == before

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_person_report_wins_and_remembers_printbuddy_text(
        self, async_client, printer_factory, archive_factory
    ):
        printer = await printer_factory(name="X1C")
        archive = await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        response = await async_client.post(
            f"{API}/",
            json={"printer_id": printer.id, "archive_id": archive.id, "custom_failure_reason": "fail_reason_03"},
        )
        assert response.status_code == 200

        stats = await _stats(async_client)
        assert _counts(stats) == {"fail_reason_03": 1}
        report = (await async_client.get(f"{API}/")).json()[0]
        assert report["source"] == "manual"
        assert report["original_reason"] == "Clogged nozzle"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_follows_later_edit_archive_changes(self, async_client, printer_factory, archive_factory, db_session):
        printer = await printer_factory(name="A1")
        await _failed(archive_factory, printer.id, 1)
        assert _counts(await _stats(async_client)) == {"unassigned": 1}

        entry = (await db_session.execute(select(PrintLogEntry))).scalar_one()
        entry.failure_reason = "Verformung"
        await db_session.commit()
        assert _counts(await _stats(async_client)) == {"fail_reason_02": 1}
        assert (await async_client.get(f"{API}/")).json()[0]["source"] == "imported"

        entry.failure_reason = "Vom Benutzer abgebrochen"
        await db_session.commit()
        assert (await _stats(async_client))["total"] == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_corrected_report_is_not_overwritten(
        self, async_client, printer_factory, archive_factory, db_session
    ):
        printer = await printer_factory(name="A1 mini")
        await _failed(archive_factory, printer.id, 1, failure_reason="Layer shift")
        report = (await async_client.get(f"{API}/")).json()[0]
        response = await async_client.patch(f"{API}/{report['id']}", json={"custom_failure_reason": "fail_reason_07"})
        assert response.json()["source"] == "manual"

        entry = (await db_session.execute(select(PrintLogEntry))).scalar_one()
        entry.failure_reason = "Clogged nozzle"
        await db_session.commit()
        report = (await async_client.get(f"{API}/")).json()[0]
        assert report["custom_failure_reason"] == "fail_reason_07"
        assert report["original_reason"] == "Clogged nozzle"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_withdrawn_import_stays_away_until_reported_again(
        self, async_client, printer_factory, archive_factory
    ):
        printer = await printer_factory(name="P1P")
        archive = await _failed(archive_factory, printer.id, 1, failure_reason="Filament runout")
        report = (await async_client.get(f"{API}/")).json()[0]
        assert (await async_client.delete(f"{API}/{report['id']}")).status_code == 200
        assert (await _stats(async_client))["total"] == 0
        assert (await _stats(async_client))["total"] == 0  # the sync doesn't bring it back

        with _printer_status():
            target = (await async_client.get(f"{API}/printers/{printer.id}/target")).json()
        assert target["existing_report"] is None
        response = await async_client.post(
            f"{API}/",
            json={"printer_id": printer.id, "archive_id": archive.id, "custom_failure_reason": "fail_reason_05"},
        )
        assert response.json()["id"] == report["id"]  # the marker is reused, no duplicate
        assert _counts(await _stats(async_client)) == {"fail_reason_05": 1}

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_source_filter(self, async_client, printer_factory, archive_factory):
        printer = await printer_factory(name="Filter")
        await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        await _failed(archive_factory, printer.id, 2, failure_reason="Warping")
        manual = await archive_factory(printer.id, started_at=START + timedelta(hours=3))
        await async_client.post(
            f"{API}/",
            json={"printer_id": printer.id, "archive_id": manual.id, "custom_failure_reason": "fail_reason_09"},
        )

        assert _counts(await _stats(async_client, source="automatic")) == {"fail_reason_01": 1}
        assert _counts(await _stats(async_client, source="person")) == {"fail_reason_02": 1, "fail_reason_09": 1}
        listed = (await async_client.get(f"{API}/", params={"source": "automatic"})).json()
        assert [r["original_reason"] for r in listed] == ["Clogged nozzle"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_hms_code_from_queue_item(self, async_client, printer_factory, archive_factory, db_session):
        from backend.app.models.print_queue import PrintQueueItem

        printer = await printer_factory(name="H2D")
        archive = await _failed(archive_factory, printer.id, 1)
        db_session.add(
            PrintQueueItem(
                printer_id=printer.id,
                archive_id=archive.id,
                status="failed",
                completed_at=archive.completed_at,
                error_message="[0700_8010] The AMS assist motor is overloaded.",
            )
        )
        await db_session.commit()

        report = (await async_client.get(f"{API}/")).json()[0]
        assert report["custom_failure_reason"] == "fail_reason_08"
        assert report["hms_code"] == "0700_8010"
        assert "assist motor" in report["hms_description"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_stale_log_link_is_not_reused(self, async_client, printer_factory, archive_factory, db_session):
        printer = await printer_factory(name="Reuse")
        archive = await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        entry = (await db_session.execute(select(PrintLogEntry))).scalar_one()
        # An old report still points at this id, but belongs to a different run (log was cleared).
        db_session.add(
            CustomFailureReport(
                custom_failure_reason="fail_reason_04",
                source="manual",
                print_log_entry_id=entry.id,
                print_started_at=archive.started_at - timedelta(days=30),
            )
        )
        await db_session.commit()

        assert _counts(await _stats(async_client)) == {"fail_reason_01": 1, "fail_reason_04": 1}


class TestSuggestion:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_pop_up_suggests_reason_from_live_hms_error(self, async_client, printer_factory, archive_factory):
        printer = await printer_factory(name="P1S Rechts")
        await archive_factory(printer.id, status="printing", started_at=START)

        with _printer_status("PAUSE", hms=[(0x0300, "0x8001"), (0x0300, "0x4006")]):
            target = (await async_client.get(f"{API}/printers/{printer.id}/target")).json()
        assert target["suggestion"]["reason"] == "fail_reason_01"
        assert target["suggestion"]["hms_code"] == "0300_4006"

        with _printer_status("PAUSE", hms=[(0x0300, "0x8001")]):  # only "paused by user"
            target = (await async_client.get(f"{API}/printers/{printer.id}/target")).json()
        assert target["suggestion"] is None


class TestNewDefaults:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_upgrade_puts_new_defaults_before_other(self, async_client, db_session):
        # Simulate an installation from before: 11 defaults, a custom reason after "Other".
        await async_client.get(f"{API}/reasons/")
        for code in ("fail_reason_12", "fail_reason_13", "fail_reason_14"):
            reason = (
                await db_session.execute(select(CustomFailureReason).where(CustomFailureReason.code == code))
            ).scalar_one()
            await db_session.delete(reason)
        await db_session.commit()
        reasons = (await db_session.execute(select(CustomFailureReason))).scalars().all()
        for index, reason in enumerate(sorted(reasons, key=lambda r: r.code), start=1):
            reason.sort_order = index
        db_session.add(CustomFailureReason(code="custom_abc", title="Eigener", is_system=False, sort_order=12))
        await db_session.commit()

        # Restart: init_db seeds the missing defaults.
        from backend.app.services.custom_failure_reasons import ensure_default_reasons

        await ensure_default_reasons(db_session)
        codes = [r["code"] for r in (await async_client.get(f"{API}/reasons/")).json()]
        assert codes[-5:] == ["fail_reason_12", "fail_reason_13", "fail_reason_14", "fail_reason_11", "custom_abc"]


class TestStoppedAtProgress:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_progress_recorded_at_print_end_reaches_imported_report(
        self, async_client, printer_factory, archive_factory, db_session
    ):
        from backend.app.services.failure_progress import record_run_progress

        printer = await printer_factory(name="P1S Links")
        archive = await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        old = await _failed(archive_factory, printer.id, 2)  # ended before this feature existed
        with patch("backend.app.services.printer_manager.printer_manager.get_status", return_value=None):
            # Bambu sends the last valid progress before the firmware resets it.
            await record_run_progress(db_session, printer.id, archive.id, {"status": "failed", "last_progress": 37})
            # Completed prints are not recorded.
            await record_run_progress(db_session, printer.id, old.id, {"status": "completed", "progress": 100})

        reports = {r["archive_id"]: r for r in (await async_client.get(f"{API}/")).json()}
        assert reports[archive.id]["progress_percent"] == 37.0
        assert reports[old.id]["progress_percent"] is None  # unknown -> shown as "–"

    def test_klipper_progress_and_live_fallback(self):
        from backend.app.services.failure_progress import progress_from_completion

        assert progress_from_completion({"progress": 62.46})[0] == 62.5
        live = SimpleNamespace(progress=12, layer_num=30, total_layers=200)
        assert progress_from_completion({"last_progress": 0}, live) == (12.0, 30, 200)
        assert progress_from_completion({"progress": "nonsense"})[0] is None

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_manual_report_progress(self, async_client, printer_factory, archive_factory):
        printer = await printer_factory(name="X1C")
        finished = await archive_factory(printer.id, status="completed", started_at=START)
        response = await async_client.post(
            f"{API}/",
            json={"printer_id": printer.id, "archive_id": finished.id, "custom_failure_reason": "fail_reason_10"},
        )
        assert response.json()["progress_percent"] == 100.0  # ran to the end, but looks bad

        running = await archive_factory(printer.id, status="printing", started_at=START + timedelta(hours=5))
        with patch(
            "backend.app.api.routes.custom_failure_reports.printer_manager.get_status",
            return_value=SimpleNamespace(state="RUNNING", progress=48, hms_errors=[]),
        ):
            response = await async_client.post(
                f"{API}/",
                json={"printer_id": printer.id, "archive_id": running.id, "custom_failure_reason": "fail_reason_12"},
            )
        assert response.json()["progress_percent"] == 48.0


class TestPrinterFilter:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_statistics_and_list_for_one_printer(self, async_client, printer_factory, archive_factory):
        left = await printer_factory(name="P1S Links")
        right = await printer_factory(name="P1S Rechts")
        await _failed(archive_factory, left.id, 1, failure_reason="Clogged nozzle")
        await _failed(archive_factory, left.id, 2, failure_reason="Warping")
        await _failed(archive_factory, right.id, 3, failure_reason="Clogged nozzle")

        assert _counts(await _stats(async_client)) == {"fail_reason_01": 2, "fail_reason_02": 1}
        stats = await _stats(async_client, printer_id=left.id)
        assert _counts(stats) == {"fail_reason_01": 1, "fail_reason_02": 1}
        assert stats["automatic_total"] == 1  # follows the printer filter too
        listed = (await async_client.get(f"{API}/", params={"printer_id": right.id})).json()
        assert [r["printer_name"] for r in listed] == ["P1S Rechts"]


class TestSyncTriggers:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_reads_do_not_import(self, async_client, printer_factory, archive_factory):
        printer = await printer_factory(name="Read only")
        await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        # Bypass the syncing wrapper: a plain read must not write anything.
        response = await async_client._client.get(f"{API}/stats")
        assert response.json()["total"] == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_editing_the_archive_reason_schedules_a_sync(self, async_client, printer_factory, archive_factory):
        printer = await printer_factory(name="Edit")
        archive = await _failed(archive_factory, printer.id, 1)
        with patch("backend.app.services.failure_history_import.schedule_failure_history_sync") as schedule:
            response = await async_client.patch(f"/api/v1/archives/{archive.id}", json={"failure_reason": "Warping"})
        assert response.status_code == 200, response.text
        schedule.assert_called_once_with("archive edited", archive.id)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_background_sync_never_raises(self):
        with patch(
            "backend.app.services.failure_history_import.sync_failure_history", side_effect=RuntimeError("boom")
        ):
            await run_failure_history_sync("test")  # logged, not raised

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_one_report_per_log_entry_is_enforced_by_the_database(
        self, async_client, printer_factory, archive_factory, db_session
    ):
        from sqlalchemy.exc import IntegrityError

        printer = await printer_factory(name="Unique")
        await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        await sync_failure_history(db_session)
        entry = (await db_session.execute(select(PrintLogEntry))).scalar_one()
        db_session.add(CustomFailureReport(custom_failure_reason="fail_reason_01", print_log_entry_id=entry.id))
        with pytest.raises(IntegrityError):
            await db_session.commit()
        await db_session.rollback()


class TestIncrementalSync:
    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_sync_for_one_archive_only_touches_that_archive(self, printer_factory, archive_factory, db_session):
        printer = await printer_factory(name="Scope")
        first = await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        second = await _failed(archive_factory, printer.id, 2)

        counts = await sync_failure_history(db_session, [first.id])
        assert counts["created"] == 1
        reports = (await db_session.execute(select(CustomFailureReport))).scalars().all()
        assert [r.archive_id for r in reports] == [first.id]

        # The same archive again: nothing new. The full sync (startup) picks up the rest.
        assert (await sync_failure_history(db_session, [first.id]))["created"] == 0
        assert (await sync_failure_history(db_session))["created"] == 1
        assert (await sync_failure_history(db_session, []))["created"] == 0
        archives = {r.archive_id for r in (await db_session.execute(select(CustomFailureReport))).scalars()}
        assert archives == {first.id, second.id}

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_scoped_sync_links_a_person_report_and_follows_edits(
        self, async_client, printer_factory, archive_factory, db_session
    ):
        printer = await printer_factory(name="Scope edit")
        archive = await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        other = await _failed(archive_factory, printer.id, 2, failure_reason="Layer shift")
        archive_id, other_id = archive.id, other.id
        response = await async_client.post(
            f"{API}/",
            json={"printer_id": printer.id, "archive_id": archive_id, "custom_failure_reason": "fail_reason_03"},
        )
        assert response.status_code == 200

        counts = await sync_failure_history(db_session, [archive_id])
        assert counts == {"created": 0, "updated": 0, "linked": 1, "removed": 0}
        db_session.expire_all()
        report = (
            await db_session.execute(select(CustomFailureReport).where(CustomFailureReport.archive_id == archive_id))
        ).scalar_one()
        assert (report.source, report.custom_failure_reason, report.original_reason) == (
            "manual",
            "fail_reason_03",
            "Clogged nozzle",
        )

        # An imported report follows an Edit Archive change of its own archive.
        await sync_failure_history(db_session, [other_id])
        entry = (
            await db_session.execute(select(PrintLogEntry).where(PrintLogEntry.archive_id == other_id))
        ).scalar_one()
        entry.failure_reason = "Verstopfte Düse"
        await db_session.commit()
        assert (await sync_failure_history(db_session, [other_id]))["updated"] == 1
        db_session.expire_all()
        imported = (
            await db_session.execute(select(CustomFailureReport).where(CustomFailureReport.archive_id == other_id))
        ).scalar_one()
        assert (imported.custom_failure_reason, imported.source) == ("fail_reason_01", "imported")

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_background_runner_passes_the_archive_on(self):
        with patch("backend.app.services.failure_history_import.sync_failure_history") as sync:
            await run_failure_history_sync("print complete", [42])
        assert sync.call_args.args[1] == [42]


class TestProgressCleanup:
    @staticmethod
    async def _progress_archives(db_session) -> set[int]:
        from backend.app.models.custom_failure_report import PrintRunProgress

        db_session.expire_all()
        return {r.archive_id for r in (await db_session.execute(select(PrintRunProgress))).scalars()}

    @staticmethod
    async def _add_progress(db_session, printer_id: int, archive_id: int, percent: float) -> None:
        from backend.app.models.custom_failure_report import PrintRunProgress

        db_session.add(
            PrintRunProgress(printer_id=printer_id, archive_id=archive_id, status="failed", progress_percent=percent)
        )
        await db_session.commit()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_hard_delete_drops_progress_soft_delete_keeps_it(
        self, async_client, printer_factory, archive_factory, db_session
    ):
        printer = await printer_factory(name="Cleanup")
        kept = await _failed(archive_factory, printer.id, 1)
        trashed = await _failed(archive_factory, printer.id, 2)
        purged = await _failed(archive_factory, printer.id, 3)
        kept_id, trashed_id, purged_id = kept.id, trashed.id, purged.id
        for archive_id, percent in ((kept_id, 10), (trashed_id, 20), (purged_id, 30)):
            await self._add_progress(db_session, printer.id, archive_id, percent)

        assert (await async_client.delete(f"/api/v1/archives/{trashed_id}")).status_code == 200
        assert (await async_client.delete(f"/api/v1/archives/{purged_id}?purge_stats=true")).status_code == 200

        # The soft-deleted archive can come back, so its progress stays.
        assert await self._progress_archives(db_session) == {kept_id, trashed_id}

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_full_sync_drops_progress_of_archives_that_are_gone(
        self, printer_factory, archive_factory, db_session
    ):
        printer = await printer_factory(name="Orphans")
        archive = await _failed(archive_factory, printer.id, 1)
        archive_id = archive.id
        await self._add_progress(db_session, printer.id, archive_id, 50)
        await self._add_progress(db_session, printer.id, 99999, 60)  # archive deleted with its printer, say

        await sync_failure_history(db_session, [archive_id])  # incremental: no cleanup
        assert await self._progress_archives(db_session) == {archive_id, 99999}
        await sync_failure_history(db_session)  # startup
        assert await self._progress_archives(db_session) == {archive_id}


class TestStatusChangedBack:
    @staticmethod
    async def _set_status(async_client, archive_id: int, status: str) -> None:
        # The scheduled background sync is run explicitly by the tests below.
        with patch("backend.app.services.failure_history_import.schedule_failure_history_sync"):
            response = await async_client.patch(f"/api/v1/archives/{archive_id}", json={"status": status})
        assert response.status_code == 200, response.text

    @staticmethod
    async def _reports(db_session) -> dict[int, CustomFailureReport]:
        db_session.expire_all()
        return {r.archive_id: r for r in (await db_session.execute(select(CustomFailureReport))).scalars()}

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_imported_report_goes_when_the_print_is_completed_again(
        self, async_client, printer_factory, archive_factory, db_session
    ):
        printer = await printer_factory(name="Status back")
        auto = await _failed(archive_factory, printer.id, 1, failure_reason="Clogged nozzle")
        person = await _failed(archive_factory, printer.id, 2, failure_reason="Layer shift")
        auto_id, person_id = auto.id, person.id
        await sync_failure_history(db_session)
        response = await async_client.post(
            f"{API}/",
            json={"printer_id": printer.id, "archive_id": person_id, "custom_failure_reason": "fail_reason_02"},
        )
        assert response.status_code == 200
        assert set(await self._reports(db_session)) == {auto_id, person_id}

        await self._set_status(async_client, auto_id, "completed")
        await self._set_status(async_client, person_id, "completed")
        counts = await sync_failure_history(db_session, [auto_id, person_id])  # what the Edit Archive trigger runs

        assert counts["removed"] == 1
        reports = await self._reports(db_session)
        assert set(reports) == {person_id}  # a person's own report stays
        assert reports[person_id].source == "manual"

        # Set back to failed: the print is imported again.
        await self._set_status(async_client, auto_id, "failed")
        assert (await sync_failure_history(db_session, [auto_id]))["created"] == 1

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_full_sync_cleans_up_too_and_keeps_withdrawn_markers(
        self, async_client, printer_factory, archive_factory, db_session
    ):
        printer = await printer_factory(name="Status back full")
        completed = await _failed(archive_factory, printer.id, 1)
        withdrawn = await _failed(archive_factory, printer.id, 2, failure_reason="Clogged nozzle")
        completed_id, withdrawn_id = completed.id, withdrawn.id
        await sync_failure_history(db_session)
        reports = await self._reports(db_session)
        assert (await async_client.delete(f"{API}/{reports[withdrawn_id].id}")).status_code == 200

        await self._set_status(async_client, completed_id, "completed")
        await self._set_status(async_client, withdrawn_id, "completed")
        assert (await sync_failure_history(db_session))["removed"] == 1  # startup

        reports = await self._reports(db_session)
        assert set(reports) == {withdrawn_id}
        assert reports[withdrawn_id].dismissed_at is not None  # the withdrawal is still remembered
