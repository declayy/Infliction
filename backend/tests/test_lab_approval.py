import threading
import time
import json
from types import SimpleNamespace
from unittest.mock import patch

from lab_approval import APPROVALS, LabApprovalBroker


def test_lab_session_request_waits_for_explicit_approval():
    broker = LabApprovalBroker()
    result = []
    worker = threading.Thread(target=lambda: result.append(broker.request(
        pid=4242, process_name="fixture.exe", capabilities=["write", "patch"],
        timeout=1,
    )))
    worker.start()
    deadline = time.monotonic() + 1
    pending = []
    while not pending and time.monotonic() < deadline:
        item = broker.claim_next()
        pending = [item] if item else []
        time.sleep(0.005)

    assert len(pending) == 1
    assert pending[0]["pid"] == 4242
    assert pending[0]["capabilities"] == ["write", "patch"]
    assert worker.is_alive()
    assert broker.decide(pending[0]["id"], True)
    worker.join(1)

    assert result == [True]


def test_lab_session_denial_and_timeout_fail_closed():
    broker = LabApprovalBroker()
    denied = []
    worker = threading.Thread(target=lambda: denied.append(broker.request(
        pid=1, process_name="denied.exe", capabilities=["write"], timeout=1,
    )))
    worker.start()
    deadline = time.monotonic() + 1
    pending = []
    while not pending and time.monotonic() < deadline:
        item = broker.claim_next()
        pending = [item] if item else []
        time.sleep(0.005)
    assert broker.decide(pending[0]["id"], False)
    worker.join(1)
    assert denied == [False]

    assert broker.request(
        pid=2, process_name="timeout.exe", capabilities=["write"], timeout=0.01,
    ) is False
    assert broker.claim_next() is None


def test_lab_approval_ticket_cannot_be_reused():
    broker = LabApprovalBroker()
    worker = threading.Thread(target=lambda: broker.request(
        pid=3, process_name="one-shot.exe", capabilities=["write"], timeout=1,
    ))
    worker.start()
    deadline = time.monotonic() + 1
    pending = []
    while not pending and time.monotonic() < deadline:
        item = broker.claim_next()
        pending = [item] if item else []
        time.sleep(0.005)
    ticket = pending[0]["id"]
    assert broker.decide(ticket, True)
    worker.join(1)
    assert not broker.decide(ticket, True)


def test_project_write_approval_includes_exact_target_path():
    broker = LabApprovalBroker()
    result = []
    worker = threading.Thread(target=lambda: result.append(broker.request(
        pid=0, process_name="Projektdatei", capabilities=["project_file_write"],
        resource="analysis.md", timeout=1,
    )))
    worker.start()
    deadline = time.monotonic() + 1
    pending = None
    while pending is None and time.monotonic() < deadline:
        pending = broker.claim_next()
        time.sleep(0.005)

    assert pending["resource"] == "analysis.md"
    assert pending["capabilities"] == ["project_file_write"]
    assert broker.decide(pending["id"], True)
    worker.join(1)
    assert result == [True]


def test_unanswered_claim_is_reissued_after_renderer_disconnect():
    broker = LabApprovalBroker(claim_lease_seconds=0.01)
    result = []
    worker = threading.Thread(target=lambda: result.append(broker.request(
        pid=4, process_name="reconnect.exe", capabilities=["write"], timeout=1,
    )))
    worker.start()
    deadline = time.monotonic() + 1
    first = None
    while first is None and time.monotonic() < deadline:
        first = broker.claim_next()
        time.sleep(0.005)
    assert first is not None
    time.sleep(0.02)

    retried = broker.claim_next()
    assert retried is not None
    assert retried["id"] == first["id"]
    assert broker.decide(first["id"], True)
    worker.join(1)
    assert result == [True]


def test_lab_write_session_is_not_opened_when_popup_is_denied():
    import lab_mode
    from tools import lab_control_tool

    with patch.object(APPROVALS, "request", return_value=False) as request:
        with patch.object(lab_mode.LAB, "open_session") as open_session:
            result = json.loads(lab_control_tool(
                "open", pid=4242, process_name="fixture.exe", allow_write=True,
            ))

    assert result["error_code"] == "LAB_APPROVAL_DENIED"
    assert result["host_effect"] == "not_started"
    request.assert_called_once_with(
        pid=4242, process_name="fixture.exe", capabilities=["write"],
    )
    open_session.assert_not_called()


def test_read_only_lab_session_does_not_request_write_consent():
    import lab_mode
    from tools import lab_control_tool

    session = SimpleNamespace(as_dict=lambda: {"pid": 4242}, token="session-token")
    with patch.object(APPROVALS, "request") as request:
        with patch.object(lab_mode.LAB, "open_session", return_value=session):
            result = json.loads(lab_control_tool("open", pid=4242))

    assert result["token"] == "session-token"
    request.assert_not_called()


def test_approved_lab_session_requests_exact_selected_capabilities():
    import lab_mode
    from tools import lab_control_tool

    session = SimpleNamespace(as_dict=lambda: {"pid": 4242}, token="session-token")
    with patch.object(APPROVALS, "request", return_value=True) as request:
        with patch.object(lab_mode.LAB, "open_session", return_value=session) as open_session:
            result = json.loads(lab_control_tool(
                "open", pid=4242, process_name="fixture.exe",
                allow_write=True, allow_inject=True, allow_debug=True,
            ))

    assert result["token"] == "session-token"
    request.assert_called_once_with(
        pid=4242, process_name="fixture.exe",
        capabilities=["write", "debugger", "injection"],
    )
    open_session.assert_called_once_with(
        4242, "fixture.exe", allow_write=True, allow_debug=True,
        allow_inject=True, allow_kernel=False, allow_input=False,
        allow_lua=False, origin="explicit",
    )
