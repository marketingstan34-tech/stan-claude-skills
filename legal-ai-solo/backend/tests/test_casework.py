"""Deadline, threshold, the lawyer's case data, the draft with it and the attachments ZIP. SYNTHETIC data."""

import io
import json
import zipfile
from datetime import date

import pytest
from fastapi.testclient import TestClient

from legal_ai.cassation import casefile
from legal_ai.cassation.attachments import build_zip
from legal_ai.cassation.deadline import appeal_deadline, holidays, orthodox_easter, threshold_check
from legal_ai.cassation.draft import attached_labels, build_draft, to_text


@pytest.mark.parametrize("year,easter", [(2024, date(2024, 5, 5)), (2025, date(2025, 4, 20)), (2026, date(2026, 4, 12))])
def test_orthodox_easter(year, easter):
    assert orthodox_easter(year) == easter


def test_deadline_rules():
    assert date(2026, 12, 28) in holidays(2026)            # 26.12.2026 is a Saturday
    d = appeal_deadline(date(2026, 1, 31))                  # no 31 February: last day of the month
    assert d.nominal == date(2026, 2, 28) and d.last_day == date(2026, 3, 2) and d.moved
    d = appeal_deadline(date(2026, 3, 10))                  # 10.04.2026 is Good Friday
    assert d.last_day == date(2026, 4, 14)
    d = appeal_deadline(date(2026, 10, 3))
    assert d.last_day == date(2026, 11, 3) and not d.moved


def test_threshold():
    assert threshold_check(5000, "BGN", "граждански", False).ok is False
    assert threshold_check(5000.01, "BGN", "граждански", False).ok is True
    assert threshold_check(15000, "BGN", "търговски", False).ok is False
    assert threshold_check(11000, "EUR", "търговски", False).ok is True     # 21 514 лв.
    assert threshold_check(100, "BGN", "граждански", True).ok is True
    assert threshold_check(None, "BGN", "граждански", False).ok is None


RUN = {
    "appellate": {"label": "Апелативен съд Пловдив, Въззивно търговско дело № 899/2021, Решение от 14.03.2022"},
    "analysis": {"case_summary": "Казус.", "lower_instance": {"act": "", "date": "", "case": "", "court": ""},
                 "search": [], "holdings": [{"id": "H1", "summary": "Извод.", "quote": ""}],
                 "questions": [{"id": "Q1", "text": "Въпрос едно?", "kind": "материалноправен", "holding_ids": ["H1"], "ground": "т.1"},
                               {"id": "Q2", "text": "Въпрос две?", "kind": "процесуалноправен", "holding_ids": [], "ground": "т.1"},
                               {"id": "Q3", "text": "Въпрос три?", "kind": "материалноправен", "holding_ids": [], "ground": "т.3"}]},
    "holding_quotes": {},
    "assessments": [{"question_id": "Q2", "source_id": "A" * 32, "label": "Решение №1/01.01.2015 по дело №1/2014",
                     "url": "https://www.vks.bg/x", "chamber": "I т.о.", "relevant": True, "stance": "противоречи",
                     "vks_rule": "Правило.", "quote": {}}],
}


def test_question_ranking_and_defaults():
    assert casefile.rank_questions(RUN)[0] == "Q2"
    assert casefile.default_questions(RUN) == ["Q2"]


def test_form_parsing():
    data, err = casefile.parse_form({"served": "2026-10-01", "amount": "12 500,50", "currency": "EUR", "kind": "търговски",
                                     "property": "1", "client": "  Х ЕООД ", "questions": ["Q1", "Q9"]}, ["Q1", "Q2"])
    assert not err and data["amount"] == 12500.5 and data["currency"] == "EUR" and data["property"]
    assert data["client"] == "Х ЕООД" and data["questions"] == ["Q1"]
    assert casefile.parse_form({"served": "31.02.2026"}, [])[1]
    assert casefile.parse_form({"amount": "много"}, [])[1]


def test_hints_from_the_decision():
    text = "РЕШЕНИЕ № 125 гр. Пловдив ... сумата от 184 000 лева и 47 839,99 лв. лихва; 1000 € разноски"
    assert casefile.decision_number(text) == "125"
    assert casefile.suggest_amount(text) == (184000.0, "BGN")
    assert casefile.case_kind(RUN["appellate"]["label"]) == "търговски"


def test_draft_uses_the_lawyers_data():
    case = {"client": "Х ЕООД", "client_id": "123", "client_address": "гр. Пловдив", "lawyer": "А. Б.",
            "lawyer_address": "гр. Пловдив, ул. 1", "questions": ["Q2"]}
    text = to_text(build_draft(RUN, case, "125"))
    assert "Решение № 125/14.03.2022" in text and "От Х ЕООД, ЕГН/ЕИК 123, гр. Пловдив – чрез адв. А. Б." in text
    assert "Въпрос две?" in text and "Въпрос едно?" not in text and "(адв. А. Б.)" in text
    assert attached_labels(RUN, case) == [("Решение №1/01.01.2015 по дело №1/2014", "A" * 32, "https://www.vks.bg/x")]
    assert attached_labels(RUN, {"questions": ["Q1"]}) == []


