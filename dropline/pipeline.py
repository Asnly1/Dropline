from __future__ import annotations

import logging
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from .alerts import notify_run_failure
from .cadence import CadenceDecision, decide_cadence, local_date
from .config import IMAGE_ON_FAILURE_TEXT_ONLY, Settings, validate_live_settings
from .documents import load_json_file, read_required_text
from .images import MAX_IMAGES_PER_MESSAGE, PreparedImage, prepare_image
from .letter_plan import LetterPlan, choose_letter_plan, parse_cast_names
from .llm import build_ai_client
from .mail import (
    IMAPInboundClient,
    InboundMailClient,
    OutboundMailClient,
    SMTPOutboundClient,
    compose_email,
    extract_inbound_images,
    extract_plain_body,
    normalize_inbound_message,
    paragraph_keys,
    strip_known_paragraphs,
)
from .memory import MemoryManager
from .models import (
    AttachmentMeta,
    ModelValidationError,
    NormalizedInboundMessage,
    RawInboundMessage,
    RunOutcome,
    Stage1Result,
    Stage2Result,
    StoredInboundMessage,
    StoredOutboundMessage,
    StoredRun,
)
from .provider_registry import get_provider_spec
from .storage import OUTBOUND_PENDING, OUTBOUND_SENT, RunLockError, StateStore
from .utils import hash_text, new_run_id, now_in_timezone

LOGGER = logging.getLogger(__name__)

RECENT_EPISODE_LOOKBACK_DAYS = 7
RECENT_SCENE_CARD_LIMIT = 7
# Failures in these stages count against the inbound batch that was being processed. Image generation
# is deliberately not one of them: an image provider outage says nothing about the letter itself.
INBOUND_FAILURE_STAGES = ("stage1", "stage2", "validation")
# A batch that keeps failing Stage 2 validation is quarantined sooner than other failures.
VALIDATION_MAX_BATCH_ATTEMPTS = 2
RECENT_OUTBOUND_QUOTE_LIMIT = 2
# Archived Stage 1 / Stage 2 output of a failed run is only reused this soon after that run started;
# a draft written days earlier would otherwise go out unchanged when the batch is requeued much later.
REUSABLE_ARTIFACT_MAX_AGE_HOURS = 24
# A run that could not take the run lock is recorded under this stage and skips all failure bookkeeping.
LOCK_ERROR_STAGE = "lock"


@dataclass(slots=True)
class PipelineDependencies:
    inbound_client: InboundMailClient
    outbound_client: OutboundMailClient
    ai_client: Any
    state_store: StateStore
    memory_manager: MemoryManager


@dataclass(slots=True)
class RunContext:
    now: datetime
    run_id: str
    mode: str = "pending"
    batch_id: str = ""
    inbound_messages: list[NormalizedInboundMessage] = field(default_factory=list)
    highest_seen_uid: int = 0
    current_stage: str = "pipeline"
    stage1_path: Path | None = None
    stage2_path: Path | None = None
    image_generated: bool = False
    image_degraded: bool = False
    image_path: Path | None = None
    outbound_message_id: str | None = None
    batch_now: datetime | None = None
    inbound_images: list[PreparedImage] = field(default_factory=list)
    letter_plan: LetterPlan | None = None
    reused_run_id: str | None = None


