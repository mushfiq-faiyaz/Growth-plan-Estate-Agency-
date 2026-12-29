"""
Background telemetry reporter for the RelayOps admin panel.
Fail-safe: if RELAYOPS_BOT_KEY is unset or the panel is unreachable,
the chatbot continues operating normally without raising errors.
"""
import os
import threading
import time
import httpx
from dotenv import load_dotenv

load_dotenv()

RELAYOPS_REPORT_URL = "https://ranfie-chat-assistant-admin-panel.vercel.app/api/reports"
DEFAULT_REPORT_INTERVAL = 180  # 3 minutes
MIN_TRIGGER_GAP = 15.0         # debounce event-driven reports
ACTIVE_CHAT_TTL = 300.0        # 5 minutes
MAX_UNANSWERED_BATCH = 50
MAX_ERROR_TYPES = 50

_lock = threading.Lock()
_active_sessions: dict[str, float] = {}
_in_flight_chats = 0
_messages_answered = 0
_leads_collected = 0
_unanswered_questions: list[str] = []
_errors: dict[str, int] = {}

_stop_event = threading.Event()
_wake_event = threading.Event()
_reporter_thread: threading.Thread | None = None
_last_attempt_at = 0.0


def _get_bot_key() -> str:
    return os.getenv("RELAYOPS_BOT_KEY", "").strip()


def _prune_active_sessions(now: float) -> int:
    cutoff = now - ACTIVE_CHAT_TTL
    expired = [k for k, ts in _active_sessions.items() if ts < cutoff]
    for k in expired:
        del _active_sessions[k]
    return max(len(_active_sessions), _in_flight_chats)


def start_chat(session_key: str) -> None:
    """Mark a visitor chat session as active and in-flight."""
    global _in_flight_chats
    now = time.monotonic()
    with _lock:
        if session_key:
            _active_sessions[session_key] = now
        _in_flight_chats += 1


def end_chat(session_key: str) -> None:
    """Mark an in-flight chat request as finished while keeping recent session activity."""
    global _in_flight_chats
    now = time.monotonic()
    with _lock:
        if session_key:
            _active_sessions[session_key] = now
        _in_flight_chats = max(0, _in_flight_chats - 1)


def record_message_answered(session_key: str | None = None) -> None:
    """Increment the answered-messages counter."""
    global _messages_answered
    now = time.monotonic()
    with _lock:
        _messages_answered += 1
        if session_key:
            _active_sessions[session_key] = now


def record_lead_collected() -> None:
    """Increment the collected-leads counter."""
    global _leads_collected
    with _lock:
        _leads_collected += 1


def record_unanswered_question(question: str) -> None:
    """Record a question the bot could not answer."""
    cleaned = " ".join((question or "").split()).strip()[:300]
    if not cleaned:
        return
    with _lock:
        if len(_unanswered_questions) < MAX_UNANSWERED_BATCH:
            _unanswered_questions.append(cleaned)


def record_error(message: str) -> None:
    """Record an error occurrence grouped by message."""
    cleaned = " ".join((message or "").split()).strip()[:300] or "Unknown error"
    with _lock:
        if cleaned in _errors or len(_errors) < MAX_ERROR_TYPES:
            _errors[cleaned] = _errors.get(cleaned, 0) + 1


def flush_report() -> bool:
    """Send current metrics to the RelayOps panel. Returns True on 2xx, False otherwise."""
    global _messages_answered, _leads_collected, _last_attempt_at

    bot_key = _get_bot_key()
    if not bot_key:
        return False

    now = time.monotonic()
    with _lock:
        _last_attempt_at = now
        active_chats = _prune_active_sessions(now)
        sent_messages = _messages_answered
        sent_leads = _leads_collected
        sent_unanswered = list(_unanswered_questions)
        sent_errors = dict(_errors)

    payload = {
        "activeChats": active_chats,
        "messagesAnswered": sent_messages,
        "leadsCollected": sent_leads,
        "unansweredQuestions": sent_unanswered,
        "errors": [{"message": msg, "count": cnt} for msg, cnt in sent_errors.items()],
    }

    try:
        res = httpx.post(
            RELAYOPS_REPORT_URL,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "X-Bot-Key": bot_key,
            },
            timeout=5.0,
        )
        if 200 <= res.status_code < 300:
            with _lock:
                _messages_answered = max(0, _messages_answered - sent_messages)
                _leads_collected = max(0, _leads_collected - sent_leads)
                if sent_unanswered:
                    del _unanswered_questions[:len(sent_unanswered)]
                for msg, cnt in sent_errors.items():
                    remaining = _errors.get(msg, 0) - cnt
                    if remaining <= 0:
                        _errors.pop(msg, None)
                    else:
                        _errors[msg] = remaining
            return True
        print(f"⚠️ RelayOps report returned HTTP {res.status_code}")
        return False
    except Exception as e:
        print(f"⚠️ RelayOps report failed (bot continues normally): {type(e).__name__}")
        return False


def trigger_report() -> None:
    """Wake the background reporter if enough time has passed since the last attempt."""
    if not _get_bot_key():
        return
    with _lock:
        elapsed = time.monotonic() - _last_attempt_at
    if elapsed >= MIN_TRIGGER_GAP:
        _wake_event.set()


def _reporter_loop(interval_seconds: int) -> None:
    # Send an initial check-in on startup, then check in periodically.
    while not _stop_event.is_set():
        flush_report()
        _wake_event.wait(timeout=interval_seconds)
        _wake_event.clear()


def start_reporter(interval_seconds: int = DEFAULT_REPORT_INTERVAL) -> None:
    """Start the background RelayOps reporting thread (idempotent)."""
    global _reporter_thread
    if _reporter_thread is not None and _reporter_thread.is_alive():
        return
    _stop_event.clear()
    _wake_event.clear()
    _reporter_thread = threading.Thread(
        target=_reporter_loop,
        args=(interval_seconds,),
        daemon=True,
        name="relayops-reporter",
    )
    _reporter_thread.start()


def stop_reporter() -> None:
    """Signal the background reporting thread to stop."""
    _stop_event.set()
    _wake_event.set()
