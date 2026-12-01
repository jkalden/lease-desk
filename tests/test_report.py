import json

from lease_desk import report


def _run(tmp_path, suite, rows, summary_block):
    run = tmp_path / "run"
    run.mkdir()
    meta = {"suite": suite, "created_at": "2026-12-01T00:00:00Z", "git_commit": "abcdef123456",
            "goldset": "goldset-v1", "model": "claude-haiku-5-5"}
    (run / "summary.json").write_text(json.dumps({"meta": meta, suite: summary_block}),
                                      encoding="utf-8")
    (run / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows),
                                       encoding="utf-8")
    return run


SPLIT = {"n": 1, "overall_correct": 1.0, "correct_abstention_rate": 1.0,
         "citations": {"verbatim_on_cited_page": 1.0}}


def test_document_text_is_escaped(tmp_path):
    row = {"question_id": "Q37", "category": "G", "split": "dev", "outcome": "correct",
           "correct": True, "reason": "", "value": "2336.00", "rounds": 1, "trace": [],
           "answer": "<script>alert('x')</script>",
           "citations": [{"doc": "D11", "page": 1, "verified": True,
                          "quote": "<img src=x onerror=alert(1)>"}]}
    html = report.render(_run(tmp_path, "agent", [row], {"dev": SPLIT, "test": SPLIT}))
    assert "<script>alert" not in html and "&lt;script&gt;" in html
    assert "<img src=x" not in html


def test_writes_report_next_to_the_results(tmp_path):
    run = _run(tmp_path, "agent", [], {"dev": SPLIT, "test": SPLIT})
    out = report.write(run)
    assert out == run / "report.html" and "<!doctype html>" in out.read_text(encoding="utf-8")
