"""Postman collection for the Maharych REST API, generated from one spec.

    python tests/postman/build_collection.py          # write the collection and environment JSON
    python tests/postman/build_collection.py --run    # replay the same requests and checks against a running stack

The backend must run without SMTP (`SMTP_HOST= docker compose up -d backend`): with email confirmation
on, registration returns 202 and a code by mail instead of a JWT.

The written files are imported into Postman (Import -> both JSON files) and run with the
Collection Runner on the "Maharych local" environment. --run checks the same flow, statuses
and captured variables without Postman, so the collection is known to be green before import.

Scope: REST API through Nginx only. The audio WebSocket and the Gemini path are not covered
here (tests/system/measure_latency.py and tests/llm_eval do that), and no request calls Gemini:
the interview is ended without answers, so it finishes as "abandoned".
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
import uuid

HERE = Path(__file__).resolve().parent
COLLECTION = HERE / "maharych.postman_collection.json"
ENVIRONMENT = HERE / "local.postman_environment.json"
BASE_URL = os.environ.get("MAHARYCH_BASE_URL", "http://127.0.0.1:8090").rstrip("/") + "/api/v1"
PASSWORD = "Postm4nTest!"

PROFILE = {
    "name": "Postman", "surname": "Tester", "phoneNumber": "+380671234567",
    "linkedinUrl": "https://linkedin.com/in/postman-tester", "githubUrl": "https://github.com/postman-tester",
    "yearsOfExperience": 3, "techStack": ["Go", "PostgreSQL", "go", "Docker"],
    "resume": "Backend engineer: Go services, PostgreSQL, RabbitMQ, Docker.",
}
START = {"level": "middle", "position": "backend", "focus": "behavioral", "language": "en", "voiceId": "anna"}


def _b64(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()


# Unsigned token ("alg": "none") for a user id that is not checked by signature: must be refused.
FORGED_JWT = f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64({'sub': 1, 'user_id': 1, 'exp': 4102444800})}."


def check(name: str, js: str, py):
    """A named Postman test (JavaScript body of pm.test) and the same assertion in Python."""
    return name, js, py


def get(data, path):
    for key in path.split("."):
        data = data[key]
    return data


# name, method, path, body, token var, expected status(es), budget ms, captures, setvars, checks, extra
FOLDERS = [
    ("01 Доступність", [
        dict(name="Health", method="GET", path="/health", status=200, checks=[
            check("Сервіс відповідає ok", "pm.expect(pm.response.json()).to.eql({status: 'ok'});",
                  lambda s, j, v: j == {"status": "ok"}),
        ]),
        dict(name="Каталог параметрів співбесіди", method="GET", path="/interview-options", status=200, budget=300,
             checks=[
                 check("Є рівні junior, middle, senior",
                       "const keys = pm.response.json().levels.map(i => i.key);\n"
                       "['junior', 'middle', 'senior'].forEach(k => pm.expect(keys).to.include(k));",
                       lambda s, j, v: {"junior", "middle", "senior"} <= {i["key"] for i in j["levels"]}),
             ]),
    ]),
    ("02 Реєстрація і вхід", [
        dict(name="Реєстрація власника", method="POST", path="/auth/register", status=201, budget=1000,
             setvars={"ownerEmail": "pm-owner-{ts}@example.com"},
             body={"email": "{{ownerEmail}}", "password": PASSWORD}, capture={"ownerToken": "token"}, checks=[
                 check("Відповідь містить JWT", "pm.expect(pm.response.json().token.split('.')).to.have.length(3);",
                       lambda s, j, v: len(j["token"].split(".")) == 3),
                 check("Користувач має лише id та email",
                       "pm.expect(Object.keys(pm.response.json().user).sort()).to.eql(['email', 'id']);",
                       lambda s, j, v: sorted(j["user"]) == ["email", "id"]),
                 check("Відповідь не розкриває пароль чи хеш",
                       "const t = pm.response.text().toLowerCase();\n"
                       "['password', '$2a$', '$2b$'].forEach(x => pm.expect(t).to.not.include(x));",
                       lambda s, j, v: not any(x in json.dumps(j).lower() for x in ("password", "$2a$", "$2b$"))),
             ]),
        dict(name="Повторна реєстрація (інший регістр)", method="POST", path="/auth/register", status=409,
             setvars={"ownerEmailUpper": "{{ownerEmail|upper}}"},
             body={"email": "{{ownerEmailUpper}}", "password": PASSWORD}),
        dict(name="Некоректна адреса", method="POST", path="/auth/register", status=400,
             body={"email": "not-an-email", "password": PASSWORD}),
        dict(name="Слабкий пароль", method="POST", path="/auth/register", status=400,
             body={"email": "pm-weak-{{$timestamp}}@example.com", "password": "1"}),
        dict(name="Вхід власника", method="POST", path="/auth/login", status=200, budget=1000,
             body={"email": "{{ownerEmail}}", "password": PASSWORD}, capture={"ownerToken": "token"}),
        dict(name="Вхід із неправильним паролем", method="POST", path="/auth/login", status=401,
             body={"email": "{{ownerEmail}}", "password": "Wrong123!"}, capture_text="wrongPasswordBody"),
        dict(name="Вхід неіснуючого користувача", method="POST", path="/auth/login", status=401,
             body={"email": "pm-ghost-{{$timestamp}}@example.com", "password": "Wrong123!"}, checks=[
                 check("Відповідь не розкриває, чи існує обліковий запис",
                       "pm.expect(pm.response.text()).to.eql(pm.collectionVariables.get('wrongPasswordBody'));",
                       lambda s, j, v: json.dumps(j) == v["wrongPasswordBody"]),
             ]),
        dict(name="Вхід через Google без токена", method="POST", path="/auth/google", status=400, body={}),
    ]),
    ("03 Профіль", [
        dict(name="Профіль нового користувача", method="GET", path="/profile", token="ownerToken", status=404),
        dict(name="Співбесіда без профілю", method="POST", path="/interviews", token="ownerToken", status=409,
             body=START),
        dict(name="Некоректний профіль (порожнє ім'я)", method="PUT", path="/profile", token="ownerToken",
             status=400, body={**PROFILE, "name": ""}),
        dict(name="Збереження профілю", method="PUT", path="/profile", token="ownerToken", status=200,
             body=PROFILE, checks=[
                 check("Дублікати технологій об'єднано",
                       "const s = pm.response.json().techStack.map(t => t.toLowerCase());\n"
                       "pm.expect(new Set(s).size).to.eql(s.length);",
                       lambda s, j, v: len({t.lower() for t in j["techStack"]}) == len(j["techStack"])),
             ]),
        dict(name="Отримання профілю", method="GET", path="/profile", token="ownerToken", status=200, checks=[
            check("Досвід збережено", "pm.expect(pm.response.json().yearsOfExperience).to.eql(3);",
                  lambda s, j, v: j["yearsOfExperience"] == 3),
        ]),
    ]),
    ("04 Співбесіда", [
        dict(name="Непідтримувана мова", method="POST", path="/interviews", token="ownerToken", status=400,
             body={**START, "language": "de"}),
        dict(name="Початок співбесіди", method="POST", path="/interviews", token="ownerToken", status=201,
             budget=1000, body=START, capture={"interviewId": "id"}, checks=[
                 check("Статус in_progress, адаптивний сценарій v2",
                       "const j = pm.response.json();\n"
                       "pm.expect(j.status).to.eql('in_progress');\npm.expect(j.scenarioVersion).to.eql(2);",
                       lambda s, j, v: j["status"] == "in_progress" and j["scenarioVersion"] == 2),
             ]),
        dict(name="Отримання співбесіди", method="GET", path="/interviews/{{interviewId}}", token="ownerToken",
             status=200, checks=[
                 check("Повернуто ту саму співбесіду",
                       "pm.expect(pm.response.json().id).to.eql(pm.collectionVariables.get('interviewId'));",
                       lambda s, j, v: j["id"] == v["interviewId"]),
             ]),
        dict(name="Історія співбесід", method="GET", path="/interviews?page=1&pageSize=5", token="ownerToken",
             status=200, checks=[
                 check("Співбесіда є в історії",
                       "pm.expect(pm.response.json().items.map(i => i.id))"
                       ".to.include(pm.collectionVariables.get('interviewId'));",
                       lambda s, j, v: v["interviewId"] in [i["id"] for i in j["items"]]),
             ]),
        dict(name="Некоректна пагінація", method="GET", path="/interviews?pageSize=51", token="ownerToken",
             status=400),
        dict(name="Квиток для аудіоканалу", method="POST", path="/interviews/{{interviewId}}/audio-ticket",
             token="ownerToken", status=200, checks=[
                 check("Квиток не коротший за 16 символів",
                       "pm.expect(pm.response.json().ticket.length).to.be.at.least(16);",
                       lambda s, j, v: len(j["ticket"]) >= 16),
             ]),
        dict(name="Звіт до відповідей відсутній", method="GET", path="/interviews/{{interviewId}}/feedback",
             token="ownerToken", status=404),
    ]),
    ("05 Контроль доступу", [
        dict(name="Профіль без токена", method="GET", path="/profile", status=401),
        dict(name="Непідписаний JWT (alg none)", method="GET", path="/profile", raw_token=FORGED_JWT, status=401),
        dict(name="Реєстрація стороннього користувача", method="POST", path="/auth/register", status=201,
             body={"email": "pm-intruder-{{$timestamp}}@example.com", "password": PASSWORD},
             capture={"intruderToken": "token"}),
        dict(name="Чужа співбесіда", method="GET", path="/interviews/{{interviewId}}", token="intruderToken",
             status=404),
        dict(name="Чужий PDF-звіт", method="GET", path="/interviews/{{interviewId}}/report.pdf",
             token="intruderToken", status=404),
        dict(name="Завершення чужої співбесіди", method="POST", path="/interviews/{{interviewId}}/end",
             token="intruderToken", status=404),
        dict(name="Чужа співбесіда відсутня в історії", method="GET", path="/interviews", token="intruderToken",
             status=200, checks=[
                 check("Історія не містить чужої співбесіди",
                       "pm.expect(pm.response.json().items.map(i => i.id))"
                       ".to.not.include(pm.collectionVariables.get('interviewId'));",
                       lambda s, j, v: v["interviewId"] not in [i["id"] for i in j["items"]]),
             ]),
    ]),
    ("06 Завершення і видалення", [
        dict(name="Завершення співбесіди", method="POST", path="/interviews/{{interviewId}}/end",
             token="ownerToken", status=[200, 202]),
        dict(name="Стан після завершення", method="GET", path="/interviews/{{interviewId}}", token="ownerToken",
             status=200, poll=True, checks=[
                 check("Співбесіда без відповідей не отримує оцінки (abandoned)",
                       "pm.expect(pm.response.json().status).to.eql('abandoned');",
                       lambda s, j, v: j["status"] == "abandoned"),
             ]),
        dict(name="PDF для перерваної співбесіди відсутній", method="GET",
             path="/interviews/{{interviewId}}/report.pdf", token="ownerToken", status=404),
        dict(name="Видалення співбесіди", method="DELETE", path="/interviews/{{interviewId}}", token="ownerToken",
             status=204),
        dict(name="Видалена співбесіда недоступна", method="GET", path="/interviews/{{interviewId}}",
             token="ownerToken", status=404),
    ]),
]


# --------------------------------------------------------------------------- Postman JSON

def _prerequest(item) -> list[str]:
    lines = []
    for var, template in (item.get("setvars") or {}).items():
        if template.endswith("|upper}}"):
            source = template[2:-len("|upper}}")]
            lines.append(f"pm.collectionVariables.set('{var}', pm.collectionVariables.get('{source}').toUpperCase());")
        else:
            expr = "'" + template.replace("{ts}", "' + Date.now() + '") + "'"
            lines.append(f"pm.collectionVariables.set('{var}', {expr});")
    if item.get("poll"):
        lines.append("if (!pm.collectionVariables.get('pollCount')) pm.collectionVariables.set('pollCount', 0);")
    return lines


def _tests(item) -> list[str]:
    statuses = item["status"] if isinstance(item["status"], list) else [item["status"]]
    lines = []
    body_checks = []
    if len(statuses) == 1:
        lines.append(f"pm.test('Статус {statuses[0]}', () => pm.response.to.have.status({statuses[0]}));")
    else:
        lines.append(f"pm.test('Статус {' або '.join(map(str, statuses))}', "
                     f"() => pm.expect(pm.response.code).to.be.oneOf({statuses}));")
    if item.get("budget"):
        lines.append(f"pm.test('Час відповіді до {item['budget']} мс', "
                     f"() => pm.expect(pm.response.responseTime).to.be.below({item['budget']}));")
    for var, path in (item.get("capture") or {}).items():
        accessor = "".join(f".{k}" for k in path.split("."))
        body_checks.append(f"pm.collectionVariables.set('{var}', pm.response.json(){accessor});")
    if item.get("capture_text"):
        body_checks.append(f"pm.collectionVariables.set('{item['capture_text']}', pm.response.text());")
    for name, js, _ in item.get("checks", []):
        body = "\n".join("    " + line for line in js.splitlines())
        body_checks.append(f"pm.test({json.dumps(name, ensure_ascii=False)}, () => {{\n{body}\n}});")
    if item.get("poll"):
        lines = [
            "const next = name => (pm.execution && pm.execution.setNextRequest)",
            "    ? pm.execution.setNextRequest(name) : postman.setNextRequest(name);",
            "const tries = Number(pm.collectionVariables.get('pollCount')) || 0;",
            "if (pm.response.code === 200 && pm.response.json().status === 'finalizing' && tries < 30) {",
            "    pm.collectionVariables.set('pollCount', tries + 1);",
            "    setTimeout(() => {}, 1000);",
            "    next(pm.info.requestName);",
            "} else {",
            "    pm.collectionVariables.set('pollCount', 0);",
            *("    " + line for line in "\n".join(lines + body_checks).splitlines()),
            "}",
        ]
        return lines
    return lines + body_checks


def _request(item) -> dict:
    path = item["path"].lstrip("/")
    raw_path, _, query = path.partition("?")
    url = {"raw": "{{baseUrl}}/" + path, "host": ["{{baseUrl}}"], "path": raw_path.split("/")}
    if query:
        url["query"] = [dict(zip(("key", "value"), kv.split("=", 1))) for kv in query.split("&")]
    request = {"method": item["method"], "header": [{"key": "Accept", "value": "application/json"}], "url": url}
    if "body" in item:
        request["header"].append({"key": "Content-Type", "value": "application/json"})
        request["body"] = {"mode": "raw", "raw": json.dumps(item["body"], ensure_ascii=False, indent=2),
                           "options": {"raw": {"language": "json"}}}
    if item.get("token"):
        request["auth"] = {"type": "bearer", "bearer": [{"key": "token", "value": "{{" + item["token"] + "}}",
                                                        "type": "string"}]}
    elif item.get("raw_token"):
        request["auth"] = {"type": "bearer", "bearer": [{"key": "token", "value": item["raw_token"],
                                                        "type": "string"}]}
    else:
        request["auth"] = {"type": "noauth"}
    return request


def build() -> tuple[dict, dict]:
    folders = []
    for folder, items in FOLDERS:
        entries = []
        for item in items:
            events = []
            pre = _prerequest(item)
            if pre:
                events.append({"listen": "prerequest", "script": {"type": "text/javascript", "exec": pre}})
            events.append({"listen": "test", "script": {"type": "text/javascript", "exec": _tests(item)}})
            entries.append({"name": item["name"], "event": events, "request": _request(item)})
        folders.append({"name": folder, "item": entries})
    variables = ["ownerEmail", "ownerEmailUpper", "ownerToken", "intruderToken", "interviewId",
                 "wrongPasswordBody", "pollCount"]
    collection = {
        "info": {"_postman_id": "6f0b8f3e-2c55-4d3f-9a3c-5b1d6a6a7e01", "name": "Maharych API",
                 "description": "Сценарій перевірки REST API Maharych через Nginx: доступність, реєстрація і вхід, "
                                "профіль, життєвий цикл співбесіди, контроль доступу, завершення і видалення. "
                                "Запускати в Collection Runner на оточенні «Maharych local» по порядку. Сервер застосунку має працювати "
                                "без SMTP (SMTP_HOST= docker compose up -d backend), інакше реєстрація вимагає коду з листа. "
                                "Згенеровано tests/postman/build_collection.py.",
                 "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
        "item": folders,
        "variable": [{"key": "baseUrl", "value": "http://localhost:8090/api/v1"}]
                    + [{"key": k, "value": ""} for k in variables],
    }
    environment = {
        "id": "a3d1e6b2-6f0e-4f7a-8f9d-0c6c2f1d7b10", "name": "Maharych local",
        "values": [{"key": "baseUrl", "value": "http://localhost:8090/api/v1", "type": "default", "enabled": True}],
        "_postman_variable_scope": "environment",
    }
    return collection, environment


# --------------------------------------------------------------------------- replay without Postman

def _subst(value, variables):
    if isinstance(value, dict):
        return {k: _subst(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_subst(v, variables) for v in value]
    if isinstance(value, str):
        value = value.replace("{{$timestamp}}", f"{int(time.time())}{uuid.uuid4().hex[:4]}")
        for key, val in variables.items():
            value = value.replace("{{" + key + "}}", str(val))
    return value


def _call(method, path, body, token):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(BASE_URL + path, data=data, method=method, headers=headers)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            status, payload = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, payload = exc.code, exc.read()
    elapsed = (time.perf_counter() - started) * 1000
    try:
        parsed = json.loads(payload) if payload else None
    except ValueError:
        parsed = None
    return status, parsed, payload.decode("utf-8", "replace"), elapsed


def run() -> int:
    variables: dict[str, str] = {}
    passed = failed = 0
    for folder, items in FOLDERS:
        print(folder)
        for item in items:
            for var, template in (item.get("setvars") or {}).items():
                if template.endswith("|upper}}"):
                    variables[var] = variables[template[2:-len("|upper}}")]].upper()
                else:
                    variables[var] = template.replace("{ts}", str(int(time.time() * 1000)))
            token = variables.get(item["token"]) if item.get("token") else item.get("raw_token")
            path = _subst(item["path"], variables)
            body = _subst(item.get("body"), variables) if "body" in item else None
            for _ in range(30 if item.get("poll") else 1):
                status, data, text, elapsed = _call(item["method"], path, body, token)
                if not (item.get("poll") and status == 200 and data and data.get("status") == "finalizing"):
                    break
                time.sleep(1)
            expected = item["status"] if isinstance(item["status"], list) else [item["status"]]
            results = [(f"статус {status} у {expected}", status in expected)]
            if item.get("budget"):
                results.append((f"{elapsed:.0f} мс < {item['budget']} мс", elapsed < item["budget"]))
            for var, key in (item.get("capture") or {}).items():
                variables[var] = get(data, key)
            if item.get("capture_text"):
                variables[item["capture_text"]] = json.dumps(data)
            for name, _, py in item.get("checks", []):
                try:
                    ok = bool(py(status, data, variables))
                except Exception as exc:  # noqa: BLE001 - report the failing check, keep going
                    ok, name = False, f"{name} ({exc!r})"
                results.append((name, ok))
            for name, ok in results:
                passed += ok
                failed += not ok
                print(f"  {'OK  ' if ok else 'FAIL'} {item['name']}: {name}")
    print(f"\n{passed} перевірок пройдено, {failed} не пройдено")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="store_true", help="replay the collection against the running stack")
    args = parser.parse_args()
    if args.run:
        return run()
    collection, environment = build()
    COLLECTION.write_text(json.dumps(collection, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ENVIRONMENT.write_text(json.dumps(environment, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {COLLECTION.relative_to(HERE.parents[1])} and {ENVIRONMENT.relative_to(HERE.parents[1])}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
