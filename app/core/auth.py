import hashlib
import re
import secrets
import smtplib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.models import AuthSession, EmailVerification, OTPChallenge, User

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def secret_hash(value: str) -> str:
    return hashlib.sha256(f"{settings.secret_key}:{value}".encode()).hexdigest()


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if not EMAIL_RE.match(value):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    return value


def tenant_for_email(email: str) -> str:
    domain = email.split("@", 1)[-1]
    return re.sub(r"[^a-z0-9-]", "-", domain)[:100]


# Sign-in portals and the account role each one uses. Teachers and researchers share one staff
# account (role "professor"), so a professor can use both assistants with one email. Students
# get a separate kind of account that only sees the student tools.
PORTALS = ("student", "teacher", "researcher", "admin")
STUDENT_ROLE = "student"
STAFF_ROLE = "professor"
# The admin sign-in is a separate portal: only emails in ADMIN_EMAILS can use it. An admin session
# is a staff session (Teaching and Research workspaces) with the admin pages added.
ADMIN_PORTAL = "admin"


def admin_emails() -> set[str]:
    """ADMIN_EMAILS: comma-separated, set by the developers in .env (restart the server after a change)."""
    return {email.strip().lower() for email in (settings.admin_emails or "").split(",") if email.strip()}


def check_admin_email(email: str) -> None:
    if normalize_email(email) not in admin_emails():
        raise HTTPException(status_code=403, detail="This email is not on the Kairoz admin list. "
                                                    "Use the Student, Teacher or Researcher sign-in instead.")


def role_for_portal(portal: str | None) -> str:
    return STUDENT_ROLE if (portal or "").strip().lower() == "student" else STAFF_ROLE


def is_student(role: str | None) -> bool:
    return (role or "").strip().lower() == STUDENT_ROLE


def tenant_for_user(email: str, role: str) -> str:
    """Every account gets a private workspace of its own (see app/core/workspaces.py).

    Many people sign in with public addresses (gmail.com and similar) or share a university
    domain, so a domain-wide workspace would let them see each other's work. Staff can still be
    grouped by domain with STAFF_WORKSPACE=institution.
    """
    from app.core.workspaces import personal_tenant, staff_workspace_mode

    if is_student(role):
        return personal_tenant("student", email)
    if staff_workspace_mode() == "institution":
        return tenant_for_email(email)
    return personal_tenant("staff", email)


def _role_mismatch(user: User, wanted_role: str) -> bool:
    """A used account keeps its kind; one that has never signed in may still pick its portal."""
    return user.last_login_at is not None and is_student(user.role) != is_student(wanted_role)


def _mismatch_message(user: User) -> str:
    if is_student(user.role):
        return (
            "This email is registered as a student account. Choose Student to sign in, or use a "
            "different email for a teacher or researcher account."
        )
    return (
        "This email is registered as a teacher and researcher account. Choose Teacher or "
        "Researcher to sign in, or use a different email for a student account."
    )


@dataclass(frozen=True)
class CurrentUser:
    id: str
    email: str
    tenant_id: str
    role: str
    # Which workspace a staff session is in: "teacher" or "researcher". Students: "student".
    portal: str = "teacher"
    name: str = ""  # what the person asked to be called ("" until they say)
    admin: bool = False  # signed in through the admin sign-in, and still on ADMIN_EMAILS
    missing_details: tuple[str, ...] = ()  # sign-up details still to give (app/core/profile.py)
    access: str = "approved"  # approved, pending (waiting for an admin) or rejected (app/core/access.py)
    teaching_allowed: bool = True  # False for a pre-approved email an admin has not approved for Teaching


@dataclass(frozen=True)
class OTPRequestResult:
    email: str
    message: str
    status: str = "sent"
    delivery: str = "email"
    dev_otp: str | None = None


