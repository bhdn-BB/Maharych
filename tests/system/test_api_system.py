"""Black-box system tests for a running Maharych stack.

The suite talks only to the public entry point (Nginx, default
http://localhost:8090) exactly as the browser does, so it exercises
Nginx -> Go API -> PostgreSQL (and Go -> gRPC -> voice_ai_service for
``/end``). It needs no third-party packages.

Run (stack must be up, e.g. ``docker compose up -d``):

    python -m unittest discover -s tests/system -v

Optional environment:
    MAHARYCH_BASE_URL       entry point (default http://127.0.0.1:8090)
    MAHARYCH_LIVE_EMAIL     account that owns a completed interview
    MAHARYCH_LIVE_PASSWORD  its password
    MAHARYCH_LIVE_INTERVIEW id of that completed interview

Each test id carries the requirement it validates (FR-x / NFR-x from
laboratory work No. 1) so the run log doubles as a traceability record.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import statistics
import time
import unittest
import urllib.error
import urllib.request
import uuid

# 127.0.0.1, not "localhost": on Windows Python first tries ::1 and adds ~2 s
# per request, which would distort the latency measurements below.
BASE = os.environ.get("MAHARYCH_BASE_URL", "http://127.0.0.1:8090").rstrip("/")
API = BASE + "/api/v1"
STRONG_PASSWORD = "Sys7emTest!"


def call(method, path, body=None, token=None, headers=None, raw=False):
    """Perform an HTTP request and return (status, parsed body, headers)."""
    data = None
    hdrs = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    hdrs.update(headers or {})
    url = path if path.startswith("http") else API + path
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status, payload, rh = resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as err:
        status, payload, rh = err.code, err.read(), err.headers
    if raw:
        return status, payload, rh
    try:
        parsed = json.loads(payload.decode("utf-8")) if payload else None
    except ValueError:
        parsed = payload.decode("utf-8", "replace")
    return status, parsed, rh


def new_email(tag="user"):
    return f"st-{tag}-{uuid.uuid4().hex[:10]}@example.com"


def register(email=None, password=STRONG_PASSWORD):
    email = email or new_email()
    status, body, _ = call("POST", "/auth/register", {"email": email, "password": password})
    assert status == 201, (status, body)
    return email, body["token"]


VALID_PROFILE = {
    "name": "System",
    "surname": "Tester",
    "phoneNumber": "+380671234567",
    "linkedinUrl": "https://linkedin.com/in/system-tester",
    "githubUrl": "https://github.com/system-tester",
    "yearsOfExperience": 3,
    "techStack": ["Go", "PostgreSQL", "go", "Docker"],
    "resume": "Backend engineer: Go services, PostgreSQL, RabbitMQ, Docker.",
}
VALID_START = {"level": "middle", "position": "backend", "focus": "behavioral",
               "language": "en", "voiceId": "anna"}


def user_with_profile():
    email, token = register()
    status, body, _ = call("PUT", "/profile", VALID_PROFILE, token)
    assert status == 200, (status, body)
    return email, token


def forge_jwt(payload, secret=b"definitely-not-the-server-secret", alg="HS256"):
    def b64(obj):
        raw = obj if isinstance(obj, bytes) else json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    head = b64({"alg": alg, "typ": "JWT"})
    body = b64(payload)
    if alg == "none":
        return f"{head}.{body}."
    sig = hmac.new(secret, f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64(sig)}"


def percentile(samples, pct):
    ordered = sorted(samples)
    index = max(0, min(len(ordered) - 1, round(pct / 100 * len(ordered)) - 1))
    return ordered[index]


class T01_Availability(unittest.TestCase):
    """NFR-8: the gateway routes to every component."""

    def test_health_through_nginx(self):
        status, body, headers = call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "ok"})
        self.assertIn("application/json", headers.get("Content-Type", ""))

    def test_frontend_pages_served(self):
        for page in ("/", "/login", "/register"):
            with self.subTest(page=page):
                status, html, _ = call("GET", BASE + page, raw=True)
                self.assertEqual(status, 200)
                self.assertIn(b"<html", html.lower())

    def test_swagger_documentation_served(self):
        status, html, _ = call("GET", BASE + "/swagger/index.html", raw=True)
        self.assertEqual(status, 200)
        self.assertIn(b"swagger", html.lower())

    def test_interview_options_catalog(self):
        """FR-4: role, level, interview type and language are selectable."""
        status, body, _ = call("GET", "/interview-options")
        self.assertEqual(status, 200)
        keys = {group: {item["key"] for item in items} for group, items in body.items()}
        self.assertTrue({"junior", "middle", "senior"} <= keys.get("levels", set()), keys)
        self.assertIn("backend", keys.get("positions", set()), keys)
        focus_group = next((g for g in keys if g.startswith("focus") or g == "types"), None)
        self.assertIsNotNone(focus_group, keys)
        self.assertTrue({"algorithms", "behavioral"} <= keys[focus_group], keys)


class T02_Registration(unittest.TestCase):
    """FR-1 and NFR-7: account creation and credential handling."""

    def test_register_returns_jwt_and_hides_secrets(self):
        email = new_email("reg")
        status, body, _ = call("POST", "/auth/register", {"email": email, "password": STRONG_PASSWORD})
        self.assertEqual(status, 201)
        self.assertEqual(body["user"]["email"], email)
        self.assertEqual(set(body["user"]), {"id", "email"})
        self.assertEqual(body["token"].count("."), 2, "token must be a JWT")
        dumped = json.dumps(body).lower()
        for secret in ("password", "$2a$", "$2b$", STRONG_PASSWORD.lower()):
            self.assertNotIn(secret, dumped)

    def test_duplicate_email_is_conflict_case_insensitive(self):
        email, _ = register()
        status, body, _ = call("POST", "/auth/register",
                               {"email": email.upper(), "password": STRONG_PASSWORD})
        self.assertEqual(status, 409, body)

    def test_malformed_email_rejected(self):
        status, _, _ = call("POST", "/auth/register", {"email": "not-an-email", "password": STRONG_PASSWORD})
        self.assertEqual(status, 400)

    def test_server_enforces_password_policy(self):
        """The UI requires 8+ chars, an upper-case letter and a digit; the API must too."""
        status, body, _ = call("POST", "/auth/register", {"email": new_email("weak"), "password": "1"})
        self.assertEqual(status, 400, f"weak password accepted by API: {status} {body}")

    def test_overlong_password_is_client_error(self):
        """bcrypt accepts at most 72 bytes; longer input must be a 4xx, not a server fault."""
        status, body, _ = call("POST", "/auth/register",
                               {"email": new_email("long"), "password": "Aa1" + "x" * 80})
        self.assertLess(status, 500, f"overlong password caused {status} {body}")


class T03_Login(unittest.TestCase):
    """FR-1: password sign-in."""

    @classmethod
    def setUpClass(cls):
        cls.email, _ = register()

    def test_login_success_returns_new_token(self):
        status, body, _ = call("POST", "/auth/login", {"email": self.email, "password": STRONG_PASSWORD})
        self.assertEqual(status, 200)
        self.assertTrue(body["token"])

    def test_login_email_is_case_insensitive(self):
        status, _, _ = call("POST", "/auth/login", {"email": self.email.upper(), "password": STRONG_PASSWORD})
        self.assertEqual(status, 200)

    def test_wrong_password_and_unknown_user_are_indistinguishable(self):
        s1, b1, _ = call("POST", "/auth/login", {"email": self.email, "password": "Wrong123!"})
        s2, b2, _ = call("POST", "/auth/login", {"email": new_email("ghost"), "password": "Wrong123!"})
        self.assertEqual((s1, s2), (401, 401))
        self.assertEqual(b1, b2, "responses must not reveal which accounts exist")

    def test_google_login_requires_id_token(self):
        status, _, _ = call("POST", "/auth/google", {})
        self.assertEqual(status, 400)


class T04_AccessControl(unittest.TestCase):
    """NFR-7: authentication and owner isolation."""

    PROTECTED = [("GET", "/profile"), ("PUT", "/profile"), ("GET", "/interviews"),
                 ("POST", "/interviews"), ("GET", f"/interviews/{uuid.uuid4()}")]

    @classmethod
    def setUpClass(cls):
        _, cls.owner = user_with_profile()
        _, cls.intruder = user_with_profile()
        status, body, _ = call("POST", "/interviews", VALID_START, cls.owner)
        assert status == 201, (status, body)
        cls.interview_id = body["id"]

    def test_protected_routes_require_token(self):
        for method, path in self.PROTECTED:
            with self.subTest(route=f"{method} {path}"):
                status, _, _ = call(method, path, {} if method in ("POST", "PUT") else None)
                self.assertEqual(status, 401)

    def test_forged_and_unsigned_tokens_rejected(self):
        claims = {"sub": 1, "user_id": 1, "email": "someone@example.com",
                  "exp": int(time.time()) + 3600}
        for label, token in (("wrong-key", forge_jwt(claims)), ("alg-none", forge_jwt(claims, alg="none")),
                             ("garbage", "abc.def.ghi")):
            with self.subTest(token=label):
                status, _, _ = call("GET", "/profile", token=token)
                self.assertEqual(status, 401)

    def test_foreign_interview_is_invisible(self):
        iid = self.interview_id
        for method, path in (("GET", f"/interviews/{iid}"), ("GET", f"/interviews/{iid}/feedback"),
                             ("GET", f"/interviews/{iid}/report.pdf"), ("POST", f"/interviews/{iid}/audio-ticket"),
                             ("POST", f"/interviews/{iid}/end")):
            with self.subTest(route=f"{method} {path}"):
                status, _, _ = call(method, path, token=self.intruder)
                self.assertEqual(status, 404, "a stranger must not learn the interview exists")

    def test_foreign_interview_absent_from_list(self):
        status, body, _ = call("GET", "/interviews", token=self.intruder)
        self.assertEqual(status, 200)
        self.assertNotIn(self.interview_id, [item["id"] for item in body["items"]])

    def test_audio_websocket_requires_valid_ticket(self):
        """FR-6: the WebSocket upgrade is refused without a one-time ticket."""
        path = f"/interviews/{self.interview_id}/audio"
        status, _, _ = call("GET", path)
        self.assertEqual(status, 401)
        status, _, _ = call("GET", path + "?ticket=forged-ticket")
        self.assertEqual(status, 401)

    def test_owner_receives_audio_ticket(self):
        status, body, _ = call("POST", f"/interviews/{self.interview_id}/audio-ticket", token=self.owner)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(body["ticket"]), 16)


class T05_Profile(unittest.TestCase):
    """FR-2: candidate profile and validation (NFR-2)."""

    def setUp(self):
        _, self.token = register()

    def test_new_account_has_no_profile(self):
        status, _, _ = call("GET", "/profile", token=self.token)
        self.assertEqual(status, 404)

    def test_profile_round_trip_normalises_stack(self):
        status, saved, _ = call("PUT", "/profile", VALID_PROFILE, self.token)
        self.assertEqual(status, 200)
        status, loaded, _ = call("GET", "/profile", token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(saved, loaded)
        self.assertEqual(loaded["yearsOfExperience"], 3)
        lowered = [t.lower() for t in loaded["techStack"]]
        self.assertEqual(len(lowered), len(set(lowered)), "duplicate technologies must be merged")

    def test_invalid_profiles_rejected(self):
        cases = {
            "missing name": {**VALID_PROFILE, "name": ""},
            "short phone": {**VALID_PROFILE, "phoneNumber": "123"},
            "no experience": {k: v for k, v in VALID_PROFILE.items() if k != "yearsOfExperience"},
            "bad url": {**VALID_PROFILE, "githubUrl": "javascript:alert(1)"},
            "31 technologies": {**VALID_PROFILE, "techStack": [f"t{i}" for i in range(31)]},
            "resume over 10000 chars": {**VALID_PROFILE, "resume": "x" * 10001},
        }
        for label, payload in cases.items():
            with self.subTest(case=label):
                status, _, _ = call("PUT", "/profile", payload, self.token)
                self.assertEqual(status, 400)
        status, _, _ = call("GET", "/profile", token=self.token)
        self.assertEqual(status, 404, "rejected payloads must not be persisted")


class T06_InterviewLifecycle(unittest.TestCase):
    """FR-4, FR-7, FR-12: starting, listing and ending interviews."""

    def test_start_requires_completed_profile(self):
        _, token = register()
        status, _, _ = call("POST", "/interviews", VALID_START, token)
        self.assertEqual(status, 409)

    def test_start_validates_options(self):
        _, token = user_with_profile()
        cases = {
            "language": {**VALID_START, "language": "de"},
            "voice": {**VALID_START, "voiceId": "robot"},
            "unknown level": {**VALID_START, "level": "guru"},
            "missing focus": {k: v for k, v in VALID_START.items() if k != "focus"},
            "retired taskId": {**VALID_START, "taskId": str(uuid.uuid4())},
        }
        for label, payload in cases.items():
            with self.subTest(case=label):
                status, _, _ = call("POST", "/interviews", payload, token)
                self.assertEqual(status, 400)

    def test_start_get_list_and_end(self):
        _, token = user_with_profile()
        status, started, _ = call("POST", "/interviews", VALID_START, token)
        self.assertEqual(status, 201)
        self.assertEqual(started["status"], "in_progress")
        self.assertEqual(started["scenarioVersion"], 2, "new sessions use the adaptive contract")
        self.assertEqual((started["level"], started["position"], started["focus"], started["language"]),
                         ("middle", "backend", "behavioral", "en"))
        iid = started["id"]

        status, fetched, _ = call("GET", f"/interviews/{iid}", token=token)
        self.assertEqual((status, fetched["id"]), (200, iid))

        status, page, _ = call("GET", "/interviews?page=1&pageSize=5", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["id"], iid)

        for path in (f"/interviews/{iid}/feedback", f"/interviews/{iid}/report.pdf"):
            with self.subTest(before_end=path):
                status, _, _ = call("GET", path, token=token)
                self.assertEqual(status, 404, "no report exists before any answer")

        status, ended, _ = call("POST", f"/interviews/{iid}/end", token=token)
        self.assertIn(status, (200, 202))
        # 202 means finalisation runs asynchronously (status "finalizing"); wait for the terminal state.
        deadline = time.monotonic() + 30
        while True:
            status, final, _ = call("GET", f"/interviews/{iid}", token=token)
            self.assertEqual(status, 200)
            if final["status"] != "finalizing" or time.monotonic() > deadline:
                break
            time.sleep(0.5)
        self.assertEqual(final["status"], "abandoned", "ending without answers must not produce a score")
        self.assertIsNotNone(final["endedAt"])

        status, _, _ = call("POST", f"/interviews/{iid}/end", token=token)
        self.assertLess(status, 500, "repeating End must be safe")
        status, _, _ = call("GET", f"/interviews/{iid}/report.pdf", token=token)
        self.assertEqual(status, 404, "abandoned interviews have no PDF")

    def test_pagination_bounds(self):
        _, token = register()
        for query in ("page=0", "page=abc", "pageSize=0", "pageSize=51"):
            with self.subTest(query=query):
                status, _, _ = call("GET", f"/interviews?{query}", token=token)
                self.assertEqual(status, 400)


@unittest.skipUnless(os.environ.get("MAHARYCH_LIVE_INTERVIEW"), "needs a completed live interview")
class T07_CompletedInterviewArtifacts(unittest.TestCase):
    """FR-10, FR-11, FR-12, FR-13: transcript, scores, recommendations, PDF."""

    @classmethod
    def setUpClass(cls):
        status, body, _ = call("POST", "/auth/login", {"email": os.environ["MAHARYCH_LIVE_EMAIL"],
                                                       "password": os.environ["MAHARYCH_LIVE_PASSWORD"]})
        assert status == 200, status
        cls.token = body["token"]
        cls.iid = os.environ["MAHARYCH_LIVE_INTERVIEW"]

    def test_interview_marked_completed(self):
        status, body, _ = call("GET", f"/interviews/{self.iid}", token=self.token)
        self.assertEqual((status, body["status"]), (200, "completed"))

    def test_feedback_contains_transcript_scores_and_advice(self):
        status, fb, _ = call("GET", f"/interviews/{self.iid}/feedback", token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(fb["score_scale"], 100)
        self.assertTrue(0 <= fb["overall_score"] <= 100)
        self.assertTrue(fb["summary"].strip() and fb["recommendation"].strip())
        self.assertTrue(fb["top_strengths"] and fb["top_weaknesses"])
        answered = [q for q in fb["questions"] if q.get("answer")]
        self.assertTrue(answered, "at least one transcribed answer is stored")
        for q in answered:
            self.assertTrue(q["question"].strip())
            self.assertTrue(0 <= q["score"] <= 100)
            self.assertTrue(q["comment"].strip())
        self.assertTrue(any(q.get("clarification") for q in fb["questions"]),
                        "the adaptive dialogue asked at least one follow-up")
        expected = round(sum(t["score"] for t in fb["topic_scores"]) / len(fb["topic_scores"]), 1)
        self.assertAlmostEqual(fb["overall_score"], expected, places=1,
                               msg="overall score is the mean of topic scores")

    def test_pdf_report_downloadable(self):
        status, pdf, headers = call("GET", f"/interviews/{self.iid}/report.pdf", token=self.token, raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "application/pdf")
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertGreater(len(pdf), 2048)


class T08_Performance(unittest.TestCase):
    """NFR-1/NFR-6 (responsiveness): latency budgets measured through Nginx."""

    def measure(self, fn, runs):
        samples = []
        for _ in range(runs):
            start = time.perf_counter()
            fn()
            samples.append((time.perf_counter() - start) * 1000)
        return samples

    def report(self, name, samples):
        print(f"\n    {name}: n={len(samples)} median={statistics.median(samples):.1f}ms "
              f"p95={percentile(samples, 95):.1f}ms max={max(samples):.1f}ms", end="")

    def test_health_latency_budget(self):
        samples = self.measure(lambda: call("GET", "/health"), 50)
        self.report("health", samples)
        self.assertLess(percentile(samples, 95), 150)

    def test_catalog_latency_budget(self):
        samples = self.measure(lambda: call("GET", "/interview-options"), 30)
        self.report("interview-options", samples)
        self.assertLess(percentile(samples, 95), 300)

    def test_login_latency_budget(self):
        email, _ = register()
        samples = self.measure(lambda: call("POST", "/auth/login",
                                            {"email": email, "password": STRONG_PASSWORD}), 10)
        self.report("login (bcrypt)", samples)
        self.assertLess(percentile(samples, 95), 1000)

    def test_start_interview_latency_budget(self):
        _, token = user_with_profile()
        samples = self.measure(lambda: call("POST", "/interviews", VALID_START, token), 10)
        self.report("start interview", samples)
        self.assertLess(percentile(samples, 95), 1000)


# --------------------------------------------------------------------------- NFR on the live stack
#
# T09/T10 answer questions, so every answer is transcribed and scored by the configured Gemini
# model: set MAHARYCH_LIVE_AI=1 only when voice_ai_service/.env has a real GEMINI_API_KEY.
# T11 restarts containers: set MAHARYCH_DESTRUCTIVE=1. T12 needs no flags.

LIVE_AI = os.environ.get("MAHARYCH_LIVE_AI", "").lower() in {"1", "true", "yes"}
DESTRUCTIVE = os.environ.get("MAHARYCH_DESTRUCTIVE", "").lower() in {"1", "true", "yes"}
try:
    import asyncio
    import ws_client
except ImportError:  # websockets missing: run with the repository .venv
    ws_client = None


def new_interview(token, body=None):
    status, created, _ = call("POST", "/interviews", body or VALID_START, token)
    assert status == 201, (status, created)
    return created["id"]


@unittest.skipUnless(LIVE_AI and ws_client, "needs MAHARYCH_LIVE_AI=1 (real Gemini) and websockets")
class T09_Reliability(unittest.TestCase):
    """NFR reliability (ТЗ 3.2): idempotent answers, stale questions, limits, reconnect, repeated end."""

    @classmethod
    def setUpClass(cls):
        cls.audio = ws_client.synthesize_answer().read_bytes()

    def setUp(self):
        _, self.token = user_with_profile()
        self.iid = new_interview(self.token)

    async def restored_question(self):
        socket, events = await ws_client.first_question(self.token, self.iid)
        await socket.close()
        return ws_client.current_question_id(events), events

    def test_reconnect_restores_last_saved_question(self):
        async def scenario():
            first, _ = await self.restored_question()
            again, events = await self.restored_question()
            return first, again, events
        first, again, events = asyncio.run(scenario())
        self.assertTrue(first)
        self.assertEqual(again, first, "reconnect shows the same saved question")
        self.assertTrue(any(e["type"] == "AI_TEXT" and e.get("text") for e in events), "question text resent")

    def test_resent_answer_creates_no_duplicate(self):
        async def scenario():
            socket, events = await ws_client.first_question(self.token, self.iid)
            q1 = ws_client.current_question_id(events)
            answer_id, after = await ws_client.send_answer(socket, q1, self.audio)
            q2 = ws_client.current_question_id(after)
            # Same answerId, same audio, same question: the browser retrying after a lost response.
            await socket.send(json.dumps({"type": "answer", "answerId": answer_id, "questionId": q1}))
            await socket.send(self.audio)
            replay = await ws_client.recv_until(socket, lambda e: e["type"] in {"TRANSCRIPTION", "ERROR", "BINARY"},
                                                timeout=60)
            await socket.close()
            restored, _ = await self.restored_question()
            return q1, q2, after, replay, restored
        q1, q2, after, replay, restored = asyncio.run(scenario())
        self.assertTrue(any(e["type"] == "TRANSCRIPTION" for e in after), "first answer transcribed")
        self.assertNotEqual(q2, q1, "the answer moved the dialogue to the follow-up")
        print(f"\n    resend response: {[e['type'] for e in replay]}", end="")
        self.assertFalse(any(e["type"] == "AI_TEXT" for e in replay), "resend must not produce another question")
        self.assertEqual(restored, q2, "resend did not change the saved dialogue position")

    def test_answer_to_stale_question_is_rejected(self):
        async def scenario():
            socket, events = await ws_client.first_question(self.token, self.iid)
            q1 = ws_client.current_question_id(events)
            _, after = await ws_client.send_answer(socket, q1, self.audio)
            q2 = ws_client.current_question_id(after)
            stale = {"type": "start_recording", "answerId": str(uuid.uuid4()), "questionId": q1}
            await socket.send(json.dumps(stale))
            reply = await ws_client.recv_until(socket, lambda e: e.get("stage") == "recording", timeout=60)
            await socket.close()
            restored, _ = await self.restored_question()
            return q2, reply, restored
        q2, reply, restored = asyncio.run(scenario())
        self.assertTrue(any(e["type"] == "ERROR" for e in reply), "stale question refused")
        self.assertFalse(any(e.get("stage") == "recording" for e in reply))
        self.assertEqual(restored, q2)

    def test_audio_over_8_mib_is_refused_without_losing_state(self):
        async def scenario():
            socket, events = await ws_client.first_question(self.token, self.iid)
            q1 = ws_client.current_question_id(events)
            command = {"answerId": str(uuid.uuid4()), "questionId": q1}
            await socket.send(json.dumps({**command, "type": "start_recording"}))
            await ws_client.recv_until(socket, lambda e: e.get("stage") == "recording")
            await socket.send(json.dumps({**command, "type": "answer"}))
            closed_code = None
            try:
                await socket.send(b"\x1a" * (8 * 1024 * 1024 + 1024))
                await asyncio.wait_for(socket.recv(), 30)
                while True:
                    await asyncio.wait_for(socket.recv(), 30)
            except ws_client.websockets.ConnectionClosed as closed:
                closed_code = closed.rcvd.code if closed.rcvd else None
            restored, _ = await self.restored_question()
            return q1, closed_code, restored
        q1, closed_code, restored = asyncio.run(scenario())
        self.assertEqual(closed_code, 1009, "server closes with 'message too big'")
        self.assertEqual(restored, q1, "the current question survives the refused upload")

    def test_audio_over_120_seconds_is_not_accepted(self):
        try:
            tone = ws_client.tone_webm(125, ws_client.FIXTURES / "tone-125s.webm").read_bytes()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        self.assertLess(len(tone), 8 * 1024 * 1024)

        async def scenario():
            socket, events = await ws_client.first_question(self.token, self.iid)
            q1 = ws_client.current_question_id(events)
            _, after = await ws_client.send_answer(socket, q1, tone)
            await socket.close()
            return after
        after = asyncio.run(scenario())
        self.assertTrue(any(e["type"] == "ERROR" for e in after), "overlong recording reported")
        self.assertFalse(any(e["type"] == "TRANSCRIPTION" for e in after), "overlong recording not evaluated")

    def test_repeated_end_keeps_the_result(self):
        async def answer_once():
            socket, events = await ws_client.first_question(self.token, self.iid)
            await ws_client.send_answer(socket, ws_client.current_question_id(events), self.audio)
            await socket.close()
        asyncio.run(answer_once())
        first = call("POST", f"/interviews/{self.iid}/end", token=self.token)
        _, before, _ = call("GET", f"/interviews/{self.iid}/feedback", token=self.token)
        second = call("POST", f"/interviews/{self.iid}/end", token=self.token)
        _, after, _ = call("GET", f"/interviews/{self.iid}/feedback", token=self.token)
        self.assertEqual(first[0], 200, first[1])
        self.assertLess(second[0], 500, second[1])
        self.assertEqual(before["overall_score"], after["overall_score"])
        self.assertEqual(len(before["questions"]), len(after["questions"]))
        self.assertTrue(before["partial"], "ended after one answer: partial report")


@unittest.skipUnless(LIVE_AI and ws_client, "needs MAHARYCH_LIVE_AI=1 (real Gemini) and websockets")
class T10_Concurrency(unittest.TestCase):
    """NFR scalability (ТЗ 3.5): answers from two tabs do not break the dialogue sequence."""

    def test_two_tabs_answer_the_same_question(self):
        _, token = user_with_profile()
        iid = new_interview(token)
        audio = ws_client.synthesize_answer().read_bytes()

        async def tab(question_id, answer_id):
            socket = await ws_client.connect(token, iid)
            await ws_client.recv_until(socket, ws_client.question_ready)
            command = {"answerId": answer_id, "questionId": question_id}
            await socket.send(json.dumps({**command, "type": "start_recording"}))
            await ws_client.recv_until(socket, lambda e: e.get("stage") == "recording" or e["type"] == "ERROR")
            return socket, command

        async def scenario():
            first, events = await ws_client.first_question(token, iid)
            q1 = ws_client.current_question_id(events)
            await first.close()
            (a, cmd_a), (b, cmd_b) = await tab(q1, str(uuid.uuid4())), await tab(q1, str(uuid.uuid4()))

            async def send(socket, command):
                await socket.send(json.dumps({**command, "type": "answer"}))
                await socket.send(audio)
                try:
                    return await ws_client.recv_until(socket, ws_client.question_ready, timeout=90)
                except (asyncio.TimeoutError, ws_client.websockets.ConnectionClosed):
                    return []
            results = await asyncio.gather(send(a, cmd_a), send(b, cmd_b))
            await a.close()
            await b.close()
            restored_socket, restored = await ws_client.first_question(token, iid)
            await restored_socket.close()
            return q1, results, restored
        q1, results, restored = asyncio.run(scenario())
        accepted = [r for r in results if any(e["type"] == "TRANSCRIPTION" for e in r)]
        print(f"\n    tab outcomes: {[[e['type'] for e in r][-3:] for r in results]}", end="")
        self.assertEqual(len(accepted), 1, "exactly one of the two answers is applied")
        update = next(e for e in reversed(restored) if e["type"] == "STAGE_UPDATE")
        self.assertNotEqual(update["questionId"], q1, "the dialogue advanced once")
        self.assertEqual(update.get("currentQuestion"), 1, "still on the first topic (follow-up), not skipped ahead")


@unittest.skipUnless(DESTRUCTIVE, "restarts containers: set MAHARYCH_DESTRUCTIVE=1")
class T11_Durability(unittest.TestCase):
    """Maintenance (ТЗ 3.3): a normal restart keeps profiles, history and results."""

    def test_data_survives_service_restart(self):
        import subprocess
        email, token = user_with_profile()
        iid = new_interview(token)
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        subprocess.run(["docker", "compose", "restart", "backend", "voice_ai"], cwd=root, check=True,
                       capture_output=True)
        deadline = time.time() + 120
        while time.time() < deadline:
            try:
                if call("GET", "/health")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(2)
        status, body, _ = call("POST", "/auth/login", {"email": email, "password": STRONG_PASSWORD})
        self.assertEqual(status, 200, "account survives")
        token = body["token"]
        status, profile, _ = call("GET", "/profile", token=token)
        self.assertEqual((status, profile["surname"]), (200, VALID_PROFILE["surname"]))
        status, interview, _ = call("GET", f"/interviews/{iid}", token=token)
        self.assertEqual((status, interview["id"]), (200, iid))
        live = os.environ.get("MAHARYCH_LIVE_INTERVIEW")
        if live and os.environ.get("MAHARYCH_LIVE_EMAIL"):
            status, owner, _ = call("POST", "/auth/login", {"email": os.environ["MAHARYCH_LIVE_EMAIL"],
                                                            "password": os.environ["MAHARYCH_LIVE_PASSWORD"]})
            status, _, _ = call("GET", f"/interviews/{live}/feedback", token=owner["token"])
            self.assertEqual(status, 200, "completed results survive")


class T12_SecretsAndTokens(unittest.TestCase):
    """NFR security (ТЗ 3.3): JWT lifetime 24 h; logs carry no tokens, hashes or API keys."""

    def test_jwt_lifetime_is_24_hours(self):
        _, token = register()
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
        self.assertEqual(payload["exp"] - payload["iat"], 24 * 3600)

    def test_logs_contain_no_secrets(self):
        import shutil
        import subprocess
        docker = shutil.which("docker")
        if not docker:
            self.skipTest("docker CLI not available")
        email, token = user_with_profile()
        call("POST", "/auth/login", {"email": email, "password": STRONG_PASSWORD})
        iid = new_interview(token)
        # A handshake attempt puts the one-time ticket into a request line, as the browser does.
        _, ticket, _ = call("POST", f"/interviews/{iid}/audio-ticket", token=token)
        call("GET", f"/interviews/{iid}/audio?ticket={ticket['ticket']}")
        call("GET", f"/interviews/{iid}?token={token}")
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        logs = subprocess.run([docker, "compose", "logs", "--no-color", "--since", "30m"], cwd=root,
                              capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        if not logs.strip():
            self.skipTest("no compose logs (stack not started with docker compose)")
        forbidden = {"JWT of this run": token, "password of this run": STRONG_PASSWORD,
                     "bcrypt hash": "$2a$", "bcrypt hash (2b)": "$2b$"}
        key = self._gemini_key(root)
        if key:
            forbidden["GEMINI_API_KEY"] = key
        for label, needle in forbidden.items():
            with self.subTest(secret=label):
                self.assertNotIn(needle, logs)
        import re
        self.assertIsNone(re.search(r"[?&](token|ticket)=[A-Za-z0-9._-]{16,}", logs),
                          "WebSocket query credentials are not logged")

    @staticmethod
    def _gemini_key(root):
        path = os.path.join(root, "voice_ai_service", ".env")
        if not os.path.isfile(path):
            return None
        for line in open(path, encoding="utf-8"):
            name, _, value = line.strip().partition("=")
            if name.strip().upper() == "GEMINI_API_KEY":
                value = value.strip().strip('"').strip("'")
                return value if len(value) > 12 and not value.lower().startswith(("your", "replace")) else None
        return None


if __name__ == "__main__":
    unittest.main(verbosity=2)
