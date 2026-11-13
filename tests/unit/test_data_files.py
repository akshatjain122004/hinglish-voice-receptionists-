import pathlib
import re

import yaml

from app.whatsapp import TEMPLATE_PARAM_ORDER

DATA = pathlib.Path("data")


def test_clinic_yaml_has_required_keys():
    c = yaml.safe_load((DATA / "clinic.yaml").read_text())
    for key in ["name", "hours", "services", "slot_minutes", "weekly_off"]:
        assert key in c


def test_at_least_15_faqs():
    text = (DATA / "faqs.md").read_text()
    assert len(re.findall(r"^##\s", text, re.MULTILINE)) >= 15


def test_golden_calls_well_formed():
    cases = yaml.safe_load((DATA / "test_calls.yaml").read_text())
    assert len(cases) >= 20
    for c in cases:
        assert {"id", "turns", "expected"} <= c.keys()


def test_whatsapp_templates_yaml_matches_code_param_order():
    """`data/whatsapp_templates.yaml` is what gets pasted into Meta's
    WhatsApp Manager — it must define exactly the templates
    `app.whatsapp.TEMPLATE_PARAM_ORDER` knows how to fill in, with the same
    number of {{n}} placeholders, or a submitted template and the code that
    sends it would silently drift apart."""
    templates = yaml.safe_load((DATA / "whatsapp_templates.yaml").read_text())

    assert set(templates) == set(TEMPLATE_PARAM_ORDER)
    for name, order in TEMPLATE_PARAM_ORDER.items():
        spec = templates[name]
        assert spec["category"] == "UTILITY"
        assert len(spec["example_params"]) == len(order)
        assert len(re.findall(r"\{\{\d+\}\}", spec["body"])) == len(order)