class PipelineService:
    def __init__(self, settings: Settings, dependencies: PipelineDependencies | None = None) -> None:
        self.settings = settings
        self.dependencies = dependencies or self._default_dependencies(settings)

    def run_once(self, *, respect_cadence: bool = True) -> RunOutcome:
        try:
            context = self._prepare_run()
        except Exception as exc:
            LOGGER.exception("Pipeline run failed during preparation")
            return RunOutcome(
                success=False,
                run_id="",
                mode="pending",
                batch_id="",
                error_stage="prepare",
                message=str(exc),
            )
        try:
            self._log_step(context.run_id, 1, 8, "Waiting for run lock.")
            with self.dependencies.state_store.acquire_lock():
                self._log_step(context.run_id, 1, 8, "Run lock acquired.")
                unfinished = self.dependencies.state_store.get_unfinished_outbound_message()
                if unfinished is not None:
                    return self._resume_outbound_run(context, unfinished)
                self._pull_inbound_for_run(context)
                self._resolve_run_mode(context)
                context.current_stage = "pipeline"
                if respect_cadence and context.mode == "initiative":
                    decision = self._decide_cadence(context.now)
                    if not decision.should_write:
                        return self._finish_skipped_run(context, decision)
                self._validate_inbound_batch(context)
                existing_outbound = self.dependencies.state_store.get_outbound_message_for_batch(context.batch_id)
                if existing_outbound is not None:
                    self.dependencies.state_store.complete_outbound_run(
                        message_id=existing_outbound.message_id, run_id=context.run_id,
                        message_keys=[(item.uidvalidity, item.imap_uid) for item in context.inbound_messages],
                        finished_at=context.now.isoformat(),
                    )
                    self.dependencies.state_store.reset_run_failures()
                    return RunOutcome(
                        success=True, run_id=context.run_id, mode=context.mode, batch_id=context.batch_id,
                        outbound_message_id=existing_outbound.message_id,
                        image_generated=bool(existing_outbound.image_path),
                    )

                stage1_result, stage2_result = self._load_reusable_stage_results(context)
                if stage1_result is None:
                    stage1_result = self._run_stage1(context)
                else:
                    self._validate_candidate_sources(context, stage1_result)
                if stage2_result is None:
                    stage2_result = self._run_stage2(context, stage1_result)
                self._maybe_generate_image(context, stage2_result)
                self._send_outbound(context, stage2_result)
                return self._finish_successful_run(context, stage1_result, stage2_result)
        except RunLockError as exc:
            return self._finish_locked_run(context, exc)
        except Exception as exc:  # noqa: BLE001
            return self._finish_failed_run(context, exc)

    def _prepare_run(self) -> RunContext:
        self.dependencies.state_store.initialize()
        self.dependencies.memory_manager.bootstrap()
        now = now_in_timezone(self.settings.project.timezone)
        run_id = new_run_id(now)
        self.dependencies.state_store.start_run(run_id, started_at=now.isoformat())
        self._log_step(run_id, 0, 8, "Pipeline run started.", timezone=self.settings.project.timezone)
        return RunContext(now=now, run_id=run_id)

    def _pull_inbound_for_run(self, context: RunContext) -> None:
        if self._is_first_run_bootstrap():
            self._log_step(context.run_id, 2, 8, "First run detected; skipping inbox scan and forcing initiative mode.")
            return
        context.current_stage = "imap"
        self._log_step(context.run_id, 2, 8, "Pulling inbound mail.")
        context.inbound_messages, context.highest_seen_uid, context.inbound_images = self._pull_and_store_inbound(
            run_id=context.run_id,
            now=context.now,
        )
        self._log_step(
            context.run_id,
            2,
            8,
            "Inbound mail pull complete.",
            inbound_count=len(context.inbound_messages),
            highest_seen_uid=context.highest_seen_uid,
        )

    def _resolve_run_mode(self, context: RunContext) -> None:
        context.mode = "reply" if context.inbound_messages else "initiative"
        context.batch_id = self._compute_batch_id(
            mode=context.mode,
            inbound_messages=context.inbound_messages,
            now=context.now,
        )
        self.dependencies.state_store.update_run_context(context.run_id, mode=context.mode, batch_id=context.batch_id)
        self.dependencies.state_store.save_normalized_inbound_messages(
            context.run_id, context.now, context.inbound_messages,
        )
        self._log_step(context.run_id, 3, 8, "Run mode resolved.", mode=context.mode, batch_id=context.batch_id)

    def _decide_cadence(self, now: datetime) -> CadenceDecision:
        # First-run bootstrap has no character letter yet, so decide_cadence lets it write.
        last_user_letter, last_character_letter = self._last_letter_dates()
        first_sent_at = self.dependencies.state_store.get_first_outbound_sent_at()
        return decide_cadence(
            today=now.date(),
            last_user_letter=last_user_letter,
            first_character_letter=(
                local_date(first_sent_at, self.settings.project.timezone) if first_sent_at else None
            ),
            last_character_letter=last_character_letter,
            cadence=self.settings.schedule.silence_cadence,
        )

    def _last_letter_dates(self, *, exclude_message_ids: Sequence[str] = ()) -> tuple[date | None, date | None]:
        timezone = self.settings.project.timezone
        store = self.dependencies.state_store
        user_dates = [
            parsed
            for parsed in (
                local_date(value, timezone)
                for value in store.list_inbound_received_at(exclude_message_ids=exclude_message_ids)
            )
            if parsed is not None
        ]
        # At most one pending outbound exists (unfinished runs resume first), so two rows reach the latest sent one.
        last_sent = next(
            (item for item in store.list_recent_outbound_messages(limit=2) if item.delivery_status == OUTBOUND_SENT),
            None,
        )
        return max(user_dates, default=None), local_date(last_sent.sent_at, timezone) if last_sent else None

    def _finish_skipped_run(self, context: RunContext, decision: CadenceDecision) -> RunOutcome:
        self._log_step(
            context.run_id,
            3,
            8,
            "Initiative letter skipped by silence cadence.",
            silence_days=decision.silence_days,
            every_n_days=decision.every_n_days,
            days_since_last_character_letter=decision.days_since_character_letter,
        )
        self.dependencies.state_store.finish_run(context.run_id, status="skipped", finished_at=context.now.isoformat())
        return RunOutcome(
            success=True,
            run_id=context.run_id,
            mode=context.mode,
            batch_id=context.batch_id,
            message=(
                f"silence {decision.silence_days}d, writes every {decision.every_n_days}d, "
                f"last character letter {decision.days_since_character_letter}d ago"
            ),
            skipped=True,
        )

    def _resume_outbound_run(
        self,
        context: RunContext,
        existing_outbound: StoredOutboundMessage,
    ) -> RunOutcome:
        context.current_stage = "recovery"
        stored_run = self.dependencies.state_store.get_run(existing_outbound.run_id)
        if stored_run is None or not stored_run.stage1_path or not stored_run.stage2_path:
            raise RuntimeError("Outbound checkpoint is missing archived stage metadata.")
        context.batch_id = existing_outbound.batch_id
        context.mode = stored_run.mode
        context.batch_now = datetime.fromisoformat(stored_run.started_at)
        context.stage1_path = Path(stored_run.stage1_path)
        context.stage2_path = Path(stored_run.stage2_path)
        context.outbound_message_id = existing_outbound.message_id
        context.image_path = Path(existing_outbound.image_path) if existing_outbound.image_path else None
        context.image_generated = context.image_path is not None
        stage1_result = Stage1Result.from_dict(load_json_file(context.stage1_path, default=None))
        stage2_payload = load_json_file(context.stage2_path, default=None)
        stage2_result = Stage2Result.from_dict(stage2_payload)
        context.letter_plan = LetterPlan(**stage2_payload.get("letter_plan", {}))
        inbound_payload = load_json_file(
            context.stage1_path.parent / "normalized_inbound_messages.json", default=None,
        )
        if not isinstance(inbound_payload, list):
            raise RuntimeError("Outbound checkpoint is missing its inbound batch.")
        context.inbound_messages = [
            NormalizedInboundMessage(
                message_id=item["message_id"], imap_uid=item["imap_uid"], from_email=item["from"],
                subject=item["subject"], received_at=item["received_at"], body_text=item["body_text"],
                body_html_present=item["body_html_present"],
                attachments=[AttachmentMeta(**attachment) for attachment in item["attachments"]],
                thread_message_id=item["thread_message_id"],
                # Checkpoints written before UIDVALIDITY tracking have no key; 0 matches their stored rows.
                uidvalidity=item.get("uidvalidity", 0),
            )
            for item in inbound_payload
        ]
        self._validate_candidate_sources(context, stage1_result)
        self.dependencies.state_store.update_run_context(context.run_id, mode=context.mode, batch_id=context.batch_id)
        if existing_outbound.delivery_status == OUTBOUND_PENDING:
            context.current_stage = "smtp"
            email_message = BytesParser(policy=policy.default).parsebytes(Path(existing_outbound.raw_path).read_bytes())
            self.dependencies.outbound_client.send(email_message)
            self.dependencies.state_store.mark_outbound_message_sent(
                message_id=existing_outbound.message_id, sent_at=context.now.isoformat(),
            )
        return self._finish_successful_run(context, stage1_result, stage2_result)

    def _run_stage1(self, context: RunContext) -> Stage1Result:
        context.current_stage = "stage1"
        images, image_entries = self._stage_images(context, "stage1")
        stage1_payload = self._build_stage1_payload(
            mode=context.mode,
            inbound_messages=context.inbound_messages,
            images=image_entries,
            now=context.now,
        )
        self._log_step(context.run_id, 4, 8, "Calling Stage 1.")
        stage1_result = self.dependencies.ai_client.generate_stage1(stage1_payload, images=images)
        self._validate_candidate_sources(context, stage1_result)
        context.stage1_path = self.dependencies.state_store.save_stage_json(
            context.run_id,
            context.now,
            "stage1.json",
            stage1_result.to_dict(),
        )
        self._log_step(context.run_id, 4, 8, "Stage 1 completed.", stage1_path=context.stage1_path.name)
        return stage1_result

    def _validate_candidate_sources(self, context: RunContext, result: Stage1Result) -> None:
        message_ids = {item.message_id for item in context.inbound_messages}
        if any(candidate.source_message_id not in message_ids for candidate in result.candidate_memories):
            raise ModelValidationError("Candidate memory source_message_id must identify a message in this batch.")

    def _run_stage2(self, context: RunContext, stage1_result: Stage1Result) -> Stage2Result:
        context.current_stage = "stage2"
        images, image_entries = self._stage_images(context, "stage2")
        context.letter_plan = self._choose_letter_plan(context)
        stage2_payload = self._build_stage2_payload(
            mode=context.mode,
            inbound_messages=context.inbound_messages,
            images=image_entries,
            stage1_result=stage1_result,
            now=context.now,
            letter_plan=context.letter_plan,
        )
        self._log_step(context.run_id, 5, 8, "Calling Stage 2.")
        stage2_result = self.dependencies.ai_client.generate_stage2(stage2_payload, images=images)
        context.current_stage = "validation"
        self._log_step(context.run_id, 5, 8, "Validating Stage 2 output.")
        self._validate_stage2(stage2_result)
        context.stage2_path = self.dependencies.state_store.save_stage_json(
            context.run_id,
            context.now,
            "stage2.json",
            {**stage2_result.to_dict(), "letter_plan": context.letter_plan.to_dict()},
        )
        self._log_step(context.run_id, 5, 8, "Stage 2 completed.", stage2_path=context.stage2_path.name)
        return stage2_result

    def _stage_images(self, context: RunContext, stage_name: str) -> tuple[list[PreparedImage], list[dict]]:
        """Return the images this stage's provider can view and the payload entries describing every image."""
        provider = getattr(self.settings.llm, stage_name).provider
        supported = get_provider_spec(provider).supports_image_input
        viewable = [image for image in context.inbound_images if image.data]
        if viewable and not supported:
            LOGGER.warning(
                "[%s] User attached %s image(s); %s provider %s cannot view them.",
                context.run_id, len(viewable), stage_name, provider,
            )
        entries = [
            {
                "message_id": image.message_id,
                "index": image.index,
                "filename": image.filename,
                "viewable": bool(image.data) and supported,
                "note": "unsupported format" if not image.data else "" if supported else "not supported by this model",
            }
            for image in context.inbound_images
        ]
        return (viewable if supported else []), entries

    def _choose_letter_plan(self, context: RunContext) -> LetterPlan:
        first_sent_at = self.dependencies.state_store.get_first_outbound_sent_at()
        first_letter = local_date(first_sent_at, self.settings.project.timezone) if first_sent_at else None
        plan = choose_letter_plan(
            rng=random.Random(f"{self.settings.project.name}:{context.batch_id}"),
            mode=context.mode,
            is_bootstrap=self._is_first_run_bootstrap(),
            days_since_first_letter=(context.now.date() - first_letter).days if first_letter else None,
            previous_kind=self.dependencies.memory_manager.last_letter_kind(),
            cast_candidates=parse_cast_names(read_required_text(self.settings.documents.cast_relations)),
        )
        self._log_step(context.run_id, 5, 8, "Letter plan chosen.", kind=plan.kind, author=plan.author or "-")
        return plan

    def _maybe_generate_image(self, context: RunContext, stage2_result: Stage2Result) -> None:
        if not self.settings.llm.image.enabled:
            self._log_step(context.run_id, 6, 8, "Image generation disabled by config; sending text-only email.")
            return
        if context.letter_plan.kind in {"note", "cast_letter"}:
            # ponytail: the schema still asks for a scene_card here, wasting one scene design; switch schema by kind if it matters.
            self._log_step(context.run_id, 6, 8, "Letter kind has no image; sending text-only email.",
                           kind=context.letter_plan.kind)
            return
        context.current_stage = "image"
        self._log_step(context.run_id, 6, 8, "Generating image from scene card.")
        try:
            generated_image = self.dependencies.ai_client.generate_image(stage2_result.scene_card)
            image_path = self.dependencies.state_store.save_generated_image(context.run_id, context.now, generated_image)
            self.dependencies.state_store.record_asset(
                asset_id=hash_text(context.run_id, prefix="asset-"),
                run_id=context.run_id,
                image_path=image_path,
                scene_card=stage2_result.scene_card.to_dict(),
                prompt_text=generated_image.prompt_text,
                created_at=context.now.isoformat(),
            )
        except Exception as exc:
            if self.settings.llm.image.on_failure != IMAGE_ON_FAILURE_TEXT_ONLY:
                raise
            self._degrade_to_text_only(context, exc)
            return
        context.image_path = image_path
        context.image_generated = True
        self._log_step(context.run_id, 6, 8, "Image generation completed.", image_path=context.image_path.name)

    def _degrade_to_text_only(self, context: RunContext, exc: Exception) -> None:
        LOGGER.warning(
            "[%s] Image generation failed; continuing with a text-only email because llm.image.on_failure=text_only: %s",
            context.run_id,
            exc,
        )
        context.image_degraded = True
        context.image_generated = False
        context.image_path = None
        self.dependencies.state_store.save_stage_json(
            context.run_id,
            context.now,
            "image_failure.json",
            {
                "on_failure": IMAGE_ON_FAILURE_TEXT_ONLY,
                "error": str(exc),
                "failed_at": now_in_timezone(self.settings.project.timezone).isoformat(),
            },
        )
        self._log_step(context.run_id, 6, 8, "Image generation degraded to text-only email.", image_degraded=True)

    def _send_outbound(self, context: RunContext, stage2_result: Stage2Result) -> None:
        reply_to_message_id = context.inbound_messages[-1].message_id if context.inbound_messages else None
        context.current_stage = "smtp"
        self._log_step(context.run_id, 7, 8, "Composing outbound email.", reply_mode=(context.mode == "reply"))
        email_message = compose_email(
            self.settings,
            subject=stage2_result.subject,
            body_text=stage2_result.body,
            image_path=context.image_path,
            reply_to_message_id=reply_to_message_id,
            mode=context.mode,
            sender_name=context.letter_plan.author or None,
        )
        context.outbound_message_id = email_message["Message-ID"]
        if context.outbound_message_id is None:
            raise RuntimeError("Composed outbound email is missing Message-ID.")
        self._log_step(context.run_id, 7, 8, "Sending outbound email.")
        raw_path = self.dependencies.state_store.save_outbound_raw(
            context.run_id,
            email_message.as_bytes(),
            sent_at=context.now,
        )
        self.dependencies.state_store.record_pending_outbound_message(
            message_id=context.outbound_message_id,
            sent_at=context.now.isoformat(),
            to_email=self.settings.mail.primary_user_recipient,
            subject=email_message["Subject"],
            raw_path=raw_path,
            image_path=context.image_path,
            run_id=context.run_id,
            batch_id=context.batch_id,
            stage1_path=context.stage1_path,
            stage2_path=context.stage2_path,
        )
        self.dependencies.outbound_client.send(email_message)
        self.dependencies.state_store.mark_outbound_message_sent(
            message_id=context.outbound_message_id,
            sent_at=context.now.isoformat(),
        )
        self._log_step(context.run_id, 7, 8, "Outbound email sent.", outbound_message_id=context.outbound_message_id)

    def _finish_successful_run(
        self, context: RunContext, stage1_result: Stage1Result, stage2_result: Stage2Result,
    ) -> RunOutcome:
        context.current_stage = "pipeline"
        self._log_step(context.run_id, 8, 8, "Committing memory and updating state.")
        batch_now = context.batch_now or context.now
        if context.inbound_messages:
            self.dependencies.memory_manager.write_user_side(
                stage1_result=stage1_result, batch_id=context.batch_id, now=batch_now,
                source_message_dates={item.message_id: item.received_at[:10] for item in context.inbound_messages},
                inbound_texts={item.message_id: f"{item.subject}\n{item.body_text}" for item in context.inbound_messages},
            )
        self.dependencies.memory_manager.write_character_side(
            stage2_result=stage2_result,
            batch_id=context.batch_id,
            now=batch_now,
            letter_plan=context.letter_plan,
        )
        self.dependencies.state_store.complete_outbound_run(
            message_id=context.outbound_message_id,
            run_id=context.run_id,
            message_keys=[(item.uidvalidity, item.imap_uid) for item in context.inbound_messages],
            finished_at=context.now.isoformat(),
        )
        self.dependencies.state_store.reset_run_failures()
        self._log_step(
            context.run_id,
            8,
            8,
            "Pipeline run succeeded.",
            archive_dir=self.settings.documents.session_archive_dir / context.now.date().isoformat() / context.run_id,
            image_generated=context.image_generated,
            image_degraded=context.image_degraded,
            reused_run_id=context.reused_run_id or "-",
        )
        return RunOutcome(
            success=True,
            run_id=context.run_id,
            mode=context.mode,
            batch_id=context.batch_id,
            outbound_message_id=context.outbound_message_id,
            image_generated=context.image_generated,
        )

    def _finish_failed_run(self, context: RunContext, exc: Exception) -> RunOutcome:
        LOGGER.exception("Pipeline run failed")
        error_stage = _classify_error(exc, current_stage=context.current_stage)
        failed_at = now_in_timezone(self.settings.project.timezone)
        self.dependencies.state_store.finish_run(
            context.run_id,
            status="failed",
            finished_at=failed_at.isoformat(),
            error_stage=error_stage,
            error_message=str(exc),
            stage1_path=str(context.stage1_path) if context.stage1_path else None,
            stage2_path=str(context.stage2_path) if context.stage2_path else None,
        )
        self._record_failure_bookkeeping(context, error_stage=error_stage, message=str(exc), failed_at=failed_at)
        return RunOutcome(
            success=False,
            run_id=context.run_id,
            mode=context.mode,
            batch_id=context.batch_id,
            error_stage=error_stage,
            message=str(exc),
            outbound_message_id=context.outbound_message_id,
            image_generated=context.image_generated,
        )

    def _finish_locked_run(self, context: RunContext, exc: RunLockError) -> RunOutcome:
        """Close a run that lost the race for the run lock, without any failure bookkeeping.

        Another run is doing the work, so nothing failed: the run is still recorded (as ``lock``)
        but it counts neither as a consecutive failure nor as an attempt on the inbound batch.
        """
        LOGGER.warning("[%s] Run skipped: %s", context.run_id, exc)
        self.dependencies.state_store.finish_run(
            context.run_id,
            status="failed",
            finished_at=now_in_timezone(self.settings.project.timezone).isoformat(),
            error_stage=LOCK_ERROR_STAGE,
            error_message=str(exc),
        )
        return RunOutcome(
            success=False,
            run_id=context.run_id,
            mode=context.mode,
            batch_id=context.batch_id,
            error_stage=LOCK_ERROR_STAGE,
            message=str(exc),
        )

    def _record_failure_bookkeeping(
        self,
        context: RunContext,
        *,
        error_stage: str,
        message: str,
        failed_at: datetime,
    ) -> None:
        """Track attempts per inbound batch and consecutive failures, then alert if thresholds are reached.

        Bookkeeping problems are logged but never mask the original pipeline failure.
        """
        store = self.dependencies.state_store
        try:
            quarantined_uids = self._record_inbound_attempt(
                context,
                error_stage=error_stage,
                message=message,
                failed_at=failed_at,
            )
            consecutive_failures = store.record_run_failure(failed_at=failed_at.isoformat())
        except Exception:
            LOGGER.exception("[%s] Failed to record failure bookkeeping", context.run_id)
            return
        LOGGER.warning("[%s] Consecutive pipeline failures: %s", context.run_id, consecutive_failures)
        notify_run_failure(
            self.settings,
            store,
            run_id=context.run_id,
            mode=context.mode,
            batch_id=context.batch_id,
            error_stage=error_stage,
            message=message,
            consecutive_failures=consecutive_failures,
            quarantined_uids=quarantined_uids,
            now=failed_at,
            outbound_client=self.dependencies.outbound_client,
        )

    def _record_inbound_attempt(
        self,
        context: RunContext,
        *,
        error_stage: str,
        message: str,
        failed_at: datetime,
    ) -> list[int]:
        if (
            context.mode != "reply"
            or not context.inbound_messages
            # Once the letter was composed the batch is answered; later failures are not the mail's fault.
            or context.outbound_message_id is not None
            or error_stage not in INBOUND_FAILURE_STAGES
        ):
            return []
        max_attempts = self.settings.schedule.max_batch_attempts
        if error_stage == "validation":
            max_attempts = min(max_attempts, VALIDATION_MAX_BATCH_ATTEMPTS)
        message_keys = [(item.uidvalidity, item.imap_uid) for item in context.inbound_messages]
        quarantined_keys = self.dependencies.state_store.record_inbound_attempt_failure(
            message_keys,
            error_stage=error_stage,
            message=message,
            attempted_at=failed_at.isoformat(),
            max_attempts=max_attempts,
        )
        LOGGER.warning(
            "[%s] Recorded failed attempt at stage %s for inbound (uidvalidity, uid) %s (max_attempts=%s).",
            context.run_id,
            error_stage,
            message_keys,
            max_attempts,
        )
        if quarantined_keys:
            LOGGER.warning(
                "[%s] Quarantined inbound (uidvalidity, uid) %s after repeated failures; "
                "they stay out of future batches until `requeue-inbound` is run.",
                context.run_id,
                quarantined_keys,
            )
        return list(dict.fromkeys(imap_uid for _, imap_uid in quarantined_keys))

    def _log_step(self, run_id: str, step: int, total: int, message: str, **fields: object) -> None:
        suffix = ""
        if fields:
            suffix = " " + ", ".join(f"{key}={value}" for key, value in fields.items())
        LOGGER.info("[%s] [%s/%s] %s%s", run_id, step, total, message, suffix)

    def _pull_and_store_inbound(
        self, *, run_id: str, now: datetime,
    ) -> tuple[list[NormalizedInboundMessage], int, list[PreparedImage]]:
        store = self.dependencies.state_store
        since_uid = store.get_last_seen_imap_uid()
        received_since, first_outbound_sent_at = self._inbound_scan_cutoff(since_uid)
        raw_messages, highest_seen_uid, uidvalidity = self._fetch_inbound(since_uid, received_since)
        if self._reconcile_uidvalidity(run_id, uidvalidity):
            # The UID space was renumbered, so everything fetched against the stale cursor is meaningless;
            # rescan from the first outbound date and rely on Message-ID dedup to skip stored letters.
            since_uid = 0
            received_since, first_outbound_sent_at = self._inbound_scan_cutoff(since_uid)
            raw_messages, highest_seen_uid, uidvalidity = self._fetch_inbound(since_uid, received_since)
        known_paragraphs = self._recent_outbound_paragraph_keys(run_id) if raw_messages else set()
        fresh_messages_by_key: dict[tuple[int, int], NormalizedInboundMessage] = {}
        raw_bytes_by_key: dict[tuple[int, int], bytes] = {}
        for raw_message in raw_messages:
            normalized = normalize_inbound_message(raw_message, uidvalidity=uidvalidity)
            if self.settings.mail.allowlist_senders and normalized.from_email not in self.settings.mail.allowlist_senders:
                LOGGER.info(
                    "[%s] Skipping inbound message from non-allowlisted sender: %s",
                    run_id,
                    normalized.from_email,
                )
                continue
            if _is_at_or_before_cutoff(normalized.received_at, first_outbound_sent_at):
                LOGGER.info(
                    "[%s] Skipping first-run backlog message at or before first outbound: uid=%s received_at=%s",
                    run_id,
                    normalized.imap_uid,
                    normalized.received_at,
                )
                continue
            if store.has_inbound_message_id(normalized.message_id):
                LOGGER.info(
                    "[%s] Skipping inbound message whose Message-ID is already stored (moved or re-fetched): "
                    "uid=%s message_id=%s",
                    run_id,
                    normalized.imap_uid,
                    normalized.message_id,
                )
                continue
            stripped_body = strip_known_paragraphs(normalized.body_text, known_paragraphs)
            if stripped_body != normalized.body_text:
                LOGGER.info(
                    "[%s] Removed paragraph(s) quoted verbatim from the character's recent letters: uid=%s",
                    run_id,
                    normalized.imap_uid,
                )
                normalized.body_text = stripped_body
            raw_path = store.save_inbound_artifacts(run_id, now, normalized, raw_message.raw_bytes)
            store.upsert_inbound_message(
                normalized,
                raw_path=raw_path,
            )
            key = (normalized.uidvalidity, normalized.imap_uid)
            fresh_messages_by_key[key] = normalized
            raw_bytes_by_key[key] = raw_message.raw_bytes
        if highest_seen_uid > 0:
            current_seen_uid = store.get_last_seen_imap_uid()
            store.set_last_seen_imap_uid(max(current_seen_uid, highest_seen_uid))
        messages: list[NormalizedInboundMessage] = []
        for item in store.list_unconsumed_inbound():
            key = (item.uidvalidity, item.imap_uid)
            if key in fresh_messages_by_key:
                messages.append(fresh_messages_by_key[key])
                continue
            # Retried messages come from the DB; the archived .eml still supplies their images.
            raw_path = Path(item.raw_path)
            if raw_path.is_file():
                raw_bytes_by_key[key] = raw_path.read_bytes()
                if not item.attachments:
                    # Rows stored before attachments_json existed default to '[]'; reparse the .eml instead.
                    item.attachments = normalize_inbound_message(
                        RawInboundMessage(item.imap_uid, raw_bytes_by_key[key]), uidvalidity=item.uidvalidity,
                    ).attachments
            messages.append(_stored_inbound_to_normalized(item))
        batch = self._select_next_sender_batch(run_id, messages)
        return batch, highest_seen_uid, _prepare_batch_images(batch, raw_bytes_by_key)

    def _inbound_scan_cutoff(self, since_uid: int) -> tuple[date | None, datetime | None]:
        """Without a UID cursor, scan from the first outbound letter's date and drop anything sent before it."""
        if since_uid > 0:
            return None, None
        first_outbound_sent_at = self.dependencies.state_store.get_first_outbound_sent_at()
        if first_outbound_sent_at is None:
            return None, None
        return first_outbound_sent_at.date(), first_outbound_sent_at

    def _fetch_inbound(self, since_uid: int, received_since: date | None) -> tuple[list[RawInboundMessage], int, int]:
        return self.dependencies.inbound_client.fetch_since(
            since_uid,
            0,
            self.settings.mail.allowlist_senders,
            received_since,
        )

    def _reconcile_uidvalidity(self, run_id: str, uidvalidity: int) -> bool:
        """Persist the mailbox UIDVALIDITY; return True when it changed and the UID cursor was reset."""
        if uidvalidity <= 0:
            return False
        store = self.dependencies.state_store
        stored_uidvalidity = store.get_imap_uidvalidity()
        if stored_uidvalidity == uidvalidity:
            return False
        changed = stored_uidvalidity > 0
        if changed:
            LOGGER.error(
                "[%s] IMAP UIDVALIDITY changed from %s to %s: the mailbox was rebuilt or migrated and UIDs were "
                "renumbered. Resetting last_seen_imap_uid from %s to 0 and rescanning since the first outbound date.",
                run_id,
                stored_uidvalidity,
                uidvalidity,
                store.get_last_seen_imap_uid(),
            )
            store.set_last_seen_imap_uid(0)
        store.set_imap_uidvalidity(uidvalidity)
        return changed

    def _recent_outbound_paragraph_keys(self, run_id: str) -> set[str]:
        """Paragraph keys of the character's latest letters, used to strip unmarked quotes from replies.

        Quote stripping is best effort: when the letters cannot be collected the pull goes on unstripped.
        """
        keys: set[str] = set()
        try:
            for outbound in self.dependencies.state_store.list_recent_outbound_messages(limit=RECENT_OUTBOUND_QUOTE_LIMIT):
                keys.update(paragraph_keys(self._load_outbound_body(run_id, outbound)))
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "[%s] Could not collect the character's recent letters for quote stripping; "
                "inbound mail is stored without stripping unmarked quotes: %s",
                run_id,
                exc,
            )
            return set()
        return keys

    def _load_outbound_body(self, run_id: str, outbound: StoredOutboundMessage) -> str:
        stored_run = self.dependencies.state_store.get_run(outbound.run_id)
        if stored_run is not None and stored_run.stage2_path:
            try:
                payload = load_json_file(Path(stored_run.stage2_path), default=None)
            except (OSError, ValueError) as exc:
                LOGGER.warning(
                    "[%s] Could not read archived %s for quote stripping; falling back to the archived email: %s",
                    run_id,
                    stored_run.stage2_path,
                    exc,
                )
                payload = None
            if isinstance(payload, dict) and isinstance(payload.get("body"), str):
                return payload["body"]
        raw_path = Path(outbound.raw_path)
        if not raw_path.is_file():
            return ""
        try:
            return extract_plain_body(raw_path.read_bytes())
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "[%s] Could not read archived outbound email %s for quote stripping: %s",
                run_id,
                raw_path,
                exc,
            )
            return ""

    def _select_next_sender_batch(
        self,
        run_id: str,
        messages: list[NormalizedInboundMessage],
    ) -> list[NormalizedInboundMessage]:
        if not messages:
            return []
        first_sender = messages[0].from_email
        selected = [message for message in messages if message.from_email == first_sender]
        deferred = len(messages) - len(selected)
        if deferred > 0:
            LOGGER.info(
                "[%s] Deferring %s unconsumed inbound message(s) from other sender(s).",
                run_id,
                deferred,
            )
        return selected

    def _validate_inbound_batch(self, context: RunContext) -> None:
        if context.mode != "reply":
            return
        senders = {message.from_email for message in context.inbound_messages if message.from_email}
        if len(senders) <= 1:
            return
        context.current_stage = "validation"
        raise ModelValidationError("Reply batch contains multiple senders; refusing to merge messages into one reply.")

    def _load_reusable_stage_results(self, context: RunContext) -> tuple[Stage1Result | None, Stage2Result | None]:
        """Reuse archived Stage 1 / Stage 2 output from the latest failed run of the same batch.

        A retry then skips the paid LLM calls that already produced a usable
        artifact instead of generating a different letter. Memory is only
        committed after the letter is sent, so a failed run left none behind;
        Stage 2 output is reused only together with its Stage 1 output, which
        that commit still needs.
        """
        failed_run = self.dependencies.state_store.get_latest_failed_run_for_batch(context.batch_id)
        if failed_run is None or not failed_run.stage1_path:
            return None, None
        # A run that reused archives records their paths, so age them by the run that wrote stage1.json
        # (<date>/<run_id>/stage1.json); Stage 2 output is never older than the Stage 1 output it used.
        archive_run = self.dependencies.state_store.get_run(Path(failed_run.stage1_path).parent.name)
        if archive_run is None or not _is_recent_failed_run(archive_run, context.now):
            self._log_step(
                context.run_id,
                4,
                8,
                "Archived output of the latest failed run is too old to reuse; running both stages again.",
                failed_run_id=failed_run.run_id,
                archive_run_id=archive_run.run_id if archive_run else "-",
                archive_run_started_at=archive_run.started_at if archive_run else "-",
                max_age_hours=REUSABLE_ARTIFACT_MAX_AGE_HOURS,
            )
            return None, None
        stage1_result = self._load_archived_stage1(failed_run)
        if stage1_result is None:
            return None, None
        context.reused_run_id = failed_run.run_id
        context.stage1_path = Path(failed_run.stage1_path)
        archived_stage2 = self._load_archived_stage2(failed_run)
        if archived_stage2 is not None:
            stage2_result, context.letter_plan = archived_stage2
            context.stage2_path = Path(failed_run.stage2_path)
            self._log_step(
                context.run_id,
                4,
                8,
                "Reusing archived Stage 1 and Stage 2 output from failed run; skipping both LLM calls.",
                reused_run_id=failed_run.run_id,
                stage2_path=failed_run.stage2_path,
            )
            return stage1_result, stage2_result
        self._log_step(
            context.run_id,
            4,
            8,
            "Reusing archived Stage 1 output from failed run; skipping the Stage 1 call.",
            reused_run_id=failed_run.run_id,
            stage1_path=failed_run.stage1_path,
        )
        return stage1_result, None

    def _load_archived_stage1(self, failed_run: StoredRun) -> Stage1Result | None:
        if not failed_run.stage1_path:
            return None
        payload = self._load_archived_payload(Path(failed_run.stage1_path), failed_run.run_id, "stage1.json")
        if payload is None:
            return None
        try:
            return Stage1Result.from_dict(payload)
        except ModelValidationError as exc:
            LOGGER.warning("Archived stage1.json from failed run %s is not reusable: %s", failed_run.run_id, exc)
            return None

    def _load_archived_stage2(self, failed_run: StoredRun) -> tuple[Stage2Result, LetterPlan] | None:
        if not failed_run.stage2_path:
            return None
        payload = self._load_archived_payload(Path(failed_run.stage2_path), failed_run.run_id, "stage2.json")
        if payload is None:
            return None
        try:
            stage2_result = Stage2Result.from_dict(payload)
            self._validate_stage2(stage2_result)
            letter_plan = LetterPlan(**payload.get("letter_plan", {}))
        except (ModelValidationError, TypeError) as exc:
            LOGGER.warning("Archived stage2.json from failed run %s is not reusable: %s", failed_run.run_id, exc)
            return None
        return stage2_result, letter_plan

    def _load_archived_payload(self, path: Path, run_id: str, label: str) -> dict | None:
        if not path.exists():
            return None
        try:
            payload = load_json_file(path, default=None)
        except (OSError, ValueError) as exc:
            LOGGER.warning("Archived %s from failed run %s could not be read: %s", label, run_id, exc)
            return None
        if not isinstance(payload, dict):
            LOGGER.warning("Archived %s from failed run %s is malformed; ignoring it.", label, run_id)
            return None
        return payload

    def _is_first_run_bootstrap(self) -> bool:
        return self.dependencies.state_store.get_last_consumed_imap_uid() == 0 and not self.dependencies.state_store.has_outbound_messages()

    def _build_stage1_payload(
        self,
        *,
        mode: str,
        inbound_messages: Sequence[NormalizedInboundMessage],
        now: datetime,
        images: Sequence[dict] = (),
    ) -> dict:
        docs = self.settings.documents
        return {
            "mode": mode,
            "generated_at": now.isoformat(),
            "docs": {
                "relationship": read_required_text(docs.relationship),
                "user_profile": self.dependencies.memory_manager.active_entries_text(docs.user_profile),
                "relationship_memory": self.dependencies.memory_manager.active_entries_text(docs.relationship_memory),
                "active_arc": self.dependencies.memory_manager.active_entries_text(docs.active_arc),
            },
            "recent_user_episodes": self.dependencies.memory_manager.recent_user_episodes(
                days=RECENT_EPISODE_LOOKBACK_DAYS,
                now=now,
            ),
            "recent_character_episodes": self.dependencies.memory_manager.recent_character_episodes(
                days=RECENT_EPISODE_LOOKBACK_DAYS,
                now=now,
            ),
            "inbound_messages": [item.to_dict() for item in inbound_messages],
            "images": list(images),
        }

    def _build_stage2_payload(
        self,
        *,
        mode: str,
        inbound_messages: Sequence[NormalizedInboundMessage],
        stage1_result: Stage1Result,
        now: datetime,
        images: Sequence[dict] = (),
        letter_plan: LetterPlan,
    ) -> dict:
        docs = self.settings.documents
        recent_scene_cards = (
            self.dependencies.state_store.list_recent_scene_cards(limit=RECENT_SCENE_CARD_LIMIT)
            if self.settings.llm.image.enabled
            else []
        )
        last_user_letter, last_character_letter = self._last_letter_dates(
            exclude_message_ids=[item.message_id for item in inbound_messages],
        )
        return {
            "mode": mode,
            "days_since_last_user_letter": (now.date() - last_user_letter).days if last_user_letter else None,
            "days_since_last_character_letter": (
                (now.date() - last_character_letter).days if last_character_letter else None
            ),
            "generated_at": now.isoformat(),
            "docs": {
                "persona": read_required_text(docs.persona),
                "world_state": read_required_text(docs.world_state),
                "cast_relations": read_required_text(docs.cast_relations),
                "cast_pool": read_required_text(docs.cast_pool),
                "relationship": read_required_text(docs.relationship),
                "translation_layer": read_required_text(docs.translation_layer),
                "user_profile": self.dependencies.memory_manager.active_entries_text(docs.user_profile),
                "relationship_memory": self.dependencies.memory_manager.active_entries_text(docs.relationship_memory),
                "active_arc": self.dependencies.memory_manager.active_entries_text(docs.active_arc),
            },
            "recent_user_episodes": self.dependencies.memory_manager.recent_user_episodes(
                days=RECENT_EPISODE_LOOKBACK_DAYS,
                now=now,
            ),
            "recent_character_episodes": self.dependencies.memory_manager.recent_character_episodes(
                days=RECENT_EPISODE_LOOKBACK_DAYS,
                now=now,
            ),
            "stage1_result": stage1_result.to_dict(),
            "inbound_messages": [item.to_dict() for item in inbound_messages],
            "images": list(images),
            "recent_scene_cards": recent_scene_cards,
            "world_timeline": self.dependencies.memory_manager.world_timeline_view(now=now),
            "letter_plan": letter_plan.to_dict(),
        }

    def _compute_batch_id(
        self,
        *,
        mode: str,
        inbound_messages: Sequence[NormalizedInboundMessage],
        now: datetime,
    ) -> str:
        if mode == "initiative":
            return f"initiative-{now.date().isoformat()}"
        source = "|".join(item.message_id for item in inbound_messages)
        return hash_text(source, prefix="batch-")

    def _validate_stage2(self, stage2_result: Stage2Result) -> None:
        if not stage2_result.subject.strip():
            raise ModelValidationError("Stage 2 subject must not be empty.")
        if not stage2_result.body.strip():
            raise ModelValidationError("Stage 2 body must not be empty.")
        if not self.settings.llm.image.enabled:
            return
        if stage2_result.scene_card is None:
            raise ModelValidationError("Stage 2 scene card is required when image generation is enabled.")
        scene_card = stage2_result.scene_card.to_dict()
        if any(not str(value).strip() for value in scene_card.values()):
            raise ModelValidationError("Scene card requires all fields to be non-empty.")

    def _default_dependencies(self, settings: Settings) -> PipelineDependencies:
        validate_live_settings(settings)
        inbound_client: InboundMailClient = IMAPInboundClient(settings.mail.character_mailbox.imap)
        outbound_client: OutboundMailClient = SMTPOutboundClient(settings.mail.character_mailbox)
        return PipelineDependencies(
            inbound_client=inbound_client,
            outbound_client=outbound_client,
            ai_client=build_ai_client(settings),
            state_store=StateStore(settings),
            memory_manager=MemoryManager(settings),
        )


