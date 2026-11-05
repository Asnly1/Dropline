from __future__ import annotations

import io
import json
import tempfile
import struct
import unittest
import zlib
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

from PIL import EpsImagePlugin, Image

from dropline.export_letters import export_letters
from dropline.models import NormalizedInboundMessage
from dropline.storage import StateStore

from tests.helpers import create_test_repo, load_test_settings


def _png_bytes(size: tuple[int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 120, 40)).save(buffer, "PNG")
    return buffer.getvalue()


def _png_header_only(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(
        b"IEND", b"")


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
        run1 = self.run1 = archive / "2026-05-01" / "run-1"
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
                message_id="<in-7@example.com>", imap_uid=7, from_email="user@example.com", subject="Rainy <b>x</b>",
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
                                           "scene_card": {"location": "Jade Chamber",
                                                          "mood": "<script>alert(1)</script>"}})
        (run1 / "scene.png").write_bytes(_png_bytes((2400, 1600)))
        store.record_outbound_message(
            message_id="<out-1@example.com>", sent_at="2026-05-01T20:05:00-07:00", to_email="user@example.com",
            subject="Re: Rainy day", raw_path=run1 / "outbox_raw.eml", image_path=Path("/deleted/scene.png"),
            run_id="run-1", batch_id="batch-1",
        )
        store.complete_outbound_run(message_id="<out-1@example.com>", run_id="run-1", message_keys=[(0, 7)],
                                    finished_at="2026-05-01T20:06:00-07:00")

        # Round 2: initiative letter without scene image or normalized json.
        run2 = self.run2 = archive / "2026-05-03" / "run-2"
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

    def _export(self, expected_exit: int = 0, **kwargs) -> str:
        output = io.StringIO()
        exit_code = export_letters(str(self.root / "config.yaml"), out_dir=str(self.out_dir), output=output, **kwargs)
        self.output = output.getvalue()
        self.assertEqual(exit_code, expected_exit, self.output)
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

        page = self._export(since=date(2026, 5, 1))
        self.assertIn("Rain reply body.", page)

        page = self._export(until=date(2026, 5, 1))
        self.assertIn("Rain reply body.", page)
        self.assertNotIn("Harbor letter body.", page)

    def test_behind_the_scenes_flag_controls_details(self) -> None:
        self.assertNotIn("<details>", self._export())

        page = self._export(behind_the_scenes=True)
        self.assertIn("<details>", page)
        self.assertIn("User likes rain", page)
        self.assertIn("Jade Chamber", page)

    def test_cast_letter_shows_author_and_hides_unrendered_scene_card(self) -> None:
        _write_json(self.run2 / "stage2.json", {
            "subject": "Harbor", "body": "Harbor letter body.", "scene_card": {"location": "Unrendered pier"},
            "letter_plan": {"kind": "cast_letter", "author": "Ganyu"},
        })

        page = self._export(behind_the_scenes=True)

        self.assertIn("Ganyu · Harbor", page)
        self.assertNotIn("Unrendered pier", page)
        self.assertIn("Jade Chamber", page)

    def test_inbound_and_its_reply_share_one_round(self) -> None:
        page = self._export()

        rounds = page.split('<section class="round">')[1:]
        self.assertEqual(len(rounds), 2)
        self.assertIn("It rained all day here.", rounds[0])
        self.assertIn("Rain reply body.", rounds[0])

    def test_text_fields_are_escaped(self) -> None:
        page = self._export(behind_the_scenes=True)

        self.assertIn("Rainy &lt;b&gt;x&lt;/b&gt;", page)
        self.assertNotIn("<b>x</b>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>alert(1)", page)

    def test_refuses_out_dir_not_created_by_export(self) -> None:
        self.out_dir.mkdir()
        (self.out_dir / "index.html").write_text("my notes", encoding="utf-8")
        (self.out_dir / "img").mkdir()
        (self.out_dir / "img" / "keep.txt").write_text("keep", encoding="utf-8")

        page = self._export(expected_exit=1)

        self.assertIn("Argument error", self.output)
        self.assertEqual(page, "my notes")
        self.assertEqual((self.out_dir / "img" / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_decompression_bomb_image_is_skipped(self) -> None:
        (self.run2 / "scene.png").write_bytes(_png_header_only(16320, 12240))

        page = self._export()

        self.assertIn("Harbor letter body.", page)
        self.assertIn("2 images; skipped 1 items.", self.output)
        self.assertFalse((self.out_dir / "img" / "run-2-scene.jpg").exists())

    def test_eps_disguised_as_png_is_skipped_without_running_ghostscript(self) -> None:
        eml = EmailMessage()
        eml["Subject"] = "Rainy day"
        eml.set_content("It rained all day here.")
        eml.add_attachment(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 300 300\nshowpage\n",
                           maintype="image", subtype="png", filename="rain.png")
        (self.run1 / "inbox_raw" / "uid-7.eml").write_bytes(eml.as_bytes())

        with patch.object(EpsImagePlugin, "gs_binary", "gs"), patch("subprocess.check_call") as check_call, \
                patch("subprocess.Popen") as popen:
            self._export()

        check_call.assert_not_called()
        popen.assert_not_called()
        self.assertFalse((self.out_dir / "img" / "7-1.jpg").exists())
        self.assertIn("skipped 1 items.", self.output)


if __name__ == "__main__":
    unittest.main()
