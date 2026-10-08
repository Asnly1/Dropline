from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import date
from email.message import EmailMessage
from pathlib import Path

from PIL import Image

from dropline.export_letters import export_letters
from dropline.models import NormalizedInboundMessage
from dropline.storage import StateStore

from tests.helpers import create_test_repo, load_test_settings


def _png_bytes(size: tuple[int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 120, 40)).save(buffer, "PNG")
    return buffer.getvalue()


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class ExportLettersTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        create_test_repo(self.root)
        settings = load_test_settings(self.root)
        store = StateStore(settings)
        store.initialize()
        archive = settings.documents.session_archive_dir

        # Round 1: a reply to an inbound letter with an inline image, plus a scene image.
        run1 = archive / "2026-05-01" / "run-1"
        store.start_run("run-1", "2026-05-01T20:00:00-07:00")
        store.update_run_context("run-1", mode="reply", batch_id="batch-1")
        eml = EmailMessage()
        eml["Subject"] = "Rainy day"
        eml.set_content("It rained all day here.")
        eml.add_attachment(_png_bytes((1600, 900)), maintype="image", subtype="png", disposition="inline",
                           filename="rain.png")
        (run1 / "inbox_raw").mkdir(parents=True)
        (run1 / "inbox_raw" / "uid-7.eml").write_bytes(eml.as_bytes())
        store.upsert_inbound_message(
            NormalizedInboundMessage(
                message_id="<in-7@example.com>", imap_uid=7, from_email="user@example.com", subject="Rainy day",
                received_at="2026-05-01T18:00:00+08:00", body_text="It rained all day here.",
                body_html_present=False, attachments=[],
            ),
            raw_path=Path("/deleted/elsewhere/uid-7.eml"),
        )
        _write_json(run1 / "normalized_inbound_messages.json", [])
        _write_json(run1 / "stage1.json", {"candidate_memories": [
            {"content": "User likes rain", "type": "user_profile", "confidence": 0.8},
        ]})
        _write_json(run1 / "stage2.json", {"subject": "Rain", "body": "Rain reply body.",
                                           "scene_card": {"location": "Jade Chamber"}})
        (run1 / "scene.png").write_bytes(_png_bytes((2400, 1600)))
        store.record_outbound_message(
            message_id="<out-1@example.com>", sent_at="2026-05-01T20:05:00-07:00", to_email="user@example.com",
            subject="Re: Rainy day", raw_path=run1 / "outbox_raw.eml", image_path=Path("/deleted/scene.png"),
            run_id="run-1", batch_id="batch-1",
        )
        store.complete_outbound_run(message_id="<out-1@example.com>", run_id="run-1", imap_uids=[7],
                                    finished_at="2026-05-01T20:06:00-07:00")

        # Round 2: initiative letter without scene image or normalized json.
        run2 = archive / "2026-05-03" / "run-2"
        store.start_run("run-2", "2026-05-03T20:00:00-07:00")
        store.update_run_context("run-2", mode="initiative", batch_id="initiative-2026-05-03")
        _write_json(run2 / "stage2.json", {"subject": "Harbor", "body": "Harbor letter body.", "scene_card": None})
        store.record_outbound_message(
            message_id="<out-2@example.com>", sent_at="2026-05-03T20:05:00-07:00", to_email="user@example.com",
            subject="Harbor", raw_path=run2 / "outbox_raw.eml", image_path=None,
            run_id="run-2", batch_id="initiative-2026-05-03",
        )
        self.out_dir = self.root / "out"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _export(self, **kwargs) -> str:
        output = io.StringIO()
        exit_code = export_letters(str(self.root / "config.yaml"), out_dir=str(self.out_dir), output=output, **kwargs)
        self.assertEqual(exit_code, 0)
        self.output = output.getvalue()
        return (self.out_dir / "index.html").read_text(encoding="utf-8")

    def test_exports_letters_and_downscaled_images(self) -> None:
        page = self._export()

        self.assertIn("<title>刻晴 × 青梅竹马</title>", page)
        self.assertIn("It rained all day here.", page)
        self.assertIn("Rain reply body.", page)
        self.assertLess(page.index("It rained all day here."), page.index("Rain reply body."))
        images = sorted(path.name for path in (self.out_dir / "img").iterdir())
        self.assertEqual(images, ["7-1.jpg", "run-1-scene.jpg"])
        for name in images:
            with Image.open(self.out_dir / "img" / name) as image:
                self.assertLessEqual(max(image.size), 1200)
        self.assertIn("Exported 1 inbound, 2 outbound, 2 images; skipped 0 items.", self.output)

    def test_round_without_scene_or_normalized_json_is_still_exported(self) -> None:
        page = self._export()

        self.assertIn("Harbor letter body.", page)
        self.assertLess(page.index("Rain reply body."), page.index("Harbor letter body."))

    def test_since_and_until_filter_rounds_by_project_date(self) -> None:
        page = self._export(since=date(2026, 5, 2))
        self.assertNotIn("Rain reply body.", page)
        self.assertIn("Harbor letter body.", page)

        page = self._export(until=date(2026, 5, 1))
        self.assertIn("Rain reply body.", page)
        self.assertNotIn("Harbor letter body.", page)

    def test_behind_the_scenes_flag_controls_details(self) -> None:
        self.assertNotIn("<details>", self._export())

        page = self._export(behind_the_scenes=True)
        self.assertIn("<details>", page)
        self.assertIn("User likes rain", page)
        self.assertIn("Jade Chamber", page)


if __name__ == "__main__":
    unittest.main()