def _classify_error(exc: Exception, *, current_stage: str) -> str:
    if isinstance(exc, ModelValidationError):
        return "validation"
    if current_stage and current_stage != "pipeline":
        return current_stage
    message = str(exc).lower()
    if "search mailbox" in message or "fetch uid" in message or "imap" in message:
        return "imap"
    if "stage 2" in message:
        return "stage2"
    if "stage 1" in message:
        return "stage1"
    if "image" in message:
        return "image"
    if "smtp" in message or "send" in message:
        return "smtp"
    return "pipeline"


def _prepare_batch_images(
    messages: Sequence[NormalizedInboundMessage], raw_bytes_by_key: dict[tuple[int, int], bytes],
) -> list[PreparedImage]:
    images: list[PreparedImage] = []
    for message in messages:
        raw_bytes = raw_bytes_by_key.get((message.uidvalidity, message.imap_uid))
        if raw_bytes is None:
            continue
        viewable_count = 0
        for image in extract_inbound_images(raw_bytes):
            # Unviewable formats stay in the payload without using one of the per-message model slots.
            data = b""
            if image.viewable:
                if viewable_count >= MAX_IMAGES_PER_MESSAGE:
                    continue
                data = prepare_image(image.data)
                if data is None:
                    continue
                viewable_count += 1
            content_type = "image/jpeg" if data else image.content_type
            images.append(PreparedImage(message.message_id, len(images) + 1, image.filename, content_type, data))
    return images