class AuthService:
    def request_otp(self, db: Session, email: str, portal: str = "teacher") -> OTPRequestResult:
        email = normalize_email(email)
        if portal == ADMIN_PORTAL:
            check_admin_email(email)
        role = role_for_portal(portal)
        self._check_role(db, email, role)
        self._check_access_before_code(db, email, role, portal)
        if self._ses_enabled and not settings.otp_dev_mode:
            status = self._ses_email_status(db, email)
            if status.upper() != "SUCCESS":
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "This email is not verified yet. Use \"New here? Verify your email first\", "
                        "click the link in the email we send, then request your sign-in code."
                    ),
                )
            self._ensure_user(db, email, role)
        code = f"{secrets.randbelow(1_000_000):06d}"
        db.add(
            OTPChallenge(
                email=email,
                otp_hash=secret_hash(code),
                expires_at=datetime.now(UTC) + timedelta(minutes=settings.otp_ttl_minutes),
            )
        )
        db.commit()
        sent = self._send_email(email, code)
        if not sent and settings.is_production and not settings.otp_dev_mode:
            raise HTTPException(status_code=503, detail="OTP email delivery failed.")
        return OTPRequestResult(
            email=email,
            message="OTP sent.",
            delivery="email" if sent else "server-log",
            dev_otp=code if settings.otp_dev_mode and not settings.is_production else None,
        )

    def register_email(self, db: Session, email: str, portal: str = "teacher") -> OTPRequestResult:
        email = normalize_email(email)
        role = role_for_portal(portal)
        self._check_role(db, email, role)
        self._check_access_before_code(db, email, role, portal)
        current = db.scalar(select(EmailVerification).where(EmailVerification.email == email))
        if current and current.status.upper() in {"SUCCESS", "VERIFIED"}:
            self._ensure_user(db, email, role)
            return OTPRequestResult(
                email=email,
                message="Email is already verified. You can return to login and request an OTP.",
                status="verified",
                delivery="none",
            )
        verification = self.ensure_email_verified_or_start(db, email, force_start=True, role=role)
        if verification.status == "verified":
            return OTPRequestResult(
                email=email,
                message="Email is already verified. You can return to login and request an OTP.",
                status="verified",
                delivery="none",
            )
        return OTPRequestResult(
            email=email,
            message=(
                "We've sent you a verification email. Open it and click the link, then come back "
                "here and request your sign-in code."
            ),
            status="verification_required",
            delivery="verification-email",
        )

    def verify_otp(
        self, db: Session, email: str, code: str, portal: str = "teacher"
    ) -> tuple[CurrentUser, str]:
        email = normalize_email(email)
        if portal == ADMIN_PORTAL:
            check_admin_email(email)
        role = role_for_portal(portal)
        self._check_role(db, email, role)
        challenge = db.scalar(
            select(OTPChallenge)
            .where(OTPChallenge.email == email, OTPChallenge.consumed_at.is_(None))
            .order_by(OTPChallenge.created_at.desc())
        )
        now = datetime.now(UTC)
        if not challenge or self._aware(challenge.expires_at) <= now or challenge.attempts >= 5:
            raise HTTPException(status_code=401, detail="Invalid or expired OTP.")
        challenge.attempts += 1
        if not secrets.compare_digest(challenge.otp_hash, secret_hash(code.strip())):
            db.commit()
            raise HTTPException(status_code=401, detail="Invalid or expired OTP.")
        challenge.consumed_at = now
        from app.core import access

        user = db.scalar(select(User).where(User.email == email))
        if not user:
            # A new account waits for a Kairoz admin (the team itself is approved at once).
            user = User(email=email, role=role, tenant_id=tenant_for_user(email, role),
                        access=access.new_account_status(email))
            db.add(user)
            db.flush()
        elif user.last_login_at is None and is_student(user.role) != is_student(role):
            # Created by the verification step but never used: the first sign-in picks its kind.
            user.role = role
            user.tenant_id = tenant_for_user(email, role)
        if portal == ADMIN_PORTAL or access.is_team(email):
            user.access = "approved"   # the Kairoz team never waits
        else:
            # Rejected or switched off: no session. Pending: a session for details and the waiting page.
            access.check_can_sign_in(user)
        user.last_login_at = now
        token = secrets.token_urlsafe(48)
        db.add(
            AuthSession(
                session_hash=secret_hash(token),
                user_id=user.id,
                expires_at=now + timedelta(minutes=settings.session_ttl_minutes),
                is_admin=portal == ADMIN_PORTAL,
            )
        )
        db.commit()
        from app.core.profile import missing
        from app.core.workspaces import ensure_own_workspace

        ensure_own_workspace(db, user)
        admin = portal == ADMIN_PORTAL
        return CurrentUser(user.id, user.email, user.tenant_id, user.role, name=user.full_name or "", admin=admin,
                           missing_details=tuple(missing(user.role, user.full_name, user.profile, admin=admin)),
                           access=access.status_of(user, "teacher" if portal == ADMIN_PORTAL else portal),
                           teaching_allowed=admin or access.status_of(user, "teacher") == "approved"), token

    def logout(self, db: Session, token: str | None) -> None:
        if not token:
            return
        session = db.scalar(select(AuthSession).where(AuthSession.session_hash == secret_hash(token)))
        if session:
            session.revoked_at = datetime.now(UTC)
            db.commit()

    def ensure_email_verified_or_start(
        self, db: Session, email: str, *, force_start: bool = False, role: str = STAFF_ROLE
    ) -> OTPRequestResult:
        email = normalize_email(email)
        if not self._ses_enabled:
            self._save_email_verification(
                db,
                email,
                status="SUCCESS",
                provider=settings.email_provider,
                detail="Non-SES provider; verification bypassed.",
            )
            self._ensure_user(db, email, role)
            return OTPRequestResult(email=email, message="Email verified.", status="verified")

        status = self._ses_email_status(db, email)
        if status.upper() == "SUCCESS":
            self._ensure_user(db, email, role)
            return OTPRequestResult(email=email, message="Email verified.", status="verified")

        existing = db.scalar(select(EmailVerification).where(EmailVerification.email == email))
        if force_start or not existing or status.upper() in {"NOT_STARTED", "UNKNOWN", "FAILED"}:
            status = self._start_ses_email_verification(db, email)
        return OTPRequestResult(
            email=email,
            message="Email verification is pending.",
            status="pending",
            delivery=status,
        )

    def email_configured(self) -> bool:
        """True when emails really go out (SES, or an SMTP server); otherwise they are printed."""
        return bool((self._ses_enabled and settings.resolved_from_email) or settings.smtp_host)

    def send_notice(self, email: str, subject: str, body: str) -> bool:
        """Send a plain-text email through the same service as the sign-in codes (SES or SMTP).
        Without one (local testing) it is printed to the server log. Never raises: a notice that
        cannot be sent must not undo what it reports."""
        try:
            if self._ses_enabled and settings.resolved_from_email:
                self._ses_client().send_email(
                    FromEmailAddress=settings.resolved_from_email,
                    Destination={"ToAddresses": [email]},
                    Content={"Simple": {"Subject": {"Data": subject, "Charset": "UTF-8"},
                                        "Body": {"Text": {"Data": body, "Charset": "UTF-8"}}}},
                )
                return True
            if settings.smtp_host:
                message = EmailMessage()
                message["Subject"], message["From"], message["To"] = subject, settings.smtp_from, email
                message.set_content(body)
                with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
                    smtp.starttls()
                    if settings.smtp_username and settings.smtp_password:
                        smtp.login(settings.smtp_username, settings.smtp_password)
                    smtp.send_message(message)
                return True
        except (BotoCoreError, ClientError, OSError, smtplib.SMTPException) as exc:
            print(f"[professor-ai] Email to {email} failed ({subject}): {exc}")
            return False
        print(f"[professor-ai] Email to {email} (no email service set up)\nSubject: {subject}\n{body}")
        return False

    def _send_email(self, email: str, code: str) -> bool:
        if self._ses_enabled:
            return self._send_email_ses(email, code)
        if not settings.smtp_host:
            if settings.is_production and not settings.otp_dev_mode:
                raise HTTPException(status_code=503, detail="OTP email service is not configured.")
            print(f"[professor-ai] OTP for {email}: {code}")
            return False
        message = EmailMessage()
        message["Subject"] = "Your Kairoz Scholar Studio sign-in code"
        message["From"] = settings.smtp_from
        message["To"] = email
        message.set_content(f"Your one-time sign-in code is {code}. It expires shortly.")
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
            smtp.starttls()
            if settings.smtp_username and settings.smtp_password:
                smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
        return True

    def _send_email_ses(self, email: str, code: str) -> bool:
        from_email = settings.resolved_from_email
        if not from_email:
            print(f"[professor-ai] SES OTP delivery is not configured; OTP for {email}: {code}")
            return False
        subject = "Your Kairoz Scholar Studio sign-in code"
        body = (
            f"Your Kairoz Scholar Studio sign-in code is {code}.\n\n"
            f"It expires in {settings.otp_ttl_minutes} minutes. "
            "If you did not request this code, you can ignore this email."
        )
        try:
            self._ses_client().send_email(
                FromEmailAddress=from_email,
                Destination={"ToAddresses": [email]},
                Content={
                    "Simple": {
                        "Subject": {"Data": subject, "Charset": "UTF-8"},
                        "Body": {"Text": {"Data": body, "Charset": "UTF-8"}},
                    }
                },
            )
        except (BotoCoreError, ClientError) as exc:
            print(f"[professor-ai] SES OTP delivery failed for {email}: {exc}")
            return False
        return True

    def _start_ses_email_verification(self, db: Session, email: str) -> str:
        try:
            self._ses_client().create_email_identity(EmailIdentity=email)
            status = "PENDING"
            detail = "AWS SES verification email requested."
        except (BotoCoreError, ClientError) as exc:
            status = self._ses_email_status(db, email)
            detail = f"SES verification request did not complete: {exc}"
            if status.upper() not in {"SUCCESS", "PENDING", "TEMPORARY_FAILURE"}:
                self._save_email_verification(db, email, status=status, provider="ses", detail=detail)
                raise HTTPException(
                    status_code=503,
                    detail="We could not send the verification email. Please try again later.",
                ) from exc
        self._save_email_verification(db, email, status=status, provider="ses", detail=detail)
        return status

    def _ses_email_status(self, db: Session, email: str) -> str:
        try:
            response = self._ses_client().get_email_identity(EmailIdentity=email)
            status = str(response.get("VerificationStatus") or "NOT_STARTED")
        except (BotoCoreError, ClientError) as exc:
            print(f"[professor-ai] SES verification status check failed for {email}: {exc}")
            status = "UNKNOWN"
        self._save_email_verification(
            db,
            email,
            status=status,
            provider="ses",
            detail="SES identity status checked.",
        )
        return status

    def _save_email_verification(
        self, db: Session, email: str, *, status: str, provider: str, detail: str = ""
    ) -> None:
        now = datetime.now(UTC)
        verified_at = now if status.upper() in {"SUCCESS", "VERIFIED"} else None
        row = db.scalar(select(EmailVerification).where(EmailVerification.email == email))
        if row:
            row.status = status
            row.provider = provider
            row.last_checked_at = now
            row.detail = detail
            if verified_at:
                row.verified_at = verified_at
        else:
            db.add(
                EmailVerification(
                    email=email,
                    status=status,
                    provider=provider,
                    verified_at=verified_at,
                    last_checked_at=now,
                    detail=detail,
                )
            )
        db.commit()

    @staticmethod
    def _check_access_before_code(db: Session, email: str, role: str, portal: str) -> None:
        """No sign-in code for a rejected or switched-off account. New and pending accounts get one:
        they sign in to give their details and wait for a Kairoz admin."""
        if portal == ADMIN_PORTAL:
            return
        from app.core import access

        user = db.scalar(select(User).where(User.email == email))
        if user is not None:
            access.check_can_sign_in(user)

    def _ensure_user(self, db: Session, email: str, role: str = STAFF_ROLE) -> User:
        user = db.scalar(select(User).where(User.email == email))
        if not user:
            from app.core import access

            user = User(email=email, role=role, tenant_id=tenant_for_user(email, role),
                        access=access.new_account_status(email))
            db.add(user)
            db.commit()
        return user

    @staticmethod
    def _check_role(db: Session, email: str, role: str) -> None:
        user = db.scalar(select(User).where(User.email == email))
        if user and _role_mismatch(user, role):
            raise HTTPException(status_code=403, detail=_mismatch_message(user))

    @property
    def _ses_enabled(self) -> bool:
        return settings.email_provider.strip().lower() == "ses"

    def _ses_client(self):
        import boto3

        return boto3.client("sesv2", region_name=settings.resolved_ses_region)

    @staticmethod
    def _aware(value: datetime) -> datetime:
        return value if value.tzinfo else value.replace(tzinfo=UTC)


