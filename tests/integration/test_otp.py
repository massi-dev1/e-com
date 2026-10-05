"""Integration tests for OTP challenge expiry, attempts, and one-time use."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.integrations.messaging import message_sender
from app.models.identity import VerificationChallenge, VerificationProof
from app.services.identity import request_otp, verify_otp


async def _request_email_otp(
	db_session: AsyncSession,
	monkeypatch: pytest.MonkeyPatch,
) -> tuple[VerificationChallenge, str]:
	"""Create a real challenge and return its test-delivered code.

	The test/manual sender keeps the secret in memory. The challenge table
	stores only the keyed verifier, so the test obtains the code through the
	same seam provided for manual delivery rather than reading it from SQL.
	"""
	monkeypatch.setattr(settings, "messaging_mode", "test")
	message_sender.clear()

	challenge = await request_otp(
		db_session,
		purpose="REGISTER_EMAIL",
		channel="EMAIL",
		destination=f"otp.{uuid4()}@example.test",
		sender=message_sender,
	)
	code = message_sender.messages[-1].secret
	return challenge, code


@pytest.mark.asyncio
async def test_valid_otp_creates_a_proof_that_cannot_be_reused(
	db_session: AsyncSession,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""A correct code yields one proof and consumes its source challenge."""
	challenge, code = await _request_email_otp(db_session, monkeypatch)

	proof = await verify_otp(db_session, challenge_id=challenge.id, code=code)

	assert proof.challenge_id == challenge.id
	assert proof.purpose == challenge.purpose
	assert proof.expires_at == challenge.expires_at
	assert challenge.consumed_at is not None

	# A second verification attempt cannot mint another proof from the same
	# challenge, even when the original correct code is supplied again.
	with pytest.raises(AppError) as reused:
		await verify_otp(db_session, challenge_id=challenge.id, code=code)

	assert reused.value.code == ErrorCode.OTP_INVALID
	proofs = list(
		(
			await db_session.scalars(
				select(VerificationProof).where(
					VerificationProof.challenge_id == challenge.id
				)
			)
		).all()
	)
	assert proofs == [proof]


@pytest.mark.asyncio
async def test_incorrect_otp_increments_attempts_but_valid_code_can_still_work(
	db_session: AsyncSession,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""A wrong code is rejected and counted without consuming early attempts."""
	challenge, code = await _request_email_otp(db_session, monkeypatch)

	with pytest.raises(AppError) as invalid:
		await verify_otp(
			db_session,
			challenge_id=challenge.id,
			code="000000" if code != "000000" else "000001",
		)

	assert invalid.value.code == ErrorCode.OTP_INVALID
	await db_session.refresh(challenge)
	assert challenge.attempts == 1
	assert challenge.consumed_at is None

	# The user may retry while under the configured attempt ceiling.
	proof = await verify_otp(db_session, challenge_id=challenge.id, code=code)
	assert proof.challenge_id == challenge.id


@pytest.mark.asyncio
async def test_otp_expires_and_is_consumed(
	db_session: AsyncSession,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""An expired challenge returns the expiry error and cannot be retried."""
	challenge, code = await _request_email_otp(db_session, monkeypatch)

	# Move the persisted expiry into the past to test the boundary without
	# sleeping for the configured multi-minute OTP lifetime.
	challenge.expires_at = utcnow() - timedelta(seconds=1)
	await db_session.flush()

	with pytest.raises(AppError) as expired:
		await verify_otp(db_session, challenge_id=challenge.id, code=code)

	assert expired.value.code == ErrorCode.OTP_EXPIRED
	await db_session.refresh(challenge)
	assert challenge.consumed_at is not None

	# Expiry consumes the challenge; subsequent requests get a generic invalid
	# challenge response rather than another chance to verify it.
	with pytest.raises(AppError) as retry:
		await verify_otp(db_session, challenge_id=challenge.id, code=code)
	assert retry.value.code == ErrorCode.OTP_INVALID


@pytest.mark.asyncio
async def test_otp_is_consumed_when_attempt_limit_is_reached(
	db_session: AsyncSession,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""The final incorrect attempt exhausts and consumes the challenge."""
	challenge, code = await _request_email_otp(db_session, monkeypatch)
	wrong_code = "000000" if code != "000000" else "000001"

	# Each incorrect submission is rejected. The final permitted attempt has a
	# distinct exhausted code and permanently consumes this challenge.
	for attempt in range(settings.otp_max_attempts):
		with pytest.raises(AppError) as failure:
			await verify_otp(
				db_session,
				challenge_id=challenge.id,
				code=wrong_code,
			)

		expected_code = (
			ErrorCode.OTP_EXHAUSTED
			if attempt == settings.otp_max_attempts - 1
			else ErrorCode.OTP_INVALID
		)
		assert failure.value.code == expected_code

	await db_session.refresh(challenge)
	assert challenge.attempts == settings.otp_max_attempts
	assert challenge.consumed_at is not None

	# Even the correct code is refused after exhaustion because the challenge
	# is consumed as soon as the maximum number of wrong attempts is reached.
	with pytest.raises(AppError) as exhausted:
		await verify_otp(db_session, challenge_id=challenge.id, code=code)
	assert exhausted.value.code == ErrorCode.OTP_INVALID


@pytest.mark.asyncio
async def test_otp_is_bound_to_the_requesting_browser_session(
	db_session: AsyncSession,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""A code intercepted by a different browser session is unusable."""
	monkeypatch.setattr(settings, "messaging_mode", "test")
	message_sender.clear()
	requesting_session_id = uuid4()

	challenge = await request_otp(
		db_session,
		purpose="REGISTER_EMAIL",
		channel="EMAIL",
		destination=f"bound.{uuid4()}@example.test",
		sender=message_sender,
		bound_session_id=requesting_session_id,
	)
	code = message_sender.messages[-1].secret

	with pytest.raises(AppError) as invalid:
		await verify_otp(
			db_session,
			challenge_id=challenge.id,
			code=code,
			bound_session_id=uuid4(),
		)

	assert invalid.value.code == ErrorCode.OTP_INVALID


@pytest.mark.asyncio
async def test_otp_session_rate_limit_applies_across_destinations(
	db_session: AsyncSession,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""Changing destination cannot bypass a browser-session request limit."""
	monkeypatch.setattr(settings, "messaging_mode", "test")
	monkeypatch.setattr(settings, "otp_session_hourly_limit", 1)
	message_sender.clear()
	bound_session_id = uuid4()

	await request_otp(
		db_session,
		purpose="REGISTER_EMAIL",
		channel="EMAIL",
		destination=f"first.{uuid4()}@example.test",
		sender=message_sender,
		bound_session_id=bound_session_id,
	)

	with pytest.raises(AppError) as limited:
		await request_otp(
			db_session,
			purpose="REGISTER_EMAIL",
			channel="EMAIL",
			destination=f"second.{uuid4()}@example.test",
			sender=message_sender,
			bound_session_id=bound_session_id,
		)

	assert limited.value.code == ErrorCode.OTP_RATE_LIMITED
	assert limited.value.headers == {"Retry-After": "3600"}
