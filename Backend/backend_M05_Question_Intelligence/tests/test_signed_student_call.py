"""Exercise the installed resolver with the headers a peer actually sends."""

from uuid import uuid4

from ai_core import service, signed_identity
from ai_core.guard import identity_headers


def test_signed_mode_accepts_only_authenticated_student_calls(monkeypatch):
    monkeypatch.setenv("SERVICE_SECRET", "gate-test-only")
    resolve = signed_identity.make_resolver("i" * 32)
    student = str(uuid4())
    claim = identity_headers(student)
    assert resolve(claim) is None
    assert resolve({**claim, service.HEADER: "wrong"}) is None
    principal = resolve({**claim, **service.headers()})
    assert principal is not None and principal.candidate_id == student
