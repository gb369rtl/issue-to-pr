"""The blinded review sample: what a person would merge, not only what passes the tests."""

from __future__ import annotations

import csv
import json

import pytest
from test_bench import ROW

from issue_to_pr.bench.mergeability import make_sample, score
from issue_to_pr.bench.tasks import Task, save
from issue_to_pr.cli import main


def predictions(path, label, ids, empty=()):
    rows = [{"instance_id": i, "model_name_or_path": label, "model_patch": "" if i in empty else f"--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b = {len(label)}  # {i}\n"}
            for i in ids]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def tasks(ids):
    return [Task.from_row({**ROW, "instance_id": i}) for i in ids]


def test_the_sample_is_shuffled_numbered_and_blind(tmp_path):
    ours = predictions(tmp_path / "ours.jsonl", "issue-to-pr__anthropic:claude-opus-5-5", ["t1", "t2", "t3"], empty={"t3"})
    theirs = predictions(tmp_path / "theirs.jsonl", "mini-swe-agent__claude-opus-5-5", ["t1", "t2", "t3"])
    out = tmp_path / "review"
    key = make_sample([ours, theirs], tasks(["t1", "t2", "t3"]), n=10, out=out, seed=7)
    assert sorted(key) == ["R01", "R02", "R03", "R04", "R05"]  # two of ours (one was empty), three of theirs
    assert sorted(key.values()).count("issue-to-pr__anthropic:claude-opus-5-5") == 2
    for item in key:
        text = (out / "items" / f"{item}.md").read_text(encoding="utf-8")
        assert "issue-to-pr" not in text and "mini-swe-agent" not in text and "claude" not in text
        assert "Widget breaks on empty input" in text and "```" not in text.replace("````", "")
    sheet = (out / "sheet.csv").read_text(encoding="utf-8")
    assert sheet.splitlines()[0] == "item,instance_id,verdict,minutes,notes"
    assert "issue-to-pr" not in sheet and "mini-swe-agent" not in sheet
    assert make_sample([ours, theirs], tasks(["t1", "t2", "t3"]), n=10, out=tmp_path / "again", seed=7) == key


def test_scores_unblind_the_sheet_with_intervals(tmp_path):
    ours = predictions(tmp_path / "ours.jsonl", "ours", ["t1", "t2"])
    theirs = predictions(tmp_path / "theirs.jsonl", "theirs", ["t1", "t2"])
    out = tmp_path / "review"
    key = make_sample([ours, theirs], tasks(["t1", "t2"]), n=5, out=out, seed=1)
    with (out / "sheet.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        row["verdict"] = "merge" if key[row["item"]] == "ours" else ("reject" if row["instance_id"] == "t1" else "merge-after-changes")
        row["minutes"] = "4"
    with (out / "sheet.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    scores, table = score(out)
    by = {s.source: s for s in scores}
    assert by["ours"].merge_rate == 1.0 and by["theirs"].verdicts == {"reject": 1, "merge-after-changes": 1}
    assert "| ours | 2 | 2 = 100.0% (95% CI" in table and "| 4.0 |" in table


def test_a_verdict_outside_the_three_words_is_refused(tmp_path):
    out = tmp_path / "review"
    make_sample([predictions(tmp_path / "p.jsonl", "ours", ["t1"])], tasks(["t1"]), n=1, out=out)
    (out / "sheet.csv").write_text("item,instance_id,verdict,minutes,notes\nR01,t1,maybe,,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="'maybe' is not one of merge, merge-after-changes, reject"):
        score(out)


def test_the_commands_write_the_sample_and_print_the_table(tmp_path, capsys):
    ours = predictions(tmp_path / "ours.jsonl", "ours", ["t1"])
    save(tasks(["t1"]), tmp_path / "tasks.jsonl")
    assert main(["bench", "review-sample", "--predictions", str(ours), "--tasks", str(tmp_path / "tasks.jsonl"),
                 "--n", "5", "--out", str(tmp_path / "review")]) == 0
    assert "1 item(s)" in capsys.readouterr().out
    (tmp_path / "review" / "sheet.csv").write_text("item,instance_id,verdict,minutes,notes\nR01,t1,merge,3,\n", encoding="utf-8")
    assert main(["bench", "review-score", "--review", str(tmp_path / "review")]) == 0
    assert "| ours | 1 | 1 = 100.0%" in capsys.readouterr().out