auth_service = AuthService()


STAFF_PORTALS = ("teacher", "researcher")


def portal_cookie_name() -> str:
    return f"{settings.cookie_name}_portal"


def staff_portal(request: Request) -> str:
    """The workspace a staff account chose at sign-in (or switched to). Teaching if unknown."""
    value = (request.cookies.get(portal_cookie_name()) or "").strip().lower()
    return value if value in STAFF_PORTALS else "teacher"


def current_user(request: Request, db: Annotated[Session, Depends(get_db)]) -> CurrentUser:
    """The signed-in account. Accounts waiting for approval (or rejected) are refused (403)."""
    return _signed_in(request, db, allow_pending=False)


def signed_in_user(request: Request, db: Annotated[Session, Depends(get_db)]) -> CurrentUser:
    """The signed-in account, also while it waits for approval: only for who-am-I, sign-up details
    and signing out."""
    return _signed_in(request, db, allow_pending=True)


def _signed_in(request: Request, db: Session, *, allow_pending: bool) -> CurrentUser:
    if not settings.auth_enabled:
        return CurrentUser("local", "professor@local.dev", "local-dev", "professor", staff_portal(request))
    token = request.cookies.get(settings.cookie_name)
    if not token:
        raise HTTPException(status_code=401, detail="Sign in required.")
    row = db.execute(
        select(AuthSession, User)
        .join(User, AuthSession.user_id == User.id)
        .where(
            AuthSession.session_hash == secret_hash(token),
            AuthSession.revoked_at.is_(None),
        )
    ).first()
    if not row or AuthService._aware(row.AuthSession.expires_at) <= datetime.now(UTC):
        raise HTTPException(status_code=401, detail="Session expired.")
    from app.core.workspaces import ensure_own_workspace

    user = ensure_own_workspace(db, row.User)
    # Admin rights need both: an admin sign-in, and the email still on ADMIN_EMAILS (so removing an
    # email from the list takes the rights away at the next request).
    admin = bool(row.AuthSession.is_admin) and user.email.lower() in admin_emails()
    portal = "student" if is_student(user.role) else staff_portal(request)
    role = user.role
    if admin and (request.cookies.get(portal_cookie_name()) or "").strip().lower() == "student":
        # An admin looking at the student workspace: their requests run as a student account, in
        # their own private workspace, so every student tool works for them as for a student.
        portal, role = "student", STUDENT_ROLE
    from app.core import access

    if not admin:
        # Rejected or switched off: never. Waiting for approval: only who-am-I, details, sign-out.
        access.check_can_sign_in(user) if allow_pending else access.check(user, portal)
    from app.core.profile import missing

    return CurrentUser(user.id, user.email, user.tenant_id, role, portal, user.full_name or "", admin=admin,
                       missing_details=tuple(missing(role, user.full_name, user.profile, admin=admin)),
                       access=access.status_of(user, portal),
                       teaching_allowed=admin or access.status_of(user, "teacher") == "approved")