def _stored_inbound_to_normalized(item: StoredInboundMessage) -> NormalizedInboundMessage:
    return NormalizedInboundMessage(
        message_id=item.message_id,
        imap_uid=item.imap_uid,
        from_email=item.from_email,
        subject=item.subject,
        received_at=item.received_at,
        body_text=item.body_text,
        body_html_present=item.body_html_present,
        attachments=list(item.attachments),
        thread_message_id=item.thread_message_id,
        uidvalidity=item.uidvalidity,
    )


def _is_recent_failed_run(failed_run: StoredRun, now: datetime) -> bool:
    """True when the failed run started within ``REUSABLE_ARTIFACT_MAX_AGE_HOURS`` of ``now``."""
    try:
        started_at = datetime.fromisoformat(failed_run.started_at)
    except ValueError:
        return False
    if started_at.tzinfo is None and now.tzinfo is not None:
        started_at = started_at.replace(tzinfo=now.tzinfo)
    elif started_at.tzinfo is not None and now.tzinfo is None:
        started_at = started_at.replace(tzinfo=None)
    return now - started_at <= timedelta(hours=REUSABLE_ARTIFACT_MAX_AGE_HOURS)


def _is_at_or_before_cutoff(received_at: str, cutoff: datetime | None) -> bool:
    if cutoff is None or not received_at:
        return False
    try:
        parsed = datetime.fromisoformat(received_at)
    except ValueError:
        return False
    if parsed.tzinfo is None and cutoff.tzinfo is not None:
        parsed = parsed.replace(tzinfo=cutoff.tzinfo)
    elif parsed.tzinfo is not None and cutoff.tzinfo is None:
        parsed = parsed.replace(tzinfo=None)
    return parsed <= cutoff