def test_attachments_zip_uses_fetch_and_lists_missing():
    items = [("Решение №1/01.01.2015 по дело №1/2014", "A" * 32, "https://www.vks.bg/x"),
             ("Решение №2", "B" * 32, "https://www.vks.bg/y")]
    body, written, missing = build_zip(items, None, lambda sid: "Текст на решението.\nВтори абзац." if sid == "A" * 32 else None)
    z = zipfile.ZipFile(io.BytesIO(body))
    names = z.namelist()
    assert written == 1 and len(missing) == 1 and "ЛИПСВАЩИ.txt" in names
    assert "Решение №2" in z.read("ЛИПСВАЩИ.txt").decode()
    assert any(n.endswith(".docx") for n in names)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused@127.0.0.1/unused")
    monkeypatch.setenv("PRIVATE_STORAGE_PATH", str(tmp_path))
    for v in ("APP_PASSWORD", "RAILWAY_ENVIRONMENT", "APP_REQUIRE_LOGIN"):
        monkeypatch.delenv(v, raising=False)
    d = tmp_path / "runs" / "20260102030405"
    d.mkdir(parents=True)
    run = {**RUN, "searches": [], "skipped": [], "usage": {"calls": 1, "input_tokens": 1, "output_tokens": 1},
           "models": {"analysis": "m"}, "prompt_version": "x", "created_at": "2026-01-02T03:04:05+00:00",
           "cutoff": "2022-01-01"}
    (d / "run.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
    (d / "appellate.txt").write_text("РЕШЕНИЕ № 125 гр. Пловдив, сумата от 184 000 лева", encoding="utf-8")
    from legal_ai.web.app import create_app
    return TestClient(create_app(), base_url="http://127.0.0.1"), d


def test_case_form_saves_and_feeds_the_draft(client):
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    r = c.post("/runs/20260102030405/case", data={"served": "2026-10-03", "amount": "184000", "kind": "търговски",
                                                  "client": "Х ЕООД", "lawyer": "А. Б.", "questions": ["Q2"]},
               headers=h, follow_redirects=False)
    assert r.status_code == 303 and "saved=1" in r.headers["location"]
    saved = json.loads((d / "case.json").read_text(encoding="utf-8"))
    assert saved["questions"] == ["Q2"] and saved["client"] == "Х ЕООД"
    page = c.get("/runs/20260102030405").text
    assert "Последен ден за жалбата: 03.11.2026" in page and "над 20 000 лв." in page
    draft = c.get("/runs/20260102030405/draft").text
    assert "Х ЕООД" in draft and "Решение № 125/14.03.2022" in draft
    r = c.post("/runs/20260102030405/case", data={"served": "2026-10-03"}, headers=h, follow_redirects=False)
    assert "error=" in r.headers["location"]          # no question kept
    assert c.post("/runs/20260102030405/case", data={}, headers={"origin": "http://evil.example"}).status_code == 403


# the appeal draft (one AI call; a fake AI here)

class FakeAI:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []
        self.config = type("C", (), {"analysis_model": "fake-model"})()
        self.usage = type("U", (), {"calls": 1, "input_tokens": 10, "output_tokens": 5})()

    def structured(self, **kw):
        self.prompts.append(kw["user"])
        return self.answer


APPELLATE = "РЕШЕНИЕ № 125 гр. Пловдив. Съдът приема, че банката правилно е отнесла плащането към главницата."
ANSWER = {
    "intro": "Считам Решение № 125 за неправилно – в нарушение на материалния закон.",
    "grounds": [
        {"kind": "материален закон", "holding_ids": ["H1"],
         "paragraphs": ["За да постанови решението, въззивният съд е приел, че „банката правилно е отнесла плащането "
                        "към главницата“.", "Неправилно отнасяне на плащането. Резонно можем да си зададем въпроса защо."],
         "vks_labels": ["Решение №1/01.01.2015 по дело №1/2014", "Решение №999/01.01.2020 по дело №9/2019"]},
        {"kind": "процесуални правила", "holding_ids": [],
         "paragraphs": ["Съдът е приел, че „текст, който го няма никъде в документите по делото и е измислен“."],
         "vks_labels": []}],
    "closing": "С оглед гореизложеното, решението следва да бъде отменено.",
    "petitum_scope": "в частта", "petitum_part": "е отхвърлен искът", "petitum_request": "да уважите иска"}


def test_appeal_checks_quotes_and_vks_labels():
    from legal_ai.cassation.appeal import UNVERIFIED, build_appeal, generate
    ai = FakeAI(ANSWER)
    appeal = generate(ai, RUN, APPELLATE, ["Q2"], context_docs=[("parva.txt", "Първа инстанция.")],
                      style_docs=[("obrazec.pdf", "Уважаеми съдии, резонно можем да се запитаме.")])
    g1, g2 = appeal["grounds"]
    assert UNVERIFIED not in g1["paragraphs"][0] and UNVERIFIED in g2["paragraphs"][0]   # quote not in any document
    assert appeal["unverified_quotes"] == 1
    assert g1["vks_labels"] == ["Решение №1/01.01.2015 по дело №1/2014"]           # only from the report
    assert g1["dropped_labels"] == ["Решение №999/01.01.2020 по дело №9/2019"]
    prompt = ai.prompts[0]
    assert "Въпрос две?" in prompt and "Въпрос едно?" not in prompt
    assert "ОБРАЗЕЦ НА СТИЛА НА АДВОКАТА: obrazec.pdf" in prompt and "parva.txt" in prompt
    assert appeal["style_names"] == ["obrazec.pdf"] and appeal["context_names"] == ["parva.txt"]
    text = to_text(build_appeal(RUN, appeal, {"client": "Х ЕООД", "opponent": "Банка АД", "lawyer": "А. Б."}, "125", 1))
    assert "КАСАЦИОННА ЖАЛБА" in text and "срещу Банка АД" in text and "Решение № 125/14.03.2022" in text
    assert "в частта, с която е отхвърлен искът" in text and "Считам Решение № 125 за неправилно" in text
    assert "I. За да постанови решението" in text and "II. Съдът е приел" in text
    assert "Решение №999" not in text and "С оглед гореизложеното" in text
    assert "В този смисъл е и Решение №1/01.01.2015" in text          # listed but not cited in the text
    assert "Копия на цитираните решения на ВКС (1 бр.)" in text


def test_appeal_v1_still_renders():
    from legal_ai.cassation.appeal import build_appeal
    old = {"grounds": [{"kind": "материален закон", "holding_ids": [], "title": "Стар формат", "quote": "цитат",
                        "quote_status": "text_verified", "complaint": "Порок.", "argument": "Довод.", "vks_labels": []}],
           "petitum_scope": "изцяло", "petitum_part": "", "petitum_request": "да уважите иска"}
    text = to_text(build_appeal(RUN, old, {}, "125"))
    assert "I. Стар формат (нарушение на материалния закон)" in text and "чл. 281, т. 3 ГПК" in text


def test_scanned_pdf_is_accepted_for_later_ocr(monkeypatch):
    import legal_ai.upload as up
    monkeypatch.setattr(up, "ocr_available", lambda: True)
    monkeypatch.setattr(up, "extract_text", lambda body, ct: type("T", (), {"text": "", "fmt": "pdf", "warnings": []})())
    assert up.read_upload("scan.pdf", b"%PDF-1.4", ocr=False)[1] == "pdf-scan"
    monkeypatch.setattr(up, "ocr_pdf", lambda body: "Решение Хе 125 " + "текст на решението " * 30)
    text, fmt, warnings = up.read_upload("scan.pdf", b"%PDF-1.4")
    assert fmt == "pdf-ocr" and "Решение № 125" in text and warnings == [up.OCR_NOTE]


def test_case_documents_and_style_samples(client, monkeypatch):
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    body = ("Протокол от открито съдебно заседание, разпит на свидетел. " * 10).encode()
    r = c.post("/runs/20260102030405/docs", files=[("files", ("protokol.txt", body, "text/plain"))], headers=h,
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/appeal#docs")
    page = c.get("/runs/20260102030405/appeal").text
    assert "protokol.txt" in page and "Няма образци на стила" in page
    from legal_ai.web.casedocs import case_docs, style_samples
    items = case_docs(d.parent.parent, "20260102030405").items()
    assert "protokol.txt" in case_docs(d.parent.parent, "20260102030405").texts()[0][0]
    c.post(f"/runs/20260102030405/docs/{items[0]['id']}/delete", headers=h)
    assert case_docs(d.parent.parent, "20260102030405").items() == []
    r = c.post("/style", files=[("files", ("obrazec.txt", body, "text/plain"))], headers=h, follow_redirects=False)
    assert r.headers["location"] == "/documents#style"
    assert "obrazec.txt" in c.get("/documents").text and len(style_samples(d.parent.parent).items()) == 1
    r = c.post("/style", files=[("files", ("x.doc", b"x", "application/msword"))], headers=h, follow_redirects=False)
    assert "doc_error=" in r.headers["location"]
    assert c.post("/style", files=[("files", ("a.txt", body, "text/plain"))],
                  headers={"origin": "http://evil.example"}).status_code == 403


def test_appeal_routes_and_status(client, monkeypatch):
    import legal_ai.web.jobs as jobs
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    assert "Напиши жалбата с AI" in c.get("/runs/20260102030405/appeal").text
    started = []
    monkeypatch.setattr(jobs.JobRunner, "_run", lambda self, job: started.append(job.params))
    r = c.post("/runs/20260102030405/appeal", headers=h, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/jobs/") and started[0]["mode"] == "appeal"
    from legal_ai.cassation.appeal import generate
    (d / "appeal.json").write_text(json.dumps(generate(FakeAI(ANSWER), RUN, APPELLATE, ["Q2"]), ensure_ascii=False),
                                   encoding="utf-8")
    page = c.get("/runs/20260102030405/appeal").text
    assert "КАСАЦИОННА ЖАЛБА" in page and "Неправилно отнасяне на плащането" in page and "Какво чете AI" in page
    assert c.get("/runs/20260102030405/appeal.docx").status_code == 200
    # status
    assert c.post("/runs/20260102030405/status", data={"status": "в работа"}, headers=h,
                  follow_redirects=False).status_code == 303
    assert json.loads((d / "case.json").read_text(encoding="utf-8"))["status"] == "в работа"
    reports = c.get("/reports?status=" + "в работа").text
    assert "в работа · 1" in reports
    assert "в.т. 899/2021" in reports or "899/2021" in reports
    assert "899/2021" not in c.get("/reports?status=" + "приключен").text.split("all-reports")[1]


def test_other_documents_go_with_the_decision(client, monkeypatch):
    import legal_ai.web.jobs as jobs
    c, d = client
    started = []

    def fake_run(self, job):
        started.append(job.params)
        job.status = "done"

    monkeypatch.setattr(jobs.JobRunner, "_run", fake_run)
    doc = ("Въззивният съд приема, че искът е неоснователен. " * 10).encode()
    first = ("Първоинстанционният съд уважава иска изцяло. " * 10).encode()
    r = c.post("/analyze", data={"text": "Бележки.", "mode": "ai"},
               files=[("document", ("reshenie.txt", doc, "text/plain")),
                      ("extra", ("parva.txt", first, "text/plain")), ("extra", ("zhalba.txt", first, "text/plain"))],
               headers={"origin": "http://127.0.0.1"}, follow_redirects=False)
    assert r.status_code == 303
    p = started[0]
    assert [e["filename"] for e in p["extras"]] == ["parva.txt", "zhalba.txt"] and p["notes"] == "Бележки."
    runner = jobs.JobRunner(d.parent, d.parent.parent / "traces")
    assert runner._extras(p)[0][1].startswith("Първоинстанционният съд")
    # documents alone, without the decision, are refused
    r = c.post("/analyze", data={"mode": "ai"}, files=[("extra", ("parva.txt", first, "text/plain"))],
               headers={"origin": "http://127.0.0.1"})
    assert r.status_code == 400


def test_failed_report_can_be_run_again(client, monkeypatch):
    """A failed report is offered again with the same documents: on its job page, and on the new-case
    page after a restart (from errors.log), until a report has been made since."""
    import legal_ai.web.jobs as jobs
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    started = []

    def failing_run(self, job):
        started.append(job.params)
        self._fail(job, RuntimeError("DiskFull: No space left on device"))

    monkeypatch.setattr(jobs.JobRunner, "_run", failing_run)
    doc = ("Въззивният съд приема, че искът е неоснователен. " * 10).encode()
    r = c.post("/analyze", data={"mode": "ai"}, files=[("document", ("reshenie.txt", doc, "text/plain"))],
               headers=h, follow_redirects=False)
    job_url = r.headers["location"]
    page = c.get(job_url).text
    assert "Справката не успя" in page and "DiskFull" in page and f"{job_url}/retry" in page
    assert c.post(f"{job_url}/retry", headers={"origin": "http://evil.example"}).status_code == 403
    r = c.post(f"{job_url}/retry", headers=h, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] != job_url and started[1] == started[0]
    # after a restart the jobs in memory are gone; the new-case page offers the last failed one
    from legal_ai.web import app as web_app
    c2 = type(c)(web_app.create_app(), base_url="http://127.0.0.1")
    assert c2.get(job_url).status_code == 404
    page = c2.get("/analyze").text
    assert "Последната справка не успя" in page and "reshenie.txt" in page and "Платена е" in page
    assert 'name="extra" multiple data-accumulate data-max="5"' in page and 'href="/pleadings"' in page
    r = c2.post("/analyze/retry-last", headers=h, follow_redirects=False)
    assert r.status_code == 303 and started[2]["file"] == started[0]["file"]
    # a report made since: nothing to offer; a removed upload: nothing to offer
    (d / "run.json").write_text(json.dumps({**json.loads((d / "run.json").read_text(encoding="utf-8")),
                                            "created_at": "2999-01-01T00:00:00+00:00"}), encoding="utf-8")
    assert "Последната справка не успя" not in c2.get("/analyze").text
    (d.parent.parent / started[0]["file"]).unlink()
    assert c2.post("/analyze/retry-last", headers=h).status_code == 404

def test_report_case_goes_to_an_administrative_penal_answer(client):
    """From the report's answer page: a new answer before the administrative court with the decision, the other
    documents and the case data of the report, nothing uploaded again."""
    from legal_ai.cassation import pleadings as PL
    from legal_ai.cassation.casefile import save_case
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    storage = d.parent.parent
    save_case(d, {"client": "Иван Иванов", "lawyer": "Петров", "opponent": "ОДМВР – Пловдив"})
    (d / "context.json").write_text(json.dumps([{"name": "parva.txt", "text": "Първоинстанционно решение."}],
                                               ensure_ascii=False), encoding="utf-8")
    page = c.get("/runs/20260102030405/filing/otgovor").text
    assert "/runs/20260102030405/to-pleading/otgovor_kasacionna_an" in page and "Върховния касационен съд" in page
    assert "/runs/20260102030405/to-pleading/otgovor_vazzivna" in page
    assert c.post("/runs/20260102030405/to-pleading/otgovor_kasacionna_an",
                  headers={"origin": "http://evil.example"}).status_code == 403
    assert c.post("/runs/20260102030405/to-pleading/nyama", headers=h).status_code == 404
    r = c.post("/runs/20260102030405/to-pleading/otgovor_kasacionna_an", headers=h, follow_redirects=False)
    pid = r.headers["location"].split("/")[2].split("#")[0]
    item = PL.load(storage, pid)
    assert item["kind"] == "otgovor_kasacionna_an" and item["client"] == "Иван Иванов" and item["lawyer"] == "Петров"
    assert item["title"].startswith("Апелативен съд Пловдив")
    names = [x["filename"] for x in PL.docs(storage, pid).items()]
    assert len(names) == 2 and names[1] == "parva.txt"

def test_report_for_an_answer_to_an_appeal(client, monkeypatch):
    """Справка for a filing: the appellant's complaints as points, the practice of the database judged
    in our favour / against us with a verbatim quote, then the draft written from that report."""
    import legal_ai.web.jobs as jobs
    from legal_ai.cassation import pleadings as PL
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    storage = d.parent.parent
    pid = PL.create(storage, "otgovor_vazzivna", {"court": "Районен съд – Пловдив", "upper_court": "Окръжен съд – Пловдив"})
    appeal = ("ВЪЗЗИВНА ЖАЛБА\nот Банка АД срещу решението на районния съд. Съдът неправилно е приел, че "
              "вземането е погасено по давност. " * 8)
    PL.docs(storage, pid).add("zhalba.txt", appeal.encode(), appeal)
    passage = ("Погасителната давност започва да тече от датата на изискуемостта на вземането, а не от "
               "датата на поканата, когато падежът е уговорен в договора.")
    monkeypatch.setattr(PL, "find_practice", lambda conn, issues, cutoff, limit=12: [
        {"label": "Решение №5/01.02.2020 по дело №5/2019", "url": "https://www.vks.bg/x", "passages": [passage]},
        {"label": "Решение №6/01.02.2021 по дело №6/2020", "url": "", "passages": ["Друг въпрос изобщо. " * 10]}])

    class Fake:
        def __init__(self):
            self.prompts = []
            self.config = type("C", (), {"analysis_model": "big", "light_model": "small", "assess_effort": "low",
                                         "stance_model": "mid", "stance_effort": "low"})()
            self.usage = type("U", (), {"calls": 3, "input_tokens": 10, "output_tokens": 5, "by_model": {}})()

        def structured(self, **kw):
            self.prompts.append(kw)
            if kw["schema_name"] == "report_points":
                return {"points": [{"text": "Давността за вземането", "opponent": "Вземането не е погасено",
                                    "our_position": "Давността е изтекла", "word_sets": [["давност", "изискуемост"]]}]}
            if kw["schema_name"] == "report_point":
                return {"acts": [
                    {"label": "Решение №5/01.02.2020 по дело №5/2019", "stance": "в наша полза", "reason": "Подкрепя.",
                     "quote": "Погасителната давност започва да тече от датата на изискуемостта на вземането"},
                    {"label": "Решение №6/01.02.2021 по дело №6/2020", "stance": "против нас", "reason": "Обратно.",
                     "quote": "Този текст го няма в мотивите на решението изобщо, измислен е"},
                    {"label": "Решение №99/2099 – не е дадено", "stance": "в наша полза", "reason": "", "quote": ""}]}
            return {"intro": "Въззивната жалба е неоснователна.",
                    "sections": [{"title": "По давността", "paragraphs": ["Вземането е погасено."],
                                  "vks_labels": ["Решение №5/01.02.2020 по дело №5/2019"]}],
                    "petitum": "да потвърдите решението", "claim_value": "", "evidence": [], "closing": "Моля."}

    ai = Fake()
    item = PL.load(storage, pid)
    report = PL.make_report(ai, "otgovor_vazzivna", item, PL.docs(storage, pid).read_all(), conn=object())
    assert [x["model"] for x in ai.prompts] == ["small", "mid"]
    assert "защитава първоинстанционното решение" in ai.prompts[0]["user"] and "ОСНОВНИЯТ ДОКУМЕНТ: въззивна жалба" in ai.prompts[0]["user"]
    acts = report["points"][0]["practice"]
    assert [a["stance"] for a in acts] == ["в наша полза", "против нас"]     # the invented label is dropped
    assert acts[0]["quote"].startswith("Погасителната давност") and acts[1]["quote"] == ""   # unverified quote dropped
    PL.save_report(storage, pid, report)
    page = c.get(f"/pleadings/{pid}").text
    assert "Справка за отговор на въззивна жалба" in page and "в наша полза" in page and "Давността за вземането" in page
    assert f"/pleadings/{pid}/report" in page and "3. Напиши с AI" in page and "Първо качете" not in page
    # the draft is written from the report: no new search, the stance is given to the writer
    ai2 = Fake()
    draft = PL.generate(ai2, "otgovor_vazzivna", item, PL.docs(storage, pid).read_all(), conn=None, report=report)
    assert [x["schema_name"] for x in ai2.prompts] == ["pleading"]
    u = ai2.prompts[0]["user"]
    assert "СПРАВКА: ТОЧКИТЕ НА СПОРА" in u and "[в наша полза]" in u and "[против нас]" in u
    assert draft["sections"][0]["vks_labels"] == ["Решение №5/01.02.2020 по дело №5/2019"]
    # the route starts the job
    started = []
    monkeypatch.setattr(jobs.JobRunner, "_run", lambda self, job: started.append(job.params))
    assert c.post(f"/pleadings/{pid}/report", headers=h, follow_redirects=False).status_code == 303
    assert started == [{"mode": "pleading_report", "pleading_id": pid}]
    assert c.post(f"/pleadings/{pid}/report", headers={"origin": "http://evil.example"}).status_code == 403
    # no appeal uploaded: refused before any AI call
    pid2 = PL.create(storage, "otgovor_vazzivna", {})
    ai3 = Fake()
    with pytest.raises(ValueError, match="въззивна жалба"):
        PL.make_report(ai3, "otgovor_vazzivna", PL.load(storage, pid2), [], conn=None)
    assert ai3.prompts == []

def test_main_document_whatever_its_heading(client, monkeypatch):
    """14.12.2026: an appeal uploaded five times "did not come out" – its heading was not recognised, so the
    report and the draft stopped. The file of the main field is the main document; the page lets the lawyer
    mark another one; spaced-out headings are recognised."""
    import legal_ai.web.jobs as jobs
    from legal_ai.cassation import pleadings as PL
    from legal_ai.web.casedocs import classify
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    storage = d.parent.parent
    assert classify("ДО ОКРЪЖЕН СЪД – ПЛОВДИВ\nВ Ъ З З И В Н А   Ж А Л Б А\nот Иван")[0] == "въззивна жалба"
    assert classify("И С К О В А  М О Л Б А\nот Иван")[0] == "искова молба"
    monkeypatch.setattr(jobs.JobRunner, "_run", lambda self, job: None)
    odd = ("Уважаеми окръжни съдии, обжалваме изцяло постановеното решение, защото съдът е сгрешил. " * 8).encode()
    other = ("РЕШЕНИЕ\nРайонен съд – Пловдив отхвърля иска. " + "Вземането е погасено. " * 30).encode()
    r = c.post("/analyze", data={"goal": "otgovor_vazzivna"},
               files=[("document", ("zhalba_bez_zaglavie.txt", odd, "text/plain")),
                      ("extra", ("reshenie.txt", other, "text/plain"))], headers=h, follow_redirects=False)
    pid = r.headers["location"].split("/")[2].split("#")[0]
    items = PL.docs(storage, pid).items()
    assert [x["filename"] for x in items if x.get("main")] == ["zhalba_bez_zaglavie.txt"]
    main, others = PL.split_docs("otgovor_vazzivna", PL.docs(storage, pid).read_all())
    assert main and "zhalba_bez_zaglavie.txt" in main[0] and len(others) == 1
    page = c.get(f"/pleadings/{pid}").text
    assert "основен</span>" in page and "Основен документ" in page
    # another document of the same kind, no main mark: the page says so; "основен" fixes it
    pid2 = PL.create(storage, "otgovor_vazzivna", {})
    item = PL.docs(storage, pid2).add("bez_zaglavie.txt", odd, odd.decode())
    page2 = c.get(f"/pleadings/{pid2}").text
    assert "Не виждам кой файл е „въззивна жалба“" in page2 and f"/docs/{item['id']}/main" in page2
    with pytest.raises(ValueError, match="натиснете „основен“"):
        PL.make_report(type("A", (), {"config": None})(), "otgovor_vazzivna", PL.load(storage, pid2),
                       PL.docs(storage, pid2).read_all(), conn=None)
    assert c.post(f"/pleadings/{pid2}/docs/{item['id']}/main", headers={"origin": "http://evil.example"}).status_code == 403
    assert c.post(f"/pleadings/{pid2}/docs/{item['id']}/main", headers=h, follow_redirects=False).status_code == 303
    assert PL.split_docs("otgovor_vazzivna", PL.docs(storage, pid2).read_all())[0] is not None

def test_context_documents_in_the_prompts():
    from legal_ai.cassation import prompts as P
    from legal_ai.cassation.appeal import appeal_prompt
    block = P.context_block([("parva.txt", "А" * 50_000), ("b.txt", "Б" * 80_000)])
    assert block.count("ДРУГ ДОКУМЕНТ ПО ДЕЛОТО") == 2 and "съкратено" in block
    assert len(block) < P.CONTEXT_MAX_TOTAL + 1000
    prompt = appeal_prompt(RUN, "Решение.", None, [("parva.txt", "Първа инстанция.")])
    assert "ДРУГ ДОКУМЕНТ ПО ДЕЛОТО: parva.txt" in prompt and "Първа инстанция." in prompt


def test_cost_estimate():
    from legal_ai.ai.pricing import cost_usd
    measured = {"gpt-5.5-2026-04-23": [52217, 9652], "gpt-5.4-mini-2026-03-17": [113926, 15665]}
    assert round(cost_usd(measured), 2) == 0.71
    assert cost_usd({"unknown-model": [1, 1]}) is None


def test_form_shows_the_cost(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr("legal_ai.web.app.connect", lambda url: (_ for _ in ()).throw(
        __import__("psycopg").OperationalError("no db")))
    page = c.get("/analyze").text
    assert "С AI приблизително: справка 1.00–1.40 $" in page and "10 ¢" not in page


def test_empty_number_and_year_from_the_browser(client, monkeypatch):
    """Browsers send empty fields as "": that must not fail when a document is given."""
    import legal_ai.web.jobs as jobs
    c, _ = client
    started = []

    def fake_run(self, job):
        started.append(job.params)
        job.status = "done"

    monkeypatch.setattr(jobs.JobRunner, "_run", fake_run)
    doc = ("Въззивният съд приема, че искът е неоснователен. " * 10).encode()
    h = {"origin": "http://127.0.0.1"}
    r = c.post("/analyze", data={"court": "", "case": "", "year": "", "case_type": "", "until": "", "mode": "ai",
                                 "text": "Бележки."}, files={"document": ("r.txt", doc, "text/plain")},
               headers=h, follow_redirects=False)
    assert r.status_code == 303 and started[0]["case"] is None and started[0]["year"] is None
    r = c.post("/analyze", data={"court": "as-plovdiv", "case": "abc", "year": "2021"}, headers=h)
    assert r.status_code == 400 and "число" in r.text
    r = c.post("/analyze", data={"court": "as-plovdiv", "case": "899", "year": "2021", "mode": "noai"},
               headers=h, follow_redirects=False)
    assert r.status_code == 303 and started[-1]["case"] == 899 and started[-1]["year"] == 2021


# fixes after the first real case (03.10.2026)

def test_vks_case_of_another_kind_or_earlier_is_not_linked():
    from legal_ai.tracing import vks_case_mismatch
    acts = [{"date": "01.06.2026"}, {"date": "05.08.2026"}]
    assert "друг вид" in vks_case_mismatch("тър.", acts, "Въззивно гражданско дело", date(2026, 8, 3))
    assert "преди въззивното решение" in vks_case_mismatch("гр.", acts, "Въззивно гражданско дело", date(2026, 8, 3))
    assert vks_case_mismatch("гр.", [{"date": "05.09.2026"}], "Въззивно гражданско дело", date(2026, 8, 3)) == ""
    assert vks_case_mismatch("тър.", [], "", None) == ""


def test_standard_label_from_the_decision_heading():
    from legal_ai.cassation.labels import appellate_label, standard_label
    text = ("Рег.№ 163 / 03.08.2026\nРЕШЕНИЕ\nгр. Пловдив\nВ ИМЕТО НА НАРОДА\nАПЕЛАТИВЕН СЪД – ПЛОВДИВ, "
            "2-РИ ГРАЖДАНСКИ СЪСТАВ ... Въззивно гражданско дело № 20255000500553 по описа за 2025 година")
    assert standard_label(text) == "Апелативен съд Пловдив, Въззивно гражданско дело № 553/2025, Решение от 03.08.2026"
    assert casefile.decision_number(text) == "163"
    assert appellate_label("Апелативен съд X, ...", None) == "Апелативен съд X, ..."   # not a document: kept


def test_draft_does_not_repeat_holdings():
    run = json.loads(json.dumps(RUN))
    run["analysis"]["questions"][1]["holding_ids"] = ["H1"]
    text = to_text(build_draft(run, {"questions": ["Q1", "Q2"]}))
    assert text.count("е приел, че извод") == 1 and "изложени по-горе (на първо място)" in text


def test_appeal_request_is_not_doubled():
    from legal_ai.cassation.appeal import _request
    assert _request("Да отмени въззивното решение и вместо него да постанови решение, с което да уважи иска.") == \
        "вместо него да постановите решение, с което да уважите иска"


def test_edit_draft_and_appeal_and_documents_page(client):
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    assert "contenteditable" in c.get("/runs/20260102030405/draft/edit").text
    assert c.get("/runs/20260102030405/appeal/edit").status_code == 404        # no appeal yet
    blocks = [{"kind": "heading", "text": "ДО ВКС"}, {"kind": "p", "text": "Моят текст."}, {"kind": "bad", "text": "x"},
              {"kind": "p", "text": "   "}]
    r = c.post("/runs/20260102030405/draft/edit", json={"blocks": blocks}, headers=h)
    assert r.status_code == 200 and r.json()["ok"]
    page = c.get("/runs/20260102030405/draft").text
    assert "Моят текст." in page and "редактирана версия" in page
    docx = c.get("/runs/20260102030405/draft.docx").content
    import zipfile as _z
    assert "Моят текст." in _z.ZipFile(io.BytesIO(docx)).read("word/document.xml").decode()
    assert c.post("/runs/20260102030405/draft/edit", json={"blocks": []}, headers=h).status_code == 400
    assert c.post("/runs/20260102030405/draft/edit", json={"blocks": blocks},
                  headers={"origin": "http://evil.example"}).status_code == 403
    docs = c.get("/documents").text
    assert "редактирано" in docs and "/runs/20260102030405/draft/edit" in docs and "Напиши с AI" in docs
    r = c.post("/runs/20260102030405/draft/reset", headers=h, follow_redirects=False)
    assert r.status_code == 303 and "Моят текст." not in c.get("/runs/20260102030405/draft").text
    assert c.get("/runs/20260102030405/other/edit").status_code == 404


def test_report_type_is_not_overwritten_by_the_case_kind(client):
    """The case kind ("в.т.") and the report type (with or without AI) are different keys."""
    c, _ = client
    page = c.get("/reports").text
    assert 'С AI</span><span class="meetings-count-circle">1</span>' in page
    assert "в.т. 899/2021" in page


def test_start_page_shows_open_cases_and_next_step(client, monkeypatch):
    c, d = client
    monkeypatch.setattr("legal_ai.web.app.connect", lambda url: (_ for _ in ()).throw(
        __import__("psycopg").OperationalError("no db")))
    casefile.save_case(d, {"status": "в работа", "served": date.today().isoformat(), "property": True})
    page = c.get("/start").text
    assert "Текущи случаи и какво остава" in page and "899/2021" in page
    assert "Следваща стъпка: Отметнати въпроси" in page and "срок" in page
    casefile.set_status(d, "приключен")
    assert "Няма активни случаи" in c.get("/start").text


def test_steps_link_only_to_pages_that_exist():
    from legal_ai.cassation.casefile import steps
    hrefs = {s["label"]: s["href"] for s in steps("run", "r1", {}, has_appeal=False, edited=set())}
    assert hrefs["Жалба прегледана"] == "/runs/r1/appeal"
    hrefs = {s["label"]: s["href"] for s in steps("run", "r1", {}, has_appeal=True, edited=set())}
    assert hrefs["Жалба прегледана"] == "/runs/r1/appeal/edit"


@pytest.mark.parametrize("kind,amount,ok", [
    ("вещен", None, True), ("трудов-уволнение", None, True), ("трудов-друг", 99999, False),
    ("трудов-възнаграждение", 5000, False), ("трудов-възнаграждение", 5000.01, True),
    ("семеен", None, False), ("т2-друг", None, False), ("друго", None, None)])
def test_threshold_by_case_kind(kind, amount, ok):
    t = threshold_check(amount, "BGN", kind, False)
    assert t.ok is ok
    assert t.note or t.ok is not None


def test_case_form_accepts_every_listed_kind_only():
    from legal_ai.cassation.deadline import CASE_KINDS
    for kind in CASE_KINDS:
        assert casefile.parse_form({"kind": kind}, [])[0]["kind"] == kind
    assert casefile.parse_form({"kind": "измислен"}, [])[0]["kind"] == ""


# the AI credit bar

def test_credit_estimate(tmp_path):
    from datetime import datetime, timezone

    from legal_ai.web import credits
    runs = tmp_path / "runs"
    for name, created in (("20261003100000", "2026-10-03T10:00:00+00:00"), ("20261003130000", "2026-10-03T13:00:00+00:00")):
        (runs / name).mkdir(parents=True)
        (runs / name / "run.json").write_text(json.dumps({"created_at": created, "usage": {
            "by_model": {"gpt-5.5-2026-04-23": [100_000, 10_000]}}}), encoding="utf-8")   # 0.50 + 0.30 = 0.80 $
    (runs / "20261003130000" / "appeal.json").write_text(json.dumps({
        "created_at": "2026-10-03T13:05:00+00:00", "model": "gpt-5.5-2026-04-23",
        "usage": {"input_tokens": 20_000, "output_tokens": 2_000}}), encoding="utf-8")       # 0.10 + 0.06 = 0.16 $
    assert credits.summary(tmp_path, runs) == {"set": False, "url": "https://platform.openai.com/settings/organization/billing/overview",
                                              "vendor": "OpenAI"}
    credits.save(tmp_path, 10.0, now=datetime(2026, 10, 3, 12, 0, tzinfo=timezone.utc))
    s = credits.summary(tmp_path, runs)
    assert round(s["spent"], 2) == 0.96 and round(s["left"], 2) == 9.04      # only what came after 12:00
    assert s["reports_left"] == 6 and not s["low"] and s["pct"] == 90
    assert credits.parse_balance("25,40 $") == 25.4 and credits.parse_balance("абв") is None
    assert credits.parse_balance("-1") is None


def test_credit_form_and_bar(client):
    c, _ = client
    page = c.get("/start").text
    assert "Въведете баланса от OpenAI" in page and "platform.openai.com/settings/organization/billing" in page
    h = {"origin": "http://127.0.0.1"}
    r = c.post("/credits", data={"balance": "12.50", "next": "/reports"}, headers=h, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/reports"
    assert "≈ 12.50 $" in c.get("/reports").text
    r = c.post("/credits", data={"balance": "x", "next": "//evil.example"}, headers=h, follow_redirects=False)
    assert r.headers["location"] == "/start?credits_error=1"
    assert c.post("/credits", data={"balance": "5"}, headers={"origin": "http://evil.example"}).status_code == 403


def test_delete_moves_the_report_to_the_trash(client):
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    assert "Изтрий справката" in c.get("/runs/20260102030405").text
    assert c.post("/runs/20260102030405/delete", headers={"origin": "http://evil.example"}).status_code == 403
    r = c.post("/runs/20260102030405/delete", headers=h, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/reports?deleted=1"
    assert not d.exists() and (d.parent.parent / "trash" / "runs" / "20260102030405" / "run.json").exists()
    assert c.get("/runs/20260102030405").status_code == 404
    assert "Справката е изтрита" in c.get("/reports?deleted=1").text
    assert c.post("/runs/20260102030405/delete", headers=h).status_code == 404


def test_case_folder_zip_classify_and_private_pages(client, monkeypatch):
    import io
    import zipfile

    import legal_ai.upload as up
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("delo/iskova.txt", "ИСКОВА МОЛБА\nот Х срещу У, 12.01.2022 г.\n" + "текст на иска " * 40)
        z.writestr("delo/protokol.txt", "ПРОТОКОЛ\nОткрито съдебно заседание на 20.04.2023 г.\n" + "разпит " * 60)
        z.writestr("delo/palnomoshtno.txt", "ПЪЛНОМОЩНО\nПодписаният упълномощава " + "текст " * 80)
        z.writestr("delo/snimka.jpg", b"x")
        z.writestr("__MACOSX/delo/._iskova.txt", b"x")
    r = c.post("/runs/20260102030405/docs", files=[("files", ("delo.zip", buf.getvalue(), "application/zip"))],
               headers=h, follow_redirects=False)
    assert "snimka.jpg" in r.headers["location"]                       # reported as not added
    from legal_ai.web.casedocs import case_docs
    folder = case_docs(d.parent.parent, "20260102030405")
    kinds = {x["filename"]: (x["kind"], x["included"]) for x in folder.items()}
    assert kinds == {"iskova.txt": ("искова молба", True), "protokol.txt": ("протокол от заседание", True),
                     "palnomoshtno.txt": ("пълномощно", False)}
    labels = [label for label, _ in folder.texts()]
    assert labels[0].startswith("искова молба – iskova.txt (12.01.2022)") and len(labels) == 2
    assert "2022: искова молба" in folder.chronology() and "пълномощно" not in folder.chronology()
    item = next(x for x in folder.items() if x["filename"] == "protokol.txt")
    c.post(f"/runs/20260102030405/docs/{item['id']}/toggle", headers=h)
    assert len(folder.texts()) == 1
    page = c.get("/runs/20260102030405/appeal").text
    assert "Папка на делото (3)" in page and "изключен" in page
    # a scanned PDF: the fee agreement / power of attorney pages are dropped
    monkeypatch.setattr(up, "ocr_available", lambda: True)
    monkeypatch.setattr(up, "extract_text", lambda body, ct: type("T", (), {"text": "", "fmt": "pdf", "warnings": []})())
    monkeypatch.setattr(up, "ocr_pdf", lambda body: "ВЪЗЗИВНА ЖАЛБА\n" + "доводи " * 80 + "\fДОГОВОР\nЗА ПРАВНА ЗАЩИТА\nхонорар 9000 лв.")
    text, _, warnings = up.read_upload("scan.pdf", b"%PDF")
    assert "хонорар" not in text and any("махнати 1 стр." in w for w in warnings)


def test_admission_outcome_and_reasons():
    from legal_ai.cassation.admission import _REASONS
    from legal_ai.sources.vks.parser import Paragraph, admission_outcome
    def disp(*lines):
        return [Paragraph(i, 0, 0, t, "dispositive") for i, t in enumerate(lines)]
    assert admission_outcome(disp("О П Р Е Д Е Л И :", "ДОПУСКА касационно обжалване на решение № 704")) == "допуска"
    assert admission_outcome(disp("НЕ ДОПУСКА касационно обжалване на решение № 1")) == "не допуска"
    assert admission_outcome(disp("ДОПУСКА касационно обжалване в частта", "НЕ ДОПУСКА касационно обжалване в останалата")) == "частично"
    assert admission_outcome([Paragraph(0, 0, 0, "ДОПУСКА касационно обжалване", "reasoning")]) is None
    text = "Поставеният въпрос не е обуславящ за изхода на спора, а е общ и абстрактен."
    found = [label for label, rx in _REASONS if rx.search(text)]
    assert found[:2] == ["въпросът не е обуславящ за изхода на делото", "въпросът е общ / абстрактен или неясно формулиран"]


def test_admission_page_without_database(client):
    c, _ = client
    page = c.get("/runs/20260102030405/admission").text
    assert "Шанс за допускане" in page and "Базата не е достъпна" in page
    assert "/runs/20260102030405/admission" in c.get("/runs/20260102030405").text


def test_vks_judge_review_and_page(client, monkeypatch):
    import legal_ai.web.jobs as jobs
    from legal_ai.cassation.judge import review
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    assert "Какво ще получите" in c.get("/runs/20260102030405/judge").text
    started = []
    monkeypatch.setattr(jobs.JobRunner, "_run", lambda self, job: started.append(job.params))
    r = c.post("/runs/20260102030405/judge", headers=h, follow_redirects=False)
    assert r.status_code == 303 and started[0]["mode"] == "judge" and "ИЗЛОЖЕНИЕ" in started[0]["statement"]
    answer = {"overall": "средно", "summary": "Въпрос Q1 е обуславящ, Q2 – не.",
              "questions": [{"question_id": "Q2", "verdict": "вероятно не се допуска",
                             "reasons": "Въпросът е фактически.", "fix": "Формулирайте го като правен."}],
              "issues": [{"severity": "важно", "where": "изложение", "problem": "Няма т. 3 обосновка.",
                          "fix": "Добавете защо нормата е неясна."}]}
    ai = FakeAI(answer)
    result = review(ai, RUN, APPELLATE, started[0]["statement"], "")
    assert "ТР № 1/19.02.2010" in ai.prompts[0] and "(още няма)" in ai.prompts[0]
    (d / "judge.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    page = c.get("/runs/20260102030405/judge").text
    assert "Обща преценка: средно" in page and "вероятно не се допуска" in page and "Няма т. 3 обосновка." in page


def test_other_filings(client, monkeypatch):
    import legal_ai.web.jobs as jobs
    from legal_ai.cassation.appeal import generate
    from legal_ai.cassation.filings import FILINGS, build_filing, instructions
    from legal_ai.cassation.draft import to_text
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    for kind in FILINGS:
        assert "Още няма чернова" in c.get(f"/runs/20260102030405/filing/{kind}").text
    assert c.get("/runs/20260102030405/filing/nyama").status_code == 404
    # with a kind of case saved, the button still posts to the kind of filing (bug seen 24.11.2026)
    (d / "case.json").write_text(json.dumps({"kind": "граждански"}), encoding="utf-8")
    page = c.get("/runs/20260102030405/filing/vazzivna").text
    assert 'action="/runs/20260102030405/filing/vazzivna"' in page and "filing/граждански" not in page
    (d / "case.json").unlink()
    started = []
    monkeypatch.setattr(jobs.JobRunner, "_run", lambda self, job: started.append(job.params))
    r = c.post("/runs/20260102030405/filing/otgovor", headers=h, follow_redirects=False)
    assert r.status_code == 303 and started[0] == {"mode": "filing", "run_id": "20260102030405", "kind": "otgovor"}
    ai = FakeAI(ANSWER)
    result = generate(ai, RUN, APPELLATE, ["Q2"], instructions=instructions("otgovor"),
                      decision_title=FILINGS["otgovor"]["decision_title"], stance="подкрепя")
    assert "чл. 287, ал. 1 ГПК" in ai.prompts[0] and "„ПОДКРЕПЯ“" in ai.prompts[0]
    text = to_text(build_filing("otgovor", RUN, result, {"opponent": "Банка АД"}, "125"))
    assert "ОТГОВОР" in text and "по касационната жалба на Банка АД" in text and "да не допускате" in text
    (d / "filing-vazzivna.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    assert "ВЪЗЗИВНА ЖАЛБА" in c.get("/runs/20260102030405/filing/vazzivna").text
    assert c.get("/runs/20260102030405/filing-docx/vazzivna").status_code == 200


def test_lawyer_archive_excerpts_and_upload(client):
    from legal_ai.web.casedocs import archive, archive_excerpts
    c, d = client
    past = [("stara.txt", "Увод.\nДругото дело е за наем.\nПлащането погасява най-обременителното задължение "
                          "според чл. 76 ЗЗД – еднородни задължения, главница и лихви.\nКрай.")]
    got = archive_excerpts(past, "Как се погасяват еднородни задължения при плащане – главница, лихви, чл. 76 ЗЗД?")
    assert got and "най-обременителното" in got[0][1] and archive_excerpts(past, "развод и издръжка") == []
    body = ("КАСАЦИОННА ЖАЛБА\n" + "доводи по чл. 76 ЗЗД " * 30).encode()
    r = c.post("/archive", files=[("files", ("stara.txt", body, "text/plain"))],
               headers={"origin": "http://127.0.0.1"}, follow_redirects=False)
    assert r.headers["location"] == "/documents#archive"
    assert archive(d.parent.parent).items()[0]["kind"] == "касационна жалба"
    assert "Архив на адвоката" in c.get("/documents").text


def test_judges_pages_without_database(client):
    c, _ = client
    assert "Базата не е достъпна" in c.get("/judges").text
    assert c.get("/judges/Мария Петрова").status_code == 503
    assert "/judges" in c.get("/start").text


def test_benchmark_page_and_start(client, monkeypatch):
    import legal_ai.web.jobs as jobs
    from legal_ai.benchmark import question_match, score, summary
    c, d = client
    h = {"origin": "http://127.0.0.1"}
    assert "Проверка на точността" in c.get("/benchmark").text and "/benchmark" in c.get("/help").text
    started = []
    monkeypatch.setattr(jobs.JobRunner, "_run", lambda self, job: started.append(job.params))
    r = c.post("/benchmark", data={"n": "3"}, headers=h, follow_redirects=False)
    assert r.status_code == 303 and started[0] == {"mode": "benchmark", "n": 3}
    assert question_match(["Как се погасяват еднородни задължения при частично плащане?"],
                          ["Как се погасяват няколко еднородни задължения при частично плащане от длъжника?"]) >= 0.5
    s = score({"analysis": {"questions": [{"text": "Въпрос"}]},
               "assessments": [{"relevant": True, "stance": "противоречи", "label": "Решение №119/30.07.2018 по дело №1/2017"}]},
              "Съгласно решение № 119 от 30.07.2018 г. по гр. д. № 1/2017 г. на ВКС, IV г.о.")
    assert s["practice_found"] == ["119/30.07.2018"] and s["contra"] == 1
    assert summary([{"outcome": "допуска", "score": {"question_match": 0.6, "cited": ["1/01.01.2020"],
                                                       "practice_found": []}}])["question_hits"] == 1


def test_benchmark_reads_questions_as_rulings_state_them():
    """Synthetic text in the three forms seen in real rulings (09.2026)."""
    from legal_ai.benchmark import question_match, ruling_questions
    quoted = ("В изложението е поставен въпросът: „Длъжен ли е въззивният съд при определяне на обезщетението "
              "по чл. 52 ЗЗД да обсъди всички възражения на ответника?“. Ответникът не взема становище.")
    listed = ("В изложението по чл. 284, ал. 3, т. 1 ГПК жалбоподателят поставя следните въпроси, за които твърди, "
              "че са обуславящи: 1. За съдържанието на владението като основание за придобиване по давност; "
              "2. Смущава ли владението подаването на жалба до прокуратурата от собственика. Върховният касационен "
              "съд намира следното.")
    about = ("Решението се обжалва по въпроси, материалноправните от които са за предпоставките на чл. 8 ЕКПЧ за "
             "промяна на вписаните данни за пола в актовете за гражданско състояние.")
    q1 = ruling_questions(quoted)
    assert len(q1) == 1 and "чл. 52 ЗЗД" in q1[0] and q1[0].startswith("Длъжен")
    q2 = ruling_questions(listed)
    assert any(q.startswith("За съдържанието на владението") for q in q2)
    assert any(q.startswith("Смущава ли владението") for q in q2)
    assert any("промяна на вписаните данни за пола" in q for q in ruling_questions(about))
    assert question_match(["Въпрос"], ruling_questions("Няма въпроси тук.")) is None


def test_benchmark_counts_only_vks_citations_seen_by_the_report():
    from datetime import date
    from legal_ai.benchmark import cited_refs, score, summary
    text = ("Обжалва се решение № 929 от 12.02.2025 г. по гр. д. № 8071/2024 г. на Софийски градски съд. "
            "Касаторът сочи решение № 228 от 01.10.2014 г. по гр. д. № 1060/2014 г. на I г.о. и "
            "решение № 50021 от 09.03.2026 г. по т. д. № 1476/2025 г. на ВКС, I т.о.")
    assert cited_refs(text) == {"228/01.10.2014", "50021/09.03.2026"}
    assert cited_refs(text, date(2025, 6, 1)) == {"228/01.10.2014"}
    s = score({"analysis": {"questions": []}, "assessments": []}, text, date(2025, 6, 1))
    assert s["cited"] == ["228/01.10.2014"] and s["cited_later"] == 1 and s["question_match"] is None
    # a case whose question could not be read is not counted against the report
    assert summary([{"outcome": "допуска", "score": {"question_match": None, "cited": [], "practice_found": []}}]
                   )["admitted"] == 0


def test_benchmark_gives_each_case_its_own_call_cap(tmp_path, monkeypatch):
    import legal_ai.ai as ai_mod
    import legal_ai.benchmark as bm
    import legal_ai.cassation.pipeline as pipeline
    import legal_ai.db as db
    from datetime import date
    from types import SimpleNamespace
    from legal_ai.web.jobs import Job, JobRunner

    made = []

    class FakeAI:
        def __init__(self, cfg):
            self.usage = ai_mod.Usage()
            self.usage.add("m", 10, 1)
            made.append(self)
        def close(self):
            pass

    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    cases = [{"ruling_id": str(i), "outcome": "допуска", "ruling": f"Определение №{i}", "ruling_url": "",
              "ruling_text": "", "court": "x", "court_name": "Съд", "case": i, "year": 2025} for i in (1, 2, 3)]
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setattr(db, "connect", lambda url: FakeConn())
    monkeypatch.setattr(bm, "pick_cases", lambda conn, n: [dict(c) for c in cases])
    monkeypatch.setattr(ai_mod, "make_provider", FakeAI)
    monkeypatch.setattr(ai_mod, "load_ai_config", lambda: None)
    monkeypatch.setattr(pipeline, "fetch_appellate",
                        lambda courts, court, case, year: (None, SimpleNamespace(act_date=date(2025, 1, 10), label="Р")))
    monkeypatch.setattr(pipeline, "run_analysis", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr("legal_ai.web.jobs.asdict", lambda r: {"analysis": {"questions": []}, "assessments": []})
    runs = tmp_path / "runs"
    runs.mkdir()
    runner = JobRunner(runs)
    job = Job(id="b1", params={"mode": "benchmark", "n": 3})
    runner._run_benchmark(job)
    assert job.status == "done" and len(made) == 3
    saved = json.loads(next((tmp_path / "benchmark").glob("*.json")).read_text(encoding="utf-8"))
    assert saved["usage"]["by_model"]["m"] == [30, 3]
    assert all(c["cutoff"] == "2025-03-11" for c in saved["cases"])


def test_benchmark_explains_each_missed_citation_and_pairs_questions():
    from legal_ai.benchmark import missed, question_pairs
    run = {"assessments": [{"label": "Решение №10/01.02.2015 по дело №1/2014", "relevant": False},
                           {"label": "Решение №11/01.02.2015 по дело №2/2014", "relevant": True}],
           "skipped": ["Решение №12/01.02.2015 по дело №3/2014: не е решение по чл. 290 ГПК"],
           "candidates": ["Решение №13/01.02.2015 по дело №4/2014", "Решение №10/01.02.2015 по дело №1/2014"]}
    refs = {"10/01.02.2015", "12/01.02.2015", "13/01.02.2015", "14/01.02.2015"}
    why = {m["ref"]: m["why"] for m in missed(run, refs)}
    assert why == {"10/01.02.2015": "irrelevant", "12/01.02.2015": "skipped",
                   "13/01.02.2015": "not_picked", "14/01.02.2015": "not_found"}
    pairs = question_pairs(["Как се погасяват еднородни задължения при частично плащане?", "Друго нещо съвсем"],
                           ["Как се погасяват няколко еднородни задължения при частично плащане?"])
    assert pairs[0]["ours"] == 1 and pairs[0]["share"] >= 0.5


def test_benchmark_page_shows_pairs_and_missed(client, monkeypatch):
    c, d = client
    out = d.parent.parent / "benchmark"
    out.mkdir(parents=True, exist_ok=True)
    (out / "20261005090000.json").write_text(json.dumps({
        "created_at": "2026-10-05T09:00:00+00:00", "summary": {"done": 1, "admitted": 1, "question_hits": 0,
                                                               "with_cited": 1, "practice_hits": 0, "failed": 0},
        "cases": [{"ruling": "Определение №1/01.10.2026", "ruling_url": "", "outcome": "допуска",
                   "court_name": "Съд", "case": 1, "year": 2025, "cutoff": "2025-03-11",
                   "score": {"question_match": 0.4, "vks_questions": ["Въпрос на ВКС за давността при владение"],
                             "pairs": [{"vks": "Въпрос на ВКС за давността при владение", "ours": 2, "share": 0.4}],
                             "our_questions": ["а", "б"], "cited": ["5/01.01.2020"], "practice_found": [],
                             "missed": [{"ref": "5/01.01.2020", "why": "not_in_db"}], "contra": 0}}]},
        ensure_ascii=False), encoding="utf-8")
    html = c.get("/benchmark").text
    assert "наш въпрос 2 (40% общи думи)" in html
    assert "№ 5/01.01.2020 – няма го в базата" in html


def test_broad_search_words_and_wider_limits():
    from legal_ai.cassation import pipeline
    from legal_ai.cassation import prompts as P
    from legal_ai.cassation.local import key_words, local_broad
    w = key_words("Длъжен ли е въззивният съд да съобрази установеното с влязло в сила решение "
                  "по чл. 59 ЗЗД факт за погасяването на задължението?")
    assert "въззивният" not in w and "погасяването" in w and "влязло" in w
    assert local_broad(None, ["две", "думи"], date(2025, 1, 1)) == {}
    assert pipeline.PER_QUESTION == 6 and pipeline.MAX_ACTS == 45
    assert "сила на пресъдено нещо" in P.ANALYSIS_INSTRUCTIONS and "чл. 59 ЗЗД" in P.ANALYSIS_INSTRUCTIONS
    from legal_ai.ai import MIN_CALLS
    assert MIN_CALLS >= 2 * pipeline.MAX_ACTS


def test_benchmark_judges_questions_by_meaning():
    from legal_ai.benchmark import judge_questions, summary

    class FakeAI:
        def __init__(self, items):
            self.items, self.calls = items, []
        def structured(self, **kw):
            self.calls.append(kw)
            return {"items": self.items}

    def sc():
        return {"our_questions": ["Погасява ли се вземането по чл. 59 ЗЗД с давност?", "Друго"],
                "pairs": [{"vks": "Изтекла ли е давността за обезщетение за ползване?", "ours": 2, "share": 0.1},
                          {"vks": "Съдът намира, че касаторът е прав?", "ours": None, "share": 0.0}],
                "question_match": 0.1, "cited": [], "practice_found": []}
    s = sc()
    ai = FakeAI([{"vks": 1, "ours": 1, "verdict": "същият", "why": "Същият въпрос за давността."},
                 {"vks": 2, "ours": 0, "verdict": "не е въпрос", "why": "Откъс от мотивите."},
                 {"vks": 9, "ours": 1, "verdict": "същият", "why": "няма такъв"}])
    judge_questions(ai, "m", "low", s)
    assert len(ai.calls) == 1 and "1. Погасява ли се" in ai.calls[0]["user"]
    assert s["pairs"][0]["judge"] == {"ours": 1, "verdict": "същият", "why": "Същият въпрос за давността."}
    assert s["judged"] == "същият"
    # by words this case is a miss (10%), by meaning a hit
    out = summary([{"outcome": "допуска", "score": s}])
    assert out["question_hits"] == 1 and out["by_meaning"]
    # only non-questions read from the ruling: the case is not counted
    s2 = sc()
    judge_questions(FakeAI([{"vks": 1, "ours": 0, "verdict": "не е въпрос", "why": ""},
                            {"vks": 2, "ours": 0, "verdict": "не е въпрос", "why": ""}]), "m", "low", s2)
    assert s2["judged"] is None and summary([{"outcome": "допуска", "score": s2}])["admitted"] == 0
    # nothing to compare: no call
    idle = FakeAI([])
    judge_questions(idle, "m", "low", {"pairs": [], "our_questions": ["x"]})
    assert idle.calls == []


def test_benchmark_page_shows_meaning_verdict(client):
    c, d = client
    out = d.parent.parent / "benchmark"
    out.mkdir(parents=True, exist_ok=True)
    (out / "20261005110000.json").write_text(json.dumps({
        "created_at": "2026-10-05T11:00:00+00:00", "summary": {"done": 1, "admitted": 1, "question_hits": 1,
                                                               "with_cited": 0, "practice_hits": 0, "failed": 0,
                                                               "by_meaning": True},
        "cases": [{"ruling": "Определение №2/01.10.2026", "ruling_url": "", "outcome": "допуска",
                   "court_name": "Съд", "case": 1, "year": 2025,
                   "score": {"question_match": 0.2, "judged": "същият", "vks_questions": ["В"],
                             "pairs": [{"vks": "Въпрос за давността", "ours": 2, "share": 0.2,
                                        "judge": {"ours": 1, "verdict": "същият", "why": "Същият проблем."}}],
                             "our_questions": ["а", "б"], "cited": [], "practice_found": [], "missed": [],
                             "contra": 0}}]}, ensure_ascii=False), encoding="utf-8")
    html = c.get("/benchmark").text
    assert "(по смисъл) в 1 от 1" in html and "по смисъл – <b>същият</b>" in html
    assert "наш въпрос 1. Същият проблем." in html and "по думи: наш въпрос 2 (20% общи думи)" in html


def test_pleadings_without_a_report(client, monkeypatch):
    """Искова молба, отговори, въззивна и частна жалба: page, documents, the AI part (faked), Word."""
    import legal_ai.web.jobs as jobs
    from legal_ai.cassation import pleadings as PL
    from legal_ai.cassation.draft import to_text
    c, d = client
    storage = d.parent.parent
    h = {"origin": "http://127.0.0.1"}
    page = c.get("/pleadings").text
    assert "Нов документ" in page and 'name="notes"' in page and "data-dictate" in page and "Диктувай" in page
    # documents can be chosen with the form; the new document opens with them, buttons enabled
    r = c.post("/pleadings", data={"kind": "otgovor_vazzivna", "title": "С документи"},
               files=[("files", ("zhalba.txt", ("ВЪЗЗИВНА ЖАЛБА\nот Банка АД. " + "Съдът е сгрешил. " * 40).encode(),
                                   "text/plain"))], headers=h, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#docs")
    pid0 = r.headers["location"].split("/")[2].split("#")[0]
    assert [x["kind"] for x in PL.docs(storage, pid0).items()] == ["въззивна жалба"]
    p0 = c.get(f"/pleadings/{pid0}").text
    assert "1. Документи по делото" in p0 and "Първо качете" not in p0 and "Основен документ: „въззивна жалба“" in p0
    assert 'value="otgovor_vazzivna" selected' in c.get("/pleadings?kind=otgovor_vazzivna").text
    page_a = c.get("/analyze").text
    assert "Какво ще пишем?" in page_a and 'name="goal"' in page_a and '<option value="otgovor_vazzivna"' in page_a
    # "Нов случай" with another goal: the files and the notes go to a new document, no report is started
    started_a = []
    monkeypatch.setattr(jobs.JobRunner, "_run", lambda self, job: started_a.append(job.params))
    appeal_txt = ("ВЪЗЗИВНА ЖАЛБА\nот Банка АД срещу решението. " + "Съдът е сгрешил за давността. " * 30).encode()
    first_txt = ("РЕШЕНИЕ\nРайонен съд – Пловдив отхвърля иска. " + "Вземането е погасено. " * 30).encode()
    r = c.post("/analyze", data={"goal": "otgovor_vazzivna", "text": "Клиентът е ответник, искът е отхвърлен."},
               files=[("document", ("zhalba.txt", appeal_txt, "text/plain")),
                      ("extra", ("reshenie.txt", first_txt, "text/plain"))], headers=h, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/pleadings/") and started_a == []
    pid_a = r.headers["location"].split("/")[2].split("#")[0]
    it_a = PL.load(storage, pid_a)
    assert it_a["kind"] == "otgovor_vazzivna" and it_a["notes"].startswith("Клиентът е ответник") and it_a["title"] == "zhalba.txt"
    assert sorted(x["kind"] for x in PL.docs(storage, pid_a).items()) == ["въззивна жалба", "първоинстанционно решение"]
    assert c.post("/analyze", data={"goal": "nyama"}, headers=h).status_code == 400
    r = c.post("/pleadings", data={"kind": "otgovor_iskova", "title": "Иванов", "notes": "Вземането е погасено по давност."},
               headers=h, follow_redirects=False)
    pid = r.headers["location"].rsplit("/", 1)[1]
    assert r.status_code == 303 and PL.valid_id(pid)
    assert c.post("/pleadings", data={"kind": "nyama"}, headers=h).status_code == 400
    assert c.get("/pleadings/..%2Fruns").status_code == 404 and c.get("/pleadings/20990101000000").status_code == 404
    page = c.get(f"/pleadings/{pid}").text
    assert "Отговор на искова молба (чл. 131 ГПК)" in page and "Още няма чернова" in page
    assert "data-drop data-drop-submit" in page and "довлечете тук" in page   # files and folders can be dragged in
    c.post(f"/pleadings/{pid}", data={"court": "Районен съд – Пловдив", "case_ref": "123/2026", "client": "Иван Иванов",
                                      "opponent": "Банка АД", "lawyer": "Петров"}, headers=h)
    claim = ("ИСКОВА МОЛБА\nот Банка АД срещу Иван Иванов. Ответникът дължи сумата от 5 000 лева по договор за заем "
             "от 01.02.2015 г., която не е върнал в уговорения срок. " + "Ищецът е изпълнил задълженията си по договора. " * 20)
    r = c.post(f"/pleadings/{pid}/docs", files={"files": ("iskova.txt", claim.encode(), "text/plain")}, headers=h,
               follow_redirects=False)
    assert r.status_code == 303 and PL.docs(storage, pid).items()[0]["kind"] == "искова молба"
    started = []
    monkeypatch.setattr(jobs.JobRunner, "_run", lambda self, job: started.append(job.params))
    assert c.post(f"/pleadings/{pid}/write", headers=h, follow_redirects=False).status_code == 303
    assert started == [{"mode": "pleading", "pleading_id": pid}]

    class Fake:
        def __init__(self):
            self.prompts = []
            self.config = type("C", (), {"analysis_model": "big", "light_model": "small", "assess_effort": "low"})()
            self.usage = type("U", (), {"calls": 2, "input_tokens": 10, "output_tokens": 5, "by_model": {}})()

        def structured(self, **kw):
            self.prompts.append(kw)
            if kw["schema_name"] == "pleading_issues":
                return {"issues": [{"text": "Погасителна давност за вземане по договор за заем",
                                    "word_sets": [["погасителна", "давност", "заем"]]}]}
            return {"intro": "Оспорвам исковата молба изцяло.",
                    "sections": [{"title": "Възражение за давност",
                                  "paragraphs": ["Ищецът твърди, че „Ответникът дължи сумата от 5 000 лева по договор "
                                                 "за заем от 01.02.2015 г.“, но вземането е погасено.",
                                                 "Тъй като „договорът е сключен в писмена форма пред нотариус в "
                                                 "присъствието на двама свидетели“, вземането е безспорно."],
                                  "vks_labels": ["Решение №1/01.01.2020 по дело №1/2019"]}],
                    "petitum": "да отхвърлите предявения иск изцяло", "claim_value": "",
                    "evidence": ["Моля да бъде задължен ищецът да представи оригинала на договора."],
                    "closing": "С оглед изложеното искът е неоснователен."}

    ai = Fake()
    item = PL.load(storage, pid)
    draft = PL.generate(ai, "otgovor_iskova", item, PL.docs(storage, pid).read_all(), conn=None)
    assert ai.prompts[0]["model"] == "small" and ai.prompts[1]["model"] == "big"
    assert "ОСНОВНИЯТ ДОКУМЕНТ: искова молба" in ai.prompts[1]["user"] and "чл. 133 ГПК" in ai.prompts[1]["user"]
    s = draft["sections"][0]
    assert s["vks_labels"] == [] and s["dropped_labels"] == ["Решение №1/01.01.2020 по дело №1/2019"]
    assert "не е намерен" not in s["paragraphs"][0] and "не е намерен" in s["paragraphs"][1]
    assert draft["unverified_quotes"] == 1 and draft["main_doc"].startswith("искова молба")
    PL.save_draft(storage, pid, draft)
    text = to_text(PL.build(item, draft))
    assert "ДО РАЙОННИЯ СЪД" not in text and "ДО РАЙОНЕН СЪД – ПЛОВДИВ" in text and "по чл. 131 ГПК" in text
    assert "Моля да отхвърлите предявения иск изцяло." in text and "по исковата молба на Банка АД" in text
    assert "(адв. Петров)" in text and "чл. 133 ГПК" in text
    assert "I. Възражение за давност" in c.get(f"/pleadings/{pid}").text
    assert c.get(f"/pleadings/{pid}/docx").status_code == 200
    # a filing that needs a main document refuses without it
    pid2 = PL.create(storage, "vazzivna", {})
    with pytest.raises(ValueError, match="решение"):
        PL.generate(Fake(), "vazzivna", PL.load(storage, pid2), [], conn=None)
    # the other kinds build their fixed parts
    for kind, words in {"iskova": ("ИСКОВА МОЛБА", "Цена на иска: 5 000 лв."),
                        "vazzivna": ("ВЪЗЗИВНА ЖАЛБА", "Моля да отмените обжалваното решение и да отхвърлите"),
                        "otgovor_vazzivna": ("по чл. 263, ал. 1 ГПК", "по въззивната жалба на"),
                        "chastna": ("ЧАСТНА ЖАЛБА", "Моля да отмените обжалваното определение")}.items():
        t = to_text(PL.build({**item, "kind": kind}, {**draft, "claim_value": "5 000 лв."}))
        assert all(w in t for w in words), kind
    assert PL.best_passages(["кратко", "А" * 50 + " погасителна давност за вземането " + "Б" * 100],
                            ["погасителна", "давност"]) and PL.find_practice(None, [], date(2026, 1, 1)) == []
    # answer to a cassation appeal in an administrative-penal case: no civil VKS practice, one AI call
    pid3 = PL.create(storage, "otgovor_kasacionna_an", {"court": "Районен съд – Пловдив",
                                                        "upper_court": "Административен съд – Пловдив"})
    appeal = ("КАСАЦИОННА ЖАЛБА\nот ОДМВР – Пловдив срещу решението на районния съд, с което е отменено "
              "наказателното постановление. " + "Съдът неправилно е приел, че актът е съставен извън срока. " * 12)
    PL.docs(storage, pid3).add("kasacionna.txt", appeal.encode(), appeal)
    ai3 = Fake()
    draft3 = PL.generate(ai3, "otgovor_kasacionna_an", PL.load(storage, pid3),
                         PL.docs(storage, pid3).read_all(), conn=None)
    assert [x["schema_name"] for x in ai3.prompts] == ["pleading"] and draft3["practice"] == []
    assert "ОСНОВНИЯТ ДОКУМЕНТ: касационна жалба" in ai3.prompts[0]["user"] and "ЗАНН" in ai3.prompts[0]["user"]
    assert "vks_labels оставяй празни" in ai3.prompts[0]["user"]
    t = to_text(PL.build(PL.load(storage, pid3), draft3))
    assert "ДО АДМИНИСТРАТИВЕН СЪД – ПЛОВДИВ" in t and "ЧРЕЗ РАЙОНЕН СЪД – ПЛОВДИВ" in t
    assert "на касационна жалба" in t and "Наказателно постановление №" in t and "чл. 80 ГПК" not in t
    page = c.get(f"/pleadings/{pid3}").text
    assert "Административен съд – Пловдив" in page and "Горен съд" in page
    assert "Основен документ: „касационна жалба“ – kasacionna.txt" in page
    assert "Липсва „решение“" in c.get(f"/pleadings/{pid2}").text
